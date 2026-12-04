# POC 2: Operations Runbook

**Status:** Ready for second-developer walkthrough (E13 "done when": another developer follows it without help). Updated against the deployed `dev` / POC E configuration; items owned by unbuilt downstream tasks (`C9` token-key loader, `F4` reservations) are explicitly noted below.  
**Owner:** Dev 4  
**Task:** E13

This runbook is for someone who didn't build the system. It covers one-time setup, day-to-day operations, troubleshooting, and teardown.

---

## Contents

1. [One-time Setup](#1-one-time-setup)
2. [Pause and Resume](#2-pause-and-resume)
3. [Approve a Held CRM Export](#3-approve-a-held-crm-export)
4. [Re-run a Failed Job](#4-re-run-a-failed-job)
5. [Reservations](#5-reservations)
6. [Teardown](#6-teardown)
7. [Where to Look](#7-where-to-look)

---

## 1. One-time Setup

These steps run **once** when setting up a new environment. After full teardown and rebuild (E12), follow this section again.

### 1.1 Create the Terraform State Bucket

**What it is:** GCS bucket that stores Terraform's state files (`terraform/shared/backend.hcl` uses prefix `shared`, `terraform/env/<env>.backend.hcl` uses prefix `env/<env>`). Must exist before `terraform init`.

**Command:**
```bash
gsutil mb -p <project-id> -c STANDARD -l us-central1 gs://<project-id>-tfstate
gsutil versioning set on gs://<project-id>-tfstate
```

**Example:**
```bash
gsutil mb -p gks-datalake-poc2-dev -c STANDARD -l us-central1 gs://gks-datalake-poc2-dev-tfstate
gsutil versioning set on gs://gks-datalake-poc2-dev-tfstate
```

**Verify:**
```bash
gsutil ls gs://<project-id>-tfstate
```

**Record this command** in your team's setup notes. If the bucket is accidentally deleted, Terraform can't initialize.

---

### 1.2 Bootstrap Cloud SQL `g2` Schema

**What it is:** Runs the SQL that creates the G2 database schema (`g2` and its 11 tables), the replication/simulator roles, the publication (`poc_pub`), and the logical replication slot (`poc_slot`).

**Prerequisites:**
- Cloud SQL instance `poc-ops-db` exists and is running (created by `terraform/shared`)
- Three secrets in Secret Manager: `poc-ops-db-postgres`, `poc-ops-db-datastream`, `poc-ops-db-simulator`
- The Cloud SQL Auth Proxy is installed

**Run it:**
```bash
# Terminal 1: the Auth Proxy
cloud-sql-proxy <project-id>:us-central1:poc-ops-db --port 5433

# Terminal 2: the bootstrap
python scripts/g2_bootstrap.py
```

Options: `--host`, `--port` (default 5433), `--db` (default `g2`), `--user`, `--local` (rehearse against a local Docker PostgreSQL) and `--check` (only run the checks).

**What it does:**
1. Runs `sql/g2/schema.sql` (schema `g2` and its 11 tables)
2. Runs `sql/g2/replication.sql` (`datastream_user`, `simulator_user`, grants, publication `poc_pub`)
3. Creates the replication slot `poc_slot` on its own, because PostgreSQL refuses to create a logical slot in a transaction that has already written
4. Runs the checks and exits 1 if anything is missing

**Run it once.** It refuses if anything already exists. `--check` re-runs only the checks. If Cloud SQL is recreated, run it again.

---

### 1.3 Load the Token Key

**What it is:** Writes the secret key for personal-data tokens (`dbt/macros/tokenize.sql`) into the `keys.token_key` BigQuery table.

**Status (not written yet):** the script is task C9 (`scripts/security/README.md`). The command below is the intended interface.

**Prerequisites:**
- Secret `poc-token-key` exists in Secret Manager
- BigQuery dataset `keys` exists

**Script:**
```bash
python scripts/security/load_token_key.py --env dev
```

**What it does:**
- Reads the key from Secret Manager
- Writes one row to `keys.token_key`
- Only `sa-dwh-writer-<env>` can read this table

**Run it once per environment.** The table is never recreated, so the key persists.

---

### 1.4 `sim_g2_datalake` (Single Project vs Second Project)

**What it is:** Dataset and tables (`wheel`, `wheel_event`, `derived_alert`) simulating the client's `g2_datalake`, plus the hourly `derived_alert` scheduled query.

- **Single-project setup (current default):** `terraform/shared/simulator.tf` manages the `sim_g2_datalake` dataset, `sa-simulator` permissions, and the `derived_alert` scheduled query (`sql/sim_g2_datalake/derived_alert.sql`). Create the three tables once per project with the idempotent script:
  ```bash
  python -m simulator.create_sim_g2_datalake --project <project-id>
  ```
- **Separate source project (optional cross-project test, if you have permission to create projects):**
  ```bash
  gcloud projects create data-lake-poc-src-<suffix> \
    --folder=<folder-id> \
    --set-as-default=false

  gcloud beta billing projects link data-lake-poc-src-<suffix> \
    --billing-account=<billing-account-id>
  ```
  Then point `simulator/create_sim_g2_datalake.py --project` and the `sim_g2_datalake` resources/variables in `terraform/shared/simulator.tf` (and dbt source config) at the second project ID.

---

### 1.5 Looker Studio Setup

**What it is:** One-time setup for the tenant isolation dashboard (F5, AT-24, D10).

**Steps:**
1. Create a Looker Studio report: https://lookerstudio.google.com/
2. Add two data sources:
   - `wh_dev.mv_store_health` (BigQuery connector)
   - `wh_dev.fct_alert` (BigQuery connector)
3. Set **Data credentials** to **Viewer's credentials** on both
4. On `fct_alert`, tick **"Use alert_date as date range dimension"**
5. Add charts:
   - Store health table: `store_id`, `colour`, `reason`, `owner`
   - Count by colour: `COUNT(store_id)` grouped by `colour`
   - Alert trend: `COUNT(*)` by `alert_date`
   - Include `tenant_id` column in one table (for screenshots)
6. Share with:
   - Internal analyst (team member)
   - `sa-tenant-a-user`
   - `sa-tenant-b-user`
   - The Looker viewers group `gks-poc-looker-viewers@googlegroups.com` (in `human_readers` in `terraform/shared/terraform.tfvars` and `terraform/env/dev.tfvars`, and in `tenant_principals` in `orchestration/publish/config.dev.yaml`)

**Add a tenant viewer (no code change):**
1. Add the person's Google account to the group (groups.google.com → the group → Members → Add members).
2. Map them to a tenant: insert one `g2.store_access` row (`python -m simulator store-access-seed`, or an `INSERT` in Cloud SQL Studio) with their email and tenant account id.
3. Wait for the next micro-batch (or run it). Until their row arrives they see 0 rows: membership alone shows nothing.
4. Share the report with them (or with the group once).

**Remove a viewer:** delete their `g2.store_access` row (0 rows after the next micro-batch, as in D6) and remove them from the group.

**Record the report URL** in your notes. This is used for AT-24 and D10.

---

### 1.6 Initialize or Rebuild Environments via Terraform & CI (E12)

**Order matters** because `terraform/env` binds custom roles and service accounts created by `terraform/shared`:

1. **Apply `terraform/shared` first:**
   ```bash
   cd terraform/shared
   terraform init -reconfigure "-backend-config=backend.hcl"
   terraform apply "-var-file=terraform.tfvars"
   ```
   If `cloudbuild_pr_plan_disabled = false`, populate secret `github-pr-comment-token` in Secret Manager before opening PRs so `poc-pr-terraform-plan` can post PR comments (`terraform/shared/cloudbuild_triggers.tf`).
2. **Create landing tables that live outside Terraform:**
   ```bash
   # Retrieve the pii_direct policy tag resource ID output from shared
   PII_TAG=$(terraform -chdir=terraform/shared output -raw pii_direct_policy_tag)
   python loaders/crm/create_raw_crm.py --project <project-id> --pii-tag "$PII_TAG"
   python -m simulator.create_sim_g2_datalake --project <project-id>
   ```
3. **Apply `terraform/env` (prefer CI via `poc-infra-apply` after merge or manual trigger run for E12):**
   - For `dev`: `terraform init -reconfigure "-backend-config=dev.backend.hcl"` + `terraform apply "-var-file=dev.tfvars"`
   - For `int` (after E9 defines `int.tfvars` and `int.backend.hcl`): `int.backend.hcl` + `int.tfvars`
   - Confirm in `terraform/shared/terraform.tfvars` that `writers_exist = true` and `writer_envs` lists every applied environment (e.g. `["dev"]`, then `["dev", "int"]`).
4. **Build and deploy job images + docs:** Pushing/merging to `main` runs `poc-deploy-simulator`, `poc-deploy-crm-loader`, `poc-deploy-dbt-runner` (which also builds and uploads dbt docs to `gs://<project-id>-dbt-docs/<env>/index.html`), and `poc-infra-apply`.
5. **Smoke-test the rebuilt environment without console steps:**
   ```bash
   gcloud workflows run poc-micro-batch-<env> --location=us-central1 --data="{}"
   ```
   And confirm `terraform -chdir=terraform/shared plan -var-file=terraform.tfvars` shows no changes.

---

## 2. Pause and Resume

The pipeline runs 24/7 by default. Pause it to save cost, or to freeze state during investigation.

### 2.1 Pause Manually

**Stop everything (always pause scheduler jobs and Datastream *before* stopping Cloud SQL so the replication slot WAL does not fill the disk):**
```bash
# 1. Pause all scheduler jobs
gcloud scheduler jobs pause poc-simulator-tick --location=us-central1
gcloud scheduler jobs pause poc-micro-batch-dev --location=us-central1
gcloud scheduler jobs pause poc-watchdog --location=us-central1
gcloud scheduler jobs pause poc-full-load-dev --location=us-central1
# The int jobs exist only after E9; "NOT_FOUND" for them is expected before that.
gcloud scheduler jobs pause poc-micro-batch-int --location=us-central1
gcloud scheduler jobs pause poc-full-load-int --location=us-central1

# 2. Pause Datastream and wait until state is PAUSED before touching Cloud SQL
gcloud datastream streams update poc-cdc-stream \
  --location=us-central1 \
  --state=PAUSED
gcloud datastream streams describe poc-cdc-stream --location=us-central1 --format="value(state)"
# Wait until output is PAUSED

# 3. Stop Cloud SQL
gcloud sql instances patch poc-ops-db --activation-policy=NEVER
```

**Verify:**
```bash
gcloud scheduler jobs list --location=us-central1
gcloud datastream streams describe poc-cdc-stream --location=us-central1 --format="value(state)"
gcloud sql instances describe poc-ops-db --format="value(settings.activationPolicy)"
```

---

### 2.2 Resume Manually

**Start everything:**
```bash
# 1. Start Cloud SQL first
gcloud sql instances patch poc-ops-db --activation-policy=ALWAYS

# Wait for Cloud SQL to be ready (must print RUNNABLE)
gcloud sql instances describe poc-ops-db --format="value(state)"

# 2. Resume Datastream
gcloud datastream streams update poc-cdc-stream \
  --location=us-central1 \
  --state=RUNNING

# 3. Resume simulator first
gcloud scheduler jobs resume poc-simulator-tick --location=us-central1

# Wait 5 minutes so the first freshness check sees new data

# 4. Resume the pipeline jobs (omit -int until E9 is applied)
gcloud scheduler jobs resume poc-micro-batch-dev --location=us-central1
gcloud scheduler jobs resume poc-watchdog --location=us-central1
gcloud scheduler jobs resume poc-full-load-dev --location=us-central1
gcloud scheduler jobs resume poc-micro-batch-int --location=us-central1
gcloud scheduler jobs resume poc-full-load-int --location=us-central1
```

**Why the order matters:**
1. Cloud SQL must be `RUNNABLE` before Datastream can resume
2. Datastream must be `RUNNING` before the simulator writes new changes
3. Wait 5 minutes so the first `freshness_check` and `poc-watchdog` run sees fresh ticks and does not alert immediately

---

### 2.3 Automatic Pause/Resume (Night-off and Morning-on)

**What it is:** Workflows (`poc-night-off`, `poc-morning-on`) that automatically pause the pipeline at night and resume it in the morning.

**Default schedule (`schedule_time_zone = "Asia/Kolkata"` in `terraform/shared/night_off.tf`):**
- **Night-off:** `0 20 * * 1-5` (20:00 IST, Monday to Friday)
- **Morning-on:** `0 8 * * 1-5` (08:00 IST, Monday to Friday)

**What night-off pauses:** `poc-simulator-tick`, `poc-micro-batch-dev`, `poc-micro-batch-int`, and `poc-watchdog`. It does **not** pause `poc-full-load-<env>`: the full load runs at 20:15, after night-off, and reads only BigQuery.

**Check if they're enabled:**
```bash
gcloud scheduler jobs describe poc-night-off --location=us-central1 --format="value(state)"
gcloud scheduler jobs describe poc-morning-on --location=us-central1 --format="value(state)"
```

**Pause them (for a 24-hour continuous run):**
```bash
gcloud scheduler jobs pause poc-night-off --location=us-central1
gcloud scheduler jobs pause poc-morning-on --location=us-central1
```

**Resume them:**
```bash
gcloud scheduler jobs resume poc-night-off --location=us-central1
gcloud scheduler jobs resume poc-morning-on --location=us-central1
```

**Run them manually:**
```bash
# Stop everything now
gcloud workflows run poc-night-off --location=us-central1 --data="{}"

# Start everything now
gcloud workflows run poc-morning-on --location=us-central1 --data="{}"
```

**Check execution status:**
```bash
gcloud workflows executions list poc-night-off --location=us-central1 --limit=5
gcloud workflows executions describe <execution-id> --workflow=poc-night-off --location=us-central1
```

---

### 2.4 Enable the Scheduler Jobs for the First Time

Terraform creates every scheduler job **paused**. Run each workflow/job once by hand first, then enable its scheduler job:

| Job | How to enable |
|-----|---------------|
| `poc-simulator-tick`, `poc-micro-batch-<env>`, `poc-watchdog` | By hand: `gcloud scheduler jobs resume <job> --location=us-central1`. Terraform ignores `paused` on these (`ignore_changes`) because night-off/morning-on toggle them. |
| `poc-night-off`, `poc-morning-on`, `poc-full-load-<env>` | Set `night_off_schedule_paused = false` in `terraform/shared/terraform.tfvars` before first creation, or run `gcloud scheduler jobs resume <job> --location=us-central1` if already created (`poc-night-off` and `poc-morning-on` also ignore `paused` after creation). |

Do not enable `poc-watchdog` before the simulator and the Datastream stream are running, or it logs `watchdog_stale` every 5 minutes.

---

## 3. Approve a Held CRM Export

**What it is:** `poc-crm-loader` has a change-size guard (B5 / DQ42). If more than 50% of accounts change between exports (`change_ratio > 0.5`), the loader logs `HELD` and exits `0` so later exports wait behind it while dbt keeps building from the previous loaded export.

### 3.1 Check if an Export is Held

**Query** (`raw_crm.load_log` schema from `loaders/crm/create_raw_crm.py`):
```sql
SELECT export_ts, folder, status, change_ratio, approved, error_message, logged_at
FROM `<project>.raw_crm.load_log`
WHERE status = 'HELD'
ORDER BY logged_at DESC
LIMIT 5;
```

**You'll see:**
```
export_ts:     2026-11-24T15:00:00Z
folder:        gs://<project>-crm-exports/crm/export_ts=20261124T150000Z/
status:        HELD
change_ratio:  0.63  (63% of accounts changed)
approved:      false
error_message: change ratio 0.63 is above 0.5; run --approve export_ts=20261124T150000Z
```

**Check the alert email:** The guard logs `crm_guard_tripped` at `ERROR`, which triggers a team email alert.

---

### 3.2 Approve the Export

> **Important:** `crm_loader.py` reads **no environment variables**, and `--args` replaces the job's default CLI arguments, so you must include `--bucket`, `--prefix`, and `--project`. Also, **do not run `poc-crm-loader` while a micro-batch is running** (an overlap triggers the row-count guard and fails the run).

**After confirming the change in GCS is legitimate** (not a corrupted export), mark it approved:

```bash
gcloud run jobs execute poc-crm-loader \
  --region=us-central1 \
  --wait \
  --args="--bucket=<project>-crm-exports,--prefix=crm,--project=<project>,--approve=export_ts=20261124T150000Z"
```

**What it does:**
- Logs a new row in `raw_crm.load_log` with `status = 'HELD'`, `approved = TRUE`, and `error_message = 'approved by a person; will load on the next run'`.
- **Approving alone does not load the CSVs** — the **next** micro-batch (or another `gcloud run jobs execute poc-crm-loader --region=us-central1 --wait` using the job's default args) actually loads the export.

**Verify after approval + next loader run:**
```sql
SELECT export_ts, folder, status, approved, error_message, logged_at
FROM `<project>.raw_crm.load_log`
WHERE folder LIKE '%export_ts=20261124T150000Z%'
ORDER BY logged_at DESC;
-- After --approve: latest row is status='HELD', approved=true
-- After next loader/micro-batch run: latest row is status='LOADED', approved=true
```

---

### 3.3 Reject the Export

Only the `--approve` release flow exists in `poc-crm-loader` (B5). If a `HELD` export is genuinely corrupt and must be skipped or replaced, escalate to Dev 3 (loader owner). Do **not** edit `raw_crm.load_log` or delete GCS objects by hand without Dev 3.

---

## 4. Re-run a Failed Job

### 4.1 Re-run a Failed Micro-batch

In `poc-micro-batch-<env>`, all dbt work (`dbt source freshness`, `dbt build --exclude tag:daily`, `publish.py`, `upload_artifacts.py`, and — when the 8-minute throttle gate allows — `dbt run-operation freshness_check`) runs inside **one** `poc-dbt-runner-<env>` Cloud Run job execution (`build_publish`).

**Check recent runs:**
```sql
SELECT run_id, step_order, step, status,
       ROUND(TIMESTAMP_DIFF(finished_at, started_at, MILLISECOND) / 1000.0, 1) AS duration_sec,
       error, started_at
FROM `<project>.ops_dev.pipeline_run_steps`
WHERE DATE(started_at) = CURRENT_DATE()
ORDER BY started_at DESC, step_order DESC
LIMIT 20;
```

**Inspect all steps of a specific failed run:**
```sql
SELECT step_order, step, status,
       ROUND(TIMESTAMP_DIFF(finished_at, started_at, MILLISECOND) / 1000.0, 1) AS duration_sec,
       error, started_at
FROM `<project>.ops_dev.pipeline_run_steps`
WHERE run_id = '<run-id>'
ORDER BY step_order;
```

**Re-run the workflow:**
```bash
gcloud workflows run poc-micro-batch-dev --location=us-central1 --data="{}"
# For int (after E9):
# gcloud workflows run poc-micro-batch-int --location=us-central1 --data="{}"
```

**Common failures and fixes:**

| Failure | Cause | Fix |
|---------|-------|-----|
| `load_crm` step `FAILED` | Manifest/checksum error, header mismatch, or concurrent loader overlap (note: a `HELD` export exits `0` and lets dbt build from previous data) | Check `raw_crm.load_log` `error_message` or approve a held export (section 3.2); next micro-batch retries automatically |
| `build_publish` step `FAILED` | Inside `poc-dbt-runner-<env>`: either `dbt build` failed a model/test, `publish.py` failed, or `freshness_check` errored (note: `dbt source freshness` is warn-only and logs `source_freshness_warn` without failing, and a stale entity logs `freshness_breach` without failing `freshness_check`) | Check `poc-dbt-runner-dev` execution logs and downloaded `run_results.json` (section 7.6); if tests passed, check `bq ls --row_access_policies wh_dev.fct_alert` and `ops_dev.publish_log` |
| `freshness` step shows `SKIPPED` | Either < 480s since last `freshness` `SUCCESS` (throttled) or `run_freshness=false` | Normal behavior; read the `error` column (`last successful check Xs ago...`) |

---

### 4.2 Re-run a Failed Full Load

**Check the log:**
```sql
SELECT run_id, started_at, finished_at, status, error
FROM `<project>.ops_dev.full_load_log`
ORDER BY started_at DESC
LIMIT 5;
```

**Re-run the workflow:**
```bash
gcloud workflows run poc-full-load-dev --location=us-central1 --data="{}"
```

**What the two checks do to the run:** DQ39 drift makes the run **fail** (exit code 3) *after* the full rebuild has been published. DQ41 (an email-like value in `build_<env>`) stops the run *before* anything is published.

**Check DQ39 results:**
```sql
-- dq_result is shared with dbt's test results; DQ39 writes two rows per fact (one per direction)
SELECT invocation_id AS run_id, test_unique_id, failures, status, logged_at
FROM `<project>.ops_dev.dq_result`
WHERE test_name LIKE 'dq39_%'
ORDER BY logged_at DESC, test_unique_id;
```

**If DQ39 shows drift** (non-zero `failures` on a `dq39_*` row):
1. Identify which fact has drift
2. Check the incremental logic in `dbt/models/marts/<fact>.sql`
3. Look for late-arriving changes outside the lookback window
4. Raise with the dbt owner (Dev 1 or Dev 3)

---

### 4.3 Manually Trigger dbt Build

**If you need to test dbt without the full workflow:**

```bash
# Run dbt locally (requires dbt installed and profiles.yml configured)
cd dbt
dbt build --target dev

# Or run the full microbatch entrypoint (dbt build --exclude tag:daily + publish.py + upload_artifacts):
gcloud run jobs execute poc-dbt-runner-dev \
  --region=us-central1 \
  --args="microbatch" \
  --wait

# Or run a direct dbt command inside the Cloud Run job (no publish.py):
gcloud run jobs execute poc-dbt-runner-dev \
  --region=us-central1 \
  --args="dbt,build,--select,fct_alert,--target,dev" \
  --wait
```

---

## 5. Reservations

**What they are:** BI Engine and Enterprise Edition reservations for the benchmark (POC F, task F4). They cost money per hour, so create them only when needed and destroy them immediately after.

### 5.1 Create Reservations

> **Status (not wired yet in `terraform/shared`):** `terraform/modules/reservations/` currently contains only the F4 README placeholder (Dev 1). Confirm `enable_bi_engine` and `enable_enterprise_reservation` exist in `terraform/shared/` before editing `terraform/shared/terraform.tfvars`.

**Edit `terraform/shared/terraform.tfvars`:**
```hcl
# From Day 11 noon
enable_bi_engine = true

# Or from Day 12 morning
enable_enterprise_reservation = true
```

**Apply:**
```bash
cd terraform/shared
terraform apply -var-file=terraform.tfvars
```

**Verify BI Engine:**
```bash
bq show --reservation --location=us-central1 --project_id=<project>
```

**Verify Enterprise:**
```bash
bq show --reservation --project_id=<project> --location=us-central1 poc-bench-enterprise
bq show --reservation_assignment --project_id=<project> --location=us-central1
```

---

### 5.2 Destroy Reservations

**CRITICAL:** Reservations cost per hour. Destroy them as soon as the benchmark is done.

**Edit `terraform/shared/terraform.tfvars`:**
```hcl
enable_bi_engine = false
enable_enterprise_reservation = false
```

**Apply:**
```bash
cd terraform/shared
terraform apply -var-file=terraform.tfvars
```

**Verify in console:**
1. Open: https://console.cloud.google.com/bigquery/admin/reservations
2. Check: No reservations exist
3. Check: BI Engine capacity is 0

**Also verify programmatically:**
```bash
bq ls --reservation --location=us-central1 --project_id=<project>
# Should return empty or only default-pipeline

bq show --capacity_commitment --location=us-central1 --project_id=<project>
# Should show no active commitments
```

**Record the destruction time** in the Day 12 checklist.

---

## 6. Teardown

**What it is:** Shut down the POC on Day 12 to stop costs. Keep what the team decides; delete the rest.

### 6.1 Pre-teardown Checklist

**Before tearing down, confirm:**
- [ ] All acceptance tests passed and evidence saved (`scripts/acceptance/`, `docs/poc2/at37-evidence/`, `docs/poc2/security-report.md`)
- [ ] Benchmark results and cost model written (`docs/poc2/benchmark-results.md`, `docs/poc2/cost-model.md`)
- [ ] Security report complete with screenshots
- [ ] dbt docs and lineage screenshots saved (`docs/poc2/at37-evidence/`)
- [ ] Reservations destroyed (section 5.2)
- [ ] `scale` dataset deleted if created for POC F (section 6.3)

---

### 6.2 Pause Everything

**Stop the pipeline cleanly while keeping the resources:**
```bash
# 1. Pause all scheduler jobs (skip -int if E9 has not been applied)
for job in poc-simulator-tick poc-micro-batch-dev poc-micro-batch-int \
           poc-watchdog poc-full-load-dev poc-full-load-int \
           poc-night-off poc-morning-on; do
  gcloud scheduler jobs pause "$job" --location=us-central1
done

# 2. Pause the stream BEFORE stopping Cloud SQL: a stream left running behind a stopped database,
#    or paused late, makes the write-ahead log fill the disk. Wait until it shows PAUSED.
gcloud datastream streams update poc-cdc-stream --location=us-central1 --state=PAUSED
gcloud datastream streams describe poc-cdc-stream --location=us-central1 --format="value(state)"

# 3. Stop Cloud SQL
gcloud sql instances patch poc-ops-db --activation-policy=NEVER
```

**This stops costs from:**
- Cloud Run job executions
- Cloud SQL compute (storage still costs)
- Datastream replication

---

### 6.3 Delete Expensive Resources

**Delete the `scale` dataset** (10 GB, used only for POC F benchmarks):
```bash
bq rm -r -f -d <project>:scale
```

**If `scale` was added to `terraform/shared` during POC F**, remove it there too and apply so Terraform state matches:
```bash
cd terraform/shared
terraform apply -var-file=terraform.tfvars
```

**Delete old dbt artifacts:**
```bash
gsutil -m rm -r gs://<project>-dbt-artifacts/dev/*
# gsutil -m rm -r gs://<project>-dbt-artifacts/int/*   # if int exists
```

---

### 6.4 Full Teardown (Optional)

**Before running `terraform destroy` in `terraform/shared`**, remove the two live safeguards in `terraform/shared/crm_exports.tf`:
1. Set `deletion_protection = false` on `google_cloud_run_v2_job.crm_loader` (and run `terraform apply` first, otherwise `terraform destroy` refuses to delete `poc-crm-loader`).
2. Empty `gs://<project>-crm-exports` (or set `force_destroy = true` on `google_storage_bucket.crm_exports` and apply first), because `force_destroy = false` blocks bucket deletion.

**If the team decides to tear down everything:**

```bash
# Each environment has its own state: initialize before every destroy (skip int if E9 is not applied)
cd terraform/env
terraform init -reconfigure "-backend-config=int.backend.hcl"
terraform destroy "-var-file=int.tfvars"
terraform init -reconfigure "-backend-config=dev.backend.hcl"
terraform destroy "-var-file=dev.tfvars"

# Destroy shared resources last (after releasing crm_loader deletion_protection / crm_exports bucket above)
cd ../shared
terraform init -reconfigure "-backend-config=backend.hcl"
terraform destroy "-var-file=terraform.tfvars"
```

Destroying `shared` also removes the Cloud Build service accounts and triggers, so nothing deploys automatically afterwards.

**What survives:**
- Terraform state bucket (manual deletion)
- Any datasets created outside Terraform (`raw_crm`, `sim_g2_datalake` tables) unless deleted with `bq rm -r -f -d`
- Phase 1 resources in `poc_dwh_dev` and `poc_analytics_dev`
- Cloud Build history and GCP Audit logs
- Enabled project APIs (`datalineage.googleapis.com` has `disable_on_destroy = false`)

**What's deleted:**
- All `ops_<env>`, `wh_<env>`, `sec_<env>` datasets (and `sim_g2_datalake` dataset if in shared state)
- Cloud SQL instance (`poc-ops-db`) and Datastream stream (`poc-cdc-stream`)
- Cloud Run jobs and Workflows + Scheduler jobs
- GCS buckets (`<project>-dbt-docs`, `<project>-dbt-artifacts`, and `<project>-crm-exports` once emptied)

---

## 7. Where to Look

### 7.1 Run Logs

**What is recorded where.** Only some components keep a row in BigQuery. The rest write only to Cloud Logging (`gcloud logging read`) and to the Workflows execution history.

| Component | Persistent record in BigQuery | Also in Cloud Logging |
|-----------|-------------------------------|-----------------------|
| `poc-micro-batch-<env>` | `ops_<env>.pipeline_run_steps`: steps `init`, `single_run`, `load_crm`, `build_publish` (includes source freshness warn-only + dbt build + publish + gated freshness_check), `freshness` (`SUCCESS`/`SKIPPED`), and `run_total` | yes |
| `poc-full-load-<env>` | `ops_<env>.full_load_log`: one row per run | yes |
| `full_load.py` (inside the dbt job) | `ops_<env>.dq_result`: the DQ39 drift results, one row per fact per run | yes |
| `publish.py` (inside the dbt job) | `ops_<env>.publish_log`, `ops_<env>.publish_policy_state` | yes |
| `freshness_check` (inside the dbt job) | `ops_<env>.freshness_result` | yes |
| `poc-watchdog`, `poc-night-off`, `poc-morning-on` | **none** | yes: the only record, plus the execution history |

**Who creates what.** Terraform (`terraform/env`, module `bq_env`) creates only the dataset `ops_<env>`. Every table in it is created by its writer on that writer's first run:

| Table | Created by, on its first run |
|-------|------------------------------|
| `pipeline_run_steps` | the micro-batch workflow (`ensure_log_table`) |
| `full_load_log` | the full-load workflow (`ensure_log_table`) |
| `dq_result` | `full_load.py` (`ops_tables.sql`) |
| `publish_log`, `publish_policy_state` | `publish.py` |
| `freshness_result` | the `freshness_check` macro |

No writer can create the dataset, so apply `terraform/env` before running any of them: a missing `ops_<env>` causes a 404 failure.

**Micro-batch runs:**
```sql
SELECT run_id, step_order, step, status,
       ROUND(TIMESTAMP_DIFF(finished_at, started_at, MILLISECOND) / 1000.0, 1) AS duration_sec,
       error, started_at
FROM `<project>.ops_dev.pipeline_run_steps`
WHERE DATE(started_at) = CURRENT_DATE()
ORDER BY started_at DESC, step_order DESC;
```

**Full load runs:**
```sql
SELECT run_id, started_at, finished_at, status, error
FROM `<project>.ops_dev.full_load_log`
ORDER BY started_at DESC
LIMIT 10;
```

**Workflow and Cloud Run job executions:**
```bash
gcloud workflows executions list poc-micro-batch-dev --location=us-central1 --limit=10
gcloud workflows executions describe <execution-id> --workflow=poc-micro-batch-dev --location=us-central1
gcloud run jobs executions list --job=poc-dbt-runner-dev --region=us-central1 --limit=10
```

---

### 7.2 Publish Logs

**Recent publishes:**
```sql
SELECT run_id, invocation_id, published_at,
       ARRAY_LENGTH(tables) AS table_count
FROM `<project>.ops_dev.publish_log`
ORDER BY published_at DESC
LIMIT 10;
```

**Check if publish happened:**
```sql
SELECT MAX(published_at) AS last_publish,
       TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), MAX(published_at), MINUTE) AS minutes_ago
FROM `<project>.ops_dev.publish_log`;
```

---

### 7.3 Freshness Results

**Recent checks:**
```sql
SELECT entity, age_minutes, promise_minutes, breached, checked_at
FROM `<project>.ops_dev.freshness_result`
ORDER BY checked_at DESC
LIMIT 20;
```

**Current breaches:**
```sql
SELECT entity, age_minutes, promise_minutes,
       age_minutes - promise_minutes AS minutes_late
FROM `<project>.ops_dev.freshness_result`
WHERE breached
  AND checked_at > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 MINUTE)
ORDER BY age_minutes DESC;
```

---

### 7.4 DQ39 Drift Results

**Recent comparisons:**
```sql
SELECT invocation_id AS run_id, test_unique_id, failures, status, logged_at
FROM `<project>.ops_dev.dq_result`
WHERE test_name LIKE 'dq39_%'
ORDER BY logged_at DESC, test_unique_id
LIMIT 20;
```

**Any non-zero diffs:**
```sql
SELECT invocation_id AS run_id, REGEXP_EXTRACT(test_name, r'^dq39_(.*)$') AS fact,
       SUM(failures) AS total_diff, MAX(logged_at) AS logged_at
FROM `<project>.ops_dev.dq_result`
WHERE test_name LIKE 'dq39_%'
GROUP BY 1, 2
HAVING total_diff > 0
ORDER BY logged_at DESC;
```

---

### 7.5 Alert Emails

**Monitoring alert policies (`terraform/modules/monitoring/main.tf`) email `alert_email` (`terraform/shared/terraform.tfvars`) for:**
1. A failed `poc-*` workflow execution (includes a full load ending with DQ39 drift, exit code 3)
2. Freshness breaches (`jsonPayload.event="freshness_breach"` at `severity>=ERROR`)
3. Watchdog stale (`jsonPayload.event="watchdog_stale"` at `severity>=ERROR`)
4. CRM guard tripped (`jsonPayload.event="crm_guard_tripped"` at `severity>=ERROR`)

There is no separate DQ39 policy: drift fails `poc-full-load-<env>`, triggering policy 1. While `alert_email` is empty, policies exist but notify nobody.

**Check in Cloud Logging:**
```bash
gcloud logging read 'severity>=ERROR AND (
  jsonPayload.event="freshness_breach" OR
  jsonPayload.event="watchdog_stale" OR
  jsonPayload.event="crm_guard_tripped"
)' --limit=20 --format=json
```

**Also check warn-only source freshness alerts (`severity=WARNING` inside `poc-dbt-runner-<env>`):**
```bash
gcloud logging read 'jsonPayload.event="source_freshness_warn"' --limit=10 --format=json
```

---

### 7.6 dbt Artifacts

**After each run, `dbt/entrypoint.sh` (via `orchestration/publish/upload_artifacts.py`) copies `run_results.json` and `manifest.json` from `/app/dbt/target` to GCS under `<env>/<run_id>/`:**
```bash
# List recent runs
gsutil ls gs://<project>-dbt-artifacts/dev/

# Download a run's artifacts
gsutil -m cp -r gs://<project>-dbt-artifacts/dev/<run-id>/ /tmp/

# Check which models/tests ran or failed
cat /tmp/<run-id>/run_results.json | jq '.results[] | {node: .unique_id, status: .status, duration: .execution_time}'
```

**Files per run:**
- `run_results.json` - Which models/tests ran, status, timing
- `manifest.json` - Full project structure and compiled SQL

---

### 7.7 BigQuery Jobs History

**Find recent jobs:**
```sql
SELECT job_id, user_email, statement_type,
       start_time, end_time,
       TIMESTAMP_DIFF(end_time, start_time, SECOND) AS duration_sec,
       total_bytes_billed, error_result.reason AS error
FROM `region-us-central1`.INFORMATION_SCHEMA.JOBS_BY_PROJECT
WHERE creation_time > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 HOUR)
ORDER BY creation_time DESC
LIMIT 20;
```

**Jobs by a service account:**
```sql
SELECT job_id, statement_type, start_time, error_result.reason
FROM `region-us-central1`.INFORMATION_SCHEMA.JOBS_BY_PROJECT
WHERE user_email = 'sa-dwh-writer-dev@<project>.iam.gserviceaccount.com'
  AND creation_time > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 6 HOUR)
ORDER BY creation_time DESC;
```

---

### 7.8 Datastream Replication Lag

**Check the stream status:**
```bash
gcloud datastream streams describe poc-cdc-stream --location=us-central1
```

**Check replication lag in Cloud SQL:**
```sql
-- Connect to Cloud SQL as postgres user
SELECT slot_name, active, restart_lsn, confirmed_flush_lsn
FROM pg_replication_slots
WHERE slot_name = 'poc_slot';
```

**If the slot is inactive for more than 1 hour while Cloud SQL is running,** the write-ahead log grows and the disk fills. Always pause the stream and wait for `PAUSED` before stopping Cloud SQL (see section 2.1).

---

## Common Issues

| Symptom | Likely Cause | Check | Fix |
|---------|--------------|-------|-----|
| Micro-batch fails at `build_publish` | dbt test failed, `publish.py` failed, or `freshness_check` errored | `ops_dev.pipeline_run_steps` & `poc-dbt-runner-dev` logs / `run_results.json` | Check failing node in `run_results.json` or `dq_dev.*`; for policies run `bq ls --row_access_policies wh_dev.fct_alert` |
| Freshness breach email | Simulator (`poc-simulator-tick`) or Datastream paused | `ops_dev.freshness_result` & Cloud Logging | Resume (section 2.2) |
| Publish skipped | `dbt build` exited non-zero | `ops_dev.pipeline_run_steps`, `ops_dev.publish_log` | Fix dbt test/model failure and re-run micro-batch |
| DQ39 non-zero | Incremental logic missed data | `ops_dev.dq_result` | Check incremental model logic |
| CRM guard email | >50% of accounts changed (`change_ratio > 0.5`) | `raw_crm.load_log` | Approve via section 3.2 (or escalate to Dev 3) |
| Cloud SQL disk full | Replication slot lag / Datastream paused while DB stayed running | `pg_replication_slots` | Pause stream before stopping Cloud SQL |

---

## Emergency Contacts

| Role | Person | Email | Responsible For |
|------|--------|-------|-----------------|
| Coordinator | Dev 5 | _(fill in)_ | Gates, PO contact, questions |
| Infrastructure | Dev 4 | _(fill in)_ | Terraform, workflows, Cloud SQL, teardown |
| Security | Dev 2 | _(fill in)_ | Row policies, identities, Datastream, night-off |
| Data Pipeline | Dev 3 | _(fill in)_ | Simulator, CRM loader, incremental models |
| dbt Models | Dev 1 | _(fill in)_ | dbt models, tests, parity, physical design |

---

## References

- **Detailed Plan:** `docs/GKS-POC-Phase2-detailed-plan.md`
- **POC E Execution Plan:** `docs/poc2/poc-e-execution-plan.md`
- **E10 Lineage & Docs Verification:** `docs/poc2/e10-lineage-verification.md` (evidence in `docs/poc2/at37-evidence/`)
- **Security Report:** `docs/poc2/security-report.md`
- **Benchmark Results:** `docs/poc2/benchmark-results.md` (to be written, POC F)
- **Cost Model:** `docs/poc2/cost-model.md` (to be written, POC F)
- **dbt Docs:** `https://storage.cloud.google.com/<project>-dbt-docs/dev/index.html`

---

**End of Runbook**
