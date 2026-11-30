"""Deterministic usage data for the actual-usage tests. No GCP access, no real project, no real people: every identity is invented."""
from __future__ import annotations

from datetime import date, timedelta

import usage_extract as ux

GIB = 2 ** 30
MIB = 2 ** 20
TIB = 2 ** 40
PIPE = "sa-dwh-writer-dev@example-project.iam.gserviceaccount.com"
LOADER = "sa-crm-loader@example-project.iam.gserviceaccount.com"
PERSON = "dev.person@example.com"
PERSON2 = "other.person@example.com"


def job(day, identity=PIPE, st="SELECT", jobs=10, billed=5, bp=0, bb=0, slot=1000, dur=2000, cache=0, failed=0):
    return ux.JobDay(day, identity, st, jobs, billed, bp, bb, slot, dur, cache, failed)


def days(start: date, n: int) -> list:
    return [start + timedelta(days=i) for i in range(n)]


def steady_jobs(start=date(2026, 11, 1), n=10, billed_bytes=10 * GIB, billed=100, queries=200, identity=PIPE) -> list:
    """The same activity every day, so every average, median and peak is the same number."""
    return [job(d, identity, jobs=queries, billed=billed, bb=billed_bytes, bp=billed_bytes // 2, slot=3000, dur=4000) for d in days(start, n)]


def usage(jobs, start=date(2026, 11, 1), end=date(2026, 11, 10), first=None, storage_bytes=2 * GIB, billing=None, slots=None, limitations=None) -> ux.UsageData:
    st = None if storage_bytes is None else ux.StorageSnapshot("2026-11-11T00:00:00+00:00", [ux.DatasetStorage("raw", 3, 100, storage_bytes)], [])
    return ux.UsageData("test-project", "us-central1", start, end, "2026-11-11T00:00:00+00:00", first, jobs, slots, st, billing, list(limitations or []))


def billing_rows(day, analysis_tib=0.001, streaming_mib=0.0, cost_streaming=0.0, credit=0.0, rate=95.0, currency="INR") -> list:
    rows = [ux.BillingRow(day, "BigQuery", "Analysis (us-central1)", "tebibyte", analysis_tib, 0.0, 0.0, currency, rate)]
    if streaming_mib:
        rows.append(ux.BillingRow(day, "BigQuery", "Streaming Insert (us-central1)", "mebibyte", streaming_mib, cost_streaming, -credit, currency, rate))
    return rows


class FakeRunner:
    """Same two methods as ux.BigQueryRunner. Answers by what the SQL is about; `errors` maps a keyword to an exception to raise."""

    def __init__(self, jobs=None, first_day=date(2026, 11, 1), slots=None, datasets=None, storage=None, billing_meta=None, billing_rows_=None, errors=None):
        self.jobs, self.first_day, self.slots = jobs or [], first_day, slots or []
        self.datasets = datasets if datasets is not None else ["raw", "wh"]
        self.storage = storage or {"raw": (3, 100, 1 * GIB), "wh": (2, 50, 1 * GIB)}
        self.billing_meta = billing_meta or {"first_day": date(2026, 11, 1), "last_day": date(2026, 11, 10), "last_export": "2026-11-11 00:00:00+00"}
        self.billing_rows = billing_rows_ or []
        self.errors = errors or {}
        self.sql: list = []

    def query(self, sql, params=None):
        self.sql.append(sql)
        for key, exc in self.errors.items():
            if key in sql:
                raise exc
        if "JOBS_TIMELINE_BY_PROJECT" in sql:
            return [{"day": s[0], "slot_ms": s[1], "peak_slots": s[2]} for s in self.slots]
        if "MIN(DATE(creation_time))" in sql:
            return [{"first_day": self.first_day}]
        if "JOBS_BY_PROJECT" in sql:
            return [{"day": j.day, "identity": j.identity, "statement_type": j.statement_type, "jobs": j.jobs, "billed_jobs": j.billed_jobs, "bytes_processed": j.bytes_processed,
                     "bytes_billed": j.bytes_billed, "slot_ms": j.slot_ms, "duration_ms": j.duration_ms, "cache_hits": j.cache_hits, "failed": j.failed} for j in self.jobs]
        if "__TABLES__" in sql:
            ds = sql.split("`")[1].split(".")[1]
            t, r, b = self.storage[ds]
            return [{"n_tables": t, "n_rows": r, "bytes": b}]
        if "MAX(export_time)" in sql:
            return [self.billing_meta]
        if "usage_start_time" in sql:
            return [{"day": b.day, "service": b.service, "sku": b.sku, "unit": b.unit, "usage_amount": b.usage, "cost": b.cost, "credits": b.credits, "currency": b.currency, "rate": b.rate}
                    for b in self.billing_rows]
        raise AssertionError("unexpected SQL: " + sql[:80])

    def list_datasets(self):
        if "list_datasets" in self.errors:
            raise self.errors["list_datasets"]
        return list(self.datasets)
