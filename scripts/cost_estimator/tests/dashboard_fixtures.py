"""Fixtures for the dashboard export tests: an in-memory reporting dataset that behaves like the real one (append-only loads, idempotent job ids), and a ready ExportInput."""
from __future__ import annotations

from datetime import date

import dashboard_export as de
import forecast as fc
import report_generator as rg
import usage_analytics as ua
import usage_extract as ux
from usage_fixtures import GIB, LOADER, PERSON, PIPE, TIB, billing_rows, job, steady_jobs, usage


class FakeWriter:
    """Same methods as de.BigQueryWriter. Rows are only ever appended; a repeated job id loads nothing, as in BigQuery."""
    label = "fake-project.fake_dataset"

    def __init__(self, missing=None, fail_load=None, tamper=None):
        self.tables = {t: [] for t in de.ALL_TABLES}
        self.jobs, self.calls = set(), []
        self.missing, self.fail_load, self.tamper = list(missing or []), dict(fail_load or {}), dict(tamper or {})

    def missing_tables(self, tables):
        return list(self.missing)

    def published_run(self, run_id):
        ok = [r for r in self.tables[de.T_METADATA] if r["run_id"] == run_id and r["execution_status"] == "SUCCEEDED"]
        return {"export_id": ok[0]["export_id"], "execution_timestamp": ok[0]["execution_timestamp"]} if ok else None

    def load_rows(self, table, rows, job_id):
        self.calls.append((table, job_id, len(rows)))
        if table in self.fail_load:
            raise self.fail_load[table]
        if job_id in self.jobs:
            return
        self.jobs.add(job_id)
        self.tables[table] += [dict(r) for r in rows]

    def count_rows(self, table, run_id, export_id):
        return sum(1 for r in self.tables[table] if r["run_id"] == run_id and r["export_id"] == export_id) + self.tamper.get(table, 0)

    # what the dashboard views would show: only rows of the export that has a SUCCEEDED marker
    def visible(self, table):
        ok = {(r["run_id"], r["export_id"]) for r in self.tables[de.T_METADATA] if r["execution_status"] == "SUCCEEDED"}
        return [r for r in self.tables[table] if (r["run_id"], r["export_id"]) in ok]


def make_input(book, billing=True, free_tier=True, both_modes=True, daily_gib=10, storage_gib=100, spike=True, months=12, selected="all") -> de.ExportInput:
    jobs = steady_jobs(n=10, billed_bytes=daily_gib * GIB, billed=100, queries=200, identity=PIPE) + steady_jobs(n=10, billed_bytes=5 * GIB, billed=40, queries=90, identity=PERSON)
    if spike:
        jobs.append(job(date(2026, 11, 7), LOADER, bb=500 * GIB, billed=50, jobs=60, failed=3, cache=2))
    rows = []
    if billing:
        for d in range(2, 6):
            rows += billing_rows(date(2026, 11, d), analysis_tib=15 * GIB / TIB, streaming_mib=20 if d == 3 else 0, cost_streaming=9.5, credit=9.5)
    bill = ux.BillingData(rows, date(2026, 11, 2), date(2026, 11, 5), "2026-11-06 00:00:00+00") if billing else None
    data = usage(jobs, date(2026, 11, 1), date(2026, 11, 10), first=date(2026, 11, 1), storage_bytes=storage_gib * GIB, billing=bill,
                 limitations=["the billing export has nothing after 2026-11-05; reach me at someone@example.com"])
    profiles = {p: ua.build_baseline(data, p) for p in ("all", "pipeline")}
    base = profiles[selected]
    kw = dict(mode="step", months=months, start_month=date(2026, 12, 1), storage_growth_gib_per_month=2)
    primary = fc.forecast_all(book, base, storage_gib * GIB, fc.build_scenarios(), query_free_tier=free_tier, **kw)
    other = fc.forecast_all(book, base, storage_gib * GIB, fc.build_scenarios(), query_free_tier=not free_tier, **kw) if both_modes else []
    options = {"days": 10, "end": "2026-11-10", "source": "all", "denominator": "calendar", "exclude_spikes": False, "spike_factor": 3.0, "growth_mode": "step", "horizon_months": months,
               "storage_growth_gib_per_month": 2, "pipeline_pattern": ua.PIPELINE_PATTERN, "query_free_tier": free_tier, "free_tib_already_used_ignored": False, "free_tib_already_used": 0.0}
    report = rg.build_forecast_report(data, profiles, selected, primary, fc.compare_actual(book, data), book, options, ua.sufficiency(base.observed_days), ua.slot_summary(data.slots, base.start, data.end))
    return de.ExportInput(report, data, profiles, primary + other)
