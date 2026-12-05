# AccountsFlow — Personal, Company & Credit Card Accounts Hub

A multi-user web application for managing **Bank Accounts**, **Paytm Excel**, **CRED**, and **Credit Card** statements in one place, separating transactions into **Paid for Company Expense**, **Gave Brother for Company Expense**, and **Personal Expense**, exporting **CA-ready PDF & Excel** reports (with Excel edit re-upload), and syncing everything to **Google Drive & Google Sheets**.

## Deploy Directly on Hostinger Web Hosting (No External Backend Needed)

1. Connect your GitHub repository (`https://github.com/cappiaman/personal-expnese-.git`, branch `main`) in **Hostinger hPanel → Git** and click **Deploy**.
2. Hostinger Web Hosting (Apache/LiteSpeed + PHP 7.4+/8.x + PDO_SQLite + cURL) runs the entire app directly out of the box:
   - `.htaccess` routes `/api/*` requests directly to [`api/index.php`](api/index.php) and blocks public web access to SQLite databases, uploads, and source directories.
   - `client_parser.js` parses CSV, Excel (`.xlsx`/`.xls`), and PDF bank/card/Paytm/CRED statements, performs AI source auto-detection & VND/foreign-currency → INR conversion, and builds CA Excel & CA PDF reports right in your browser.
   - `api/index.php` persists accounts, statements, transactions, user approvals, masters, and audit logs directly into `data/accounts.db` on Hostinger.
3. **First Login**: Open your Hostinger URL, switch to **Create Account**, and sign up with your Admin email & password. The first account automatically becomes **Super Admin**; any additional team sign-ups stay **Pending** until you approve them in **Admin & Sync**.

## Optional: Run Python FastAPI Locally or on a VPS

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000` to run the Python FastAPI runtime locally.
