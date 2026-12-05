import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional

from app.config import DB_PATH

DEFAULT_DRIVE_FOLDER_ID = "1jMuTAE25-zPk0D2SN02jG3svLHfdS9mI"
DEFAULT_SPREADSHEET_ID = "1ADh2nzdS4z8w6gUpxfKloh7P-7qulSO_cFjBiJVmlyY"
DEFAULT_APPS_SCRIPT_URL = "https://script.google.com/macros/s/AKfycbyVu6IzgcvKsympM9oCLgN-JL-SgaD-4jFjY9S2dGjgpOpYNkRx9KWFYKmIBaVH3htY/exec"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def db_session() -> Iterator[sqlite3.Connection]:
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with db_session() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'member',
                status TEXT NOT NULL DEFAULT 'pending',
                allowed_account_ids TEXT,
                created_at TEXT NOT NULL,
                approved_by INTEGER,
                approved_at TEXT
            );

            CREATE TABLE IF NOT EXISTS companies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                code TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
                name TEXT NOT NULL,
                code TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS expense_types (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL DEFAULT 'expense',
                is_active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS bank_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_name TEXT NOT NULL,
                bank_name TEXT NOT NULL,
                account_number_last4 TEXT,
                account_kind TEXT NOT NULL DEFAULT 'bank_account',
                account_scope TEXT NOT NULL DEFAULT 'mixed',
                default_company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
                currency TEXT NOT NULL DEFAULT 'INR',
                created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS statements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bank_account_id INTEGER NOT NULL REFERENCES bank_accounts(id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                file_type TEXT NOT NULL,
                file_hash TEXT,
                period_start TEXT,
                period_end TEXT,
                total_rows INTEGER NOT NULL DEFAULT 0,
                imported_rows INTEGER NOT NULL DEFAULT 0,
                duplicate_rows INTEGER NOT NULL DEFAULT 0,
                cross_duplicate_rows INTEGER NOT NULL DEFAULT 0,
                drive_file_id TEXT,
                drive_file_url TEXT,
                uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                uploaded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                statement_id INTEGER NOT NULL REFERENCES statements(id) ON DELETE CASCADE,
                bank_account_id INTEGER NOT NULL REFERENCES bank_accounts(id) ON DELETE CASCADE,
                source_kind TEXT NOT NULL DEFAULT 'bank_account',
                merged_sources TEXT,
                txn_date TEXT NOT NULL,
                value_date TEXT,
                raw_narration TEXT NOT NULL,
                direction TEXT NOT NULL,
                amount REAL NOT NULL,
                original_currency TEXT NOT NULL DEFAULT 'INR',
                original_amount REAL,
                exchange_rate REAL DEFAULT 1.0,
                closing_balance REAL,
                reference_no TEXT,
                upi_id TEXT,
                extracted_payee TEXT,
                detected_mode TEXT,
                extra_metadata_json TEXT,
                dedup_hash TEXT UNIQUE NOT NULL,
                tag_status TEXT NOT NULL DEFAULT 'untagged',
                classification TEXT NOT NULL DEFAULT 'company_expense',
                company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
                company_name TEXT,
                project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
                project_name TEXT,
                expense_type TEXT,
                description TEXT,
                payment_mode TEXT,
                bill_available INTEGER NOT NULL DEFAULT 0,
                bill_number TEXT,
                bill_file_path TEXT,
                bill_drive_url TEXT,
                notes TEXT,
                tagged_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                tagged_at TEXT,
                synced_to_sheet INTEGER NOT NULL DEFAULT 0,
                synced_at TEXT,
                emi_component TEXT,
                emi_plan TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_txn_status ON transactions(tag_status);
            CREATE INDEX IF NOT EXISTS idx_txn_date ON transactions(txn_date);
            CREATE INDEX IF NOT EXISTS idx_txn_account ON transactions(bank_account_id);
            CREATE INDEX IF NOT EXISTS idx_txn_statement ON transactions(statement_id);
            CREATE INDEX IF NOT EXISTS idx_txn_company ON transactions(company_id);

            CREATE TABLE IF NOT EXISTS tagging_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_pattern TEXT NOT NULL,
                classification TEXT NOT NULL DEFAULT 'company_expense',
                company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
                project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
                expense_type TEXT,
                default_description TEXT,
                payment_mode TEXT,
                bill_available INTEGER NOT NULL DEFAULT 0,
                created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                user_email TEXT,
                action TEXT NOT NULL,
                details TEXT,
                created_at TEXT NOT NULL
            );
            """
        )
        _ensure_migrations(conn)
        _seed_defaults(conn)


def _ensure_migrations(conn: sqlite3.Connection) -> None:
    migrations = [
        ("bank_accounts", "account_kind", "TEXT NOT NULL DEFAULT 'bank_account'"),
        ("statements", "file_hash", "TEXT"),
        ("statements", "cross_duplicate_rows", "INTEGER NOT NULL DEFAULT 0"),
        ("transactions", "source_kind", "TEXT NOT NULL DEFAULT 'bank_account'"),
        ("transactions", "merged_sources", "TEXT"),
        ("transactions", "original_currency", "TEXT NOT NULL DEFAULT 'INR'"),
        ("transactions", "original_amount", "REAL"),
        ("transactions", "exchange_rate", "REAL DEFAULT 1.0"),
        ("transactions", "emi_component", "TEXT"),
        ("transactions", "emi_plan", "TEXT"),
    ]
    for table, col, col_def in migrations:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")


def _seed_defaults(conn: sqlite3.Connection) -> None:
    now = utc_now_iso()

    default_expense_types = [
        ("Vendor / Supplier Payment", "expense"),
        ("Travel & Conveyance", "expense"),
        ("Office Supplies & Admin", "expense"),
        ("Software & Subscriptions", "expense"),
        ("Salary / Payroll / Wages", "expense"),
        ("Contractor / Freelancer", "expense"),
        ("Marketing & Advertising", "expense"),
        ("Rent & Utilities", "expense"),
        ("Food & Hospitality", "expense"),
        ("Fuel & Logistics", "expense"),
        ("Equipment & Assets", "expense"),
        ("Taxes / GST / Compliance", "expense"),
        ("Bank Charges & Interest", "expense"),
        ("EMI Principal Repayment", "expense"),
        ("EMI Interest / Extra", "expense"),
        ("Client Receipt / Revenue", "income"),
        ("Capital / Loan / Refund", "income"),
        ("Personal Expense", "personal"),
        ("Self / Contra Transfer", "transfer"),
    ]
    for name, kind in default_expense_types:
        conn.execute(
            "INSERT OR IGNORE INTO expense_types (name, kind, is_active) VALUES (?, ?, 1)",
            (name, kind),
        )

    existing_companies = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    if existing_companies == 0:
        conn.execute(
            "INSERT INTO companies (name, code, is_active, created_at) VALUES (?, ?, 1, ?)",
            ("Main Company", "MAIN", now),
        )

    existing_projects = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    if existing_projects == 0:
        conn.execute(
            "INSERT INTO projects (company_id, name, code, is_active, created_at) VALUES (NULL, ?, ?, 1, ?)",
            ("General Operations", "GEN", now),
        )

    env_defaults: Dict[str, str] = {
        "organization_name": "Company Accounts Hub",
        "currency_symbol": "₹",
        "google_sync_mode": os.getenv("GOOGLE_SYNC_MODE", "apps_script"),
        "google_drive_folder_id": os.getenv("GOOGLE_DRIVE_FOLDER_ID", DEFAULT_DRIVE_FOLDER_ID),
        "google_spreadsheet_id": os.getenv("GOOGLE_SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID),
        "apps_script_url": os.getenv("GOOGLE_APPS_SCRIPT_URL", DEFAULT_APPS_SCRIPT_URL),
        "apps_script_secret": os.getenv("GOOGLE_APPS_SCRIPT_SECRET", ""),
        "service_account_json": "",
        "last_sync_at": "",
        "last_sync_status": "",
    }
    for key, value in env_defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)",
            (key, value),
        )
    conn.execute(
        "UPDATE app_settings SET value = ? WHERE key = 'google_drive_folder_id' AND (value IS NULL OR TRIM(value) = '')",
        (DEFAULT_DRIVE_FOLDER_ID,),
    )
    conn.execute(
        "UPDATE app_settings SET value = ? WHERE key = 'google_spreadsheet_id' AND (value IS NULL OR TRIM(value) = '')",
        (DEFAULT_SPREADSHEET_ID,),
    )
    conn.execute(
        "UPDATE app_settings SET value = ? WHERE key = 'apps_script_url' AND (value IS NULL OR TRIM(value) = '')",
        (DEFAULT_APPS_SCRIPT_URL,),
    )


def log_audit(
    conn: sqlite3.Connection,
    user_id: Optional[int],
    user_email: Optional[str],
    action: str,
    details: str = "",
) -> None:
    conn.execute(
        "INSERT INTO audit_logs (user_id, user_email, action, details, created_at) VALUES (?, ?, ?, ?, ?)",
        (user_id, user_email, action, details, utc_now_iso()),
    )


def get_settings_dict(conn: sqlite3.Connection) -> Dict[str, str]:
    rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    return {r["key"]: (r["value"] or "") for r in rows}


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return dict(row)


BACKUP_TABLES: List[str] = [
    "users",
    "companies",
    "projects",
    "expense_types",
    "bank_accounts",
    "statements",
    "transactions",
    "tagging_rules",
    "app_settings",
]


def export_backup_snapshot(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Export all tables needed to reconstruct the full AccountsFlow workspace."""
    tables: Dict[str, List[Dict[str, Any]]] = {}
    for tbl in BACKUP_TABLES:
        rows = conn.execute(f"SELECT * FROM {tbl}").fetchall()
        tables[tbl] = [dict(r) for r in rows]
    return {
        "schema_version": 1,
        "exported_at": utc_now_iso(),
        "tables": tables,
    }


def restore_backup_snapshot(conn: sqlite3.Connection, snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Restore workspace records from an exported snapshot dict cleanly."""
    tables_data = snapshot.get("tables") if isinstance(snapshot, dict) else None
    if not isinstance(tables_data, dict):
        raise ValueError("Invalid backup snapshot format: missing 'tables'.")

    restored_counts: Dict[str, int] = {}
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for tbl in BACKUP_TABLES:
            rows = tables_data.get(tbl)
            if not isinstance(rows, list) or not rows:
                restored_counts[tbl] = 0
                continue
            valid_cols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
            inserted = 0
            for item in rows:
                if not isinstance(item, dict):
                    continue
                cols = [c for c in item.keys() if c in valid_cols]
                if not cols:
                    continue
                placeholders = ", ".join(["?"] * len(cols))
                col_sql = ", ".join(cols)
                verb = "INSERT OR REPLACE" if tbl in ("users", "app_settings", "bank_accounts", "statements", "transactions", "companies", "projects", "expense_types", "tagging_rules") else "INSERT OR IGNORE"
                conn.execute(
                    f"{verb} INTO {tbl} ({col_sql}) VALUES ({placeholders})",
                    [item[c] for c in cols],
                )
                inserted += 1
            restored_counts[tbl] = inserted
    finally:
        conn.execute("PRAGMA foreign_keys = ON")

    return {"ok": True, "restored": restored_counts}
