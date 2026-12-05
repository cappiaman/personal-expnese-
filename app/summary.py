import sqlite3
from typing import Any, Dict, List, Optional

BUCKET_LABELS = {
    "company_expense": "Paid for Company Expense",
    "business": "Paid for Company Expense",
    "brother_advance": "Gave Brother for Company Expense",
    "personal": "Personal Expense",
    "transfer": "Income / Self Transfer",
}


def bucket_label(classification: Optional[str]) -> str:
    return BUCKET_LABELS.get((classification or "company_expense").lower(), "Paid for Company Expense")


def build_summary(
    conn: sqlite3.Connection,
    bank_account_id: Optional[int] = None,
    company_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    allowed_accounts: Optional[List[int]] = None,
    scope: str = "all",
) -> Dict[str, Any]:
    clauses = ["1=1"]
    params: List[Any] = []

    if allowed_accounts is not None:
        if not allowed_accounts:
            return _empty_summary()
        placeholders = ",".join("?" for _ in allowed_accounts)
        clauses.append(f"t.bank_account_id IN ({placeholders})")
        params.extend(allowed_accounts)

    if scope == "company":
        clauses.append("t.classification IN ('company_expense', 'brother_advance', 'business')")
    elif scope == "personal":
        clauses.append("t.classification = 'personal'")
    elif scope == "credit_card":
        clauses.append("b.account_kind = 'credit_card'")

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

    overview_row = conn.execute(
        f"""
        SELECT
            COUNT(*) AS total_count,
            SUM(CASE WHEN t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS tagged_count,
            SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count,
            SUM(CASE WHEN t.tag_status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count,
            COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credits,
            COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debits,
            COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS company_expense_debits,
            COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS company_expense_credits,
            SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS company_expense_count,
            COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS brother_advance_debits,
            COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS brother_advance_credits,
            SUM(CASE WHEN t.classification = 'brother_advance' AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS brother_advance_count,
            COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS business_debits,
            COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS business_credits,
            COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS personal_debits,
            COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS personal_credits,
            SUM(CASE WHEN t.classification = 'personal' AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS personal_count,
            COALESCE(SUM(CASE WHEN t.classification = 'transfer' THEN t.amount ELSE 0 END), 0) AS transfer_volume,
            SUM(CASE WHEN t.tag_status = 'tagged' AND t.bill_available = 1 THEN 1 ELSE 0 END) AS bills_available_count,
            SUM(CASE WHEN t.tag_status = 'tagged' AND t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'DEBIT' AND t.bill_available = 0 THEN 1 ELSE 0 END) AS business_bills_missing_count,
            COALESCE(SUM(CASE WHEN t.tag_status = 'tagged' AND t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'DEBIT' AND t.bill_available = 0 THEN t.amount ELSE 0 END), 0) AS business_bills_missing_amount,
            SUM(CASE WHEN t.synced_to_sheet = 1 THEN 1 ELSE 0 END) AS synced_count
        FROM transactions t
        JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE {where_sql}
        """,
        params,
    ).fetchone()

    overview = dict(overview_row) if overview_row else {}
    overview["net_cashflow"] = round(
        (overview.get("total_credits") or 0) - (overview.get("total_debits") or 0), 2
    )

    by_bucket_raw = conn.execute(
        f"""
        SELECT
            CASE WHEN t.classification = 'business' THEN 'company_expense' ELSE t.classification END AS bucket,
            COUNT(*) AS txn_count,
            COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
            COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
            SUM(CASE WHEN t.direction = 'DEBIT' AND t.bill_available = 1 AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS bills_yes,
            SUM(CASE WHEN t.direction = 'DEBIT' AND t.bill_available = 0 AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS bills_no
        FROM transactions t
        JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE {where_sql}
        GROUP BY bucket
        ORDER BY total_debit DESC
        """,
        params,
    ).fetchall()
    by_bucket = []
    for r in by_bucket_raw:
        item = dict(r)
        item["label"] = bucket_label(item["bucket"])
        by_bucket.append(item)

    by_company = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT
                COALESCE(t.company_name, CASE WHEN t.classification = 'personal' THEN 'Personal' ELSE 'Unassigned' END) AS company_name,
                CASE WHEN t.classification = 'business' THEN 'company_expense' ELSE t.classification END AS classification,
                COUNT(*) AS txn_count,
                COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
                SUM(CASE WHEN t.direction = 'DEBIT' AND t.bill_available = 0 AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS missing_bills
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            WHERE {where_sql}
            GROUP BY company_name, classification
            ORDER BY total_debit DESC, total_credit DESC
            """,
            params,
        ).fetchall()
    ]

    by_project = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT
                COALESCE(t.company_name, 'Personal / Unassigned') AS company_name,
                COALESCE(t.project_name, 'General / Unassigned') AS project_name,
                COUNT(*) AS txn_count,
                COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            WHERE {where_sql} AND t.tag_status = 'tagged'
            GROUP BY company_name, project_name
            ORDER BY total_debit DESC
            """,
            params,
        ).fetchall()
    ]

    by_expense_type = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT
                COALESCE(t.expense_type, 'Untagged') AS expense_type,
                COUNT(*) AS txn_count,
                COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
                COALESCE(SUM(CASE WHEN t.payment_mode = 'UPI' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS upi_debit,
                COALESCE(SUM(CASE WHEN t.payment_mode = 'Cash' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS cash_debit
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            WHERE {where_sql}
            GROUP BY expense_type
            ORDER BY total_debit DESC, txn_count DESC
            """,
            params,
        ).fetchall()
    ]

    by_payment_mode = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT
                COALESCE(t.payment_mode, t.detected_mode, 'Other') AS payment_mode,
                COUNT(*) AS txn_count,
                COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            WHERE {where_sql}
            GROUP BY payment_mode
            ORDER BY total_debit DESC, txn_count DESC
            """,
            params,
        ).fetchall()
    ]

    by_month = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT
                SUBSTR(t.txn_date, 1, 7) AS month,
                COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS company_expense_debit,
                COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS brother_advance_debit,
                COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS business_debit,
                COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS business_credit,
                COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS personal_debit,
                COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS personal_credit,
                COUNT(*) AS txn_count
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            WHERE {where_sql}
            GROUP BY month
            ORDER BY month ASC
            """,
            params,
        ).fetchall()
    ]

    by_account = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT
                b.id AS bank_account_id,
                b.account_name,
                b.bank_name,
                b.account_kind,
                b.account_scope,
                b.account_number_last4,
                COUNT(t.id) AS txn_count,
                SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count,
                COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
                COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS company_spend,
                COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS brother_spend,
                COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS personal_spend,
                COALESCE(SUM(CASE WHEN t.classification = 'transfer' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS cc_bills_or_transfers_paid,
                SUM(CASE WHEN t.tag_status = 'tagged' AND t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'DEBIT' AND t.bill_available = 0 THEN 1 ELSE 0 END) AS missing_bills
            FROM bank_accounts b
            LEFT JOIN transactions t ON t.bank_account_id = b.id AND ({where_sql})
            GROUP BY b.id
            ORDER BY b.id ASC
            """,
            params,
        ).fetchall()
    ]

    by_card = [a for a in by_account if a.get("account_kind") == "credit_card"]

    cc_bill_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT t.id, t.txn_date, t.amount, t.raw_narration, t.description, t.payment_mode,
                   t.direction, t.classification, b.account_name, b.bank_name, b.account_kind
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            WHERE {where_sql}
              AND (
                (t.direction = 'DEBIT' AND t.classification = 'transfer')
                OR (
                  b.account_kind = 'credit_card'
                  AND t.direction = 'CREDIT'
                  AND (
                    UPPER(t.raw_narration) LIKE '%PAYMENT%'
                    OR UPPER(t.raw_narration) LIKE '%CRED%'
                    OR UPPER(t.raw_narration) LIKE '%BBPS%'
                    OR UPPER(t.raw_narration) LIKE '%AUTOPAY%'
                    OR UPPER(t.raw_narration) LIKE '%BILLDESK%'
                    OR t.classification = 'transfer'
                  )
                )
              )
            ORDER BY t.txn_date DESC, t.id DESC
            LIMIT 80
            """,
            params,
        ).fetchall()
    ]

    # Separate bank/app-paid CC bill rows as well so Card section always sees "How They Were Paid" even under credit_card scope
    card_repayments = cc_bill_rows
    if scope == "credit_card":
        all_pay_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT t.id, t.txn_date, t.amount, t.raw_narration, t.description, t.payment_mode,
                       t.direction, t.classification, b.account_name, b.bank_name, b.account_kind
                FROM transactions t
                JOIN bank_accounts b ON b.id = t.bank_account_id
                WHERE (t.direction = 'DEBIT' AND t.classification = 'transfer')
                   OR (b.account_kind = 'credit_card' AND t.direction = 'CREDIT' AND (
                        UPPER(t.raw_narration) LIKE '%PAYMENT%'
                        OR UPPER(t.raw_narration) LIKE '%CRED%'
                        OR UPPER(t.raw_narration) LIKE '%BBPS%'
                        OR UPPER(t.raw_narration) LIKE '%AUTOPAY%'
                        OR t.classification = 'transfer'
                   ))
                ORDER BY t.txn_date DESC, t.id DESC
                LIMIT 80
                """
            ).fetchall()
        ]
        card_repayments = all_pay_rows

    emi_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT t.id, t.txn_date, t.amount, t.direction, t.raw_narration, t.description,
                   t.expense_type, t.classification, t.tag_status, t.emi_component, t.emi_plan,
                   t.bank_account_id, b.account_name, b.bank_name, b.account_kind
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            WHERE {where_sql}
              AND t.emi_component IN ('principal', 'interest', 'tax', 'charges')
            ORDER BY t.txn_date DESC, t.id DESC
            LIMIT 250
            """,
            params,
        ).fetchall()
    ]

    emi_buckets: Dict[str, Dict[str, Any]] = {
        "principal": {"count": 0, "amount": 0.0},
        "interest": {"count": 0, "amount": 0.0},
        "tax": {"count": 0, "amount": 0.0},
        "charges": {"count": 0, "amount": 0.0},
    }
    for er in emi_rows:
        comp = er.get("emi_component")
        if comp in emi_buckets and er.get("direction") == "DEBIT":
            emi_buckets[comp]["count"] += 1
            emi_buckets[comp]["amount"] = round(emi_buckets[comp]["amount"] + float(er.get("amount") or 0.0), 2)

    emi_summary = {
        "principal": emi_buckets["principal"],
        "interest": emi_buckets["interest"],
        "tax": emi_buckets["tax"],
        "charges": emi_buckets["charges"],
        "total_count": sum(b["count"] for b in emi_buckets.values()),
        "total_amount": round(sum(b["amount"] for b in emi_buckets.values()), 2),
        "items": emi_rows,
        "card_repayments": card_repayments,
    }

    return {
        "overview": overview,
        "by_bucket": by_bucket,
        "by_company": by_company,
        "by_project": by_project,
        "by_expense_type": by_expense_type,
        "by_payment_mode": by_payment_mode,
        "by_month": by_month,
        "by_account": by_account,
        "by_card": by_card,
        "cc_bill_payments": cc_bill_rows,
        "emi_summary": emi_summary,
    }


def _empty_summary() -> Dict[str, Any]:
    return {
        "overview": {
            "total_count": 0,
            "tagged_count": 0,
            "untagged_count": 0,
            "skipped_count": 0,
            "total_credits": 0.0,
            "total_debits": 0.0,
            "net_cashflow": 0.0,
            "company_expense_debits": 0.0,
            "company_expense_credits": 0.0,
            "company_expense_count": 0,
            "brother_advance_debits": 0.0,
            "brother_advance_credits": 0.0,
            "brother_advance_count": 0,
            "business_debits": 0.0,
            "business_credits": 0.0,
            "personal_debits": 0.0,
            "personal_credits": 0.0,
            "personal_count": 0,
            "transfer_volume": 0.0,
            "bills_available_count": 0,
            "business_bills_missing_count": 0,
            "business_bills_missing_amount": 0.0,
            "synced_count": 0,
        },
        "by_bucket": [],
        "by_company": [],
        "by_project": [],
        "by_expense_type": [],
        "by_payment_mode": [],
        "by_month": [],
        "by_account": [],
        "by_card": [],
        "cc_bill_payments": [],
        "emi_summary": {
            "principal": {"count": 0, "amount": 0.0},
            "interest": {"count": 0, "amount": 0.0},
            "tax": {"count": 0, "amount": 0.0},
            "charges": {"count": 0, "amount": 0.0},
            "total_count": 0,
            "total_amount": 0.0,
            "items": [],
            "card_repayments": [],
        },
    }
