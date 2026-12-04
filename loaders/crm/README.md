# loaders/crm

**Owner:** Dev 3  
**Tasks:** B3, B5

`poc-crm-loader` is a Cloud Run job. It loads complete CRM export folders from GCS into `raw_crm`, once each, and holds
an export that changes too many accounts (DQ42).

| File | What it is |
| --- | --- |
| `crm_loader.py` | The loader. All settings are command-line arguments; it reads no environment variables |
| `create_raw_crm.py` | Creates the `raw_crm` dataset, the three landing tables and `load_log` |
| `make_test_exports.py` | Writes test export folders (including a big-change one) |
| `Dockerfile`, `requirements.txt` | The image. Cloud Build builds it on every merge to main, tagged with the commit SHA |
| `tests/` | `python -m pytest loaders/crm/tests` (no network: GCS and BigQuery are faked) |

## The automatic flow

```
poc-simulator-tick (every 5 min)  ->  poc-source-simulator  ->  gs://<project>-crm-exports/crm/export_ts=<ts>/
                                                                 account.csv store.csv work_order.csv  manifest.json (last)
poc-micro-batch-<env> (every 15 min):  load_crm (this job)  ->  dbt build  ->  publish
```

- **An hour is never skipped by a late tick.** Every simulator tick writes any of the last 4 hourly exports that has no
  `manifest.json` yet, oldest first. A complete export is never rewritten.
- **Only complete exports are read.** A folder without `manifest.json` does not exist as far as the loader is concerned.
  With a manifest, the loader still checks that all three files are listed, no other file is there, and every size and MD5 matches.
- **Exactly once.** `raw_crm.load_log` has one row per attempt; the newest row of an `export_ts` decides:
  `LOADED` is skipped, `HELD` waits for a person, `FAILED` (or no row) is loaded again after removing any rows that export left behind.
  After loading, the loader counts the rows per table; if another loader ran at the same time the count is wrong and the run fails and cleans up.
- **One loader at a time.** A run first takes a lock (`raw_crm.load_lock`, see below). If another loader holds it, this run exits 0 and loads nothing.
  The row count check above stays as a second line of defence.

## Arguments

```
python crm_loader.py --bucket <bucket> [--prefix crm] [--project <project>] [--dataset raw_crm] [--location us-central1]
python crm_loader.py --bucket <bucket> --approve export_ts=<YYYYMMDDTHHMMSSZ>
```

The Cloud Run job (`terraform/shared/crm_exports.tf`) and the workflow (`orchestration/micro_batch.workflow.yaml`, step
`load_crm`) both pass `--bucket`, `--prefix` and `--project`.

## The lock (one loader at a time)

`raw_crm.load_lock` has one row (`lock_name = crm_loader`) with `holder`, `acquired_at` and `expires_at`. The table is created by the
loader on its first run if it is missing (or by `create_raw_crm.py`); `sa-crm-loader` already has the rights for that.

- **Taking it** is one atomic `MERGE`: the row changes for the one run that finds it free (no holder, or `expires_at` in the past).
  Two loaders started at the same moment cannot both change it. The holder is `<Cloud Run execution>:<random>`.
- **Releasing it** happens in a `finally` block: after a good run, after a failed export, after an exception, and on SIGTERM
  (a Cloud Run timeout or a cancelled execution). A release only changes the row if this run is still the holder.
- **Stale locks.** Every lock expires `LOCK_TTL_SECONDS` (960 s) after it was taken or last renewed, whatever the holder says. That is longer
  than the job timeout (900 s), so a loader that is alive never loses its lock, and a loader that was killed leaves it for at most
  about 16 minutes. The run renews it before each export it processes, which covers a manual run that has no job timeout.
- **`--approve`** does not need the lock. It writes one `load_log` row for an export that is already HELD and loads nothing.
- **If the lock cannot be used at all** (the table or the statements fail), the run does not load: exit 1, event `crm_loader_lock_unavailable`.
  Without the lock exclusivity cannot be guaranteed.

Running the loader by hand is safe at any time: if a micro-batch run holds the lock, the manual run steps aside with exit 0.

To look at the lock (read-only):

```sql
SELECT holder, acquired_at, expires_at, expires_at < CURRENT_TIMESTAMP() AS expired
FROM `<project>.raw_crm.load_lock`;
```

Normally nothing has to be done: an expired lock is taken over by the next run. Only if you are sure that no loader is running and you
cannot wait for the expiry, free it by hand (this writes to a shared table, so ask the loader owner first):

```sql
UPDATE `<project>.raw_crm.load_lock` SET holder = NULL, expires_at = CURRENT_TIMESTAMP() WHERE lock_name = 'crm_loader';
```

## When something is not normal

| Log line / status | What it means | What the pipeline does | What you do |
| --- | --- | --- | --- |
| `HELD`, `crm_guard_tripped` (alert email) | More than 50% of the accounts changed since the last loaded export. Nothing was loaded | Exit 0. Later exports wait behind it. dbt runs on the data loaded last | Look at the export. If it is right: run the job once with `--approve export_ts=<ts>`; the next micro-batch loads it. The guard is never approved automatically |
| `FAILED` | Bad manifest, checksum, header, row count, or the load itself failed. Partial rows are removed | Exit 1. The workflow fails, dbt does not run, the failed-workflow alert fires. The next run tries again | Read `error_message` in `raw_crm.load_log`; fix the cause. No manual retry is needed |
| `crm_loader_busy` (WARNING), exit 0 | Another loader holds the lock (a micro-batch run and a manual run at the same time) | Nothing is loaded by this run. The pipeline goes on. No alert | Nothing. The next run tries again |
| `crm_loader_stale_lock_taken` (WARNING) | A lock left by a loader that died had expired and this run took it over | The run goes on and loads normally | Nothing. Look at the previous holder's execution logs if it keeps happening |
| `crm_loader_lock_lost` (ERROR), exit 1 | The run's lock expired and another loader took it, or a renewal failed. The run stopped before the next export | The workflow fails. The next run starts again under a fresh lock | Check why a run took longer than the lock time |
| `crm_loader_lock_unavailable` (ERROR), exit 1 | The lock table or its statements failed (permissions, BigQuery) | Nothing is loaded. The workflow fails | Read the error in the log line; check `sa-crm-loader` on `raw_crm` |
| `crm_loader_lock_release_failed` (WARNING) | The lock could not be released at the end | The result of the run is unchanged. The lock frees itself when it expires | Nothing |
| No new `LOADED` rows for hours | The simulator is not writing (job, scheduler, or `CRM_BUCKET`) | The `freshness` check on `raw_crm` reports it | Check `poc-simulator-tick` and the simulator job's logs |

You can run the loader by hand while a micro-batch is running: the lock makes one of the two step aside.

## Release a HELD export

```
gcloud run jobs execute poc-crm-loader --region us-central1 --wait \
  --args="--bucket=<bucket>,--prefix=crm,--project=<project>,--approve=export_ts=<ts>"
```
