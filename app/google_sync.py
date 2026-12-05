import base64
import io
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from app.database import (
    DEFAULT_APPS_SCRIPT_URL,
    DEFAULT_DRIVE_FOLDER_ID,
    DEFAULT_SPREADSHEET_ID,
    export_backup_snapshot,
    get_settings_dict,
    log_audit,
    restore_backup_snapshot,
    utc_now_iso,
)
from app.summary import BUCKET_LABELS, bucket_label, build_summary

LEDGER_HEADERS = [
    "Txn ID",
    "Date",
    "Account Name",
    "Bank",
    "Transaction Bucket",
    "Company",
    "Project",
    "Expense Type",
    "Description / Purpose",
    "Payee / Party",
    "Direction",
    "Debit",
    "Credit",
    "Balance",
    "Paid By",
    "Bill Available",
    "Bill Number",
    "Bill Drive Link",
    "Reference / UTR",
    "UPI ID",
    "Raw Bank Narration",
    "Tag Status",
    "Tagged By",
    "Tagged At",
    "Statement File",
    "Orig Currency",
    "Orig Amount",
]

BUCKET_REVERSE_MAP = {
    "paid for company expense": "company_expense",
    "company expense": "company_expense",
    "company_expense": "company_expense",
    "business": "company_expense",
    "business expense": "company_expense",
    "gave brother for company expense": "brother_advance",
    "brother advance": "brother_advance",
    "brother": "brother_advance",
    "brother_advance": "brother_advance",
    "gave my brother for company expense": "brother_advance",
    "personal expense": "personal",
    "personal": "personal",
    "income / self transfer": "transfer",
    "transfer": "transfer",
    "self transfer": "transfer",
    "income": "transfer",
}


def fetch_clean_ledger_rows(
    conn: sqlite3.Connection,
    statement_id: Optional[int] = None,
    bank_account_id: Optional[int] = None,
    company_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> List[Dict[str, Any]]:
    clauses = ["1=1"]
    params: List[Any] = []
    if statement_id is not None:
        clauses.append("t.statement_id = ?")
        params.append(statement_id)
    if bank_account_id is not None:
        clauses.append("t.bank_account_id = ?")
        params.append(bank_account_id)
    if company_id is not None:
        clauses.append("t.company_id = ?")
        params.append(company_id)
    if date_from:
        clauses.append("t.txn_date >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("t.txn_date <= ?")
        params.append(date_to)

    where_sql = " AND ".join(clauses)
    rows = conn.execute(
        f"""
        SELECT
            t.*,
            b.account_name,
            b.bank_name,
            b.account_scope,
            s.filename AS statement_filename,
            u.name AS tagged_by_name
        FROM transactions t
        JOIN bank_accounts b ON b.id = t.bank_account_id
        JOIN statements s ON s.id = t.statement_id
        LEFT JOIN users u ON u.id = t.tagged_by
        WHERE {where_sql}
        ORDER BY t.txn_date DESC, t.id DESC
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def _ledger_row_values(r: Dict[str, Any]) -> List[Any]:
    is_debit = r["direction"] == "DEBIT"
    cls = r.get("classification") or "company_expense"
    return [
        r["id"],
        r["txn_date"],
        r["account_name"],
        r["bank_name"],
        bucket_label(cls),
        r.get("company_name") or ("Personal" if cls == "personal" else ""),
        r.get("project_name") or "",
        r.get("expense_type") or "",
        r.get("description") or "",
        r.get("extracted_payee") or "",
        r["direction"],
        round(r["amount"], 2) if is_debit else 0.0,
        round(r["amount"], 2) if not is_debit else 0.0,
        round(r["closing_balance"], 2) if r.get("closing_balance") is not None else "",
        r.get("payment_mode") or r.get("detected_mode") or "",
        "Yes" if r.get("bill_available") else "No",
        r.get("bill_number") or "",
        r.get("bill_drive_url") or "",
        r.get("reference_no") or "",
        r.get("upi_id") or "",
        r["raw_narration"],
        (r.get("tag_status") or "untagged").title(),
        r.get("tagged_by_name") or "",
        r.get("tagged_at") or "",
        r.get("statement_filename") or "",
        r.get("original_currency") or "INR",
        round(r["original_amount"], 2) if r.get("original_amount") is not None else round(r["amount"], 2),
    ]


def _style_sheet(
    ws,
    headers: List[str],
    rows: List[List[Any]],
    money_cols: Optional[List[int]] = None,
    start_row: int = 1,
    add_validations: bool = False,
) -> None:
    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    alt_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

    for col_idx, h in enumerate(headers, start=1):
        cell = ws.cell(row=start_row, column=col_idx, value=h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[start_row].height = 24
    ws.freeze_panes = f"A{start_row + 1}"

    money_set = set(money_cols or [])
    for offset, row_vals in enumerate(rows, start=1):
        r_idx = start_row + offset
        for c_idx, val in enumerate(row_vals, start=1):
            cell = ws.cell(row=r_idx, column=c_idx, value=val)
            if offset % 2 == 0:
                cell.fill = alt_fill
            if c_idx in money_set and isinstance(val, (int, float)):
                cell.number_format = "#,##0.00"
                cell.alignment = Alignment(horizontal="right")

    for col_idx, header in enumerate(headers, start=1):
        max_len = len(str(header))
        for r_vals in rows[:250]:
            if col_idx - 1 < len(r_vals):
                max_len = max(max_len, len(str(r_vals[col_idx - 1])))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 4, 12), 44)

    if add_validations and rows:
        max_r = start_row + len(rows) + 50
        dv_bucket = DataValidation(
            type="list",
            formula1='"Paid for Company Expense,Gave Brother for Company Expense,Personal Expense,Income / Self Transfer"',
            allow_blank=True,
        )
        dv_mode = DataValidation(
            type="list",
            formula1='"UPI,Cash,Bank Transfer,Card,Cheque,Other"',
            allow_blank=True,
        )
        dv_bill = DataValidation(type="list", formula1='"Yes,No"', allow_blank=True)
        dv_status = DataValidation(type="list", formula1='"Tagged,Untagged,Skipped"', allow_blank=True)
        ws.add_data_validation(dv_bucket)
        ws.add_data_validation(dv_mode)
        ws.add_data_validation(dv_bill)
        ws.add_data_validation(dv_status)
        dv_bucket.add(f"E{start_row + 1}:E{max_r}")
        dv_mode.add(f"O{start_row + 1}:O{max_r}")
        dv_bill.add(f"P{start_row + 1}:P{max_r}")
        dv_status.add(f"V{start_row + 1}:V{max_r}")
        ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(headers))}{start_row + len(rows)}"


def _safe_sheet_title(prefix: str, name: str, used_titles: set) -> str:
    clean = re.sub(r"[\[\]\*\?:/\\]", "-", f"{prefix}{name}").strip()
    base = clean[:31] or "Sheet"
    candidate = base
    idx = 2
    while candidate.lower() in used_titles:
        suffix = f" {idx}"
        candidate = f"{base[: 31 - len(suffix)]}{suffix}"
        idx += 1
    used_titles.add(candidate.lower())
    return candidate


def _build_per_account_tabs(
    conn: sqlite3.Connection, ledger: List[Dict[str, Any]], used_titles: set
) -> List[Tuple[str, List[List[Any]]]]:
    accounts = conn.execute(
        "SELECT id, account_name, account_kind FROM bank_accounts ORDER BY account_kind ASC, id ASC"
    ).fetchall()
    kind_prefix = {
        "credit_card": "Card - ",
        "bank_account": "Bank - ",
        "paytm": "Paytm - ",
        "cred": "CRED - ",
    }
    tabs: List[Tuple[str, List[List[Any]]]] = []
    for acc in accounts:
        prefix = kind_prefix.get(acc["account_kind"], "Acct - ")
        title = _safe_sheet_title(prefix, acc["account_name"], used_titles)
        acc_rows = [_ledger_row_values(r) for r in ledger if r.get("bank_account_id") == acc["id"]]
        tabs.append((title, acc_rows))
    return tabs


def build_clean_excel_bytes(
    conn: sqlite3.Connection,
    statement_id: Optional[int] = None,
    bank_account_id: Optional[int] = None,
    company_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> bytes:
    wb = openpyxl.Workbook()
    settings = get_settings_dict(conn)
    org_name = settings.get("organization_name", "AccountsFlow") or "AccountsFlow"

    ledger = fetch_clean_ledger_rows(
        conn,
        statement_id=statement_id,
        bank_account_id=bank_account_id,
        company_id=company_id,
        date_from=date_from,
        date_to=date_to,
    )
    summary = build_summary(
        conn,
        bank_account_id=bank_account_id,
        company_id=company_id,
        date_from=date_from,
        date_to=date_to,
    )
    ov = summary["overview"]

    # Sheet 1: CA Executive Summary
    ws_sum = wb.active
    ws_sum.title = "CA Summary"
    ws_sum["A1"] = f"{org_name} — Chartered Accountant (CA) Accounts & Bank Statement Summary"
    ws_sum["A1"].font = Font(bold=True, size=14, color="0F172A")
    ws_sum["A2"] = (
        f"Generated: {utc_now_iso()[:19].replace('T', ' ')} UTC | "
        "Edit 'Master Ledger (Editable)' and re-upload this .xlsx file to update your dashboard & Google Sheets."
    )
    ws_sum["A2"].font = Font(size=9.5, italic=True, color="475569")

    bucket_summary_rows = [
        [
            "Paid for Company Expense",
            ov.get("company_expense_count", 0),
            round(ov.get("company_expense_debits", 0.0), 2),
            round(ov.get("company_expense_credits", 0.0), 2),
            "Direct company expenses from personal/company bank",
        ],
        [
            "Gave Brother for Company Expense",
            ov.get("brother_advance_count", 0),
            round(ov.get("brother_advance_debits", 0.0), 2),
            round(ov.get("brother_advance_credits", 0.0), 2),
            "Imprest / Advance given to brother for company expenses",
        ],
        [
            "Personal Expense",
            ov.get("personal_count", 0),
            round(ov.get("personal_debits", 0.0), 2),
            round(ov.get("personal_credits", 0.0), 2),
            "Personal drawings (Exclude from company P&L)",
        ],
        [
            "Total Untagged Remaining",
            ov.get("untagged_count", 0),
            0.0,
            0.0,
            "Review in website dialog or edit in Master Ledger tab",
        ],
        [
            "Missing Business Bills (Company + Brother)",
            ov.get("business_bills_missing_count", 0),
            round(ov.get("business_bills_missing_amount", 0.0), 2),
            0.0,
            "Business debits marked Bill Available = No",
        ],
    ]
    _style_sheet(
        ws_sum,
        ["Accounting Bucket", "Txn Count", "Outflow (Debit)", "Inflow (Credit)", "CA Accounting Note"],
        bucket_summary_rows,
        money_cols=[3, 4],
        start_row=4,
    )

    # Sheet 2: Master Ledger (Editable & Re-uploadable)
    ws_master = wb.create_sheet("Master Ledger (Editable)")
    master_rows = [_ledger_row_values(r) for r in ledger]
    _style_sheet(ws_master, LEDGER_HEADERS, master_rows, money_cols=[12, 13, 14], start_row=1, add_validations=True)

    # Sheet 3: Company Expenses
    ws_co_exp = wb.create_sheet("Company Expenses")
    co_exp_rows = [_ledger_row_values(r) for r in ledger if r.get("classification") in ("company_expense", "business")]
    _style_sheet(ws_co_exp, LEDGER_HEADERS, co_exp_rows, money_cols=[12, 13, 14])

    # Sheet 4: Brother Advances
    ws_bro = wb.create_sheet("Brother Advances")
    bro_rows = [_ledger_row_values(r) for r in ledger if r.get("classification") == "brother_advance"]
    _style_sheet(ws_bro, LEDGER_HEADERS, bro_rows, money_cols=[12, 13, 14])

    # Sheet 5: Personal Transactions
    ws_per = wb.create_sheet("Personal Transactions")
    per_rows = [_ledger_row_values(r) for r in ledger if r.get("classification") == "personal"]
    _style_sheet(ws_per, LEDGER_HEADERS, per_rows, money_cols=[12, 13, 14])

    # Sheet 6: By Company & Project
    ws_cp = wb.create_sheet("By Company & Project")
    cp_rows = [
        [
            p["company_name"],
            p["project_name"],
            p["txn_count"],
            round(p["total_debit"], 2),
            round(p["total_credit"], 2),
        ]
        for p in summary["by_project"]
    ]
    _style_sheet(
        ws_cp,
        ["Company", "Project", "Txn Count", "Total Debit", "Total Credit"],
        cp_rows,
        money_cols=[4, 5],
    )

    # Sheet 7: CC Bill Payments & Transfers
    ws_cc = wb.create_sheet("CC Bills & Transfers")
    cc_rows = [_ledger_row_values(r) for r in ledger if r.get("classification") == "transfer"]
    _style_sheet(ws_cc, LEDGER_HEADERS, cc_rows, money_cols=[12, 13, 14])

    # Sheet 8: Missing Bills Schedule
    ws_bills = wb.create_sheet("Missing Bills Schedule")
    missing_rows = [
        _ledger_row_values(r)
        for r in ledger
        if r.get("classification") in ("company_expense", "brother_advance", "business")
        and r.get("direction") == "DEBIT"
        and not r.get("bill_available")
        and r.get("tag_status") == "tagged"
    ]
    _style_sheet(ws_bills, LEDGER_HEADERS, missing_rows, money_cols=[12, 13, 14])

    # Separate tab for every Bank Account, Credit Card, Paytm & CRED source
    used_titles = {s.lower() for s in wb.sheetnames}
    for tab_title, tab_rows in _build_per_account_tabs(conn, ledger, used_titles):
        ws_acc = wb.create_sheet(tab_title)
        _style_sheet(ws_acc, LEDGER_HEADERS, tab_rows, money_cols=[12, 13, 14])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _normalize_bucket_input(raw: Any) -> Optional[str]:
    txt = str(raw or "").strip().lower()
    if not txt:
        return None
    if txt in BUCKET_REVERSE_MAP:
        return BUCKET_REVERSE_MAP[txt]
    if "brother" in txt:
        return "brother_advance"
    if "personal" in txt:
        return "personal"
    if "transfer" in txt or "income" in txt:
        return "transfer"
    if "company" in txt or "business" in txt:
        return "company_expense"
    return None


def apply_parsed_excel_rows(
    conn: sqlite3.Connection,
    rows: List[Dict[str, Any]],
    user: Dict[str, Any],
) -> Dict[str, Any]:
    """Update transactions in bulk from structured Excel row objects."""
    now = utc_now_iso()
    updated_count = 0
    unchanged_count = 0
    skipped_count = 0
    created_companies: List[str] = []
    created_projects: List[str] = []

    def resolve_company(name_raw: str) -> Tuple[Optional[int], Optional[str]]:
        name = name_raw.strip()
        if not name or name.lower() in ("personal", "self / contra", "unassigned", "-"):
            return None, None
        row = conn.execute("SELECT id, name FROM companies WHERE LOWER(name) = LOWER(?)", (name,)).fetchone()
        if row:
            conn.execute("UPDATE companies SET is_active = 1 WHERE id = ?", (row["id"],))
            return row["id"], row["name"]
        cur = conn.execute(
            "INSERT INTO companies (name, code, is_active, created_at) VALUES (?, NULL, 1, ?)",
            (name, now),
        )
        created_companies.append(name)
        return cur.lastrowid, name

    def resolve_project(name_raw: str, company_id: Optional[int]) -> Tuple[Optional[int], Optional[str]]:
        name = name_raw.strip()
        if not name or name.lower() in ("personal", "internal transfer", "general / unassigned", "none", "-"):
            return None, None
        row = conn.execute(
            "SELECT id, name FROM projects WHERE LOWER(name) = LOWER(?) AND (company_id = ? OR company_id IS NULL)",
            (name, company_id),
        ).fetchone()
        if row:
            conn.execute("UPDATE projects SET is_active = 1 WHERE id = ?", (row["id"],))
            return row["id"], row["name"]
        cur = conn.execute(
            "INSERT INTO projects (company_id, name, code, is_active, created_at) VALUES (?, ?, NULL, 1, ?)",
            (company_id, name, now),
        )
        created_projects.append(name)
        return cur.lastrowid, name

    for item in rows:
        raw_id = item.get("id")
        if raw_id is None or str(raw_id).strip() == "":
            continue
        try:
            txn_id = int(float(str(raw_id).strip()))
        except ValueError:
            skipped_count += 1
            continue

        existing = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        if not existing:
            skipped_count += 1
            continue

        cls_raw = str(item.get("classification") or "").strip()
        new_class = _normalize_bucket_input(cls_raw) or existing["classification"]
        comp_raw = str(item.get("company_name") or "").strip()
        proj_raw = str(item.get("project_name") or "").strip()

        if new_class == "personal":
            company_id, company_name = None, "Personal"
            project_id, project_name = None, "Personal"
        elif new_class == "transfer":
            company_id, company_name = None, "Self / Contra"
            project_id, project_name = None, "Internal Transfer"
        else:
            if comp_raw:
                company_id, company_name = resolve_company(comp_raw)
            else:
                company_id, company_name = existing["company_id"], existing["company_name"]
            if proj_raw:
                project_id, project_name = resolve_project(proj_raw, company_id)
            else:
                project_id, project_name = existing["project_id"], existing["project_name"]

        new_exp_type = str(item.get("expense_type") or "").strip() or existing["expense_type"]
        new_desc = str(item.get("description") or "").strip() or existing["description"]
        new_mode = str(item.get("payment_mode") or "").strip() or existing["payment_mode"]

        bill_val = item.get("bill_available")
        if isinstance(bill_val, bool):
            new_bill = 1 if bill_val else 0
        elif isinstance(bill_val, (int, float)):
            new_bill = 1 if bill_val else 0
        else:
            bill_str = str(bill_val or "").strip().lower()
            if bill_str in ("yes", "true", "1", "y", "available"):
                new_bill = 1
            elif bill_str in ("no", "false", "0", "n", "missing"):
                new_bill = 0
            else:
                new_bill = existing["bill_available"]

        if "bill_number" in item:
            new_bill_no = (str(item.get("bill_number") or "")).strip() or None
        else:
            new_bill_no = existing["bill_number"]

        status_raw = str(item.get("tag_status") or "").strip().lower()
        if status_raw in ("tagged", "untagged", "skipped"):
            new_status = status_raw
        elif new_desc or company_name or new_class == "personal":
            new_status = "tagged"
        else:
            new_status = existing["tag_status"]

        changed = (
            new_class != existing["classification"]
            or company_id != existing["company_id"]
            or company_name != existing["company_name"]
            or project_id != existing["project_id"]
            or project_name != existing["project_name"]
            or new_exp_type != existing["expense_type"]
            or new_desc != existing["description"]
            or new_mode != existing["payment_mode"]
            or new_bill != existing["bill_available"]
            or new_bill_no != existing["bill_number"]
            or new_status != existing["tag_status"]
        )
        if not changed:
            unchanged_count += 1
            continue

        conn.execute(
            """
            UPDATE transactions
            SET tag_status = ?,
                classification = ?,
                company_id = ?,
                company_name = ?,
                project_id = ?,
                project_name = ?,
                expense_type = ?,
                description = ?,
                payment_mode = ?,
                bill_available = ?,
                bill_number = ?,
                tagged_by = ?,
                tagged_at = ?,
                synced_to_sheet = 0
            WHERE id = ?
            """,
            (
                new_status,
                new_class,
                company_id,
                company_name,
                project_id,
                project_name,
                new_exp_type,
                new_desc,
                new_mode,
                new_bill,
                new_bill_no,
                user["id"],
                now,
                txn_id,
            ),
        )
        updated_count += 1

    log_audit(
        conn,
        user["id"],
        user["email"],
        "excel_reuploaded",
        f"updated={updated_count}, unchanged={unchanged_count}, new_companies={created_companies}",
    )
    return {
        "ok": True,
        "updated_count": updated_count,
        "unchanged_count": unchanged_count,
        "skipped_count": skipped_count,
        "created_companies": created_companies,
        "created_projects": created_projects,
    }


def import_edited_excel(
    conn: sqlite3.Connection,
    content: bytes,
    user: Dict[str, Any],
) -> Dict[str, Any]:
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    candidate_names = [
        "Master Ledger (Editable)",
        "Company Expenses",
        "Brother Advances",
        "Personal Transactions",
        "Business Transactions",
    ]
    sheets_to_read = [wb[n] for n in candidate_names if n in wb.sheetnames]
    if not sheets_to_read:
        sheets_to_read = [wb.active]

    if "Master Ledger (Editable)" in wb.sheetnames:
        sheets_to_read = [wb["Master Ledger (Editable)"]]

    structured_rows: List[Dict[str, Any]] = []
    for ws in sheets_to_read:
        rows = list(ws.iter_rows(values_only=True))
        if len(rows) < 2:
            continue
        headers = [str(c or "").strip().lower() for c in rows[0]]
        col_idx: Dict[str, int] = {}
        for idx, h in enumerate(headers):
            if h in ("txn id", "id"):
                col_idx["id"] = idx
            elif h in ("transaction bucket", "classification", "bucket", "category"):
                col_idx["classification"] = idx
            elif h == "company":
                col_idx["company_name"] = idx
            elif h == "project":
                col_idx["project_name"] = idx
            elif h in ("expense type", "type"):
                col_idx["expense_type"] = idx
            elif h in ("description / purpose", "description", "purpose"):
                col_idx["description"] = idx
            elif h in ("paid by", "payment mode", "mode"):
                col_idx["payment_mode"] = idx
            elif h in ("bill available", "bill"):
                col_idx["bill_available"] = idx
            elif h in ("bill number", "bill no", "invoice no"):
                col_idx["bill_number"] = idx
            elif h in ("tag status", "status"):
                col_idx["tag_status"] = idx

        if "id" not in col_idx:
            continue

        for raw_row in rows[1:]:
            item: Dict[str, Any] = {}
            for key, i in col_idx.items():
                val = raw_row[i] if i < len(raw_row) else None
                item[key] = "" if val is None else str(val).strip()
            if item.get("id"):
                structured_rows.append(item)

    return apply_parsed_excel_rows(conn, structured_rows, user)


def _build_sheet_payload(conn: sqlite3.Connection) -> Dict[str, Any]:
    ledger = fetch_clean_ledger_rows(conn)
    summary = build_summary(conn)
    ov = summary["overview"]

    co_exp_rows = [_ledger_row_values(r) for r in ledger if r.get("classification") in ("company_expense", "business")]
    bro_rows = [_ledger_row_values(r) for r in ledger if r.get("classification") == "brother_advance"]
    per_rows = [_ledger_row_values(r) for r in ledger if r.get("classification") == "personal"]
    master_rows = [_ledger_row_values(r) for r in ledger]
    missing_rows = [
        _ledger_row_values(r)
        for r in ledger
        if r.get("classification") in ("company_expense", "brother_advance", "business")
        and r.get("direction") == "DEBIT"
        and not r.get("bill_available")
        and r.get("tag_status") == "tagged"
    ]

    summary_rows = [
        ["Accounting Bucket / Metric", "Txn Count", "Outflow (Debit)", "Inflow (Credit)", "CA Note"],
        ["Last Synced (UTC)", "", utc_now_iso(), "", "Auto-updated from AccountsFlow"],
        [
            "Paid for Company Expense",
            ov.get("company_expense_count", 0),
            round(ov.get("company_expense_debits", 0.0), 2),
            round(ov.get("company_expense_credits", 0.0), 2),
            "Direct company expenses paid from personal/company account",
        ],
        [
            "Gave Brother for Company Expense",
            ov.get("brother_advance_count", 0),
            round(ov.get("brother_advance_debits", 0.0), 2),
            round(ov.get("brother_advance_credits", 0.0), 2),
            "Imprest / Advance given to brother for company expenses",
        ],
        [
            "Personal Expense",
            ov.get("personal_count", 0),
            round(ov.get("personal_debits", 0.0), 2),
            round(ov.get("personal_credits", 0.0), 2),
            "Exclude from business P&L",
        ],
        [
            "Untagged Remaining",
            ov.get("untagged_count", 0),
            0.0,
            0.0,
            "Pending tagging",
        ],
        [
            "Missing Business Bills",
            ov.get("business_bills_missing_count", 0),
            round(ov.get("business_bills_missing_amount", 0.0), 2),
            0.0,
            "Follow up for invoices",
        ],
    ]

    cp_rows = [["Company", "Project", "Txns", "Total Debit", "Total Credit"]] + [
        [p["company_name"], p["project_name"], p["txn_count"], round(p["total_debit"], 2), round(p["total_credit"], 2)]
        for p in summary["by_project"]
    ]

    cc_rows = [_ledger_row_values(r) for r in ledger if r.get("classification") == "transfer"]
    sheets_dict: Dict[str, List[List[Any]]] = {
        "CA Summary": summary_rows,
        "Master Ledger (Editable)": [LEDGER_HEADERS] + master_rows,
        "Company Expenses": [LEDGER_HEADERS] + co_exp_rows,
        "Brother Advances": [LEDGER_HEADERS] + bro_rows,
        "Personal Transactions": [LEDGER_HEADERS] + per_rows,
        "CC Bills & Transfers": [LEDGER_HEADERS] + cc_rows,
        "By Company & Project": cp_rows,
        "Missing Bills Schedule": [LEDGER_HEADERS] + missing_rows,
    }
    used_titles = {k.lower() for k in sheets_dict.keys()}
    for tab_title, tab_rows in _build_per_account_tabs(conn, ledger, used_titles):
        sheets_dict[tab_title] = [LEDGER_HEADERS] + tab_rows

    return {
        "sheets": sheets_dict,
        "ledger_count": len(ledger),
    }


def _collect_pending_files(
    conn: sqlite3.Connection,
    max_batch_bytes: int = 2 * 1024 * 1024,
    max_statements: int = 3,
    max_bills: int = 5,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], int]:
    statements_to_upload = []
    total_bytes = 0
    remaining = 0
    for row in conn.execute(
        """
        SELECT s.id, s.filename, s.stored_path, b.account_name
        FROM statements s
        JOIN bank_accounts b ON b.id = s.bank_account_id
        WHERE (s.drive_file_url IS NULL OR s.drive_file_url = '')
        ORDER BY s.id ASC
        """
    ).fetchall():
        p = Path(row["stored_path"])
        if not p.exists():
            continue
        size = p.stat().st_size
        if size <= 0 or size > 3 * 1024 * 1024:
            continue
        if len(statements_to_upload) < max_statements and (total_bytes + size) <= max_batch_bytes:
            total_bytes += size
            statements_to_upload.append(
                {
                    "statement_id": row["id"],
                    "filename": row["filename"],
                    "subfolder": f"Bank Statements/{row['account_name']}",
                    "content_base64": base64.b64encode(p.read_bytes()).decode("ascii"),
                    "mime_type": _guess_mime(p.suffix),
                }
            )
        else:
            remaining += 1

    bills_to_upload = []
    for row in conn.execute(
        """
        SELECT t.id, t.bill_file_path, t.classification,
               COALESCE(t.company_name, 'Personal') AS company_name, t.txn_date
        FROM transactions t
        WHERE t.bill_file_path IS NOT NULL AND t.bill_file_path != ''
          AND (t.bill_drive_url IS NULL OR t.bill_drive_url = '')
        ORDER BY t.id ASC
        """
    ).fetchall():
        p = Path(row["bill_file_path"])
        if not p.exists():
            continue
        size = p.stat().st_size
        if size <= 0 or size > 3 * 1024 * 1024:
            continue
        if len(bills_to_upload) < max_bills and (total_bytes + size) <= max_batch_bytes:
            total_bytes += size
            folder_bucket = "Brother Advances" if row["classification"] == "brother_advance" else row["company_name"]
            bills_to_upload.append(
                {
                    "txn_id": row["id"],
                    "filename": f"txn_{row['id']}_{row['txn_date']}_{p.name}",
                    "subfolder": f"Bills/{folder_bucket}",
                    "content_base64": base64.b64encode(p.read_bytes()).decode("ascii"),
                    "mime_type": _guess_mime(p.suffix),
                }
            )
        else:
            remaining += 1

    return statements_to_upload, bills_to_upload, remaining


def _guess_mime(suffix: str) -> str:
    ext = suffix.lower()
    return {
        ".csv": "text/csv",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xls": "application/vnd.ms-excel",
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(ext, "application/octet-stream")


def _extract_google_id(raw: str) -> str:
    val = (raw or "").strip()
    m_folder = re.search(r"/folders/([a-zA-Z0-9_-]+)", val)
    if m_folder:
        return m_folder.group(1)
    m_sheet = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]+)", val)
    if m_sheet:
        return m_sheet.group(1)
    return val


def sync_to_google(conn: sqlite3.Connection, include_files: bool = True, phase: str = "all") -> Dict[str, Any]:
    settings = get_settings_dict(conn)
    mode = settings.get("google_sync_mode", "apps_script")
    folder_id = _extract_google_id(settings.get("google_drive_folder_id") or DEFAULT_DRIVE_FOLDER_ID)
    spreadsheet_id = _extract_google_id(settings.get("google_spreadsheet_id") or DEFAULT_SPREADSHEET_ID)
    settings["google_drive_folder_id"] = folder_id
    settings["google_spreadsheet_id"] = spreadsheet_id

    if mode == "disabled":
        raise ValueError("Google Sync is disabled in Admin Settings.")

    norm_phase = (phase or "all").strip().lower()
    if norm_phase not in ("all", "sheets", "files"):
        norm_phase = "all"

    if mode == "apps_script":
        script_url = (settings.get("apps_script_url") or DEFAULT_APPS_SCRIPT_URL).strip()
        settings["apps_script_url"] = script_url
        result = _sync_via_apps_script(conn, settings, include_files, phase=norm_phase)
    elif mode == "service_account":
        if not folder_id:
            raise ValueError("Google Drive Folder ID is required for Service Account sync.")
        result = _sync_via_service_account(conn, settings, include_files and norm_phase != "sheets")
    else:
        raise ValueError(f"Unknown sync mode: {mode}")

    if result.get("spreadsheet_id"):
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('google_spreadsheet_id', ?)",
            (result["spreadsheet_id"],),
        )

    now = utc_now_iso()
    if norm_phase in ("all", "sheets"):
        conn.execute("UPDATE transactions SET synced_to_sheet = 1, synced_at = ?", (now,))
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('last_sync_at', ?)", (now,))
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('last_sync_status', ?)",
        (f"Success: {result.get('message', 'Synced')}",),
    )
    return result


def restore_from_google(conn: sqlite3.Connection) -> Dict[str, Any]:
    settings = get_settings_dict(conn)
    mode = settings.get("google_sync_mode", "apps_script")
    folder_id = (settings.get("google_drive_folder_id") or DEFAULT_DRIVE_FOLDER_ID).strip()

    if mode == "apps_script":
        script_url = (settings.get("apps_script_url") or DEFAULT_APPS_SCRIPT_URL).strip()
        with httpx.Client(timeout=60.0, follow_redirects=True) as client:
            resp = client.post(
                script_url,
                json={
                    "action": "restore_latest",
                    "secret": settings.get("apps_script_secret", ""),
                    "folderId": folder_id,
                },
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Apps Script returned HTTP {resp.status_code}")
            data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(data.get("error") or "Cloud backup restore failed.")
        snap = data.get("backupJson")
        if not isinstance(snap, dict):
            raise RuntimeError("Invalid backup JSON returned from Google Drive.")
        return restore_backup_snapshot(conn, snap)

    if mode == "service_account":
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        sa_raw = settings.get("service_account_json", "").strip()
        if not sa_raw:
            raise ValueError("Service Account JSON is missing.")
        creds = service_account.Credentials.from_service_account_info(
            json.loads(sa_raw),
            scopes=["https://www.googleapis.com/auth/drive"],
        )
        drive_service = build("drive", "v3", credentials=creds, cache_discovery=False)
        q_bkp = f"name='Backups' and '{folder_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false"
        bkp_folders = drive_service.files().list(q=q_bkp, fields="files(id)").execute().get("files", [])
        if not bkp_folders:
            raise ValueError("No Backups folder found in Google Drive yet.")
        q_file = f"name='AccountsFlow_Full_Backup.json' and '{bkp_folders[0]['id']}' in parents and trashed=false"
        bkp_files = drive_service.files().list(q=q_file, fields="files(id)").execute().get("files", [])
        if not bkp_files:
            raise ValueError("No AccountsFlow_Full_Backup.json found in Backups folder.")
        raw_bytes = drive_service.files().get_media(fileId=bkp_files[0]["id"]).execute()
        snap = json.loads(raw_bytes.decode("utf-8"))
        return restore_backup_snapshot(conn, snap)

    raise ValueError("Google Sync is disabled.")


def _post_apps_script(url: str, body: Dict[str, Any], timeout: float = 120.0) -> Dict[str, Any]:
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.post(url, json=body)
        if resp.status_code >= 400:
            raise RuntimeError(f"Apps Script returned HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            data = resp.json()
        except Exception as exc:
            raise RuntimeError(
                f"Apps Script returned non-JSON response (HTTP {resp.status_code}): {resp.text[:250]}"
            ) from exc
    if not isinstance(data, dict) or not data.get("ok"):
        raise RuntimeError((data or {}).get("error") or "Apps Script sync returned an error.")
    return data


def _chunk_sheet_dicts(sheets_dict: Dict[str, List[List[Any]]], max_rows_per_batch: int = 800, max_tabs_per_batch: int = 4) -> List[Dict[str, List[List[Any]]]]:
    batches: List[Dict[str, List[List[Any]]]] = []
    cur: Dict[str, List[List[Any]]] = {}
    cur_rows = 0
    for tab_name, rows in sheets_dict.items():
        rlen = len(rows)
        if cur and (len(cur) >= max_tabs_per_batch or (cur_rows + rlen) > max_rows_per_batch):
            batches.append(cur)
            cur = {}
            cur_rows = 0
        cur[tab_name] = rows
        cur_rows += rlen
    if cur:
        batches.append(cur)
    return batches or [{}]


def _sync_via_apps_script(
    conn: sqlite3.Connection,
    settings: Dict[str, str],
    include_files: bool,
    phase: str = "all",
) -> Dict[str, Any]:
    script_url = settings["apps_script_url"].strip()
    secret = settings.get("apps_script_secret", "")
    folder_id = (settings.get("google_drive_folder_id") or DEFAULT_DRIVE_FOLDER_ID).strip()
    spreadsheet_id = (settings.get("google_spreadsheet_id") or DEFAULT_SPREADSHEET_ID).strip()

    payload_data = _build_sheet_payload(conn)
    returned_sheet_id = spreadsheet_id
    spreadsheet_url = ""
    folder_url = ""

    # Phase 1: Always sync sheet tabs + cloud backup snapshot cleanly in right-sized batches first
    if phase in ("all", "sheets"):
        snapshot_json = json.dumps(export_backup_snapshot(conn), ensure_ascii=False)
        sheet_batches = _chunk_sheet_dicts(payload_data["sheets"])
        for idx, batch_sheets in enumerate(sheet_batches):
            body: Dict[str, Any] = {
                "action": "sync_all",
                "secret": secret,
                "folderId": folder_id,
                "spreadsheetId": returned_sheet_id,
                "sheets": batch_sheets,
            }
            if idx == 0:
                body["backupSnapshotJson"] = snapshot_json
            data = _post_apps_script(script_url, body)
            returned_sheet_id = (data.get("spreadsheetId") or returned_sheet_id).strip()
            spreadsheet_url = data.get("spreadsheetUrl") or spreadsheet_url
            folder_url = data.get("folderUrl") or folder_url

    uploaded_statements = 0
    new_bills: List[Dict[str, Any]] = []
    remaining_files = 0

    # Phase 2: Upload pending raw statement files, bills, and formatted .xlsx workbook cleanly
    if phase in ("all", "files") and include_files:
        statements_files, bill_files, remaining_files = _collect_pending_files(conn)
        excel_b64 = base64.b64encode(build_clean_excel_bytes(conn)).decode("ascii")
        file_body = {
            "action": "sync_all",
            "secret": secret,
            "folderId": folder_id,
            "spreadsheetId": returned_sheet_id,
            "sheets": {},
            "statementFiles": statements_files,
            "billFiles": bill_files,
            "summaryWorkbookBase64": excel_b64,
            "summaryWorkbookName": f"AccountsFlow_CA_Report_{utc_now_iso()[:10]}.xlsx",
        }
        data = _post_apps_script(script_url, file_body)
        returned_sheet_id = (data.get("spreadsheetId") or returned_sheet_id).strip()
        spreadsheet_url = data.get("spreadsheetUrl") or spreadsheet_url
        folder_url = data.get("folderUrl") or folder_url

        up_stmts = data.get("uploadedStatements", [])
        uploaded_statements = len(up_stmts)
        for item in up_stmts:
            conn.execute(
                "UPDATE statements SET drive_file_id = ?, drive_file_url = ? WHERE id = ?",
                (item.get("fileId", ""), item.get("fileUrl", ""), item["statement_id"]),
            )
        new_bills = data.get("uploadedBills", [])
        for item in new_bills:
            conn.execute(
                "UPDATE transactions SET bill_drive_url = ? WHERE id = ?",
                (item.get("fileUrl", ""), item["txn_id"]),
            )

        # Refresh sheet rows if newly uploaded bill URLs need to appear in Bill Drive Link column
        if new_bills:
            refreshed = _build_sheet_payload(conn)
            for batch_sheets in _chunk_sheet_dicts(refreshed["sheets"]):
                _post_apps_script(
                    script_url,
                    {
                        "action": "sync_all",
                        "secret": secret,
                        "folderId": folder_id,
                        "spreadsheetId": returned_sheet_id,
                        "sheets": batch_sheets,
                    },
                )

    tab_count = len(payload_data["sheets"])
    if phase == "sheets":
        msg = f"Synced {payload_data['ledger_count']} transactions across {tab_count} Google Sheet tabs + Cloud Backup!"
    elif phase == "files":
        msg = f"Uploaded {uploaded_statements} statement(s), {len(new_bills)} bill(s) & CA Excel report to Google Drive!"
    else:
        msg = f"Synced {payload_data['ledger_count']} transactions across {tab_count} Google Sheet tabs, files & cloud backup!"

    return {
        "ok": True,
        "mode": "apps_script",
        "phase": phase,
        "message": msg,
        "synced_rows": payload_data["ledger_count"],
        "synced_tabs": tab_count,
        "uploaded_statements": uploaded_statements,
        "uploaded_bills": len(new_bills),
        "remaining_files": remaining_files,
        "spreadsheet_id": returned_sheet_id,
        "spreadsheet_url": spreadsheet_url or (f"https://docs.google.com/spreadsheets/d/{returned_sheet_id}/edit" if returned_sheet_id else ""),
        "folder_url": folder_url,
    }


def _sync_via_service_account(
    conn: sqlite3.Connection, settings: Dict[str, str], include_files: bool
) -> Dict[str, Any]:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaInMemoryUpload

    sa_raw = settings.get("service_account_json", "").strip()
    if not sa_raw:
        raise ValueError("Service Account JSON is missing in Admin Settings.")
    sa_info = json.loads(sa_raw)
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive.file",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = service_account.Credentials.from_service_account_info(sa_info, scopes=scopes)
    drive_service = build("drive", "v3", credentials=creds, cache_discovery=False)
    sheets_service = build("sheets", "v4", credentials=creds, cache_discovery=False)

    folder_id = (settings.get("google_drive_folder_id") or DEFAULT_DRIVE_FOLDER_ID).strip()
    spreadsheet_id = settings.get("google_spreadsheet_id", "").strip()

    def ensure_subfolder(parent_id: str, path_parts: List[str]) -> str:
        cur_parent = parent_id
        for part in path_parts:
            q = (
                f"name='{part.replace(chr(39), '')}' and '{cur_parent}' in parents "
                "and mimeType='application/vnd.google-apps.folder' and trashed=false"
            )
            res = drive_service.files().list(q=q, fields="files(id, name)").execute()
            files = res.get("files", [])
            if files:
                cur_parent = files[0]["id"]
            else:
                created = (
                    drive_service.files()
                    .create(
                        body={
                            "name": part,
                            "mimeType": "application/vnd.google-apps.folder",
                            "parents": [cur_parent],
                        },
                        fields="id",
                    )
                    .execute()
                )
                cur_parent = created["id"]
        return cur_parent

    if not spreadsheet_id:
        q_sheet = (
            f"name='AccountsFlow Master Ledger' and '{folder_id}' in parents "
            "and mimeType='application/vnd.google-apps.spreadsheet' and trashed=false"
        )
        found = drive_service.files().list(q=q_sheet, fields="files(id)").execute().get("files", [])
        if found:
            spreadsheet_id = found[0]["id"]
        else:
            created_sheet = (
                drive_service.files()
                .create(
                    body={
                        "name": "AccountsFlow Master Ledger",
                        "mimeType": "application/vnd.google-apps.spreadsheet",
                        "parents": [folder_id],
                    },
                    fields="id",
                )
                .execute()
            )
            spreadsheet_id = created_sheet["id"]

    uploaded_statements = 0
    uploaded_bills = 0

    if include_files:
        statements_files, bill_files = _collect_pending_files(conn)

        for st in statements_files:
            target_parent = ensure_subfolder(folder_id, st["subfolder"].split("/"))
            media = MediaInMemoryUpload(base64.b64decode(st["content_base64"]), mimetype=st["mime_type"])
            created = (
                drive_service.files()
                .create(
                    body={"name": st["filename"], "parents": [target_parent]},
                    media_body=media,
                    fields="id, webViewLink",
                )
                .execute()
            )
            conn.execute(
                "UPDATE statements SET drive_file_id = ?, drive_file_url = ? WHERE id = ?",
                (created["id"], created.get("webViewLink", ""), st["statement_id"]),
            )
            uploaded_statements += 1

        for bill in bill_files:
            target_parent = ensure_subfolder(folder_id, bill["subfolder"].split("/"))
            media = MediaInMemoryUpload(base64.b64decode(bill["content_base64"]), mimetype=bill["mime_type"])
            created = (
                drive_service.files()
                .create(
                    body={"name": bill["filename"], "parents": [target_parent]},
                    media_body=media,
                    fields="id, webViewLink",
                )
                .execute()
            )
            conn.execute(
                "UPDATE transactions SET bill_drive_url = ? WHERE id = ?",
                (created.get("webViewLink", ""), bill["txn_id"]),
            )
            uploaded_bills += 1

    payload_data = _build_sheet_payload(conn)
    spreadsheet = sheets_service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
    existing_titles = {s["properties"]["title"]: s["properties"]["sheetId"] for s in spreadsheet.get("sheets", [])}

    add_requests = []
    for title in payload_data["sheets"].keys():
        if title not in existing_titles:
            add_requests.append({"addSheet": {"properties": {"title": title}}})
    if add_requests:
        sheets_service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id, body={"requests": add_requests}
        ).execute()

    for title, values in payload_data["sheets"].items():
        safe_title = f"'{title}'"
        sheets_service.spreadsheets().values().clear(
            spreadsheetId=spreadsheet_id, range=f"{safe_title}!A:Z"
        ).execute()
        sheets_service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"{safe_title}!A1",
            valueInputOption="USER_ENTERED",
            body={"values": values},
        ).execute()

    # Always upload full DB backup snapshot into Backups/AccountsFlow_Full_Backup.json
    bkp_parent = ensure_subfolder(folder_id, ["Backups"])
    q_bkp = f"name='AccountsFlow_Full_Backup.json' and '{bkp_parent}' in parents and trashed=false"
    old_bkps = drive_service.files().list(q=q_bkp, fields="files(id)").execute().get("files", [])
    bkp_bytes = json.dumps(export_backup_snapshot(conn), ensure_ascii=False).encode("utf-8")
    bkp_media = MediaInMemoryUpload(bkp_bytes, mimetype="application/json")
    if old_bkps:
        drive_service.files().update(fileId=old_bkps[0]["id"], media_body=bkp_media).execute()
    else:
        drive_service.files().create(
            body={"name": "AccountsFlow_Full_Backup.json", "parents": [bkp_parent]},
            media_body=bkp_media,
            fields="id",
        ).execute()

    return {
        "ok": True,
        "mode": "service_account",
        "message": f"Synced {payload_data['ledger_count']} transactions & backup to Google Sheets & Drive",
        "uploaded_statements": uploaded_statements,
        "uploaded_bills": uploaded_bills,
        "spreadsheet_id": spreadsheet_id,
        "spreadsheet_url": f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}",
        "folder_url": f"https://drive.google.com/drive/folders/{folder_id}",
    }
