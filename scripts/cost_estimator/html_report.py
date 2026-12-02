"""A self-contained, tabbed HTML dashboard of the Cloud Run job cost estimate, laid out like the BigQuery dashboard (dashboard_html.py).

    python estimate.py --project <id> --output html --out cloud_run_cost.html

Tabs: Overview, Usage, Cost, Scenarios, History. There is no external script, font or stylesheet, so the file opens offline with a double-click, and
nothing is sent anywhere. Nothing is written to Google Cloud.

Each run is appended to a local JSON history (default cost_report/cloud_run_history.json, git-ignored), and the page embeds every saved run, so the
History tab can compare runs and the dropdown can open an older one. The page calculates nothing: estimate.py and the scenario figures built here
(the same CostEstimator, runs scaled by a growth percentage) are computed in Python and embedded as data. Every figure is an ESTIMATE at public list prices.
"""

import json
import os
from dataclasses import replace
from datetime import datetime
from typing import Dict, List

from dashboard_html import _safe
from usage_estimator import CostBreakdown, CostEstimator, JobConfig

SCENARIOS = [("baseline", 0), ("moderate", 20), ("high", 50)]     # growth in runs, as in the BigQuery forecast defaults
HORIZONS = [1, 3, 6, 12]
MAX_RUNS = 50
DEFAULT_HISTORY = os.path.join("cost_report", "cloud_run_history.json")


def build_run(jobs: List[JobConfig], breakdowns: List[CostBreakdown], pricing: Dict, region: str, project: str,
              live_durations: bool, include_free_tier: bool = True, now: datetime = None) -> Dict:
    """One run as plain data: the jobs, their costs, the prices used and the scenario totals."""
    now = now or datetime.now()
    estimator = CostEstimator(pricing)
    scenarios = []
    for name, growth in SCENARIOS:
        scaled = [replace(j, runs_per_month=max(1, round(j.runs_per_month * (1 + growth / 100)))) for j in jobs]
        bds = estimator.estimate_jobs(scaled, include_free_tier=include_free_tier)
        scenarios.append({"name": name, "growth": growth, "monthly_total": sum(b.total_cost for b in bds),
                          "jobs": [{"name": b.job_name, "runs": s.runs_per_month, "total": b.total_cost} for s, b in zip(scaled, bds)]})
    return {
        "run_id": now.isoformat(timespec="seconds"),
        "run_label": now.strftime("%Y-%m-%d %H:%M"),
        "project": project, "region": region,
        "pricing": {"cpu": pricing["cpu_per_vcpu_second"], "memory": pricing["memory_per_gib_second"],
                    "requests": pricing["requests_per_million"], "source": pricing.get("source", "unknown"),
                    "currency": pricing.get("currency", "USD")},
        "duration_mode": "live executions" if live_durations else "config fallback",
        "free_tier": include_free_tier,
        "jobs": [{
            "name": j.name, "description": j.description, "notes": j.notes, "cpu": j.cpu, "memory_gib": j.memory_gib,
            "timeout_seconds": j.timeout_seconds, "avg_duration_seconds": j.avg_duration_seconds, "duration_source": j.duration_source,
            "runs_per_hour": j.runs_per_hour, "hours_per_day": j.hours_per_day, "days_per_week": j.days_per_week,
            "weeks_per_month": j.weeks_per_month, "runs_per_month": j.runs_per_month,
            "cpu_seconds": b.cpu_seconds, "gib_seconds": b.memory_gib_seconds,
            "cpu_cost": b.cpu_cost, "memory_cost": b.memory_cost, "request_cost": b.request_cost, "total_cost": b.total_cost,
        } for j, b in zip(jobs, breakdowns)],
        "scenarios": scenarios,
        "assumptions": [
            "runs per month = runs per hour x hours per day x days per week x weeks per month. Runs per hour, hours per day and days per week come from the Terraform schedules; weeks per month is an assumption.",
            "Average duration: %s." % ("the mean of each job's most recent finished executions (failed runs included, they are billed)" if live_durations
                                       else "the fallback value in job_configs.yaml (run with --live-durations to measure it)"),
            "CPU, memory and timeout come from the Terraform job definitions unless a job is missing there or --set overrides them.",
            "Scenarios scale the number of runs by the growth percentage and change nothing else; the monthly total is repeated for each month of the horizon.",
            "Cloud Run jobs have no request charge; the 2,000,000 free requests a month are %s." % ("applied across all jobs" if include_free_tier else "not applied (--no-free-tier)"),
        ],
        "limitations": [
            "Prices are public list prices (%s). Negotiated prices, credits and the Cloud Run free vCPU and memory allowances are not modelled." % pricing.get("source", "unknown"),
            "Only the jobs in job_configs.yaml are priced. Workflows, Cloud Scheduler and BigQuery are not included.",
        ],
    }


def load_history(path: str) -> List[Dict]:
    try:
        with open(path, encoding="utf-8") as f:
            runs = json.load(f)
        return runs if isinstance(runs, list) else []
    except (OSError, ValueError):
        return []


def save_history(path: str, runs: List[Dict]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(runs[-MAX_RUNS:], f, indent=1)


def render(runs: List[Dict], generated_at: str = None) -> str:
    """The complete HTML document as a string. `runs` is oldest first; the newest is the page's default."""
    generated_at = generated_at or datetime.now().isoformat(timespec="seconds")
    payload = _safe(json.dumps({"runs": runs[-MAX_RUNS:]}, separators=(",", ":")))
    meta = _safe(json.dumps({"generated_at": generated_at}, separators=(",", ":")))
    return TEMPLATE.replace("__DATA__", payload).replace("__META__", meta)


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cloud Run Cost Estimator</title>
<style>
:root{--bg:#f4f6f8;--card:#fff;--ink:#1c2630;--muted:#5d6b7a;--line:#e1e6eb;--accent:#2457d6;--warn-bg:#fff4d6;--warn-ink:#7a4b00;--ok:#0f7b4f;--bad:#b42318}
@media (prefers-color-scheme: dark){:root{--bg:#0e1319;--card:#161d25;--ink:#e7ecf1;--muted:#97a5b4;--line:#27313c;--accent:#7aa2ff;--warn-bg:#3a2d0a;--warn-ink:#f2c76b;--ok:#4cc38a;--bad:#ff8a80}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 system-ui,"Segoe UI",Roboto,sans-serif}
header{padding:18px 24px 0;max-width:1280px;margin:0 auto}
h1{margin:0;font-size:20px;font-weight:650}
.sub{color:var(--muted);margin-top:2px}
.banner{margin:12px 0 0;padding:8px 12px;border-radius:8px;background:var(--warn-bg);color:var(--warn-ink);font-size:13px}
.bar{display:flex;flex-wrap:wrap;gap:14px;align-items:end;margin:14px 0 0}
.bar label{display:flex;flex-direction:column;font-size:12px;color:var(--muted);gap:3px}
select{font:inherit;padding:5px 8px;border:1px solid var(--line);border-radius:6px;background:var(--card);color:var(--ink);min-width:150px}
nav{display:flex;gap:4px;margin:14px 0 0;border-bottom:1px solid var(--line);overflow-x:auto}
nav button{font:inherit;border:0;background:none;color:var(--muted);padding:9px 14px;cursor:pointer;border-bottom:2px solid transparent;white-space:nowrap}
nav button[aria-selected=true]{color:var(--accent);border-bottom-color:var(--accent);font-weight:600}
main{max-width:1280px;margin:0 auto;padding:16px 24px 40px}
.grid{display:grid;gap:14px;grid-template-columns:repeat(12,1fr)}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;grid-column:span 12;min-width:0}
.c6{grid-column:span 6}.c4{grid-column:span 4}.c3{grid-column:span 3}.c8{grid-column:span 8}
@media (max-width:900px){.c6,.c4,.c3,.c8{grid-column:span 12}}
.card h2{margin:0 0 2px;font-size:14px;font-weight:650}
.hint{color:var(--muted);font-size:12px;margin:0 0 8px}
.kpi .v{font-size:26px;font-weight:650;margin-top:4px;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.kpi .l{color:var(--muted);font-size:12px}
.kpi .n{color:var(--muted);font-size:12px;margin-top:2px}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:6px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:12px;color:var(--muted);font-weight:600;white-space:nowrap}
td.num,th.num{text-align:right}
tr.tot td{font-weight:650}
.tw{overflow-x:auto}
svg{width:100%;height:auto;display:block}
.grid-l{stroke:var(--line);stroke-width:1}
.ax{fill:var(--muted);font-size:11px}
.legend{display:flex;flex-wrap:wrap;gap:12px;margin-top:6px;font-size:12px;color:var(--muted)}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.empty{color:var(--muted);padding:18px 0;text-align:center}
.note{font-size:13px;color:var(--muted)}
.note li{margin:3px 0}
footer{max-width:1280px;margin:0 auto;padding:0 24px 30px;color:var(--muted);font-size:12px}
</style>
</head>
<body>
<header>
  <h1>Cloud Run Cost Estimator</h1>
  <div class="sub" id="sub"></div>
  <div class="banner" id="banner"></div>
  <div class="bar" id="bar"></div>
  <nav id="tabs" role="tablist"></nav>
</header>
<main id="page"></main>
<footer id="foot"></footer>
<script id="data" type="application/json">__DATA__</script>
<script id="meta" type="application/json">__META__</script>
<script>
(function () {
"use strict";
var D = JSON.parse(document.getElementById("data").textContent);
var META = JSON.parse(document.getElementById("meta").textContent);
var COLORS = ["#2457d6", "#d9822b", "#1f9d6b", "#c2410c", "#7c4dcc", "#0e8aa6"];
var S = { page: "overview", run: null, scenario: null };

function $(id) { return document.getElementById(id); }
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
function fnum(x, d) { return x == null ? "–" : Number(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }); }
function money(x) { return x == null ? "–" : "$" + fnum(x, 2); }
function int(x) { return x == null ? "–" : fnum(x, 0); }
function pct(x) { return x == null ? "–" : fnum(x * 100, 1) + " %"; }
function uniq(a) { return a.filter(function (x, i) { return a.indexOf(x) === i; }); }

var runs = D.runs.slice().reverse();                       // newest first
function curRun() { return runs.filter(function (r) { return r.run_id === S.run; })[0]; }
function total(r) { return r.jobs.reduce(function (a, j) { return a + j.total_cost; }, 0); }
function scenarioNames(r) { return r.scenarios.map(function (s) { return s.name; }); }
function scen(r, name) { return r.scenarios.filter(function (s) { return s.name === name; })[0]; }

/* ---------- charts (inline SVG, no library) ---------- */
function niceMax(v) {
  if (!(v > 0)) return 1;
  var p = Math.pow(10, Math.floor(Math.log10(v))), m = v / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
}
function empty() { return '<div class="empty">No data for this selection.</div>'; }
function legend(series) {
  return '<div class="legend">' + series.map(function (s, k) { return '<span><i style="background:' + COLORS[k % COLORS.length] + '"></i>' + esc(s.name) + "</span>"; }).join("") + "</div>";
}
function frame(W, H, inner) { return '<svg viewBox="0 0 ' + W + " " + H + '" role="img">' + inner + "</svg>"; }
function axes(W, H, L, R, T, B, ymax, fmt, cats, xpos) {
  var g = "", i, step = Math.ceil(cats.length / 9);
  for (i = 0; i <= 4; i++) {
    var v = ymax * i / 4, y = T + (H - T - B) - (H - T - B) * v / ymax;
    g += '<line class="grid-l" x1="' + L + '" x2="' + (W - R) + '" y1="' + y.toFixed(1) + '" y2="' + y.toFixed(1) + '"/><text class="ax" x="' + (L - 6) + '" y="' + (y + 4).toFixed(1) + '" text-anchor="end">' + esc(fmt(v)) + "</text>";
  }
  cats.forEach(function (c, k) { if (k % step === 0) g += '<text class="ax" x="' + xpos(k).toFixed(1) + '" y="' + (H - 12) + '" text-anchor="middle">' + esc(c) + "</text>"; });
  return g;
}
function chartLine(cats, series, fmt) {
  if (!cats.length || !series.length) return empty();
  var W = 640, H = 270, L = 66, R = 14, T = 12, B = 36, pw = W - L - R, ph = H - T - B, all = [];
  series.forEach(function (s) { s.values.forEach(function (v) { if (v != null) all.push(v); }); });
  var ymax = niceMax(Math.max.apply(null, [0].concat(all)));
  function x(i) { return cats.length === 1 ? L + pw / 2 : L + pw * i / (cats.length - 1); }
  function y(v) { return T + ph - ph * v / ymax; }
  var g = axes(W, H, L, R, T, B, ymax, fmt, cats, x);
  series.forEach(function (s, k) {
    var col = COLORS[k % COLORS.length], d = "";
    s.values.forEach(function (v, i) { if (v != null) d += (i > 0 && s.values[i - 1] != null ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1) + " "; });
    g += '<path d="' + d + '" fill="none" stroke="' + col + '" stroke-width="2"' + (s.dash ? ' stroke-dasharray="6 4"' : "") + "/>";
    s.values.forEach(function (v, i) { if (v != null) g += '<circle cx="' + x(i).toFixed(1) + '" cy="' + y(v).toFixed(1) + '" r="3" fill="' + col + '"><title>' + esc(s.name + " · " + cats[i] + ": " + fmt(v)) + "</title></circle>"; });
  });
  return frame(W, H, g) + legend(series);
}
function chartBars(cats, series, stacked, fmt) {
  if (!cats.length || !series.length) return empty();
  var W = 640, H = 270, L = 66, R = 14, T = 12, B = 36, pw = W - L - R, ph = H - T - B, gw = pw / cats.length, mx = 0;
  cats.forEach(function (c, i) {
    var tot = 0;
    series.forEach(function (s) { var v = s.values[i] || 0; if (stacked) tot += v; else mx = Math.max(mx, v); });
    if (stacked) mx = Math.max(mx, tot);
  });
  var ymax = niceMax(mx);
  function y(v) { return T + ph - ph * v / ymax; }
  var g = axes(W, H, L, R, T, B, ymax, fmt, cats, function (i) { return L + gw * i + gw / 2; });
  cats.forEach(function (c, i) {
    var base = 0, n = series.length, bw = stacked ? gw * 0.6 : gw * 0.8 / n;
    series.forEach(function (s, k) {
      var v = s.values[i] || 0, col = COLORS[k % COLORS.length];
      var x0 = stacked ? L + gw * i + (gw - bw) / 2 : L + gw * i + gw * 0.1 + bw * k;
      var top = stacked ? base + v : v, y0 = stacked ? y(top) : y(v), h = ph * v / ymax;
      g += '<rect x="' + x0.toFixed(1) + '" y="' + y0.toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(h, 0).toFixed(1) + '" fill="' + col + '"><title>' + esc(s.name + " · " + c + ": " + fmt(v)) + "</title></rect>";
      if (stacked) base += v;
    });
  });
  return frame(W, H, g) + legend(series);
}
function table(cols, rs, totalRow) {
  if (!rs.length) return empty();
  var head = cols.map(function (c) { return '<th class="' + (c.num ? "num" : "") + '">' + esc(c.label) + "</th>"; }).join("");
  function row(r, cls) {
    return '<tr class="' + (cls || "") + '">' + cols.map(function (c) {
      var v = c.get ? c.get(r) : r[c.k], t = c.fmt ? c.fmt(v, r) : (v == null ? "–" : v);
      return '<td class="' + (c.num ? "num" : "") + '">' + esc(t) + "</td>";
    }).join("") + "</tr>";
  }
  var body = rs.map(function (r) { return row(r); }).join("") + (totalRow ? row(totalRow, "tot") : "");
  return '<div class="tw"><table><thead><tr>' + head + "</tr></thead><tbody>" + body + "</tbody></table></div>";
}
function card(title, hint, inner, cls) { return '<section class="card ' + (cls || "") + '"><h2>' + esc(title) + "</h2>" + (hint ? '<p class="hint">' + esc(hint) + "</p>" : "") + inner + "</section>"; }
function kpi(label, value, note) { return '<section class="card kpi c3"><div class="l">' + esc(label) + '</div><div class="v">' + esc(value) + '</div><div class="n">' + esc(note || "") + "</div></section>"; }
function list(items) { return items && items.length ? '<ul class="note">' + items.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul>" : empty(); }
var byName = function (r) { return r.jobs.map(function (j) { return j.name; }); };

/* ---------- pages ---------- */
var PAGES = {};
PAGES.overview = function () {
  var r = curRun(), t = total(r), top = r.jobs.slice().sort(function (a, b) { return b.total_cost - a.total_cost; })[0];
  var cpu = r.jobs.reduce(function (a, j) { return a + j.cpu_cost; }, 0), nruns = r.jobs.reduce(function (a, j) { return a + j.runs_per_month; }, 0);
  var k = kpi("Monthly estimated cost", money(t), "all " + r.jobs.length + " jobs") +
          kpi("Annual estimated cost", money(t * 12), "12 x the monthly estimate") +
          kpi("Runs per month", int(nruns), "across all jobs") +
          kpi("Highest cost job", top.name, money(top.total_cost) + " a month") +
          kpi("CPU share of cost", t ? pct(cpu / t) : "–", "the rest is memory") +
          kpi("Average duration", r.duration_mode, "how run time was set") +
          kpi("Pricing", r.pricing.source === "api" ? "live" : r.pricing.source, r.pricing.currency + " per vCPU-s " + r.pricing.cpu.toFixed(8)) +
          kpi("Run", r.run_label, r.project + " · " + r.region);
  var f2 = function (v) { return fnum(v, 2); };
  var stack = chartBars(byName(r), [{ name: "CPU", values: r.jobs.map(function (j) { return j.cpu_cost; }) }, { name: "Memory", values: r.jobs.map(function (j) { return j.memory_cost; }) }], true, f2);
  var sn = scenarioNames(r), sc = chartBars(sn, [{ name: "monthly total", values: sn.map(function (n) { return scen(r, n).monthly_total; }) }], false, f2);
  var rn = chartBars(byName(r), [{ name: "runs per month", values: r.jobs.map(function (j) { return j.runs_per_month; }) }], false, int);
  var hist = D.runs, hc = hist.map(function (x) { return x.run_label.slice(5); });
  var trend = chartLine(hc, [{ name: "monthly total", values: hist.map(total) }], f2);
  return '<div class="grid">' + k +
    card("Monthly cost by job", "Estimated cost, CPU and memory stacked", stack, "c6") +
    card("Runs per month by job", "From the Terraform schedules and the active window", rn, "c6") +
    card("Cost across scenarios", "Monthly total when runs grow by 0 %, 20 % and 50 %", sc, "c6") +
    card("Monthly total across runs", "One point per saved run, oldest first", trend, "c6") + "</div>";
};
PAGES.usage = function () {
  var r = curRun(), f0 = int;
  var dur = chartBars(byName(r), [{ name: "average duration (s)", values: r.jobs.map(function (j) { return j.avg_duration_seconds; }) },
    { name: "timeout (s)", values: r.jobs.map(function (j) { return j.timeout_seconds; }) }], false, f0);
  var cols = [{ label: "Job", k: "name" }, { label: "Runs / hour", num: 1, k: "runs_per_hour", fmt: function (v) { return fnum(v, 0); } },
    { label: "Hours / day", num: 1, k: "hours_per_day", fmt: function (v) { return fnum(v, 0); } }, { label: "Days / week", num: 1, k: "days_per_week", fmt: function (v) { return fnum(v, 0); } },
    { label: "Weeks / month", num: 1, k: "weeks_per_month", fmt: function (v) { return fnum(v, 0); } }, { label: "Runs / month", num: 1, k: "runs_per_month", fmt: int },
    { label: "CPU", num: 1, get: function (j) { return j.cpu; }, fmt: function (v) { return fnum(v, 2) + " vCPU"; } }, { label: "Memory", num: 1, get: function (j) { return j.memory_gib; }, fmt: function (v) { return fnum(v, 2) + " GiB"; } },
    { label: "Avg duration", num: 1, get: function (j) { return j.avg_duration_seconds; }, fmt: function (v) { return fnum(v, 1) + " s"; } }, { label: "Duration from", k: "duration_source" }];
  return '<div class="grid">' +
    card("vCPU-seconds per month", "cpu x average duration x runs", chartBars(byName(r), [{ name: "vCPU-seconds", values: r.jobs.map(function (j) { return j.cpu_seconds; }) }], false, f0), "c6") +
    card("GiB-seconds per month", "memory x average duration x runs", chartBars(byName(r), [{ name: "GiB-seconds", values: r.jobs.map(function (j) { return j.gib_seconds; }) }], false, f0), "c6") +
    card("Average duration versus timeout", "A job near its timeout is at risk of being cut off", dur, "c6") +
    card("Descriptions", "What each job does", list(r.jobs.map(function (j) { return j.name + ": " + j.description + (j.notes ? " (" + j.notes + ")" : ""); })), "c6") +
    card("Usage pattern by job", "Schedule and size, as the estimate used them", table(cols, r.jobs), "") + "</div>";
};
PAGES.cost = function () {
  var r = curRun(), m = function (k, l) { return { label: l, num: 1, k: k, fmt: money }; };
  var tot = { name: "TOTAL", runs_per_month: 0, cpu_cost: 0, memory_cost: 0, request_cost: 0, total_cost: 0 };
  r.jobs.forEach(function (j) { ["runs_per_month", "cpu_cost", "memory_cost", "request_cost", "total_cost"].forEach(function (f) { tot[f] += j[f]; }); });
  var jt = table([{ label: "Job", k: "name" }, { label: "Runs / month", num: 1, k: "runs_per_month", fmt: int }, m("cpu_cost", "CPU"), m("memory_cost", "Memory"), m("request_cost", "Requests"), m("total_cost", "Total")], r.jobs, tot);
  var pr = table([{ label: "Item", k: "item" }, { label: "Price (" + r.pricing.currency + ")", num: 1, k: "price" }],
    [{ item: "CPU, per vCPU-second", price: r.pricing.cpu.toFixed(8) }, { item: "Memory, per GiB-second", price: r.pricing.memory.toFixed(8) }, { item: "Requests, per million", price: r.pricing.requests.toFixed(2) }]);
  var how = '<ul class="note"><li>Cost = vCPU-seconds x the CPU price + GiB-seconds x the memory price + billable requests x the request price.</li><li>Cloud Run jobs have no request charge, so the request column is zero.</li><li>These are <b>estimates</b> at public list prices, not billed amounts.</li></ul>';
  return '<div class="grid">' + card("Estimated cost per month by job", "These are ESTIMATES at public list prices.", jt, "") +
    card("Prices used", "Retrieved from " + (r.pricing.source === "api" ? "the Cloud Billing Catalog API (live)" : r.pricing.source), pr, "c6") + card("How to read this", "", how, "c6") + "</div>";
};
PAGES.scenarios = function () {
  var r = curRun(), hs = [1, 3, 6, 12], s = scen(r, S.scenario);
  var pt = table([{ label: "Scenario", k: "name" }, { label: "Growth in runs", num: 1, k: "growth", fmt: function (v) { return (v >= 0 ? "+" : "") + fnum(v, 0) + " %"; } }]
    .concat(hs.map(function (h) { return { label: h + " month" + (h > 1 ? "s" : ""), num: 1, get: function (x) { return x.monthly_total * h; }, fmt: money }; })), r.scenarios);
  var jt = table([{ label: "Job", k: "name" }, { label: "Runs / month", num: 1, k: "runs", fmt: int }, { label: "Monthly cost", num: 1, k: "total", fmt: money }], s.jobs);
  var line = chartLine(hs.map(function (h) { return h + "m"; }), r.scenarios.map(function (x) { return { name: x.name, values: hs.map(function (h) { return x.monthly_total * h; }) }; }), function (v) { return fnum(v, 0); });
  return '<div class="grid">' + card("Scenario totals (USD)", "Each total is the monthly estimate repeated for the horizon. Growth scales the number of runs; nothing else changes.", pt, "") +
    card("Cumulative cost by scenario", "1, 3, 6 and 12 months", line, "c6") + card("Jobs in scenario " + S.scenario, "Runs scaled by +" + s.growth + " %", jt, "c6") + "</div>";
};
PAGES.history = function () {
  var r = curRun();
  var rt = table([{ label: "Rank", num: 1, get: function (x) { return runs.indexOf(x) + 1; } }, { label: "Run", k: "run_label" }, { label: "Jobs", num: 1, get: function (x) { return x.jobs.length; } },
    { label: "Runs / month", num: 1, get: function (x) { return x.jobs.reduce(function (a, j) { return a + j.runs_per_month; }, 0); }, fmt: int }, { label: "Monthly total", num: 1, get: total, fmt: money },
    { label: "Durations", k: "duration_mode" }, { label: "Pricing", get: function (x) { return x.pricing.source; } }], runs);
  var ch = runs.map(function (x, i) {
    var prev = runs[i + 1], t = total(x), p = prev ? total(prev) : null;
    return { run: x.run_label, total: t, prev: p, change: p == null ? null : t - p, ratio: p ? (t - p) / p : null };
  });
  var ct = table([{ label: "Run", k: "run" }, { label: "Monthly total", num: 1, k: "total", fmt: money }, { label: "Previous run", num: 1, k: "prev", fmt: money },
    { label: "Change", num: 1, k: "change", fmt: money }, { label: "Change %", num: 1, k: "ratio", fmt: pct }], ch);
  return '<div class="grid">' + card("Runs", "Newest first. Every run is kept (the last 50).", rt, "") +
    card("Change in monthly cost since the previous run", "Empty until there is a second run.", ct, "") +
    card("Assumptions of the selected run", r.run_label, list(r.assumptions), "c6") + card("Limitations of the selected run", r.run_label, list(r.limitations), "c6") + "</div>";
};

/* ---------- shell ---------- */
var TABS = [["overview", "Overview"], ["usage", "Usage"], ["cost", "Cost"], ["scenarios", "Scenarios"], ["history", "History"]];
function select(id, label, opts, val) {
  return '<label>' + esc(label) + '<select id="' + id + '">' + opts.map(function (o) { return '<option value="' + esc(o[0]) + '"' + (o[0] === val ? " selected" : "") + ">" + esc(o[1]) + "</option>"; }).join("") + "</select></label>";
}
function shell() {
  var r = curRun();
  $("sub").textContent = "Run " + r.run_label + " · " + r.jobs.length + " jobs · prices " + (r.pricing.source === "api" ? "live from the Billing Catalog API" : r.pricing.source);
  $("banner").innerHTML = "Every cost on these pages is an <b>estimate</b> at public list prices, not a billed amount. " + (r.pricing.source !== "api" ? "<b>Fallback prices:</b> these are approximate built-in values, not live prices. " : "") +
    (r.duration_mode !== "live executions" ? "Durations are the fallback values from the config, not measured." : "");
  $("bar").innerHTML = select("s-run", "Run", runs.map(function (x, i) { return [x.run_id, x.run_label + (i === 0 ? " (latest)" : "")]; }), S.run) +
    select("s-scn", "Scenario", scenarioNames(r).map(function (s) { return [s, s]; }), S.scenario);
  $("s-run").onchange = function () { S.run = this.value; S.scenario = scenarioNames(curRun())[0]; draw(); };
  $("s-scn").onchange = function () { S.scenario = this.value; draw(); };
  $("tabs").innerHTML = TABS.map(function (t) { return '<button role="tab" data-p="' + t[0] + '" aria-selected="' + (t[0] === S.page) + '">' + esc(t[1]) + "</button>"; }).join("");
  Array.prototype.forEach.call($("tabs").querySelectorAll("button"), function (b) { b.onclick = function () { S.page = b.getAttribute("data-p"); location.hash = S.page; draw(); }; });
  $("foot").textContent = "Generated " + META.generated_at + " (read-only; nothing was sent anywhere). The dashboard only lays out figures the estimator calculated.";
}
function draw() { shell(); $("page").innerHTML = PAGES[S.page](); }
function init() {
  if (!runs.length) { $("sub").textContent = "No run yet"; $("page").innerHTML = '<div class="card"><h2>Nothing to show</h2><p class="hint">Run <code>estimate.py --output html</code> first.</p></div>'; return; }
  var h = (location.hash || "").replace("#", "");
  if (PAGES[h]) S.page = h;
  S.run = runs[0].run_id; S.scenario = scenarioNames(runs[0])[0];
  var q = new URLSearchParams(location.search);        // a shareable view: ?run=...&scenario=high#cost
  if (q.get("run") && runs.some(function (r) { return r.run_id === q.get("run"); })) { S.run = q.get("run"); S.scenario = scenarioNames(curRun())[0]; }
  if (q.get("scenario") && scenarioNames(curRun()).indexOf(q.get("scenario")) >= 0) S.scenario = q.get("scenario");
  draw();
}
window.addEventListener("hashchange", function () { var h = location.hash.replace("#", ""); if (PAGES[h]) { S.page = h; if (runs.length) draw(); } });
init();
})();
</script>
</body>
</html>
"""
