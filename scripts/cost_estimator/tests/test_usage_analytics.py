from datetime import date

import pytest

import usage_analytics as ua
from usage_fixtures import GIB, LOADER, PERSON, PERSON2, PIPE, days, job, steady_jobs, usage
import usage_extract as ux

D1 = date(2026, 11, 1)


def test_daily_records_sum_every_identity_and_statement_type_of_a_day():
    jobs = [job(D1, PIPE, "SELECT", jobs=10, billed=4, bp=100, bb=40, slot=1000, dur=500, cache=1, failed=2), job(D1, LOADER, "MERGE", jobs=5, billed=1, bp=50, bb=10, slot=200, dur=100, cache=0, failed=1)]
    d = ua.daily_usage(jobs, D1, D1)[0]
    assert (d.queries, d.billed_queries, d.bytes_processed, d.bytes_billed, d.slot_ms, d.duration_ms, d.cached, d.failed) == (15, 5, 150, 50, 1200, 600, 1, 3)
    assert d.avg_billed_per_billed_query == 10 and d.avg_duration_ms == 40


def test_zero_activity_days_are_kept_in_the_series():
    ds = ua.daily_usage([job(D1), job(date(2026, 11, 4))], D1, date(2026, 11, 5))
    assert [x.queries for x in ds] == [10, 0, 0, 10, 0] and [x.active for x in ds] == [True, False, False, True, False]
    assert ds[1].avg_billed_per_billed_query == 0 and ds[1].avg_duration_ms == 0           # no division by zero


def test_calendar_and_active_day_averages_differ_by_the_idle_days():
    jobs = [job(d, bb=10 * GIB, billed=10, jobs=20) for d in (D1, date(2026, 11, 2))]            # 2 active days out of 5
    data = usage(jobs, D1, date(2026, 11, 5), first=D1)
    cal = ua.build_baseline(data, "all", "calendar").metrics["bytes_billed"]
    act = ua.build_baseline(data, "all", "active").metrics["bytes_billed"]
    assert cal.mean == pytest.approx(20 * GIB / 5) and act.mean == pytest.approx(10 * GIB)
    assert cal.mean_calendar == act.mean_calendar and cal.mean_active == act.mean_active == pytest.approx(10 * GIB)       # both are always reported
    assert cal.median == 0 and act.median == 10 * GIB                                                                  # median of the same day set


def test_days_before_the_history_began_are_not_idle_days():
    data = usage([job(date(2026, 11, 4), bb=GIB, billed=1)], D1, date(2026, 11, 6), first=date(2026, 11, 4))
    b = ua.build_baseline(data)
    assert b.start == date(2026, 11, 4) and b.observed_days == 3 and any("history starts on" in x for x in b.notes)
    assert b.metrics["bytes_billed"].mean == pytest.approx(GIB / 3)


def test_median_peak_and_p95_need_enough_observations():
    few = ua.build_baseline(usage(steady_jobs(n=10), end=date(2026, 11, 10)))
    assert few.metrics["bytes_billed"].p95 is None and few.metrics["bytes_billed"].peak == 10 * GIB          # 10 days: P95 would just be the maximum
    jobs = [job(d, bb=(i + 1) * GIB, billed=1) for i, d in enumerate(days(D1, 20))]
    many = ua.build_baseline(usage(jobs, D1, date(2026, 11, 20), first=D1), min_observations=20).metrics["bytes_billed"]
    assert many.p95 == pytest.approx(19.05 * GIB) and many.median == pytest.approx(10.5 * GIB) and many.peak == 20 * GIB
    assert ua.percentile([1, 2, 3, 4], 0.5) == 2.5 and ua.median([3, 1, 2]) == 2 and ua.median([]) == 0 and ua.percentile([], 0.9) == 0


def _with_spike():
    jobs = steady_jobs(n=9, billed_bytes=10 * GIB) + [job(date(2026, 11, 10), bb=100 * GIB, billed=100, jobs=200)]
    return usage(jobs, D1, date(2026, 11, 10), first=D1)


def test_a_day_above_three_times_the_active_day_median_is_a_spike_and_stays_in_by_default():
    b = ua.build_baseline(_with_spike())
    assert [s.day for s in b.spikes] == [date(2026, 11, 10)] and b.spikes[0].times_median == 10.0 and not b.spikes[0].excluded
    assert b.days_used == 10 and b.metrics["bytes_billed"].mean == pytest.approx(19 * GIB)             # nothing is removed silently
    assert any("still IN the baseline" in x for x in b.notes)


def test_excluding_spikes_removes_them_from_the_sum_and_the_day_count_but_still_lists_them():
    b = ua.build_baseline(_with_spike(), exclude_spikes=True)
    assert b.days_used == 9 and b.observed_days == 10 and b.metrics["bytes_billed"].mean == pytest.approx(10 * GIB)
    assert b.spikes[0].excluded and any("excluded from the baseline" in x for x in b.notes)
    assert b.totals["bytes_billed"] == 190 * GIB                                                       # window totals stay complete


def test_the_spike_factor_is_configurable_and_idle_days_do_not_inflate_the_reference():
    assert ua.build_baseline(_with_spike(), spike_factor=20).spikes == []
    idle_heavy = usage([job(d, bb=GIB, billed=1) for d in days(D1, 2)], D1, date(2026, 11, 10), first=D1)       # 8 idle days would make the median 0
    assert ua.build_baseline(idle_heavy).spikes == []


def test_service_account_filtering_builds_the_pipeline_profile_and_masks_people():
    jobs = [job(D1, PIPE, bb=10 * GIB, billed=10, jobs=20), job(D1, LOADER, bb=GIB, billed=1, jobs=2), job(D1, PERSON, bb=50 * GIB, billed=40, jobs=90), job(D1, PERSON2, bb=GIB, billed=1, jobs=1)]
    data = usage(jobs, D1, D1, first=D1)
    allp, pipe = ua.build_baseline(data, "all"), ua.build_baseline(data, "pipeline")
    assert allp.totals["bytes_billed"] == 62 * GIB and pipe.totals["bytes_billed"] == 11 * GIB and pipe.totals["queries"] == 22
    assert {i[1] for i in pipe.identities} == {"pipeline"} and {i[0] for i in pipe.identities} == {"sa-dwh-writer-dev", "sa-crm-loader"}
    names = {i[0] for i in allp.identities}
    assert names == {"sa-dwh-writer-dev", "sa-crm-loader", "human user 1", "human user 2"}
    assert not any("@" in x or "example.com" in x for x in names)                                      # no email address is ever shown


def test_the_pipeline_pattern_is_configurable():
    data = usage([job(D1, PIPE, bb=GIB, billed=1), job(D1, LOADER, bb=GIB, billed=1)], D1, D1, first=D1)
    only_loader = ua.build_baseline(data, "pipeline", pattern=r"^sa-crm-loader@")
    assert only_loader.totals["bytes_billed"] == GIB and ua.classify(PIPE) == "pipeline" and ua.classify(PERSON) == "human"


def test_statement_types_are_summarised():
    data = usage([job(D1, st="SELECT", jobs=5, bb=2 * GIB), job(D1, st="MERGE", jobs=2, bb=GIB)], D1, D1, first=D1)
    assert ua.build_baseline(data).statement_types == [("SELECT", 5, 2 * GIB), ("MERGE", 2, GIB)]


def test_bad_options_are_rejected():
    with pytest.raises(ValueError):
        ua.build_baseline(usage([job(D1)], D1, D1), denominator="weekly")
    with pytest.raises(ValueError):
        ua.daily_usage([], D1, D1, source="humans")


def test_data_sufficiency_labels_and_thresholds():
    assert [ua.sufficiency(n)[0] for n in (1, 29, 30, 89, 90, 400)] == ["preliminary", "preliminary", "limited", "limited", "more_representative", "more_representative"]
    assert "Preliminary" in ua.sufficiency(12)[1] and "12" in ua.sufficiency(12)[1]
    assert ua.sufficiency(12, preliminary_below=10, representative_from=20)[0] == "limited"           # configurable
    assert "not a guarantee" in ua.sufficiency(120)[1]


def test_slot_summary_is_context_only():
    s = ua.slot_summary([ux.SlotDay(D1, 3_600_000, 12.0), ux.SlotDay(date(2026, 11, 2), 7_200_000, 40.0)], D1, date(2026, 11, 4))
    assert s["total_slot_hours"] == 3.0 and s["peak_slots"] == 40.0 and s["calendar_days"] == 4 and s["days_with_slot_usage"] == 2
    assert not any("cost" in k or "price" in k for k in s) and ua.slot_summary(None, D1, D1) is None
