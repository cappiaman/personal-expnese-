from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel

from app.auth import require_admin, require_authorized_user
from app.database import DEFAULT_APPS_SCRIPT_URL, DEFAULT_DRIVE_FOLDER_ID, db_session, get_settings_dict, log_audit
from app.google_sync import (
    apply_parsed_excel_rows,
    build_clean_excel_bytes,
    import_edited_excel,
    restore_from_google,
    sync_to_google,
)
from app.pdf_export import build_ca_pdf_bytes
from app.summary import build_summary

router = APIRouter(prefix="/api", tags=["summary-and-sync"])


class ImportParsedExcelRequest(BaseModel):
    rows: List[Dict[str, Any]] = []
    auto_sync_google: bool = False


@router.get("/summary")
def get_summary(
    bank_account_id: Optional[int] = None,
    company_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    scope: str = "all",
    user=Depends(require_authorized_user),
):
    allowed = None if user["role"] == "admin" else user.get("allowed_accounts")
    with db_session() as conn:
        summary = build_summary(
            conn,
            bank_account_id=bank_account_id,
            company_id=company_id,
            date_from=date_from,
            date_to=date_to,
            allowed_accounts=allowed,
            scope=scope,
        )
    return summary


@router.get("/sync/export-excel")
def export_clean_excel(
    statement_id: Optional[int] = None,
    bank_account_id: Optional[int] = None,
    company_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    user=Depends(require_authorized_user),
):
    with db_session() as conn:
        data = build_clean_excel_bytes(
            conn,
            statement_id=statement_id,
            bank_account_id=bank_account_id,
            company_id=company_id,
            date_from=date_from,
            date_to=date_to,
        )
        log_audit(conn, user["id"], user["email"], "excel_exported", f"bytes={len(data)}")
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="AccountsFlow_CA_Report.xlsx"'},
    )


@router.get("/sync/export-pdf")
def export_clean_pdf(
    statement_id: Optional[int] = None,
    bank_account_id: Optional[int] = None,
    company_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    user=Depends(require_authorized_user),
):
    with db_session() as conn:
        data = build_ca_pdf_bytes(
            conn,
            statement_id=statement_id,
            bank_account_id=bank_account_id,
            company_id=company_id,
            date_from=date_from,
            date_to=date_to,
        )
        log_audit(conn, user["id"], user["email"], "pdf_exported", f"bytes={len(data)}")
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="AccountsFlow_CA_Report.pdf"'},
    )


def _maybe_auto_sync_google(conn, auto_sync_google: bool):
    if not auto_sync_google:
        return None, None
    settings = get_settings_dict(conn)
    configured = bool(
        settings.get("google_sync_mode") != "disabled"
        and (settings.get("apps_script_url") or settings.get("service_account_json"))
    )
    if not configured:
        return None, None
    try:
        return sync_to_google(conn, include_files=True), None
    except Exception as exc:
        return None, str(exc)


@router.post("/sync/import-excel")
async def reupload_edited_excel(
    file: UploadFile = File(...),
    auto_sync_google: bool = Form(True),
    user=Depends(require_authorized_user),
):
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded Excel file is empty.")

    with db_session() as conn:
        try:
            result = import_edited_excel(conn, raw_bytes, user)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not read Excel workbook: {exc}") from exc
        google_sync_result, google_sync_error = _maybe_auto_sync_google(conn, auto_sync_google)

    result["google_sync_result"] = google_sync_result
    result["google_sync_error"] = google_sync_error
    return result


@router.post("/sync/import-parsed-excel")
def reupload_parsed_excel(
    body: ImportParsedExcelRequest,
    user=Depends(require_authorized_user),
):
    with db_session() as conn:
        result = apply_parsed_excel_rows(conn, body.rows, user)
        google_sync_result, google_sync_error = _maybe_auto_sync_google(conn, body.auto_sync_google)
    result["google_sync_result"] = google_sync_result
    result["google_sync_error"] = google_sync_error
    return result


@router.post("/sync/google")
def trigger_google_sync(
    include_files: bool = True,
    phase: str = "all",
    user=Depends(require_authorized_user),
):
    with db_session() as conn:
        try:
            result = sync_to_google(conn, include_files=include_files, phase=phase)
            log_audit(conn, user["id"], user["email"], "google_sync", result.get("message", "OK"))
        except Exception as exc:
            log_audit(conn, user["id"], user["email"], "google_sync_failed", str(exc)[:240])
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.post("/sync/test")
def test_google_connection(admin=Depends(require_admin)):
    with db_session() as conn:
        settings = get_settings_dict(conn)

    mode = settings.get("google_sync_mode", "apps_script")
    if mode == "apps_script":
        url = (settings.get("apps_script_url") or DEFAULT_APPS_SCRIPT_URL).strip()
        folder_id = (settings.get("google_drive_folder_id") or DEFAULT_DRIVE_FOLDER_ID).strip()
        try:
            with httpx.Client(timeout=25.0, follow_redirects=True) as client:
                resp = client.post(
                    url,
                    json={"action": "ping", "secret": settings.get("apps_script_secret", ""), "folderId": folder_id},
                )
            data = resp.json()
            if not data.get("ok"):
                raise HTTPException(status_code=400, detail=data.get("error", "Ping failed"))
            return {"ok": True, "message": data.get("message", "Connected!")}
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Connection test failed: {exc}") from exc

    if mode == "service_account":
        if not settings.get("service_account_json"):
            raise HTTPException(status_code=400, detail="Service Account JSON is not configured.")
        return {"ok": True, "message": "Service Account JSON is saved. Run Sync Now to verify Drive/Sheet permissions."}

    raise HTTPException(status_code=400, detail="Google Sync is currently disabled.")


@router.post("/sync/restore-from-google")
def restore_workspace_from_google(admin=Depends(require_admin)):
    with db_session() as conn:
        try:
            res = restore_from_google(conn)
            log_audit(conn, admin["id"], admin["email"], "google_restore", str(res.get("restored", {}))[:200])
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return res
