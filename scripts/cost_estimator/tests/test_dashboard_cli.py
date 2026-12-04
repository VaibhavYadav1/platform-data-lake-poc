import json
import os
from datetime import date, datetime, timezone

import pytest

import dashboard_export as de
import main
from conftest import client_for
from dashboard_fixtures import FakeWriter
from usage_fixtures import GIB, PERSON, PIPE, TIB, FakeRunner, billing_rows, steady_jobs

ARGS = ["forecast", "--from-actual", "--days", "10", "--end", "2026-11-10", "--start-month", "2026-12"]
FIXED_NOW = datetime(2026, 11, 30, 7, 15, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def env(monkeypatch, catalog):
    monkeypatch.setattr(main, "make_client", lambda: client_for(catalog))
    monkeypatch.setattr(main, "now_utc", lambda: FIXED_NOW)
    monkeypatch.delenv("CLOUD_RUN_EXECUTION", raising=False)
    monkeypatch.delenv("CLOUD_RUN_JOB", raising=False)


def runner():
    jobs = steady_jobs(n=10, billed_bytes=10 * GIB, billed=100, queries=200, identity=PIPE) + steady_jobs(n=10, billed_bytes=5 * GIB, billed=40, queries=90, identity=PERSON)
    rows = [r for d in range(2, 6) for r in billing_rows(date(2026, 11, d), analysis_tib=15 * GIB / TIB)]
    return FakeRunner(jobs=jobs, billing_rows_=rows, billing_meta={"first_day": date(2026, 11, 2), "last_day": date(2026, 11, 5), "last_export": "2026-11-06 00:00:00+00"})


def go(monkeypatch, capsys, *argv, writer=None):
    fake = runner()
    monkeypatch.setattr(main, "make_runner", lambda project, location: fake)
    calls = []

    def make_writer(project, location, dataset):
        calls.append((project, location, dataset))
        return writer
    monkeypatch.setattr(main, "make_reporting_writer", make_writer)
    rc = main.main(list(argv))
    out = capsys.readouterr()
    return rc, out.out, out.err, calls


def test_export_publishes_the_forecast_and_shows_run_id_tables_and_verified_counts(monkeypatch, capsys):
    w = FakeWriter()
    rc, out, err, calls = go(monkeypatch, capsys, *ARGS, "--free-tier", "disabled", "--export-bigquery", writer=w)
    assert rc == 0 and "# BigQuery cost forecast from actual usage" in out                          # the existing report is still printed
    assert calls == [("gks-datalake-poc2-dev", "us-central1", "cost_estimator_reporting")]
    meta = w.tables[de.T_METADATA]
    assert len(meta) == 1 and meta[0]["execution_status"] == "SUCCEEDED" and meta[0]["free_tier_mode"] == "disabled" and meta[0]["trigger"] == "manual"
    run_id = meta[0]["run_id"]
    assert run_id.startswith("20261130T071500Z-") and "run_id=%s" % run_id in err and meta[0]["export_id"] in err and "fake-project.fake_dataset" in err
    for t in de.ALL_TABLES:
        assert t in err
    assert "(verified)" in err and "72 row(s)" in err
    assert {r["free_tier_mode"] for r in w.visible(de.T_FORECASTS)} == {"enabled", "disabled"}        # both modes by default, for the dashboard comparison
    assert {r["is_primary_mode"] for r in w.visible(de.T_FORECASTS) if r["free_tier_mode"] == "disabled"} == {True}


def test_a_single_free_tier_mode_can_be_exported(monkeypatch, capsys):
    w = FakeWriter()
    rc, _, err, _ = go(monkeypatch, capsys, *ARGS, "--export-bigquery", "--export-single-free-tier-mode", writer=w)
    assert rc == 0 and {r["free_tier_mode"] for r in w.tables[de.T_FORECASTS]} == {"enabled"} and "36 row(s)" in err


def test_the_forecast_without_export_never_touches_the_reporting_dataset(monkeypatch, capsys):
    rc, out, err, calls = go(monkeypatch, capsys, *ARGS, writer=FakeWriter())
    assert rc == 0 and calls == [] and "exported" not in err and "run_id" not in err and "## Forecast summary" in out


def test_offline_forecasting_and_export_need_no_bigquery_runner(monkeypatch, capsys, tmp_path):
    f = tmp_path / "usage.json"
    go(monkeypatch, capsys, *ARGS, "--save-usage", str(f), writer=FakeWriter())
    monkeypatch.setattr(main, "make_runner", lambda *a: (_ for _ in ()).throw(AssertionError("offline: no BigQuery read")))
    w = FakeWriter()
    monkeypatch.setattr(main, "make_reporting_writer", lambda *a: w)
    rc = main.main(["forecast", "--usage-file", str(f), "--start-month", "2026-12", "--export-bigquery"])
    assert rc == 0 and len(w.visible(de.T_FORECASTS)) == 72
    rc2 = main.main(["forecast", "--usage-file", str(f), "--start-month", "2026-12"])
    assert rc2 == 0


def test_the_dry_run_writes_local_files_and_never_reaches_bigquery(monkeypatch, capsys, tmp_path):
    rc, out, err, calls = go(monkeypatch, capsys, *ARGS, "--export-dry-run", "--out-dir", str(tmp_path), writer=FakeWriter())
    assert rc == 0 and calls == [] and "dry run:" in err and "(verified)" not in err
    d = tmp_path / "dashboard_records"
    assert sorted(p.name for p in d.iterdir()) == sorted(t + ".jsonl" for t in de.ALL_TABLES)
    first = json.loads((d / (de.T_FORECASTS + ".jsonl")).read_text(encoding="utf-8").splitlines()[0])
    assert first["scenario_name"] == "baseline" and first["forecast_month"] == "2026-12-01" and first["currency"] == "USD"


def test_an_export_problem_never_hides_the_forecast_and_exits_with_3(monkeypatch, capsys):
    w = FakeWriter(missing=["dataset fake-project.fake_dataset"] + list(de.ALL_TABLES))
    rc, out, err, _ = go(monkeypatch, capsys, *ARGS, "--export-bigquery", writer=w)
    assert rc == 3 and "## Forecast summary" in out                                                  # the forecast was printed before the export was tried
    assert "export failed at setup" in err and "schema.sql" in err and "nothing from this export is visible" in err and w.calls == []


def test_a_failed_load_exits_with_3_and_leaves_nothing_visible(monkeypatch, capsys):
    w = FakeWriter(fail_load={de.T_SCENARIOS: RuntimeError("quota exceeded")})
    rc, out, err, _ = go(monkeypatch, capsys, *ARGS, "--export-bigquery", writer=w)
    assert rc == 3 and "export failed at load: RuntimeError: quota exceeded" in err and "## Forecast summary" in out
    assert w.published_run(w.tables[de.T_METADATA][0]["run_id"]) is None and all(w.visible(t) == [] for t in de.DATA_TABLES)


def test_running_the_same_run_id_twice_publishes_once(monkeypatch, capsys):
    w = FakeWriter()
    assert go(monkeypatch, capsys, *ARGS, "--export-bigquery", "--run-id", "weekly-2026-48", writer=w)[0] == 0
    rows = {t: len(r) for t, r in w.tables.items()}
    rc, _, err, _ = go(monkeypatch, capsys, *ARGS, "--export-bigquery", "--run-id", "weekly-2026-48", writer=w)
    assert rc == 0 and "already published" in err and "no duplicates" in err and {t: len(r) for t, r in w.tables.items()} == rows


def test_a_cloud_run_execution_is_one_run_even_when_its_task_is_retried(monkeypatch, capsys):
    monkeypatch.setenv("CLOUD_RUN_EXECUTION", "cost-estimator-xk7p2")
    monkeypatch.setenv("CLOUD_RUN_JOB", "cost-estimator")
    w = FakeWriter()
    go(monkeypatch, capsys, *ARGS, "--export-bigquery", writer=w)
    go(monkeypatch, capsys, *ARGS, "--export-bigquery", writer=w)                                      # the retried task
    meta = w.tables[de.T_METADATA]
    assert len(meta) == 1 and meta[0]["run_id"] == "cr-cost-estimator-xk7p2" and meta[0]["trigger"] == "cloud_run_job"


def test_export_options_are_validated(monkeypatch, capsys):
    for flags, text in ((["--export-bigquery", "--export-dry-run"], "either --export-bigquery"), (["--run-id", "abc"], "only used with --export"),
                        (["--export-bigquery", "--run-id", "bad id"], "not valid")):
        rc, out, err, calls = go(monkeypatch, capsys, *ARGS, *flags, writer=FakeWriter())
        assert rc == 2 and text in err and out == "" and calls == []


def test_the_dataset_and_project_are_configurable(monkeypatch, capsys):
    rc, _, _, calls = go(monkeypatch, capsys, *ARGS, "--export-bigquery", "--reporting-dataset", "my_reporting", "--reporting-project", "other-proj", writer=FakeWriter())
    assert rc == 0 and calls == [("other-proj", "us-central1", "my_reporting")]


def test_reporting_ddl_prints_sql_and_runs_nothing(monkeypatch, capsys):
    monkeypatch.setattr(main, "make_runner", lambda *a: (_ for _ in ()).throw(AssertionError("must not read GCP")))
    monkeypatch.setattr(main, "make_reporting_writer", lambda *a: (_ for _ in ()).throw(AssertionError("must not write")))
    assert main.main(["reporting-ddl"]) == 0
    ddl = capsys.readouterr().out
    assert ddl.count("CREATE TABLE IF NOT EXISTS") == 7 and "`gks-datalake-poc2-dev.cost_estimator_reporting`" in ddl
    assert main.main(["reporting-ddl", "--views"]) == 0 and "CREATE OR REPLACE VIEW" in capsys.readouterr().out
    assert main.main(["reporting-ddl", "--reporting-dataset", "x_ds", "--project", "p9"]) == 0 and "`p9.x_ds`" in capsys.readouterr().out


def test_manual_estimate_is_unchanged_and_has_no_export_options(monkeypatch, capsys):
    monkeypatch.setattr(main, "make_reporting_writer", lambda *a: (_ for _ in ()).throw(AssertionError("estimate must not export")))
    for flag in ("--export-bigquery", "--export-dry-run"):
        with pytest.raises(SystemExit):
            main.main(["estimate", "--storage-size", "1", "--storage-unit", "TiB", flag])
        capsys.readouterr()
    assert main.main(["estimate", "--storage-size", "5", "--storage-unit", "TiB"]) == 0 and "# Estimated Future Cost: BigQuery" in capsys.readouterr().out
