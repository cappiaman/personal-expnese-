# AccountsFlow — Personal, Company & Credit Card Accounts Hub

A multi-user web application for managing **Bank Accounts**, **Paytm Excel**, **CRED**, and **Credit Card** statements in one place, separating transactions into **Paid for Company Expense**, **Gave Brother for Company Expense**, and **Personal Expense**, exporting **CA-ready PDF & Excel** reports (with Excel edit re-upload), and syncing everything to **Google Drive & Google Sheets**.

## Deploy Frontend on Hostinger + Python Backend on Render / Railway / VPS

1. **Hostinger Web Hosting (`*.hostingersite.com` or your domain)**:
   - Connect your GitHub repo (`https://github.com/cappiaman/personal-expnese-.git`, branch `main`) in **Hostinger hPanel → Git**.
   - Root `index.html`, `styles.css`, `app.js`, and `config.js` will load immediately at your Hostinger URL (and `.htaccess` protects backend files).
2. **Python Backend (Render / Railway / Hostinger VPS)**:
   - **Render**: Create a New Web Service (or Blueprint using `render.yaml`) connected to `https://github.com/cappiaman/personal-expnese-.git`.
     - Build Command: `pip install -r requirements.txt`
     - Start Command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - **Hostinger VPS (Docker)**:
     ```bash
     git clone https://github.com/cappiaman/personal-expnese-.git
     cd personal-expnese-
     cp .env.example .env
     docker compose up -d --build
     ```
3. **Connect Frontend to Backend**:
   - Either paste your Render/Railway/VPS URL directly into the **Backend API Server** box on the login page, **or** set `API_BASE_URL` in [config.js](config.js) and push to GitHub.

## Run Locally

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000` and create the first account on **Create Account** to become the **Super Admin**.
