"""Dashboard export: publish the results of a forecast run as dashboard-ready rows in BigQuery, for Looker Studio.

THE EXPORTER NEVER PRICES ANYTHING. It reshapes numbers the estimator already calculated (forecast months, totals, baselines, the comparison with the
billing export) into flat rows. Costs, free tiers and growth all come from forecast.py / cost_calculator.py. Looker Studio only draws them.

Tables (dataset `cost_estimator_reporting`, never an existing source dataset). Every data row carries run_id and export_id:
  cost_estimator_usage_daily           daily historical usage, per source profile (all, pipeline); zero-activity days included
  cost_estimator_usage_baseline        mean / median / peak / P95 per metric and profile, as the forecast used them
  cost_estimator_forecasts             one row per scenario x free-tier mode x forecast month
  cost_estimator_cost_breakdown        the same months, one row per cost component (query, free-tier deduction, storage): long format for stacked charts
  cost_estimator_scenarios             totals per scenario x free-tier mode x horizon (1, 3, 6, 12 months): sums of the months
  cost_estimator_actual_vs_estimated   figures A (actual billed), B (estimate before free tier), C (estimate after free tier); only when billing data exists
  cost_estimator_metadata              one row per publish attempt: status, window, pricing date, assumptions, limitations. THE COMMIT MARKER.

Run management (nothing is ever overwritten, replaced or deleted)
  run_id     one estimator execution. Generated once (or taken from the Cloud Run execution name), so a retried job reuses it.
  export_id  one publish ATTEMPT of that run. A retry gets a new export_id.
  1. Check read-only that the dataset and every table exist. The exporter never creates them (dashboard/schema.sql does, after approval).
  2. If the run is already published (a SUCCEEDED metadata row exists), stop: a retry after success is a no-op, so no duplicates.
  3. Append each data table with one BigQuery LOAD job (atomic per table, no streaming buffer). The job id is derived from export_id and the table,
     so re-submitting the same call after a network error cannot load twice.
  4. Count the rows of this export_id in every table and compare with what was sent.
  5. Only then append the SUCCEEDED metadata row. Dashboards read through views that join to SUCCEEDED rows (dashboard/views.sql), so an attempt that
     stopped before this step is invisible: its rows are orphans, harmless and never counted. On any failure a FAILED metadata row is attempted
     (best effort) and the error is raised.
  The latest successful forecast is the SUCCEEDED run with the newest execution_timestamp (view v_runs, run_rank = 1).

Privacy: no user, service-account or e-mail identity is exported. Daily usage is per profile, not per person. Free text (assumptions, limitations,
errors) is scrubbed of e-mail addresses and credential-looking strings before it is written.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

DEFAULT_DATASET = "cost_estimator_reporting"
PREFIX = "cost_estimator_"
T_USAGE_DAILY, T_USAGE_BASELINE, T_FORECASTS = PREFIX + "usage_daily", PREFIX + "usage_baseline", PREFIX + "forecasts"
T_BREAKDOWN, T_SCENARIOS, T_ACTUAL, T_METADATA = PREFIX + "cost_breakdown", PREFIX + "scenarios", PREFIX + "actual_vs_estimated", PREFIX + "metadata"
DATA_TABLES = (T_USAGE_DAILY, T_USAGE_BASELINE, T_FORECASTS, T_BREAKDOWN, T_SCENARIOS, T_ACTUAL)
ALL_TABLES = DATA_TABLES + (T_METADATA,)
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
TIB, GIB = 2 ** 40, 2 ** 30


class ExportError(Exception):
    """The export did not complete. `stage` says where (setup, validate, load, verify, commit), `detail` is safe to print."""

    def __init__(self, stage: str, detail: str):
        super().__init__("%s: %s" % (stage, detail))
        self.stage, self.detail = stage, detail


# ---------------------------------------------------------------- schemas (the single source of truth; dashboard/schema.sql is generated from them)

@dataclass(frozen=True)
class Col:
    name: str
    type: str                       # STRING INT64 FLOAT64 BOOL DATE TIMESTAMP
    desc: str
    mode: str = "NULLABLE"          # NULLABLE, REQUIRED or REPEATED


_KEYS = [Col("run_id", "STRING", "One estimator execution. Unique, and never reused for different results.", "REQUIRED"),
         Col("export_id", "STRING", "One publish attempt of the run. A row counts only when the metadata table has a SUCCEEDED row with this run_id and export_id.", "REQUIRED")]


def _c(name, type_, desc, mode="NULLABLE") -> Col:
    return Col(name, type_, desc, mode)


SCHEMAS = {
    T_USAGE_DAILY: _KEYS + [
        _c("usage_date", "DATE", "UTC day of the query jobs.", "REQUIRED"), _c("source_profile", "STRING", "all = every identity; pipeline = service accounts only.", "REQUIRED"),
        _c("total_queries", "INT64", "Query jobs of any statement type, script parents excluded."), _c("billed_queries", "INT64", "Query jobs that billed bytes."),
        _c("bytes_processed", "INT64", "total_bytes_processed (workload size)."), _c("bytes_billed", "INT64", "total_bytes_billed (what on-demand pricing uses)."),
        _c("slot_ms", "INT64", "Slot milliseconds. Context only: never converted to a reservation price."), _c("duration_ms", "INT64", "Summed job duration in milliseconds."),
        _c("failed_queries", "INT64", "Jobs that ended with an error."), _c("cached_queries", "INT64", "Jobs answered from the query cache."),
        _c("is_active_day", "BOOL", "At least one query ran."), _c("is_spike_day", "BOOL", "Bytes billed above the spike factor x the median of active days."),
        _c("historical_window_days", "INT64", "Calendar days observed for this profile (the denominator of a calendar-day average)."),
        _c("extraction_timestamp", "TIMESTAMP", "When the usage was read from BigQuery.")],
    T_USAGE_BASELINE: _KEYS + [
        _c("source_profile", "STRING", "all or pipeline.", "REQUIRED"), _c("metric", "STRING", "queries, billed_queries, bytes_processed, bytes_billed, slot_ms, duration_ms, failed or cached.", "REQUIRED"),
        _c("denominator", "STRING", "calendar or active: which day set mean_value, median_value, peak_value and p95_value use."),
        _c("mean_value", "FLOAT64", "Daily mean on the chosen denominator (what the forecast used)."), _c("mean_calendar_days", "FLOAT64", "Daily mean over every calendar day, idle days included."),
        _c("mean_active_days", "FLOAT64", "Daily mean over days with activity."), _c("median_value", "FLOAT64", "Median day."), _c("peak_value", "FLOAT64", "Busiest day."),
        _c("p95_value", "FLOAT64", "95th percentile day; NULL with too few observations."), _c("observed_calendar_days", "INT64", "Calendar days observed."),
        _c("active_days", "INT64", "Days with activity."), _c("days_in_statistics", "INT64", "Days that entered the statistics (fewer when spikes were excluded)."),
        _c("spike_days", "INT64", "Spike days flagged."), _c("spikes_excluded", "BOOL", "True when spike days were left out of the baseline.")],
    T_FORECASTS: _KEYS + [
        _c("forecast_month", "DATE", "First day of the forecast month.", "REQUIRED"), _c("month_index", "INT64", "1 for the first forecast month."),
        _c("scenario_name", "STRING", "baseline, moderate, high, custom, or a name from a scenarios file.", "REQUIRED"), _c("growth_percentage", "FLOAT64", "Growth of the scenario, in percent."),
        _c("growth_mode", "STRING", "step (one-time uplift) or compound (monthly rate)."), _c("growth_factor", "FLOAT64", "Multiplier applied to the baseline in this month."),
        _c("free_tier_mode", "STRING", "enabled or disabled: whether the 1 TiB monthly on-demand query allowance was applied.", "REQUIRED"),
        _c("is_primary_mode", "BOOL", "True when this is the free-tier mode the run was started with (the one KPI cards use)."),
        _c("days_in_month", "INT64", "Calendar days of the forecast month."), _c("forecast_query_count", "FLOAT64", "Forecast query jobs of any type."),
        _c("forecast_billed_query_count", "FLOAT64", "Forecast query jobs that bill bytes."), _c("forecast_bytes_billed", "FLOAT64", "Forecast bytes billed."),
        _c("forecast_storage_bytes", "FLOAT64", "Assumed average storage in the month (current snapshot plus assumed growth)."),
        _c("query_cost_before_free_tier", "FLOAT64", "Bytes billed x the list rate, before any free-tier deduction."), _c("free_tier_deduction", "FLOAT64", "What the query free tier took off; 0 when disabled."),
        _c("query_cost_after_free_tier", "FLOAT64", "Final query processing cost."), _c("storage_cost", "FLOAT64", "Storage cost after its own 10 GiB-month allowance (same in both modes)."),
        _c("total_estimated_cost", "FLOAT64", "query_cost_after_free_tier + storage_cost."), _c("currency", "STRING", "Currency of every cost in the row."),
        _c("pricing_date", "DATE", "Day the Catalog API prices were retrieved.")],
    T_BREAKDOWN: _KEYS + [
        _c("forecast_month", "DATE", "First day of the forecast month.", "REQUIRED"), _c("scenario_name", "STRING", "Scenario.", "REQUIRED"), _c("free_tier_mode", "STRING", "enabled or disabled.", "REQUIRED"),
        _c("is_primary_mode", "BOOL", "True for the run's own free-tier mode."),
        _c("component_name", "STRING", "query_processing, query_free_tier_deduction or storage.", "REQUIRED"), _c("component_group", "STRING", "query or storage."),
        _c("usage_quantity", "FLOAT64", "TiB billed (query_processing), TiB covered by the allowance (deduction), or average GiB held (storage)."),
        _c("usage_unit", "STRING", "Unit of usage_quantity."), _c("unit_price", "FLOAT64", "Public list price per unit_price_unit."), _c("unit_price_unit", "STRING", "For example USD per TiB."),
        _c("estimated_cost", "FLOAT64", "Cost of the component. The deduction is negative, so the components of a month add up to total_estimated_cost."),
        _c("is_deduction", "BOOL", "True for the free-tier deduction."), _c("currency", "STRING", "Currency.")],
    T_SCENARIOS: _KEYS + [
        _c("scenario_name", "STRING", "Scenario.", "REQUIRED"), _c("free_tier_mode", "STRING", "enabled or disabled.", "REQUIRED"), _c("is_primary_mode", "BOOL", "True for the run's own free-tier mode."),
        _c("forecast_horizon_months", "INT64", "1, 3, 6 or 12: the totals are sums of that many monthly estimates.", "REQUIRED"), _c("growth_percentage", "FLOAT64", "Growth in percent."),
        _c("growth_mode", "STRING", "step or compound."), _c("first_forecast_month", "DATE", "First month of the horizon."), _c("last_forecast_month", "DATE", "Last month of the horizon."),
        _c("query_cost_before_free_tier", "FLOAT64", "Sum over the horizon."), _c("free_tier_deduction", "FLOAT64", "Sum over the horizon."), _c("query_cost_after_free_tier", "FLOAT64", "Sum over the horizon."),
        _c("storage_cost", "FLOAT64", "Sum over the horizon."), _c("total_estimated_cost", "FLOAT64", "Sum of the monthly totals."),
        _c("average_monthly_cost", "FLOAT64", "total_estimated_cost / forecast_horizon_months."), _c("currency", "STRING", "Currency.")],
    T_ACTUAL: _KEYS + [
        _c("figure_code", "STRING", "A_ACTUAL_QUERY_PROCESSING, A_ACTUAL_ALL_BIGQUERY, B_ESTIMATE_BEFORE_FREE_TIER or C_ESTIMATE_AFTER_FREE_TIER.", "REQUIRED"),
        _c("figure_name", "STRING", "Human-readable name."), _c("source_type", "STRING", "ACTUAL_BILLED (Cloud Billing export) or ESTIMATE_LIST_PRICE (calculated, not billed)."),
        _c("scope", "STRING", "query_processing (Analysis SKUs) or all_bigquery."), _c("billing_currency", "STRING", "Currency of the billing export (actual rows)."),
        _c("rate_per_usd", "FLOAT64", "Billing currency per USD (actual rows)."), _c("gross", "FLOAT64", "Actual gross cost in the billing currency."),
        _c("credits", "FLOAT64", "Actual credits (negative) in the billing currency."), _c("net", "FLOAT64", "Actual net = gross + credits."), _c("gross_usd", "FLOAT64", "Actual gross in USD."),
        _c("credits_usd", "FLOAT64", "Actual credits in USD."), _c("net_usd", "FLOAT64", "Actual net in USD."), _c("estimated_cost_usd", "FLOAT64", "Estimate rows only: the calculated amount in USD."),
        _c("days_compared", "INT64", "Days that have both usage and billing data."), _c("first_day_compared", "DATE", "First compared day."), _c("last_day_compared", "DATE", "Last compared day."),
        _c("is_incomplete", "BOOL", "The billing export did not cover the whole window."), _c("notes", "STRING", "Missing or incomplete billing data, in words.")],
    T_METADATA: _KEYS + [
        _c("execution_timestamp", "TIMESTAMP", "When the estimator run started. 'Latest' means the newest SUCCEEDED row by this.", "REQUIRED"), _c("published_at", "TIMESTAMP", "When this publish attempt ended."),
        _c("execution_status", "STRING", "SUCCEEDED (the commit marker) or FAILED.", "REQUIRED"), _c("error_message", "STRING", "Why a FAILED attempt failed (scrubbed)."),
        _c("project_id", "STRING", "Project whose usage was read."), _c("region", "STRING", "Location of the usage and the pricing region."),
        _c("historical_start_date", "DATE", "First day observed."), _c("historical_end_date", "DATE", "Last day observed."), _c("historical_days_available", "INT64", "Calendar days observed."),
        _c("historical_active_days", "INT64", "Days with activity."), _c("data_sufficiency_status", "STRING", "preliminary, limited or more_representative."), _c("data_sufficiency_note", "STRING", "What that means."),
        _c("selected_source_profile", "STRING", "Profile the forecast baseline came from: all or pipeline."), _c("denominator", "STRING", "calendar or active."),
        _c("exclude_spikes", "BOOL", "Spike days left out of the baseline."), _c("free_tier_mode", "STRING", "The run's own free-tier mode (the forecast table also holds the other mode)."),
        _c("growth_scenarios", "STRING", "Scenarios and growth percentages, in words."), _c("forecast_start_month", "DATE", "First forecast month."), _c("horizon_months", "INT64", "Months forecast."),
        _c("pricing_retrieval_date", "DATE", "Day the prices were retrieved."), _c("pricing_source", "STRING", "Where the prices came from."), _c("currency", "STRING", "Currency of the forecast."),
        _c("current_storage_bytes", "INT64", "Current storage snapshot (a snapshot, not a historical average)."), _c("storage_snapshot_at", "TIMESTAMP", "When the snapshot was taken."),
        _c("actual_comparison_status", "STRING", "complete, incomplete or unavailable (with the reason)."), _c("assumptions", "STRING", "Assumptions of the forecast.", "REPEATED"),
        _c("limitations", "STRING", "Limitations of the forecast.", "REPEATED"), _c("row_counts_json", "STRING", "Rows sent per table, for verification."),
        _c("options_json", "STRING", "Estimator options used (no credentials, no identities)."), _c("trigger", "STRING", "manual or cloud_run_job.")],
}
TABLE_DESCRIPTIONS = {
    T_USAGE_DAILY: "Daily historical BigQuery usage per source profile, one row per day. Written by the cost estimator.",
    T_USAGE_BASELINE: "Daily baseline statistics (mean, median, peak, P95) per metric and profile, as the forecast used them.",
    T_FORECASTS: "Monthly cost forecast per scenario, free-tier mode and month. Estimates at public list prices, not billed amounts.",
    T_BREAKDOWN: "The forecast months in long format: one row per cost component. Components add up to the month's total.",
    T_SCENARIOS: "Scenario totals for 1, 3, 6 and 12 months: sums of the monthly estimates.",
    T_ACTUAL: "Actual billed cost (Cloud Billing export) next to the estimates for the days both cover. Actual and estimate rows are different things.",
    T_METADATA: "One row per publish attempt. A SUCCEEDED row is the commit marker that makes a run visible to the dashboard views.",
}


# ---------------------------------------------------------------- DDL (generated; reviewed and run by a person, never by the exporter)

def _ddl_type(c: Col) -> str:
    return "ARRAY<%s>" % c.type if c.mode == "REPEATED" else c.type


def ddl_sql(project: str, dataset: str = DEFAULT_DATASET, location: str = "us-central1") -> str:
    q = lambda s: s.replace("'", "\\'")       # noqa: E731
    out = ["-- Reporting dataset and tables for the BigQuery cost estimator dashboard.",
           "-- Generated by `python scripts/cost_estimator/main.py reporting-ddl` from dashboard_export.SCHEMAS. The estimator never runs this: a person does, after approval.",
           "-- Data tables are only ever appended to by the estimator. Nothing here drops, truncates or replaces data.", "",
           "CREATE SCHEMA IF NOT EXISTS `%s.%s` OPTIONS (location = '%s', description = 'Dashboard-ready output of the BigQuery cost estimator. Contains cost estimates and billing figures: restrict access.');" % (project, dataset, location), ""]
    for t in ALL_TABLES:
        cols = ",\n".join("  %s %s%s OPTIONS (description = '%s')" % (c.name, _ddl_type(c), " NOT NULL" if c.mode == "REQUIRED" else "", q(c.desc)) for c in SCHEMAS[t])
        out += ["CREATE TABLE IF NOT EXISTS `%s.%s.%s` (\n%s\n)\nOPTIONS (description = '%s');" % (project, dataset, t, cols, q(TABLE_DESCRIPTIONS[t])), ""]
    return "\n".join(out)


# ---------------------------------------------------------------- ids, scrubbing

def new_run_id(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]


def new_export_id(run_id: str) -> str:
    return "%s-x%s" % (run_id, uuid.uuid4().hex[:8])


def check_run_id(run_id: str) -> str:
    if not RUN_ID_RE.match(run_id or ""):
        raise ExportError("setup", "run id %r is not valid: use 1 to 64 letters, digits, '_' or '-', starting with a letter or digit" % (run_id,))
    return run_id


def run_id_from_environment(environ: dict | None = None) -> str | None:
    """A Cloud Run Job execution has a stable name, shared by its retried tasks: using it makes a retried job one run, so a retry after success is a no-op."""
    name = (environ if environ is not None else os.environ).get("CLOUD_RUN_EXECUTION")
    return ("cr-" + re.sub(r"[^A-Za-z0-9_-]", "-", name))[:64] if name else None


_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_SECRET = re.compile(r"(ya29\.[\w.-]+|AIza[\w-]{16,}|(?i:bearer)\s+[\w.-]+|(?i:(?:api[_-]?key|token|secret|password)\s*[=:]\s*)\S+)")


def scrub(text) -> str:
    """Free text that goes into a reporting table: no e-mail addresses, no credential-looking strings."""
    return _SECRET.sub("[redacted]", _EMAIL.sub("[email]", "" if text is None else str(text)))


# ---------------------------------------------------------------- the input: results the estimator already calculated

@dataclass
class ExportInput:
    report: dict                    # report_generator.build_forecast_report(...): window, sufficiency, prices, comparison, assumptions, limitations, options
    data: object                    # usage_extract.UsageData
    baselines: dict                 # profile -> usage_analytics.Baseline (its .daily holds the daily rows)
    forecasts: list                 # forecast.ScenarioForecast objects, any free-tier modes


def _mode(s) -> str:
    return "enabled" if s.query_free_tier else "disabled"


def _first_of(month: str) -> str:
    return month + "-01"


def _rates(report: dict) -> tuple:
    r = {x["key"]: x for x in report["prices"]["rates"]}
    return r["analysis"]["tiers"][-1][1], r["storage_active_logical"]["tiers"][-1][1], report["currency"]


# ---------------------------------------------------------------- records (pure reshaping)

def build_records(inp: ExportInput, run_id: str, export_id: str) -> dict:
    """The data tables only. The metadata row is built last, once the loads are verified."""
    k = {"run_id": run_id, "export_id": export_id}
    rep, primary = inp.report, inp.report["free_tier"]["mode"]
    q_rate, s_rate, cur = _rates(rep)
    pricing_date = rep["prices"]["retrieved_at"][:10]
    t: dict = {name: [] for name in DATA_TABLES}

    for profile, b in inp.baselines.items():
        spikes = {s.day for s in b.spikes}
        for d in b.daily:
            t[T_USAGE_DAILY].append({**k, "usage_date": d.day.isoformat(), "source_profile": profile, "total_queries": d.queries, "billed_queries": d.billed_queries,
                                     "bytes_processed": d.bytes_processed, "bytes_billed": d.bytes_billed, "slot_ms": d.slot_ms, "duration_ms": d.duration_ms,
                                     "failed_queries": d.failed, "cached_queries": d.cached, "is_active_day": d.active, "is_spike_day": d.day in spikes,
                                     "historical_window_days": b.observed_days, "extraction_timestamp": inp.data.extracted_at})
        for metric, m in b.metrics.items():
            t[T_USAGE_BASELINE].append({**k, "source_profile": profile, "metric": metric, "denominator": b.denominator, "mean_value": m.mean, "mean_calendar_days": m.mean_calendar,
                                        "mean_active_days": m.mean_active, "median_value": m.median, "peak_value": m.peak, "p95_value": m.p95,
                                        "observed_calendar_days": b.observed_days, "active_days": b.active_days, "days_in_statistics": b.days_used, "spike_days": len(b.spikes),
                                        "spikes_excluded": b.exclude_spikes})

    for s in inp.forecasts:
        mode, is_primary = _mode(s), _mode(s) == primary
        for i, m in enumerate(s.months, 1):
            base = {**k, "forecast_month": _first_of(m.month), "scenario_name": s.name, "free_tier_mode": mode, "is_primary_mode": is_primary}
            t[T_FORECASTS].append({**base, "month_index": i, "growth_percentage": s.growth * 100.0, "growth_mode": s.mode, "growth_factor": m.growth_factor,
                                   "days_in_month": m.days, "forecast_query_count": m.queries, "forecast_billed_query_count": m.billed_queries, "forecast_bytes_billed": m.bytes_billed,
                                   "forecast_storage_bytes": m.storage_bytes, "query_cost_before_free_tier": m.query_cost_before_free, "free_tier_deduction": m.free_tier_deduction,
                                   "query_cost_after_free_tier": m.query_cost, "storage_cost": m.storage_cost, "total_estimated_cost": m.total, "currency": cur, "pricing_date": pricing_date})
            qb = {"unit_price_unit": "%s per TiB" % cur, "currency": cur}
            t[T_BREAKDOWN] += [
                {**base, "component_name": "query_processing", "component_group": "query", "usage_quantity": m.bytes_billed / TIB, "usage_unit": "TiB billed", "unit_price": q_rate,
                 "estimated_cost": m.query_cost_before_free, "is_deduction": False, **qb},
                {**base, "component_name": "query_free_tier_deduction", "component_group": "query", "usage_quantity": (m.free_tier_deduction / q_rate) if q_rate else 0.0,
                 "usage_unit": "TiB covered by the allowance", "unit_price": q_rate, "estimated_cost": -m.free_tier_deduction, "is_deduction": True, **qb},
                {**base, "component_name": "storage", "component_group": "storage", "usage_quantity": m.storage_bytes / GIB, "usage_unit": "GiB (average held in the month)",
                 "unit_price": s_rate, "unit_price_unit": "%s per GiB-month" % cur, "estimated_cost": m.storage_cost, "is_deduction": False, "currency": cur}]
        for tot in s.totals:
            h = tot["months"]
            t[T_SCENARIOS].append({**k, "scenario_name": s.name, "free_tier_mode": mode, "is_primary_mode": is_primary, "forecast_horizon_months": h, "growth_percentage": s.growth * 100.0,
                                   "growth_mode": s.mode, "first_forecast_month": _first_of(s.months[0].month), "last_forecast_month": _first_of(s.months[h - 1].month),
                                   "query_cost_before_free_tier": tot["query_cost_before_free"], "free_tier_deduction": tot["free_tier_deduction"], "query_cost_after_free_tier": tot["query_cost"],
                                   "storage_cost": tot["storage_cost"], "total_estimated_cost": tot["total"], "average_monthly_cost": tot["total"] / h, "currency": cur})
    t[T_ACTUAL] = _actual_rows(rep, k)
    return t


def comparison_status(a: dict) -> str:
    if not a.get("available"):
        return "unavailable: " + scrub(a.get("reason", "no billing data"))
    return "incomplete" if a.get("incomplete") else "complete"


def _actual_rows(rep: dict, k: dict) -> list:
    a = rep.get("actual_vs_estimated") or {}
    if not a.get("available"):
        return []
    days = a["matched_days"]
    common = {**k, "days_compared": len(days), "first_day_compared": days[0], "last_day_compared": days[-1], "is_incomplete": bool(a.get("incomplete")), "notes": scrub("; ".join(a.get("notes", [])))}
    rows = []
    for code, name, scope, b in (("A_ACTUAL_QUERY_PROCESSING", "A. Actual billed: query processing (Analysis SKUs)", "query_processing", a["actual"]["query_processing"]),
                                 ("A_ACTUAL_ALL_BIGQUERY", "A. Actual billed: all BigQuery SKUs", "all_bigquery", a["actual"]["all_bigquery"])):
        rows.append({**common, "figure_code": code, "figure_name": name, "source_type": "ACTUAL_BILLED", "scope": scope, "billing_currency": a["currency"], "rate_per_usd": a["rate_per_usd"],
                     "gross": b["gross"], "credits": b["credits"], "net": b["net"], "gross_usd": b["gross_usd"], "credits_usd": b["credits_usd"], "net_usd": b["net_usd"], "estimated_cost_usd": None})
    e = a["estimate_usd"]
    for code, name, v in (("B_ESTIMATE_BEFORE_FREE_TIER", "B. Estimated query cost before free tier (list price, calculated)", e["query_cost_before_free_tier"]),
                          ("C_ESTIMATE_AFTER_FREE_TIER", "C. Estimated query cost after free tier (list price, calculated)", e["query_cost_after_free_tier"])):
        rows.append({**common, "figure_code": code, "figure_name": name, "source_type": "ESTIMATE_LIST_PRICE", "scope": "query_processing", "billing_currency": None, "rate_per_usd": None,
                     "gross": None, "credits": None, "net": None, "gross_usd": None, "credits_usd": None, "net_usd": None, "estimated_cost_usd": v})
    return rows


def build_metadata(inp: ExportInput, run_id: str, export_id: str, executed_at: datetime, status: str, error: str | None = None, row_counts: dict | None = None,
                   trigger: str = "manual", published_at: datetime | None = None) -> dict:
    rep, h = inp.report, inp.report["historical"]
    sel = h["profiles"][h["selected_profile"]]
    st, first = h.get("storage"), (inp.forecasts[0] if inp.forecasts else None)
    opts = {k: v for k, v in (rep.get("options") or {}).items() if k not in ("end",)}
    scen = ", ".join("%s %+g%% (%s)" % (s.name, s.growth * 100.0, s.mode) for s in inp.forecasts if _mode(s) == rep["free_tier"]["mode"])
    return {"run_id": run_id, "export_id": export_id, "execution_timestamp": executed_at.isoformat(), "published_at": (published_at or datetime.now(timezone.utc)).isoformat(),
            "execution_status": status, "error_message": scrub(error)[:2000] if error else None, "project_id": h["project"], "region": h["location"],
            "historical_start_date": sel["window"][0], "historical_end_date": sel["window"][1], "historical_days_available": sel["observed_calendar_days"], "historical_active_days": sel["active_days"],
            "data_sufficiency_status": h["sufficiency"]["label"], "data_sufficiency_note": scrub(h["sufficiency"]["warning"]), "selected_source_profile": h["selected_profile"],
            "denominator": sel["denominator"], "exclude_spikes": bool(opts.get("exclude_spikes")), "free_tier_mode": rep["free_tier"]["mode"], "growth_scenarios": scen,
            "forecast_start_month": _first_of(first.months[0].month) if first and first.months else None, "horizon_months": len(first.months) if first else None,
            "pricing_retrieval_date": rep["prices"]["retrieved_at"][:10], "pricing_source": rep["prices"]["source"], "currency": rep["currency"],
            "current_storage_bytes": int(st["total_bytes"]) if st else None, "storage_snapshot_at": st["taken_at"] if st else None,
            "actual_comparison_status": comparison_status(rep.get("actual_vs_estimated") or {}), "assumptions": [scrub(x) for x in rep["assumptions"]],
            "limitations": [scrub(x) for x in rep["limitations"]], "row_counts_json": json.dumps(row_counts or {}, sort_keys=True), "options_json": json.dumps(opts, sort_keys=True, default=str),
            "trigger": trigger}


# ---------------------------------------------------------------- validation (before anything is written)

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TS = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")


def _bad(col: Col, v) -> str | None:
    if v is None:
        return "is NULL but REQUIRED" if col.mode == "REQUIRED" else None
    if col.mode == "REPEATED":
        return None if isinstance(v, list) and all(isinstance(x, str) for x in v) else "must be a list of strings"
    ok = {"STRING": isinstance(v, str), "INT64": isinstance(v, int) and not isinstance(v, bool), "BOOL": isinstance(v, bool),
          "FLOAT64": isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v), "DATE": isinstance(v, str) and bool(_DATE.match(v)),
          "TIMESTAMP": isinstance(v, str) and bool(_TS.match(v))}[col.type]
    return None if ok else "must be %s, got %r" % (col.type, v)


def validate_rows(table: str, rows: list) -> None:
    """Every row has exactly the schema's columns, REQUIRED ones are set, and the types fit: a bad row stops the export before the first load."""
    cols = {c.name: c for c in SCHEMAS[table]}
    for i, r in enumerate(rows):
        if set(r) != set(cols):
            raise ExportError("validate", "%s row %d: columns differ from the schema (extra: %s, missing: %s)" % (table, i, sorted(set(r) - set(cols)), sorted(set(cols) - set(r))))
        for name, v in r.items():
            problem = _bad(cols[name], v)
            if problem:
                raise ExportError("validate", "%s row %d column %s %s" % (table, i, name, problem))


# ---------------------------------------------------------------- writers

class JsonlWriter:
    """Dry run: the same publish steps, into local files. Nothing leaves the machine."""

    def __init__(self, out_dir: str):
        self.out_dir, self.label, self._counts = out_dir, "local files in " + out_dir, {}
        os.makedirs(out_dir, exist_ok=True)

    def missing_tables(self, tables) -> list:
        return []

    def published_run(self, run_id: str):
        return None

    def load_rows(self, table: str, rows: list, job_id: str) -> None:
        with open(os.path.join(self.out_dir, table + ".jsonl"), "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, default=str) + "\n")
        self._counts[table] = self._counts.get(table, 0) + len(rows)

    def count_rows(self, table: str, run_id: str, export_id: str) -> int:
        return self._counts.get(table, 0)


class BigQueryWriter:
    """Appends with load jobs. Read-only checks first; it never creates a dataset or a table. Tests replace it with a fake that has the same methods."""

    TRANSIENT = ("ServiceUnavailable", "InternalServerError", "TooManyRequests", "DeadlineExceeded", "BadGateway", "GatewayTimeout")

    def __init__(self, project: str, dataset: str, location: str, runner=None, sleep=time.sleep):
        import usage_extract as ux
        self.project, self.dataset, self.location, self._sleep = project, dataset, location, sleep
        self._runner = runner or ux.BigQueryRunner(project, location)
        self.label = "%s.%s" % (project, dataset)

    def _ref(self, table: str) -> str:
        return "%s.%s.%s" % (self.project, self.dataset, table)

    def missing_tables(self, tables) -> list:
        from google.api_core.exceptions import NotFound
        client, missing = self._runner.client, []
        try:
            client.get_dataset("%s.%s" % (self.project, self.dataset))
        except NotFound:
            return ["dataset %s" % self.label] + list(tables)
        for t in tables:
            try:
                client.get_table(self._ref(t))
            except NotFound:
                missing.append(t)
        return missing

    def published_run(self, run_id: str):
        rows = self._runner.query("SELECT export_id, CAST(execution_timestamp AS STRING) AS execution_timestamp FROM `%s` WHERE run_id = @run_id AND execution_status = 'SUCCEEDED' LIMIT 1"
                                  % self._ref(T_METADATA), {"run_id": run_id})
        return rows[0] if rows else None

    def count_rows(self, table: str, run_id: str, export_id: str) -> int:
        return int(self._runner.query("SELECT COUNT(*) AS n FROM `%s` WHERE run_id = @run_id AND export_id = @export_id" % self._ref(table), {"run_id": run_id, "export_id": export_id})[0]["n"])

    def load_rows(self, table: str, rows: list, job_id: str) -> None:
        from google.api_core.exceptions import Conflict
        bq, client = self._runner.bq, self._runner.client
        cfg = bq.LoadJobConfig(schema=[bq.SchemaField(c.name, c.type, mode=c.mode) for c in SCHEMAS[table]], source_format=bq.SourceFormat.NEWLINE_DELIMITED_JSON,
                               write_disposition=bq.WriteDisposition.WRITE_APPEND)
        for attempt in range(4):
            try:
                try:
                    job = client.load_table_from_json(rows, self._ref(table), job_config=cfg, job_id=job_id, location=self.location)
                except Conflict:                      # the same call was already accepted (an earlier attempt of this export): wait for that job, never load twice
                    job = client.get_job(job_id, location=self.location)
                job.result()
                return
            except Exception as e:
                if type(e).__name__ in self.TRANSIENT and attempt < 3:
                    self._sleep(2 ** attempt)
                    continue
                raise


# ---------------------------------------------------------------- publish

@dataclass
class PublishResult:
    run_id: str
    export_id: str
    status: str                     # PUBLISHED or ALREADY_PUBLISHED
    counts: dict = field(default_factory=dict)
    tables: list = field(default_factory=list)
    destination: str = ""


def publish(writer, inp: ExportInput, run_id: str, executed_at: datetime, trigger: str = "manual", export_id: str | None = None) -> PublishResult:
    """Validate, load, verify, then commit. See the module docstring. Raises ExportError; a FAILED metadata row is attempted when the tables exist."""
    check_run_id(run_id)
    export_id = export_id or new_export_id(run_id)
    records = build_records(inp, run_id, export_id)
    for table, rows in records.items():
        validate_rows(table, rows)
    counts = {t: len(r) for t, r in records.items()}
    dest = getattr(writer, "label", "")
    try:
        missing = writer.missing_tables(ALL_TABLES)
    except Exception as e:
        raise ExportError("setup", "could not check the reporting dataset: %s" % scrub(f"{type(e).__name__}: {e}")[:300])
    if missing:
        raise ExportError("setup", "the reporting dataset or tables do not exist (%s). The estimator never creates them: review and run dashboard/schema.sql after approval "
                                   "(python scripts/cost_estimator/main.py reporting-ddl prints it)" % ", ".join(missing[:4]) + (" ..." if len(missing) > 4 else ""))
    existing = writer.published_run(run_id)
    if existing:
        return PublishResult(run_id, existing.get("export_id", ""), "ALREADY_PUBLISHED", {}, list(ALL_TABLES), dest)
    stage = "load"
    try:
        for table in DATA_TABLES:
            if records[table]:
                writer.load_rows(table, records[table], "%s-%s" % (export_id, table))
        stage = "verify"
        for table in DATA_TABLES:
            got = writer.count_rows(table, run_id, export_id)
            if got != counts[table]:
                raise ExportError("verify", "%s holds %d rows of this export, expected %d" % (table, got, counts[table]))
        stage = "commit"
        writer.load_rows(T_METADATA, [build_metadata(inp, run_id, export_id, executed_at, "SUCCEEDED", None, counts, trigger)], "%s-%s" % (export_id, T_METADATA))
        if writer.count_rows(T_METADATA, run_id, export_id) != 1:
            raise ExportError("commit", "the commit marker was not found after writing it")
    except Exception as e:
        detail = e.detail if isinstance(e, ExportError) else scrub(f"{type(e).__name__}: {e}")[:300]
        try:                                         # best effort: record the failure; the rows of this export_id stay invisible because no SUCCEEDED row exists for it
            writer.load_rows(T_METADATA, [build_metadata(inp, run_id, export_id, executed_at, "FAILED", "%s: %s" % (stage, detail), counts, trigger)], "%s-%s-failed" % (export_id, T_METADATA))
        except Exception:
            pass
        raise ExportError(stage, detail)
    return PublishResult(run_id, export_id, "PUBLISHED", counts, list(ALL_TABLES), dest)


def views_sql() -> str:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard", "views.sql"), encoding="utf-8") as f:
        return f.read()
