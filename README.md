# Indian Cities Air Quality Monitoring Pipeline

An end-to-end data engineering pipeline that tracks hourly air quality and weather across **10 major Indian cities** to answer three questions: **which cities have unhealthy air, when is it worst, and whether it is getting worse.**

## Architecture

```mermaid
flowchart LR
    A["Open-Meteo APIs<br/>(Air Quality + Weather)"] --> B["Raw JSON Archive<br/>data/raw/YYYY-MM-DD/"]
    B --> C["Pandas Transform<br/>Clean, Merge, Enrich"]
    C --> D["Data Quality Gates<br/>Missing, Dupes, Bounds"]
    D -->|Valid rows| E["MySQL Star Schema<br/>dim_city · dim_date · fact_air_quality_readings"]
    D -->|Impossible readings| Q["Quarantine CSV<br/>data/processed/"]
    E --> F["SQL Analytics<br/>Worst Cities, Trends, Rolling Avgs"]
    F --> G["Streamlit Dashboard"]
    F --> H["Optional AI Daily Summary<br/>Gemini / OpenAI / Rule-based"]
    GHA["GitHub Actions<br/>Daily 07:30 IST"] -. triggers .-> A
```

## Cities Tracked (10)

| City | State | Region | Coordinates |
|------|-------|--------|-------------|
| Delhi | Delhi (NCT) | North | 28.6139, 77.2090 |
| Mumbai | Maharashtra | West | 19.0760, 72.8777 |
| Bengaluru | Karnataka | South | 12.9716, 77.5946 |
| Kolkata | West Bengal | East | 22.5726, 88.3639 |
| Chennai | Tamil Nadu | South | 13.0827, 80.2707 |
| Hyderabad | Telangana | South | 17.3850, 78.4867 |
| Pune | Maharashtra | West | 18.5204, 73.8567 |
| Ahmedabad | Gujarat | West | 23.0225, 72.5714 |
| Jaipur | Rajasthan | North-West | 26.9124, 75.7873 |
| Lucknow | Uttar Pradesh | North | 26.8467, 80.9462 |

## Project Structure

```
Air_quality/
├── config/settings.py               # Cities, API URLs, quality bounds, env vars
├── sql/
│   ├── schema.sql                   # MySQL 8.0+ star schema DDL
│   └── analytics.sql                # Standalone analytical SQL queries
├── src/
│   ├── extract.py                   # Open-Meteo extractor (archive + forecast routing)
│   ├── transform.py                 # Pandas merge, dedup, bounds quarantine, enrichment
│   ├── quality.py                   # Missing, duplicate, impossible, coverage checks
│   ├── db.py                        # SQLAlchemy engine (MySQL + TLS, SQLite demo mode)
│   ├── load.py                      # Star schema init, incremental watermarks, upserts
│   ├── analytics.py                 # Parameterized SQL queries for dashboard/summaries
│   ├── ai_summary.py                # Optional Gemini/OpenAI daily briefing + fallback
│   └── pipeline.py                  # CLI orchestrator
├── dashboard/app.py                 # Streamlit interactive dashboard
├── .github/workflows/daily_pipeline.yml  # Daily GitHub Actions automation
└── tests/test_pipeline.py           # Pytest unit & integration tests
```

## Quick Start (Local)

### 1. Create a virtual environment & install dependencies

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

### 2. Configure environment variables

Copy `.env.example` to `.env`:

```powershell
copy .env.example .env
```

- **With MySQL (Recommended / Production):** set `DATABASE_URL` or `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DATABASE`, `MYSQL_USER`, `MYSQL_PASSWORD`, and `MYSQL_SSL=true` for cloud providers.
- **Without MySQL (Instant Local Demo):** leave `DATABASE_URL` and `MYSQL_HOST` blank—the pipeline automatically creates the identical star schema in `data/air_quality_demo.db` (SQLite).

### 3. Run the pipeline

```powershell
# Initial 30-day historical backfill
.venv\Scripts\python -m src.pipeline --mode backfill --days 30

# Daily incremental run (loads only new rows after each city's MAX timestamp)
.venv\Scripts\python -m src.pipeline --mode incremental
```

### 4. Launch the Streamlit dashboard

```powershell
.venv\Scripts\streamlit run dashboard/app.py
```

### 5. Run automated tests

```powershell
.venv\Scripts\pytest -v
```

## Online MySQL + Daily GitHub Actions Setup

GitHub Actions runners are ephemeral, so daily automated runs need an **online MySQL 8.0+ database**. Free-tier options that work out of the box with `MYSQL_SSL=true`:

- **Aiven for MySQL** (free tier, TLS required)
- **TiDB Cloud Serverless** (MySQL-compatible, free tier, TLS required)
- **Railway** / **PlanetScale** / **Azure Database for MySQL**

Add these repository secrets in **GitHub → Settings → Secrets and variables → Actions**:

| Secret | Required | Description |
|--------|----------|-------------|
| `MYSQL_HOST` | Yes (or `DATABASE_URL`) | Cloud MySQL hostname |
| `MYSQL_PORT` | Yes | Usually `3306` (or `4000` for TiDB, custom for Aiven) |
| `MYSQL_DATABASE` | Yes | Database name (e.g. `air_quality`) |
| `MYSQL_USER` | Yes | Database username |
| `MYSQL_PASSWORD` | Yes | Database password |
| `MYSQL_SSL` | Yes for cloud | `true` for TLS-enforced MySQL |
| `GEMINI_API_KEY` | Optional | Google Gemini API key for daily AI summary |
| `OPENAI_API_KEY` | Optional | OpenAI API key for daily AI summary |

The workflow [`.github/workflows/daily_pipeline.yml`](.github/workflows/daily_pipeline.yml) runs every day at **02:00 UTC (07:30 AM IST)** and can also be triggered manually from the **Actions** tab with `mode=backfill` and custom `days`.

## Data Quality Checks

Every run evaluates and stores a JSON report (`data/quality/` and `pipeline_runs.quality_report_json`):

1. **Missing values** — null counts and percentages per column; flags critical columns (`pm2_5`, `pm10`, `us_aqi`) exceeding 15%.
2. **Duplicates** — detects and removes duplicate `(city_name, reading_timestamp)` records, preferring rows with fewer nulls.
3. **Impossible readings** — quarantines negative pollutant concentrations, extreme physical outliers (`humidity > 100%`, `pm2_5 > 1500`, `us_aqi > 500`, etc.), and cross-column errors (`pm2_5` materially exceeding `pm10`).
4. **Coverage** — verifies all 10 cities and timestamp bounds are present.

Use `--strict-quality` (or `QUALITY_STRICT=true`) to abort database loading if any quality gate fails.

## SQL Analytics Showcase

See [`sql/analytics.sql`](sql/analytics.sql) for standalone MySQL 8.0+ queries covering:
- Worst cities ranking & exceedance days (WHO 15 µg/m³ vs India NAAQS 60 µg/m³)
- 7-day & 14-day rolling averages (`WINDOW` functions)
- Period-over-period worsening/improving detection
- Hourly diurnal profile (when air is worst)
- Seasonal & monthly trends (`Winter`, `Summer`, `Monsoon`, `Post-Monsoon`)
- Wind speed dispersion buckets & weekday vs weekend comparison
- Top 15 worst pollution episode days
