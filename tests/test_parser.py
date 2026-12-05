import io
import json

import openpyxl

from app.parser import (
    _parse_pdf_text_lines,
    detect_statement_source_signals,
    extract_narration_intelligence,
    parse_bank_statement,
)


def test_narration_intelligence_upi_and_cash():
    upi = extract_narration_intelligence(
        "UPI/DR/412345678901/SWIGGY/YESB/swiggy@ybl/Lunch", "DEBIT"
    )
    assert upi["suggested_payment_mode"] == "UPI"
    assert upi["upi_id"] == "swiggy@ybl"
    assert upi["reference_no"] == "412345678901"
    assert upi["extracted_payee"] == "SWIGGY"

    cash = extract_narration_intelligence("ATM CASH WDL 051226 MUMBAI", "DEBIT")
    assert cash["suggested_payment_mode"] == "Cash"


def test_parse_csv_with_banner_and_extra_columns():
    csv_text = "\n".join(
        [
            "Bank Statement Export",
            "Account No: 1234567890",
            "",
            "Txn Date,Value Date,Narration,Chq / Ref No,Withdrawal Amt.,Deposit Amt.,Closing Balance,Branch",
            "01/12/2026,01/12/2026,UPI/DR/987654321012/AMAZON/ICIC/amazon@icici/Office supplies,,2500.00,,47500.00,Mumbai Main",
            "02/12/2026,02/12/2026,ATM CASH WDL OFFICE PETTY CASH,ATM001,1000.00,,46500.00,Andheri",
            "03/12/2026,03/12/2026,NEFT CR-HDFC0000123-ACME CLIENT LTD,UTR99887766,,50000.00,96500.00,Mumbai Main",
            "03/12/2026,03/12/2026,Closing Balance,,,,,",
        ]
    )
    ftype, txns = parse_bank_statement("hdfc_dec.csv", csv_text.encode("utf-8"), bank_account_id=1)
    assert ftype == "csv"
    assert len(txns) == 3

    assert txns[0]["txn_date"] == "2026-12-01"
    assert txns[0]["direction"] == "DEBIT"
    assert txns[0]["amount"] == 2500.0
    assert txns[0]["suggested_payment_mode"] == "UPI"
    assert txns[0]["upi_id"] == "amazon@icici"
    assert json.loads(txns[0]["extra_metadata_json"])["Branch"] == "Mumbai Main"

    assert txns[1]["suggested_payment_mode"] == "Cash"
    assert txns[2]["direction"] == "CREDIT"
    assert txns[2]["amount"] == 50000.0
    assert txns[2]["suggested_payment_mode"] == "Bank Transfer"


def test_parse_xlsx_statement():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Date", "Particulars", "Debit", "Credit", "Balance"])
    ws.append(["2026-12-04", "UPI/DR/111222333444/AIRTEL/airtel@ybl", 999.50, None, 19000.50])
    ws.append(["2026-12-05", "BY CASH DEPOSIT", None, 5000.00, 24000.50])
    buf = io.BytesIO()
    wb.save(buf)

    ftype, txns = parse_bank_statement("icici.xlsx", buf.getvalue(), bank_account_id=2)
    assert ftype == "xlsx"
    assert len(txns) == 2
    assert txns[0]["amount"] == 999.5
    assert txns[1]["direction"] == "CREDIT"
    assert txns[1]["suggested_payment_mode"] == "Cash"


def test_parse_paytm_excel_statement_skips_failed_and_pulls_utr():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(
        [
            "Date",
            "Time",
            "Transaction Details",
            "Other Transaction Details",
            "Your Account",
            "Amount",
            "UPI Ref No.",
            "Status",
        ]
    )
    ws.append(
        [
            "01/12/2026",
            "14:20:00",
            "Paid to Zomato",
            "zomato@okicici",
            "HDFC Bank - 1234",
            "-450.00",
            "412345678999",
            "SUCCESS",
        ]
    )
    ws.append(
        [
            "01/12/2026",
            "14:25:00",
            "Paid to Swiggy",
            "swiggy@ybl",
            "HDFC Bank - 1234",
            "-300.00",
            "412345678000",
            "FAILED",
        ]
    )
    buf = io.BytesIO()
    wb.save(buf)

    ftype, txns = parse_bank_statement("Paytm_UPI_Statement.xlsx", buf.getvalue(), bank_account_id=3)
    assert ftype == "xlsx"
    assert len(txns) == 1
    assert txns[0]["amount"] == 450.0
    assert txns[0]["direction"] == "DEBIT"
    assert txns[0]["reference_no"] == "412345678999"
    assert txns[0]["upi_id"] == "zomato@okicici"
    assert txns[0]["suggested_payment_mode"] == "UPI"


def test_detect_statement_source_signals_bank_card_paytm():
    bank_csv = (
        "HDFC Bank Savings Account Statement\n"
        "Account No: XXXX1111\n"
        "Date,Narration,Withdrawal Amt.,Deposit Amt.,Closing Balance\n"
        "01/12/2026,CRED CLUB CC BILL,5000.00,,50000.00\n"
    ).encode("utf-8")
    sig_bank = detect_statement_source_signals("hdfc_stmt.csv", bank_csv)
    assert sig_bank["detected_kind"] == "bank_account"
    assert sig_bank["detected_provider"] == "HDFC"
    assert sig_bank["primary_last4"] == "1111"

    card_csv = (
        "ICICI Bank Credit Card Statement\n"
        "Card No: XXXX XXXX XXXX 7777\n"
        "Date,Merchant,Debit,Credit\n"
        "02/12/2026,AMAZON,1200.00,\n"
    ).encode("utf-8")
    sig_card = detect_statement_source_signals("icici_coral.csv", card_csv)
    assert sig_card["detected_kind"] == "credit_card"
    assert sig_card["detected_provider"] == "ICICI"
    assert sig_card["primary_last4"] == "7777"


def test_credit_card_vnd_to_inr_and_dual_columns():
    # Case 1: Statement has BOTH Foreign VND & Billing INR columns
    dual_csv = (
        "Date,Merchant,Currency,Foreign Amount,Amount (INR)\n"
        "01/12/2026,GRAB HO CHI MINH,VND,250000,842.50\n"
        "02/12/2026,AMAZON INDIA,INR,1500,1500.00\n"
    ).encode("utf-8")
    _, txns1 = parse_bank_statement("hdfc_card.csv", dual_csv, bank_account_id=10, account_kind="credit_card")
    assert len(txns1) == 2
    assert txns1[0]["amount"] == 842.50
    assert txns1[0]["original_currency"] == "VND"
    assert txns1[0]["original_amount"] == 250000.0

    # Case 2: Statement ONLY lists VND without INR column -> auto-converts VND to INR
    vnd_only_csv = (
        "Date,Merchant,Currency,Amount\n"
        "03/12/2026,HIGHLANDS COFFEE VIETNAM,VND,500000\n"
    ).encode("utf-8")
    _, txns2 = parse_bank_statement("vietnam_card.csv", vnd_only_csv, bank_account_id=11, account_kind="credit_card")
    assert len(txns2) == 1
    assert txns2[0]["original_currency"] == "VND"
    assert txns2[0]["original_amount"] == 500000.0
    assert txns2[0]["amount"] == 1675.0  # 500000 * 0.00335

    # Case 3: PDF text line with "250,000.00 VND 842.50 DR" -> picks 842.50 INR, not 250,000!
    pdf_txns = _parse_pdf_text_lines(
        ["03/12/2026 GRAB VIETNAM 250,000.00 VND 842.50 DR"],
        bank_account_id=12,
        account_kind="credit_card",
    )
    assert len(pdf_txns) == 1
    assert pdf_txns[0]["amount"] == 842.50
    assert pdf_txns[0]["original_currency"] == "VND"
    assert pdf_txns[0]["original_amount"] == 250000.0
