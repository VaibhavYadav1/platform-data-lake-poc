# Automation design, IAM and access control

**Nothing in this document has been built, deployed or granted.** It is the design to review before approval. No Cloud Run Job, Cloud Scheduler job, service account, role or Terraform change exists for the dashboard.

## 1. Automation design (later)

```
Cloud Scheduler  --(HTTP :run, OAuth as sa-orchestrator)-->  Cloud Run Job  --> main.py forecast --export-bigquery
                                                                                    |
                                                    BigQuery reporting dataset  <---+--->  Looker Studio
```

This is the same pattern the repo already uses for the source simulator (`terraform/shared/simulator.tf`): a Cloud Run Job, a scheduler that calls the job's `:run` endpoint as `sa-orchestrator`, `retry_count = 0` on the scheduler because the job has its own retries, and the scheduler created paused. Adding it would be a Terraform change in `terraform/shared` plus an image build, each needing approval.

### The code already runs in a job

- **Exit codes** a job runner understands: `0` success (including "already published"), `2` bad options, permissions, pricing or extraction problem, `3` export failed. Any non-zero fails the execution, so Cloud Run retries it.
- **Stable run id.** Cloud Run sets `CLOUD_RUN_EXECUTION` (the execution name, shared by the retried tasks of one execution). The exporter turns it into `run_id = cr-<execution name>`, so a retried task is the **same run**: if the first try already published, the retry is a no-op; if it failed halfway, the retry publishes under a new `export_id` and exactly one copy becomes visible. `CLOUD_RUN_JOB` marks `trigger = cloud_run_job` in the metadata.
- **Credentials** come from the job's service account through Application Default Credentials. No key file, API key or secret is needed.
- **No local state.** `--out-dir` is optional; the report is printed to the job log.

### Container configuration (proposal)

| Item | Value |
|---|---|
| Base image | `python:3.11-slim` (the dev machine's 3.10 works but Google's client libraries warn that 3.10 is out of support) |
| Contents | `scripts/cost_estimator/*.py`, `scripts/cost_estimator/dashboard/`, a runtime requirements file with `google-auth`, `requests`, `google-cloud-bigquery` (without `pytest`) |
| Command | `python scripts/cost_estimator/main.py forecast --from-actual --days 30 --free-tier disabled --export-bigquery` |
| Resources | 1 vCPU, 512 MiB; the run takes about 30 seconds |
| Task count, retries, timeout | 1 task, `max_retries` 2, timeout 600 s |
| Region | `us-central1`, the same as the BigQuery location |
| Service account | a dedicated one, for example `sa-cost-estimator` |

### Environment variables

| Variable | Meaning |
|---|---|
| `GCP_QUOTA_PROJECT` | Project charged for API calls: `gks-datalake-poc2-dev`. Needed because the Catalog API call otherwise uses the credential's own quota project. |
| `CLOUD_RUN_EXECUTION`, `CLOUD_RUN_JOB` | Set by Cloud Run: stable run id and trigger. Do not set them yourself. |

Everything else is a command-line flag in the job's arguments (`--days`, `--source`, `--free-tier`, `--scenario`, `--reporting-dataset`, ...). `GCP_BILLING_API_KEY` is not needed and should not be used in a job.

### Frequency

Once a day, for example 07:00 UTC. The history window and the billing export both change daily, and the export lags by about a day, so more often adds nothing. A run is cheap: about 20 small read queries and 7 load jobs. A weekly schedule would also work. With 12 days of history the forecast is "preliminary" whichever you choose; the dashboard will start to mean something as history reaches 30 days.

### Retry and failure handling

| Event | Behaviour |
|---|---|
| Transient BigQuery error during a load | Retried up to 4 times with 1, 2 and 4 second backoff, with the same job id. |
| Task fails (exit 2 or 3) | Cloud Run retries the task up to `max_retries`. Same `CLOUD_RUN_EXECUTION`, so same `run_id`. |
| All retries fail | The execution is marked failed. The run is not visible in the dashboard. If the export reached the load stage, a `FAILED` metadata row says why. |
| Task retried after success | Writes nothing. |
| Scheduler fires while a run is going | Two executions have different names, so two runs. Both publish; the later one is the latest. No overlap harm: each run is complete and independent. |

Suggested alerts (not created): Cloud Monitoring on failed executions of the job (`run.googleapis.com/job/completed_execution_count` with `result = failed`), and a check that the latest run is not older than about 36 hours:

```sql
SELECT TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), execution_timestamp, HOUR) AS hours_old
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs`
WHERE is_latest_run;
```

### How the latest successful forecast is identified

`v_runs` keeps one row per run that has a `SUCCEEDED` metadata row and ranks them by `execution_timestamp`. `run_rank = 1` (`is_latest_run = TRUE`) is the latest successful forecast. Every data view joins to it, so failed and partial runs never appear. A scheduled run that fails leaves the previous good run as the latest.

## 2. IAM: the minimum

Nothing below has been granted. This lists what each identity needs, not what exists. Where I am not certain a predefined role is enough, it says so.

### The estimator (the Cloud Run Job's service account, or the person running it manually)

| Purpose | Role or permission | Scope |
|---|---|---|
| Run queries and load jobs | `roles/bigquery.jobUser` (`bigquery.jobs.create`) | the project |
| Read job history for all users (`JOBS_BY_PROJECT`, `JOBS_TIMELINE_BY_PROJECT`) | `bigquery.jobs.listAll`, which `roles/bigquery.resourceViewer` includes (16 permissions), or a custom role holding that one permission. Note the permission also allows reading other users' query text; the estimator selects only counts and bytes. | the project |
| Read current table sizes (`<dataset>.__TABLES__`) | `roles/bigquery.dataViewer` on each source dataset. A third-party guide ties `__TABLES__` to `bigquery.tables.getData` and `roles/bigquery.metadataViewer` does not include it (checked in the role definition); no Google page found. This also lets the identity read table contents. **Narrower alternative (needs a code change):** read `INFORMATION_SCHEMA.TABLE_STORAGE_BY_PROJECT` with `roles/bigquery.metadataViewer` at project level (metadata only, and it also gives active/long-term and logical/physical bytes). Or run with `--no-storage`. | each source dataset, or the project |
| Read the billing export | `roles/bigquery.dataViewer` | the `billing_export` dataset only |
| Call the Cloud Billing Catalog API | `serviceusage.services.use`, for example `roles/serviceusage.serviceUsageConsumer` | the quota project. The `cloudbilling.googleapis.com` API is already enabled. |
| **Write the reporting tables** | **Tightest:** a custom role with `bigquery.datasets.get`, `bigquery.tables.get`, `bigquery.tables.getData`, `bigquery.tables.updateData`. **Simpler:** `roles/bigquery.dataEditor`. | the reporting dataset only |

The estimator never creates, deletes or updates tables or datasets, and its writes are appends. `dataEditor` would technically allow more than that, which is why the custom role is the tighter choice. It must **not** hold a write role on any source dataset.

### Looker Studio

| Who | What they need |
|---|---|
| **Owner of the data sources** (owner's credentials, recommended) | `roles/bigquery.dataViewer` on the reporting dataset (or `bigquery.tables.get`, `bigquery.tables.getData`, `bigquery.datasets.get`) and `roles/bigquery.jobUser` on the project that runs the report's queries |
| **Viewers of the report** | **No BigQuery access** with owner's credentials. They need only the report's sharing permission. |
| Viewers with viewer's credentials | Not recommended: each would need the dataset read role and a project to run queries in. |

### One-time setup (a person, not the estimator)

Creating the dataset, tables and views needs a role that can create them on the dataset, for example `roles/bigquery.dataOwner` on a newly created dataset, or `roles/bigquery.admin` to the person who creates it. These are for a human to use once, then drop.

### Scheduler and job plumbing (later)

| Purpose | Role |
|---|---|
| Scheduler calls the job | `roles/run.invoker` on the job for `sa-orchestrator` (the repo's existing pattern) |
| The job pulls its image | `roles/artifactregistry.reader` on the repository |

## 3. Access control and security

- **Owner's versus viewer's credentials.** Owner's credentials mean one identity's access serves every viewer: simple for the team and the recommended setup, but whoever the report is shared with sees everything the data sources expose. Viewer's credentials give per-person authorisation but force each person to have BigQuery access and a billing project. See Google's [Data credentials](https://docs.cloud.google.com/looker/docs/studio/data-credentials-article) page. Service account credentials are available for BigQuery data and must be set up by a Workspace or Cloud Identity administrator.
- **What is in the tables.** Cost estimates, billed amounts from the Cloud Billing export (gross, credits, net), usage volumes, dataset sizes. **No user, service-account or e-mail identity**: the exporter masks them, and daily usage is per profile (`all`, `pipeline`), not per person. Free text is scrubbed of e-mail addresses and credential-looking strings.
- **Keeping unauthorised users out.**
  1. Grant the reporting dataset to a named Google group, never to `allUsers` or `allAuthenticatedUsers`.
  2. Share the Looker Studio report with named people or a group. Do not use "anyone with the link".
  3. Connect Looker Studio to the `v_*` views, not the base tables, so a data source exposes only published runs.
  4. Keep the estimator's write role on the reporting dataset only. Keep the billing export read role on the export dataset only.
  5. Dataset access is audited: BigQuery data-access audit logs record the owner's queries. The project already has an audit sink (`audit_logs`), but I did not check that data-access logging is enabled for BigQuery.
- **Do team members need direct BigQuery access?** No. With owner's credentials, viewers need only the report. Anyone who edits the report's data sources, or maintains the views, needs BigQuery access on the reporting dataset.
- **Secrets.** There are none in this design: no API key, no key file. Do not pass `GCP_BILLING_API_KEY` to a job.

## 4. What approval would unlock, in order

1. Create the reporting dataset and tables (`dashboard/schema.sql`), then the views (`dashboard/views.sql`).
2. Grant the roles above to the person who will run the first manual export.
3. Run one manual `--export-bigquery`; inspect `v_runs` and `v_kpi_latest`.
4. Build the Looker Studio report (`LOOKER_STUDIO_SETUP.md`).
5. Only then: the service account, the image, the Cloud Run Job and the scheduler, through the repo's Terraform and Cloud Build, each with its own approval.
