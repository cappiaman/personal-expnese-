from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from app.auth import require_admin, require_authorized_user
from app.database import (
    db_session,
    export_backup_snapshot,
    get_settings_dict,
    log_audit,
    restore_backup_snapshot,
    row_to_dict,
    utc_now_iso,
)

router = APIRouter(prefix="/api", tags=["admin-and-meta"])

APPS_SCRIPT_PATH = Path(__file__).resolve().parent.parent.parent / "google_apps_script" / "Code.gs"


class CompanyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    code: Optional[str] = Field(None, max_length=20)


class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    company_id: Optional[int] = None
    code: Optional[str] = Field(None, max_length=20)


class ExpenseTypeCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    kind: str = Field("expense", pattern="^(expense|income|personal|transfer)$")


class SettingsUpdate(BaseModel):
    organization_name: Optional[str] = None
    currency_symbol: Optional[str] = None
    google_sync_mode: Optional[str] = Field(None, pattern="^(apps_script|service_account|disabled)$")
    google_drive_folder_id: Optional[str] = None
    google_spreadsheet_id: Optional[str] = None
    apps_script_url: Optional[str] = None
    apps_script_secret: Optional[str] = None
    service_account_json: Optional[str] = None


@router.get("/meta/options")
def get_meta_options(user=Depends(require_authorized_user)):
    with db_session() as conn:
        companies = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM companies WHERE is_active = 1 ORDER BY name ASC"
            ).fetchall()
        ]
        projects = [
            dict(r)
            for r in conn.execute(
                """
                SELECT p.*, c.name AS company_name
                FROM projects p
                LEFT JOIN companies c ON c.id = p.company_id
                WHERE p.is_active = 1
                ORDER BY p.name ASC
                """
            ).fetchall()
        ]
        expense_types = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM expense_types WHERE is_active = 1 ORDER BY kind ASC, name ASC"
            ).fetchall()
        ]
        settings = get_settings_dict(conn)

    return {
        "companies": companies,
        "projects": projects,
        "expense_types": expense_types,
        "organization_name": settings.get("organization_name", "Company Accounts Hub"),
        "currency_symbol": settings.get("currency_symbol", "₹"),
        "google_configured": bool(
            settings.get("google_spreadsheet_id")
            and (settings.get("apps_script_url") or settings.get("service_account_json"))
        ),
        "last_sync_at": settings.get("last_sync_at", ""),
        "last_sync_status": settings.get("last_sync_status", ""),
    }


@router.post("/admin/companies", status_code=status.HTTP_201_CREATED)
def create_company(body: CompanyCreate, admin=Depends(require_admin)):
    now = utc_now_iso()
    with db_session() as conn:
        existing = conn.execute("SELECT id FROM companies WHERE LOWER(name) = LOWER(?)", (body.name.strip(),)).fetchone()
        if existing:
            conn.execute("UPDATE companies SET is_active = 1, code = COALESCE(?, code) WHERE id = ?", (body.code, existing["id"]))
            cid = existing["id"]
        else:
            cur = conn.execute(
                "INSERT INTO companies (name, code, is_active, created_at) VALUES (?, ?, 1, ?)",
                (body.name.strip(), (body.code or "").strip().upper() or None, now),
            )
            cid = cur.lastrowid
        log_audit(conn, admin["id"], admin["email"], "company_saved", body.name.strip())
        company = row_to_dict(conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone())
    return {"company": company}


@router.delete("/admin/companies/{company_id}")
def deactivate_company(company_id: int, admin=Depends(require_admin)):
    with db_session() as conn:
        conn.execute("UPDATE companies SET is_active = 0 WHERE id = ?", (company_id,))
        log_audit(conn, admin["id"], admin["email"], "company_deactivated", f"id={company_id}")
    return {"ok": True}


@router.post("/admin/projects", status_code=status.HTTP_201_CREATED)
def create_project(body: ProjectCreate, admin=Depends(require_admin)):
    now = utc_now_iso()
    with db_session() as conn:
        cur = conn.execute(
            "INSERT INTO projects (company_id, name, code, is_active, created_at) VALUES (?, ?, ?, 1, ?)",
            (body.company_id, body.name.strip(), (body.code or "").strip().upper() or None, now),
        )
        pid = cur.lastrowid
        log_audit(conn, admin["id"], admin["email"], "project_created", body.name.strip())
        project = row_to_dict(conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone())
    return {"project": project}


@router.delete("/admin/projects/{project_id}")
def deactivate_project(project_id: int, admin=Depends(require_admin)):
    with db_session() as conn:
        conn.execute("UPDATE projects SET is_active = 0 WHERE id = ?", (project_id,))
        log_audit(conn, admin["id"], admin["email"], "project_deactivated", f"id={project_id}")
    return {"ok": True}


@router.post("/admin/expense-types", status_code=status.HTTP_201_CREATED)
def create_expense_type(body: ExpenseTypeCreate, admin=Depends(require_admin)):
    with db_session() as conn:
        existing = conn.execute(
            "SELECT id FROM expense_types WHERE LOWER(name) = LOWER(?)", (body.name.strip(),)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE expense_types SET is_active = 1, kind = ? WHERE id = ?",
                (body.kind, existing["id"]),
            )
            eid = existing["id"]
        else:
            cur = conn.execute(
                "INSERT INTO expense_types (name, kind, is_active) VALUES (?, ?, 1)",
                (body.name.strip(), body.kind),
            )
            eid = cur.lastrowid
        item = row_to_dict(conn.execute("SELECT * FROM expense_types WHERE id = ?", (eid,)).fetchone())
    return {"expense_type": item}


@router.delete("/admin/expense-types/{type_id}")
def deactivate_expense_type(type_id: int, admin=Depends(require_admin)):
    with db_session() as conn:
        conn.execute("UPDATE expense_types SET is_active = 0 WHERE id = ?", (type_id,))
    return {"ok": True}


@router.get("/admin/settings")
def get_admin_settings(admin=Depends(require_admin)):
    with db_session() as conn:
        settings = get_settings_dict(conn)
    has_sa = bool(settings.get("service_account_json"))
    settings["service_account_json"] = "Configured (hidden for security)" if has_sa else ""
    settings["has_service_account"] = has_sa
    settings["has_apps_script_secret"] = bool(settings.get("apps_script_secret"))
    if settings.get("apps_script_secret"):
        settings["apps_script_secret"] = "••••••••"
    return {"settings": settings}


@router.put("/admin/settings")
def update_admin_settings(body: SettingsUpdate, admin=Depends(require_admin)):
    updates = body.model_dump(exclude_none=True)
    with db_session() as conn:
        for key, value in updates.items():
            if key == "apps_script_secret" and value == "••••••••":
                continue
            if key == "service_account_json" and value == "Configured (hidden for security)":
                continue
            conn.execute(
                "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                (key, str(value).strip()),
            )
        log_audit(conn, admin["id"], admin["email"], "settings_updated", ", ".join(updates.keys()))
    return {"ok": True}


@router.get("/admin/apps-script")
def get_apps_script_template(admin=Depends(require_admin)):
    code = APPS_SCRIPT_PATH.read_text(encoding="utf-8") if APPS_SCRIPT_PATH.exists() else ""
    return {"code": code}


@router.get("/admin/audit-logs")
def get_audit_logs(limit: int = 100, admin=Depends(require_admin)):
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?",
            (min(max(limit, 1), 300),),
        ).fetchall()
    return {"logs": [dict(r) for r in rows]}


@router.get("/admin/backup-json")
def download_backup_json(admin=Depends(require_admin)):
    import json

    with db_session() as conn:
        snap = export_backup_snapshot(conn)
        log_audit(conn, admin["id"], admin["email"], "backup_exported", "json_snapshot")
    return Response(
        content=json.dumps(snap, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="AccountsFlow_Full_Backup.json"'},
    )


class RestoreBackupRequest(BaseModel):
    tables: Dict[str, Any]


@router.post("/admin/restore-json")
def upload_restore_json(body: RestoreBackupRequest, admin=Depends(require_admin)):
    with db_session() as conn:
        try:
            res = restore_backup_snapshot(conn, {"tables": body.tables})
            log_audit(conn, admin["id"], admin["email"], "backup_restored", str(res.get("restored", {}))[:200])
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Restore failed: {exc}") from exc
    return res
