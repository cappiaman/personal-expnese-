import io

import openpyxl
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ACCOUNTS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ACCOUNTS_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("ACCOUNTS_DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-for-pytest-only-123456")

    import importlib
    import app.config as cfg
    import app.database as db
    import app.auth as auth
    import app.routers.accounts_router as acc_r
    import app.routers.transactions_router as txn_r
    import app.main as main_mod

    importlib.reload(cfg)
    importlib.reload(db)
    importlib.reload(auth)
    importlib.reload(acc_r)
    importlib.reload(txn_r)
    importlib.reload(main_mod)

    with TestClient(main_mod.app) as c:
        yield c


def test_multi_source_dedup_credit_cards_and_segmented_dashboards(client):
    # 1. Admin registration + staff authorization gate
    r1 = client.post(
        "/api/auth/register",
        json={"name": "Owner Admin", "email": "admin@example.com", "password": "password123"},
    )
    assert r1.status_code == 201
    admin_headers = {"Authorization": f"Bearer {r1.json()['token']}"}

    r2 = client.post(
        "/api/auth/register",
        json={"name": "Staff", "email": "staff@example.com", "password": "password123"},
    )
    staff_headers = {"Authorization": f"Bearer {r2.json()['token']}"}
    assert client.get("/api/accounts", headers=staff_headers).status_code == 403
    client.patch(f"/api/auth/users/{r2.json()['user']['id']}", json={"status": "active"}, headers=admin_headers)

    # 2. Company & Project
    co = client.post("/api/admin/companies", json={"name": "Alpha Infra"}, headers=admin_headers).json()["company"]
    proj = client.post("/api/admin/projects", json={"name": "Site B", "company_id": co["id"]}, headers=admin_headers).json()["project"]

    # 3. Create Bank Account, Paytm App, and Credit Card sources
    bank1 = client.post(
        "/api/accounts",
        json={"account_kind": "bank_account", "account_name": "HDFC Savings 1", "bank_name": "HDFC", "account_number_last4": "1111", "account_scope": "mixed"},
        headers=admin_headers,
    ).json()["account"]
    paytm = client.post(
        "/api/accounts",
        json={"account_kind": "paytm", "account_name": "Paytm App", "bank_name": "Paytm", "account_scope": "mixed"},
        headers=admin_headers,
    ).json()["account"]
    card1 = client.post(
        "/api/accounts",
        json={"account_kind": "credit_card", "account_name": "HDFC Regalia CC", "bank_name": "HDFC", "account_number_last4": "9999", "account_scope": "mixed"},
        headers=admin_headers,
    ).json()["account"]

    # 4. Upload Bank 1 CSV
    bank_csv = (
        "Date,Narration,Debit,Credit,Balance\n"
        "01/12/2026,UPI/DR/412345678901/ULTRATECH/HDFC/cement@okhdfcbank,15000.00,,85000.00\n"
        "02/12/2026,UPI/DR/222222222222/BROTHER RAHUL/HDFC/rahul@okicici,5000.00,,80000.00\n"
        "03/12/2026,CRED CLUB CC BILL PAYMENT,12000.00,,68000.00\n"
    ).encode("utf-8")

    up_bank = client.post(
        "/api/statements/upload",
        data={"bank_account_id": str(bank1["id"])},
        files={"file": ("hdfc1.csv", bank_csv, "text/csv")},
        headers=staff_headers,
    )
    assert up_bank.status_code == 201
    assert up_bank.json()["imported_count"] == 3

    # Exact duplicate file upload must be blocked (409)
    dup_file = client.post(
        "/api/statements/upload",
        data={"bank_account_id": str(bank1["id"])},
        files={"file": ("hdfc1.csv", bank_csv, "text/csv")},
        headers=staff_headers,
    )
    assert dup_file.status_code == 409

    # 5. Upload Paytm Excel containing 1 overlapping UTR (412345678901, 15000) + 1 new Personal txn (800)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Date", "Transaction Details", "Other Transaction Details", "Amount", "UPI Ref No.", "Status"])
    ws.append(["01/12/2026", "Paid to UltraTech Cement", "cement@okhdfcbank", "-15000.00", "412345678901", "SUCCESS"])
    ws.append(["04/12/2026", "Paid to Blinkit", "blinkit@ybl", "-800.00", "999888777666", "SUCCESS"])
    paytm_buf = io.BytesIO()
    wb.save(paytm_buf)

    up_paytm = client.post(
        "/api/statements/upload",
        data={"bank_account_id": str(paytm["id"])},
        files={"file": ("paytm_dec.xlsx", paytm_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        headers=staff_headers,
    )
    assert up_paytm.status_code == 201
    assert up_paytm.json()["imported_count"] == 1
    assert up_paytm.json()["cross_duplicate_count"] == 1

    # 6. Upload Credit Card CSV (Company spend 8000 + Personal spend 4000)
    cc_csv = (
        "Date,Merchant,Debit,Credit\n"
        "02/12/2026,AMAZON BUSINESS INDIA,8000.00,\n"
        "03/12/2026,BOOKMYSHOW PERSONAL,4000.00,\n"
    ).encode("utf-8")
    up_cc = client.post(
        "/api/statements/upload",
        data={"bank_account_id": str(card1["id"])},
        files={"file": ("regalia.csv", cc_csv, "text/csv")},
        headers=staff_headers,
    )
    assert up_cc.status_code == 201
    assert up_cc.json()["imported_count"] == 2

    # Verify queue has 6 total unique transactions (3 bank + 1 unique paytm + 2 card)
    queue = client.get("/api/transactions/queue", headers=staff_headers).json()["queue"]
    assert len(queue) == 6

    # Check CRED CC BILL PAYMENT was auto-flagged as 'transfer'
    cred_txn = next(t for t in queue if "CRED CLUB" in t["raw_narration"])
    assert cred_txn["classification"] == "transfer"
    # Check overlapping UltraTech txn merged Paytm source metadata
    ultratech_txn = next(t for t in queue if t["reference_no"] == "412345678901")
    assert "paytm" in ultratech_txn["merged_sources"]

    # Tag all 6 transactions
    for t in queue:
        if t["id"] == ultratech_txn["id"]:
            client.patch(f"/api/transactions/{t['id']}", json={"tag_status": "tagged", "classification": "company_expense", "company_id": co["id"], "project_id": proj["id"], "expense_type": "Vendor / Supplier Payment", "description": "Cement", "payment_mode": "UPI", "bill_available": False}, headers=staff_headers)
        elif "BROTHER" in t["raw_narration"]:
            client.patch(f"/api/transactions/{t['id']}", json={"tag_status": "tagged", "classification": "brother_advance", "company_id": co["id"], "project_id": proj["id"], "expense_type": "Contractor / Freelancer", "description": "Brother advance", "payment_mode": "UPI", "bill_available": True}, headers=staff_headers)
        elif "CRED CLUB" in t["raw_narration"]:
            client.patch(f"/api/transactions/{t['id']}", json={"tag_status": "tagged", "classification": "transfer", "description": "Regalia CC Bill Payment", "payment_mode": "Bank Transfer"}, headers=staff_headers)
        elif "AMAZON BUSINESS" in t["raw_narration"]:
            client.patch(f"/api/transactions/{t['id']}", json={"tag_status": "tagged", "classification": "company_expense", "company_id": co["id"], "expense_type": "Office Supplies & Admin", "description": "Office printer", "payment_mode": "Card", "bill_available": True}, headers=staff_headers)
        else:
            client.patch(f"/api/transactions/{t['id']}", json={"tag_status": "tagged", "classification": "personal", "expense_type": "Personal Expense", "description": "Personal spend", "payment_mode": t["payment_mode"]}, headers=staff_headers)

    # 7. Verify segmented dashboards!
    main_ov = client.get("/api/summary?scope=all", headers=staff_headers).json()["overview"]
    assert main_ov["company_expense_debits"] == 23000.0  # 15k Bank/Paytm + 8k CC (not 38k!)
    assert main_ov["brother_advance_debits"] == 5000.0
    assert main_ov["personal_debits"] == 4800.0          # 800 Paytm + 4k CC

    comp_ov = client.get("/api/summary?scope=company", headers=staff_headers).json()["overview"]
    assert comp_ov["business_debits"] == 28000.0
    assert comp_ov["personal_debits"] == 0.0

    per_ov = client.get("/api/summary?scope=personal", headers=staff_headers).json()["overview"]
    assert per_ov["personal_debits"] == 4800.0
    assert per_ov["business_debits"] == 0.0

    cc_sum = client.get("/api/summary?scope=credit_card", headers=staff_headers).json()
    assert cc_sum["overview"]["total_debits"] == 12000.0
    assert cc_sum["overview"]["company_expense_debits"] == 8000.0
    assert cc_sum["overview"]["personal_debits"] == 4000.0
    assert len(cc_sum["by_card"]) == 1

    cc_txns = client.get("/api/transactions?account_kind=credit_card&limit=200", headers=staff_headers)
    assert cc_txns.status_code == 200
    assert cc_txns.json()["total"] == 2

    # Account/Card detail endpoint & period filtering
    acc_period = client.get("/api/accounts?date_from=2026-12-01&date_to=2026-12-02", headers=staff_headers).json()["accounts"]
    card_period = next(a for a in acc_period if a["id"] == card1["id"])
    assert card_period["total_debit"] == 8000.0  # 03/12 personal 4k excluded by date_to=2026-12-02

    card_detail = client.get(f"/api/accounts/{card1['id']}/detail", headers=staff_headers)
    assert card_detail.status_code == 200
    detail_json = card_detail.json()
    assert detail_json["summary"]["overview"]["total_debits"] == 12000.0
    assert len(detail_json["transactions"]) == 2
    assert len(detail_json["related_cc_payments"]) == 1  # CRED CLUB 12k CC bill payment linked

    # 8. CA PDF + Excel (including separate per-card & per-account sheets!) + Re-upload round trip
    assert client.get("/api/sync/export-pdf", headers=staff_headers).content.startswith(b"%PDF-")
    xl = client.get("/api/sync/export-excel", headers=staff_headers)
    assert xl.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(xl.content))
    assert "CC Bills & Transfers" in wb.sheetnames
    assert "Bank - HDFC Savings 1" in wb.sheetnames
    assert "Paytm - Paytm App" in wb.sheetnames
    assert "Card - HDFC Regalia CC" in wb.sheetnames
    assert wb["Card - HDFC Regalia CC"].max_row == 3  # header + 2 card transactions
    reup = client.post(
        "/api/sync/import-excel",
        data={"auto_sync_google": "false"},
        files={"file": ("AccountsFlow_CA_Report.xlsx", xl.content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        headers=staff_headers,
    )
    assert reup.status_code == 200
    assert reup.json()["unchanged_count"] == 6

    # 9. Delete a single transaction entry, a Credit Card, and a Bank Account
    del_txn = client.delete(f"/api/transactions/{ultratech_txn['id']}", headers=staff_headers)
    assert del_txn.status_code == 200
    after_txn_del = client.get("/api/summary?scope=all", headers=staff_headers).json()["overview"]
    assert after_txn_del["company_expense_debits"] == 8000.0  # 15k removed, 8k CC remains

    del_card = client.delete(f"/api/accounts/{card1['id']}", headers=admin_headers)
    assert del_card.status_code == 200
    assert client.get(f"/api/accounts/{card1['id']}/detail", headers=admin_headers).status_code == 404

    del_bank = client.delete(f"/api/accounts/{bank1['id']}", headers=admin_headers)
    assert del_bank.status_code == 200
    remaining_accounts = client.get("/api/accounts", headers=admin_headers).json()["accounts"]
    assert len(remaining_accounts) == 1
    assert remaining_accounts[0]["id"] == paytm["id"]


def test_batch_multi_file_upload_ai_detection_and_auto_create(client):
    r1 = client.post(
        "/api/auth/register",
        json={"name": "Owner Admin", "email": "admin@example.com", "password": "password123"},
    )
    headers = {"Authorization": f"Bearer {r1.json()['token']}"}

    # Pre-create 1 Bank Account (last4: 1111)
    bank1 = client.post(
        "/api/accounts",
        json={"account_kind": "bank_account", "account_name": "HDFC Savings 1", "bank_name": "HDFC", "account_number_last4": "1111"},
        headers=headers,
    ).json()["account"]

    # Prepare 3 files uploaded together in ONE batch with account_mode="auto":
    # 1) Bank 1 CSV (matches HDFC 1111)
    f1 = (
        "HDFC Savings Account\n"
        "Account No: XXXX1111\n"
        "Date,Narration,Debit,Credit,Closing Balance\n"
        "01/12/2026,UPI/DR/777888999000/SWIGGY/swiggy@ybl,650.00,,50000.00\n"
    ).encode("utf-8")

    # 2) Paytm Excel (contains same UTR 777888999000 + 1 unique 400 -> auto-creates Paytm App & merges UTR)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Date", "Transaction Details", "Other Transaction Details", "Amount", "UPI Ref No.", "Status"])
    ws.append(["01/12/2026", "Paid to Swiggy", "swiggy@ybl", "-650.00", "777888999000", "SUCCESS"])
    ws.append(["02/12/2026", "Paid to Uber", "uber@okaxis", "-400.00", "111222333444", "SUCCESS"])
    buf = io.BytesIO()
    wb.save(buf)

    # 3) New Regalia Credit Card CSV (last4: 8888 -> auto-creates HDFC Regalia Credit Card ••••8888)
    f3 = (
        "HDFC Bank Regalia Credit Card Statement\n"
        "Card No: XXXX XXXX XXXX 8888\n"
        "Date,Merchant,Debit,Credit\n"
        "03/12/2026,AIR INDIA TICKET,12500.00,\n"
    ).encode("utf-8")

    batch_res = client.post(
        "/api/statements/upload-batch",
        data={"account_mode": "auto", "auto_create_missing": "true"},
        files=[
            ("files", ("hdfc_bank.csv", f1, "text/csv")),
            ("files", ("paytm_dec.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")),
            ("files", ("regalia_8888.csv", f3, "text/csv")),
        ],
        headers=headers,
    )
    assert batch_res.status_code == 201
    data = batch_res.json()
    assert data["total_files"] == 3
    assert data["total_imported"] == 3  # 1 bank + 1 unique paytm + 1 card (1 UTR merged!)
    assert data["total_cross_duplicates"] == 1

    res_by_file = {r["filename"]: r for r in data["results"]}
    assert res_by_file["hdfc_bank.csv"]["account_id"] == bank1["id"]
    assert res_by_file["hdfc_bank.csv"]["auto_created"] is False

    assert res_by_file["paytm_dec.xlsx"]["account_kind"] == "paytm"
    assert res_by_file["paytm_dec.xlsx"]["auto_created"] is True
    assert res_by_file["paytm_dec.xlsx"]["cross_duplicate_count"] == 1

    assert res_by_file["regalia_8888.csv"]["account_kind"] == "credit_card"
    assert res_by_file["regalia_8888.csv"]["auto_created"] is True
    assert "8888" in res_by_file["regalia_8888.csv"]["account_name"]


def test_credit_card_vnd_fx_recalculation_and_editing(client):
    r1 = client.post(
        "/api/auth/register",
        json={"name": "Owner Admin", "email": "admin@example.com", "password": "password123"},
    )
    headers = {"Authorization": f"Bearer {r1.json()['token']}"}

    card = client.post(
        "/api/accounts",
        json={"account_kind": "credit_card", "account_name": "HDFC Regalia", "bank_name": "HDFC", "account_number_last4": "8888"},
        headers=headers,
    ).json()["account"]

    # Upload VND-only Credit Card CSV (e.g. 500,000 VND)
    vnd_csv = (
        "Date,Merchant,Currency,Amount\n"
        "01/12/2026,GRAB HANOI,VND,500000\n"
    ).encode("utf-8")
    up = client.post(
        "/api/statements/upload",
        data={"bank_account_id": str(card["id"])},
        files={"file": ("vietnam_cc.csv", vnd_csv, "text/csv")},
        headers=headers,
    )
    assert up.status_code == 201

    txns = client.get(f"/api/transactions?bank_account_id={card['id']}", headers=headers).json()["transactions"]
    assert len(txns) == 1
    assert txns[0]["original_currency"] == "VND"
    assert txns[0]["original_amount"] == 500000.0
    assert txns[0]["amount"] == 1675.0

    # Bulk recalculate with exact bank billing FX rate (e.g. 0.00345 including markup)
    recalc = client.post(
        f"/api/accounts/{card['id']}/recalculate-currency",
        json={"currency_code": "VND", "exchange_rate": 0.00345},
        headers=headers,
    )
    assert recalc.status_code == 200
    assert recalc.json()["updated_count"] == 1

    detail = client.get(f"/api/accounts/{card['id']}/detail", headers=headers).json()
    assert detail["summary"]["overview"]["total_debits"] == 1725.0  # 500000 * 0.00345


def test_root_frontend_serving_and_cors_for_hostinger(client):
    for path in ("/", "/styles.css", "/app.js", "/client_parser.js", "/config.js", "/api/health"):
        resp = client.get(path)
        assert resp.status_code == 200
    assert client.get("/api/health").json()["runtime"] == "python"

    cors = client.options(
        "/api/auth/login",
        headers={
            "Origin": "https://certain-aquamarine-flamingo-50.hostingersite.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert cors.status_code == 200
    assert cors.headers.get("access-control-allow-origin") == "*"


def test_client_parsed_batch_and_excel_sync(client):
    reg = client.post(
        "/api/auth/register",
        json={"name": "Hostinger Owner", "email": "owner@host.test", "password": "password123"},
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['token']}"}

    payload = {
        "account_mode": "auto",
        "auto_create_missing": True,
        "files": [
            {
                "filename": "hdfc_regalia_4321.csv",
                "file_type": "csv",
                "file_hash": "hash_cc_1",
                "signals": {
                    "detected_kind": "credit_card",
                    "detected_provider": "HDFC",
                    "last4_candidates": ["4321"],
                    "primary_last4": "4321",
                    "suggested_name": "HDFC Credit Card ••••4321",
                    "kind_reason": "Credit card indicators",
                    "combined_meta": "hdfc regalia 4321 credit card",
                },
                "transactions": [
                    {
                        "txn_date": "2026-06-10",
                        "raw_narration": "GRAB VIETNAM 500000 VND",
                        "direction": "DEBIT",
                        "amount": 1675.0,
                        "original_currency": "VND",
                        "original_amount": 500000.0,
                        "exchange_rate": 0.00335,
                        "reference_no": "UTR9988776655",
                        "extracted_payee": "Grab Vietnam",
                        "suggested_payment_mode": "Card",
                    }
                ],
            },
            {
                "filename": "paytm_upi_export.xlsx",
                "file_type": "xlsx",
                "file_hash": "hash_paytm_1",
                "signals": {
                    "detected_kind": "paytm",
                    "detected_provider": "Paytm",
                    "last4_candidates": [],
                    "primary_last4": None,
                    "suggested_name": "Paytm Wallet & UPI",
                    "kind_reason": "Paytm indicators",
                    "combined_meta": "paytm upi export",
                },
                "transactions": [
                    {
                        "txn_date": "2026-06-10",
                        "raw_narration": "UPI Paid Grab Vietnam Ref UTR9988776655",
                        "direction": "DEBIT",
                        "amount": 1675.0,
                        "original_currency": "INR",
                        "original_amount": 1675.0,
                        "exchange_rate": 1.0,
                        "reference_no": "UTR9988776655",
                        "extracted_payee": "Grab Vietnam Paytm",
                        "suggested_payment_mode": "UPI",
                    },
                    {
                        "txn_date": "2026-06-11",
                        "raw_narration": "Transfer to Brother for Office Petty Cash",
                        "direction": "DEBIT",
                        "amount": 5000.0,
                        "original_currency": "INR",
                        "original_amount": 5000.0,
                        "exchange_rate": 1.0,
                        "reference_no": "UTR1122334455",
                        "extracted_payee": "Brother",
                        "suggested_payment_mode": "UPI",
                    },
                ],
            },
        ],
    }

    res = client.post("/api/statements/import-parsed-batch", json=payload, headers=headers)
    assert res.status_code == 201
    data = res.json()
    assert data["total_files"] == 2
    assert data["total_imported"] == 2
    assert data["total_cross_duplicates"] == 1

    # Duplicate exact file blocked per-account cleanly in results
    dup_res = client.post("/api/statements/import-parsed-batch", json=payload, headers=headers)
    assert dup_res.status_code == 201
    assert dup_res.json()["results"][0]["status"] == "duplicate_file"

    # Re-upload parsed Excel rows
    txns = client.get("/api/transactions", headers=headers).json()["transactions"]
    petty = [t for t in txns if t["amount"] == 5000.0][0]
    sync_up = client.post(
        "/api/sync/import-parsed-excel",
        json={
            "auto_sync_google": False,
            "rows": [
                {
                    "id": petty["id"],
                    "classification": "brother_advance",
                    "company_name": "Acme Corp",
                    "project_name": "HQ Ops",
                    "expense_type": "Travel & Conveyance",
                    "description": "Brother Vietnam Imprest",
                    "payment_mode": "UPI",
                    "bill_available": 1,
                    "bill_number": "INV-901",
                    "tag_status": "tagged",
                }
            ],
        },
        headers=headers,
    )
    assert sync_up.status_code == 200
    assert sync_up.json()["updated_count"] == 1

    updated_petty = client.get(f"/api/transactions/{petty['id']}", headers=headers)
    if updated_petty.status_code == 200:
        assert updated_petty.json()["classification"] == "brother_advance"
    else:
        after = [t for t in client.get("/api/transactions", headers=headers).json()["transactions"] if t["id"] == petty["id"]][0]
        assert after["classification"] == "brother_advance"
        assert after["company_name"] == "Acme Corp"
        assert after["bill_number"] == "INV-901"

    # Pre-configured Google Drive Folder + Spreadsheet + Web App URL + Full JSON Backup/Restore
    settings = client.get("/api/admin/settings", headers=headers).json()["settings"]
    assert settings["google_drive_folder_id"] == "1jMuTAE25-zPk0D2SN02jG3svLHfdS9mI"
    assert settings["google_spreadsheet_id"] == "1ADh2nzdS4z8w6gUpxfKloh7P-7qulSO_cFjBiJVmlyY"
    assert settings["apps_script_url"] == "https://script.google.com/macros/s/AKfycbyVu6IzgcvKsympM9oCLgN-JL-SgaD-4jFjY9S2dGjgpOpYNkRx9KWFYKmIBaVH3htY/exec"

    bkp = client.get("/api/admin/backup-json", headers=headers)
    assert bkp.status_code == 200
    snap = bkp.json()
    assert len(snap["tables"]["transactions"]) == 2

    rst = client.post("/api/admin/restore-json", json={"tables": snap["tables"]}, headers=headers)
    assert rst.status_code == 200
    assert rst.json()["restored"]["transactions"] == 2


def test_bulk_tag_similar_vendor_transactions(client):
    reg = client.post(
        "/api/auth/register",
        json={"name": "Owner", "email": "owner_bulk@test.com", "password": "password123"},
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['token']}"}

    csv_data = (
        "Date,Narration,Debit,Credit,Ref No\n"
        "01/07/2026,UPI/401/SHADAB FOOD/shadab@okaxis,240.00,,UTR10000001\n"
        "03/07/2026,UPI/402/SHADAB FOODS/shadab@okaxis,310.00,,UTR10000002\n"
        "05/07/2026,UPI/403/SHADAB FOOD/shadab@okaxis,150.00,,UTR10000003\n"
        "06/07/2026,AWS CLOUD HOSTING INVOICE,1800.00,,UTR10000004\n"
    ).encode("utf-8")

    up = client.post(
        "/api/statements/upload-batch",
        data={"account_mode": "auto", "auto_create_missing": "true"},
        files=[("files", ("hdfc_bulk_test.csv", csv_data, "text/csv"))],
        headers=headers,
    )
    assert up.status_code == 201
    txns = client.get("/api/transactions?search=SHADAB", headers=headers).json()["transactions"]
    assert len(txns) == 3

    bulk = client.post(
        "/api/transactions/bulk-tag",
        json={
            "txn_ids": [t["id"] for t in txns],
            "tag_status": "tagged",
            "classification": "personal",
            "expense_type": "Personal Expense",
            "description": "Food for myself",
            "payment_mode": "UPI",
            "bill_available": False,
            "save_rule": True,
            "rule_pattern": "SHADAB FOOD",
        },
        headers=headers,
    )
    assert bulk.status_code == 200
    assert bulk.json()["updated_count"] == 3

    after_shadab = client.get("/api/transactions?search=SHADAB", headers=headers).json()["transactions"]
    assert all(t["tag_status"] == "tagged" and t["classification"] == "personal" and t["description"] == "Food for myself" for t in after_shadab)

    rules = client.get("/api/transactions/rules", headers=headers).json()["rules"]
    assert any(r["match_pattern"] == "SHADAB FOOD" and r["default_description"] == "Food for myself" for r in rules)


def test_credit_card_emi_detection_and_retroactive_tagging(client):
    reg = client.post(
        "/api/auth/register",
        json={"name": "EMI Owner", "email": "emi_owner@test.com", "password": "password123"},
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['token']}"}

    # Upload a card statement containing Principal, Interest (Extra), Tax (IGST), and Processing Charge + CRED Payment
    cc_csv = (
        "HDFC Credit Card Statement - Card XXXX 8899\n"
        "Date,Narration,Amount,Dr/Cr\n"
        "01/08/2026,SMARTEMI PRINCIPAL - APPLE INDIA 03/12,4500.00,DR\n"
        "01/08/2026,SMARTEMI INTEREST 03/12,320.00,DR\n"
        "01/08/2026,IGST @18% ON EMI INTEREST,57.60,DR\n"
        "01/08/2026,EMI CONVERSION PROCESSING FEE,199.00,DR\n"
        "05/08/2026,BBPS CREDIT CARD PAYMENT RECEIVED,5076.60,CR\n"
    ).encode("utf-8")

    up = client.post(
        "/api/statements/upload-batch",
        data={"account_mode": "auto", "auto_create_missing": "true"},
        files=[("files", ("hdfc_card_8899_emi.csv", cc_csv, "text/csv"))],
        headers=headers,
    )
    assert up.status_code == 201

    sum_cc = client.get("/api/summary?scope=credit_card", headers=headers).json()
    emi = sum_cc["emi_summary"]
    assert emi["principal"]["count"] == 1 and emi["principal"]["amount"] == 4500.0
    assert emi["interest"]["count"] == 1 and emi["interest"]["amount"] == 320.0
    assert emi["tax"]["count"] == 1 and emi["tax"]["amount"] == 57.6
    assert emi["charges"]["count"] == 1 and emi["charges"]["amount"] == 199.0
    assert emi["total_count"] == 4 and emi["total_amount"] == 5076.6
    assert all(it["tag_status"] == "tagged" for it in emi["items"])
    assert len(emi["card_repayments"]) == 1

    # Simulate legacy already-imported rows (untagged, no emi_component) and test retroactive detection
    import app.database as db_mod
    with db_mod.db_session() as conn:
        conn.execute("UPDATE transactions SET emi_component = NULL, emi_plan = NULL, tag_status = 'untagged', expense_type = NULL, description = NULL")

    retro = client.post("/api/transactions/auto-detect-emi", json={"auto_tag_untagged": True}, headers=headers)
    assert retro.status_code == 200
    rdata = retro.json()
    assert rdata["detected_count"] == 4
    assert rdata["tagged_count"] == 4

    after_sum = client.get("/api/summary?scope=credit_card", headers=headers).json()["emi_summary"]
    assert after_sum["total_amount"] == 5076.6
    assert after_sum["principal"]["amount"] == 4500.0


def test_apps_script_two_phase_sync_and_utf8_tabs(client, monkeypatch):
    reg = client.post(
        "/api/auth/register",
        json={"name": "Sync Admin", "email": "sync_admin@test.com", "password": "password123"},
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['token']}"}
    csv_bank = (
        b"IDFC First Bank Account XXXX1234\n"
        b"Transaction Date,Narration,Withdrawal Amt,Deposit Amt,Closing Balance\n"
        b"01/09/2026,UPI/DR/777111222333/AWS INDIA/PAYTM,1200.00,,50000.00\n"
    )
    csv_cc = (
        b"HDFC Credit Card Statement - Card XXXX 8899\n"
        b"Date,Narration,Amount,Dr/Cr\n"
        b"02/09/2026,SMARTEMI PRINCIPAL 01/12 APPLE,2500.00,DR\n"
    )
    assert client.post(
        "/api/statements/upload-batch",
        data={"account_mode": "auto", "auto_create_missing": "true"},
        files=[
            ("files", ("IDFC_First_1234.csv", csv_bank, "text/csv")),
            ("files", ("HDFC_Credit_Card_8899.csv", csv_cc, "text/csv")),
        ],
        headers=headers,
    ).status_code == 201

    captured = []
    import app.google_sync as gs_mod

    def fake_post(url, body, timeout=120.0):
        captured.append({"url": url, "body": body})
        return {
            "ok": True,
            "spreadsheetId": body.get("spreadsheetId") or "sheet_123",
            "spreadsheetUrl": "https://docs.google.com/spreadsheets/d/sheet_123/edit",
            "folderUrl": "https://drive.google.com/drive/folders/folder_123",
            "uploadedStatements": [
                {"statement_id": s["statement_id"], "fileId": f"fid_{s['statement_id']}", "fileUrl": f"https://drive.google.com/file/d/fid_{s['statement_id']}"}
                for s in body.get("statementFiles", [])
            ],
            "uploadedBills": [],
        }

    monkeypatch.setattr(gs_mod, "_post_apps_script", fake_post)

    # Phase 1: sheets + cloud backup
    r1 = client.post("/api/sync/google?phase=sheets", headers=headers)
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["ok"] is True
    assert d1["synced_rows"] == 2
    assert d1["synced_tabs"] >= 9
    assert len(captured) >= 1
    all_tab_names = []
    has_backup = False
    for call in captured:
        b = call["body"]
        assert b["action"] == "sync_all"
        if b.get("backupSnapshotJson"):
            has_backup = True
        for k in b.get("sheets", {}).keys():
            all_tab_names.append(k)
            assert len(k) <= 31
            k.encode("utf-8")
    assert has_backup is True
    assert "CA Summary" in all_tab_names
    assert "Master Ledger (Editable)" in all_tab_names

    # Verify Master Ledger (Editable) actually received header + 2 transaction rows
    master_rows = None
    for call in captured:
        if "Master Ledger (Editable)" in call["body"].get("sheets", {}):
            master_rows = call["body"]["sheets"]["Master Ledger (Editable)"]
    assert master_rows is not None and len(master_rows) == 3

    # Phase 2: files upload + Excel workbook
    captured.clear()
    r2 = client.post("/api/sync/google?phase=files", headers=headers)
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["ok"] is True
    assert d2["uploaded_statements"] == 2
    assert len(captured) == 1
    assert len(captured[0]["body"]["statementFiles"]) == 2
    assert captured[0]["body"]["summaryWorkbookBase64"]

