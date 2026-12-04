"""The dashboard views. The structural tests always run. The live test runs the real SQL in BigQuery as a pure SELECT over local literals (no tables, no writes);
it is opt-in because it needs credentials: set COST_ESTIMATOR_LIVE_TESTS=1."""
import os

import pytest

import dashboard_export as de
import views_harness as vh
from dashboard_fixtures import make_input

NAMES = ["v_runs", "v_usage_daily", "v_usage_baseline", "v_forecasts", "v_cost_breakdown", "v_scenarios", "v_actual_vs_estimated", "v_kpi_latest", "v_free_tier_comparison",
         "v_forecast_changes", "v_scenario_changes"]


def test_every_view_is_found_and_depends_only_on_earlier_views_and_known_tables():
    vs = vh.views()
    assert [n for n, _ in vs] == NAMES
    known = set(de.ALL_TABLES)
    for i, (name, body) in enumerate(vs):
        assert "`" not in body                                                      # fully qualified names were replaced by bare CTE names
        for ref in set(__import__("re").findall(r"\b(?:FROM|JOIN)\s+(\w+)", body)):
            assert ref in known or ref in {n for n, _ in vs[:i]} or ref in {"r", "baseline", "monthly", "annual", "usage", "history", "published", "UNNEST"}, (name, ref)


def test_the_literal_builder_types_every_kind_of_value():
    col = lambda t, m="NULLABLE": de.Col("c", t, "d", m)      # noqa: E731
    assert vh._lit(col("STRING"), 'a "b" \\ c') == '"a \\"b\\" \\\\ c"' and vh._lit(col("STRING"), None) == "NULL" and vh._lit(col("BOOL"), False) == "FALSE"
    assert vh._lit(col("DATE"), "2026-12-01") == "DATE '2026-12-01'" and vh._lit(col("TIMESTAMP"), "2026-11-30T07:15:00+00:00") == "TIMESTAMP '2026-11-30T07:15:00+00:00'"
    assert vh._lit(col("INT64"), 5) == "5" and vh._lit(col("FLOAT64"), 0.5) == "0.5" and vh._lit(col("STRING", "REPEATED"), ["a", "b"]) == '["a", "b"]' and vh._lit(col("STRING", "REPEATED"), None) == "[]"
    assert "ARRAY<STRUCT<" in vh.cte(de.T_METADATA, []) and "ARRAY<STRING>" in vh.cte(de.T_METADATA, [])


@pytest.mark.skipif(os.environ.get("COST_ESTIMATOR_LIVE_TESTS") != "1", reason="opt-in: set COST_ESTIMATOR_LIVE_TESTS=1 (read-only BigQuery SELECT)")
def test_the_views_run_in_bigquery_and_hide_uncommitted_exports(book):
    inp = make_input(book)
    records = {t: list(r) for t, r in de.build_records(inp, "run-1", "run-1-x1").items()}
    records[de.T_METADATA] = [de.build_metadata(inp, "run-1", "run-1-x1", __import__("datetime").datetime(2026, 11, 30, tzinfo=__import__("datetime").timezone.utc), "SUCCEEDED")]
    records[de.T_FORECASTS] += [dict(r, export_id="run-1-x0") for r in records[de.T_FORECASTS]]          # an uncommitted attempt
    rows = vh.run_select(vh.harness_sql(records, "SELECT COUNT(*) AS n, COUNT(DISTINCT export_id) AS exports FROM v_forecasts"))
    assert rows == [{"n": "72", "exports": "1"}]
    kpi = vh.run_select(vh.harness_sql(records, "SELECT run_id, latest_monthly_estimated_cost FROM v_kpi_latest"))
    assert len(kpi) == 1 and kpi[0]["run_id"] == "run-1"


LIVE = pytest.mark.skipif(os.environ.get("COST_ESTIMATOR_LIVE_TESTS") != "1", reason="opt-in: set COST_ESTIMATOR_LIVE_TESTS=1 (read-only BigQuery SELECT)")


def _published(inp, run_id, when):
    from datetime import datetime, timezone
    t = datetime(2026, 11, when, tzinfo=timezone.utc)
    r = {k: list(v) for k, v in de.build_records(inp, run_id, run_id + "-x1").items()}
    r[de.T_METADATA] = [de.build_metadata(inp, run_id, run_id + "-x1", t, "SUCCEEDED")]
    return r


def _merge(*runs):
    return {t: [row for r in runs for row in r[t]] for t in de.ALL_TABLES}


@LIVE
def test_the_kpi_row_exists_even_when_the_run_has_no_12_month_total(book):
    recs = _published(make_input(book, months=6), "run-short", 28)
    rows = vh.run_select(vh.harness_sql(recs, "SELECT run_id, latest_monthly_estimated_cost, latest_annual_estimated_cost FROM v_kpi_latest"))
    assert len(rows) == 1 and rows[0]["latest_annual_estimated_cost"] is None and rows[0]["latest_monthly_estimated_cost"] is not None


@LIVE
def test_runs_on_different_source_profiles_are_never_compared(book):
    recs = _merge(_published(make_input(book, selected="all"), "run-all", 27), _published(make_input(book, selected="pipeline"), "run-pipe", 28))
    rows = vh.run_select(vh.harness_sql(recs, "SELECT run_id, previous_run_total_estimated_cost, change_vs_previous_run FROM v_forecast_changes WHERE scenario_name = 'baseline' AND free_tier_mode = 'disabled' AND forecast_month = DATE '2026-12-01'"))
    assert len(rows) == 2 and all(r["previous_run_total_estimated_cost"] is None for r in rows)
    same = _merge(_published(make_input(book), "run-1", 27), _published(make_input(book), "run-2", 28))
    rows = vh.run_select(vh.harness_sql(same, "SELECT run_id, previous_run_total_estimated_cost FROM v_scenario_changes WHERE scenario_name = 'baseline' AND free_tier_mode = 'disabled' AND forecast_horizon_months = 12 ORDER BY run_id"))
    assert rows[0]["previous_run_total_estimated_cost"] is None and rows[1]["previous_run_total_estimated_cost"] is not None                # the same profile does compare


@LIVE
def test_every_view_selects_without_error_and_exposes_no_array_columns(book):
    recs = _published(make_input(book), "run-1", 28)
    for name, _ in vh.views():
        rows = vh.run_select(vh.harness_sql(recs, "SELECT * FROM %s LIMIT 3" % name))
        assert rows is not None
        assert not any(k in (rows[0] if rows else {}) for k in ("assumptions", "limitations")), name
