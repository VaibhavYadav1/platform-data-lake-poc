# Store Health & Fleet Operations Dashboard — Setup Guide

An interactive local web dashboard (`apps/store_health_dashboard`) for the Store Alert Data Lake (`gks-datalake-poc2-dev`). It replaces the basic 3-chart Looker Studio prototype with a 4-tab operational dashboard backed directly by the BigQuery warehouse marts and partitioned fact tables.

---

## 1. What Is Included

| Tab | BigQuery Sources | Key Metrics & Visuals |
| --- | --- | --- |
| **Fleet & Store Health** | `mv_store_health` | Status donut (`RED`/`YELLOW`/`GREEN`), `status_reason` mix, Brand & Region health matrix, sortable watchlist, and per-store drill-down drawer |
| **Active Work Queue & Triage** | `mv_current_issues` | Door-level open issues, owner team workload, main-exit vs. secondary-door exposure, unclassified rule flags, and next-step actions |
| **Downtime & Root Cause** | `mv_downtime_interval`, `mv_incident_health` | Root-cause breakdown (`Power`, `Network`, `Protection`, `Disabled`, `Hardware`, `Other`), bottom-10 stores by 30d uptime, and merged RED outage intervals |
| **Trends, CRM & Loss Prevention** | `fct_alert`, `mv_alert_trend_weekly`, `fct_work_order`, `fct_case` | Daily incident volume vs. open backlog, weekly WoW alert movers, CRM work-order pipeline, and LPOS monetary loss summary |

---

## 2. Prerequisites

1. **Python 3.12+** with the repo virtual environment (`.venv`) or dependencies from `apps/store_health_dashboard/requirements.txt`:
   - `google-auth>=2.30,<3`
   - `google-cloud-bigquery>=3.20,<4`
   - `pyyaml>=6,<7`
   - `pytest>=8,<9` (for tests)
2. **Google Cloud SDK (`gcloud`)** for live BigQuery access:
   ```powershell
   gcloud auth login
   gcloud auth application-default login
   gcloud config set project gks-datalake-poc2-dev
   ```

If you do not have GCP credentials configured (or are offline), the dashboard still runs in **Demo mode** using a deterministic 41-store dataset matching the `wh_dev` schema.

---

## 3. Dataset Access & Row-Level Security (`wh_dev` vs `build_dev`)

Every tenant-scoped table in `wh_dev` enforces BigQuery **Row Access Policies** (`rls_all_rows` and `rls_tenant`) defined in `orchestration/publish/config.dev.yaml`:

- **Published Warehouse (`--layer wh`, default):** Queries `gks-datalake-poc2-dev.wh_dev`.
  - If your Google account (or impersonated service account) is listed in `all_rows_principals` or mapped in `sec_dev.map_tenant_access`, BigQuery returns your authorized rows.
  - **Important:** Any account **not** listed in a row access policy silently receives **`0` rows** from `wh_dev`.
- **Engineering Build (`--layer build`):** Queries `gks-datalake-poc2-dev.build_dev` (no RLS policies). Use this if you have project developer access to `build_dev` and your account has not yet been added to `orchestration/publish/config.dev.yaml`.

To grant an internal analyst full access to `wh_dev`:
1. Add `- user:<email>` under `all_rows_principals` in `orchestration/publish/config.dev.yaml`.
2. Ensure the user has `roles/bigquery.dataViewer` on `wh_dev` and `roles/bigquery.jobUser` on `gks-datalake-poc2-dev`.
3. Run the publish step (`orchestration/publish/publish.py`) so `rls_all_rows` updates.

---

## 4. Configuration

Settings live in `apps/store_health_dashboard/config.yaml`:

```yaml
project: gks-datalake-poc2-dev
environment: dev
maximum_bytes_billed: 1000000000   # 1 GB per query safety cap
default_days: 30
tenants:
  A: sa-app-tenant-a@gks-datalake-poc2-dev.iam.gserviceaccount.com
  B: sa-app-tenant-b@gks-datalake-poc2-dev.iam.gserviceaccount.com
```

All queries in `apps/store_health_dashboard/queries.py`:
- Validate `project`, `environment`, and `layer` (`wh` or `build`) from config/CLI only.
- Pass all filter values via BigQuery `ScalarQueryParameter` (never interpolated into SQL).
- Include mandatory partition date filters (`alert_date`, `opened_date`, `case_date`, `week_start`).

---

## 5. Running the Dashboard

Run from the `apps/` directory using the project `.venv`:

```powershell
cd apps

# 1. Live BigQuery against wh_dev (requires RLS access on wh_dev; falls back to demo on auth/network error)
..\.venv\Scripts\python.exe -m store_health_dashboard --port 8501

# 2. Live BigQuery against build_dev (for developers not yet listed in wh_dev RLS policies)
..\.venv\Scripts\python.exe -m store_health_dashboard --layer build --port 8501

# 3. Live BigQuery impersonating Tenant A (enforces tenant RLS; requires iam.serviceAccounts.getAccessToken)
..\.venv\Scripts\python.exe -m store_health_dashboard --mode live --tenant A --port 8501

# 4. Offline demo mode (deterministic 41-store dataset, zero GCP calls)
..\.venv\Scripts\python.exe -m store_health_dashboard --mode demo --port 8501
```

Then open **http://127.0.0.1:8501** in your browser.

### CLI Options

| Flag | Default | Description |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Bind address |
| `--port` | `8501` | HTTP port |
| `--mode` | `auto` | `auto` (try BigQuery, fall back to demo on error), `live` (BigQuery required), or `demo` (offline) |
| `--layer` | `wh` | BigQuery dataset layer: `wh` (`wh_<env>`) or `build` (`build_<env>`) |
| `--tenant` | `None` | Impersonate `A` or `B` service account; locks the UI to that tenant's RLS scope |
| `--config` | `config.yaml` | Path to YAML configuration file |

---

## 6. HTTP Endpoints

- `GET /` — Serves the single-page dashboard UI (`static/index.html`).
- `GET /api/health` — Returns server status, mode, project, dataset, and locked tenant.
- `GET /api/dashboard?days=30&mode=auto&tenant=` — Returns the combined JSON payload across all 8 queries.

---

## 7. Verification & Tests

Run the offline unit and HTTP handler tests (no GCP connection required):

```powershell
.\.venv\Scripts\python.exe -m pytest apps/store_health_dashboard/tests -v
```

---

## 8. Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| Dashboard shows `Live BigQuery (wh_dev)` with `0 Stores` | Your ADC email is not in `wh_dev` row access policies | Start with `--layer build`, switch the top-bar **Data Mode** dropdown to **Simulated Demo**, or add your email to `orchestration/publish/config.dev.yaml` |
| `403 iam.serviceAccounts.getAccessToken denied` with `--tenant A` | Your account lacks `Token Creator` on `sa-app-tenant-a` | Run without `--tenant`, or request `roles/iam.serviceAccountTokenCreator` on the test tenant SA |
| `DefaultCredentialsError` in `auto` mode | ADC not logged in | Run `gcloud auth application-default login` |
