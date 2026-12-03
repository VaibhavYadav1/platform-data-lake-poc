# apps/store_health_dashboard

Interactive Store Health & Fleet Operations Dashboard backed by `wh_<env>` (or `build_<env>`) in BigQuery (`gks-datalake-poc2-dev`), with an automatic deterministic offline preview mode (`--mode demo`).

For full setup, IAM/RLS requirements, and troubleshooting, see [docs/poc2/store-health-dashboard-setup.md](../../docs/poc2/store-health-dashboard-setup.md).

## What it shows

1. **Fleet & Store Health (`mv_store_health`)**: RED / YELLOW / GREEN distribution, `status_reason` mix, Brand & Region health matrix, 30-day uptime, and clickable store drill-down drawer.
2. **Active Work Queue & Triage (`mv_current_issues`)**: Door-level open issues, main-door vs secondary-door exposure, owner team workload, unclassified alerts, and recommended next steps.
3. **Downtime & Root Cause (`mv_downtime_interval`, `mv_incident_health`)**: Merged RED outage intervals (gaps & islands), root-cause breakdown (`Power`, `Network`, `Protection`, `Disabled`, `Hardware`, `Other`), and bottom-10 stores by 30d uptime.
4. **Trends, CRM & Loss Prevention (`fct_alert`, `mv_alert_trend_weekly`, `fct_work_order`, `fct_case`)**: Partition-filtered daily alert volume vs open backlog, weekly WoW movers, CRM field work orders, and LPOS monetary loss cases.

## Run locally

From `apps/`, using the project `.venv` (no extra packages needed beyond `requirements.txt`):

```powershell
# Auto mode: uses Application Default Credentials against wh_dev, falling back to demo if unavailable
..\.venv\Scripts\python.exe -m store_health_dashboard --port 8501

# Live BigQuery against build_dev (useful for developers not listed in wh_dev Row Access Policies)
..\.venv\Scripts\python.exe -m store_health_dashboard --layer build --port 8501

# Force live BigQuery impersonating Tenant A (enforces BigQuery Row-Level Security)
..\.venv\Scripts\python.exe -m store_health_dashboard --mode live --tenant A --port 8501

# Offline simulated snapshot (41 stores matching POC 2 schema & tenant distribution)
..\.venv\Scripts\python.exe -m store_health_dashboard --mode demo --port 8501
```

Then open http://127.0.0.1:8501 in your browser.

## Tests

```powershell
..\.venv\Scripts\python.exe -m pytest store_health_dashboard/tests -v
```
