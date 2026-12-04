"""Actual BigQuery usage, read from the project. READ-ONLY: SELECT queries and metadata listings only.

Sources (each is a separate source of truth, and none substitutes for another):
  * INFORMATION_SCHEMA.JOBS_BY_PROJECT           what ran: queries, bytes processed and billed, slots, duration, cache hits, failures, who ran it
  * INFORMATION_SCHEMA.JOBS_TIMELINE_BY_PROJECT  slot consumption over time (analytics only: never converted to a reservation price)
  * <dataset>.__TABLES__                         CURRENT storage, a snapshot. TABLE_STORAGE is not used (it needs permissions this account lacks,
                                                 and is a snapshot too). There is no storage history in any of these.
  * the Cloud Billing export                     what Google actually billed, with credits. It can lag or stop, and it is never used as usage.

Jobs are read with  job_type = 'QUERY' AND IFNULL(statement_type, '') != 'SCRIPT'.  A script parent job repeats the bytes billed of its child
jobs (verified on this project: 1,195,376,640 bytes on the 54 parents, the same on their children), so including parents double counts.

Only the jobs source is required. A storage, timeline or billing failure is recorded in UsageData.limitations and the run continues.

Credentials: Application Default Credentials. API calls are charged to GCP_QUOTA_PROJECT, else to the project being read. Nothing is
created, changed or deleted in Google Cloud, and no credential is ever written to the extracted data or to a log.
"""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone

from terraform_values import terraform_default

DEFAULT_PROJECT = terraform_default("project_id", "gks-datalake-poc2-dev")   # terraform/shared/terraform.tfvars
DEFAULT_LOCATION = terraform_default("region", "us-central1")                # terraform/shared/terraform.tfvars
# The billing export dataset is not managed by Terraform, so this stays a literal.
DEFAULT_BILLING_TABLE = "gks-datalake-poc2-dev.billing_export.gcp_billing_export_v1_014E34_84D3B1_696BF1"
QUOTA_PROJECT_ENV = "GCP_QUOTA_PROJECT"
JOB_FILTER = "job_type = 'QUERY' AND IFNULL(statement_type, '') != 'SCRIPT'"
BILLED_SERVICES = ("BigQuery", "BigQuery Storage API")


class ExtractionError(Exception):
    """A source could not be read. `source` names it, `detail` is the (shortened) reason, never a credential."""

    def __init__(self, source: str, detail: str):
        super().__init__("%s: %s" % (source, detail))
        self.source = source
        self.detail = detail


# ---------------------------------------------------------------- records

@dataclass(frozen=True)
class JobDay:
    """Query jobs of one day, one identity and one statement type (script parents already excluded)."""
    day: date
    identity: str
    statement_type: str
    jobs: int
    billed_jobs: int          # jobs with total_bytes_billed > 0
    bytes_processed: int
    bytes_billed: int
    slot_ms: int
    duration_ms: int
    cache_hits: int
    failed: int


@dataclass(frozen=True)
class SlotDay:
    day: date
    slot_ms: int
    peak_slots: float         # the busiest 1-second period of the day, as slots


@dataclass(frozen=True)
class DatasetStorage:
    dataset: str
    tables: int
    rows: int
    bytes: int                # logical bytes of every table, active and long-term together


@dataclass
class StorageSnapshot:
    taken_at: str
    datasets: list
    skipped: list = field(default_factory=list)      # [(dataset, reason)]

    @property
    def total_bytes(self) -> int:
        return sum(d.bytes for d in self.datasets)


@dataclass(frozen=True)
class BillingRow:
    day: date
    service: str
    sku: str
    unit: str
    usage: float
    cost: float               # gross, before credits
    credits: float            # negative when a credit applies
    currency: str
    rate: float               # local currency per USD (currency_conversion_rate)


@dataclass
class BillingData:
    rows: list
    first_day: date | None
    last_day: date | None
    last_export: str | None


@dataclass
class UsageData:
    project: str
    location: str
    start: date
    end: date
    extracted_at: str
    first_job_day: date | None = None
    jobs: list = field(default_factory=list)
    slots: list | None = None
    storage: StorageSnapshot | None = None
    billing: BillingData | None = None
    limitations: list = field(default_factory=list)


# ---------------------------------------------------------------- BigQuery access

class BigQueryRunner:
    """Thin read-only wrapper around the BigQuery client. Tests replace it with a fake that has the same two methods."""

    def __init__(self, project: str, location: str):
        try:
            import google.auth
            from google.cloud import bigquery
        except ImportError as e:
            raise ExtractionError("setup", "google-cloud-bigquery is not installed (pip install google-cloud-bigquery): %s" % e)
        self.project, self.location = project, location
        try:
            creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        except Exception as e:
            raise ExtractionError("setup", "no credentials: run 'gcloud auth application-default login' (%s)" % type(e).__name__)
        # ADC can carry its own quota project, and a project without permission on it fails with 403: charge the project being read
        if hasattr(creds, "with_quota_project"):
            creds = creds.with_quota_project(os.environ.get(QUOTA_PROJECT_ENV) or project)
        self._bq = bigquery
        self._client = bigquery.Client(project=project, credentials=creds)

    @property
    def client(self):
        return self._client

    @property
    def bq(self):
        return self._bq

    def query(self, sql: str, params: dict | None = None) -> list:
        qp = []
        for k, v in (params or {}).items():
            qp.append(self._bq.ScalarQueryParameter(k, "DATE" if isinstance(v, date) else "STRING", v))
        job = self._client.query(sql, job_config=self._bq.QueryJobConfig(query_parameters=qp), location=self.location)
        return [dict(r) for r in job.result()]

    def list_datasets(self) -> list:
        return [d.dataset_id for d in self._client.list_datasets()]


def _short(e: Exception) -> str:
    text = re.sub(r"\s+", " ", str(e))
    text = re.sub(r"(?i)(api[_-]?key|token|bearer)[=: ]+\S+", r"\1=***", text)
    return "%s: %s" % (type(e).__name__, text[:240])


def _int(v) -> int:
    return int(v or 0)


# ---------------------------------------------------------------- the four sources

def fetch_jobs(runner, project: str, location: str, start: date, end: date) -> list:
    view = "`%s`.`region-%s`.INFORMATION_SCHEMA.JOBS_BY_PROJECT" % (project, location.lower())
    sql = """SELECT DATE(creation_time) AS day, IFNULL(user_email, '(unknown)') AS identity, IFNULL(statement_type, '(none)') AS statement_type,
                    COUNT(*) AS jobs, COUNTIF(total_bytes_billed > 0) AS billed_jobs,
                    IFNULL(SUM(total_bytes_processed), 0) AS bytes_processed, IFNULL(SUM(total_bytes_billed), 0) AS bytes_billed,
                    IFNULL(SUM(total_slot_ms), 0) AS slot_ms, IFNULL(SUM(TIMESTAMP_DIFF(end_time, start_time, MILLISECOND)), 0) AS duration_ms,
                    COUNTIF(cache_hit) AS cache_hits, COUNTIF(error_result IS NOT NULL) AS failed
             FROM %s WHERE %s AND DATE(creation_time) BETWEEN @d0 AND @d1 GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""" % (view, JOB_FILTER)
    try:
        rows = runner.query(sql, {"d0": start, "d1": end})
    except Exception as e:
        raise ExtractionError("jobs (INFORMATION_SCHEMA.JOBS_BY_PROJECT)", _short(e))
    return [JobDay(r["day"], str(r["identity"]), str(r["statement_type"]), _int(r["jobs"]), _int(r["billed_jobs"]), _int(r["bytes_processed"]), _int(r["bytes_billed"]),
                   _int(r["slot_ms"]), _int(r["duration_ms"]), _int(r["cache_hits"]), _int(r["failed"])) for r in rows]


def fetch_first_job_day(runner, project: str, location: str) -> date | None:
    """First day with a query job in the retained history (180 days), so days before it are not counted as zero-usage days."""
    view = "`%s`.`region-%s`.INFORMATION_SCHEMA.JOBS_BY_PROJECT" % (project, location.lower())
    try:
        rows = runner.query("SELECT MIN(DATE(creation_time)) AS first_day FROM %s WHERE job_type = 'QUERY'" % view)
    except Exception as e:
        raise ExtractionError("jobs (first job day)", _short(e))
    return rows[0]["first_day"] if rows else None


def fetch_slots(runner, project: str, location: str, start: date, end: date) -> list:
    view = "`%s`.`region-%s`.INFORMATION_SCHEMA.JOBS_TIMELINE_BY_PROJECT" % (project, location.lower())
    sql = """SELECT DATE(period_start) AS day, IFNULL(SUM(period_slot_ms), 0) AS slot_ms, IFNULL(MAX(period_slot_ms), 0) / 1000 AS peak_slots
             FROM %s WHERE %s AND DATE(period_start) BETWEEN @d0 AND @d1 GROUP BY 1 ORDER BY 1""" % (view, JOB_FILTER)
    try:
        rows = runner.query(sql, {"d0": start, "d1": end})
    except Exception as e:
        raise ExtractionError("slots (INFORMATION_SCHEMA.JOBS_TIMELINE_BY_PROJECT)", _short(e))
    return [SlotDay(r["day"], _int(r["slot_ms"]), float(r["peak_slots"] or 0)) for r in rows]


def fetch_storage(runner, project: str, workers: int = 8) -> StorageSnapshot:
    """Current logical storage from <dataset>.__TABLES__, one query per dataset. A dataset that cannot be read is listed in `skipped`."""
    try:
        names = sorted(runner.list_datasets())
    except Exception as e:
        raise ExtractionError("storage (list datasets)", _short(e))

    def one(ds: str):
        sql = "SELECT COUNT(*) AS n_tables, IFNULL(SUM(row_count), 0) AS n_rows, IFNULL(SUM(size_bytes), 0) AS bytes FROM `%s.%s.__TABLES__`" % (project, ds)
        try:
            r = runner.query(sql)[0]
            return DatasetStorage(ds, _int(r["n_tables"]), _int(r["n_rows"]), _int(r["bytes"])), None
        except Exception as e:
            return None, (ds, _short(e))

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(one, names))
    return StorageSnapshot(datetime.now(timezone.utc).isoformat(timespec="seconds"), [d for d, _ in results if d], [s for _, s in results if s])


def fetch_billing(runner, table: str, start: date, end: date) -> BillingData:
    meta_sql = "SELECT MIN(DATE(usage_start_time)) AS first_day, MAX(DATE(usage_start_time)) AS last_day, CAST(MAX(export_time) AS STRING) AS last_export FROM `%s`" % table
    sql = """SELECT DATE(usage_start_time) AS day, service.description AS service, sku.description AS sku, ANY_VALUE(usage.pricing_unit) AS unit,
                    IFNULL(SUM(usage.amount_in_pricing_units), 0) AS usage_amount, IFNULL(SUM(cost), 0) AS cost,
                    IFNULL(SUM((SELECT SUM(c.amount) FROM UNNEST(credits) c)), 0) AS credits,
                    ANY_VALUE(currency) AS currency, ANY_VALUE(currency_conversion_rate) AS rate
             FROM `%s` WHERE service.description IN ('BigQuery', 'BigQuery Storage API') AND DATE(usage_start_time) BETWEEN @d0 AND @d1
             GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""" % table
    try:
        meta = runner.query(meta_sql)[0]
        rows = runner.query(sql, {"d0": start, "d1": end})
    except Exception as e:
        raise ExtractionError("billing export", _short(e))
    return BillingData([BillingRow(r["day"], r["service"], r["sku"], r["unit"] or "", float(r["usage_amount"] or 0), float(r["cost"] or 0), float(r["credits"] or 0),
                                   r["currency"] or "", float(r["rate"] or 1.0)) for r in rows],
                       meta["first_day"], meta["last_day"], meta["last_export"])


# ---------------------------------------------------------------- the whole extraction

def window_dates(days: int, end: date | None = None, today: date | None = None) -> tuple:
    """The last `days` complete UTC days: ending yesterday unless `end` is given."""
    if days < 1:
        raise ValueError("days must be at least 1")
    last = end or ((today or datetime.now(timezone.utc).date()) - timedelta(days=1))
    return last - timedelta(days=days - 1), last


def extract(runner, project: str = DEFAULT_PROJECT, location: str = DEFAULT_LOCATION, days: int = 30, end: date | None = None,
            billing_table: str | None = DEFAULT_BILLING_TABLE, with_storage: bool = True, with_slots: bool = True, today: date | None = None) -> UsageData:
    start, last = window_dates(days, end, today)
    data = UsageData(project, location, start, last, datetime.now(timezone.utc).isoformat(timespec="seconds"))
    data.jobs = fetch_jobs(runner, project, location, start, last)            # required: an error here stops the run
    try:
        data.first_job_day = fetch_first_job_day(runner, project, location)
    except ExtractionError as e:
        data.limitations.append("first job day unknown (%s); every day in the window counts as observed" % e.detail)
    if with_slots:
        try:
            data.slots = fetch_slots(runner, project, location, start, last)
        except ExtractionError as e:
            data.limitations.append("slot analytics unavailable: %s" % e)
    if with_storage:
        try:
            data.storage = fetch_storage(runner, project)
            if data.storage.skipped:
                data.limitations.append("%d dataset(s) could not be read for storage and are not in the total: %s"
                                        % (len(data.storage.skipped), ", ".join(d for d, _ in data.storage.skipped)))
        except ExtractionError as e:
            data.limitations.append("current storage unavailable: %s" % e)
    if billing_table:
        try:
            data.billing = fetch_billing(runner, billing_table, start, last)
            if not data.billing.rows:
                data.limitations.append("the billing export has no BigQuery rows in %s to %s" % (start, last))
        except ExtractionError as e:
            data.limitations.append("billing export unavailable: %s" % e)
    return data


# ---------------------------------------------------------------- save and load (offline runs, fixtures)

def _enc(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    raise TypeError(type(o))


def to_dict(d: UsageData) -> dict:
    return asdict(d)


def _d(v):
    return date.fromisoformat(v) if isinstance(v, str) else v


def from_dict(r: dict) -> UsageData:
    st = r.get("storage")
    bl = r.get("billing")
    return UsageData(
        r["project"], r["location"], _d(r["start"]), _d(r["end"]), r.get("extracted_at", ""), _d(r.get("first_job_day")) if r.get("first_job_day") else None,
        [JobDay(_d(j["day"]), j["identity"], j["statement_type"], j["jobs"], j["billed_jobs"], j["bytes_processed"], j["bytes_billed"], j["slot_ms"], j["duration_ms"],
                j["cache_hits"], j["failed"]) for j in r.get("jobs", [])],
        None if r.get("slots") is None else [SlotDay(_d(s["day"]), s["slot_ms"], s["peak_slots"]) for s in r["slots"]],
        None if not st else StorageSnapshot(st["taken_at"], [DatasetStorage(**d) for d in st["datasets"]], [tuple(x) for x in st.get("skipped", [])]),
        None if not bl else BillingData([BillingRow(_d(b["day"]), b["service"], b["sku"], b["unit"], b["usage"], b["cost"], b["credits"], b["currency"], b["rate"]) for b in bl["rows"]],
                                        _d(bl["first_day"]) if bl.get("first_day") else None, _d(bl["last_day"]) if bl.get("last_day") else None, bl.get("last_export")),
        list(r.get("limitations", [])))
