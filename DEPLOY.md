# Free Cloud Deployment Guide

Deploy the entire **Indian Cities Air Quality Monitoring Pipeline** for **\$0/month** using:

1. **TiDB Cloud Serverless** *(recommended)* or **Aiven for MySQL** — Online MySQL 8-compatible database
2. **GitHub Actions** — Automated daily incremental ETL (`02:00 UTC` / `07:30 IST`)
3. **Streamlit Community Cloud** — Public interactive dashboard

---

## Step 1: Create a Free Online MySQL Database

### Option A (Recommended): TiDB Cloud Serverless
No custom CA certificate file needed — works out of the box with TLS.

1. Go to [tidbcloud.com](https://tidbcloud.com) and sign up (free tier, no credit card required).
2. Click **Create Cluster** → select **Serverless** → pick a nearby region (e.g., **Singapore / ap-southeast-1** or **Mumbai** if available) → **Create**.
3. Once ready, click **Connect** → choose **SQLAlchemy / PyMySQL** (or **General**).
4. Copy these values (click **Generate Password** if needed and save it immediately):
   - `MYSQL_HOST` (e.g., `gateway01.ap-southeast-1.prod.aws.tidbcloud.com`)
   - `MYSQL_PORT` (`4000`)
   - `MYSQL_USER` (e.g., `xxxxxxxx.root`)
   - `MYSQL_PASSWORD`
   - `MYSQL_SSL` = `true`
5. Open the **SQL Editor** in TiDB Cloud and create the database:
   ```sql
   CREATE DATABASE IF NOT EXISTS air_quality;
   ```
   *(The pipeline automatically creates all star-schema tables on its first run — you don't need to run `schema.sql` manually.)*

### Option B: Aiven for MySQL
1. Go to [aiven.io](https://aiven.io) → create a free **MySQL** service.
2. Copy **Host**, **Port**, **User**, **Password**, and **Database** (`defaultdb` or `air_quality`).
3. Download **CA certificate (`ca.pem`)** — you'll paste its text into a secret called `MYSQL_SSL_CA_PEM`.
4. Set `MYSQL_SSL` = `true`.

---

## Step 2: Push This Project to GitHub

1. Create a new empty repository on [github.com/new](https://github.com/new) (e.g., `india-air-quality-pipeline`).
   - Do **not** check "Add a README file" or ".gitignore" (this project already has them).
2. From `c:\Users\User\OneDrive\Desktop\Antigravity\Air_quality`, run:
   ```powershell
   git remote add origin https://github.com/<YOUR_USERNAME>/india-air-quality-pipeline.git
   git branch -M main
   git push -u origin main
   ```

---

## Step 3: Configure GitHub Actions Secrets & Run Initial Backfill

1. In your GitHub repo, open **Settings → Secrets and variables → Actions → New repository secret**.
2. Add each secret:

   | Secret Name | Value |
   |-------------|-------|
   | `MYSQL_HOST` | Hostname from Step 1 |
   | `MYSQL_PORT` | `4000` (TiDB) or your Aiven port |
   | `MYSQL_DATABASE` | `air_quality` (or `defaultdb` for Aiven) |
   | `MYSQL_USER` | Username from Step 1 |
   | `MYSQL_PASSWORD` | Password from Step 1 |
   | `MYSQL_SSL` | `true` |
   | `MYSQL_SSL_CA_PEM` | *(Aiven only)* Full contents of `ca.pem` |

   *(No AI API key is required — the built-in rule-based daily summary runs automatically for free.)*

3. Go to the **Actions** tab → click **Daily Air Quality Pipeline** → click **Run workflow**:
   - Set **mode** = `backfill`
   - Set **days** = `30`
   - Click **Run workflow**.
4. Wait ~1 minute until the job turns green. From now on, GitHub Actions will automatically run **every day at 07:30 AM IST** in `incremental` mode, loading only new readings.

---

## Step 4: Deploy the Streamlit Dashboard

1. Go to [share.streamlit.io](https://share.streamlit.io) and sign in with GitHub.
2. Click **Create app** → **Yep, I have an app**:
   - **Repository:** `<YOUR_USERNAME>/india-air-quality-pipeline`
   - **Branch:** `main`
   - **Main file path:** `dashboard/app.py`
3. Before clicking Deploy, click **Advanced settings → Secrets** (or after deploying: **Settings → Secrets**) and paste:
   ```toml
   MYSQL_HOST = "your-host-from-step-1"
   MYSQL_PORT = "4000"
   MYSQL_DATABASE = "air_quality"
   MYSQL_USER = "your-user-from-step-1"
   MYSQL_PASSWORD = "your-password-from-step-1"
   MYSQL_SSL = "true"
   ```
   *(If using Aiven, also add `MYSQL_SSL_CA_PEM = """...contents of ca.pem..."""`.)*
4. Click **Save** and **Deploy!**. Your public dashboard URL will be live in ~1–2 minutes.

---

## Troubleshooting

- **Dashboard shows "SQLite (Local Demo)" in sidebar:** Streamlit Secrets weren't saved with the exact keys above. Update **Settings → Secrets** and reboot the app.
- **SSL certificate error on Aiven:** Make sure you pasted the full `ca.pem` text (including `-----BEGIN CERTIFICATE-----` and `-----END CERTIFICATE-----`) into `MYSQL_SSL_CA_PEM`.
- **GitHub Actions skipped or paused:** GitHub pauses scheduled workflows in public repos after 60 days of no commits; click **Enable workflow** in the Actions tab if needed.
- **Verify locally against your cloud MySQL before pushing:**
  Put the credentials in `.env` (never committed) and run:
  ```powershell
  .venv\Scripts\python.exe -m src.pipeline --mode backfill --days 30
  ```
