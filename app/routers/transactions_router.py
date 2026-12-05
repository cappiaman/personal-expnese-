import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.auth import require_authorized_user, user_can_access_account
from app.config import BILLS_DIR
from app.database import db_session, log_audit, row_to_dict, utc_now_iso
from app.parser import detect_emi_details

router = APIRouter(prefix="/api/transactions", tags=["transactions"])


class TagTransactionRequest(BaseModel):
    tag_status: str = Field("tagged", pattern="^(tagged|skipped|untagged)$")
    classification: str = Field(
        "company_expense",
        pattern="^(company_expense|brother_advance|personal|transfer|business)$",
    )
    company_id: Optional[int] = None
    project_id: Optional[int] = None
    expense_type: Optional[str] = None
    description: Optional[str] = None
    payment_mode: Optional[str] = None
    bill_available: bool = False
    bill_number: Optional[str] = None
    notes: Optional[str] = None
    amount: Optional[float] = Field(None, gt=0)
    original_currency: Optional[str] = None
    original_amount: Optional[float] = Field(None, gt=0)
    exchange_rate: Optional[float] = Field(None, gt=0)
    save_rule: bool = False
    rule_pattern: Optional[str] = None


class BulkTagTransactionsRequest(BaseModel):
    txn_ids: List[int] = Field(..., min_length=1)
    tag_status: str = Field("tagged", pattern="^(tagged|skipped|untagged)$")
    classification: str = Field(
        "company_expense",
        pattern="^(company_expense|brother_advance|personal|transfer|business)$",
    )
    company_id: Optional[int] = None
    project_id: Optional[int] = None
    expense_type: Optional[str] = None
    description: Optional[str] = None
    payment_mode: Optional[str] = None
    bill_available: bool = False
    bill_number: Optional[str] = None
    save_rule: bool = False
    rule_pattern: Optional[str] = None


def _find_matching_rule(rules: List[Dict[str, Any]], txn: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    haystack = " ".join(
        filter(
            None,
            [txn.get("extracted_payee"), txn.get("raw_narration"), txn.get("upi_id")],
        )
    ).lower()
    for rule in rules:
        pattern = (rule.get("match_pattern") or "").strip().lower()
        if pattern and pattern in haystack:
            return rule
    return None


def _hydrate_transaction(txn: Dict[str, Any]) -> Dict[str, Any]:
    raw_extra = txn.get("extra_metadata_json")
    try:
        txn["extra_metadata"] = json.loads(raw_extra) if raw_extra else {}
    except Exception:
        txn["extra_metadata"] = {}
    return txn


@router.get("")
def list_transactions(
    statement_id: Optional[int] = None,
    bank_account_id: Optional[int] = None,
    account_kind: Optional[str] = None,
    tag_status: Optional[str] = None,
    classification: Optional[str] = None,
    company_id: Optional[int] = None,
    payment_mode: Optional[str] = None,
    bill_available: Optional[int] = None,
    search: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    user=Depends(require_authorized_user),
):
    clauses = ["1=1"]
    params: List[Any] = []

    if user["role"] != "admin" and user.get("allowed_accounts") is not None:
        allowed = user["allowed_accounts"]
        if not allowed:
            return {"transactions": [], "total": 0}
        placeholders = ",".join("?" for _ in allowed)
        clauses.append(f"t.bank_account_id IN ({placeholders})")
        params.extend(allowed)

    if statement_id is not None:
        clauses.append("t.statement_id = ?")
        params.append(statement_id)
    if bank_account_id is not None:
        if not user_can_access_account(user, bank_account_id):
            raise HTTPException(status_code=403, detail="Access denied.")
        clauses.append("t.bank_account_id = ?")
        params.append(bank_account_id)
    if account_kind:
        clauses.append("b.account_kind = ?")
        params.append(account_kind)
    if tag_status:
        clauses.append("t.tag_status = ?")
        params.append(tag_status)
    if classification:
        if classification == "business":
            clauses.append("t.classification IN ('company_expense', 'brother_advance', 'business')")
        else:
            clauses.append("t.classification = ?")
            params.append(classification)
    if company_id is not None:
        clauses.append("t.company_id = ?")
        params.append(company_id)
    if payment_mode:
        clauses.append("t.payment_mode = ?")
        params.append(payment_mode)
    if bill_available is not None:
        clauses.append("t.bill_available = ?")
        params.append(bill_available)
    if date_from:
        clauses.append("t.txn_date >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("t.txn_date <= ?")
        params.append(date_to)
    if search:
        like = f"%{search.strip()}%"
        clauses.append(
            "(t.raw_narration LIKE ? OR t.extracted_payee LIKE ? OR t.description LIKE ? "
            "OR t.reference_no LIKE ? OR t.upi_id LIKE ? OR t.company_name LIKE ? OR t.project_name LIKE ?)"
        )
        params.extend([like] * 7)

    where_sql = " AND ".join(clauses)
    safe_limit = min(max(limit, 1), 2000)
    safe_offset = max(offset, 0)

    with db_session() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id WHERE {where_sql}",
            params,
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT
                t.*,
                b.account_name,
                b.bank_name,
                b.account_kind,
                b.account_scope,
                b.default_company_id,
                s.filename AS statement_filename,
                u.name AS tagged_by_name
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            JOIN statements s ON s.id = t.statement_id
            LEFT JOIN users u ON u.id = t.tagged_by
            WHERE {where_sql}
            ORDER BY t.txn_date DESC, t.id DESC
            LIMIT ? OFFSET ?
            """,
            params + [safe_limit, safe_offset],
        ).fetchall()

    return {
        "transactions": [_hydrate_transaction(dict(r)) for r in rows],
        "total": total,
    }


@router.get("/queue")
def get_tagging_queue(
    statement_id: Optional[int] = None,
    bank_account_id: Optional[int] = None,
    include_skipped: bool = True,
    user=Depends(require_authorized_user),
):
    statuses = ["'untagged'", "'skipped'"] if include_skipped else ["'untagged'"]
    clauses = [f"t.tag_status IN ({','.join(statuses)})"]
    params: List[Any] = []

    if user["role"] != "admin" and user.get("allowed_accounts") is not None:
        allowed = user["allowed_accounts"]
        if not allowed:
            return {"queue": []}
        placeholders = ",".join("?" for _ in allowed)
        clauses.append(f"t.bank_account_id IN ({placeholders})")
        params.extend(allowed)

    if statement_id is not None:
        clauses.append("t.statement_id = ?")
        params.append(statement_id)
    if bank_account_id is not None:
        clauses.append("t.bank_account_id = ?")
        params.append(bank_account_id)

    where_sql = " AND ".join(clauses)
    with db_session() as conn:
        rows = conn.execute(
            f"""
            SELECT
                t.*,
                b.account_name,
                b.bank_name,
                b.account_kind,
                b.account_scope,
                b.default_company_id,
                s.filename AS statement_filename
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            JOIN statements s ON s.id = t.statement_id
            WHERE {where_sql}
            ORDER BY
                CASE t.tag_status WHEN 'untagged' THEN 0 ELSE 1 END,
                t.txn_date ASC,
                t.id ASC
            """,
            params,
        ).fetchall()
        rules = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.*, c.name AS company_name, p.name AS project_name
                FROM tagging_rules r
                LEFT JOIN companies c ON c.id = r.company_id
                LEFT JOIN projects p ON p.id = r.project_id
                ORDER BY r.id DESC
                """
            ).fetchall()
        ]

    queue = []
    for row in rows:
        item = _hydrate_transaction(dict(row))
        item["suggested_rule"] = _find_matching_rule(rules, item)
        queue.append(item)
    return {"queue": queue}


@router.get("/rules")
def list_rules(user=Depends(require_authorized_user)):
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT r.*, c.name AS company_name, p.name AS project_name
            FROM tagging_rules r
            LEFT JOIN companies c ON c.id = r.company_id
            LEFT JOIN projects p ON p.id = r.project_id
            ORDER BY r.id DESC
            """
        ).fetchall()
    return {"rules": [dict(r) for r in rows]}


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: int, user=Depends(require_authorized_user)):
    with db_session() as conn:
        conn.execute("DELETE FROM tagging_rules WHERE id = ?", (rule_id,))
    return {"ok": True}


def _resolve_tag_fields(conn, body) -> Dict[str, Any]:
    """Validate and resolve classification, company, project, and description fields."""
    norm_class = "company_expense" if body.classification == "business" else body.classification
    company_id = body.company_id
    project_id = body.project_id
    company_name = None
    project_name = None

    if norm_class == "personal":
        company_id = None
        project_id = None
        company_name = "Personal"
        project_name = "Personal"
    elif norm_class == "transfer":
        company_id = None
        project_id = None
        company_name = "Self / Contra"
        project_name = "Internal Transfer"
    else:
        if company_id:
            c_row = conn.execute("SELECT name FROM companies WHERE id = ?", (company_id,)).fetchone()
            company_name = c_row["name"] if c_row else None
        if project_id:
            p_row = conn.execute("SELECT name FROM projects WHERE id = ?", (project_id,)).fetchone()
            project_name = p_row["name"] if p_row else None

    if body.tag_status == "tagged":
        if norm_class in ("company_expense", "brother_advance") and not company_id:
            raise HTTPException(
                status_code=400,
                detail="Please select which Company this expense belongs to.",
            )
        if not (body.description or "").strip():
            raise HTTPException(
                status_code=400,
                detail="Please add a brief description for what this transaction is for.",
            )

    return {
        "norm_class": norm_class,
        "company_id": company_id,
        "company_name": company_name,
        "project_id": project_id,
        "project_name": project_name,
    }


def _save_rule_if_requested(conn, body, resolved: Dict[str, Any], fallback_pattern: str, user: Dict[str, Any], now: str) -> None:
    if not body.save_rule or body.tag_status != "tagged":
        return
    pattern = (body.rule_pattern or fallback_pattern or "").strip()
    if len(pattern) < 2:
        return
    conn.execute(
        """
        INSERT INTO tagging_rules (
            match_pattern, classification, company_id, project_id,
            expense_type, default_description, payment_mode, bill_available,
            created_by, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            pattern,
            resolved["norm_class"],
            resolved["company_id"],
            resolved["project_id"],
            (body.expense_type or "").strip() or None,
            (body.description or "").strip() or None,
            (body.payment_mode or "").strip() or None,
            1 if body.bill_available else 0,
            user["id"],
            now,
        ),
    )


class AutoDetectEmiRequest(BaseModel):
    bank_account_id: Optional[int] = None
    auto_tag_untagged: bool = True


@router.post("/auto-detect-emi")
def auto_detect_and_tag_emi(body: AutoDetectEmiRequest, user=Depends(require_authorized_user)):
    """Scan already-imported transactions for Credit Card EMI Principal/Extra/Tax/Charges and auto-tag them."""
    if body.bank_account_id is not None and not user_can_access_account(user, body.bank_account_id):
        raise HTTPException(status_code=403, detail="Access denied to this account.")

    now = utc_now_iso()
    scanned = 0
    detected = 0
    auto_tagged = 0

    with db_session() as conn:
        clauses = ["1=1"]
        params: List[Any] = []
        if user["role"] != "admin" and user.get("allowed_accounts") is not None:
            allowed = user["allowed_accounts"]
            if not allowed:
                return {"ok": True, "scanned_count": 0, "detected_count": 0, "tagged_count": 0}
            placeholders = ",".join("?" for _ in allowed)
            clauses.append(f"t.bank_account_id IN ({placeholders})")
            params.extend(allowed)
        if body.bank_account_id is not None:
            clauses.append("t.bank_account_id = ?")
            params.append(body.bank_account_id)

        rows = conn.execute(
            f"""
            SELECT t.*, b.account_kind, b.account_scope, b.default_company_id
            FROM transactions t
            JOIN bank_accounts b ON b.id = t.bank_account_id
            WHERE {' AND '.join(clauses)}
            """,
            params,
        ).fetchall()

        first_co = conn.execute("SELECT id, name FROM companies WHERE is_active = 1 ORDER BY id ASC LIMIT 1").fetchone()
        company_cache: Dict[int, Optional[str]] = {}

        for row in rows:
            scanned += 1
            info = detect_emi_details(row["raw_narration"] or "", row["account_kind"] or "bank_account")
            comp = info["emi_component"]
            if not comp:
                continue
            detected += 1
            plan = info["emi_plan"]

            should_tag = bool(body.auto_tag_untagged and row["tag_status"] != "tagged" and row["classification"] != "transfer")
            if should_tag:
                cls = "personal" if row["account_scope"] == "personal" else (row["classification"] or "company_expense")
                cid = row["company_id"]
                cname = row["company_name"]
                if cls == "personal":
                    cid, cname = None, "Personal"
                elif not cid:
                    cid = row["default_company_id"] or (first_co["id"] if first_co else None)
                    if cid:
                        if cid not in company_cache:
                            crow = conn.execute("SELECT name FROM companies WHERE id = ?", (cid,)).fetchone()
                            company_cache[cid] = crow["name"] if crow else None
                        cname = company_cache[cid]

                new_mode = "Card" if (row["account_kind"] == "credit_card") else (row["payment_mode"] or "Card")
                conn.execute(
                    """
                    UPDATE transactions
                    SET emi_component = ?,
                        emi_plan = ?,
                        tag_status = 'tagged',
                        classification = ?,
                        company_id = ?,
                        company_name = ?,
                        expense_type = COALESCE(NULLIF(expense_type, ''), ?),
                        description = COALESCE(NULLIF(description, ''), ?),
                        payment_mode = ?,
                        tagged_by = COALESCE(tagged_by, ?),
                        tagged_at = COALESCE(tagged_at, ?),
                        synced_to_sheet = 0
                    WHERE id = ?
                    """,
                    (
                        comp,
                        plan,
                        cls,
                        cid,
                        cname,
                        info["auto_expense_type"],
                        info["auto_description"],
                        new_mode,
                        user["id"],
                        now,
                        row["id"],
                    ),
                )
                auto_tagged += 1
            else:
                conn.execute(
                    "UPDATE transactions SET emi_component = ?, emi_plan = ? WHERE id = ?",
                    (comp, plan, row["id"]),
                )

        log_audit(conn, user["id"], user["email"], "emi_auto_detected", f"scanned={scanned}, detected={detected}, tagged={auto_tagged}")
    return {
        "ok": True,
        "scanned_count": scanned,
        "detected_count": detected,
        "tagged_count": auto_tagged,
    }


@router.post("/bulk-tag")
def bulk_tag_transactions(body: BulkTagTransactionsRequest, user=Depends(require_authorized_user)):
    """Apply the same tag, bucket, company/project, description, and rule across multiple matching transactions."""
    now = utc_now_iso()
    updated_count = 0
    first_payee = ""

    with db_session() as conn:
        resolved = _resolve_tag_fields(conn, body)
        for tid in body.txn_ids:
            txn = conn.execute("SELECT * FROM transactions WHERE id = ?", (tid,)).fetchone()
            if not txn:
                continue
            if not user_can_access_account(user, txn["bank_account_id"]):
                raise HTTPException(status_code=403, detail="Access denied to one or more transactions.")
            if not first_payee:
                first_payee = txn["extracted_payee"] or ""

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
                    body.tag_status,
                    resolved["norm_class"],
                    resolved["company_id"],
                    resolved["company_name"],
                    resolved["project_id"],
                    resolved["project_name"],
                    (body.expense_type or "").strip() or None,
                    (body.description or "").strip() or None,
                    (body.payment_mode or txn["payment_mode"] or "Other").strip(),
                    1 if body.bill_available else 0,
                    (body.bill_number or "").strip() or None,
                    user["id"],
                    now,
                    tid,
                ),
            )
            updated_count += 1

        _save_rule_if_requested(conn, body, resolved, first_payee, user, now)
        log_audit(
            conn,
            user["id"],
            user["email"],
            "transactions_bulk_tagged",
            f"count={updated_count}, class={resolved['norm_class']}, desc={(body.description or '')[:80]}",
        )
    return {"ok": True, "updated_count": updated_count}


@router.patch("/{txn_id}")
def tag_transaction(txn_id: int, body: TagTransactionRequest, user=Depends(require_authorized_user)):
    now = utc_now_iso()
    with db_session() as conn:
        txn = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        if not txn:
            raise HTTPException(status_code=404, detail="Transaction not found.")
        if not user_can_access_account(user, txn["bank_account_id"]):
            raise HTTPException(status_code=403, detail="Access denied to this account.")

        resolved = _resolve_tag_fields(conn, body)

        new_amount = round(float(body.amount), 2) if body.amount is not None else txn["amount"]
        new_orig_cur = (body.original_currency or txn["original_currency"] or "INR").strip().upper()
        new_orig_amt = round(float(body.original_amount), 2) if body.original_amount is not None else (txn["original_amount"] or new_amount)
        if body.exchange_rate is not None:
            new_fx_rate = round(float(body.exchange_rate), 6)
        elif new_orig_amt and new_orig_amt > 0 and new_orig_cur != "INR":
            new_fx_rate = round(new_amount / new_orig_amt, 6)
        else:
            new_fx_rate = txn["exchange_rate"] if txn["exchange_rate"] is not None else 1.0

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
                notes = ?,
                amount = ?,
                original_currency = ?,
                original_amount = ?,
                exchange_rate = ?,
                tagged_by = ?,
                tagged_at = ?,
                synced_to_sheet = 0
            WHERE id = ?
            """,
            (
                body.tag_status,
                resolved["norm_class"],
                resolved["company_id"],
                resolved["company_name"],
                resolved["project_id"],
                resolved["project_name"],
                (body.expense_type or "").strip() or None,
                (body.description or "").strip() or None,
                (body.payment_mode or txn["payment_mode"] or "Other").strip(),
                1 if body.bill_available else 0,
                (body.bill_number or "").strip() or None,
                (body.notes or "").strip() or None,
                new_amount,
                new_orig_cur,
                new_orig_amt,
                new_fx_rate,
                user["id"],
                now,
                txn_id,
            ),
        )

        _save_rule_if_requested(conn, body, resolved, txn["extracted_payee"] or "", user, now)

        log_audit(
            conn,
            user["id"],
            user["email"],
            "transaction_tagged",
            f"txn_id={txn_id}, status={body.tag_status}, class={resolved['norm_class']}, company={resolved['company_name']}, mode={body.payment_mode}",
        )

        updated = row_to_dict(
            conn.execute(
                """
                SELECT t.*, b.account_name, b.bank_name, b.account_scope, s.filename AS statement_filename, u.name AS tagged_by_name
                FROM transactions t
                JOIN bank_accounts b ON b.id = t.bank_account_id
                JOIN statements s ON s.id = t.statement_id
                LEFT JOIN users u ON u.id = t.tagged_by
                WHERE t.id = ?
                """,
                (txn_id,),
            ).fetchone()
        )
    return {"transaction": _hydrate_transaction(updated)}


@router.delete("/{txn_id}")
def delete_transaction(txn_id: int, user=Depends(require_authorized_user)):
    with db_session() as conn:
        txn = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        if not txn:
            raise HTTPException(status_code=404, detail="Transaction not found.")
        if not user_can_access_account(user, txn["bank_account_id"]):
            raise HTTPException(status_code=403, detail="Access denied to this account.")

        bill_path = txn["bill_file_path"]
        conn.execute("DELETE FROM transactions WHERE id = ?", (txn_id,))
        log_audit(
            conn,
            user["id"],
            user["email"],
            "transaction_deleted",
            f"txn_id={txn_id}, date={txn['txn_date']}, amount={txn['amount']}",
        )

    if bill_path:
        try:
            Path(bill_path).unlink(missing_ok=True)
        except Exception:
            pass
    return {"ok": True}


@router.post("/{txn_id}/bill")
async def upload_bill(
    txn_id: int,
    file: UploadFile = File(...),
    user=Depends(require_authorized_user),
):
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Empty bill file.")
    if len(raw_bytes) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Bill file exceeds 15 MB limit.")

    original_name = Path(file.filename or "bill.pdf").name
    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", original_name)

    with db_session() as conn:
        txn = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        if not txn:
            raise HTTPException(status_code=404, detail="Transaction not found.")
        if not user_can_access_account(user, txn["bank_account_id"]):
            raise HTTPException(status_code=403, detail="Access denied.")

        stored_path = BILLS_DIR / f"txn_{txn_id}_{safe_name}"
        stored_path.write_bytes(raw_bytes)

        conn.execute(
            """
            UPDATE transactions
            SET bill_available = 1, bill_file_path = ?, bill_drive_url = NULL, synced_to_sheet = 0
            WHERE id = ?
            """,
            (str(stored_path), txn_id),
        )
        log_audit(conn, user["id"], user["email"], "bill_uploaded", f"txn_id={txn_id}, file={original_name}")

    return {"ok": True, "bill_filename": original_name}


@router.get("/{txn_id}/bill")
def download_bill(txn_id: int, user=Depends(require_authorized_user)):
    with db_session() as conn:
        txn = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        if not txn:
            raise HTTPException(status_code=404, detail="Transaction not found.")
        if not user_can_access_account(user, txn["bank_account_id"]):
            raise HTTPException(status_code=403, detail="Access denied.")
        if not txn["bill_file_path"] or not Path(txn["bill_file_path"]).exists():
            raise HTTPException(status_code=404, detail="No bill file attached to this transaction.")
        path = Path(txn["bill_file_path"])
    return FileResponse(path, filename=path.name)
