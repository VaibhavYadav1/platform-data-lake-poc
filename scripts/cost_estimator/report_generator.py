"""The Estimated Future Cost report: Markdown for people, JSON for programs.

The report never shows an actual or historical cost. It keeps three things apart: what the user provided (inputs and assumptions),
what the Catalog API returned (prices), and what was calculated from the two.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, is_dataclass

from config import LABEL
from cost_calculator import FutureEstimate, n
from pricing_api import PriceBook
from usage_inputs import UsageInputs


def money(x, cur: str = "USD") -> str:
    return "N/A (not requested)" if x is None else "%s %s" % (n(x, 2), cur)


def describe_inputs(u: UsageInputs) -> dict:
    """The user's own inputs, as text, grouped by component."""
    out = {"Region": [("Pricing region", u.region)]}
    if u.storage:
        s = u.storage
        out["BigQuery Storage"] = [("Expected data stored", s.size_text), ("Storage duration", "%s month(s)" % n(s.duration_months, 2)), ("Billing model", s.billing_model.lower()),
                                   ("Free storage already used this month elsewhere on the account", "%s GiB-months" % n(s.free_gib_already_used, 2))]
    if u.queries:
        q = u.queries
        out["On-Demand Query Processing"] = [("Query volume", q.basis_text), ("Average data processed per query", q.avg_text), ("Tables referenced per query", str(q.tables_per_query)),
                                             ("Free query volume already used this month elsewhere on the account", "%s TiB" % n(q.free_tib_already_used, 2))]
    if u.enterprise:
        e = u.enterprise
        rows = [("Mode", e.mode), ("Slot capacity", n(e.slots, 0)), ("Operating hours per day", n(e.hours_per_day, 2)), ("Operating days per month", n(e.days_per_month, 2))]
        if e.mode == "autoscale":
            rows.append(("Autoscale utilization (share of operating time scaled up)", n(e.autoscale_utilization, 2)))
        out["Enterprise Edition"] = rows
    if u.bi_engine:
        b = u.bi_engine
        out["BI Engine"] = [("Capacity", b.capacity_text), ("Operating hours per day", n(b.hours_per_day, 2)), ("Operating days per month", n(b.days_per_month, 2))]
    if u.streaming:
        out["Streaming Inserts (legacy insertAll)"] = [("Data streamed per month", u.streaming.size_text)]
    if u.storage_api:
        out["Storage Write API"] = [("Data written per month", u.storage_api.size_text),
                                    ("Free GiB already used this month elsewhere on the account", n(u.storage_api.free_gib_already_used, 2))]
    return out


def _plain(o):
    if is_dataclass(o):
        return {k: _plain(v) for k, v in asdict(o).items()}
    if isinstance(o, dict):
        return {str(k): _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    return o


def build_report(est: FutureEstimate, book: PriceBook) -> dict:
    rates = []
    for c in est.components:
        for key in c.rate_keys:
            p = book.get(key)
            rates.append({"component": c.name, "key": key, "sku_id": p.sku_id, "description": p.description, "unit": p.usage_unit, "tiers": [list(t) for t in p.tiers],
                          "aggregation": "%s/%s" % (p.aggregation_level, p.aggregation_interval), "effective_time": p.effective_time, "currency": p.currency})
    return {
        "label": LABEL, "region": est.region, "currency": est.currency,
        "prices": {"source": est.price_source, "retrieved_at": est.prices_fetched_at, "retrieved_date": est.prices_fetched_at[:10], "kind": "public list prices", "rates": rates},
        "inputs_provided_by_user": {k: [list(r) for r in v] for k, v in describe_inputs(est.usage).items()},
        "components": [{"key": c.key, "name": c.name, "requested": c.requested, "monthly_cost": c.monthly_cost, "annual_cost": c.annual_cost,
                        "consumption": [list(x) for x in c.consumption], "calculation": c.calculation, "notes": c.notes} for c in est.components],
        "total": {"monthly": est.monthly_total, "annual": est.annual_total},
        "assumptions": est.assumptions, "warnings": est.warnings}


def render_markdown(r: dict) -> str:
    cur = r["currency"] or "USD"
    L = ["# Estimated Future Cost: BigQuery", "",
         "**%s.** This is a projection from the usage you expect and current public list prices. It is not an actual cost and not a historical cost." % r["label"], "",
         "- Pricing region: **%s**" % r["region"],
         "- Pricing retrieved: **%s** (%s) from %s" % (r["prices"]["retrieved_date"], r["prices"]["retrieved_at"], r["prices"]["source"]),
         "- These are **public list prices**; negotiated or contract prices are not included.", "",
         "## Cost breakdown", "", "| Component | Estimated Monthly Cost | Estimated Annual Cost |", "|---|---:|---:|"]
    for c in r["components"]:
        L.append("| %s | %s | %s |" % (c["name"], money(c["monthly_cost"], cur), money(c["annual_cost"], cur)))
    L += ["| **Total Estimated Monthly Cost** | **%s** | |" % money(r["total"]["monthly"], cur), "| **Total Estimated Annual Cost** | | **%s** |" % money(r["total"]["annual"], cur), "",
          "Estimated annual cost: **%s** (12 x the estimated monthly cost)." % money(r["total"]["annual"], cur), ""]

    L += ["## Expected resource consumption", "", "Calculated from your inputs.", ""]
    for c in r["components"]:
        if c["requested"]:
            L += ["**%s**" % c["name"], ""] + ["- %s: %s" % (a, b) for a, b in c["consumption"]] + [""]

    L += ["## Pricing rates retrieved from the API", "", "Retrieved %s from the Cloud Billing Catalog API, region `%s`. Prices are in %s." % (r["prices"]["retrieved_date"], r["region"], cur), ""]
    if r["prices"]["rates"]:
        L += ["| Component | SKU | Description | Unit | Tiers (from usage, price) | Aggregation | Effective |", "|---|---|---|---|---|---|---|"]
        for p in r["prices"]["rates"]:
            L.append("| %s | %s | %s | %s | %s | %s | %s |" % (p["component"], p["sku_id"], p["description"], p["unit"], "; ".join("from %g: %g" % (t[0], t[1]) for t in p["tiers"]),
                                                              p["aggregation"], p["effective_time"] or ""))
        L.append("")
    else:
        L += ["No price was needed.", ""]

    L += ["## Inputs you provided (your assumptions)", ""]
    for group, rows in r["inputs_provided_by_user"].items():
        L += ["**%s**" % group, ""] + ["- %s: %s" % (a, b) for a, b in rows] + [""]

    L += ["## Calculation details", ""]
    for c in r["components"]:
        if c["requested"]:
            L += ["**%s**" % c["name"], ""] + ["%d. %s" % (i, s) for i, s in enumerate(c["calculation"], 1)] + [""]
            L += ["Notes:"] + ["- " + x for x in c["notes"]] + [""]
    L += ["## Assumptions", ""] + ["- " + a for a in r["assumptions"]] + [""]
    if r["warnings"]:
        L += ["## Warnings", ""] + ["- " + w for w in r["warnings"]] + [""]
    return "\n".join(L)


def write_outputs(report: dict, out_dir: str) -> list:
    os.makedirs(out_dir, exist_ok=True)
    paths = []
    for name, text in (("estimate.md", render_markdown(report)), ("estimate.json", json.dumps(report, indent=2))):
        p = os.path.join(out_dir, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        paths.append(p)
    return paths


# ================================================================ forecast from actual usage (added; the functions above are unchanged)

FORECAST_LABEL = "FORECAST FROM ACTUAL USAGE (ESTIMATED, PUBLIC LIST PRICES)"


def fmt_bytes(b) -> str:
    b = float(b or 0)
    for unit, size in (("TiB", 2 ** 40), ("GiB", 2 ** 30), ("MiB", 2 ** 20), ("KiB", 2 ** 10)):
        if abs(b) >= size:
            return "%s %s" % (n(b / size, 2), unit)
    return "%s B" % n(b, 0)


def usd(x) -> str:
    return "N/A" if x is None else "%s USD" % n(x, 4)


def _metric_dict(m) -> dict:
    return {"mean": m.mean, "mean_calendar_days": m.mean_calendar, "mean_active_days": m.mean_active, "median": m.median, "peak": m.peak, "p95": m.p95}


def profile_dict(b) -> dict:
    return {"profile": b.profile, "denominator": b.denominator, "window": [str(b.start), str(b.end)], "observed_calendar_days": b.observed_days, "active_days": b.active_days,
            "days_in_statistics": b.days_used, "metrics": {k: _metric_dict(v) for k, v in b.metrics.items()}, "window_totals": b.totals,
            "spikes": [{"day": str(s.day), "bytes_billed": s.bytes_billed, "times_active_day_median": s.times_median, "excluded_from_baseline": s.excluded} for s in b.spikes],
            "spike_rule": "bytes billed above %.1f x the median of active days (%s)" % (b.spike_factor, fmt_bytes(b.spike_reference_bytes)),
            "query_types": [{"statement_type": t, "queries": q, "bytes_billed": by} for t, q, by in b.statement_types],
            "identities": [{"name": nm, "class": c, "queries": q, "bytes_billed": by} for nm, c, q, by in b.identities], "notes": b.notes}


def growth_method(mode: str) -> str:
    return ("one-time step: every forecast month's usage = the baseline x (1 + g)" if mode == "step"
            else "compounding: month n's usage = the baseline x (1 + g)^n, g being a monthly rate")


def _with_reference(compare: dict, scenarios: list) -> dict:
    """Figure D: the first forecast month of the baseline scenario (else the first scenario), in the selected free-tier mode."""
    if not scenarios or not scenarios[0].months:
        return compare
    s = next((x for x in scenarios if x.name == "baseline"), scenarios[0])
    m = s.months[0]
    ref = {"scenario": s.name, "month": m.month, "days": m.days, "free_tier_mode": "enabled" if s.query_free_tier else "disabled", "bytes_billed": m.bytes_billed,
           "query_cost_before_free": m.query_cost_before_free, "free_tier_deduction": m.free_tier_deduction, "query_cost": m.query_cost, "storage_cost": m.storage_cost, "total": m.total}
    return {**compare, "forecast_reference": ref}


def build_forecast_report(data, baselines: dict, selected: str, scenarios: list, compare: dict, book, options: dict, suff: tuple, slots: dict | None) -> dict:
    rates = []
    for key in ("analysis", "storage_active_logical"):
        p = book.get(key)
        rates.append({"key": key, "sku_id": p.sku_id, "description": p.description, "unit": p.usage_unit, "tiers": [list(t) for t in p.tiers],
                      "aggregation": "%s/%s" % (p.aggregation_level, p.aggregation_interval), "effective_time": p.effective_time, "currency": p.currency})
    sel = baselines[selected]
    storage = None
    if data.storage:
        storage = {"kind": "CURRENT SNAPSHOT (dataset.__TABLES__), not a historical average", "taken_at": data.storage.taken_at, "total_bytes": data.storage.total_bytes,
                   "datasets": [{"dataset": d.dataset, "tables": d.tables, "rows": d.rows, "bytes": d.bytes} for d in sorted(data.storage.datasets, key=lambda d: -d.bytes)],
                   "skipped": [{"dataset": d, "reason": r} for d, r in data.storage.skipped]}
    billing = None
    if data.billing:
        billing = {"first_day": str(data.billing.first_day), "last_day": str(data.billing.last_day), "last_export": data.billing.last_export, "rows": len(data.billing.rows)}
    limitations = list(data.limitations)
    limitations += [
        "Data sufficiency: %s (%d of the observed days had activity)." % (suff[1], sel.active_days),
        "Not forecast: streaming inserts, Storage API, Enterprise Edition and BI Engine. No reservation is configured, and slot-milliseconds are not converted to a reservation price.",
        "Storage is projected from a current snapshot plus an assumed growth; no storage history exists (TABLE_STORAGE is not accessible and __TABLES__ is a snapshot).",
        "The history includes developer activity; compare the 'all' and 'pipeline' profiles. Month-over-month growth cannot be measured from so little data.",
        "Public list prices only: no negotiated rates, credits or taxes. A list-price estimate is not a billed amount."]
    if selected == "pipeline":
        limitations.append("Storage is the whole project's current snapshot: it is not split between pipeline and human use.")
    if sel.denominator == "active":
        limitations.append("Active-day basis: every day of each forecast month is assumed to be as busy as an average active day, which is higher than the calendar-day basis.")
    free_on = all(s.query_free_tier for s in scenarios)
    used = options.get("free_tib_already_used") or 0.0
    mode_text = (("ENABLED: each forecast month gets its own 1 TiB on-demand query allowance, applied independently, so the first TiB of every month is deducted"
                  + ((", less the %s TiB already used each month elsewhere on the billing account." % n(used, 2)) if used else "."))
                 if free_on else
                 "DISABLED: the 1 TiB monthly on-demand query allowance is assumed to be already exhausted before the forecast begins. Nothing is deducted: every byte billed "
                 "is charged at the list rate.")
    return {
        "label": FORECAST_LABEL, "currency": rates[0]["currency"], "region": book.region,
        "free_tier": {"query_free_tier": free_on, "mode": "enabled" if free_on else "disabled", "description": mode_text,
                      "storage": "unchanged in both modes: the first 10 GiB-months of storage each month are free",
                      "ignored_input": "--on-demand-free-tib-used was given and is ignored" if options.get("free_tib_already_used_ignored") else None},
        "prices": {"source": book.source, "retrieved_at": book.fetched_at, "kind": "public list prices", "rates": rates},
        "options": options,
        "historical": {"project": data.project, "location": data.location, "requested_window": [str(data.start), str(data.end)], "observed_window": [str(sel.start), str(sel.end)],
                       "sufficiency": {"label": suff[0], "warning": suff[1]}, "selected_profile": selected,
                       "profiles": {k: profile_dict(v) for k, v in baselines.items()}, "storage": storage, "slots": slots, "billing_export": billing},
        "forecast": {"profile": selected, "denominator": sel.denominator, "scenarios": [
            {"name": s.name, "growth_percent": s.growth * 100.0, "growth_mode": s.mode, "growth_method": growth_method(s.mode),
             "query_free_tier": s.query_free_tier, "free_tier_mode": "enabled" if s.query_free_tier else "disabled",
             "months": [{**m.__dict__, "query_cost_after_free_tier": m.query_cost, "free_tier_mode": "enabled" if s.query_free_tier else "disabled"} for m in s.months],
             "totals": s.totals, "quarters": s.quarters} for s in scenarios]},
        "actual_vs_estimated": _with_reference(compare, scenarios),
        "assumptions": [
            "Usage in each forecast month = the daily baseline x that month's calendar days x the growth factor. The baseline is the %s-day mean of the '%s' profile." % (sel.denominator, selected),
            "Growth 'step' is a one-time uplift applied to every forecast month; 'compound' is a monthly rate applied cumulatively. The mode used is shown per scenario.",
            ("Free tiers are applied once per forecast month (1 TiB of queries, 10 GiB-months of storage), assuming nothing else on the billing account used them unless stated."
             if free_on else
             "Query free tier DISABLED: the allowance is assumed exhausted, so every forecast byte is billed at the list rate. The storage free tier (10 GiB-months a month) still applies."),
            "Query cost uses measured bytes billed (script parents excluded), so the 10 MiB per-query minimum and per-query rounding are already in the figure.",
            "Storage is priced as ACTIVE LOGICAL storage (us-central1 list rate), after its own 10 GiB-month allowance, in both free-tier modes. Long-term storage (a table or partition "
            "untouched for 90 days costs less), physical storage, time travel and fail-safe bytes are not modelled, so storage is an upper bound for unchanging data.",
            "The storage baseline is the CURRENT SNAPSHOT of table sizes at one moment (dataset.__TABLES__), not an average over the history. Any growth in the forecast is an assumption: "
            "the scenario's growth factor applied to the snapshot, plus the assumed linear GiB a month if one was given.",
            "Components that rest on assumptions: storage (snapshot plus assumed growth) and every growth percentage."],
        "limitations": limitations}


def _table(headers: list, rows: list) -> list:
    return ["| " + " | ".join(headers) + " |", "|" + "|".join("---:" if i else "---" for i in range(len(headers))) + "|"] + ["| " + " | ".join(r) + " |" for r in rows]


def render_forecast_markdown(r: dict) -> str:
    h = r["historical"]
    sel = h["profiles"][h["selected_profile"]]
    L = ["# BigQuery cost forecast from actual usage", "", "**%s.** Estimates from measured usage and public list prices. They are not billed amounts." % r["label"], "",
         "- Project `%s`, location `%s`; prices for `%s` in %s, retrieved %s from %s" % (h["project"], h["location"], r["region"], r["currency"], r["prices"]["retrieved_at"][:10], r["prices"]["source"]), "",
         "## Free-tier mode", "", "**Query free tier %s.** %s" % (r["free_tier"]["mode"].upper(), r["free_tier"]["description"].split(": ", 1)[1][:1].upper() + r["free_tier"]["description"].split(": ", 1)[1][1:]),
         "Storage: " + r["free_tier"]["storage"] + "." + ((" Note: " + r["free_tier"]["ignored_input"] + ".") if r["free_tier"]["ignored_input"] else ""), "",
         "## Data sufficiency", "", "**Status: %s.** %s" % (h["sufficiency"]["label"].replace("_", " "), h["sufficiency"]["warning"]), "",
         "## Historical usage summary", "", "- Window requested: %s to %s. Observed from %s (%d calendar days, %d with activity)." % (
             h["requested_window"][0], h["requested_window"][1], sel["window"][0], sel["observed_calendar_days"], sel["active_days"]),
         "- Baseline used for the forecast: **%s** profile, **%s-day** denominator%s." % (h["selected_profile"], sel["denominator"], ", spikes excluded" if r["options"].get("exclude_spikes") else ""), ""]
    rows = []
    for name, p in h["profiles"].items():
        m = p["metrics"]["bytes_billed"]
        rows.append([name + (" (forecast baseline)" if name == h["selected_profile"] else ""), n(p["window_totals"]["queries"], 0), n(p["window_totals"]["billed_queries"], 0),
                     fmt_bytes(m["mean"]), fmt_bytes(m["median"]), fmt_bytes(m["peak"]), fmt_bytes(m["p95"]) if m["p95"] is not None else "n/a (too few days)", fmt_bytes(m["mean_active_days"])])
    L += _table(["Profile", "Queries", "Billed queries", "Mean/day (bytes billed)", "Median/day", "Peak/day", "P95/day", "Mean per active day"], rows) + [""]
    for name, p in h["profiles"].items():
        L += ["**Identities in the '%s' profile** (people are masked): " % name + "; ".join("%s (%s queries, %s)" % (i["name"], n(i["queries"], 0), fmt_bytes(i["bytes_billed"])) for i in p["identities"][:12]) +
              (" ..." if len(p["identities"]) > 12 else ""), ""]
    L += ["**Spike days** in the forecast baseline (%s): " % sel["spike_rule"] + (", ".join("%s (%s, %.1f x)%s" % (s["day"], fmt_bytes(s["bytes_billed"]), s["times_active_day_median"], " excluded" if s["excluded_from_baseline"] else " included") for s in sel["spikes"]) or "none"), ""]
    if sel["notes"]:
        L += ["- " + x for x in sel["notes"]] + [""]
    if h["storage"]:
        s = h["storage"]
        L += ["**Current storage (a snapshot, not a historical average):** %s across %d datasets, taken %s. Forecast storage is this snapshot plus an ASSUMED growth, priced as active logical storage "
              "(long-term and physical storage are not modelled)." % (fmt_bytes(s["total_bytes"]), len(s["datasets"]), s["taken_at"][:19]),
              "Largest: " + ", ".join("%s %s" % (d["dataset"], fmt_bytes(d["bytes"])) for d in s["datasets"][:4]) + ".", ""]
    else:
        L += ["**Current storage:** not available (see limitations).", ""]
    if h["slots"]:
        sl = h["slots"]
        L += ["**Slots (context only, never priced):** %s slot-hours in the window, average %s slots over calendar days, busiest second %s slots." % (n(sl["total_slot_hours"], 2), n(sl["avg_slots_calendar_days"], 4), n(sl["peak_slots"], 1)), ""]

    f = r["forecast"]
    L += ["## Forecast summary", "", "Costs in %s. Query free tier **%s**. 'Query cost before free tier' is bytes billed x the list rate; 'free-tier deduction' is what the allowance took off "
          "(zero when it is disabled); 'query cost after free tier' is the final query figure. Storage is priced the same in both modes. Each total is the sum of its monthly estimates." % (r["currency"], r["free_tier"]["mode"]), ""]
    for s in f["scenarios"]:
        L += ["### Scenario: %s (growth g = %s%%; query free tier %s)" % (s["name"], n(s["growth_percent"], 0), s["free_tier_mode"]), "", "Growth method: " + s["growth_method"] + ".", ""]
        L += _table(["Month", "Days", "Queries", "Bytes billed", "Storage", "Query cost before free tier", "Free-tier deduction", "Query cost after free tier", "Storage cost", "Total"],
                    [[m["month"], str(m["days"]), n(m["queries"], 0), fmt_bytes(m["bytes_billed"]), fmt_bytes(m["storage_bytes"]), usd(m["query_cost_before_free"]),
                      usd(-m["free_tier_deduction"] if m["free_tier_deduction"] else 0.0), usd(m["query_cost"]), usd(m["storage_cost"]), usd(m["total"])] for m in s["months"]]) + [""]
        L += _table(["Horizon (sum of the months)", "Query cost before free tier", "Free-tier deduction", "Query cost after free tier", "Storage cost", "Total"],
                    [["%d month(s)" % t["months"], usd(t["query_cost_before_free"]), usd(-t["free_tier_deduction"] if t["free_tier_deduction"] else 0.0), usd(t["query_cost"]),
                      usd(t["storage_cost"]), usd(t["total"])] for t in s["totals"]]) + [""]
        if s["quarters"]:
            L += _table(["Quarter (sum of its 3 months)", "Query cost before free tier", "Free-tier deduction", "Query cost after free tier", "Storage cost", "Total"],
                        [["Q%d (%s to %s)" % (q["quarter"], q["months"][0], q["months"][-1]), usd(q["query_cost_before_free"]), usd(-q["free_tier_deduction"] if q["free_tier_deduction"] else 0.0),
                          usd(q["query_cost"]), usd(q["storage_cost"]), usd(q["total"])] for q in s["quarters"]]) + [""]
    if len(f["scenarios"]) > 1:
        L += ["### Scenarios side by side", ""]
        hz = sorted({t["months"] for s in f["scenarios"] for t in s["totals"]})
        L += _table(["Scenario"] + ["%d month(s)" % x for x in hz], [[s["name"] + " (%s%%)" % n(s["growth_percent"], 0)] + [usd(next((t["total"] for t in s["totals"] if t["months"] == x), None)) for x in hz] for s in f["scenarios"]]) + [""]

    a = r["actual_vs_estimated"]
    L += ["## Actual versus estimated cost", "",
          "Four different things are shown here. **A** is what Google billed (Cloud Billing export). **B** and **C** are our calculations from INFORMATION_SCHEMA usage at public list prices, "
          "and **D** is the forecast. Calculations are never billed amounts.", ""]
    if not a.get("available"):
        L += ["**WARNING: not available:** %s" % a.get("reason", "no billing data"), ""]
        L += ["- " + x for x in a.get("notes", [])] + ([""] if a.get("notes") else [])
    else:
        ac, es, us = a["actual"], a["estimate_usd"], a["usage"]
        q, al = ac["query_processing"], ac["all_bigquery"]
        if a.get("incomplete"):
            L += ["**WARNING: the billing data is incomplete** for this window (see the notes below). The figures cover only the days compared.", ""]
        L += ["Days compared (%d): %s." % (len(a["matched_days"]), ", ".join(a["matched_days"])), ""]
        L += ["### A. Actual billed (Cloud Billing export, %s; USD at %s %s per USD)" % (a["currency"], n(a["rate_per_usd"], 2), a["currency"]), ""]
        L += _table(["", "Gross (%s)" % a["currency"], "Credits (%s)" % a["currency"], "Net (%s)" % a["currency"], "Gross (USD)", "Credits (USD)", "Net (USD)"],
                    [[label, n(b["gross"], 4), n(b["credits"], 4), n(b["net"], 4), usd(b["gross_usd"]), usd(b["credits_usd"]), usd(b["net_usd"])]
                     for label, b in (("Query processing (Analysis SKUs, %s TiB)" % n(q["usage_tib"], 6), q), ("All BigQuery SKUs (queries, storage, streaming, Storage API)", al))]) + [""]
        L += ["### B and C. Estimated query cost (USD, query processing only; calculated, not billed)", ""]
        L += _table(["", "USD"], [["B. Estimated cost BEFORE free tier (bytes billed x list price, no allowance)", usd(es["query_cost_before_free_tier"])],
                                  ["C. Estimated cost AFTER free tier (monthly 1 TiB allowance applied, in date order, to every day of the month)", usd(es["query_cost_after_free_tier"])],
                                  ["For reference: the export's Analysis usage x list price (not a billed amount)", usd(es["export_analysis_usage_at_list_price"])]]) + [""]
        L += ["Bytes billed on those days: INFORMATION_SCHEMA %s, billing export Analysis %s%s." % (
            fmt_bytes(us["bytes_billed_information_schema"]), fmt_bytes(us["bytes_billed_export_analysis"]), (" (%s%% difference)" % n(us["difference_pct"], 1)) if us["difference_pct"] is not None else ""), ""]
        ref = a.get("forecast_reference")
        if ref:
            L += ["### D. Forecast (%s scenario, first forecast month %s, query free tier %s)" % (ref["scenario"], ref["month"], ref["free_tier_mode"]), ""]
            L += _table(["", "USD"], [["Query cost before free tier", usd(ref["query_cost_before_free"])], ["Free-tier deduction", usd(-ref["free_tier_deduction"] if ref["free_tier_deduction"] else 0.0)],
                                      ["Query cost after free tier", usd(ref["query_cost"])], ["Storage cost", usd(ref["storage_cost"])], ["Total", usd(ref["total"])]]) + [""]
        L += ["**How to read these figures**", "",
              "- The export prices usage inside the free tier at zero, so the actual query-processing gross is already *after* the free tier: compare it with **C**, not with **B**.",
              "- **B** is what the same bytes would cost with no allowance. It is a calculation, not something that was billed.",
              "- Credits (for example a promotion that cancelled a charge) are applied after gross. Net = gross + credits, so net is never comparable with a list-price estimate such as B or C.",
              "- B and C cover query processing only. The 'All BigQuery SKUs' row also holds storage, streaming inserts and Storage API, so do not compare it with B or C.",
              "- A, B and C cover the %d day(s) compared. **D** is one forecast month (%s days of usage), so it is larger by scale and must not be compared with them as if it were the same period."
              % (len(a["matched_days"]), ref["days"] if ref else "calendar"), ""]
        L += _table(["Billing SKU", "Usage", "Gross (%s)" % a["currency"], "Credits (%s)" % a["currency"]], [[v["sku"], "%s %s" % (n(v["usage"], 6), v["unit"]), n(v["gross"], 4), n(v["credits"], 4)] for v in ac["skus"]]) + [""]
        L += ["- Warning: " + x for x in a.get("notes", [])] + [""]

    L += ["## Pricing rates retrieved from the API", ""] + _table(["Component", "SKU", "Description", "Unit", "Tiers (from usage, price)", "Aggregation"],
        [[p["key"], p["sku_id"], p["description"], p["unit"], "; ".join("from %g: %g" % (t[0], t[1]) for t in p["tiers"]), p["aggregation"]] for p in r["prices"]["rates"]]) + [""]
    L += ["## Assumptions", ""] + ["- " + x for x in r["assumptions"]] + ["", "## Limitations", ""] + ["- " + x for x in r["limitations"]] + [""]
    return "\n".join(L)


def write_forecast_outputs(report: dict, out_dir: str) -> list:
    os.makedirs(out_dir, exist_ok=True)
    paths = []
    for name, text in (("forecast.md", render_forecast_markdown(report)), ("forecast.json", json.dumps(report, indent=2, default=str))):
        p = os.path.join(out_dir, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        paths.append(p)
    return paths
