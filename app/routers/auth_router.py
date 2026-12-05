import json
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.auth import (
    create_access_token,
    get_current_user,
    hash_password,
    parse_allowed_accounts,
    require_admin,
    verify_password,
)
from app.config import INITIAL_ADMIN_EMAIL
from app.database import db_session, log_audit, row_to_dict, utc_now_iso

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=4, max_length=150)
    password: str = Field(..., min_length=6, max_length=128)


class LoginRequest(BaseModel):
    email: str
    password: str


class UpdateUserRequest(BaseModel):
    status: Optional[str] = Field(None, pattern="^(pending|active|rejected|suspended)$")
    role: Optional[str] = Field(None, pattern="^(admin|member)$")
    allowed_accounts: Optional[List[int]] = None
    clear_account_restriction: Optional[bool] = False


@router.get("/bootstrap")
def auth_bootstrap():
    with db_session() as conn:
        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    return {"has_users": user_count > 0}


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest):
    email = body.email.strip().lower()
    if "@" not in email or "." not in email:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    now = utc_now_iso()
    with db_session() as conn:
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="An account with this email already exists.")

        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        is_first_admin = user_count == 0 or (INITIAL_ADMIN_EMAIL and email == INITIAL_ADMIN_EMAIL)

        role = "admin" if is_first_admin else "member"
        user_status = "active" if is_first_admin else "pending"
        approved_at = now if is_first_admin else None

        cur = conn.execute(
            """
            INSERT INTO users (name, email, password_hash, role, status, created_at, approved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (body.name.strip(), email, hash_password(body.password), role, user_status, now, approved_at),
        )
        user_id = cur.lastrowid
        log_audit(
            conn,
            user_id,
            email,
            "user_registered",
            f"role={role}, status={user_status}",
        )
        user = row_to_dict(
            conn.execute(
                "SELECT id, name, email, role, status, allowed_account_ids, created_at, approved_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        )

    user["allowed_accounts"] = None
    token = create_access_token(user["id"], user["email"], user["role"])
    return {
        "token": token,
        "user": user,
        "message": (
            "Admin account created and activated."
            if is_first_admin
            else "Account created! Waiting for Admin authorization before you can access company accounts."
        ),
    }


@router.post("/login")
def login(body: LoginRequest):
    email = body.email.strip().lower()
    with db_session() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not row or not verify_password(body.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid email or password.")
        user = row_to_dict(row)
        user.pop("password_hash", None)
        user["allowed_accounts"] = parse_allowed_accounts(user.get("allowed_account_ids"))
        log_audit(conn, user["id"], user["email"], "user_login", f"status={user['status']}")

    token = create_access_token(user["id"], user["email"], user["role"])
    return {"token": token, "user": user}


@router.get("/me")
def me(user=Depends(get_current_user)):
    return {"user": user}


@router.get("/users")
def list_users(admin=Depends(require_admin)):
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT u.id, u.name, u.email, u.role, u.status, u.allowed_account_ids, u.created_at, u.approved_at,
                   a.name AS approved_by_name
            FROM users u
            LEFT JOIN users a ON a.id = u.approved_by
            ORDER BY
                CASE u.status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 WHEN 'suspended' THEN 2 ELSE 3 END,
                u.created_at DESC
            """
        ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        item["allowed_accounts"] = parse_allowed_accounts(item.get("allowed_account_ids"))
        result.append(item)
    return {"users": result}


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UpdateUserRequest, admin=Depends(require_admin)):
    with db_session() as conn:
        target = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="User not found.")

        if user_id == admin["id"] and body.status and body.status != "active":
            raise HTTPException(status_code=400, detail="Admin cannot deactivate their own account.")
        if user_id == admin["id"] and body.role and body.role != "admin":
            raise HTTPException(status_code=400, detail="Admin cannot demote themselves.")

        new_status = body.status or target["status"]
        new_role = body.role or target["role"]
        allowed_json = target["allowed_account_ids"]
        if body.clear_account_restriction:
            allowed_json = None
        elif body.allowed_accounts is not None:
            allowed_json = json.dumps(body.allowed_accounts)

        approved_by = target["approved_by"]
        approved_at = target["approved_at"]
        if new_status == "active" and target["status"] != "active":
            approved_by = admin["id"]
            approved_at = utc_now_iso()

        conn.execute(
            """
            UPDATE users
            SET status = ?, role = ?, allowed_account_ids = ?, approved_by = ?, approved_at = ?
            WHERE id = ?
            """,
            (new_status, new_role, allowed_json, approved_by, approved_at, user_id),
        )
        log_audit(
            conn,
            admin["id"],
            admin["email"],
            "user_updated",
            f"target={target['email']}, status={new_status}, role={new_role}",
        )
        updated = row_to_dict(
            conn.execute(
                "SELECT id, name, email, role, status, allowed_account_ids, created_at, approved_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        )
    updated["allowed_accounts"] = parse_allowed_accounts(updated.get("allowed_account_ids"))
    return {"user": updated}
