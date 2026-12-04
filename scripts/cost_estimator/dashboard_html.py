"""A self-contained HTML dashboard of the cost estimator results, generated from the BigQuery reporting views. READ-ONLY.

    python scripts/cost_estimator/main.py dashboard-html --out cost_report/cost_dashboard.html

The script reads the 11 v_* views of the reporting dataset (SELECT only), embeds the rows as JSON in one HTML file, and the page draws five tabs from them:
Overview, Usage, Cost, Forecasting, History. There is no external script, font or stylesheet, so the file opens offline with a double-click, and nothing is sent anywhere.

The dashboard calculates nothing about cost. It selects, filters and lays out figures the estimator already calculated; the only arithmetic is a sum of stored monthly
estimates into quarters, and the "latest run" it opens on is the view's own run_rank = 1. Every figure is an ESTIMATE at public list prices unless a row says it was billed.
The file contains cost figures but no user or service-account identities.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal

VIEWS = ["v_runs", "v_kpi_latest", "v_usage_daily", "v_usage_baseline", "v_forecasts", "v_cost_breakdown", "v_scenarios", "v_free_tier_comparison",
         "v_actual_vs_estimated", "v_forecast_changes", "v_scenario_changes"]


def _enc(o):
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    if isinstance(o, Decimal):
        return float(o)
    raise TypeError("cannot serialise %r" % type(o))


def fetch(runner, project: str, dataset: str) -> dict:
    """SELECT * from each view. Raises whatever the runner raises (usage_extract.ExtractionError is added by the caller)."""
    return {v: runner.query("SELECT * FROM `%s.%s.%s`" % (project, dataset, v)) for v in VIEWS}


def render(data: dict, generated_at: str, project: str, dataset: str) -> str:
    """The complete HTML document as a string."""
    payload = _safe(json.dumps({v: data.get(v, []) for v in VIEWS}, default=_enc, separators=(",", ":")))
    meta = _safe(json.dumps({"generated_at": generated_at, "project": project, "dataset": dataset}, separators=(",", ":")))
    return TEMPLATE.replace("__DATA__", payload).replace("__META__", meta)


def _safe(js: str) -> str:
    """JSON for a <script> block: '<', '>' and '&' become \\uXXXX escapes, which JSON.parse decodes back to the same text. That keeps '</script>', and also
    '<!--' followed by '<script' (which an HTML parser treats specially inside a script block), from ever appearing in the page."""
    return js.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>BigQuery Cost Estimator</title>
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
.kpi .v{font-size:26px;font-weight:650;margin-top:4px;font-variant-numeric:tabular-nums}
.kpi .l{color:var(--muted);font-size:12px}
.kpi .n{color:var(--muted);font-size:12px;margin-top:2px}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:6px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{font-size:12px;color:var(--muted);font-weight:600;white-space:nowrap}
td.num,th.num{text-align:right}
.tw{overflow-x:auto}
svg{width:100%;height:auto;display:block}
.grid-l{stroke:var(--line);stroke-width:1}
.ax{fill:var(--muted);font-size:11px}
.legend{display:flex;flex-wrap:wrap;gap:12px;margin-top:6px;font-size:12px;color:var(--muted)}
.legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.empty{color:var(--muted);padding:18px 0;text-align:center}
.note{font-size:13px;color:var(--muted)}
.note li{margin:3px 0}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;border:1px solid var(--line);color:var(--muted)}
.estimate{color:var(--accent)} .actual{color:var(--ok)}
footer{max-width:1280px;margin:0 auto;padding:0 24px 30px;color:var(--muted);font-size:12px}
</style>
</head>
<body>
<header>
  <h1>BigQuery Cost Estimator</h1>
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
var S = { page: "overview", run: null, mode: null, scenario: null, profile: null };

function $(id) { return document.getElementById(id); }
function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
function V(n) { return D[n] || []; }
function fnum(x, d) { return x == null ? "–" : Number(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }); }
function money(x, cur) { return x == null ? "–" : (cur ? cur + " " : "") + fnum(x, 4); }
function int(x) { return x == null ? "–" : fnum(x, 0); }
function bytes(x) {
  if (x == null) return "–";
  var u = ["B", "KiB", "MiB", "GiB", "TiB"], i = 0, v = Math.abs(Number(x));
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return (x < 0 ? "-" : "") + (i === 0 ? fnum(v, 0) : fnum(v, 2)) + " " + u[i];
}
function ts(x) { return x == null ? "–" : String(x).replace("T", " ").slice(0, 19) + " UTC"; }
function ym(x) { return String(x).slice(0, 7); }
function pct(x) { return x == null ? "–" : fnum(x * 100, 1) + " %"; }

var runs = V("v_runs").slice().sort(function (a, b) { return a.run_rank - b.run_rank; });
function curRun() { return runs.filter(function (r) { return r.run_id === S.run; })[0]; }
function rows(view, f) { return V(view).filter(function (r) { return r.run_id === S.run && (!f || f(r)); }); }
function uniq(a) { return a.filter(function (x, i) { return a.indexOf(x) === i; }); }
function scenarioNames() {
  var m = {}; rows("v_scenarios").forEach(function (r) { m[r.scenario_name] = r.growth_percentage; });
  return Object.keys(m).sort(function (a, b) { return m[a] - m[b]; });
}
function modeNames() { return uniq(rows("v_scenarios").map(function (r) { return r.free_tier_mode; })).sort().reverse(); }
function setDefaults() {
  var r = curRun(), sc = scenarioNames(), md = modeNames();
  S.mode = md.indexOf(r.free_tier_mode) >= 0 ? r.free_tier_mode : md[0];
  S.scenario = sc[0];
  S.profile = r.selected_source_profile;
}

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
function table(cols, rs) {
  if (!rs.length) return empty();
  var head = cols.map(function (c) { return '<th class="' + (c.num ? "num" : "") + '">' + esc(c.label) + "</th>"; }).join("");
  var body = rs.map(function (r) {
    return "<tr>" + cols.map(function (c) {
      var v = c.get ? c.get(r) : r[c.k], t = c.fmt ? c.fmt(v, r) : (v == null ? "–" : v);
      return '<td class="' + (c.num ? "num" : "") + '">' + esc(t) + "</td>";
    }).join("") + "</tr>";
  }).join("");
  return '<div class="tw"><table><thead><tr>' + head + "</tr></thead><tbody>" + body + "</tbody></table></div>";
}
function card(title, hint, inner, cls) { return '<section class="card ' + (cls || "") + '"><h2>' + esc(title) + "</h2>" + (hint ? '<p class="hint">' + esc(hint) + "</p>" : "") + inner + "</section>"; }
function kpi(label, value, note) { return '<section class="card kpi c3"><div class="l">' + esc(label) + '</div><div class="v">' + esc(value) + '</div><div class="n">' + esc(note || "") + "</div></section>"; }

/* ---------- data selections ---------- */
function months(view, f) { return uniq(rows(view, f).map(function (r) { return ym(r.forecast_month); })).sort(); }
function seriesByScenario(mode) {
  var ms = months("v_forecasts", function (r) { return r.free_tier_mode === mode; });
  return { cats: ms, series: scenarioNames().map(function (sc) {
    return { name: sc, values: ms.map(function (m) {
      var r = rows("v_forecasts", function (x) { return x.free_tier_mode === mode && x.scenario_name === sc && ym(x.forecast_month) === m; })[0];
      return r ? r.total_estimated_cost : null;
    }) };
  }) };
}
function total(sc, mode, h) {
  var r = rows("v_scenarios", function (x) { return x.scenario_name === sc && x.free_tier_mode === mode && x.forecast_horizon_months === h; })[0];
  return r ? r.total_estimated_cost : null;
}

/* ---------- pages ---------- */
var PAGES = {};
PAGES.overview = function () {
  var r = curRun(), base = scenarioNames()[0], cur = (rows("v_scenarios")[0] || {}).currency || "USD";
  var qbl = rows("v_usage_baseline", function (x) { return x.source_profile === r.selected_source_profile && x.metric === "queries"; })[0];
  var qtot = rows("v_usage_daily", function (x) { return x.source_profile === r.selected_source_profile; }).reduce(function (a, x) { return a + (x.total_queries || 0); }, 0);
  var note = "scenario " + base + ", free tier " + S.mode;
  var k = kpi("Monthly estimated cost", money(total(base, S.mode, 1), cur), note + " · 1 month") +
          kpi("Annual estimated cost", money(total(base, S.mode, 12), cur), note + " · 12 months") +
          kpi("Average daily queries", qbl ? fnum(qbl.mean_value, 0) : "–", "profile " + r.selected_source_profile) +
          kpi("Total historical queries", int(qtot), r.historical_days_available + " days, " + r.data_sufficiency_status) +
          kpi("Current storage", bytes(r.current_storage_bytes), "snapshot, not a historical average") +
          kpi("Latest forecast run", ts(r.execution_timestamp), "pricing retrieved " + String(r.pricing_retrieval_date).slice(0, 10)) +
          kpi("Data sufficiency", String(r.data_sufficiency_status), r.historical_days_available + " days observed") +
          kpi("Free-tier mode (run)", String(r.free_tier_mode), "selected view: " + S.mode);
  var sb = seriesByScenario(S.mode), fm = function (v) { return fnum(v, 2); };
  var bars = chartBars(scenarioNames(), [{ name: "12-month total (" + S.mode + ")", values: scenarioNames().map(function (s) { return total(s, S.mode, 12); }) }], false, fm);
  var comps = ["query_processing", "storage"], cms = months("v_cost_breakdown", function (x) { return x.free_tier_mode === S.mode && x.scenario_name === S.scenario; });
  var stack = chartBars(cms, comps.map(function (c) {
    return { name: c, values: cms.map(function (m) {
      var q = rows("v_cost_breakdown", function (x) { return x.free_tier_mode === S.mode && x.scenario_name === S.scenario && x.component_name === c && ym(x.forecast_month) === m; })[0];
      return q ? q.estimated_cost : 0;
    }) };
  }), true, fm);
  var fcm = months("v_free_tier_comparison", function (x) { return x.scenario_name === S.scenario; });
  function ftc(f) { return fcm.map(function (m) { var q = rows("v_free_tier_comparison", function (x) { return x.scenario_name === S.scenario && ym(x.forecast_month) === m; })[0]; return q ? q[f] : null; }); }
  var free = chartLine(fcm, [{ name: "free tier enabled", values: ftc("total_cost_free_tier_enabled") }, { name: "free tier disabled", values: ftc("total_cost_free_tier_disabled") }, { name: "deduction when enabled (dashed)", values: ftc("free_tier_deduction_when_enabled"), dash: 1 }], fm);
  return '<div class="grid">' + k +
    card("Monthly forecast by scenario", "Estimated total cost per month, free tier " + S.mode, chartLine(sb.cats, sb.series, fm), "c6") +
    card("Cost comparison across scenarios", "12-month total, free tier " + S.mode, bars, "c6") +
    card("Query processing versus storage", "scenario " + S.scenario + ", free tier " + S.mode + " (before any free-tier deduction)", stack, "c6") +
    card("Free-tier impact", "scenario " + S.scenario + ": what the allowance takes off", free, "c6") + "</div>";
};
PAGES.usage = function () {
  var prof = S.profile, ds = rows("v_usage_daily"), days = uniq(ds.map(function (x) { return String(x.usage_date).slice(0, 10); })).sort();
  var profiles = uniq(ds.map(function (x) { return x.source_profile; })).sort();
  function ser(f) { return profiles.map(function (p) { return { name: p, values: days.map(function (d) { var q = ds.filter(function (x) { return x.source_profile === p && String(x.usage_date).slice(0, 10) === d; })[0]; return q ? q[f] : null; }) }; }); }
  var lab = days.map(function (d) { return d.slice(5); });
  var bl = rows("v_usage_baseline", function (x) { return x.source_profile === prof; });
  var isB = function (m) { return m.indexOf("bytes") === 0; };
  var cols = [{ label: "Metric", k: "metric" }, { label: "Mean (calendar days)", num: 1, get: function (r) { return r.mean_calendar_days; }, fmt: function (v, r) { return isB(r.metric) ? bytes(v) : fnum(v, 0); } },
    { label: "Mean (active days)", num: 1, get: function (r) { return r.mean_active_days; }, fmt: function (v, r) { return isB(r.metric) ? bytes(v) : fnum(v, 0); } },
    { label: "Median", num: 1, get: function (r) { return r.median_value; }, fmt: function (v, r) { return isB(r.metric) ? bytes(v) : fnum(v, 0); } },
    { label: "Peak day", num: 1, get: function (r) { return r.peak_value; }, fmt: function (v, r) { return isB(r.metric) ? bytes(v) : fnum(v, 0); } },
    { label: "P95", num: 1, get: function (r) { return r.p95_value; }, fmt: function (v, r) { return v == null ? "n/a (too few days)" : (isB(r.metric) ? bytes(v) : fnum(v, 0)); } }];
  var spikes = ds.filter(function (x) { return x.is_spike_day; }).sort(function (a, b) { return String(a.usage_date).localeCompare(String(b.usage_date)); });
  var sp = table([{ label: "Day", get: function (r) { return String(r.usage_date).slice(0, 10); } }, { label: "Profile", k: "source_profile" }, { label: "Bytes billed", num: 1, k: "bytes_billed", fmt: bytes }, { label: "Queries", num: 1, k: "total_queries", fmt: int }], spikes);
  var ones = function (v) { return fnum(v, 0); };
  return '<div class="grid">' +
    card("Daily bytes billed", "What on-demand pricing uses, per profile", chartLine(lab, ser("bytes_billed"), bytes), "c6") +
    card("Daily bytes processed", "Workload size, per profile", chartLine(lab, ser("bytes_processed"), bytes), "c6") +
    card("Daily queries", "Query jobs of any type, script parents excluded", chartLine(lab, ser("total_queries"), ones), "c6") +
    card("Failed queries per day", "Per profile", chartBars(lab, ser("failed_queries"), false, ones), "c6") +
    card("Baseline statistics, profile " + prof, "Average, median, peak and P95 of a day, as the forecast used them", table(cols, bl), "c8") +
    card("Spike days", "More than 3 times the median active day", sp, "c4") + "</div>";
};
PAGES.cost = function () {
  var rs = rows("v_forecasts", function (x) { return x.free_tier_mode === S.mode && x.scenario_name === S.scenario; }).sort(function (a, b) { return String(a.forecast_month).localeCompare(String(b.forecast_month)); });
  var cur = (rs[0] || {}).currency || "USD", c = function (k, l) { return { label: l, num: 1, k: k, fmt: function (v) { return money(v); } }; };
  var est = table([{ label: "Month", get: function (r) { return ym(r.forecast_month); } }, { label: "Bytes billed", num: 1, k: "forecast_bytes_billed", fmt: bytes },
    c("query_cost_before_free_tier", "Query cost before free tier"), c("free_tier_deduction", "Free-tier deduction"), c("query_cost_after_free_tier", "Query cost after free tier"), c("storage_cost", "Storage cost"), c("total_estimated_cost", "Total")], rs);
  var av = rows("v_actual_vs_estimated").sort(function (a, b) { return a.figure_code.localeCompare(b.figure_code); });
  var avt = table([{ label: "Figure", k: "figure_name" }, { label: "Kind", get: function (r) { return r.source_type; }, fmt: function (v) { return v === "ACTUAL_BILLED" ? "ACTUAL (billed)" : "ESTIMATE (list price)"; } },
    { label: "Gross", num: 1, k: "gross", fmt: function (v, r) { return v == null ? "–" : money(v, r.billing_currency); } }, { label: "Credits", num: 1, k: "credits", fmt: function (v, r) { return v == null ? "–" : money(v, r.billing_currency); } },
    { label: "Net", num: 1, k: "net", fmt: function (v, r) { return v == null ? "–" : money(v, r.billing_currency); } }, { label: "Estimate (USD)", num: 1, k: "estimated_cost_usd", fmt: function (v) { return v == null ? "–" : money(v, "USD"); } },
    { label: "Days", num: 1, k: "days_compared", fmt: int }], av);
  var first = av[0], warn = first && first.is_incomplete ? '<p class="banner">The billing data is incomplete for this window: only the days with both usage and billing data are compared (' + esc(first.days_compared) + " days, " + esc(String(first.first_day_compared).slice(0, 10)) + " to " + esc(String(first.last_day_compared).slice(0, 10)) + ").</p>" : "";
  var how = '<ul class="note"><li>The export prices usage inside the free tier at zero, so the <b>actual query-processing gross</b> is already after the free tier: compare it with <b>C</b>, not with <b>B</b>.</li><li><b>B</b> is what the same bytes would cost with no allowance. It is calculated, not billed.</li><li>Credits (for example a promotion) are applied after gross. Net = gross + credits, so net is never comparable with a list-price estimate.</li><li>B and C cover query processing only. The "all BigQuery SKUs" row also holds storage, streaming inserts and the Storage API. Actual amounts are in the billing currency (INR), estimates in USD.</li></ul>';
  var cms = months("v_cost_breakdown", function (x) { return x.free_tier_mode === S.mode && x.scenario_name === S.scenario; });
  var names = ["query_processing", "query_free_tier_deduction", "storage"];
  var stack = chartBars(cms, names.filter(function (n) { return n !== "query_free_tier_deduction"; }).map(function (n) {
    return { name: n, values: cms.map(function (m) { var q = rows("v_cost_breakdown", function (x) { return x.free_tier_mode === S.mode && x.scenario_name === S.scenario && x.component_name === n && ym(x.forecast_month) === m; })[0]; return q ? q.estimated_cost : 0; }) };
  }), true, function (v) { return fnum(v, 2); });
  return '<div class="grid">' +
    card("Estimated cost per month (" + cur + ")", "scenario " + S.scenario + ", free tier " + S.mode + ". These are ESTIMATES at public list prices.", est, "") +
    card("Cost components", "query processing before the free-tier deduction, and storage", stack, "c6") +
    card("How to read the comparison", "", how, "c6") +
    card("Actual billed versus estimated", "ACTUAL comes from the Cloud Billing export. B and C are calculated from query history at list prices.", warn + avt, "") + "</div>";
};
PAGES.forecast = function () {
  var sc = scenarioNames(), md = modeNames(), hs = [1, 3, 6, 12], cur = (rows("v_scenarios")[0] || {}).currency || "USD";
  var piv = [];
  sc.forEach(function (s) { md.forEach(function (m) { piv.push({ scenario: s, mode: m }); }); });
  var growth = {}; rows("v_scenarios").forEach(function (r) { growth[r.scenario_name] = r.growth_percentage; });
  var pt = table([{ label: "Scenario", k: "scenario" }, { label: "Growth", get: function (r) { return growth[r.scenario]; }, fmt: function (v) { return (v >= 0 ? "+" : "") + fnum(v, 0) + " %"; }, num: 1 }, { label: "Free tier", k: "mode" }].concat(hs.map(function (h) {
    return { label: h + " month" + (h > 1 ? "s" : ""), num: 1, get: function (r) { return total(r.scenario, r.mode, h); }, fmt: function (v) { return money(v); } };
  })), piv);
  var sb = seriesByScenario(S.mode);
  var ms = months("v_forecasts", function (r) { return r.free_tier_mode === S.mode && r.scenario_name === S.scenario; });
  var q = [];
  for (var i = 0; i + 2 < ms.length; i += 3) {
    var part = ms.slice(i, i + 3), t = 0;
    part.forEach(function (m) { var r = rows("v_forecasts", function (x) { return x.free_tier_mode === S.mode && x.scenario_name === S.scenario && ym(x.forecast_month) === m; })[0]; t += r ? r.total_estimated_cost : 0; });
    q.push({ label: "Q" + (i / 3 + 1) + " (" + part[0] + " to " + part[2] + ")", total: t });
  }
  var qt = table([{ label: "Quarter (sum of its 3 monthly estimates)", k: "label" }, { label: "Total", num: 1, k: "total", fmt: function (v) { return money(v); } }], q);
  var fcm = months("v_free_tier_comparison", function (x) { return x.scenario_name === S.scenario; });
  function ftc(f) { return fcm.map(function (m) { var r = rows("v_free_tier_comparison", function (x) { return x.scenario_name === S.scenario && ym(x.forecast_month) === m; })[0]; return r ? r[f] : null; }); }
  var fm = function (v) { return fnum(v, 2); };
  return '<div class="grid">' +
    card("Forecast totals (" + cur + ")", "Each total is the sum of its monthly estimates. Free tier: enabled applies the 1 TiB monthly query allowance to every month; disabled assumes it is already used up.", pt, "") +
    card("Monthly cost trend", "free tier " + S.mode, chartLine(sb.cats, sb.series, fm), "c6") +
    card("Free tier enabled versus disabled", "scenario " + S.scenario, chartLine(fcm, [{ name: "enabled", values: ftc("total_cost_free_tier_enabled") }, { name: "disabled", values: ftc("total_cost_free_tier_disabled") }], fm), "c6") +
    card("Quarterly totals", "scenario " + S.scenario + ", free tier " + S.mode, qt, "c6") + "</div>";
};
PAGES.history = function () {
  var r = curRun();
  var rt = table([{ label: "Rank", num: 1, k: "run_rank" }, { label: "Run", k: "run_label" }, { label: "Profile", k: "selected_source_profile" }, { label: "Free tier (run)", k: "free_tier_mode" },
    { label: "History", get: function (x) { return String(x.historical_start_date).slice(0, 10) + " to " + String(x.historical_end_date).slice(0, 10) + " (" + x.historical_days_available + " days)"; } },
    { label: "Sufficiency", k: "data_sufficiency_status" }, { label: "Pricing date", get: function (x) { return String(x.pricing_retrieval_date).slice(0, 10); } }, { label: "Billing comparison", k: "actual_comparison_status" }], runs);
  var ch = V("v_scenario_changes").filter(function (x) { return x.free_tier_mode === S.mode && x.forecast_horizon_months === 12; }).sort(function (a, b) { return a.run_rank - b.run_rank || String(a.scenario_name).localeCompare(String(b.scenario_name)); });
  var mon = function (v) { return money(v); };
  var ct = table([{ label: "Run", k: "run_label" }, { label: "Scenario", k: "scenario_name" }, { label: "12-month total", num: 1, k: "total_estimated_cost", fmt: mon }, { label: "Previous run", num: 1, k: "previous_run_total_estimated_cost", fmt: mon },
    { label: "Change", num: 1, k: "change_vs_previous_run", fmt: mon }, { label: "Change %", num: 1, k: "change_vs_previous_run_ratio", fmt: pct }], ch);
  var li = function (t) { return t ? '<ul class="note">' + String(t).split("\n").filter(Boolean).map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul>" : empty(); };
  return '<div class="grid">' + card("Forecast runs", "Newest first. Runs are never overwritten; a run appears here only after its export was committed.", rt, "") +
    card("Change in annual cost since the previous run", "free tier " + S.mode + ", same source profile only. Empty until there is a second run.", ct, "") +
    card("Assumptions of the selected run", r.run_label, li(r.assumptions_text), "c6") + card("Limitations of the selected run", r.run_label, li(r.limitations_text), "c6") + "</div>";
};

/* ---------- shell ---------- */
var TABS = [["overview", "Overview"], ["usage", "Usage analytics"], ["cost", "Cost analysis"], ["forecast", "Forecasting"], ["history", "Forecast history"]];
function select(id, label, opts, val) {
  return '<label>' + esc(label) + '<select id="' + id + '">' + opts.map(function (o) { return '<option value="' + esc(o[0]) + '"' + (o[0] === val ? " selected" : "") + ">" + esc(o[1]) + "</option>"; }).join("") + "</select></label>";
}
function shell() {
  var r = curRun();
  $("sub").textContent = "Run " + r.run_label + " · " + r.historical_days_available + " days of history · prices retrieved " + String(r.pricing_retrieval_date).slice(0, 10);
  $("banner").innerHTML = "Every cost on these pages is an <b>estimate</b> at public list prices, not a billed amount, unless a row is marked ACTUAL. " + (r.data_sufficiency_status === "preliminary" ? "<b>Preliminary:</b> only " + esc(r.historical_days_available) + " days of history, so treat the forecast as a method demonstration." : "");
  var sc = scenarioNames(), md = modeNames();
  $("bar").innerHTML = select("s-run", "Forecast run", runs.map(function (x) { return [x.run_id, x.run_label + (x.run_rank === 1 ? " (latest)" : "")]; }), S.run) +
    select("s-mode", "Free-tier mode", md.map(function (m) { return [m, m]; }), S.mode) + select("s-scn", "Scenario", sc.map(function (s) { return [s, s]; }), S.scenario) +
    select("s-prof", "Usage profile", ["all", "pipeline"].map(function (p) { return [p, p]; }), S.profile);
  $("s-run").onchange = function () { S.run = this.value; setDefaults(); draw(); };
  $("s-mode").onchange = function () { S.mode = this.value; draw(); };
  $("s-scn").onchange = function () { S.scenario = this.value; draw(); };
  $("s-prof").onchange = function () { S.profile = this.value; draw(); };
  $("tabs").innerHTML = TABS.map(function (t) { return '<button role="tab" data-p="' + t[0] + '" aria-selected="' + (t[0] === S.page) + '">' + esc(t[1]) + "</button>"; }).join("");
  Array.prototype.forEach.call($("tabs").querySelectorAll("button"), function (b) { b.onclick = function () { S.page = b.getAttribute("data-p"); location.hash = S.page; draw(); }; });
  $("foot").textContent = "Generated " + META.generated_at + " from " + META.project + "." + META.dataset + " (read-only). The dashboard only selects and lays out figures the estimator calculated; it contains cost figures and no user identities.";
}
function draw() { shell(); $("page").innerHTML = PAGES[S.page](); }
function init() {
  if (!runs.length) {
    $("sub").textContent = "No published run yet";
    $("page").innerHTML = '<div class="card"><h2>Nothing to show</h2><p class="hint">The reporting views hold no completed run. Run <code>main.py forecast ... --export-bigquery</code> first.</p></div>';
    return;
  }
  var h = (location.hash || "").replace("#", "");
  if (PAGES[h]) S.page = h;
  S.run = runs[0].run_id; setDefaults();
  var q = new URLSearchParams(location.search);       // a shareable view: ?run=...&mode=enabled&scenario=high&profile=pipeline#cost
  if (q.get("run") && runs.some(function (r) { return r.run_id === q.get("run"); })) { S.run = q.get("run"); setDefaults(); }
  if (q.get("mode") && modeNames().indexOf(q.get("mode")) >= 0) S.mode = q.get("mode");
  if (q.get("scenario") && scenarioNames().indexOf(q.get("scenario")) >= 0) S.scenario = q.get("scenario");
  if (q.get("profile") === "all" || q.get("profile") === "pipeline") S.profile = q.get("profile");
  draw();
}
window.addEventListener("hashchange", function () { var h = location.hash.replace("#", ""); if (PAGES[h]) { S.page = h; if (runs.length) draw(); } });
init();
})();
</script>
</body>
</html>
"""
