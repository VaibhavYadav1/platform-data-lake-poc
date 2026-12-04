"""Tests added by the final review of the free-tier work: how actual, estimated and forecast figures are kept apart, and the edge cases around the free tier."""
import json
from datetime import date

import pytest

import forecast as fc
import main
import usage_analytics as ua
import usage_extract as ux
from conftest import client_for
from usage_fixtures import GIB as G, PERSON, PIPE, FakeRunner, TIB, billing_rows, job, steady_jobs, usage

ARGS = ["forecast", "--from-actual", "--days", "10", "--end", "2026-11-10", "--start-month", "2026-12"]


@pytest.fixture(autouse=True)
def fake_catalog(monkeypatch, catalog):
    monkeypatch.setattr(main, "make_client", lambda: client_for(catalog))


def runner(billing=True, **kw):
    jobs = steady_jobs(n=10, billed_bytes=10 * G, billed=100, queries=200, identity=PIPE) + steady_jobs(n=10, billed_bytes=5 * G, billed=40, queries=90, identity=PERSON)
    rows = []
    if billing:
        for d in range(2, 6):
            rows += billing_rows(date(2026, 11, d), analysis_tib=15 * G / TIB, streaming_mib=20 if d == 3 else 0, cost_streaming=9.5, credit=9.5)
    base = dict(jobs=jobs, billing_rows_=rows, billing_meta={"first_day": date(2026, 11, 2), "last_day": date(2026, 11, 5), "last_export": "2026-11-06 00:00:00+00"})
    base.update(kw)
    return FakeRunner(**base)


def go(monkeypatch, capsys, fake, *argv):
    monkeypatch.setattr(main, "make_runner", lambda project, location: fake)
    rc = main.main(list(argv))
    out = capsys.readouterr()
    return rc, out.out, out.err


def baseline(daily_gib=50.0, n=10):
    return ua.build_baseline(usage(steady_jobs(n=n, billed_bytes=int(daily_gib * G), billed=100, queries=200), end=date(2026, 11, n)))


def rate(book):
    return book.get("analysis").list_unit_price


# ---------------------------------------------------------------- actual versus estimated: four distinct figures

def test_the_comparison_keeps_actual_billed_and_the_estimates_apart(monkeypatch, capsys):
    rc, out, _ = go(monkeypatch, capsys, runner(), *ARGS)
    assert rc == 0
    for heading in ("### A. Actual billed", "### B and C. Estimated query cost", "### D. Forecast (baseline scenario, first forecast month 2026-12, query free tier enabled)", "**How to read these figures**"):
        assert heading in out
    assert "| Gross (INR) | Credits (INR) | Net (INR) | Gross (USD) | Credits (USD) | Net (USD) |" in out
    assert "B. Estimated cost BEFORE free tier" in out and "C. Estimated cost AFTER free tier" in out and "not a billed amount" in out
    for sentence in ("compare it with **C**, not with **B**", "Net = gross + credits, so net is never comparable with a list-price estimate", "must not be compared with them as if it were the same period"):
        assert sentence in out


def test_gross_credits_and_net_are_shown_separately_for_queries_and_for_all_skus(monkeypatch, capsys):
    rc, out, _ = go(monkeypatch, capsys, runner(), *ARGS, "--format", "json")
    a = json.loads(out)["actual_vs_estimated"]
    q, al = a["actual"]["query_processing"], a["actual"]["all_bigquery"]
    assert q["gross"] == 0 and q["credits"] == 0 and q["net"] == 0                      # the export prices queries inside the free tier at zero
    assert al["gross"] == pytest.approx(9.5) and al["credits"] == pytest.approx(-9.5) and al["net"] == pytest.approx(0.0)       # a credit cancelled the streaming charge
    assert al["gross_usd"] == pytest.approx(9.5 / 95.0) and al["credits_usd"] == pytest.approx(-9.5 / 95.0) and al["net_usd"] == pytest.approx(0.0)
    assert a["actual"]["gross"] == al["gross"]                                           # the flat keys stay for existing readers
    assert q["usage_tib"] == pytest.approx(4 * 15 * G / TIB)


def test_b_is_the_list_price_of_the_bytes_and_c_is_after_the_allowance(monkeypatch, capsys, book):
    _, out, _ = go(monkeypatch, capsys, runner(), *ARGS, "--format", "json")
    e = json.loads(out)["actual_vs_estimated"]["estimate_usd"]
    assert e["query_cost_before_free_tier"] == pytest.approx(4 * 15 * G / TIB * rate(book)) and e["query_cost_after_free_tier"] == 0.0     # 60 GiB is inside the allowance
    assert "query_cost_list_price" not in e                                              # one name per figure


def test_figure_d_is_the_first_forecast_month_in_the_selected_mode(monkeypatch, capsys):
    for mode in ("enabled", "disabled"):
        _, out, _ = go(monkeypatch, capsys, runner(), *ARGS, "--free-tier", mode, "--format", "json")
        r = json.loads(out)
        ref, first = r["actual_vs_estimated"]["forecast_reference"], r["forecast"]["scenarios"][0]["months"][0]
        assert ref["free_tier_mode"] == mode and ref["month"] == first["month"] == "2026-12" and ref["total"] == first["total"] and ref["query_cost"] == first["query_cost"]
        assert (ref["free_tier_deduction"] == 0) == (mode == "disabled")


def test_incomplete_billing_data_gets_a_warning_and_missing_data_is_named(monkeypatch, capsys):
    _, out, _ = go(monkeypatch, capsys, runner(), *ARGS)
    assert "WARNING: the billing data is incomplete" in out and "Warning: the export has nothing after 2026-11-05" in out
    assert "Warning: the export starts on 2026-11-02" in out
    _, js, _ = go(monkeypatch, capsys, runner(), *ARGS, "--format", "json")
    assert json.loads(js)["actual_vs_estimated"]["incomplete"] is True
    _, none, _ = go(monkeypatch, capsys, runner(billing=False), *ARGS)
    assert "**WARNING: not available:** the billing export has no BigQuery rows" in none
    _, off, _ = go(monkeypatch, capsys, runner(), *ARGS, "--no-billing")
    assert "**WARNING: not available:** billing export not read (not requested)" in off


def test_the_allowance_resets_at_the_start_of_each_month_in_the_comparison(book):
    jobs = [job(date(2026, 10, 30), bb=600 * G, billed=6, jobs=6), job(date(2026, 10, 31), bb=600 * G, billed=6, jobs=6), job(date(2026, 11, 1), bb=600 * G, billed=6, jobs=6)]
    rows = sum((billing_rows(date(2026, m, d), analysis_tib=600 * G / TIB) for m, d in ((10, 30), (10, 31), (11, 1))), [])
    data = usage(jobs, date(2026, 10, 30), date(2026, 11, 1), first=date(2026, 10, 30), billing=ux.BillingData(rows, date(2026, 10, 30), date(2026, 11, 2), "2026-11-03 00:00:00+00"))
    e = fc.compare_actual(book, data)["estimate_usd"]
    assert e["query_cost_after_free_tier"] == pytest.approx((1200 * G / TIB - 1.0) * rate(book))       # October exceeds 1 TiB; November starts with a fresh allowance
    assert e["query_cost_before_free_tier"] == pytest.approx(1800 * G / TIB * rate(book))


def test_an_unrelated_month_does_not_use_the_allowance_of_the_compared_days(book):
    jobs = [job(date(2026, 10, 15), bb=900 * G, billed=9, jobs=9), job(date(2026, 11, 2), bb=200 * G, billed=2, jobs=2)]
    rows = billing_rows(date(2026, 11, 2), analysis_tib=200 * G / TIB)
    data = usage(jobs, date(2026, 10, 15), date(2026, 11, 2), first=date(2026, 10, 15), billing=ux.BillingData(rows, date(2026, 11, 1), date(2026, 11, 3), "2026-11-04 00:00:00+00"))
    assert fc.compare_actual(book, data)["estimate_usd"]["query_cost_after_free_tier"] == 0.0        # October's 900 GiB is a different month


# ---------------------------------------------------------------- forecast reports: completeness and consistency

def test_every_forecast_month_shows_the_required_figures_in_markdown_and_json(monkeypatch, capsys):
    _, md, _ = go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "baseline", "--free-tier", "disabled")
    assert "| Month | Days | Queries | Bytes billed | Storage | Query cost before free tier | Free-tier deduction | Query cost after free tier | Storage cost | Total |" in md
    assert "### Scenario: baseline (growth g = 0%; query free tier disabled)" in md and "Growth method: one-time step" in md
    _, js, _ = go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "baseline", "--free-tier", "disabled", "--format", "json")
    r = json.loads(js)
    m = r["forecast"]["scenarios"][0]["months"][0]
    for key in ("bytes_billed", "query_cost_before_free", "free_tier_deduction", "query_cost", "query_cost_after_free_tier", "storage_cost", "total", "free_tier_mode"):
        assert key in m
    assert m["query_cost_after_free_tier"] == m["query_cost"] and m["free_tier_mode"] == "disabled"
    h = r["historical"]
    assert h["requested_window"] and h["observed_window"] and h["sufficiency"]["label"] == "preliminary" and r["prices"]["retrieved_at"] and r["prices"]["source"]


def test_the_report_identifies_the_period_days_growth_method_and_pricing_source(monkeypatch, capsys):
    _, md, _ = go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "high", "--growth-mode", "compound")
    for needle in ("Window requested: 2026-11-01 to 2026-11-10", "10 calendar days", "Status: preliminary", "Growth method: compounding: month n's usage = the baseline x (1 + g)^n",
                   "retrieved 20", "Cloud Billing Catalog API v1 (public list prices)", "## Assumptions", "## Limitations"):
        assert needle in md
    assert "growth g = 50%" in md


def test_quarterly_and_annual_totals_sum_the_individual_months_in_the_json(monkeypatch, capsys):
    for mode in ("enabled", "disabled"):
        _, js, _ = go(monkeypatch, capsys, runner(jobs=steady_jobs(n=10, billed_bytes=50 * G, billed=100, queries=200, identity=PIPE)), *ARGS, "--free-tier", mode, "--growth-mode", "compound",
                      "--custom-growth", "10", "--format", "json")
        for s in json.loads(js)["forecast"]["scenarios"]:
            ms, year = s["months"], next(t for t in s["totals"] if t["months"] == 12)
            for key in ("query_cost_before_free", "free_tier_deduction", "query_cost", "storage_cost", "total"):
                assert year[key] == pytest.approx(sum(m[key] for m in ms)) and sum(q[key] for q in s["quarters"]) == pytest.approx(year[key])
                for t in s["totals"]:
                    assert t[key] == pytest.approx(sum(m[key] for m in ms[:t["months"]]))
            for m in ms:
                assert m["total"] == pytest.approx(m["query_cost"] + m["storage_cost"]) and m["query_cost"] == pytest.approx(m["query_cost_before_free"] - m["free_tier_deduction"])


def test_quarters_are_shown_as_a_table_with_the_same_columns(monkeypatch, capsys):
    _, md, _ = go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "baseline")
    assert "| Quarter (sum of its 3 months) | Query cost before free tier | Free-tier deduction | Query cost after free tier | Storage cost | Total |" in md
    assert "Q1 (2026-12 to 2027-02)" in md and "Q4 (2027-09 to 2027-11)" in md


def test_the_report_labels_storage_as_a_snapshot_active_logical_and_assumption_based(monkeypatch, capsys):
    _, md, _ = go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "baseline", "--storage-growth-gib-per-month", "2")
    assert "a snapshot, not a historical average" in md and "ASSUMED growth, priced as active logical storage" in md
    assert "ACTIVE LOGICAL storage" in md and "Long-term storage" in md and "not modelled" in md
    assert "CURRENT SNAPSHOT of table sizes at one moment" in md and "Any growth in the forecast is an assumption" in md


# ---------------------------------------------------------------- free tier: the edge cases

def test_disabled_total_is_the_enableds_pre_free_query_cost_plus_the_same_storage(book):
    base = baseline(20)
    on = fc.forecast_scenario(book, base, 80 * G, "s", 0.3, "compound", 12, start_month=date(2026, 12, 1), storage_growth_gib_per_month=3)
    off = fc.forecast_scenario(book, base, 80 * G, "s", 0.3, "compound", 12, start_month=date(2026, 12, 1), storage_growth_gib_per_month=3, query_free_tier=False)
    assert on.months[0].storage_cost > 0
    for a, b in zip(on.months, off.months):
        assert b.total == pytest.approx(a.query_cost_before_free + a.storage_cost) and b.storage_cost == a.storage_cost and b.free_tier_deduction == 0
    for key in ("total", "query_cost", "storage_cost"):
        assert off.totals[-1][key] == pytest.approx(sum(getattr(m, key) for m in off.months))


def test_an_allowance_already_used_up_leaves_nothing_to_deduct_when_enabled(book):
    m = fc.forecast_scenario(book, baseline(50), 0.0, "s", 0.0, start_month=date(2026, 12, 1), free_tib_already_used=1.5).months[0]
    assert m.free_tier_deduction == 0.0 and m.query_cost == pytest.approx(m.query_cost_before_free) == pytest.approx(m.bytes_billed / TIB * rate(book))


def test_a_baseline_without_billed_bytes_forecasts_zero_in_both_modes(book):
    empty = ua.build_baseline(usage([job(date(2026, 11, d), billed=0, bb=0) for d in range(1, 6)], end=date(2026, 11, 5)))
    for flag in (True, False):
        f = fc.forecast_scenario(book, empty, 0.0, "s", 0.5, months=3, start_month=date(2026, 12, 1), query_free_tier=flag)
        assert [m.total for m in f.months] == [0.0, 0.0, 0.0] and [m.free_tier_deduction for m in f.months] == [0.0, 0.0, 0.0]


def test_a_tiny_volume_is_billed_at_the_rate_when_disabled(book):
    tiny = ua.build_baseline(usage([job(date(2026, 11, d), billed=1, bb=2 ** 20, jobs=1) for d in range(1, 4)], end=date(2026, 11, 3)))
    m = fc.forecast_scenario(book, tiny, 0.0, "s", 0.0, months=1, start_month=date(2026, 12, 1), query_free_tier=False).months[0]
    assert m.bytes_billed == pytest.approx(31 * 2 ** 20) and m.query_cost == pytest.approx(31 * 2 ** 20 / TIB * rate(book)) and m.query_cost > 0


def test_a_leap_february_has_29_days_of_usage_in_both_modes(book):
    for flag in (True, False):
        f = fc.forecast_scenario(book, baseline(10), 0.0, "s", 0.0, months=3, start_month=date(2028, 1, 1), query_free_tier=flag)
        assert [m.days for m in f.months] == [31, 29, 31] and f.months[1].bytes_billed == pytest.approx(10 * G * 29)


# ---------------------------------------------------------------- the CLI rejects bad options clearly

@pytest.mark.parametrize("flags,message", [
    (["--days", "0"], "--days must be at least 1"), (["--end", "2026-13-45"], "--end must be YYYY-MM-DD"), (["--horizon", "0"], "--horizon must be at least 1"),
    (["--spike-factor", "0"], "--spike-factor must be greater than zero"), (["--spike-factor", "-1"], "--spike-factor must be greater than zero"),
    (["--preliminary-below", "90", "--representative-from", "10"], "--preliminary-below (90)"), (["--preliminary-below", "0"], "--preliminary-below (0)"),
    (["--on-demand-free-tib-used", "-1"], "--on-demand-free-tib-used must not be negative"), (["--storage-free-gib-used", "-2"], "--storage-free-gib-used must not be negative"),
    (["--storage-growth-gib-per-month", "-3"], "--storage-growth-gib-per-month must not be negative"), (["--pipeline-pattern", "("], "not a valid regular expression")])
def test_bad_forecast_options_exit_with_a_clear_message(monkeypatch, capsys, flags, message):
    rc, out, err = go(monkeypatch, capsys, runner(), *ARGS, *flags)
    assert rc == 2 and out == "" and message in err and "Traceback" not in err


# ---------------------------------------------------------------- manual estimation is unchanged

def test_manual_estimate_has_no_free_tier_switch_and_always_deducts_the_allowance(capsys):
    with pytest.raises(SystemExit):
        main.main(["estimate", "--queries-per-month", "10", "--query-size", "1", "--query-unit", "GiB", "--free-tier", "disabled"])
    capsys.readouterr()
    rc = main.main(["estimate", "--queries-per-month", "1000", "--query-size", "1", "--query-unit", "GiB", "--format", "json"])
    r = json.loads(capsys.readouterr().out)
    od = next(c for c in r["components"] if c["key"] == "on_demand")
    assert rc == 0 and od["monthly_cost"] == 0.0 and any("1.00 TiB per month" in x or "free tier 1.00 TiB" in x for x in od["calculation"])


def test_the_enabled_description_mentions_a_partly_used_allowance(monkeypatch, capsys):
    _, md, _ = go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "baseline", "--on-demand-free-tib-used", "0.25")
    assert "less the 0.25 TiB already used each month elsewhere on the billing account" in md
    _, plain, _ = go(monkeypatch, capsys, runner(), *ARGS, "--scenario", "baseline")
    assert "less the" not in plain
