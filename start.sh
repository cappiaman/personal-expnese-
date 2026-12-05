#!/usr/bin/env bash
set -euo pipefail

export ACCOUNTS_DATA_DIR="${ACCOUNTS_DATA_DIR:-./data}"
export ACCOUNTS_UPLOAD_DIR="${ACCOUNTS_UPLOAD_DIR:-./uploads}"
export ACCOUNTS_DB_PATH="${ACCOUNTS_DB_PATH:-./data/accounts.db}"

mkdir -p "$ACCOUNTS_DATA_DIR" "$ACCOUNTS_UPLOAD_DIR/statements" "$ACCOUNTS_UPLOAD_DIR/bills"

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
