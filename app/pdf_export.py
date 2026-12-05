import io
import sqlite3
from typing import Any, Dict, List, Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.database import get_settings_dict, utc_now_iso
from app.summary import bucket_label, build_summary


def _fmt_inr(val: Any, currency: str = "Rs.") -> str:
    try:
        num = float(val or 0)
    except (TypeError, ValueError):
        num = 0.0
    return f"{currency} {num:,.2f}"


def _p(text: Any, style: ParagraphStyle) -> Paragraph:
    safe = (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return Paragraph(safe, style)


def _fetch_filtered_ledger(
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
        SELECT t.*, b.account_name, b.bank_name, s.filename AS statement_filename
        FROM transactions t
        JOIN bank_accounts b ON b.id = t.bank_account_id
        JOIN statements s ON s.id = t.statement_id
        WHERE {where_sql}
        ORDER BY t.txn_date ASC, t.id ASC
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def _styled_table(data: List[List[Any]], col_widths: List[float], right_cols: Optional[List[int]] = None) -> Table:
    tbl = Table(data, colWidths=col_widths, repeatRows=1)
    style_cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 8.5),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
        ("TOPPADDING", (0, 0), (-1, 0), 6),
        ("FONTSIZE", (0, 1), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 1), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 4),
    ]
    for c in (right_cols or []):
        style_cmds.append(("ALIGN", (c, 0), (c, -1), "RIGHT"))
    tbl.setStyle(TableStyle(style_cmds))
    return tbl


def build_ca_pdf_bytes(
    conn: sqlite3.Connection,
    statement_id: Optional[int] = None,
    bank_account_id: Optional[int] = None,
    company_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> bytes:
    settings = get_settings_dict(conn)
    org_name = settings.get("organization_name", "AccountsFlow") or "AccountsFlow"
    raw_sym = settings.get("currency_symbol", "₹")
    # Helvetica does not carry the ₹ glyph reliably across all PDF viewers; use Rs.
    cur = "Rs." if raw_sym == "₹" else raw_sym

    summary = build_summary(
        conn,
        bank_account_id=bank_account_id,
        company_id=company_id,
        date_from=date_from,
        date_to=date_to,
    )
    ledger = _fetch_filtered_ledger(
        conn,
        statement_id=statement_id,
        bank_account_id=bank_account_id,
        company_id=company_id,
        date_from=date_from,
        date_to=date_to,
    )
    ov = summary["overview"]

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"{org_name} — CA Accounting Report",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("CATitle", parent=styles["Heading1"], fontSize=16, textColor=colors.HexColor("#0F172A"), spaceAfter=3)
    sub_style = ParagraphStyle("CASub", parent=styles["Normal"], fontSize=9, textColor=colors.HexColor("#475569"), spaceAfter=10)
    h2_style = ParagraphStyle("CAH2", parent=styles["Heading2"], fontSize=11.5, textColor=colors.HexColor("#0F172A"), spaceBefore=10, spaceAfter=5)
    cell_style = ParagraphStyle("CACell", parent=styles["Normal"], fontSize=7.8, leading=10, textColor=colors.HexColor("#1E293B"))

    elements: List[Any] = []
    elements.append(Paragraph(f"{org_name} — Chartered Accountant (CA) Statement Report", title_style))
    scope_bits = [f"Generated: {utc_now_iso()[:19].replace('T', ' ')} UTC"]
    if date_from or date_to:
        scope_bits.append(f"Period: {date_from or 'Start'} to {date_to or 'Present'}")
    scope_bits.append(f"Transactions: {len(ledger)} (Tagged: {ov.get('tagged_count', 0)}, Untagged: {ov.get('untagged_count', 0)})")
    elements.append(Paragraph(" | ".join(scope_bits), sub_style))

    # 1. CA 3-Bucket Executive Summary
    elements.append(Paragraph("1. Executive Summary by Transaction Category (3-Bucket Classification)", h2_style))
    bucket_rows = [
        ["Category / Accounting Treatment", "Txns", "Total Outflow (Debit)", "Total Inflow (Credit)", "CA Accounting Note"],
        [
            "Paid for Company Expense",
            str(ov.get("company_expense_count", 0)),
            _fmt_inr(ov.get("company_expense_debits", 0), cur),
            _fmt_inr(ov.get("company_expense_credits", 0), cur),
            "Direct company expenses paid via personal/company bank (Reimbursable / P&L)",
        ],
        [
            "Gave Brother for Company Expense",
            str(ov.get("brother_advance_count", 0)),
            _fmt_inr(ov.get("brother_advance_debits", 0), cur),
            _fmt_inr(ov.get("brother_advance_credits", 0), cur),
            "Imprest / Advance given to brother for company expenses",
        ],
        [
            "Personal Expense",
            str(ov.get("personal_count", 0)),
            _fmt_inr(ov.get("personal_debits", 0), cur),
            _fmt_inr(ov.get("personal_credits", 0), cur),
            "Personal transactions (Exclude from company P&L / Capital Drawings)",
        ],
        [
            "Missing Business Bills (Company + Brother)",
            str(ov.get("business_bills_missing_count", 0)),
            _fmt_inr(ov.get("business_bills_missing_amount", 0), cur),
            "-",
            "Business debits marked Bill Available = No (Follow up for invoices)",
        ],
    ]
    elements.append(_styled_table(bucket_rows, [68 * mm, 16 * mm, 38 * mm, 38 * mm, 113 * mm], right_cols=[1, 2, 3]))

    # 2. Company & Payment Mode Breakdown
    elements.append(Paragraph("2. Company-Wise Breakdown", h2_style))
    co_rows = [["Company", "Classification", "Txns", "Outflow (Debit)", "Inflow (Credit)", "Missing Bills"]]
    for c in summary["by_company"]:
        co_rows.append([
            _p(c["company_name"], cell_style),
            _p(bucket_label(c["classification"]), cell_style),
            str(c["txn_count"]),
            _fmt_inr(c["total_debit"], cur),
            _fmt_inr(c["total_credit"], cur),
            str(c["missing_bills"]),
        ])
    if len(co_rows) == 1:
        co_rows.append(["No data", "-", "0", _fmt_inr(0, cur), _fmt_inr(0, cur), "0"])
    elements.append(_styled_table(co_rows, [58 * mm, 64 * mm, 18 * mm, 42 * mm, 42 * mm, 49 * mm], right_cols=[2, 3, 4, 5]))

    elements.append(Paragraph("3. Payment Mode Summary (Cash vs UPI vs Bank)", h2_style))
    mode_rows = [["Payment Mode", "Txns", "Total Outflow (Debit)", "Total Inflow (Credit)"]]
    for m in summary["by_payment_mode"]:
        mode_rows.append([
            _p(m["payment_mode"], cell_style),
            str(m["txn_count"]),
            _fmt_inr(m["total_debit"], cur),
            _fmt_inr(m["total_credit"], cur),
        ])
    if len(mode_rows) == 1:
        mode_rows.append(["No data", "0", _fmt_inr(0, cur), _fmt_inr(0, cur)])
    elements.append(_styled_table(mode_rows, [90 * mm, 35 * mm, 74 * mm, 74 * mm], right_cols=[1, 2, 3]))

    def add_ledger_section(section_title: str, rows: List[Dict[str, Any]]) -> None:
        elements.append(Spacer(1, 4 * mm))
        elements.append(Paragraph(section_title, h2_style))
        tbl_rows = [["ID", "Date", "Account", "Company / Project", "Expense Type", "Description / Purpose", "Paid By", "Bill", "Debit", "Credit"]]
        for r in rows:
            co_proj = (
                "Personal"
                if r.get("classification") == "personal"
                else f"{r.get('company_name') or '-'}" + (f" / {r['project_name']}" if r.get("project_name") else "")
            )
            bill_txt = f"Yes ({r['bill_number']})" if r.get("bill_available") and r.get("bill_number") else ("Yes" if r.get("bill_available") else "No")
            debit_txt = _fmt_inr(r["amount"], cur) if r["direction"] == "DEBIT" else "-"
            credit_txt = _fmt_inr(r["amount"], cur) if r["direction"] == "CREDIT" else "-"
            tbl_rows.append([
                str(r["id"]),
                r["txn_date"],
                _p(r["account_name"], cell_style),
                _p(co_proj, cell_style),
                _p(r.get("expense_type") or "-", cell_style),
                _p(r.get("description") or r.get("extracted_payee") or r["raw_narration"][:60], cell_style),
                _p(r.get("payment_mode") or r.get("detected_mode") or "-", cell_style),
                _p(bill_txt, cell_style),
                debit_txt,
                credit_txt,
            ])
        if len(tbl_rows) == 1:
            tbl_rows.append(["-", "-", "No transactions in this category", "-", "-", "-", "-", "-", "-", "-"])
        elements.append(
            _styled_table(
                tbl_rows,
                [12 * mm, 20 * mm, 30 * mm, 38 * mm, 30 * mm, 55 * mm, 21 * mm, 17 * mm, 25 * mm, 25 * mm],
                right_cols=[0, 8, 9],
            )
        )

    company_rows = [r for r in ledger if r.get("classification") in ("company_expense", "business")]
    brother_rows = [r for r in ledger if r.get("classification") == "brother_advance"]
    personal_rows = [r for r in ledger if r.get("classification") == "personal"]
    missing_bill_rows = [
        r for r in ledger
        if r.get("classification") in ("company_expense", "brother_advance", "business")
        and r.get("direction") == "DEBIT"
        and not r.get("bill_available")
        and r.get("tag_status") == "tagged"
    ]

    add_ledger_section("4. Paid for Company Expense (Direct Company Schedule)", company_rows)
    add_ledger_section("5. Gave Brother for Company Expense (Brother Advance / Imprest Schedule)", brother_rows)
    add_ledger_section("6. Missing Business Bills Schedule", missing_bill_rows)
    add_ledger_section("7. Personal Expense Schedule (Exclude from Company Books)", personal_rows)

    def _draw_footer(canvas, doc_obj):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#64748B"))
        canvas.drawString(12 * mm, 8 * mm, f"{org_name} — Prepared for Chartered Accountant Review")
        canvas.drawRightString(landscape(A4)[0] - 12 * mm, 8 * mm, f"Page {doc_obj.page}")
        canvas.restoreState()

    doc.build(elements, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return buf.getvalue()
