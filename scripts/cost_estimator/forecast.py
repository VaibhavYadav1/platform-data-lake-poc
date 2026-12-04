"""Forecast BigQuery cost for the coming months from a measured usage baseline, using the EXISTING calculator and price book.

Nothing here has a price: every month is priced by cost_calculator.estimate_future with prices from pricing_api, and the free tiers are applied
by it once per forecast month (each month is its own estimate), never per historical day.

Query free tier, an explicit switch (query_free_tier):
    True  (default)  each month gets its own 1 TiB allowance (less any free_tib_already_used), so the first TiB of that month costs nothing
    False            the allowance is ASSUMED ALREADY EXHAUSTED before the forecast starts: every byte billed is charged at the list rate, nothing is
                     deducted and free_tib_already_used is ignored. The result then equals the "before free tier" cost exactly.
The storage free tier (10 GiB-months a month) is not affected by this switch.

What is forecast: on-demand query processing (bytes billed) and storage. NOT in the forecast: streaming inserts, Storage API, Enterprise Edition,
BI Engine. There is no reservation configured, so slot-milliseconds are never turned into a reservation price; the manual `estimate` command still
covers Enterprise and BI Engine.

Month n uses its own calendar-day count:
    queries and bytes in month n = daily baseline x days in that month x growth factor
    growth "step":     factor = 1 + g          every forecast month  (a one-time uplift)
    growth "compound": factor = (1 + g) ** n   month 1 is 1 + g, month 2 is (1 + g)^2 ...   (g is a MONTHLY rate)
Storage starts from the current snapshot (a snapshot, not a historical average), scaled by the same factor, plus an optional linear growth in GiB
a month; the month is priced at its mid-month size. Every storage figure is an assumption.
Quarter and year totals are the sum of the monthly estimates.
"""
from __future__ import annotations

import calendar
import json
from dataclasses import dataclass, field
from datetime import date, timedelta

from config import GIB, TIB
from cost_calculator import estimate_future
from pricing_api import PriceBook
from usage_analytics import Baseline, calendar_days, daily_usage, observed_start
from usage_inputs import QueryInput, StorageInput, UsageInputs

DEFAULT_SCENARIOS = {"baseline": 0.0, "moderate": 0.20, "high": 0.50}     # fractions: 0.20 is +20%
GROWTH_MODES = ("step", "compound")
HORIZONS = (1, 3, 6, 12)
PRICE_KEYS = ["analysis", "storage_active_logical"]


class ForecastError(ValueError):
    pass


@dataclass
class MonthForecast:
    month: str
    days: int
    growth_factor: float
    queries: float
    billed_queries: float
    bytes_billed: float
    storage_bytes: float
    query_cost_before_free: float     # bytes billed x the list rate, before any free-tier deduction
    free_tier_deduction: float        # what the query free tier took off (always 0 when the free tier is disabled)
    query_cost: float                 # final query processing cost = before_free - deduction
    storage_cost: float               # storage is priced the same in both free-tier modes
    total: float


@dataclass
class ScenarioForecast:
    name: str
    growth: float
    mode: str                         # growth mode: step or compound
    months: list
    totals: list = field(default_factory=list)       # per horizon: {"months": n, "query_cost_before_free", "free_tier_deduction", "query_cost", "storage_cost", "total"}
    quarters: list = field(default_factory=list)     # the same figures per quarter, plus "quarter" and "months"
    query_free_tier: bool = True                     # False: the 1 TiB monthly allowance was assumed already exhausted


# ---------------------------------------------------------------- scenarios

def build_scenarios(names: list | None = None, custom_pct: float | None = None, file: str | None = None) -> dict:
    """name -> growth fraction. Defaults baseline 0, moderate 20%, high 50%; a JSON file {"name": percent} replaces them; custom adds 'custom'."""
    base = {k: v for k, v in DEFAULT_SCENARIOS.items()}
    if file:
        try:
            with open(file, encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError) as e:
            raise ForecastError("cannot read scenarios file %s: %s" % (file, e))
        if not isinstance(raw, dict) or not raw:
            raise ForecastError("%s must hold a JSON object {name: growth percent}" % file)
        base = {}
        for k, v in raw.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise ForecastError("scenario %r: growth must be a number (percent), got %r" % (k, v))
            base[str(k)] = float(v) / 100.0
    if custom_pct is not None:
        base["custom"] = float(custom_pct) / 100.0
    for k, v in base.items():
        if v <= -1.0:
            raise ForecastError("scenario %r: growth of %.0f%% would make usage negative" % (k, v * 100))
    if not names or "all" in names:
        chosen = [k for k in base if k != "custom" or custom_pct is not None]
    else:
        chosen = []
        for n in names:
            if n not in base:
                raise ForecastError("unknown scenario %r (available: %s)%s" % (n, ", ".join(base), "; give --custom-growth for 'custom'" if n == "custom" else ""))
            chosen.append(n)
    return {k: base[k] for k in chosen}


# ---------------------------------------------------------------- calendar and growth

def next_month_start(today: date) -> date:
    return date(today.year + (today.month == 12), today.month % 12 + 1, 1)


def month_starts(first: date, n: int) -> list:
    out, y, m = [], first.year, first.month
    for _ in range(n):
        out.append(date(y, m, 1))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def days_in(month_start: date) -> int:
    return calendar.monthrange(month_start.year, month_start.month)[1]


def growth_factor(growth: float, month_index: int, mode: str) -> float:
    """month_index is 1 for the first forecast month."""
    if mode == "step":
        return 1.0 + growth
    if mode == "compound":
        return (1.0 + growth) ** month_index
    raise ForecastError("growth mode must be one of %s, got %r" % (", ".join(GROWTH_MODES), mode))


# ---------------------------------------------------------------- one month, priced by the existing calculator

def _price(book: PriceBook, billed_queries: float, bytes_billed: float, storage_bytes: float, free_tib_used: float, free_gib_used: float, query_free_tier: bool = True) -> dict:
    """One month, priced by the existing calculator. query_free_tier=False is the explicit 'allowance already exhausted' mode for QUERIES only:
    every byte is billed at the list rate and free_tib_used is ignored. Storage is priced the same either way."""
    q = QueryInput(billed_queries, bytes_billed / billed_queries, "%.0f bytes" % (bytes_billed / billed_queries), "%.0f billed queries a month (measured baseline)" % billed_queries,
                   1, False, free_tib_used, monthly_billed_bytes=bytes_billed, apply_free_tier=query_free_tier) if billed_queries > 0 and bytes_billed > 0 else None
    s = StorageInput(storage_bytes, "%.0f bytes" % storage_bytes, 1.0, "LOGICAL", free_gib_used) if storage_bytes > 0 else None
    comps = {c.key: c for c in estimate_future(book, UsageInputs(region=book.region, storage=s, queries=q)).components}
    od = comps["on_demand"]
    return {"query": od.monthly_cost or 0.0, "query_gross": od.gross_cost or 0.0, "free_tier_deduction": od.free_tier_deduction, "storage": comps["storage"].monthly_cost or 0.0}


def _totals(part: list) -> dict:
    return {"query_cost_before_free": sum(x.query_cost_before_free for x in part), "free_tier_deduction": sum(x.free_tier_deduction for x in part),
            "query_cost": sum(x.query_cost for x in part), "storage_cost": sum(x.storage_cost for x in part), "total": sum(x.total for x in part)}


def forecast_scenario(book: PriceBook, base: Baseline, storage_bytes: float, name: str, growth: float, mode: str = "step", months: int = 12,
                      start_month: date | None = None, today: date | None = None, storage_growth_gib_per_month: float = 0.0,
                      free_tib_already_used: float = 0.0, free_gib_already_used: float = 0.0, query_free_tier: bool = True) -> ScenarioForecast:
    """query_free_tier=True: each month gets its own 1 TiB allowance (less free_tib_already_used). False: the allowance is assumed exhausted before the
    forecast begins, so each month's query cost is its bytes billed at the full list rate."""
    if months < 1:
        raise ForecastError("the horizon must be at least 1 month")
    if storage_growth_gib_per_month < 0:
        raise ForecastError("storage growth must not be negative")
    first = start_month or next_month_start(today or date.today())
    m = base.metrics
    out = []
    for i, ms in enumerate(month_starts(first, months), 1):
        days = days_in(ms)
        f = growth_factor(growth, i, mode)
        queries, billed, bytes_billed = m["queries"].mean * days * f, m["billed_queries"].mean * days * f, m["bytes_billed"].mean * days * f
        storage = storage_bytes * f + storage_growth_gib_per_month * GIB * (i - 0.5)
        p = _price(book, billed, bytes_billed, storage, free_tib_already_used, free_gib_already_used, query_free_tier)
        out.append(MonthForecast(ms.strftime("%Y-%m"), days, f, queries, billed, bytes_billed, storage, p["query_gross"], p["free_tier_deduction"], p["query"], p["storage"], p["query"] + p["storage"]))
    sf = ScenarioForecast(name, growth, mode, out, query_free_tier=query_free_tier)
    for h in HORIZONS:
        if h <= months:
            sf.totals.append({"months": h, **_totals(out[:h])})
    for k in range(months // 3):
        part = out[3 * k:3 * k + 3]
        sf.quarters.append({"quarter": k + 1, "months": [x.month for x in part], **_totals(part)})
    return sf


def forecast_all(book: PriceBook, base: Baseline, storage_bytes: float, scenarios: dict, **kw) -> list:
    return [forecast_scenario(book, base, storage_bytes, name, g, **kw) for name, g in scenarios.items()]


# ---------------------------------------------------------------- actual billed cost against the estimates

def compare_actual(book: PriceBook, data) -> dict:
    """Four distinct figures for the days that have BOTH usage and billing data. Never mix them:
      A  actual billed         Cloud Billing export: gross (`cost`), credits and net, for query processing (Analysis SKUs) and for all BigQuery SKUs
      B  estimate before free  INFORMATION_SCHEMA bytes billed x the list rate, no allowance: what the usage would cost with no free tier
      C  estimate after free   the same bytes with the 1 TiB monthly allowance applied. The allowance is consumed by EVERY day of the month in the window,
                               compared or not, in date order
      (D, the forecast, is added by the report builder.)
    The export prices usage inside the free tier at zero, so the actual Analysis gross is already after the free tier: it is comparable with C, not B.
    Credits are applied after gross, so net is never comparable with a list-price estimate. Estimates cover query processing only."""
    b = data.billing
    if b is None:
        why = "; ".join(x for x in data.limitations if "billing" in x)
        return {"available": False, "reason": "billing export not read" + (": " + why if why else " (not requested)")}
    if not b.rows or b.first_day is None:
        return {"available": False, "reason": "the billing export has no BigQuery rows in the window"}
    start = observed_start(data.start, data.first_job_day)
    daily = {d.day: d for d in daily_usage(data.jobs, start, data.end, "all")}
    bq_days = {r.day for r in b.rows}
    partial_last = bool(b.last_export) and b.last_export[:10] == str(b.last_day)
    last_complete = b.last_day - timedelta(days=1) if partial_last else b.last_day
    missing, matched = [], []
    for d in calendar_days(max(start, b.first_day), min(data.end, last_complete)):
        u = daily[d]
        if d in bq_days or u.bytes_billed == 0:
            matched.append(d)
        else:
            missing.append(d)
    notes = []
    if b.first_day > start:
        notes.append("the export starts on %s: earlier days have no billing data" % b.first_day)
    if data.end > last_complete:
        notes.append("the export has nothing after %s%s although the window runs to %s: those days cannot be compared (the export may have stopped or lag)"
                     % (last_complete, " (its last day is partial)" if partial_last else "", data.end))
    if missing:
        notes.append("%d day(s) had billed queries but no BigQuery row in the export and are left out of A, B and C (their usage still counts against the monthly allowance): %s"
                     % (len(missing), ", ".join(str(d) for d in missing)))
    if data.first_job_day and data.start > data.first_job_day and data.start.day > 1:
        notes.append("the window starts on %s, after the project's first query: usage earlier in that month is not counted against the allowance" % data.start)
    if not matched:
        return {"available": False, "reason": "no day has both usage and billing data", "notes": notes}
    ms = set(matched)
    rows = [r for r in b.rows if r.day in ms]
    cur, rate = rows[0].currency if rows else "", next((r.rate for r in rows if r.rate), 1.0)
    div = rate if cur and cur != "USD" and rate else 1.0
    skus: dict = {}
    for r in rows:
        v = skus.setdefault((r.service, r.sku), {"service": r.service, "sku": r.sku, "unit": r.unit, "usage": 0.0, "gross": 0.0, "credits": 0.0})
        v["usage"] += r.usage
        v["gross"] += r.cost
        v["credits"] += r.credits
    lines = sorted(skus.values(), key=lambda v: (v["service"], v["sku"]))

    def block(sel: list) -> dict:
        g, c = sum(v["gross"] for v in sel), sum(v["credits"] for v in sel)
        return {"gross": g, "credits": c, "net": g + c, "gross_usd": g / div, "credits_usd": c / div, "net_usd": (g + c) / div}

    analysis = [v for v in lines if v["sku"].startswith("Analysis")]
    export_tib = sum(v["usage"] for v in analysis if v["unit"].lower().startswith("tebi"))
    # B and C: day by day in date order, so a day's allowance is what the days before it in the same month left over
    after = before = 0.0
    used_tib, month = 0.0, None
    for d in calendar_days(start, data.end):
        if (d.year, d.month) != month:
            month, used_tib = (d.year, d.month), 0.0                         # the allowance resets every month
        u = daily[d]
        if d in ms:
            p_after = _price(book, u.billed_queries, u.bytes_billed, 0.0, used_tib, 0.0, True)
            after += p_after["query"]
            before += p_after["query_gross"]
        used_tib += u.bytes_billed / TIB
    info_bytes = sum(daily[d].bytes_billed for d in matched)
    export_bytes = export_tib * TIB
    return {"available": True, "incomplete": bool(missing) or data.end > last_complete or b.first_day > start,
            "matched_days": [str(d) for d in matched], "missing_days": [str(d) for d in missing], "notes": notes, "currency": cur, "rate_per_usd": rate,
            "actual": {**block(lines), "query_processing": {**block(analysis), "usage_tib": export_tib}, "all_bigquery": block(lines), "skus": lines},
            "estimate_usd": {"query_cost_before_free_tier": before, "query_cost_after_free_tier": after,
                             "export_analysis_usage_at_list_price": export_tib * book.get("analysis").list_unit_price,
                             "scope": "on-demand query processing only: storage has no history to price, and streaming and Storage API are not estimated"},
            "usage": {"bytes_billed_information_schema": info_bytes, "bytes_billed_export_analysis": export_bytes,
                      "difference_pct": ((info_bytes - export_bytes) / export_bytes * 100.0) if export_bytes else None}}
