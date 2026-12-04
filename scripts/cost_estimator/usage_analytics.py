"""From extracted jobs to daily usage records and baseline metrics. Pure functions: no GCP calls, no prices.

Method
  * One DayUsage per CALENDAR day from the first observed day to the end of the window, zero-activity days included. The first observed day is the
    later of the window start and the first day the project ran a query, so days before the history began are not counted as idle days.
  * Baseline per metric: mean (calendar days by default, or active days), median, peak and P95 of the same day set. A day is active when at least one
    query job ran. P95 is only given with at least MIN_OBSERVATIONS_FOR_PERCENTILE observations; with fewer it is None, because with a handful of
    days P95 is just the maximum.
  * Spike days: bytes billed above SPIKE_FACTOR times the MEDIAN OF ACTIVE DAYS (the median over calendar days is dragged to zero by idle days and
    would flag normal days). Spikes are always listed. They leave the baseline only when the caller asks (exclude_spikes), and then they leave both
    the sum and the day count.
  * Two profiles: "all" (every identity) and "pipeline" (identities matching PIPELINE_PATTERN, by default every service account). Human users are
    masked in output ("human user 1"), service accounts are shown by account name only.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

PIPELINE_PATTERN = r"\.gserviceaccount\.com$"
SPIKE_FACTOR = 3.0
MIN_OBSERVATIONS_FOR_PERCENTILE = 20
PRELIMINARY_BELOW_DAYS = 30            # fewer observed days than this: preliminary
REPRESENTATIVE_FROM_DAYS = 90          # this many or more: more representative (still not a guarantee)
METRICS = ("queries", "billed_queries", "bytes_processed", "bytes_billed", "slot_ms", "duration_ms", "failed", "cached")


@dataclass
class DayUsage:
    day: date
    queries: int = 0                # query jobs of any statement type, script parents excluded
    billed_queries: int = 0         # those that billed bytes: the on-demand cost is driven by these
    bytes_processed: int = 0
    bytes_billed: int = 0
    slot_ms: int = 0
    duration_ms: int = 0
    failed: int = 0
    cached: int = 0

    @property
    def active(self) -> bool:
        return self.queries > 0

    @property
    def avg_billed_per_billed_query(self) -> float:
        return self.bytes_billed / self.billed_queries if self.billed_queries else 0.0

    @property
    def avg_duration_ms(self) -> float:
        return self.duration_ms / self.queries if self.queries else 0.0


@dataclass
class Metric:
    mean: float                     # per the chosen denominator
    mean_calendar: float
    mean_active: float
    median: float
    peak: float
    p95: float | None


@dataclass
class SpikeDay:
    day: date
    bytes_billed: int
    times_median: float
    excluded: bool


@dataclass
class Baseline:
    profile: str                    # "all" or "pipeline"
    denominator: str                # "calendar" or "active"
    start: date
    end: date
    observed_days: int              # calendar days observed (the denominator in calendar mode)
    active_days: int
    days_used: int                  # days that went into the statistics (after any spike exclusion)
    metrics: dict
    spikes: list
    spike_factor: float
    spike_reference_bytes: float    # the active-day median that spikes are measured against
    exclude_spikes: bool
    totals: dict
    statement_types: list           # [(statement_type, jobs, bytes_billed)]
    identities: list                # [(display name, class, jobs, bytes_billed)] included in this profile
    daily: list = field(default_factory=list)
    notes: list = field(default_factory=list)


# ---------------------------------------------------------------- identities

def classify(identity: str, pattern: str = PIPELINE_PATTERN) -> str:
    return "pipeline" if re.search(pattern, identity or "") else "human"


def display_names(identities: list, pattern: str = PIPELINE_PATTERN) -> dict:
    """identity -> name safe to print: service accounts by account name, people as 'human user N' (never an email address)."""
    out, n = {}, 0
    for ident in sorted(identities):
        if classify(ident, pattern) == "pipeline":
            out[ident] = ident.split("@")[0]
        else:
            n += 1
            out[ident] = "human user %d" % n
    return out


# ---------------------------------------------------------------- daily records

def calendar_days(start: date, end: date) -> list:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def observed_start(start: date, first_job_day: date | None) -> date:
    return max(start, first_job_day) if first_job_day else start


def daily_usage(jobs: list, start: date, end: date, source: str = "all", pattern: str = PIPELINE_PATTERN) -> list:
    """One DayUsage per calendar day in [start, end], zero days included. source: "all" or "pipeline"."""
    if source not in ("all", "pipeline"):
        raise ValueError("source must be 'all' or 'pipeline', got %r" % (source,))
    days = {d: DayUsage(d) for d in calendar_days(start, end)}
    for j in jobs:
        if j.day not in days or (source == "pipeline" and classify(j.identity, pattern) != "pipeline"):
            continue
        u = days[j.day]
        u.queries += j.jobs
        u.billed_queries += j.billed_jobs
        u.bytes_processed += j.bytes_processed
        u.bytes_billed += j.bytes_billed
        u.slot_ms += j.slot_ms
        u.duration_ms += j.duration_ms
        u.failed += j.failed
        u.cached += j.cache_hits
    return [days[d] for d in sorted(days)]


# ---------------------------------------------------------------- statistics

def median(values: list) -> float:
    v = sorted(values)
    if not v:
        return 0.0
    m = len(v) // 2
    return float(v[m]) if len(v) % 2 else (v[m - 1] + v[m]) / 2.0


def percentile(values: list, q: float) -> float:
    """Linear interpolation between closest ranks (the same as numpy's default)."""
    v = sorted(values)
    if not v:
        return 0.0
    pos = (len(v) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def _metric(daily: list, attr: str, denominator: str, min_obs: int) -> Metric:
    vals = [float(getattr(d, attr)) for d in daily]
    active_vals = [float(getattr(d, attr)) for d in daily if d.active]
    total = sum(vals)
    mean_cal = total / len(vals) if vals else 0.0
    mean_act = total / len(active_vals) if active_vals else 0.0
    chosen = vals if denominator == "calendar" else active_vals
    return Metric(mean_cal if denominator == "calendar" else mean_act, mean_cal, mean_act, median(chosen), max(chosen) if chosen else 0.0,
                  percentile(chosen, 0.95) if len(chosen) >= min_obs else None)


def detect_spikes(daily: list, factor: float = SPIKE_FACTOR) -> tuple:
    """-> (spike days as (DayUsage, times the median), reference). Reference = median bytes billed of the active days."""
    ref = median([float(d.bytes_billed) for d in daily if d.active])
    if ref <= 0:
        return [], ref
    return [(d, d.bytes_billed / ref) for d in daily if d.bytes_billed > factor * ref], ref


def build_baseline(data, source: str = "all", denominator: str = "calendar", exclude_spikes: bool = False, spike_factor: float = SPIKE_FACTOR,
                   pattern: str = PIPELINE_PATTERN, min_observations: int = MIN_OBSERVATIONS_FOR_PERCENTILE) -> Baseline:
    """data: usage_extract.UsageData. Raises ValueError for a bad option."""
    if denominator not in ("calendar", "active"):
        raise ValueError("denominator must be 'calendar' or 'active', got %r" % (denominator,))
    start = observed_start(data.start, data.first_job_day)
    all_days = daily_usage(data.jobs, start, data.end, source, pattern)
    spikes, ref = detect_spikes(all_days, spike_factor)
    spike_days = {d.day for d, _ in spikes}
    used = [d for d in all_days if not (exclude_spikes and d.day in spike_days)]
    notes = []
    if start > data.start:
        notes.append("history starts on %s: the %d earlier day(s) of the window are not counted as idle" % (start, (start - data.start).days))
    if spikes:
        notes.append("%d spike day(s) above %.1f x the active-day median (%s)%s" % (
            len(spikes), spike_factor, ", ".join(str(d.day) for d, _ in spikes), ": excluded from the baseline" if exclude_spikes else ": still IN the baseline (use exclude spikes to remove)"))
    metrics = {m: _metric(used, m, denominator, min_observations) for m in METRICS}

    inc = [j for j in data.jobs if source == "all" or classify(j.identity, pattern) == "pipeline"]
    names = display_names(sorted({j.identity for j in data.jobs}), pattern)
    by_id, by_type = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for j in inc:
        by_id[j.identity][0] += j.jobs
        by_id[j.identity][1] += j.bytes_billed
        by_type[j.statement_type][0] += j.jobs
        by_type[j.statement_type][1] += j.bytes_billed
    identities = sorted(((names[i], classify(i, pattern), v[0], v[1]) for i, v in by_id.items()), key=lambda x: -x[3])
    totals = {m: sum(getattr(d, m) for d in all_days) for m in METRICS}
    return Baseline(source, denominator, start, data.end, len(all_days), sum(1 for d in all_days if d.active), len(used), metrics,
                    [SpikeDay(d.day, d.bytes_billed, round(x, 2), exclude_spikes) for d, x in spikes], spike_factor, ref, exclude_spikes, totals,
                    sorted(((t, v[0], v[1]) for t, v in by_type.items()), key=lambda x: -x[1]), identities, all_days, notes)


# ---------------------------------------------------------------- sufficiency and slots

def sufficiency(observed_days: int, preliminary_below: int = PRELIMINARY_BELOW_DAYS, representative_from: int = REPRESENTATIVE_FROM_DAYS) -> tuple:
    """-> (label, warning). The labels and thresholds are configurable; reaching the top label does not make a forecast reliable."""
    if observed_days < preliminary_below:
        return "preliminary", "Preliminary estimate: only %d day(s) of history (fewer than %d)." % (observed_days, preliminary_below)
    if observed_days < representative_from:
        return "limited", "Limited historical baseline: %d days of history (%d to %d)." % (observed_days, preliminary_below, representative_from - 1)
    return "more_representative", "%d days of history: a more representative baseline, but still not a guarantee that future usage will look like it." % observed_days


def slot_summary(slots: list | None, start: date, end: date) -> dict | None:
    """Context only. Slot-milliseconds are NOT a reservation price: Enterprise bills slot capacity (baseline and autoscale) over time, not slots used."""
    if slots is None:
        return None
    days = [s for s in slots if start <= s.day <= end]
    n = len(calendar_days(start, end))
    total_ms = sum(s.slot_ms for s in days)
    return {"days_with_slot_usage": len(days), "calendar_days": n, "total_slot_hours": round(total_ms / 3_600_000, 4),
            "avg_slots_calendar_days": round(total_ms / (n * 86_400_000), 6) if n else 0.0, "peak_slots": max([s.peak_slots for s in days] or [0.0])}
