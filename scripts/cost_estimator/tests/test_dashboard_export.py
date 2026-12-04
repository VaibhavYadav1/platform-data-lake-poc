import json
import math
import os
import re
from datetime import date, datetime, timezone

import pytest

import cost_calculator as cc
import dashboard_export as de
import forecast as fc
from dashboard_fixtures import FakeWriter, make_input
from usage_fixtures import GIB, TIB

NOW = datetime(2026, 11, 30, 7, 15, tzinfo=timezone.utc)
HERE = os.path.dirname(os.path.abspath(__file__))
DASH = os.path.join(os.path.dirname(HERE), "dashboard")


@pytest.fixture
def inp(book):
    return make_input(book)


@pytest.fixture
def records(inp):
    return de.build_records(inp, "run-1", "run-1-x1")


# ---------------------------------------------------------------- schemas, DDL and views

def test_every_table_has_run_and_export_keys_and_every_column_is_described():
    assert list(de.SCHEMAS) == [de.T_USAGE_DAILY, de.T_USAGE_BASELINE, de.T_FORECASTS, de.T_BREAKDOWN, de.T_SCENARIOS, de.T_ACTUAL, de.T_METADATA]
    for t, cols in de.SCHEMAS.items():
        names = [c.name for c in cols]
        assert names[:2] == ["run_id", "export_id"] and len(names) == len(set(names)) and cols[0].mode == cols[1].mode == "REQUIRED"
        assert all(c.desc.strip() for c in cols) and de.TABLE_DESCRIPTIONS[t]
        assert all(c.type in ("STRING", "INT64", "FLOAT64", "BOOL", "DATE", "TIMESTAMP") and c.mode in ("NULLABLE", "REQUIRED", "REPEATED") for c in cols)


def test_the_checked_in_schema_file_is_the_generated_ddl():
    with open(os.path.join(DASH, "schema.sql"), encoding="utf-8") as f:
        assert f.read().strip() == de.ddl_sql("gks-datalake-poc2-dev").strip()


def test_the_ddl_only_creates_and_never_drops_replaces_or_deletes():
    ddl = de.ddl_sql("p", "d", "us-central1")
    assert "CREATE SCHEMA IF NOT EXISTS `p.d`" in ddl and ddl.count("CREATE TABLE IF NOT EXISTS") == 7 and "location = 'us-central1'" in ddl
    code = re.sub(r"--.*", "", ddl)                                           # the header comment says "drops" in prose
    for forbidden in ("DROP", "TRUNCATE", "DELETE", "REPLACE", "UPDATE", "MERGE", "INSERT"):
        assert forbidden not in code.upper()
    assert "ARRAY<STRING>" in ddl and "NOT NULL" in ddl


def test_the_views_only_select_and_hold_no_prices_or_cost_formulas():
    sql = de.views_sql()
    assert sql.count("CREATE OR REPLACE VIEW") == 11 and "TABLE `" not in sql.replace("cost_estimator_", "")
    code = re.sub(r"--.*", "", sql)                                           # comments may use any word
    for forbidden in ("INSERT", "DELETE", "DROP", "TRUNCATE", "UPDATE ", "MERGE", "CREATE TABLE"):
        assert forbidden not in code.upper()
    assert not re.search(r"\b(6\.25|0\.023|0\.025|free_quantity|list_unit_price)\b", code)
    assert code.count("execution_status = 'SUCCEEDED'") == 1 and code.count("d.export_id = r.export_id") + code.count(".export_id = r.export_id") >= 6
    for view in ("v_runs", "v_usage_daily", "v_usage_baseline", "v_forecasts", "v_cost_breakdown", "v_scenarios", "v_actual_vs_estimated", "v_kpi_latest", "v_free_tier_comparison",
                 "v_forecast_changes", "v_scenario_changes"):
        assert "`gks-datalake-poc2-dev.cost_estimator_reporting.%s`" % view in sql
    assert "ARRAY_TO_STRING(p.assumptions" in sql and "EXCEPT (assumptions, limitations)" in sql        # no ARRAY column reaches Looker Studio


# ---------------------------------------------------------------- records

def test_every_record_matches_its_schema_exactly(records):
    assert set(records) == set(de.DATA_TABLES)
    for t, rows in records.items():
        assert rows, t
        de.validate_rows(t, rows)
        assert all(set(r) == {c.name for c in de.SCHEMAS[t]} for r in rows)


def test_the_exporter_does_not_price_anything(inp, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the exporter must not calculate costs")
    for mod, name in ((cc, "estimate_future"), (cc, "estimate_on_demand"), (cc, "estimate_storage"), (fc, "_price"), (fc, "forecast_scenario"), (fc, "forecast_all"), (fc, "compare_actual")):
        monkeypatch.setattr(mod, name, boom)
    records = de.build_records(inp, "r", "r-x")
    meta = de.build_metadata(inp, "r", "r-x", NOW, "SUCCEEDED")
    assert records[de.T_FORECASTS] and meta["execution_status"] == "SUCCEEDED"


def test_usage_daily_rows_are_the_analytics_daily_records_for_both_profiles(inp, records):
    rows = records[de.T_USAGE_DAILY]
    for profile, b in inp.baselines.items():
        mine = {r["usage_date"]: r for r in rows if r["source_profile"] == profile}
        assert len(mine) == b.observed_days == 10                                    # one row per calendar day, idle days included
        for d in b.daily:
            r = mine[d.day.isoformat()]
            assert (r["total_queries"], r["billed_queries"], r["bytes_processed"], r["bytes_billed"], r["slot_ms"], r["failed_queries"], r["cached_queries"]) == (
                d.queries, d.billed_queries, d.bytes_processed, d.bytes_billed, d.slot_ms, d.failed, d.cached)
            assert r["is_active_day"] == d.active and r["historical_window_days"] == 10 and r["extraction_timestamp"] == inp.data.extracted_at
    assert {r["usage_date"] for r in rows if r["is_spike_day"]} == {"2026-11-07"}
    assert {r["source_profile"] for r in rows} == {"all", "pipeline"}


def test_the_baseline_table_carries_the_statistics_the_forecast_used(inp, records):
    row = next(r for r in records[de.T_USAGE_BASELINE] if r["source_profile"] == "all" and r["metric"] == "bytes_billed")
    m = inp.baselines["all"].metrics["bytes_billed"]
    assert (row["mean_value"], row["median_value"], row["peak_value"], row["p95_value"], row["mean_calendar_days"], row["mean_active_days"]) == (m.mean, m.median, m.peak, m.p95, m.mean_calendar, m.mean_active)
    assert row["p95_value"] is None and row["denominator"] == "calendar" and row["spike_days"] == 1 and row["spikes_excluded"] is False
    assert {r["metric"] for r in records[de.T_USAGE_BASELINE]} == {"queries", "billed_queries", "bytes_processed", "bytes_billed", "slot_ms", "duration_ms", "failed", "cached"}


def test_forecast_rows_carry_both_free_tier_modes_and_the_engines_numbers(inp, records):
    rows = records[de.T_FORECASTS]
    assert len(rows) == 3 * 2 * 12 and {r["free_tier_mode"] for r in rows} == {"enabled", "disabled"} and {r["scenario_name"] for r in rows} == {"baseline", "moderate", "high"}
    assert {r["is_primary_mode"] for r in rows if r["free_tier_mode"] == "enabled"} == {True} and {r["is_primary_mode"] for r in rows if r["free_tier_mode"] == "disabled"} == {False}
    for s in inp.forecasts:
        mine = [r for r in rows if r["scenario_name"] == s.name and r["free_tier_mode"] == ("enabled" if s.query_free_tier else "disabled")]
        for i, (r, m) in enumerate(zip(mine, s.months), 1):
            assert (r["forecast_month"], r["month_index"], r["days_in_month"], r["forecast_bytes_billed"], r["forecast_query_count"]) == (m.month + "-01", i, m.days, m.bytes_billed, m.queries)
            assert (r["query_cost_before_free_tier"], r["free_tier_deduction"], r["query_cost_after_free_tier"], r["storage_cost"], r["total_estimated_cost"]) == (
                m.query_cost_before_free, m.free_tier_deduction, m.query_cost, m.storage_cost, m.total)
            assert r["growth_percentage"] == pytest.approx(s.growth * 100) and r["growth_mode"] == "step" and r["currency"] == "USD" and r["pricing_date"] == inp.report["prices"]["retrieved_at"][:10]
    for r in rows:
        assert r["total_estimated_cost"] == pytest.approx(r["query_cost_after_free_tier"] + r["storage_cost"]) and r["query_cost_after_free_tier"] == pytest.approx(r["query_cost_before_free_tier"] - r["free_tier_deduction"])
        if r["free_tier_mode"] == "disabled":
            assert r["free_tier_deduction"] == 0


def test_the_breakdown_components_add_up_to_each_months_total(records, book):
    by = {}
    for r in records[de.T_BREAKDOWN]:
        by.setdefault((r["scenario_name"], r["free_tier_mode"], r["forecast_month"]), []).append(r)
    forecast = {(r["scenario_name"], r["free_tier_mode"], r["forecast_month"]): r for r in records[de.T_FORECASTS]}
    assert len(by) == len(forecast) == 72
    rate = book.get("analysis").list_unit_price
    for key, comps in by.items():
        assert [c["component_name"] for c in comps] == ["query_processing", "query_free_tier_deduction", "storage"]
        assert sum(c["estimated_cost"] for c in comps) == pytest.approx(forecast[key]["total_estimated_cost"])
        q, d, s = comps
        assert q["usage_quantity"] == pytest.approx(forecast[key]["forecast_bytes_billed"] / TIB) and q["unit_price"] == pytest.approx(rate) and d["is_deduction"] and d["estimated_cost"] <= 0
        assert s["usage_unit"].startswith("GiB") and s["unit_price_unit"] == "USD per GiB-month" and q["unit_price_unit"] == "USD per TiB"


def test_scenario_totals_are_the_sums_of_the_exported_months(records):
    months = {}
    for r in records[de.T_FORECASTS]:
        months.setdefault((r["scenario_name"], r["free_tier_mode"]), []).append(r)
    rows = records[de.T_SCENARIOS]
    assert {r["forecast_horizon_months"] for r in rows} == {1, 3, 6, 12} and len(rows) == 3 * 2 * 4
    for r in rows:
        ms = months[(r["scenario_name"], r["free_tier_mode"])][:r["forecast_horizon_months"]]
        assert r["total_estimated_cost"] == pytest.approx(sum(m["total_estimated_cost"] for m in ms)) and r["free_tier_deduction"] == pytest.approx(sum(m["free_tier_deduction"] for m in ms))
        assert r["average_monthly_cost"] == pytest.approx(r["total_estimated_cost"] / r["forecast_horizon_months"])
        assert r["first_forecast_month"] == ms[0]["forecast_month"] and r["last_forecast_month"] == ms[-1]["forecast_month"]


def test_actual_billed_and_estimates_are_separate_rows_with_gross_credits_and_net(records):
    rows = {r["figure_code"]: r for r in records[de.T_ACTUAL]}
    assert set(rows) == {"A_ACTUAL_QUERY_PROCESSING", "A_ACTUAL_ALL_BIGQUERY", "B_ESTIMATE_BEFORE_FREE_TIER", "C_ESTIMATE_AFTER_FREE_TIER"}
    a, q = rows["A_ACTUAL_ALL_BIGQUERY"], rows["A_ACTUAL_QUERY_PROCESSING"]
    assert a["source_type"] == "ACTUAL_BILLED" and (a["gross"], a["credits"], a["net"]) == pytest.approx((9.5, -9.5, 0.0)) and a["billing_currency"] == "INR" and a["estimated_cost_usd"] is None
    assert (q["gross"], q["credits"], q["net"]) == (0, 0, 0)
    for code in ("B_ESTIMATE_BEFORE_FREE_TIER", "C_ESTIMATE_AFTER_FREE_TIER"):
        e = rows[code]
        assert e["source_type"] == "ESTIMATE_LIST_PRICE" and e["gross"] is None and e["net"] is None and e["estimated_cost_usd"] is not None and e["billing_currency"] is None
    assert rows["B_ESTIMATE_BEFORE_FREE_TIER"]["estimated_cost_usd"] > rows["C_ESTIMATE_AFTER_FREE_TIER"]["estimated_cost_usd"] == 0
    assert a["is_incomplete"] is True and a["days_compared"] == 4 and (a["first_day_compared"], a["last_day_compared"]) == ("2026-11-02", "2026-11-05") and "nothing after" in a["notes"]


def test_without_billing_data_there_are_no_actual_rows_and_the_status_says_why(book):
    i = make_input(book, billing=False)
    assert de.build_records(i, "r", "x")[de.T_ACTUAL] == []
    assert de.build_metadata(i, "r", "x", NOW, "SUCCEEDED")["actual_comparison_status"].startswith("unavailable:")
    assert de.build_metadata(make_input(book), "r", "x", NOW, "SUCCEEDED")["actual_comparison_status"] == "incomplete"


def test_the_metadata_row_describes_the_run(inp):
    m = de.build_metadata(inp, "run-1", "run-1-x1", NOW, "SUCCEEDED", None, {"a": 1}, "manual", NOW)
    de.validate_rows(de.T_METADATA, [m])
    assert (m["run_id"], m["export_id"], m["execution_status"], m["error_message"], m["project_id"], m["region"]) == ("run-1", "run-1-x1", "SUCCEEDED", None, "test-project", "us-central1")
    assert (m["historical_start_date"], m["historical_end_date"], m["historical_days_available"], m["data_sufficiency_status"]) == ("2026-11-01", "2026-11-10", 10, "preliminary")
    assert (m["selected_source_profile"], m["free_tier_mode"], m["denominator"], m["currency"], m["horizon_months"], m["forecast_start_month"]) == ("all", "enabled", "calendar", "USD", 12, "2026-12-01")
    assert m["pricing_retrieval_date"] == inp.report["prices"]["retrieved_at"][:10] and m["current_storage_bytes"] == 100 * GIB and m["execution_timestamp"] == NOW.isoformat()
    assert "baseline +0%" in m["growth_scenarios"] and "high +50%" in m["growth_scenarios"] and json.loads(m["row_counts_json"]) == {"a": 1}
    assert any("ACTIVE LOGICAL" in a for a in m["assumptions"]) and any("snapshot" in a.lower() for a in m["assumptions"]) and m["limitations"]
    assert json.loads(m["options_json"])["growth_mode"] == "step" and "end" not in json.loads(m["options_json"])


def test_no_identity_or_credential_reaches_any_record(inp, records):
    text = json.dumps(records, default=str) + json.dumps(de.build_metadata(inp, "r", "x", NOW, "FAILED", "denied for dev.person@example.com token=ya29.SECRET", {}), default=str)
    assert "@" not in text and "example.com" not in text and "ya29" not in text and "SECRET" not in text and "human user" not in text
    assert "[email]" in text                                                         # the e-mail in a limitation was masked, not dropped silently


def test_scrub_masks_emails_and_credentials():
    s = de.scrub("a.b+c@corp.example.org said Bearer abc.def and api_key: AIzaSyD-1234567890abcdef and token=xyz")
    assert "@" not in s and "abc.def" not in s and "AIza" not in s and "xyz" not in s and de.scrub(None) == "" and de.scrub("plain text") == "plain text"


def test_validate_rows_rejects_wrong_shapes_before_anything_is_written(records):
    good = dict(records[de.T_FORECASTS][0])
    for bad, text in (({**good, "extra": 1}, "extra"), ({k: v for k, v in good.items() if k != "scenario_name"}, "missing"), ({**good, "run_id": None}, "REQUIRED"),
                      ({**good, "total_estimated_cost": math.nan}, "FLOAT64"), ({**good, "forecast_month": "Dec 2026"}, "DATE"), ({**good, "month_index": True}, "INT64"),
                      ({**good, "is_primary_mode": "yes"}, "BOOL"), ({**good, "currency": 5}, "STRING")):
        with pytest.raises(de.ExportError, match=text):
            de.validate_rows(de.T_FORECASTS, [bad])
    meta = {c.name: None for c in de.SCHEMAS[de.T_METADATA]}
    meta.update(run_id="r", export_id="e", execution_timestamp=NOW.isoformat(), execution_status="SUCCEEDED", assumptions="not a list")
    with pytest.raises(de.ExportError, match="list of strings"):
        de.validate_rows(de.T_METADATA, [meta])


# ---------------------------------------------------------------- run ids

def test_run_ids_are_unique_valid_and_checked():
    a, b = de.new_run_id(NOW), de.new_run_id(NOW)
    assert a != b and a.startswith("20261130T071500Z-") and de.RUN_ID_RE.match(a) and de.new_export_id(a).startswith(a + "-x")
    assert de.check_run_id("ok_run-1") == "ok_run-1"
    for bad in ("", "-leading", "has space", "x" * 65, "semi;colon"):
        with pytest.raises(de.ExportError):
            de.check_run_id(bad)


def test_a_cloud_run_execution_name_becomes_a_stable_run_id():
    assert de.run_id_from_environment({"CLOUD_RUN_EXECUTION": "cost-estimator-abc12"}) == "cr-cost-estimator-abc12"
    assert de.run_id_from_environment({}) is None and de.RUN_ID_RE.match(de.run_id_from_environment({"CLOUD_RUN_EXECUTION": "a.b/c" * 30}))


# ---------------------------------------------------------------- publishing: validate, load, verify, commit

def test_a_successful_publish_loads_every_table_then_commits_last(inp):
    w = FakeWriter()
    res = de.publish(w, inp, "run-1", NOW, export_id="run-1-x1")
    assert res.status == "PUBLISHED" and res.counts[de.T_FORECASTS] == 72 and res.tables == list(de.ALL_TABLES)
    order = [c[0] for c in w.calls]
    assert order == list(de.DATA_TABLES) + [de.T_METADATA] and order[-1] == de.T_METADATA                  # the commit marker is written last
    assert [c[1] for c in w.calls] == ["run-1-x1-" + t for t in order]                                      # deterministic job ids: a re-sent call cannot load twice
    meta = w.tables[de.T_METADATA]
    assert len(meta) == 1 and meta[0]["execution_status"] == "SUCCEEDED" and json.loads(meta[0]["row_counts_json"])[de.T_FORECASTS] == 72
    assert w.published_run("run-1")["export_id"] == "run-1-x1" and len(w.visible(de.T_FORECASTS)) == 72


def test_publishing_an_already_published_run_is_a_no_op(inp):
    w = FakeWriter()
    de.publish(w, inp, "run-1", NOW, export_id="run-1-x1")
    before = {t: len(r) for t, r in w.tables.items()}
    again = de.publish(w, inp, "run-1", NOW)
    assert again.status == "ALREADY_PUBLISHED" and again.export_id == "run-1-x1" and {t: len(r) for t, r in w.tables.items()} == before          # no duplicates


def test_a_failed_attempt_is_invisible_and_a_retry_succeeds_without_duplicates(inp):
    w = FakeWriter(fail_load={de.T_BREAKDOWN: RuntimeError("503 backend error")})
    with pytest.raises(de.ExportError) as e:
        de.publish(w, inp, "run-1", NOW, export_id="run-1-x1")
    assert e.value.stage == "load" and "503" in e.value.detail
    assert w.published_run("run-1") is None and all(w.visible(t) == [] for t in de.DATA_TABLES)                  # half-written rows are never shown
    assert [m["execution_status"] for m in w.tables[de.T_METADATA]] == ["FAILED"] and w.tables[de.T_METADATA][0]["error_message"].startswith("load:")
    orphans = {t: len(w.tables[t]) for t in de.DATA_TABLES}
    assert orphans[de.T_USAGE_DAILY] > 0 and orphans[de.T_BREAKDOWN] == 0                                         # earlier tables were loaded before the failure
    w.fail_load.clear()
    res = de.publish(w, inp, "run-1", NOW, export_id="run-1-x2")                                                   # the retry: same run, a new export attempt
    assert res.status == "PUBLISHED"
    ok = [m for m in w.tables[de.T_METADATA] if m["execution_status"] == "SUCCEEDED"]
    assert len(ok) == 1 and ok[0]["export_id"] == "run-1-x2"
    assert {r["export_id"] for t in de.DATA_TABLES for r in w.visible(t)} == {"run-1-x2"} and len(w.visible(de.T_FORECASTS)) == 72      # exactly one copy is visible
    assert len([r for r in w.tables[de.T_USAGE_DAILY] if r["export_id"] == "run-1-x1"]) == orphans[de.T_USAGE_DAILY]    # nothing was deleted or overwritten


def test_a_row_count_mismatch_stops_before_the_commit(inp):
    w = FakeWriter(tamper={de.T_SCENARIOS: -1})
    with pytest.raises(de.ExportError) as e:
        de.publish(w, inp, "run-1", NOW, export_id="run-1-x1")
    assert e.value.stage == "verify" and de.T_SCENARIOS in e.value.detail and w.published_run("run-1") is None
    assert [m["execution_status"] for m in w.tables[de.T_METADATA]] == ["FAILED"]


def test_a_failure_while_committing_leaves_the_run_unpublished(inp):
    w = FakeWriter(tamper={de.T_METADATA: -1})
    with pytest.raises(de.ExportError) as e:
        de.publish(w, inp, "run-1", NOW, export_id="run-1-x1")
    assert e.value.stage == "commit"


def test_a_missing_dataset_or_table_stops_the_export_and_creates_nothing(inp):
    w = FakeWriter(missing=["dataset fake-project.fake_dataset"] + list(de.ALL_TABLES))
    with pytest.raises(de.ExportError) as e:
        de.publish(w, inp, "run-1", NOW)
    assert e.value.stage == "setup" and "schema.sql" in e.value.detail and "never creates" in e.value.detail
    assert w.calls == [] and all(r == [] for r in w.tables.values())
    assert not any(hasattr(de.BigQueryWriter, n) for n in ("create_dataset", "create_table", "delete_table", "truncate"))
    src = open(os.path.join(os.path.dirname(HERE), "dashboard_export.py"), encoding="utf-8").read()
    assert not re.search(r"\.(create_dataset|create_table|delete_table|delete_dataset|update_table)\(", src) and "WRITE_TRUNCATE" not in src and "WRITE_APPEND" in src


def test_an_invalid_row_stops_the_export_before_the_first_load(inp, monkeypatch):
    w = FakeWriter()
    real = de.build_records

    def corrupt(*a, **k):
        r = real(*a, **k)
        r[de.T_FORECASTS][3]["total_estimated_cost"] = float("nan")
        return r
    monkeypatch.setattr(de, "build_records", corrupt)
    with pytest.raises(de.ExportError) as e:
        de.publish(w, inp, "run-1", NOW)
    assert e.value.stage == "validate" and w.calls == []


def test_a_bad_run_id_is_refused_before_anything_happens(inp):
    w = FakeWriter()
    with pytest.raises(de.ExportError):
        de.publish(w, inp, "bad id", NOW)
    assert w.calls == []


def test_a_failed_failure_record_does_not_hide_the_real_error(inp):
    w = FakeWriter(fail_load={de.T_FORECASTS: RuntimeError("boom"), de.T_METADATA: RuntimeError("metadata also down")})
    with pytest.raises(de.ExportError) as e:
        de.publish(w, inp, "run-1", NOW)
    assert "boom" in e.value.detail


def test_only_one_free_tier_mode_when_asked(book):
    one = de.build_records(make_input(book, both_modes=False), "r", "x")
    assert {r["free_tier_mode"] for r in one[de.T_FORECASTS]} == {"enabled"} and len(one[de.T_FORECASTS]) == 36
    off = de.build_records(make_input(book, free_tier=False, both_modes=False), "r", "x")
    assert {r["free_tier_mode"] for r in off[de.T_FORECASTS]} == {"disabled"} and all(r["is_primary_mode"] for r in off[de.T_FORECASTS])
    assert de.build_metadata(make_input(book, free_tier=False), "r", "x", NOW, "SUCCEEDED")["free_tier_mode"] == "disabled"


def test_the_dry_run_writer_writes_the_same_records_to_local_files(inp, tmp_path):
    w = de.JsonlWriter(str(tmp_path / "out"))
    res = de.publish(w, inp, "run-1", NOW, export_id="run-1-x1")
    assert res.status == "PUBLISHED"
    for t in de.DATA_TABLES:
        lines = (tmp_path / "out" / (t + ".jsonl")).read_text(encoding="utf-8").splitlines()
        assert len(lines) == res.counts[t] and json.loads(lines[0])["run_id"] == "run-1"
    assert len((tmp_path / "out" / (de.T_METADATA + ".jsonl")).read_text(encoding="utf-8").splitlines()) == 1


# ---------------------------------------------------------------- pre-deployment checks: the SQL files, the schemas and the exporter agree, and nothing existing can be touched

def _ddl_tables(sql: str) -> dict:
    out = {}
    for m in re.finditer(r"CREATE TABLE IF NOT EXISTS `[^`.]+\.[^`.]+\.(\w+)` \(\n(.*?)\n\)\nOPTIONS", sql, flags=re.S):
        cols = []
        for line in m.group(2).split("\n"):
            c = re.match(r"  (\w+) (ARRAY<\w+>|\w+)( NOT NULL)? OPTIONS \(description = '", line)
            assert c, line
            name, typ, notnull = c.groups()
            cols.append((name, typ.replace("ARRAY<", "").replace(">", ""), "REPEATED" if typ.startswith("ARRAY") else ("REQUIRED" if notnull else "NULLABLE")))
        out[m.group(1)] = cols
    return out


def test_the_ddl_has_exactly_the_columns_types_and_modes_the_exporter_writes():
    with open(os.path.join(DASH, "schema.sql"), encoding="utf-8") as f:
        tables = _ddl_tables(f.read())
    assert list(tables) == list(de.ALL_TABLES) == list(de.SCHEMAS)
    for t, cols in tables.items():
        assert cols == [(c.name, c.type, c.mode) for c in de.SCHEMAS[t]], t


def test_real_records_fit_the_ddl_columns_exactly(inp):
    with open(os.path.join(DASH, "schema.sql"), encoding="utf-8") as f:
        ddl = _ddl_tables(f.read())
    recs = de.build_records(inp, "r", "x")
    recs[de.T_METADATA] = [de.build_metadata(inp, "r", "x", NOW, "SUCCEEDED")]
    for t, rows in recs.items():
        assert rows and all(list(r) and set(r) == {c[0] for c in ddl[t]} for r in rows), t
        assert all((r[n] is not None) for r in rows for n, _, mode in ddl[t] if mode == "REQUIRED"), t


def test_both_sql_files_touch_only_the_new_dataset():
    ds = "gks-datalake-poc2-dev.cost_estimator_reporting"
    views = {"v_runs", "v_usage_daily", "v_usage_baseline", "v_forecasts", "v_cost_breakdown", "v_scenarios", "v_actual_vs_estimated", "v_kpi_latest", "v_free_tier_comparison",
             "v_forecast_changes", "v_scenario_changes"}
    for name, allowed in (("schema.sql", {ds} | {ds + "." + t for t in de.ALL_TABLES}), ("views.sql", {ds + "." + x for x in set(de.ALL_TABLES) | views})):
        with open(os.path.join(DASH, name), encoding="utf-8") as f:
            found = set(re.findall(r"`([^`]+)`", re.sub(r"--.*", "", f.read())))
        found = {x for x in found if "." in x}
        assert found <= allowed, (name, sorted(found - allowed))
        assert found, name


def test_one_location_everywhere_and_no_automatic_expiry():
    import usage_extract as ux
    for name in ("schema.sql", "views.sql"):
        with open(os.path.join(DASH, name), encoding="utf-8") as f:
            text = f.read()
        assert set(re.findall(r"\b(?:us|eu|asia|europe|northamerica|southamerica|australia|me|africa)-[a-z]+\d+\b", text)) <= {"us-central1"}, name
        assert not re.search(r"expiration|partition_expiration|default_table_expiration", text, re.I), name           # history is never expired automatically
    assert "location = 'us-central1'" in de.ddl_sql("p") and ux.DEFAULT_LOCATION == "us-central1"
    assert "location = 'europe-west1'" in de.ddl_sql("p", location="europe-west1")


def test_nothing_existing_can_be_overwritten_by_the_ddl():
    code = re.sub(r"--.*", "", de.ddl_sql("p"))
    assert len(re.findall(r"CREATE SCHEMA IF NOT EXISTS", code)) == 1 and len(re.findall(r"CREATE TABLE IF NOT EXISTS", code)) == 7
    assert not re.search(r"CREATE (OR REPLACE )?TABLE(?! IF NOT EXISTS)|CREATE OR REPLACE|CREATE SCHEMA(?! IF NOT EXISTS)", code)


def test_the_exporter_can_only_read_and_append():
    import ast
    src = open(os.path.join(os.path.dirname(HERE), "dashboard_export.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert not {c for c in calls if re.search(r"delete|create|update|drop|truncate|insert_rows|merge|patch|set_iam|copy|extract_table", c, re.I)}
    assert {c for c in calls if c in ("get_dataset", "get_table", "get_job", "load_table_from_json", "query", "list_datasets")} == {"get_dataset", "get_table", "get_job", "load_table_from_json", "query"}
    def text_of(node):                                                               # the string literal at the start of "literal" or "literal" % args
        while isinstance(node, ast.BinOp):
            node = node.left
        return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None
    sent = [text_of(n.args[0]) for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "query"]
    assert len(sent) == 2 and all(t and t.lstrip().upper().startswith("SELECT") for t in sent)       # every statement sent to BigQuery is a SELECT
    ddl_fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "ddl_sql")
    in_ddl = {id(c) for c in ast.walk(ddl_fn)}
    ddl_words = re.compile(r"\s*(INSERT|UPDATE|DELETE|MERGE|CREATE|DROP|TRUNCATE|ALTER)")
    stray = [c.value for c in ast.walk(tree) if isinstance(c, ast.Constant) and isinstance(c.value, str) and ddl_words.match(c.value) and id(c) not in in_ddl]
    assert stray == []                                                               # DDL text exists only inside ddl_sql(), which only returns it
    assert re.findall(r"WRITE_\w+", src) == ["WRITE_APPEND"] and src.count("ddl_sql(") == 1             # only the definition: nothing in the module ever calls it
    main_src = open(os.path.join(os.path.dirname(HERE), "main.py"), encoding="utf-8").read()
    assert main_src.count("de.ddl_sql(") == 1 and re.search(r"print\(de\.views_sql\(\) if a\.views else de\.ddl_sql\(", main_src)         # printed for review, never executed
