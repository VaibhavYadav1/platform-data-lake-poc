import json
from datetime import date

import pytest

import usage_extract as ux
from usage_fixtures import GIB, LOADER, PERSON, PIPE, FakeRunner, billing_rows, job

TODAY = date(2026, 11, 11)


def test_the_window_is_the_last_complete_days_ending_yesterday():
    assert ux.window_dates(3, today=date(2026, 11, 30)) == (date(2026, 11, 27), date(2026, 11, 29))
    assert ux.window_dates(12, end=date(2026, 11, 29)) == (date(2026, 11, 18), date(2026, 11, 29))
    with pytest.raises(ValueError):
        ux.window_dates(0)


def test_jobs_are_read_without_script_parents_and_with_billed_bytes():
    r = FakeRunner(jobs=[job(date(2026, 11, 2), jobs=7, billed=3, bp=900, bb=2 * GIB, slot=5000, dur=1234, cache=1, failed=2)])
    rows = ux.fetch_jobs(r, "p", "us-central1", date(2026, 11, 1), date(2026, 11, 10))
    sql = r.sql[0]
    assert "job_type = 'QUERY' AND IFNULL(statement_type, '') != 'SCRIPT'" in sql      # a script parent repeats its children's bytes
    assert "total_bytes_billed" in sql and "total_bytes_processed" in sql and "total_slot_ms" in sql and "cache_hit" in sql and "error_result" in sql
    assert "`region-us-central1`.INFORMATION_SCHEMA.JOBS_BY_PROJECT" in sql and "@d0" in sql and "@d1" in sql      # parameters, not pasted dates
    assert rows == [ux.JobDay(date(2026, 11, 2), PIPE, "SELECT", 7, 3, 900, 2 * GIB, 5000, 1234, 1, 2)]


def test_the_timeline_applies_the_same_script_filter():
    r = FakeRunner(slots=[(date(2026, 11, 2), 3_600_000, 187.5)])
    rows = ux.fetch_slots(r, "p", "us-central1", date(2026, 11, 1), date(2026, 11, 10))
    assert "IFNULL(statement_type, '') != 'SCRIPT'" in r.sql[0] and "JOBS_TIMELINE_BY_PROJECT" in r.sql[0]
    assert rows == [ux.SlotDay(date(2026, 11, 2), 3_600_000, 187.5)]


def test_storage_is_the_current_snapshot_summed_over_the_datasets():
    snap = ux.fetch_storage(FakeRunner(), "p")
    assert snap.total_bytes == 2 * GIB and [d.dataset for d in snap.datasets] == ["raw", "wh"] and snap.skipped == []
    assert snap.taken_at                                                    # a snapshot has a time: it is not an average over time


def test_a_dataset_that_cannot_be_read_is_listed_not_hidden():
    snap = ux.fetch_storage(FakeRunner(errors={"`p.wh.__TABLES__`": PermissionError("Access Denied: table wh")}), "p")
    assert snap.total_bytes == 1 * GIB and snap.skipped[0][0] == "wh" and "Access Denied" in snap.skipped[0][1]


def test_extract_gathers_every_source():
    r = FakeRunner(jobs=[job(date(2026, 11, 2), LOADER)], slots=[(date(2026, 11, 2), 1000, 2.0)], billing_rows_=billing_rows(date(2026, 11, 2)))
    d = ux.extract(r, "p", "us-central1", days=10, end=date(2026, 11, 10), billing_table="p.ds.export", today=TODAY)
    assert (d.start, d.end) == (date(2026, 11, 1), date(2026, 11, 10)) and d.first_job_day == date(2026, 11, 1)
    assert len(d.jobs) == 1 and len(d.slots) == 1 and d.storage.total_bytes == 2 * GIB and d.billing.rows[0].sku.startswith("Analysis") and d.limitations == []


def test_a_permission_error_on_jobs_stops_the_run_with_the_source_named():
    r = FakeRunner(errors={"JOBS_BY_PROJECT": PermissionError("Access Denied: bigquery.jobs.listAll")})
    with pytest.raises(ux.ExtractionError) as e:
        ux.extract(r, "p", "us-central1", days=5, end=date(2026, 11, 10))
    assert e.value.source.startswith("jobs") and "Access Denied" in e.value.detail


def test_denied_storage_slots_or_billing_become_limitations_and_the_run_continues():
    denied = lambda what: PermissionError("Access Denied: " + what)       # noqa: E731
    r = FakeRunner(jobs=[job(date(2026, 11, 2))], errors={"JOBS_TIMELINE_BY_PROJECT": denied("timeline"), "list_datasets": denied("datasets"), "usage_start_time": denied("export")})
    d = ux.extract(r, "p", "us-central1", days=10, end=date(2026, 11, 10), billing_table="p.ds.export")
    assert len(d.jobs) == 1 and d.slots is None and d.storage is None and d.billing is None
    text = " | ".join(d.limitations)
    assert "slot analytics unavailable" in text and "current storage unavailable" in text and "billing export unavailable" in text


def test_a_missing_billing_export_table_is_a_limitation_not_a_crash():
    r = FakeRunner(jobs=[job(date(2026, 11, 2))], errors={"MAX(export_time)": LookupError("Not found: Table p:ds.export")})
    d = ux.extract(r, "p", "us-central1", days=10, end=date(2026, 11, 10), billing_table="p.ds.export")
    assert d.billing is None and any("billing export unavailable" in x and "Not found" in x for x in d.limitations)


def test_an_export_without_bigquery_rows_is_reported():
    d = ux.extract(FakeRunner(jobs=[job(date(2026, 11, 2))]), "p", "us-central1", days=10, end=date(2026, 11, 10), billing_table="p.ds.export")
    assert d.billing.rows == [] and any("no BigQuery rows" in x for x in d.limitations)


def test_billing_can_be_left_out():
    r = FakeRunner(jobs=[job(date(2026, 11, 2))])
    d = ux.extract(r, "p", "us-central1", days=10, end=date(2026, 11, 10), billing_table=None, with_storage=False)
    assert d.billing is None and d.storage is None and not any("usage_start_time" in s for s in r.sql)


def test_error_text_never_carries_a_credential():
    text = ux._short(RuntimeError("401 bad request token=ya29.SECRETVALUE and api_key: AIzaSECRET"))
    assert "SECRETVALUE" not in text and "AIzaSECRET" not in text


def test_an_extraction_survives_save_and_load():
    d = ux.UsageData("p", "us-central1", date(2026, 11, 1), date(2026, 11, 3), "t", date(2026, 11, 1), [job(date(2026, 11, 2), PERSON)], [ux.SlotDay(date(2026, 11, 2), 5, 1.5)],
                     ux.StorageSnapshot("t", [ux.DatasetStorage("raw", 1, 2, 3)], [("x", "denied")]), ux.BillingData(billing_rows(date(2026, 11, 2)), date(2026, 11, 1), date(2026, 11, 2), "t"), ["a"])
    back = ux.from_dict(json.loads(json.dumps(ux.to_dict(d), default=ux._enc)))
    assert back == d
