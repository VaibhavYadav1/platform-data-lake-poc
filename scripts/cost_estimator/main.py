"""BigQuery Future Cost Estimator (POC F).

Estimates what BigQuery will cost for the usage you EXPECT, using current public list prices from the Cloud Billing Catalog API.
It does not read existing jobs, usage or billing, and it creates, changes and deletes nothing in Google Cloud.

  python scripts/cost_estimator/main.py estimate --storage-size 5 --storage-unit TB \\
      --queries-per-day 200 --operating-days 22 --query-size 50 --query-unit GB
  python scripts/cost_estimator/main.py estimate --config scripts/cost_estimator/example_usage.json --out-dir cost_report
  python scripts/cost_estimator/main.py prices --region us-central1
  python scripts/cost_estimator/main.py forecast --from-actual --days 12 --scenario baseline          (actual usage, read-only)
  python scripts/cost_estimator/main.py forecast --from-actual --days 12 --export-bigquery            (also publish to the reporting dataset)

Credentials (never in source or arguments): set GCP_BILLING_API_KEY to an API key for the Cloud Billing API, or sign in with
'gcloud auth application-default login' (optionally set GCP_QUOTA_PROJECT).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dashboard_export as de  # noqa: E402
import dashboard_html as dh  # noqa: E402
import forecast as fc  # noqa: E402
import report_generator as rg  # noqa: E402
import usage_analytics as ua  # noqa: E402
import usage_extract as ux  # noqa: E402
from config import CURRENCY, DEFAULT_REGION  # noqa: E402
from cost_calculator import estimate_future, n  # noqa: E402
from pricing_api import RULES, CatalogClient, PriceBook, PricingError  # noqa: E402
from usage_inputs import InputError, parse_inputs  # noqa: E402


def make_client() -> CatalogClient:
    return CatalogClient()          # reads GCP_BILLING_API_KEY / GCP_QUOTA_PROJECT from the environment; tests replace this


def make_runner(project: str, location: str):
    return ux.BigQueryRunner(project, location)     # read-only BigQuery access; tests replace this


def make_reporting_writer(project: str, location: str, dataset: str):
    return de.BigQueryWriter(project, dataset, location)     # appends to the reporting dataset (it must already exist); tests replace this


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _set(section: dict, key: str, value) -> None:
    if value is not None:
        section[key] = value


def raw_from_flags(a) -> dict:
    """Turns command-line flags into the same dict a JSON file holds. Only the components the user asked for are created."""
    raw: dict = {}
    _set(raw, "region", a.region)
    st: dict = {}
    _set(st, "size", a.storage_size); _set(st, "unit", a.storage_unit); _set(st, "duration_months", a.storage_months)
    _set(st, "billing_model", a.storage_model); _set(st, "free_gib_already_used", a.storage_free_gib_used)
    if st:
        raw["storage"] = st
    q: dict = {}
    _set(q, "per_day", a.queries_per_day); _set(q, "per_month", a.queries_per_month); _set(q, "operating_days", a.operating_days)
    _set(q, "avg_data_per_query", a.query_size); _set(q, "unit", a.query_unit); _set(q, "tables_per_query", a.tables_per_query)
    _set(q, "free_tib_already_used", a.on_demand_free_tib_used)
    if q:
        raw["queries"] = q
    e: dict = {}
    _set(e, "slots", a.enterprise_slots); _set(e, "mode", a.enterprise_mode); _set(e, "hours_per_day", a.enterprise_hours_per_day)
    _set(e, "days_per_month", a.enterprise_days_per_month); _set(e, "autoscale_utilization", a.enterprise_utilization)
    if e or a.enterprise:
        e["enabled"] = True
        raw["enterprise"] = e
    b: dict = {}
    _set(b, "capacity", a.bi_capacity); _set(b, "unit", a.bi_unit); _set(b, "hours_per_day", a.bi_hours_per_day); _set(b, "days_per_month", a.bi_days_per_month)
    if b or a.bi_engine:
        b["enabled"] = True
        raw["bi_engine"] = b
    sm: dict = {}
    _set(sm, "size_per_month", a.streaming_size); _set(sm, "unit", a.streaming_unit)
    if sm:
        raw["streaming"] = sm
    sa: dict = {}
    _set(sa, "size_per_month", a.storage_api_size); _set(sa, "unit", a.storage_api_unit); _set(sa, "free_gib_already_used", a.storage_api_free_gib_used)
    if sa:
        raw["storage_api"] = sa
    return raw


def merge(base: dict, over: dict) -> dict:
    """Flags win over the file, field by field. A monthly query count replaces a daily one (and the reverse)."""
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            section = out[k]
            if k == "queries":
                if "per_month" in v:
                    section.pop("per_day", None); section.pop("operating_days", None)
                if "per_day" in v:
                    section.pop("per_month", None)
            section.update(v)
        else:
            out[k] = v
    return out


def load_raw(a) -> dict:
    raw: dict = {}
    if a.config:
        try:
            with open(a.config, encoding="utf-8") as f:
                raw = json.load(f)
        except OSError as e:
            raise InputError("cannot read %s: %s" % (a.config, e.strerror))
        except ValueError as e:
            raise InputError("%s is not valid JSON: %s" % (a.config, e))
        if not isinstance(raw, dict):
            raise InputError("%s must hold a JSON object" % a.config)
    return merge(raw, raw_from_flags(a))


def cmd_estimate(a) -> int:
    usage = parse_inputs(load_raw(a))
    book = PriceBook.from_catalog(make_client(), usage.region, usage.price_keys())
    report = rg.build_report(estimate_future(book, usage), book)
    if a.out_dir:
        for p in rg.write_outputs(report, a.out_dir):
            print("wrote", p, file=sys.stderr)
    print(json.dumps(report, indent=2) if a.format == "json" else rg.render_markdown(report))
    return 0


def _check_forecast_args(a) -> None:
    """Bad options become a clear message (exit 2), never a traceback and never a silently wrong forecast (a negative 'already used' allowance would enlarge the free tier)."""
    if a.days < 1:
        raise InputError("--days must be at least 1, got %d" % a.days)
    if a.end:
        try:
            date.fromisoformat(a.end)
        except ValueError:
            raise InputError("--end must be YYYY-MM-DD, got %r" % a.end)
    if a.horizon < 1:
        raise InputError("--horizon must be at least 1 month, got %d" % a.horizon)
    if a.spike_factor <= 0:
        raise InputError("--spike-factor must be greater than zero, got %g" % a.spike_factor)
    if not 1 <= a.preliminary_below <= a.representative_from:
        raise InputError("--preliminary-below (%d) must be at least 1 and not above --representative-from (%d)" % (a.preliminary_below, a.representative_from))
    for flag, v in (("--on-demand-free-tib-used", a.on_demand_free_tib_used), ("--storage-free-gib-used", a.storage_free_gib_used),
                    ("--storage-growth-gib-per-month", a.storage_growth_gib_per_month)):
        if v is not None and v < 0:
            raise InputError("%s must not be negative, got %g" % (flag, v))
    try:
        re.compile(a.pipeline_pattern)
    except re.error as e:
        raise InputError("--pipeline-pattern is not a valid regular expression: %s" % e)
    if a.export_bigquery and a.export_dry_run:
        raise InputError("give either --export-bigquery (writes to BigQuery) or --export-dry-run (local files only), not both")
    if a.run_id:
        if not (a.export_bigquery or a.export_dry_run):
            raise InputError("--run-id is only used with --export-bigquery or --export-dry-run")
        try:
            de.check_run_id(a.run_id)
        except de.ExportError as e:
            raise InputError(e.detail)


def cmd_forecast(a) -> int:
    """Forecast from ACTUAL usage: extract (read-only), analyse, price each future month with the existing calculator."""
    _check_forecast_args(a)
    executed_at = now_utc()
    scenarios = fc.build_scenarios(a.scenario, a.custom_growth, a.scenarios_file)
    if a.usage_file:
        try:
            with open(a.usage_file, encoding="utf-8") as f:
                data = ux.from_dict(json.load(f))
        except (OSError, ValueError, KeyError) as e:
            raise InputError("cannot read usage file %s: %s" % (a.usage_file, e))
    else:
        data = ux.extract(make_runner(a.project, a.location), a.project, a.location, days=a.days, end=date.fromisoformat(a.end) if a.end else None,
                          billing_table=None if a.no_billing else a.billing_table, with_storage=not a.no_storage)
    if a.save_usage:
        with open(a.save_usage, "w", encoding="utf-8") as f:
            json.dump(ux.to_dict(data), f, default=ux._enc)
        print("wrote", a.save_usage, file=sys.stderr)
    profiles = {p: ua.build_baseline(data, p, a.denominator, a.exclude_spikes, a.spike_factor, a.pipeline_pattern) for p in ("all", "pipeline")}
    base = profiles[a.source]
    if base.totals["billed_queries"] == 0:
        raise InputError("no query billed any bytes in %s to %s for the '%s' profile: there is nothing to base a forecast on" % (base.start, base.end, a.source))
    suff = ua.sufficiency(base.observed_days, a.preliminary_below, a.representative_from)
    book = PriceBook.from_catalog(make_client(), (a.region or data.location).lower(), fc.PRICE_KEYS)
    start_month = None
    if a.start_month:
        try:
            start_month = date.fromisoformat(a.start_month + "-01")
        except ValueError:
            raise InputError("--start-month must be YYYY-MM, got %r" % a.start_month)
    query_free_tier = a.free_tier == "enabled"
    if not query_free_tier and a.on_demand_free_tib_used:
        print("warning: --on-demand-free-tib-used is ignored with --free-tier disabled (the allowance is assumed already exhausted)", file=sys.stderr)
    storage_bytes = data.storage.total_bytes if data.storage else 0.0
    kw = dict(mode=a.growth_mode, months=a.horizon, start_month=start_month, storage_growth_gib_per_month=a.storage_growth_gib_per_month,
              free_tib_already_used=a.on_demand_free_tib_used or 0.0, free_gib_already_used=a.storage_free_gib_used or 0.0)
    forecasts = fc.forecast_all(book, base, storage_bytes, scenarios, query_free_tier=query_free_tier, **kw)
    options = {"days": a.days, "end": a.end, "source": a.source, "denominator": a.denominator, "exclude_spikes": a.exclude_spikes, "spike_factor": a.spike_factor,
               "growth_mode": a.growth_mode, "scenarios": scenarios, "horizon_months": a.horizon, "storage_growth_gib_per_month": a.storage_growth_gib_per_month,
               "pipeline_pattern": a.pipeline_pattern, "query_free_tier": query_free_tier, "free_tib_already_used_ignored": (not query_free_tier) and bool(a.on_demand_free_tib_used),
               "free_tib_already_used": (a.on_demand_free_tib_used or 0.0) if query_free_tier else 0.0}
    report = rg.build_forecast_report(data, profiles, a.source, forecasts, fc.compare_actual(book, data), book, options, suff, ua.slot_summary(data.slots, base.start, data.end))
    if a.out_dir:
        for p in rg.write_forecast_outputs(report, a.out_dir):
            print("wrote", p, file=sys.stderr)
    print(json.dumps(report, indent=2, default=str) if a.format == "json" else rg.render_forecast_markdown(report))
    if a.export_bigquery or a.export_dry_run:
        # The forecast above is already printed: an export problem must never hide it. The exporter only reshapes finished results; the other free-tier mode is
        # calculated here, by the existing forecast engine, so the dashboard can compare the two.
        both = forecasts if a.export_single_free_tier_mode else forecasts + fc.forecast_all(book, base, storage_bytes, scenarios, query_free_tier=not query_free_tier, **kw)
        return _export(a, de.ExportInput(report, data, profiles, both), executed_at)
    return 0


def _export(a, inp, executed_at) -> int:
    run_id = a.run_id or de.run_id_from_environment() or de.new_run_id(executed_at)
    trigger = "cloud_run_job" if os.environ.get("CLOUD_RUN_JOB") else "manual"
    try:
        if a.export_dry_run:
            out = os.path.join(a.out_dir or ".", "dashboard_records")
            writer = de.JsonlWriter(out)
        else:
            writer = make_reporting_writer(a.reporting_project or a.project, a.location, a.reporting_dataset)
        res = de.publish(writer, inp, run_id, executed_at, trigger)
    except de.ExportError as e:
        print("error: export failed at %s: %s" % (e.stage, e.detail), file=sys.stderr)
        print("The forecast above was calculated and printed; nothing from this export is visible in the dashboard.", file=sys.stderr)
        return 3
    except ux.ExtractionError as e:
        print("error: export failed at setup: %s" % e, file=sys.stderr)
        return 3
    if res.status == "ALREADY_PUBLISHED":
        print("run %s was already published (export %s): nothing was written, so no duplicates" % (res.run_id, res.export_id), file=sys.stderr)
        return 0
    where = res.destination
    print("%s run_id=%s export_id=%s -> %s" % ("dry run:" if a.export_dry_run else "exported:", res.run_id, res.export_id, where), file=sys.stderr)
    for t in de.ALL_TABLES:
        print("  %-42s %5d row(s)%s" % (t, res.counts.get(t, 1 if t == de.T_METADATA else 0), "  (verified)" if not a.export_dry_run else ""), file=sys.stderr)
    return 0


def cmd_reporting_ddl(a) -> int:
    print(de.views_sql() if a.views else de.ddl_sql(a.project, a.reporting_dataset, a.location))
    return 0


def cmd_dashboard_html(a) -> int:
    """Write a self-contained HTML dashboard from the reporting views (read-only SELECTs). Nothing is written to Google Cloud."""
    if a.data_json:
        try:
            with open(a.data_json, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise InputError("cannot read %s: %s" % (a.data_json, e))
    else:
        try:
            data = dh.fetch(make_runner(a.project, a.location), a.project, a.reporting_dataset)
        except ux.ExtractionError:
            raise
        except Exception as e:
            raise ux.ExtractionError("reporting views (%s.%s)" % (a.project, a.reporting_dataset), "%s: %s" % (type(e).__name__, str(e)[:240]))
    if a.save_data:
        with open(a.save_data, "w", encoding="utf-8") as f:
            json.dump(data, f, default=dh._enc)
        print("wrote", a.save_data, file=sys.stderr)
    html = dh.render(data, now_utc().isoformat(timespec="seconds"), a.project, a.reporting_dataset)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(html)
    print("wrote %s (%s KiB): %d run(s), %s rows read from %d views" % (a.out, n(len(html.encode("utf-8")) / 1024, 0), len(data.get("v_runs", [])),
                                                                         "{:,}".format(sum(len(v) for v in data.values())), len(data)), file=sys.stderr)
    if not data.get("v_runs"):
        print("warning: the reporting views hold no completed run, so the page will say there is nothing to show", file=sys.stderr)
    return 0


def cmd_prices(a) -> int:
    book = PriceBook.from_catalog(make_client(), (a.region or DEFAULT_REGION).lower(), list(RULES))
    print("Region %s. Retrieved %s from %s. Public list prices in %s." % (book.region, book.fetched_at, book.source, CURRENCY))
    for key, p in book.prices.items():
        print("%-26s %-15s %-66s per %-8s tiers %s  aggregation %s/%s  effective %s" % (
            key, p.sku_id, p.description[:66], p.usage_unit, [(t[0], t[1]) for t in p.tiers], p.aggregation_level, p.aggregation_interval, p.effective_time))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("estimate", help="estimate the future monthly and annual BigQuery cost of the usage you expect")
    p.add_argument("--config", help="JSON file with the expected usage (see example_usage.json); flags override it")
    p.add_argument("--region", help="pricing region (default %s)" % DEFAULT_REGION)
    p.add_argument("--out-dir", help="also write estimate.md and estimate.json here")
    p.add_argument("--format", choices=["markdown", "json"], default="markdown")
    g = p.add_argument_group("storage")
    g.add_argument("--storage-size", type=float); g.add_argument("--storage-unit", help="required with --storage-size: KB MB GB TB PB (decimal) or KiB MiB GiB TiB PiB (binary)")
    g.add_argument("--storage-months", type=float, help="months the data is stored (default 1)")
    g.add_argument("--storage-model", choices=["logical", "physical"], help="billing model the size is expressed in (default logical)")
    g.add_argument("--storage-free-gib-used", type=float, help="free storage already used this month by other usage on the billing account")
    g = p.add_argument_group("on-demand queries")
    g.add_argument("--queries-per-day", type=float); g.add_argument("--queries-per-month", type=float)
    g.add_argument("--operating-days", type=float, help="days a month the queries run (with --queries-per-day; default 30)")
    g.add_argument("--query-size", type=float, help="average data processed per query"); g.add_argument("--query-unit", help="unit of --query-size (required)")
    g.add_argument("--tables-per-query", type=float, help="tables each query references: the 10 MiB minimum applies per table (default 1)")
    g.add_argument("--on-demand-free-tib-used", type=float, help="free query TiB already used this month by other usage on the billing account")
    g = p.add_argument_group("Enterprise Edition (optional)")
    g.add_argument("--enterprise", action="store_true", help="include Enterprise Edition")
    g.add_argument("--enterprise-slots", type=float); g.add_argument("--enterprise-mode", choices=["baseline", "autoscale"])
    g.add_argument("--enterprise-hours-per-day", type=float); g.add_argument("--enterprise-days-per-month", type=float)
    g.add_argument("--enterprise-utilization", type=float, help="autoscale only: share of operating time the slots are scaled up (0 to 1, default 1)")
    g = p.add_argument_group("BI Engine (optional)")
    g.add_argument("--bi-engine", action="store_true", help="include BI Engine")
    g.add_argument("--bi-capacity", type=float); g.add_argument("--bi-unit", help="unit of --bi-capacity (required)")
    g.add_argument("--bi-hours-per-day", type=float); g.add_argument("--bi-days-per-month", type=float)
    g = p.add_argument_group("streaming inserts, legacy insertAll (optional)")
    g.add_argument("--streaming-size", type=float, help="data streamed per month"); g.add_argument("--streaming-unit", help="unit of --streaming-size (required)")
    g = p.add_argument_group("Storage Write API (optional)")
    g.add_argument("--storage-api-size", type=float, help="data written per month"); g.add_argument("--storage-api-unit", help="unit of --storage-api-size (required)")
    g.add_argument("--storage-api-free-gib-used", type=float, help="free Storage Write API GiB already used this month by other usage on the billing account")
    p.set_defaults(fn=cmd_estimate)

    p = sub.add_parser("forecast", help="forecast the monthly, quarterly and yearly BigQuery cost from ACTUAL usage read from the project (read-only)",
                       description="Reads query history (INFORMATION_SCHEMA), current storage (__TABLES__) and the billing export, builds a baseline, and prices each future month.")
    p.add_argument("--from-actual", action="store_true", help="use actual usage (the only mode of this command; accepted for clarity)")
    g = p.add_argument_group("history")
    g.add_argument("--days", type=int, default=30, help="complete UTC days of history to read, ending yesterday (default 30; the project may hold fewer)")
    g.add_argument("--end", help="last day of the window, YYYY-MM-DD (default yesterday)")
    g.add_argument("--source", choices=["all", "pipeline"], default="all", help="baseline from every identity, or only service accounts (default all)")
    g.add_argument("--pipeline-pattern", default=ua.PIPELINE_PATTERN, help="regex of identities that count as pipeline (default: service accounts)")
    g.add_argument("--denominator", choices=["calendar", "active"], default="calendar", help="average over every calendar day (default) or only days with activity")
    g.add_argument("--exclude-spikes", action="store_true", help="leave spike days out of the baseline (they are always listed)")
    g.add_argument("--spike-factor", type=float, default=ua.SPIKE_FACTOR, help="a spike is bytes billed above this multiple of the active-day median (default %g)" % ua.SPIKE_FACTOR)
    g.add_argument("--preliminary-below", type=int, default=ua.PRELIMINARY_BELOW_DAYS, help="fewer observed days than this is 'preliminary' (default %d)" % ua.PRELIMINARY_BELOW_DAYS)
    g.add_argument("--representative-from", type=int, default=ua.REPRESENTATIVE_FROM_DAYS, help="this many days or more is 'more representative' (default %d)" % ua.REPRESENTATIVE_FROM_DAYS)
    g = p.add_argument_group("forecast")
    g.add_argument("--scenario", action="append", help="baseline, moderate, high, custom, or all (repeatable; default all)")
    g.add_argument("--custom-growth", type=float, help="adds the 'custom' scenario with this growth percentage")
    g.add_argument("--scenarios-file", help="JSON {name: growth percent} replacing the default scenarios (baseline 0, moderate 20, high 50)")
    g.add_argument("--growth-mode", choices=list(fc.GROWTH_MODES), default="step", help="step: a one-time uplift in every month (default); compound: the percentage is a monthly rate")
    g.add_argument("--horizon", type=int, default=12, help="months to forecast (default 12; totals for 1, 3, 6 and 12 months where covered)")
    g.add_argument("--start-month", help="first forecast month, YYYY-MM (default: next month)")
    g.add_argument("--storage-growth-gib-per-month", type=float, default=0.0, help="assumed linear storage growth, GiB a month (default 0)")
    g.add_argument("--free-tier", choices=["enabled", "disabled"], default="enabled",
                   help="query free tier: enabled (default) applies the 1 TiB monthly allowance to each forecast month; disabled assumes it is already exhausted and bills every byte at the list rate. Storage is unaffected")
    g.add_argument("--on-demand-free-tib-used", type=float, help="free query TiB each month already used by other usage on the billing account (ignored with --free-tier disabled)")
    g.add_argument("--storage-free-gib-used", type=float, help="free storage already used each month by other usage on the billing account")
    g = p.add_argument_group("sources")
    g.add_argument("--project", default=ux.DEFAULT_PROJECT); g.add_argument("--location", default=ux.DEFAULT_LOCATION)
    g.add_argument("--region", help="pricing region (default: the location)")
    g.add_argument("--billing-table", default=ux.DEFAULT_BILLING_TABLE); g.add_argument("--no-billing", action="store_true", help="do not read the billing export")
    g.add_argument("--no-storage", action="store_true", help="do not read current storage")
    g.add_argument("--usage-file", help="use a saved extraction instead of reading GCP (offline, reproducible; its own window is used, so --days and --end are ignored)")
    g.add_argument("--save-usage", help="save what was extracted to this JSON file")
    p.add_argument("--out-dir", help="also write forecast.md and forecast.json here")
    p.add_argument("--format", choices=["markdown", "json"], default="markdown")
    g = p.add_argument_group("dashboard export (optional; the forecast works without it)")
    g.add_argument("--export-bigquery", action="store_true",
                   help="after the forecast, append the results to the BigQuery reporting dataset for Looker Studio. The dataset and tables must already exist: this never creates them")
    g.add_argument("--export-dry-run", action="store_true", help="build and validate the dashboard records and write them as JSON lines under <out-dir>/dashboard_records, without touching BigQuery")
    g.add_argument("--reporting-dataset", default=de.DEFAULT_DATASET, help="reporting dataset (default %s)" % de.DEFAULT_DATASET)
    g.add_argument("--reporting-project", help="project of the reporting dataset (default: --project)")
    g.add_argument("--run-id", help="run id to publish under (default: a new one, or the Cloud Run execution name). Publishing a run id that is already published is a no-op")
    g.add_argument("--export-single-free-tier-mode", action="store_true",
                   help="export only the selected --free-tier mode (by default both modes are exported so the dashboard can compare them)")
    p.set_defaults(fn=cmd_forecast)

    p = sub.add_parser("reporting-ddl", help="print the SQL that creates the reporting dataset and tables (or, with --views, the dashboard views). Prints only: nothing is run")
    p.add_argument("--project", default=ux.DEFAULT_PROJECT); p.add_argument("--location", default=ux.DEFAULT_LOCATION)
    p.add_argument("--reporting-dataset", default=de.DEFAULT_DATASET)
    p.add_argument("--views", action="store_true", help="print dashboard/views.sql instead")
    p.set_defaults(fn=cmd_reporting_ddl)

    p = sub.add_parser("dashboard-html", help="generate a self-contained HTML dashboard from the reporting views (read-only; the file opens offline)")
    p.add_argument("--out", default=os.path.join("cost_report", "cost_dashboard.html"), help="HTML file to write (default cost_report/cost_dashboard.html)")
    p.add_argument("--project", default=ux.DEFAULT_PROJECT); p.add_argument("--location", default=ux.DEFAULT_LOCATION)
    p.add_argument("--reporting-dataset", default=de.DEFAULT_DATASET)
    p.add_argument("--data-json", help="build the page from rows saved earlier with --save-data instead of reading BigQuery")
    p.add_argument("--save-data", help="also save the rows read from the views to this JSON file")
    p.set_defaults(fn=cmd_dashboard_html)

    p = sub.add_parser("prices", help="print the BigQuery prices the Catalog API returns for a region")
    p.add_argument("--region", help="default %s" % DEFAULT_REGION)
    p.set_defaults(fn=cmd_prices)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (InputError, PricingError, ux.ExtractionError, fc.ForecastError, de.ExportError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
