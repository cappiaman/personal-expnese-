import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field

from app.auth import require_authorized_user, user_can_access_account
from app.config import STATEMENTS_DIR
from app.database import db_session, log_audit, row_to_dict, utc_now_iso
from app.parser import detect_emi_details, detect_statement_source_signals, parse_bank_statement
from app.summary import build_summary

router = APIRouter(prefix="/api", tags=["accounts-and-statements"])


class BankAccountCreate(BaseModel):
    account_name: str = Field(..., min_length=2, max_length=120)
    bank_name: str = Field(..., min_length=2, max_length=100)
    account_number_last4: Optional[str] = Field(None, max_length=8)
    account_kind: str = Field("bank_account", pattern="^(bank_account|credit_card|paytm|cred)$")
    account_scope: str = Field("mixed", pattern="^(business|personal|mixed)$")
    default_company_id: Optional[int] = None
    currency: str = Field("INR", max_length=8)


class BankAccountUpdate(BaseModel):
    account_name: Optional[str] = Field(None, min_length=2, max_length=120)
    bank_name: Optional[str] = Field(None, min_length=2, max_length=100)
    account_number_last4: Optional[str] = Field(None, max_length=8)
    account_kind: Optional[str] = Field(None, pattern="^(bank_account|credit_card|paytm|cred)$")
    account_scope: Optional[str] = Field(None, pattern="^(business|personal|mixed)$")
    default_company_id: Optional[int] = None


@router.get("/accounts")
def list_accounts(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    user=Depends(require_authorized_user),
):
    date_clauses = ["t.bank_account_id = b.id"]
    params = []
    if date_from:
        date_clauses.append("t.txn_date >= ?")
        params.append(date_from)
    if date_to:
        date_clauses.append("t.txn_date <= ?")
        params.append(date_to)
    join_cond = " AND ".join(date_clauses)

    with db_session() as conn:
        rows = conn.execute(
            f"""
            SELECT
                b.*,
                c.name AS default_company_name,
                (SELECT COUNT(*) FROM statements s WHERE s.bank_account_id = b.id) AS statement_count,
                COUNT(t.id) AS txn_count,
                SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count,
                COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
                COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS company_spend,
                COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS brother_spend,
                COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS personal_spend,
                COALESCE(SUM(CASE WHEN t.classification = 'transfer' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS cc_bills_or_transfers_paid
            FROM bank_accounts b
            LEFT JOIN companies c ON c.id = b.default_company_id
            LEFT JOIN transactions t ON {join_cond}
            GROUP BY b.id
            ORDER BY b.id ASC
            """,
            params,
        ).fetchall()

    accounts = [dict(r) for r in rows if user_can_access_account(user, r["id"])]
    return {"accounts": accounts}


@router.get("/accounts/{account_id}/detail")
def get_account_detail(
    account_id: int,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    user=Depends(require_authorized_user),
):
    if not user_can_access_account(user, account_id):
        raise HTTPException(status_code=403, detail="Access denied to this account.")

    with db_session() as conn:
        account = row_to_dict(
            conn.execute(
                """
                SELECT b.*, c.name AS default_company_name
                FROM bank_accounts b
                LEFT JOIN companies c ON c.id = b.default_company_id
                WHERE b.id = ?
                """,
                (account_id,),
            ).fetchone()
        )
        if not account:
            raise HTTPException(status_code=404, detail="Account or Card not found.")

        summary = build_summary(
            conn,
            bank_account_id=account_id,
            date_from=date_from,
            date_to=date_to,
        )

        statements = [
            dict(r)
            for r in conn.execute(
                """
                SELECT s.*, u.name AS uploaded_by_name,
                       COUNT(t.id) AS txn_count,
                       SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count
                FROM statements s
                LEFT JOIN users u ON u.id = s.uploaded_by
                LEFT JOIN transactions t ON t.statement_id = s.id
                WHERE s.bank_account_id = ?
                GROUP BY s.id
                ORDER BY s.uploaded_at DESC, s.id DESC
                """,
                (account_id,),
            ).fetchall()
        ]

        txn_clauses = ["t.bank_account_id = ?"]
        txn_params = [account_id]
        if date_from:
            txn_clauses.append("t.txn_date >= ?")
            txn_params.append(date_from)
        if date_to:
            txn_clauses.append("t.txn_date <= ?")
            txn_params.append(date_to)

        txns = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT t.*, b.account_name, b.bank_name, b.account_kind, b.account_scope,
                       s.filename AS statement_filename
                FROM transactions t
                JOIN bank_accounts b ON b.id = t.bank_account_id
                JOIN statements s ON s.id = t.statement_id
                WHERE {' AND '.join(txn_clauses)}
                ORDER BY t.txn_date DESC, t.id DESC
                LIMIT 300
                """,
                txn_params,
            ).fetchall()
        ]

        # Linked CC bill payments from Bank Accounts (for reconciliation)
        cc_clauses = ["t.direction = 'DEBIT'", "t.classification = 'transfer'"]
        cc_params = []
        if account["account_kind"] != "credit_card":
            cc_clauses.append("t.bank_account_id = ?")
            cc_params.append(account_id)
        else:
            cc_clauses.append("b.account_kind IN ('bank_account', 'cred')")
        if date_from:
            cc_clauses.append("t.txn_date >= ?")
            cc_params.append(date_from)
        if date_to:
            cc_clauses.append("t.txn_date <= ?")
            cc_params.append(date_to)

        related_cc_payments = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT t.id, t.txn_date, t.amount, t.raw_narration, t.description, t.payment_mode,
                       b.account_name, b.bank_name
                FROM transactions t
                JOIN bank_accounts b ON b.id = t.bank_account_id
                WHERE {' AND '.join(cc_clauses)}
                ORDER BY t.txn_date DESC
                LIMIT 50
                """,
                cc_params,
            ).fetchall()
        ]

    return {
        "account": account,
        "summary": summary,
        "statements": statements,
        "transactions": txns,
        "related_cc_payments": related_cc_payments,
    }


@router.post("/accounts", status_code=status.HTTP_201_CREATED)
def create_account(body: BankAccountCreate, user=Depends(require_authorized_user)):
    now = utc_now_iso()
    last4 = re.sub(r"\D", "", body.account_number_last4 or "")[-4:] or None
    with db_session() as conn:
        cur = conn.execute(
            """
            INSERT INTO bank_accounts (
                account_name, bank_name, account_number_last4, account_kind, account_scope,
                default_company_id, currency, created_by, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                body.account_name.strip(),
                body.bank_name.strip(),
                last4,
                body.account_kind,
                body.account_scope,
                body.default_company_id,
                body.currency.strip().upper(),
                user["id"],
                now,
            ),
        )
        account_id = cur.lastrowid
        log_audit(
            conn,
            user["id"],
            user["email"],
            "account_created",
            f"{body.account_name} ({body.account_kind} / {body.bank_name})",
        )
        account = row_to_dict(conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (account_id,)).fetchone())
    return {"account": account}


@router.patch("/accounts/{account_id}")
def update_account(account_id: int, body: BankAccountUpdate, user=Depends(require_authorized_user)):
    if not user_can_access_account(user, account_id):
        raise HTTPException(status_code=403, detail="You do not have access to this account.")
    with db_session() as conn:
        existing = conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (account_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Account not found.")
        last4 = (
            re.sub(r"\D", "", body.account_number_last4)[-4:]
            if body.account_number_last4 is not None
            else existing["account_number_last4"]
        )
        conn.execute(
            """
            UPDATE bank_accounts
            SET account_name = ?, bank_name = ?, account_number_last4 = ?,
                account_kind = ?, account_scope = ?, default_company_id = ?
            WHERE id = ?
            """,
            (
                (body.account_name or existing["account_name"]).strip(),
                (body.bank_name or existing["bank_name"]).strip(),
                last4,
                body.account_kind or existing["account_kind"],
                body.account_scope or existing["account_scope"],
                body.default_company_id if body.default_company_id is not None else existing["default_company_id"],
                account_id,
            ),
        )
        updated = row_to_dict(conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (account_id,)).fetchone())
    return {"account": updated}


@router.delete("/accounts/{account_id}")
def delete_account(account_id: int, user=Depends(require_authorized_user)):
    with db_session() as conn:
        existing = conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (account_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Account or Card not found.")
        if user["role"] != "admin" and existing["created_by"] != user["id"]:
            raise HTTPException(status_code=403, detail="Only Admin or the creator can delete this source.")

        stmt_paths = [
            r["stored_path"]
            for r in conn.execute("SELECT stored_path FROM statements WHERE bank_account_id = ?", (account_id,)).fetchall()
        ]
        bill_paths = [
            r["bill_file_path"]
            for r in conn.execute(
                "SELECT bill_file_path FROM transactions WHERE bank_account_id = ? AND bill_file_path IS NOT NULL",
                (account_id,),
            ).fetchall()
        ]
        conn.execute("DELETE FROM bank_accounts WHERE id = ?", (account_id,))
        log_audit(conn, user["id"], user["email"], "account_deleted", f"{existing['account_name']} ({existing['account_kind']})")

    for path_str in stmt_paths + bill_paths:
        if path_str:
            try:
                Path(path_str).unlink(missing_ok=True)
            except Exception:
                pass
    return {"ok": True}


@router.get("/statements")
def list_statements(bank_account_id: Optional[int] = None, user=Depends(require_authorized_user)):
    clauses = ["1=1"]
    params = []
    if bank_account_id is not None:
        if not user_can_access_account(user, bank_account_id):
            raise HTTPException(status_code=403, detail="Access denied to this account.")
        clauses.append("s.bank_account_id = ?")
        params.append(bank_account_id)

    where_sql = " AND ".join(clauses)
    with db_session() as conn:
        rows = conn.execute(
            f"""
            SELECT
                s.*,
                b.account_name,
                b.bank_name,
                b.account_kind,
                b.account_scope,
                u.name AS uploaded_by_name,
                COUNT(t.id) AS txn_count,
                SUM(CASE WHEN t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS tagged_count,
                SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count,
                SUM(CASE WHEN t.tag_status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count
            FROM statements s
            JOIN bank_accounts b ON b.id = s.bank_account_id
            LEFT JOIN users u ON u.id = s.uploaded_by
            LEFT JOIN transactions t ON t.statement_id = s.id
            WHERE {where_sql}
            GROUP BY s.id
            ORDER BY s.uploaded_at DESC, s.id DESC
            """,
            params,
        ).fetchall()
    statements = [dict(r) for r in rows if user_can_access_account(user, r["bank_account_id"])]
    return {"statements": statements}


class ReassignStatementRequest(BaseModel):
    bank_account_id: int


class RecalculateCurrencyRequest(BaseModel):
    currency_code: str = Field(..., min_length=3, max_length=6)
    exchange_rate: float = Field(..., gt=0)
    statement_id: Optional[int] = None
    only_unconverted: bool = False


@router.post("/accounts/{account_id}/recalculate-currency")
def recalculate_account_currency(
    account_id: int,
    body: RecalculateCurrencyRequest,
    user=Depends(require_authorized_user),
):
    if not user_can_access_account(user, account_id):
        raise HTTPException(status_code=403, detail="Access denied to this account.")
    cur_code = body.currency_code.strip().upper()
    with db_session() as conn:
        clauses = ["bank_account_id = ?"]
        params: List[Any] = [account_id]
        if body.statement_id is not None:
            clauses.append("statement_id = ?")
            params.append(body.statement_id)
        if body.only_unconverted:
            clauses.append("(original_currency = 'INR' OR original_currency = ?)")
            params.append(cur_code)

        rows = conn.execute(
            f"SELECT id, amount, original_currency, original_amount FROM transactions WHERE {' AND '.join(clauses)}",
            params,
        ).fetchall()

        updated = 0
        for r in rows:
            orig_amt = r["original_amount"] if (r["original_currency"] == cur_code and r["original_amount"]) else r["amount"]
            new_inr = round(float(orig_amt) * body.exchange_rate, 2)
            conn.execute(
                """
                UPDATE transactions
                SET amount = ?, original_currency = ?, original_amount = ?, exchange_rate = ?, synced_to_sheet = 0
                WHERE id = ?
                """,
                (new_inr, cur_code, round(float(orig_amt), 2), body.exchange_rate, r["id"]),
            )
            updated += 1

        log_audit(
            conn,
            user["id"],
            user["email"],
            "currency_recalculated",
            f"account_id={account_id}, currency={cur_code}, rate={body.exchange_rate}, updated={updated}",
        )
    return {"ok": True, "updated_count": updated, "currency_code": cur_code, "exchange_rate": body.exchange_rate}


def _resolve_account_from_signals(
    conn,
    user: Dict[str, Any],
    filename: str,
    signals: Dict[str, Any],
    auto_create_missing: bool = True,
) -> Tuple[Dict[str, Any], bool, str]:
    accounts = [
        dict(r)
        for r in conn.execute("SELECT * FROM bank_accounts ORDER BY id ASC").fetchall()
        if user_can_access_account(user, r["id"])
    ]

    best_account = None
    best_score = -999
    best_reasons: List[str] = []

    meta_lower = str(signals.get("combined_meta") or filename).lower()
    provider_lower = str(signals.get("detected_provider") or "").lower()
    last4_candidates = signals.get("last4_candidates") or []
    primary_last4 = signals.get("primary_last4")
    detected_kind = signals.get("detected_kind") or "bank_account"
    kind_reason = signals.get("kind_reason") or detected_kind
    suggested_name = signals.get("suggested_name") or filename

    for acc in accounts:
        score = 0
        reasons: List[str] = []
        acc_last4 = (acc.get("account_number_last4") or "").strip()
        acc_kind = acc.get("account_kind") or "bank_account"
        acc_bank = (acc.get("bank_name") or "").strip().lower()
        acc_name = (acc.get("account_name") or "").strip().lower()

        if acc_last4 and acc_last4 in last4_candidates:
            score += 100
            reasons.append(f"Matched last 4 digits ••••{acc_last4}")
        elif acc_last4 and primary_last4 and acc_last4 != primary_last4:
            score -= 60

        if acc_kind == detected_kind:
            score += 40
            reasons.append(f"Matched type ({acc_kind})")
        else:
            score -= 30

        if acc_bank and (acc_bank in meta_lower or (provider_lower and acc_bank == provider_lower)):
            score += 35
            reasons.append(f"Matched provider ({acc['bank_name']})")

        name_tokens = [tok for tok in re.split(r"\W+", acc_name) if len(tok) >= 3 and tok not in ("bank", "card", "account", "app")]
        matched_tokens = [tok for tok in name_tokens if tok in meta_lower]
        if matched_tokens:
            score += 20 * len(matched_tokens)
            reasons.append(f"Matched name ({', '.join(matched_tokens)})")

        if score > best_score:
            best_score = score
            best_account = acc
            best_reasons = reasons

    threshold = 40 if detected_kind in ("paytm", "cred") else 50
    if best_account and best_score >= threshold:
        return best_account, False, "; ".join(best_reasons) or kind_reason

    if not auto_create_missing:
        raise ValueError(
            f"Could not match '{filename}' ({suggested_name}) to an existing source."
        )

    now = utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO bank_accounts (
            account_name, bank_name, account_number_last4, account_kind, account_scope,
            default_company_id, currency, created_by, created_at
        )
        VALUES (?, ?, ?, ?, 'mixed', NULL, 'INR', ?, ?)
        """,
        (
            suggested_name,
            signals.get("detected_provider") or "Bank",
            primary_last4,
            detected_kind,
            user["id"],
            now,
        ),
    )
    new_id = cur.lastrowid
    new_acc = row_to_dict(conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (new_id,)).fetchone())
    log_audit(
        conn,
        user["id"],
        user["email"],
        "account_auto_created",
        f"{suggested_name} ({detected_kind})",
    )
    return new_acc, True, f"Auto-created from {kind_reason}"


def _resolve_or_create_account_for_file(
    conn,
    user: Dict[str, Any],
    filename: str,
    raw_bytes: bytes,
    auto_create_missing: bool = True,
) -> Tuple[Dict[str, Any], bool, str]:
    signals = detect_statement_source_signals(filename, raw_bytes)
    return _resolve_account_from_signals(conn, user, filename, signals, auto_create_missing)


def _store_and_insert_statement(
    conn,
    account: Dict[str, Any],
    original_name: str,
    file_type: str,
    file_hash: str,
    raw_bytes: Optional[bytes],
    parsed_txns: List[Dict[str, Any]],
    user: Dict[str, Any],
) -> Dict[str, Any]:
    bank_account_id = account["id"]
    if file_hash:
        dup_file = conn.execute(
            "SELECT id, filename, uploaded_at FROM statements WHERE bank_account_id = ? AND file_hash = ?",
            (bank_account_id, file_hash),
        ).fetchone()
        if dup_file:
            raise FileExistsError(
                f"Duplicate statement blocked: '{dup_file['filename']}' with identical contents was already uploaded to {account['account_name']} on {dup_file['uploaded_at'][:10]}."
            )

    if not parsed_txns:
        raise ValueError("No transactions were found in the uploaded statement.")

    source_kind = account.get("account_kind") or "bank_account"
    now = utc_now_iso()
    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", original_name)
    stored_path = STATEMENTS_DIR / f"{bank_account_id}_{now.replace(':', '-')}_{safe_name}"
    if raw_bytes:
        stored_path.write_bytes(raw_bytes)

    dates = sorted(t["txn_date"] for t in parsed_txns if t.get("txn_date"))
    period_start = dates[0] if dates else None
    period_end = dates[-1] if dates else None

    cur = conn.execute(
        """
        INSERT INTO statements (
            bank_account_id, filename, stored_path, file_type, file_hash,
            period_start, period_end, total_rows, imported_rows, duplicate_rows, cross_duplicate_rows,
            uploaded_by, uploaded_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?)
        """,
        (
            bank_account_id,
            original_name,
            str(stored_path),
            file_type,
            file_hash,
            period_start,
            period_end,
            len(parsed_txns),
            user["id"],
            now,
        ),
    )
    statement_id = cur.lastrowid

    base_default_class = "personal" if account.get("account_scope") == "personal" else "company_expense"
    imported = 0
    duplicates = 0
    cross_duplicates = 0
    occurrences: Dict[str, int] = {}

    for txn in parsed_txns:
        amount = round(float(txn.get("amount") or 0.0), 2)
        if amount <= 0:
            continue
        direction = txn.get("direction") or "DEBIT"
        txn_date = txn.get("txn_date") or now[:10]
        raw_narration = str(txn.get("raw_narration") or "Transaction")
        ref_no = (txn.get("reference_no") or "").strip()

        dedup_hash = txn.get("dedup_hash")
        if not dedup_hash:
            sig_key = f"{bank_account_id}|{txn_date}|{direction}|{amount:.2f}|{(ref_no or raw_narration.lower())[:120]}"
            occurrences[sig_key] = occurrences.get(sig_key, 0) + 1
            dedup_hash = hashlib.sha256(f"{sig_key}#{occurrences[sig_key]}".encode("utf-8")).hexdigest()

        exists = conn.execute(
            "SELECT id FROM transactions WHERE dedup_hash = ?",
            (dedup_hash,),
        ).fetchone()
        if exists:
            duplicates += 1
            continue

        if len(ref_no) >= 8:
            cross_match = conn.execute(
                """
                SELECT id, bank_account_id, source_kind, merged_sources, extracted_payee, extra_metadata_json
                FROM transactions
                WHERE reference_no = ?
                  AND direction = ?
                  AND ABS(amount - ?) < 0.01
                  AND bank_account_id != ?
                  AND ABS(JULIANDAY(txn_date) - JULIANDAY(?)) <= 2
                LIMIT 1
                """,
                (ref_no, direction, amount, bank_account_id, txn_date),
            ).fetchone()
            if cross_match:
                cross_duplicates += 1
                existing_sources = [
                    s.strip()
                    for s in (cross_match["merged_sources"] or cross_match["source_kind"] or "").split(",")
                    if s.strip()
                ]
                if source_kind not in existing_sources:
                    existing_sources.append(source_kind)
                try:
                    merged_meta = json.loads(cross_match["extra_metadata_json"] or "{}")
                except Exception:
                    merged_meta = {}
                try:
                    new_meta = json.loads(txn.get("extra_metadata_json") or "{}")
                except Exception:
                    new_meta = {}
                merged_meta[f"matched_{source_kind}"] = new_meta
                better_payee = cross_match["extracted_payee"] or txn.get("extracted_payee")
                if source_kind in ("paytm", "cred") and txn.get("extracted_payee"):
                    better_payee = txn.get("extracted_payee")
                conn.execute(
                    """
                    UPDATE transactions
                    SET merged_sources = ?, extracted_payee = ?, extra_metadata_json = ?
                    WHERE id = ?
                    """,
                    (
                        ", ".join(existing_sources),
                        better_payee,
                        json.dumps(merged_meta, ensure_ascii=False),
                        cross_match["id"],
                    ),
                )
                continue

        suggested_mode = txn.get("suggested_payment_mode") or "Other"
        if source_kind == "credit_card" and suggested_mode not in ("UPI", "Card"):
            suggested_mode = "Card"
        elif source_kind == "paytm" and suggested_mode == "Other":
            suggested_mode = "UPI"

        init_class = "transfer" if txn.get("is_cc_bill_payment") else base_default_class

        emi_info = detect_emi_details(raw_narration, source_kind)
        emi_comp = txn.get("emi_component") or emi_info.get("emi_component")
        emi_plan = txn.get("emi_plan") or emi_info.get("emi_plan")

        init_status = "untagged"
        init_exp_type = None
        init_desc = None
        init_cid = None
        init_cname = None
        init_tagged_by = None
        init_tagged_at = None

        if emi_comp and init_class != "transfer":
            init_status = "tagged"
            init_exp_type = txn.get("auto_expense_type") or emi_info.get("auto_expense_type")
            init_desc = txn.get("auto_description") or emi_info.get("auto_description")
            init_tagged_by = user["id"]
            init_tagged_at = now
            if init_class == "personal":
                init_cname = "Personal"
            else:
                def_cid = account.get("default_company_id")
                if not def_cid:
                    co = conn.execute("SELECT id, name FROM companies WHERE is_active = 1 ORDER BY id ASC LIMIT 1").fetchone()
                    if co:
                        def_cid, init_cname = co["id"], co["name"]
                else:
                    co = conn.execute("SELECT name FROM companies WHERE id = ?", (def_cid,)).fetchone()
                    init_cname = co["name"] if co else None
                init_cid = def_cid

        conn.execute(
            """
            INSERT INTO transactions (
                statement_id, bank_account_id, source_kind, merged_sources,
                txn_date, value_date, raw_narration,
                direction, amount, original_currency, original_amount, exchange_rate,
                closing_balance, reference_no, upi_id,
                extracted_payee, detected_mode, extra_metadata_json, dedup_hash,
                tag_status, classification, company_id, company_name,
                expense_type, description, payment_mode,
                emi_component, emi_plan, tagged_by, tagged_at, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                statement_id,
                bank_account_id,
                source_kind,
                source_kind,
                txn_date,
                txn.get("value_date"),
                raw_narration,
                direction,
                amount,
                txn.get("original_currency", "INR"),
                txn.get("original_amount", amount),
                txn.get("exchange_rate", 1.0),
                txn.get("closing_balance"),
                ref_no or None,
                txn.get("upi_id"),
                txn.get("extracted_payee"),
                txn.get("detected_mode"),
                txn.get("extra_metadata_json") or "{}",
                dedup_hash,
                init_status,
                init_class,
                init_cid,
                init_cname,
                init_exp_type,
                init_desc,
                suggested_mode,
                emi_comp,
                emi_plan,
                init_tagged_by,
                init_tagged_at,
                now,
            ),
        )
        imported += 1

    conn.execute(
        "UPDATE statements SET imported_rows = ?, duplicate_rows = ?, cross_duplicate_rows = ? WHERE id = ?",
        (imported, duplicates, cross_duplicates, statement_id),
    )
    log_audit(
        conn,
        user["id"],
        user["email"],
        "statement_uploaded",
        f"file={original_name}, source={source_kind}, account={account['account_name']}, imported={imported}, dup={duplicates}, cross_dup={cross_duplicates}",
    )
    statement = row_to_dict(conn.execute("SELECT * FROM statements WHERE id = ?", (statement_id,)).fetchone())
    return {
        "statement": statement,
        "imported_count": imported,
        "duplicate_count": duplicates,
        "cross_duplicate_count": cross_duplicates,
        "total_parsed": len(parsed_txns),
    }


def _ingest_statement(
    conn,
    account: Dict[str, Any],
    original_name: str,
    raw_bytes: bytes,
    user: Dict[str, Any],
) -> Dict[str, Any]:
    bank_account_id = account["id"]
    file_hash = hashlib.sha256(raw_bytes).hexdigest()
    dup_file = conn.execute(
        "SELECT id, filename, uploaded_at FROM statements WHERE bank_account_id = ? AND file_hash = ?",
        (bank_account_id, file_hash),
    ).fetchone()
    if dup_file:
        raise FileExistsError(
            f"Duplicate statement blocked: '{dup_file['filename']}' with identical contents was already uploaded to {account['account_name']} on {dup_file['uploaded_at'][:10]}."
        )
    source_kind = account.get("account_kind") or "bank_account"
    file_type, parsed_txns = parse_bank_statement(original_name, raw_bytes, bank_account_id, account_kind=source_kind)
    return _store_and_insert_statement(conn, account, original_name, file_type, file_hash, raw_bytes, parsed_txns, user)


@router.post("/statements/upload", status_code=status.HTTP_201_CREATED)
async def upload_statement(
    bank_account_id: str = Form("auto"),
    auto_create_missing: bool = Form(True),
    file: UploadFile = File(...),
    user=Depends(require_authorized_user),
):
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(raw_bytes) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File exceeds 25 MB limit.")

    original_name = Path(file.filename or "statement.csv").name
    with db_session() as conn:
        auto_created = False
        match_reason = "Manually selected source"
        if bank_account_id.strip().lower() == "auto":
            try:
                account, auto_created, match_reason = _resolve_or_create_account_for_file(
                    conn, user, original_name, raw_bytes, auto_create_missing
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            acc_id = int(bank_account_id)
            if not user_can_access_account(user, acc_id):
                raise HTTPException(status_code=403, detail="You do not have access to this account.")
            account = row_to_dict(conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (acc_id,)).fetchone())
            if not account:
                raise HTTPException(status_code=404, detail="Account not found.")

        try:
            res = _ingest_statement(conn, account, original_name, raw_bytes, user)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    res["matched_account"] = account
    res["auto_created"] = auto_created
    res["match_reason"] = match_reason
    return res


@router.post("/statements/upload-batch", status_code=status.HTTP_201_CREATED)
async def upload_statement_batch(
    account_mode: str = Form("auto"),
    auto_create_missing: bool = Form(True),
    files: List[UploadFile] = File(...),
    user=Depends(require_authorized_user),
):
    if not files:
        raise HTTPException(status_code=400, detail="Please attach at least one statement file.")

    results: List[Dict[str, Any]] = []
    total_imported = 0
    total_duplicates = 0
    total_cross_duplicates = 0

    for up_file in files:
        original_name = Path(up_file.filename or "statement.csv").name
        raw_bytes = await up_file.read()
        if not raw_bytes:
            results.append({"filename": original_name, "status": "error", "error": "Empty file"})
            continue
        if len(raw_bytes) > 25 * 1024 * 1024:
            results.append({"filename": original_name, "status": "error", "error": "Exceeds 25 MB limit"})
            continue

        with db_session() as conn:
            try:
                auto_created = False
                match_reason = "Manually selected source"
                if account_mode.strip().lower() == "auto":
                    account, auto_created, match_reason = _resolve_or_create_account_for_file(
                        conn, user, original_name, raw_bytes, auto_create_missing
                    )
                else:
                    acc_id = int(account_mode)
                    if not user_can_access_account(user, acc_id):
                        raise PermissionError("Access denied to selected account")
                    account = row_to_dict(conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (acc_id,)).fetchone())
                    if not account:
                        raise ValueError("Selected source not found")

                res = _ingest_statement(conn, account, original_name, raw_bytes, user)
                total_imported += res["imported_count"]
                total_duplicates += res["duplicate_count"]
                total_cross_duplicates += res["cross_duplicate_count"]
                results.append(
                    {
                        "filename": original_name,
                        "status": "imported",
                        "statement_id": res["statement"]["id"],
                        "account_id": account["id"],
                        "account_name": account["account_name"],
                        "account_kind": account["account_kind"],
                        "auto_created": auto_created,
                        "match_reason": match_reason,
                        "imported_count": res["imported_count"],
                        "duplicate_count": res["duplicate_count"],
                        "cross_duplicate_count": res["cross_duplicate_count"],
                    }
                )
            except FileExistsError as exc:
                results.append(
                    {
                        "filename": original_name,
                        "status": "duplicate_file",
                        "account_id": account["id"] if "account" in locals() and account else None,
                        "account_name": account["account_name"] if "account" in locals() and account else "-",
                        "account_kind": account["account_kind"] if "account" in locals() and account else "bank_account",
                        "error": str(exc),
                        "imported_count": 0,
                        "duplicate_count": 0,
                        "cross_duplicate_count": 0,
                    }
                )
            except Exception as exc:
                results.append(
                    {
                        "filename": original_name,
                        "status": "error",
                        "error": str(exc),
                        "imported_count": 0,
                        "duplicate_count": 0,
                        "cross_duplicate_count": 0,
                    }
                )

    return {
        "results": results,
        "total_files": len(files),
        "total_imported": total_imported,
        "total_duplicates": total_duplicates,
        "total_cross_duplicates": total_cross_duplicates,
    }


class ParsedFilePayload(BaseModel):
    filename: str
    file_type: str = "csv"
    file_hash: str = ""
    base64_content: str = ""
    signals: Dict[str, Any] = Field(default_factory=dict)
    transactions: List[Dict[str, Any]] = Field(default_factory=list)


class ImportParsedBatchRequest(BaseModel):
    account_mode: str = "auto"
    auto_create_missing: bool = True
    files: List[ParsedFilePayload] = Field(default_factory=list)


@router.post("/statements/import-parsed-batch", status_code=status.HTTP_201_CREATED)
def import_parsed_batch(
    body: ImportParsedBatchRequest,
    user=Depends(require_authorized_user),
):
    """Ingest statement transactions already parsed client-side (CSV/Excel/PDF)."""
    if not body.files:
        raise HTTPException(status_code=400, detail="No statement files provided.")

    results: List[Dict[str, Any]] = []
    total_imported = 0
    total_duplicates = 0
    total_cross_duplicates = 0

    for item in body.files:
        original_name = Path(item.filename or "statement.csv").name
        if not item.transactions:
            results.append({
                "filename": original_name,
                "status": "error",
                "error": "No transactions parsed in file",
                "imported_count": 0,
                "duplicate_count": 0,
                "cross_duplicate_count": 0,
            })
            continue

        raw_bytes: Optional[bytes] = None
        if item.base64_content:
            try:
                raw_bytes = base64.b64decode(item.base64_content)
            except Exception:
                raw_bytes = None

        with db_session() as conn:
            account = None
            try:
                auto_created = False
                match_reason = "Manually selected source"
                if body.account_mode.strip().lower() == "auto":
                    account, auto_created, match_reason = _resolve_account_from_signals(
                        conn, user, original_name, item.signals or {}, body.auto_create_missing
                    )
                else:
                    acc_id = int(body.account_mode)
                    if not user_can_access_account(user, acc_id):
                        raise PermissionError("Access denied to selected account")
                    account = row_to_dict(conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (acc_id,)).fetchone())
                    if not account:
                        raise ValueError("Selected source not found")

                res = _store_and_insert_statement(
                    conn,
                    account,
                    original_name,
                    item.file_type or "csv",
                    item.file_hash or "",
                    raw_bytes,
                    item.transactions,
                    user,
                )
                total_imported += res["imported_count"]
                total_duplicates += res["duplicate_count"]
                total_cross_duplicates += res["cross_duplicate_count"]
                results.append({
                    "filename": original_name,
                    "status": "imported",
                    "statement_id": res["statement"]["id"],
                    "account_id": account["id"],
                    "account_name": account["account_name"],
                    "account_kind": account.get("account_kind") or "bank_account",
                    "auto_created": auto_created,
                    "match_reason": match_reason,
                    "imported_count": res["imported_count"],
                    "duplicate_count": res["duplicate_count"],
                    "cross_duplicate_count": res["cross_duplicate_count"],
                })
            except FileExistsError as exc:
                results.append({
                    "filename": original_name,
                    "status": "duplicate_file",
                    "account_id": account["id"] if account else None,
                    "account_name": account["account_name"] if account else "-",
                    "account_kind": (account.get("account_kind") if account else "bank_account") or "bank_account",
                    "error": str(exc),
                    "imported_count": 0,
                    "duplicate_count": 0,
                    "cross_duplicate_count": 0,
                })
            except Exception as exc:
                results.append({
                    "filename": original_name,
                    "status": "error",
                    "error": str(exc),
                    "imported_count": 0,
                    "duplicate_count": 0,
                    "cross_duplicate_count": 0,
                })

    return {
        "results": results,
        "total_files": len(body.files),
        "total_imported": total_imported,
        "total_duplicates": total_duplicates,
        "total_cross_duplicates": total_cross_duplicates,
    }


@router.patch("/statements/{statement_id}/account")
def reassign_statement_account(
    statement_id: int,
    body: ReassignStatementRequest,
    user=Depends(require_authorized_user),
):
    if not user_can_access_account(user, body.bank_account_id):
        raise HTTPException(status_code=403, detail="Access denied to target account.")
    with db_session() as conn:
        st = conn.execute("SELECT * FROM statements WHERE id = ?", (statement_id,)).fetchone()
        if not st:
            raise HTTPException(status_code=404, detail="Statement not found.")
        target = conn.execute("SELECT * FROM bank_accounts WHERE id = ?", (body.bank_account_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="Target account/card not found.")

        conn.execute(
            "UPDATE statements SET bank_account_id = ? WHERE id = ?",
            (body.bank_account_id, statement_id),
        )
        conn.execute(
            "UPDATE transactions SET bank_account_id = ?, source_kind = ?, synced_to_sheet = 0 WHERE statement_id = ?",
            (body.bank_account_id, target["account_kind"] or "bank_account", statement_id),
        )
        log_audit(
            conn,
            user["id"],
            user["email"],
            "statement_reassigned",
            f"statement_id={statement_id}, new_account={target['account_name']}",
        )
    return {"ok": True, "account_name": target["account_name"]}


@router.delete("/statements/{statement_id}")
def delete_statement(statement_id: int, user=Depends(require_authorized_user)):
    with db_session() as conn:
        st = conn.execute("SELECT * FROM statements WHERE id = ?", (statement_id,)).fetchone()
        if not st:
            raise HTTPException(status_code=404, detail="Statement not found.")
        if user["role"] != "admin" and st["uploaded_by"] != user["id"]:
            raise HTTPException(status_code=403, detail="Only Admin or the uploader can delete this statement.")
        conn.execute("DELETE FROM statements WHERE id = ?", (statement_id,))
        log_audit(conn, user["id"], user["email"], "statement_deleted", st["filename"])
    return {"ok": True}
