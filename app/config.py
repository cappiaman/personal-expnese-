import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("ACCOUNTS_DATA_DIR", BASE_DIR / "data"))
UPLOAD_DIR = Path(os.getenv("ACCOUNTS_UPLOAD_DIR", BASE_DIR / "uploads"))
STATEMENTS_DIR = UPLOAD_DIR / "statements"
BILLS_DIR = UPLOAD_DIR / "bills"
STATIC_DIR = BASE_DIR / "static"

for directory in (DATA_DIR, UPLOAD_DIR, STATEMENTS_DIR, BILLS_DIR, STATIC_DIR):
    directory.mkdir(parents=True, exist_ok=True)

DB_PATH = Path(os.getenv("ACCOUNTS_DB_PATH", DATA_DIR / "accounts.db"))

SECRET_FILE = DATA_DIR / ".jwt_secret"


def get_secret_key() -> str:
    env_key = os.getenv("APP_SECRET_KEY", "").strip()
    if env_key and env_key != "change-this-to-a-long-random-secret-string":
        return env_key
    if SECRET_FILE.exists():
        return SECRET_FILE.read_text(encoding="utf-8").strip()
    generated = secrets.token_urlsafe(48)
    SECRET_FILE.write_text(generated, encoding="utf-8")
    return generated


JWT_SECRET = get_secret_key()
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = 24 * 7

INITIAL_ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()
