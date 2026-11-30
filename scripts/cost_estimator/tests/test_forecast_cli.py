import json
from datetime import date

import pytest

import main
from conftest import client_for
from usage_fixtures import GIB, PERSON, PIPE, FakeRunner, billing_rows, job, steady_jobs

ARGS = ["forecast", "--from-actual", "--days", "10", "--end", "2026-11-10", "--start-month", "2026-12"]


@pytest.fixture(autouse=True)
def fake_catalog(monkeypatch, catalog):
    monkeypatch.setattr(main, "make_client", lambda: client_for(catalog))


def runner(**kw):
    jobs = steady_jobs(n=10, billed_bytes=10 * GIB, billed=100, queries=200, identity=PIPE) + steady_jobs(n=10, billed_bytes=5 * GIB, billed=40, queries=90, identity=PERSON)
    rows = [r for d in range(2, 6) for r in billing_rows(date(2026, 11, d), analysis_tib=15 * GIB / 2 ** 40)]
    base = dict(jobs=jobs, billing_rows_=rows, billing_meta={"first_day": date(2026, 11, 2), "last_day": date(2026, 11, 5), "last_export": "2026-11-06 00:00:00+00"})
    base.update(kw)
    return FakeRunner(**base)


def go(monkeypatch, capsys, fake, *argv):
    monkeypatch.setattr(main, "make_runner", lambda project, location: fake)
    rc = main.main(list(argv))
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_forecast_prints_history_forecast_and_actual_versus_estimated(monkeypatch, capsys):
    rc, out, err = go(monkeypatch, capsys, runner(), *ARGS)
    assert rc == 0 and err == ""
    for section in ("## Data sufficiency", "## Historical usage summary", "## Forecast summary", "## Actual versus estimated cost", "## Assumptions", "## Limitations"):
        assert section in out
    for name in ("baseline", "moderate", "high"):
        assert "### Scenario: %s" % name in out
    assert "Status: preliminary" in out and "not billed amounts" in out and "2026-12" in out and "1 month(s)" in out and "12 month(s)" in out
    assert "| Month | Days | Queries | Bytes billed | Storage | Query cost before free tier | Free-tier deduction | Query cost after free tier | Storage cost | Total |" in out
    assert "Query free tier ENABLED" in out


def test_no_email_address_or_credential_reaches_the_report(monkeypatch, capsys):
    monkeypatch.setenv("GCP_BILLING_API_KEY", "")
    _, out, _ = go(monkeypatch, capsys, runner(), *ARGS)
    assert PERSON not in out and "example.com" not in out and "human user 1" in out and "sa-dwh-writer-dev" in out


def test_json_output_has_the_same_content_as_markdown(monkeypatch, capsys):
    rc, out, _ = go(monkeypatch, capsys, runner(), *ARGS, "--format", "json")
    r = json.loads(out)
    assert rc == 0 and r["label"].startswith("FORECAST FROM ACTUAL USAGE") and [s["name"] for s in r["forecast"]["scenarios"]] == ["baseline", "moderate", "high"]
    s = r["forecast"]["scenarios"][0]
    assert len(s["months"]) == 12 and [t["months"] for t in s["totals"]] == [1, 3, 6, 12] and len(s["quarters"]) == 4
    assert r["historical"]["storage"]["kind"].startswith("CURRENT SNAPSHOT") and r["actual_vs_estimated"]["available"] is True
    assert set(r["historical"]["profiles"]) == {"all", "pipeline"} and r["historical"]["sufficiency"]["label"] == "preliminary"


def test_reports_can_be_written_to_a_directory(monkeypatch, capsys, tmp_path):
    rc, _, err = go(monkeypatch, capsys, runner(), *ARGS, "--out-dir", str(tmp_path / "rep"))
    assert rc == 0 and (tmp_path / "rep" / "forecast.md").read_text(encoding="utf-8").startswith("# BigQuery cost forecast from actual usage")
    assert json.loads((tmp_path / "rep" / "forecast.json").read_text(encoding="utf-8"))["region"] == "us-central1" and "forecast.json" in err


def test_a_saved_extraction_reproduces_the_forecast_offline(monkeypatch, capsys, tmp_path):
    f = tmp_path / "usage.json"
    _, live, _ = go(monkeypatch, capsys, runner(), *ARGS, "--save-usage", str(f))
    monkeypatch.setattr(main, "make_runner", lambda *a: (_ for _ in ()).throw(AssertionError("GCP must not be touched with --usage-file")))
    rc = main.main(["forecast", "--usage-file", str(f), "--start-month", "2026-12"])
    assert rc == 0 and capsys.readouterr().out == live


def test_the_pipeline_profile_leaves_out_people(monkeypatch, capsys):
    _, out_all, _ = go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "baseline", "--format", "json")
    _, out_pipe, _ = go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "baseline", "--source", "pipeline", "--format", "json")
    a, p = json.loads(out_all), json.loads(out_pipe)
    assert p["forecast"]["profile"] == "pipeline" and p["forecast"]["scenarios"][0]["months"][0]["bytes_billed"] < a["forecast"]["scenarios"][0]["months"][0]["bytes_billed"]
    assert any("not split between pipeline and human" in x for x in p["limitations"])


def test_calendar_active_spike_growth_and_custom_options_change_the_forecast(monkeypatch, capsys):
    jobs = steady_jobs(n=9, billed_bytes=10 * GIB) + [job(date(2026, 11, 10), bb=200 * GIB, billed=100, jobs=200)]
    fake = lambda: runner(jobs=jobs)           # noqa: E731
    month = lambda *extra: json.loads(go(monkeypatch, capsys, fake(), *ARGS, "--scenario", "baseline", "--format", "json", *extra)[1])["forecast"]["scenarios"][0]["months"][0]["bytes_billed"]   # noqa: E731
    base, no_spike = month(), month("--exclude-spikes")
    assert base == pytest.approx(29 * GIB * 31) and no_spike == pytest.approx(10 * GIB * 31)
    r = json.loads(go(monkeypatch, capsys, fake(), *ARGS, "--custom-growth", "25", "--growth-mode", "compound", "--horizon", "6", "--format", "json")[1])
    custom = next(s for s in r["forecast"]["scenarios"] if s["name"] == "custom")
    assert custom["growth_percent"] == 25.0 and custom["growth_mode"] == "compound" and len(custom["months"]) == 6 and [t["months"] for t in custom["totals"]] == [1, 3, 6]


def test_a_denied_jobs_view_stops_with_a_clear_message(monkeypatch, capsys):
    rc, out, err = go(monkeypatch, capsys, runner(errors={"JOBS_BY_PROJECT": PermissionError("Access Denied: bigquery.jobs.listAll")}), *ARGS)
    assert rc == 2 and out == "" and err.startswith("error: jobs") and "Access Denied" in err and "Traceback" not in err


def test_missing_billing_and_denied_storage_are_reported_and_the_forecast_still_runs(monkeypatch, capsys):
    fake = runner(errors={"MAX(export_time)": LookupError("Not found: Table x"), "list_datasets": PermissionError("Access Denied: datasets")})
    rc, out, _ = go(monkeypatch, capsys, fake, *ARGS)
    assert rc == 0 and "not available:** billing export not read" in out and "current storage unavailable" in out and "**Current storage:** not available" in out
    assert "### Scenario: baseline" in out


def test_no_billing_flag_skips_the_export_entirely(monkeypatch, capsys):
    fake = runner()
    rc, out, _ = go(monkeypatch, capsys, fake, *ARGS, "--no-billing", "--no-storage")
    assert rc == 0 and not any("usage_start_time" in s or "__TABLES__" in s for s in fake.sql) and "not available:**" in out


def test_a_window_without_billed_queries_refuses_to_forecast(monkeypatch, capsys):
    rc, out, err = go(monkeypatch, capsys, runner(jobs=[job(date(2026, 11, 3), billed=0, bb=0)]), *ARGS)
    assert rc == 2 and "nothing to base a forecast on" in err and out == ""


def test_bad_options_are_clear_errors(monkeypatch, capsys):
    assert go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "huge")[0] == 2
    assert go(monkeypatch, capsys, runner(), *ARGS, "--start-month", "Dec-2026")[0] == 2
    assert go(monkeypatch, capsys, runner(), "forecast", "--usage-file", "does-not-exist.json")[0] == 2


def test_the_manual_estimate_command_is_unchanged(monkeypatch, capsys):
    monkeypatch.setattr(main, "make_runner", lambda *a: (_ for _ in ()).throw(AssertionError("manual mode must not read GCP")))
    rc = main.main(["estimate", "--storage-size", "5", "--storage-unit", "TiB", "--queries-per-day", "200", "--operating-days", "22", "--query-size", "50", "--query-unit", "GiB"])
    out = capsys.readouterr().out
    assert rc == 0 and "# Estimated Future Cost: BigQuery" in out and "ESTIMATED FUTURE COST" in out


# ---------------------------------------------------------------- --free-tier enabled | disabled

def _scenario(out):
    return json.loads(out)["forecast"]["scenarios"][0]


def big_runner():
    return runner(jobs=steady_jobs(n=10, billed_bytes=50 * GIB, billed=100, queries=200, identity=PIPE))     # 50 GiB a day: over 1 TiB a month


def test_free_tier_disabled_bills_every_byte_and_both_modes_use_the_same_usage(monkeypatch, capsys):
    _, on, _ = go(monkeypatch, capsys, big_runner(), *ARGS, "--scenario", "baseline", "--format", "json")
    rc, off, err = go(monkeypatch, capsys, big_runner(), *ARGS, "--scenario", "baseline", "--free-tier", "disabled", "--format", "json")
    on_s, off_s = _scenario(on), _scenario(off)
    assert rc == 0 and json.loads(on)["free_tier"]["mode"] == "enabled" and json.loads(off)["free_tier"]["mode"] == "disabled"
    for a, b in zip(on_s["months"], off_s["months"]):
        assert a["bytes_billed"] == b["bytes_billed"] and a["storage_cost"] == b["storage_cost"]
        assert b["free_tier_deduction"] == 0 and b["query_cost"] == pytest.approx(b["query_cost_before_free"]) and b["query_cost"] == pytest.approx(a["query_cost_before_free"])
        assert a["query_cost"] == pytest.approx(a["query_cost_before_free"] - a["free_tier_deduction"]) and a["free_tier_deduction"] > 0
    assert off_s["totals"][-1]["query_cost"] == pytest.approx(on_s["totals"][-1]["query_cost_before_free"])
    assert err == ""


def test_the_report_states_which_free_tier_mode_was_used(monkeypatch, capsys):
    _, on, _ = go(monkeypatch, capsys, big_runner(), *ARGS, "--scenario", "baseline")
    _, off, _ = go(monkeypatch, capsys, big_runner(), *ARGS, "--scenario", "baseline", "--free-tier", "disabled")
    assert "## Free-tier mode" in on and "**Query free tier ENABLED.**" in on and "Query free tier **enabled**" in on
    assert "**Query free tier DISABLED.**" in off and "already exhausted" in off and "Query free tier **disabled**" in off and "Query free tier DISABLED:" in off
    assert "Storage: unchanged in both modes" in off
    for text in (on, off):
        assert "| Query cost before free tier | Free-tier deduction | Query cost after free tier | Storage cost | Total |" in text and "Horizon (sum of the months)" in text


def test_a_previously_used_allowance_is_reported_as_ignored_when_disabled(monkeypatch, capsys):
    rc, out, err = go(monkeypatch, capsys, big_runner(), *ARGS, "--scenario", "baseline", "--free-tier", "disabled", "--on-demand-free-tib-used", "0.5")
    assert rc == 0 and "ignored" in err and "--on-demand-free-tib-used was given and is ignored" in out
    rc, out, err = go(monkeypatch, capsys, big_runner(), *ARGS, "--scenario", "baseline", "--on-demand-free-tib-used", "0.5")
    assert rc == 0 and err == "" and "ignored" not in out


def test_the_default_is_the_free_tier_enabled_and_a_bad_value_is_rejected(monkeypatch, capsys):
    _, default, _ = go(monkeypatch, capsys, big_runner(), *ARGS, "--format", "json")
    _, explicit, _ = go(monkeypatch, capsys, big_runner(), *ARGS, "--free-tier", "enabled", "--format", "json")
    assert default == explicit and json.loads(default)["options"]["query_free_tier"] is True
    with pytest.raises(SystemExit):
        main.main(list(ARGS) + ["--free-tier", "maybe"])
