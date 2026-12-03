"""poc-crm-loader: load complete CRM export folders from GCS into BigQuery raw_crm (POC B, tasks B3 and B5).

Bucket layout:   <prefix>/export_ts=<YYYYMMDDTHHMMSSZ>/{account.csv, store.csv, work_order.csv, manifest.json}
manifest.json:   {"export_ts": "...", "files": [{"name": "account.csv", "size": 123, "md5": "<hex>"}, ...]}   (written last)

One run:
  0. Take the loader lock (raw_crm.load_lock, one atomic MERGE). If another loader holds it, exit 0 and load nothing.
  1. List the folders that have a manifest.json, oldest first.
  2. Skip folders whose newest load_log row is LOADED.
  3. Stop at the first HELD folder that has not been approved.
  4. Validate the folder: every file listed, present, size and MD5 match.
  5. Change-size guard (DQ42): more than 50% of accounts changed since the last loaded export -> HELD, stop.
  6. Load the three CSVs with WRITE_APPEND, the explicit schema and skip_leading_rows=1.
  7. On any failure delete that export_ts's rows from the landing tables, log FAILED, stop (the next run retries).
  8. Write a load_log row for every outcome.
  9. Release the lock, however the run ended (success, a failed folder, an exception, SIGTERM). If the process is killed
     anyway, the lock frees itself when it expires (LOCK_TTL_SECONDS, longer than the job's 900 s timeout).

Approval:  python crm_loader.py --approve export_ts=<YYYYMMDDTHHMMSSZ>   releases a HELD folder; the next run loads it.
Exit code: 0 normal (including HELD, and "another loader is running"), 1 if a folder FAILED or the lock could not be used.

Why a BigQuery row and not a GCS object: sa-crm-loader can only read the exports bucket, and it already writes raw_crm.
BigQuery runs DML on one table as serializable transactions, so of two concurrent MERGEs on the lock row only one sees
the row free and changes it.
"""
from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import os
import signal
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from google.api_core.exceptions import GoogleAPICallError, NotFound
from google.cloud import bigquery, storage

from create_raw_crm import DEFAULT_DATASET, DEFAULT_LOCATION, DEFAULT_PROJECT, TABLES, build_table, schema_fields

LOADED, HELD, FAILED = "LOADED", "HELD", "FAILED"
THRESHOLD = 0.5  # approved: more than 50% changed -> HELD
FILE_TABLE = {"account.csv": "account_landing", "store.csv": "store_landing", "work_order.csv": "work_order_landing"}
FOLDER_PREFIX = "export_ts="
TS_FORMAT = "%Y%m%dT%H%M%SZ"

# The loader lock (H-b). One row in raw_crm.load_lock.
LOCK_NAME = "crm_loader"
# The Cloud Run job is killed after 900 s (terraform/shared/crm_exports.tf). A lock lasts longer than that, so a loader
# that is still alive can never lose its lock, and one that died frees it after at most this long. A run also pushes the
# expiry forward before each export, which covers a manual run that is not limited by the job timeout.
LOCK_TTL_SECONDS = 960
LOCK_RETRIES = 3  # BigQuery fails the later of two colliding DML statements with "could not serialize access"


class LoaderError(Exception):
    pass


@dataclass
class State:
    status: str
    approved: bool


# ---------------------------------------------------------------- pure functions (unit tested) -------------

def parse_ts(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def folder_ts(folder_name: str) -> datetime:
    """'export_ts=20261120T080000Z' -> datetime."""
    return datetime.strptime(folder_name[len(FOLDER_PREFIX):], TS_FORMAT).replace(tzinfo=timezone.utc)


def manifest_ts(value: str) -> datetime | None:
    """The manifest's export_ts, in the folder format (20261120T080000Z) or ISO."""
    try:
        return datetime.strptime(value, TS_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            return parse_ts(value)
        except ValueError:
            return None


def md5_hex(b64: str) -> str:
    """GCS reports md5 as base64; the manifest uses hex."""
    return base64.b64decode(b64).hex()


def change_ratio(previous: set[tuple[str, datetime | None]], current: set[tuple[str, datetime | None]]) -> float | None:
    """Changed rows / rows in the previous export. None when there is no previous export.

    Changed rows: (account_id, updated_at) pairs that are new, plus accounts that disappeared from the previous export.
    """
    if not previous:
        return None
    new_pairs = current - previous
    previous_ids = {a for a, _ in previous}
    current_ids = {a for a, _ in current}
    disappeared = previous_ids - current_ids
    return (len(new_pairs) + len(disappeared)) / len(previous)


def guard_trips(ratio: float | None, threshold: float = THRESHOLD) -> bool:
    return ratio is not None and ratio > threshold


def guard_event(export_name: str, ratio: float) -> dict:
    """The log line for a held export (DQ42). Cloud Run turns a JSON line on stdout into jsonPayload and its "severity"
    key into the log severity. The log metric crm_guard_tripped counts only severity>=ERROR
    (terraform/modules/monitoring), so without the key the line is logged at DEFAULT severity and the alert never fires."""
    return {"severity": "ERROR", "event": "crm_guard_tripped", "export_ts": export_name, "change_ratio": round(ratio, 4)}


def read_account_pairs(csv_bytes: bytes) -> set[tuple[str, datetime | None]]:
    reader = csv.DictReader(io.StringIO(csv_bytes.decode("utf-8")))
    return {(r["account_id"], parse_ts(r["updated_at"])) for r in reader}


def new_holder() -> str:
    """Who is asking for the lock: the Cloud Run execution (when there is one) and a random part, so that two
    processes never share a holder name."""
    return f"{os.environ.get('CLOUD_RUN_EXECUTION') or 'local'}:{uuid.uuid4().hex[:8]}"


def lock_event(event: str, severity: str, **fields) -> str:
    """A log line for the lock. Cloud Run logs the severity key as the severity; only crm_guard_tripped feeds an alert."""
    return json.dumps({"severity": severity, "event": event, **fields}, default=str)


def terminate(signum, frame):  # noqa: ARG001
    """SIGTERM (a Cloud Run timeout or a cancelled execution): leave through SystemExit so the lock is released."""
    raise SystemExit(128 + signum)


# ---------------------------------------------------------------- GCS --------------------------------------

def discover(gcs: storage.Client, bucket: str, prefix: str) -> dict[datetime, dict[str, storage.Blob]]:
    """Folders that have a manifest.json, as {export_ts: {file name: blob}}, oldest first."""
    folders: dict[str, dict[str, storage.Blob]] = {}
    for blob in gcs.list_blobs(bucket, prefix=f"{prefix}/{FOLDER_PREFIX}"):
        parts = blob.name[len(prefix) + 1:].split("/", 1)
        if len(parts) == 2 and parts[1]:
            folders.setdefault(parts[0], {})[parts[1]] = blob
    found = {folder_ts(name): files for name, files in folders.items() if "manifest.json" in files}
    return dict(sorted(found.items()))


def check_csv(name: str, data: bytes, ts: datetime) -> int:
    """Structure of one export file: header equals the landing table's columns, every row carries the folder's
    export_ts and has one value per column. Returns the number of data rows (what the load job should load)."""
    expected = [c.name for c in TABLES[FILE_TABLE[name]].columns]
    rows = list(csv.reader(io.StringIO(data.decode("utf-8"))))
    if not rows or rows[0] != expected:
        raise LoaderError(f"{name}: header {rows[0] if rows else '(empty file)'} is not {expected}")
    ts_col = expected.index("export_ts")
    for line, row in enumerate(rows[1:], start=2):
        if len(row) != len(expected):
            raise LoaderError(f"{name} line {line}: {len(row)} values, expected {len(expected)}")
        try:
            row_ts = parse_ts(row[ts_col])
        except ValueError:
            row_ts = None
        if row_ts != ts:
            raise LoaderError(f"{name} line {line}: export_ts {row[ts_col]!r} is not the folder's {ts.strftime(TS_FORMAT)}")
    return len(rows) - 1


def validate(files: dict[str, storage.Blob], ts: datetime) -> dict[str, bytes]:
    """Manifest checks, then file checks. Returns the file contents so the guard need not download them again.

    Manifest: it names this export_ts, lists the three files, and every listed file is present with the stated size
    and MD5. Files: nothing unlisted sits in the folder, and each CSV passes check_csv."""
    manifest = json.loads(files["manifest.json"].download_as_bytes())
    if "export_ts" in manifest and manifest_ts(manifest["export_ts"]) != ts:
        raise LoaderError(f"manifest is for export_ts {manifest['export_ts']}, the folder is {ts.strftime(TS_FORMAT)}")
    listed = {f["name"]: f for f in manifest.get("files", [])}
    missing = set(FILE_TABLE) - set(listed)
    if missing:
        raise LoaderError(f"manifest does not list {sorted(missing)}")
    unlisted = set(files) - set(listed) - {"manifest.json"}
    if unlisted:
        raise LoaderError(f"files in the folder that the manifest does not list: {sorted(unlisted)}")
    for name, entry in listed.items():
        blob = files.get(name)
        if blob is None:
            raise LoaderError(f"{name} is listed in the manifest but not in the folder")
        if blob.size != entry["size"]:
            raise LoaderError(f"{name}: size {blob.size} does not match manifest {entry['size']}")
        if md5_hex(blob.md5_hash) != entry["md5"].lower():
            raise LoaderError(f"{name}: MD5 does not match manifest")
    return {name: files[name].download_as_bytes() for name in FILE_TABLE}


# ---------------------------------------------------------------- BigQuery ---------------------------------

class Warehouse:
    def __init__(self, project: str, dataset: str, location: str):
        self.bq = bigquery.Client(project=project, location=location)
        self.ds = f"{project}.{dataset}"

    def states(self) -> dict[datetime, State]:
        sql = (f"SELECT export_ts, status, approved FROM `{self.ds}.load_log` "
               "QUALIFY ROW_NUMBER() OVER (PARTITION BY export_ts ORDER BY logged_at DESC) = 1")
        return {r.export_ts: State(r.status, r.approved) for r in self.bq.query(sql).result()}

    def last_loaded_accounts(self, states: dict[datetime, State]) -> set[tuple[str, datetime | None]]:
        loaded = [ts for ts, s in states.items() if s.status == LOADED]
        if not loaded:
            return set()
        job = self.bq.query(
            f"SELECT account_id, updated_at FROM `{self.ds}.account_landing` WHERE export_ts = @ts",
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("ts", "TIMESTAMP", max(loaded))]))
        return {(r.account_id, r.updated_at) for r in job.result()}

    def load_csv(self, uri: str, table: str) -> int:
        cfg = bigquery.LoadJobConfig(
            source_format=bigquery.SourceFormat.CSV, skip_leading_rows=1,
            write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
            schema=schema_fields(TABLES[table], None), max_bad_records=0)
        job = self.bq.load_table_from_uri(uri, f"{self.ds}.{table}", job_config=cfg)
        job.result()
        return job.output_rows

    def count_export(self, ts: datetime) -> dict[str, int]:
        """Rows now in each landing table for this export_ts, by file name."""
        counts = {}
        for fname, table in FILE_TABLE.items():
            job = self.bq.query(
                f"SELECT COUNT(*) AS n FROM `{self.ds}.{table}` WHERE export_ts = @ts",
                job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("ts", "TIMESTAMP", ts)]))
            counts[fname] = next(iter(job.result())).n
        return counts

    def delete_export(self, ts: datetime) -> None:
        for table in FILE_TABLE.values():
            self.bq.query(
                f"DELETE FROM `{self.ds}.{table}` WHERE export_ts = @ts",
                job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("ts", "TIMESTAMP", ts)])).result()

    def log(self, ts: datetime, folder: str, status: str, *, file_count=None, rows=None, ratio=None,
            approved=False, error=None) -> None:
        rows = rows or {}
        row = {
            "export_ts": ts.isoformat(), "folder": folder, "status": status, "file_count": file_count,
            "account_rows": rows.get("account.csv"), "store_rows": rows.get("store.csv"),
            "work_order_rows": rows.get("work_order.csv"), "change_ratio": ratio, "approved": approved,
            "error_message": error, "loader_execution": os.environ.get("CLOUD_RUN_EXECUTION"),
            "logged_at": datetime.now(timezone.utc).isoformat(),
        }
        errors = self.bq.insert_rows_json(f"{self.ds}.load_log", [row])
        if errors:
            raise RuntimeError(f"could not write load_log: {errors}")


    # ---------------------------------------------------------- the lock (H-b)

    def _lock_params(self, **values) -> bigquery.QueryJobConfig:
        kinds = {"name": "STRING", "holder": "STRING", "ttl": "INT64"}
        return bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter(k, kinds[k], v) for k, v in values.items()])

    def _lock_dml(self, sql: str, **values) -> int:
        """Run one statement on the lock row and return how many rows it changed. BigQuery runs DML on one table as
        serializable transactions and fails the later of two colliding statements with "could not serialize access".
        That is retried a few times and then raised, so the caller treats it as "not obtained"."""
        for attempt in range(1, LOCK_RETRIES + 1):
            try:
                job = self.bq.query(sql, job_config=self._lock_params(**values))
                job.result()
                return job.num_dml_affected_rows or 0
            except GoogleAPICallError as exc:
                if "serialize" not in str(exc).lower() or attempt == LOCK_RETRIES:
                    raise
                time.sleep(0.5 * attempt)
        raise AssertionError("unreachable")

    def ensure_lock_table(self) -> None:
        """Create raw_crm.load_lock when it does not exist (a run needs it; the loader has the rights to create it)."""
        project, dataset = self.ds.split(".", 1)
        try:
            self.bq.get_table(f"{self.ds}.load_lock")
        except NotFound:
            self.bq.create_table(build_table(project, dataset, "load_lock", None), exists_ok=True)

    def acquire_lock(self, holder: str, ttl_seconds: int) -> bool:
        """Take the lock if it is free or has expired. One MERGE, so two loaders cannot both succeed: the statement
        changes one row for the winner and none for the loser. The first run inserts the row."""
        try:
            changed = self._lock_dml(
                f"""MERGE `{self.ds}.load_lock` AS t
USING (SELECT @name AS lock_name) AS s
ON t.lock_name = s.lock_name
WHEN MATCHED AND (t.holder IS NULL OR t.expires_at <= CURRENT_TIMESTAMP()) THEN
  UPDATE SET holder = @holder, acquired_at = CURRENT_TIMESTAMP(),
             expires_at = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL @ttl SECOND)
WHEN NOT MATCHED THEN
  INSERT (lock_name, holder, acquired_at, expires_at)
  VALUES (@name, @holder, CURRENT_TIMESTAMP(), TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL @ttl SECOND))""",
                name=LOCK_NAME, holder=holder, ttl=ttl_seconds)
        except GoogleAPICallError as exc:
            if "serialize" in str(exc).lower():
                return False  # still colliding with another loader after the retries: someone else is taking it
            raise
        return changed == 1

    def renew_lock(self, holder: str, ttl_seconds: int) -> bool:
        """Push the expiry forward. False when the lock is no longer this holder's (it had expired and was taken)."""
        return self._lock_dml(
            f"""UPDATE `{self.ds}.load_lock`
SET expires_at = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL @ttl SECOND)
WHERE lock_name = @name AND holder = @holder AND expires_at > CURRENT_TIMESTAMP()""",
            name=LOCK_NAME, holder=holder, ttl=ttl_seconds) == 1

    def release_lock(self, holder: str) -> bool:
        """Free the lock, only if it is still this holder's. A lock that expired and was taken by someone else stays theirs."""
        return self._lock_dml(
            f"""UPDATE `{self.ds}.load_lock`
SET holder = NULL, expires_at = CURRENT_TIMESTAMP()
WHERE lock_name = @name AND holder = @holder""",
            name=LOCK_NAME, holder=holder) == 1

    def lock_info(self) -> dict | None:
        """Who holds the lock and until when, for the log line. None when there is no lock row yet."""
        job = self.bq.query(
            f"SELECT holder, acquired_at, expires_at FROM `{self.ds}.load_lock` WHERE lock_name = @name",
            job_config=self._lock_params(name=LOCK_NAME))
        row = next(iter(job.result()), None)
        return None if row is None else {"holder": row.holder, "acquired_at": row.acquired_at, "expires_at": row.expires_at}


# ---------------------------------------------------------------- run --------------------------------------

def run(bucket: str, prefix: str, project: str, dataset: str, location: str, approve: str | None) -> int:
    gcs = storage.Client(project=project)
    wh = Warehouse(project, dataset, location)

    if approve:
        # Approving only writes one log row for a folder that is already HELD. It does not load anything, so it does not
        # need the lock, and an operator can approve while a loader is running.
        ts = folder_ts(FOLDER_PREFIX + approve.split("=", 1)[-1])
        state = wh.states().get(ts)
        if state is None or state.status != HELD:
            print(f"cannot approve {approve}: its latest status is {state.status if state else 'not logged'}, not HELD")
            return 1
        wh.log(ts, f"gs://{bucket}/{prefix}/{FOLDER_PREFIX}{ts.strftime(TS_FORMAT)}/", HELD, approved=True,
               error="approved by a person; will load on the next run")
        print(f"approved {ts.strftime(TS_FORMAT)}; run the loader again to load it")
        return 0

    # ---- the lock: only one loader processes exports at a time
    holder = new_holder()
    stale = None
    try:
        wh.ensure_lock_table()
        try:
            before = wh.lock_info()
            if before and before["holder"] and before["expires_at"] and before["expires_at"] <= datetime.now(timezone.utc):
                stale = before
        except Exception:  # noqa: BLE001 - only for the log line
            pass
        acquired = wh.acquire_lock(holder, LOCK_TTL_SECONDS)
    except Exception as exc:  # noqa: BLE001 - without the lock exclusivity cannot be guaranteed, so nothing is loaded
        print(lock_event("crm_loader_lock_unavailable", "ERROR", error=str(exc)[:300]))
        print(f"cannot use the loader lock, nothing was loaded: {exc}")
        return 1
    if not acquired:
        try:
            info = wh.lock_info() or {}
        except Exception:  # noqa: BLE001
            info = {}
        print(lock_event("crm_loader_busy", "WARNING", holder=info.get("holder"), expires_at=info.get("expires_at")))
        print("another loader holds the lock; nothing loaded by this run")
        return 0
    try:
        if stale:
            print(lock_event("crm_loader_stale_lock_taken", "WARNING", previous_holder=stale["holder"],
                             expired_at=stale["expires_at"]))
        return process_exports(gcs, wh, bucket, prefix, holder)
    finally:
        release_lock(wh, holder)  # success, a failed folder, an exception or SIGTERM


def keep_lock(wh, holder: str) -> bool:
    """Push the lock's expiry forward before work on an export starts. False, and the run stops, when it is no longer ours
    (it had expired and another loader took it): going on could load an export twice."""
    try:
        if wh.renew_lock(holder, LOCK_TTL_SECONDS):
            return True
        error = "the lock is no longer held by this run"
    except Exception as exc:  # noqa: BLE001
        error = str(exc)[:300]
    print(lock_event("crm_loader_lock_lost", "ERROR", holder=holder, error=error))
    print(f"lost the loader lock, stopping before the next export: {error}")
    return False


def release_lock(wh, holder: str) -> None:
    """Free the lock. Never raises: a failure here must not hide the result of the run, and an unreleased lock frees
    itself when it expires."""
    try:
        wh.release_lock(holder)
    except Exception as exc:  # noqa: BLE001
        print(lock_event("crm_loader_lock_release_failed", "WARNING", error=str(exc)[:300],
                         note=f"the lock frees itself after at most {LOCK_TTL_SECONDS} seconds"))


def process_exports(gcs, wh, bucket: str, prefix: str, holder: str) -> int:
    """Steps 1 to 8 of one run, while this run holds the lock."""
    states = wh.states()
    failed = False
    for ts, files in discover(gcs, bucket, prefix).items():
        name = ts.strftime(TS_FORMAT)
        folder = f"gs://{bucket}/{prefix}/{FOLDER_PREFIX}{name}/"
        state = states.get(ts)
        if state and state.status == LOADED:
            print(f"{name}: already loaded, skipped")
            continue
        if state and state.status == HELD and not state.approved:
            print(f"{name}: HELD and not approved; later exports wait behind it")
            break
        if not keep_lock(wh, holder):
            return 1
        approved = bool(state and state.status == HELD and state.approved)
        ratio = None
        rows: dict[str, int] = {}
        try:
            contents = validate(files, ts)
            expected_rows = {n: check_csv(n, data, ts) for n, data in contents.items()}
            ratio = change_ratio(wh.last_loaded_accounts(states), read_account_pairs(contents["account.csv"]))
            if guard_trips(ratio) and not approved:
                print(json.dumps(guard_event(name, ratio)))
                wh.log(ts, folder, HELD, file_count=3, ratio=ratio,
                       error=f"change ratio {ratio:.2f} is above {THRESHOLD}; run --approve export_ts={name}")
                print(f"{name}: HELD (change ratio {ratio:.2f}); nothing loaded")
                break
            # Duplicate prevention: this export is not LOADED, so any rows already carrying its export_ts are left
            # over from a run that loaded them and died before logging. Remove them so the load cannot double them.
            wh.delete_export(ts)
            for fname, table in FILE_TABLE.items():
                rows[fname] = wh.load_csv(folder + fname, table)
                if rows[fname] != expected_rows[fname]:
                    raise LoaderError(f"{fname}: loaded {rows[fname]} rows, the file has {expected_rows[fname]}")
            # Two loaders running at once (a manual run during a scheduled one) would each delete, then both load:
            # the tables would hold the export twice. The count catches that, the export is removed and retried.
            in_tables = wh.count_export(ts)
            if in_tables != expected_rows:
                raise LoaderError(f"tables hold {in_tables} rows for this export, the files have {expected_rows}: "
                                  "another loader may be running")
            wh.log(ts, folder, LOADED, file_count=3, rows=rows, ratio=ratio, approved=approved)
            states[ts] = State(LOADED, approved)
            print(f"{name}: LOADED {rows}" + (f" (change ratio {ratio:.2f})" if ratio is not None else " (first export)"))
        except Exception as exc:  # noqa: BLE001 - any failure must clean up and be logged
            wh.delete_export(ts)
            wh.log(ts, folder, FAILED, file_count=3, ratio=ratio, approved=approved, error=str(exc)[:1000])
            print(f"{name}: FAILED, rows removed, will retry next run: {exc}")
            failed = True
            break
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Load CRM export folders from GCS into BigQuery raw_crm.")
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--prefix", default="crm")
    ap.add_argument("--project", default=DEFAULT_PROJECT)
    ap.add_argument("--dataset", default=DEFAULT_DATASET)
    ap.add_argument("--location", default=DEFAULT_LOCATION)
    ap.add_argument("--approve", metavar="export_ts=<ts>", help="release a HELD export")
    args = ap.parse_args(argv)
    signal.signal(signal.SIGTERM, terminate)  # a Cloud Run timeout or cancel releases the lock
    return run(args.bucket, args.prefix, args.project, args.dataset, args.location, args.approve)


if __name__ == "__main__":
    sys.exit(main())
