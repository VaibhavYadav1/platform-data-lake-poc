import json
from datetime import date

import pytest

import cost_calculator as cc
import forecast as fc
import usage_analytics as ua
from config import HOURS_PER_MONTH, TIB
from usage_fixtures import GIB as G, billing_rows, job, steady_jobs, usage
from usage_inputs import QueryInput
import usage_extract as ux

START = date(2026, 12, 1)


def baseline(daily_gib=10.0, billed=100, queries=200, n=10):
    return ua.build_baseline(usage(steady_jobs(n=n, billed_bytes=int(daily_gib * G), billed=billed, queries=queries), end=date(2026, 11, n)))


def run(book, base, growth=0.0, mode="step", months=12, storage=0.0, **kw):
    return fc.forecast_scenario(book, base, storage, "s", growth, mode, months, start_month=START, **kw)


def rate(book):
    return book.get("analysis").list_unit_price


# ---------------------------------------------------------------- calendar and growth

def test_forecast_months_start_next_month_and_know_their_day_counts():
    assert fc.next_month_start(date(2026, 11, 30)) == date(2026, 12, 1) and fc.next_month_start(date(2026, 12, 31)) == date(2027, 1, 1)
    ms = fc.month_starts(date(2027, 11, 1), 4)
    assert ms == [date(2027, 11, 1), date(2027, 12, 1), date(2028, 1, 1), date(2028, 2, 1)]
    assert [fc.days_in(m) for m in fc.month_starts(date(2026, 12, 1), 3)] == [31, 31, 28] and fc.days_in(date(2028, 2, 1)) == 29       # leap year


def test_growth_step_is_a_one_time_uplift_and_compound_is_a_monthly_rate():
    assert [fc.growth_factor(0.2, i, "step") for i in (1, 2, 3)] == [1.2, 1.2, 1.2]
    assert [round(fc.growth_factor(0.2, i, "compound"), 6) for i in (1, 2, 3)] == [1.2, 1.44, 1.728]
    with pytest.raises(fc.ForecastError):
        fc.growth_factor(0.2, 1, "linear")


def test_each_month_uses_its_own_day_count_and_the_daily_baseline(book):
    f = run(book, baseline(daily_gib=10, billed=100, queries=200))
    dec, feb = f.months[0], f.months[2]
    assert (dec.days, feb.days) == (31, 28)
    assert dec.bytes_billed == pytest.approx(10 * G * 31) and feb.bytes_billed == pytest.approx(10 * G * 28)
    assert dec.queries == 200 * 31 and dec.billed_queries == 100 * 31
    assert [m.month for m in f.months[:3]] == ["2026-12", "2027-01", "2027-02"]


def test_growth_scenarios_scale_usage_in_step_and_compound_mode(book):
    base = baseline()
    step = run(book, base, 0.5, "step")
    comp = run(book, base, 0.5, "compound")
    assert [m.growth_factor for m in step.months[:3]] == [1.5, 1.5, 1.5]
    assert [round(m.growth_factor, 4) for m in comp.months[:3]] == [1.5, 2.25, 3.375]
    assert step.months[0].bytes_billed == pytest.approx(1.5 * 10 * G * 31) and comp.months[1].bytes_billed == pytest.approx(2.25 * 10 * G * 31)


# ---------------------------------------------------------------- totals are sums of months

def test_quarter_and_year_totals_are_the_sum_of_the_monthly_estimates_not_a_multiple(book):
    f = run(book, baseline(daily_gib=60))                                   # 60 GiB a day: some months pass the 1 TiB free tier, short months may not
    months = [m.query_cost_before_free for m in f.months]
    by = {t["months"]: t for t in f.totals}
    assert by[1]["query_cost_before_free"] == pytest.approx(months[0]) and by[3]["query_cost_before_free"] == pytest.approx(sum(months[:3]))
    assert by[6]["query_cost_before_free"] == pytest.approx(sum(months[:6])) and by[12]["query_cost_before_free"] == pytest.approx(sum(months))
    assert by[3]["query_cost_before_free"] != pytest.approx(3 * months[0]) and by[12]["query_cost_before_free"] != pytest.approx(12 * months[0])       # 31, 31 and 28 days differ
    assert by[12]["total"] == pytest.approx(sum(m.total for m in f.months)) and by[12]["free_tier_deduction"] == pytest.approx(sum(m.free_tier_deduction for m in f.months))
    assert len(f.quarters) == 4 and f.quarters[0]["months"] == ["2026-12", "2027-01", "2027-02"]
    assert sum(q["total"] for q in f.quarters) == pytest.approx(by[12]["total"])


def test_a_short_horizon_only_reports_the_horizons_it_covers(book):
    f = run(book, baseline(), months=4)
    assert [t["months"] for t in f.totals] == [1, 3] and len(f.quarters) == 1
    with pytest.raises(fc.ForecastError):
        run(book, baseline(), months=0)


# ---------------------------------------------------------------- free tier, once per forecast month

def test_the_query_free_tier_is_applied_separately_to_every_forecast_month(book):
    f = run(book, baseline(daily_gib=50))                                   # Dec: 1,550 GiB (1.51 TiB); Feb: 1,400 GiB (1.37 TiB)
    r = rate(book)
    for m in f.months:
        assert m.query_cost == pytest.approx(max(0.0, m.bytes_billed / TIB - 1.0) * r)       # each month gets its own 1 TiB
    dec, feb = f.months[0], f.months[2]
    assert dec.query_cost == pytest.approx((1550 * G / TIB - 1) * r) and feb.query_cost == pytest.approx((1400 * G / TIB - 1) * r) and feb.query_cost > 0
    once = (sum(m.bytes_billed for m in f.months) / TIB - 1) * r                    # ONE allowance for the whole year
    assert sum(m.query_cost for m in f.months) == pytest.approx(once - 11 * r)     # every month is over 1 TiB, so twelve separate allowances remove 11 more TiB of charge than one allowance would


def test_a_month_inside_the_free_tier_costs_nothing_but_shows_its_list_price(book):
    m = run(book, baseline(daily_gib=10)).months[0]                          # 310 GiB: well under 1 TiB
    assert m.query_cost == 0.0 and m.total == 0.0 and m.query_cost_before_free == pytest.approx(310 * G / TIB * rate(book))
    assert m.free_tier_deduction == pytest.approx(m.query_cost_before_free)                     # the whole month was deducted


def test_free_tier_already_used_elsewhere_on_the_account_is_respected(book):
    m = run(book, baseline(daily_gib=50), free_tib_already_used=1.0).months[0]
    assert m.query_cost == pytest.approx(1550 * G / TIB * rate(book))        # the whole month is billable


def test_measured_bytes_are_priced_exactly_without_average_rounding(book):
    exact = 3 * 10 * 2 ** 20 + 123456                                        # a total that is not a whole number of MiB per query
    q = QueryInput(3, exact / 3, "x", "y", 1, False, 0.0, monthly_billed_bytes=float(exact))
    c = cc.estimate_on_demand(book, q)
    assert c.consumption[-1][1] == "%s TiB" % cc.n(exact / TIB, 6)
    default = cc.estimate_on_demand(book, QueryInput(3, exact / 3, "x", "y"))
    assert default.monthly_cost == 0 and c.monthly_cost == 0                  # both inside the free tier; the next test uses a large volume
    big = QueryInput(4, 1.0, "x", "y", 1, False, 0.0, monthly_billed_bytes=2.5 * TIB)
    assert cc.estimate_on_demand(book, big).monthly_cost == pytest.approx(1.5 * rate(book))


# ---------------------------------------------------------------- storage

def test_storage_starts_from_the_current_snapshot_and_is_priced_at_the_catalog_unit(book):
    sp = book.get("storage_active_logical")
    f = run(book, baseline(), storage=100 * G)
    month_factor = HOURS_PER_MONTH * 3600 * G / sp.base_unit_factor
    assert f.months[0].storage_bytes == 100 * G and f.months[0].storage_cost == pytest.approx((100 * month_factor - 10) * sp.list_unit_price)


def test_storage_growth_is_an_assumption_applied_at_mid_month_and_scaled_by_the_scenario(book):
    flat = run(book, baseline(), storage=40 * G)
    linear = run(book, baseline(), storage=40 * G, storage_growth_gib_per_month=10)
    assert [m.storage_bytes for m in flat.months[:2]] == [40 * G, 40 * G]
    assert linear.months[0].storage_bytes == pytest.approx(45 * G) and linear.months[1].storage_bytes == pytest.approx(55 * G)    # 40 + 10 x (n - 0.5)
    scaled = run(book, baseline(), 0.2, "step", storage=40 * G, storage_growth_gib_per_month=10)
    assert scaled.months[0].storage_bytes == pytest.approx(40 * G * 1.2 + 5 * G)
    assert linear.months[11].storage_cost > linear.months[0].storage_cost
    with pytest.raises(fc.ForecastError):
        run(book, baseline(), storage_growth_gib_per_month=-1)


def test_no_storage_snapshot_means_no_storage_cost_rather_than_an_invented_one(book):
    m = run(book, baseline(), storage=0.0).months[0]
    assert m.storage_bytes == 0 and m.storage_cost == 0


def test_no_reservation_or_bi_engine_cost_is_part_of_a_forecast(book):
    m = run(book, baseline()).months[0]
    assert not any(k in m.__dict__ for k in ("enterprise", "bi_engine", "slot_cost", "reservation_cost"))


# ---------------------------------------------------------------- scenarios

def test_default_scenarios_are_baseline_moderate_and_high_and_are_configurable(tmp_path):
    assert fc.build_scenarios() == {"baseline": 0.0, "moderate": 0.2, "high": 0.5}
    assert fc.build_scenarios(["high"]) == {"high": 0.5}
    assert fc.build_scenarios(None, custom_pct=35) == {"baseline": 0.0, "moderate": 0.2, "high": 0.5, "custom": 0.35}
    assert fc.build_scenarios(["custom"], custom_pct=-10) == {"custom": -0.1}
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"flat": 0, "double": 100}))
    assert fc.build_scenarios(None, None, str(p)) == {"flat": 0.0, "double": 1.0}


def test_bad_scenarios_are_rejected(tmp_path):
    with pytest.raises(fc.ForecastError, match="unknown scenario"):
        fc.build_scenarios(["huge"])
    with pytest.raises(fc.ForecastError, match="custom"):
        fc.build_scenarios(["custom"])
    with pytest.raises(fc.ForecastError, match="negative"):
        fc.build_scenarios(None, custom_pct=-100)
    bad = tmp_path / "b.json"
    bad.write_text(json.dumps({"x": "lots"}))
    with pytest.raises(fc.ForecastError):
        fc.build_scenarios(None, None, str(bad))
    with pytest.raises(fc.ForecastError, match="cannot read"):
        fc.build_scenarios(None, None, str(tmp_path / "missing.json"))


# ---------------------------------------------------------------- actual against estimated

def _billing_usage(rows, first, last, last_export, jobs=None):
    billing = ux.BillingData(rows, first, last, last_export)
    jobs = jobs or [job(date(2026, 11, d), bb=10 * G, billed=10, jobs=20) for d in range(1, 6)]
    return usage(jobs, date(2026, 11, 1), date(2026, 11, 5), first=date(2026, 11, 1), billing=billing)


def test_only_days_with_both_usage_and_billing_are_compared_and_the_gaps_are_reported(book):
    rows = billing_rows(date(2026, 11, 2), analysis_tib=10 * G / TIB) + billing_rows(date(2026, 11, 3), analysis_tib=10 * G / TIB, streaming_mib=20, cost_streaming=9.5, credit=9.5)
    data = _billing_usage(rows, date(2026, 11, 2), date(2026, 11, 4), "2026-11-04 03:00:00+00")          # the export's last day (4 Nov) is partial
    a = fc.compare_actual(book, data)
    assert a["available"] and a["matched_days"] == ["2026-11-02", "2026-11-03"] and a["missing_days"] == []
    assert a["actual"]["gross"] == pytest.approx(9.5) and a["actual"]["credits"] == pytest.approx(-9.5) and a["actual"]["net"] == pytest.approx(0.0)
    assert a["actual"]["gross_usd"] == pytest.approx(9.5 / 95.0)
    assert a["estimate_usd"]["query_cost_before_free_tier"] == pytest.approx(20 * G / TIB * rate(book)) and a["estimate_usd"]["query_cost_after_free_tier"] == 0.0
    assert a["usage"]["difference_pct"] == pytest.approx(0.0)
    text = " | ".join(a["notes"])
    assert "export starts on 2026-11-02" in text and "nothing after 2026-11-03" in text and "partial" in text


def test_a_day_with_billed_queries_but_no_billing_row_is_left_out_and_named(book):
    rows = billing_rows(date(2026, 11, 2), analysis_tib=10 * G / TIB)
    a = fc.compare_actual(book, _billing_usage(rows, date(2026, 11, 2), date(2026, 11, 4), "2026-11-05 03:00:00+00"))
    assert a["matched_days"] == ["2026-11-02"] and a["missing_days"] == ["2026-11-03", "2026-11-04"]
    assert any("no BigQuery row" in x and "2026-11-03" in x for x in a["notes"])


def test_the_export_starting_late_is_reported(book):
    rows = billing_rows(date(2026, 11, 3), analysis_tib=10 * G / TIB)
    a = fc.compare_actual(book, _billing_usage(rows, date(2026, 11, 3), date(2026, 11, 5), "2026-11-06 00:00:00+00"))
    assert any("export starts on 2026-11-03" in x for x in a["notes"])


def test_missing_or_empty_billing_data_is_reported_not_invented(book):
    none = fc.compare_actual(book, usage([job(date(2026, 11, 2))], limitations=["billing export unavailable: Forbidden"]))
    assert none["available"] is False and "billing export" in none["reason"]
    empty = fc.compare_actual(book, usage([job(date(2026, 11, 2))], billing=ux.BillingData([], None, None, None)))
    assert empty["available"] is False and "no BigQuery rows" in empty["reason"]
    disjoint = fc.compare_actual(book, _billing_usage(billing_rows(date(2026, 11, 2)), date(2026, 11, 2), date(2026, 11, 2), "2026-11-02 05:00:00+00"))
    assert disjoint["available"] is False and "no day has both" in disjoint["reason"]


def test_the_free_tier_is_applied_per_calendar_month_when_comparing(book):
    jobs = [job(date(2026, 10, 31), bb=800 * G, billed=1, jobs=1), job(date(2026, 11, 1), bb=800 * G, billed=1, jobs=1)]
    rows = billing_rows(date(2026, 10, 31), analysis_tib=800 * G / TIB) + billing_rows(date(2026, 11, 1), analysis_tib=800 * G / TIB)
    data = usage(jobs, date(2026, 10, 31), date(2026, 11, 1), first=date(2026, 10, 31), billing=ux.BillingData(rows, date(2026, 10, 31), date(2026, 11, 2), "2026-11-03 00:00:00+00"))
    a = fc.compare_actual(book, data)
    assert a["estimate_usd"]["query_cost_after_free_tier"] == 0.0           # 800 GiB in each month: each is under its own 1 TiB, although the two together are over


# ---------------------------------------------------------------- free-tier mode: enabled (default) or disabled (assumed exhausted)

def _both(book, daily_gib, **kw):
    base = baseline(daily_gib=daily_gib)
    return run(book, base, **kw), run(book, base, query_free_tier=False, **kw)


@pytest.mark.parametrize("daily_gib", [10, 50, 200])
def test_with_the_free_tier_disabled_every_byte_is_billed_at_the_list_rate(book, daily_gib):
    _, off = _both(book, daily_gib)
    assert off.query_free_tier is False
    for m in off.months:
        assert m.query_cost == m.query_cost_before_free == pytest.approx(m.bytes_billed / TIB * rate(book))        # nothing is subtracted
        assert m.free_tier_deduction == 0.0 and m.total == pytest.approx(m.query_cost + m.storage_cost)
    assert all(t["free_tier_deduction"] == 0.0 and t["query_cost"] == pytest.approx(t["query_cost_before_free"]) for t in off.totals + off.quarters)


@pytest.mark.parametrize("daily_gib", [10, 50, 200])
def test_disabled_costs_equal_the_enabled_runs_pre_free_tier_costs(book, daily_gib):
    on, off = _both(book, daily_gib)
    for a, b in zip(on.months, off.months):
        assert b.query_cost == pytest.approx(a.query_cost_before_free) and b.query_cost_before_free == pytest.approx(a.query_cost_before_free)
        assert b.bytes_billed == a.bytes_billed and b.storage_cost == a.storage_cost


def test_enabled_mode_keeps_its_behaviour_and_reports_the_deduction(book):
    on, _ = _both(book, 50)
    assert on.query_free_tier is True
    for m in on.months:
        tib = m.bytes_billed / TIB
        assert m.query_cost == pytest.approx(max(0.0, tib - 1.0) * rate(book))                                       # the previous behaviour, unchanged
        assert m.free_tier_deduction == pytest.approx(min(tib, 1.0) * rate(book))
        assert m.query_cost_before_free - m.free_tier_deduction == pytest.approx(m.query_cost)


def test_the_allowance_is_applied_independently_per_month_only_when_enabled(book):
    on, off = _both(book, 50)                                                  # every month is over 1 TiB, so each month uses its whole allowance
    assert [round(m.free_tier_deduction / rate(book), 6) for m in on.months] == [1.0] * 12                  # one allowance per month, twelve in all
    assert on.totals[-1]["free_tier_deduction"] == pytest.approx(12 * rate(book)) and off.totals[-1]["free_tier_deduction"] == 0.0
    assert on.totals[-1]["query_cost"] == pytest.approx(off.totals[-1]["query_cost"] - 12 * rate(book))
    q1_on, q1_off = on.quarters[0], off.quarters[0]
    assert q1_on["query_cost"] == pytest.approx(sum(m.query_cost for m in on.months[:3])) and q1_off["query_cost"] == pytest.approx(sum(m.query_cost for m in off.months[:3]))


def test_previously_used_allowance_is_ignored_when_the_free_tier_is_disabled(book):
    base = baseline(daily_gib=50)
    plain = run(book, base, query_free_tier=False)
    with_used = run(book, base, query_free_tier=False, free_tib_already_used=0.7)
    assert [m.query_cost for m in with_used.months] == [m.query_cost for m in plain.months]
    assert run(book, base, free_tib_already_used=0.7).months[0].query_cost > run(book, base).months[0].query_cost       # enabled mode still honours it


def test_storage_pricing_and_its_free_tier_are_the_same_in_both_modes(book):
    on, off = _both(book, 10, storage=100 * G, storage_growth_gib_per_month=5)
    assert [m.storage_cost for m in on.months] == [m.storage_cost for m in off.months] and on.months[0].storage_cost > 0
    small_on, small_off = _both(book, 10, storage=5 * G)
    assert small_on.months[0].storage_cost == small_off.months[0].storage_cost == 0.0                    # 5 GiB is still inside the 10 GiB storage allowance


def test_the_calculator_switch_is_explicit_and_defaults_to_the_existing_behaviour(book):
    big = dict(queries_per_month=4, avg_bytes_per_query=1.0, avg_text="x", basis_text="y", tables_per_query=1, days_defaulted=False, free_tib_already_used=0.4, monthly_billed_bytes=2.5 * TIB)
    default = cc.estimate_on_demand(book, QueryInput(**big))
    off = cc.estimate_on_demand(book, QueryInput(**big, apply_free_tier=False))
    assert QueryInput(**big).apply_free_tier is True
    assert default.monthly_cost == pytest.approx((2.5 - 0.6) * rate(book)) and default.gross_cost == pytest.approx(2.5 * rate(book))      # 0.6 TiB of the allowance was left
    assert default.free_tier_deduction == pytest.approx(0.6 * rate(book))
    assert off.monthly_cost == off.gross_cost == pytest.approx(2.5 * rate(book)) and off.free_tier_deduction == 0.0
    assert any("DISABLED" in x for x in off.calculation) and not any("DISABLED" in x for x in default.calculation)


def test_manual_estimation_never_turns_the_free_tier_off(book):
    from usage_inputs import parse_inputs
    raw = {"queries": {"per_month": 1000, "avg_data_per_query": 2, "unit": "GiB"}}
    assert parse_inputs(raw).queries.apply_free_tier is True
    c = next(x for x in cc.estimate_future(book, parse_inputs(raw)).components if x.key == "on_demand")
    assert c.free_tier_deduction == pytest.approx(min(c.gross_cost, rate(book)))                       # the 1 TiB allowance is still deducted


# ---------------------------------------------------------------- review: the monthly allowance is consumed by EVERY day of the month, compared or not

def test_the_free_tier_used_by_days_without_billing_rows_counts_against_the_allowance(book):
    # 1 Nov: 900 GiB billed but no billing row (a gap in the export). 2 Nov: 200 GiB with a row. The month is 1,100 GiB = 1.07 TiB, over the 1 TiB allowance.
    jobs = [job(date(2026, 11, 1), bb=900 * G, billed=9, jobs=9), job(date(2026, 11, 2), bb=200 * G, billed=2, jobs=2)]
    rows = billing_rows(date(2026, 11, 2), analysis_tib=200 * G / TIB)
    data = usage(jobs, date(2026, 11, 1), date(2026, 11, 2), first=date(2026, 11, 1), billing=ux.BillingData(rows, date(2026, 11, 1), date(2026, 11, 3), "2026-11-04 00:00:00+00"))
    a = fc.compare_actual(book, data)
    assert a["matched_days"] == ["2026-11-02"] and a["missing_days"] == ["2026-11-01"]
    left = 1.0 - 900 * G / TIB                                              # the allowance 1 Nov left over
    assert a["estimate_usd"]["query_cost_after_free_tier"] == pytest.approx((200 * G / TIB - left) * rate(book))
    assert a["estimate_usd"]["query_cost_before_free_tier"] == pytest.approx(200 * G / TIB * rate(book))
