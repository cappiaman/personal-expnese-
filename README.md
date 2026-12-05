# AccountsFlow — Personal, Company & Credit Card Accounts Hub

A multi-user web application for managing **Bank Accounts**, **Paytm Excel**, **CRED**, and **Credit Card** statements in one place, separating transactions into **Paid for Company Expense**, **Gave Brother for Company Expense**, and **Personal Expense**, exporting **CA-ready PDF & Excel** reports (with Excel edit re-upload), and syncing everything to **Google Drive & Google Sheets**.

## Features
- **Admin Authorization Gate**: First registered user becomes **Super Admin**; subsequent sign-ups stay `Pending` until Admin approves them.
- **4 Dedicated Dashboards**: Main Dashboard (Combined with Monthly / Quarterly / Yearly / All Time filters & interactive Bank/Card tiles), Company Dashboard, Personal Dashboard, and Credit Card Analysis.
- **Per-Account & Per-Card Detail Pages**: Click any Bank Account or Credit Card on the Home Dashboard to view its own insights, statements, linked CC bill payments, and transactions.
- **Multi-File Upload & AI Source Auto-Detection**: Drop multiple CSV, Excel (Bank/Paytm), CRED, and Credit Card statements at once — automatically detects source type, provider, and last-4 digits (and auto-creates missing sources).
- **Zero-Duplication Engine**: Blocks exact duplicate files (SHA-256) and merges cross-source UTR/UPI Ref matches across Bank ↔ Paytm ↔ CRED.
- **Multi-Currency Credit Card Support**: Handles dual FX + INR statements as well as foreign-only currencies (VND, USD, EUR, AED, SGD, THB, etc.) with editable INR billing amounts and bulk FX recalculation.
- **CA Reports & Round-Trip Excel**: Download formatted CA PDF & 7+-tab CA Excel (including separate tabs for every Bank Account and Credit Card), edit in Excel, and re-upload to update Dashboard & Google Sheets.
- **Google Drive & Sheets Sync**: Syncs all clean tabs, raw statements, and uploaded bills via [Code.gs](google_apps_script/Code.gs) (Google Apps Script) or a Google Service Account.

## Deploy on Hostinger (Docker / VPS — Persistent Storage)

1. SSH into your Hostinger VPS and clone the repo:
   ```bash
   git clone https://github.com/cappiaman/personal-expnese-.git
   cd personal-expnese-
   cp .env.example .env
   ```
2. Set a strong `APP_SECRET_KEY` inside `.env` (so logins persist across restarts).
3. Start with persistent `data/` and `uploads/` volumes:
   ```bash
   docker compose up -d --build
   ```
4. Point your Hostinger domain / Nginx reverse proxy to `http://127.0.0.1:8000` (with SSL via Certbot or Hostinger hPanel).
   Because `./data` and `./uploads` are mounted volumes, your logins, accounts, cards, statements, and bills persist across updates and restarts.

## Run Locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000` and create the first account on **Create Account** to become the **Super Admin**.
