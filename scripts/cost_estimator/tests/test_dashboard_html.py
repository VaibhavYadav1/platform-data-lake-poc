"""The HTML dashboard generator: what it reads, what it writes, and (when Chrome is installed) what the page actually renders."""
import html as htmllib
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone

import pytest

import dashboard_export as de
import dashboard_html as dh
import main
from dashboard_fixtures import make_input

NOW = datetime(2026, 11, 30, 7, 15, tzinfo=timezone.utc)


def view_rows(book, **kw):
    """The 11 views' rows, built the way the SQL views build them, from the exporter's own records (so the page is tested on realistic data)."""
    inp = make_input(book, **kw)
    rec = de.build_records(inp, "run-1", "run-1-x1")
    meta = de.build_metadata(inp, "run-1", "run-1-x1", NOW, "SUCCEEDED")
    extra = {"run_label": "2026-11-30 07:15 UTC | all | free tier %s" % meta["free_tier_mode"], "run_rank": 1, "is_latest_run": True, "execution_timestamp": meta["execution_timestamp"],
             "selected_source_profile": meta["selected_source_profile"], "data_sufficiency_status": meta["data_sufficiency_status"]}
    run = {k: v for k, v in meta.items() if k not in ("assumptions", "limitations")}
    run.update(extra, assumptions_text="\n".join(meta["assumptions"]), limitations_text="\n".join(meta["limitations"]))
    add = lambda rows: [{**r, **extra} for r in rows]  # noqa: E731
    f = rec[de.T_FORECASTS]
    pivot = {}
    for r in f:
        k = (r["scenario_name"], r["forecast_month"])
        d = pivot.setdefault(k, {**extra, "run_id": "run-1", "scenario_name": k[0], "growth_percentage": r["growth_percentage"], "forecast_month": k[1], "currency": r["currency"]})
        d["total_cost_free_tier_%s" % r["free_tier_mode"]] = r["total_estimated_cost"]
        if r["free_tier_mode"] == "enabled":
            d["free_tier_deduction_when_enabled"] = r["free_tier_deduction"]
    prev = {"previous_run_total_estimated_cost": None, "change_vs_previous_run": None, "change_vs_previous_run_ratio": None}
    return {"v_runs": [run], "v_kpi_latest": [], "v_usage_daily": add(rec[de.T_USAGE_DAILY]), "v_usage_baseline": add(rec[de.T_USAGE_BASELINE]), "v_forecasts": add(f),
            "v_cost_breakdown": add(rec[de.T_BREAKDOWN]), "v_scenarios": add(rec[de.T_SCENARIOS]), "v_actual_vs_estimated": [{**r, **extra, "actual_comparison_status": meta["actual_comparison_status"]} for r in rec[de.T_ACTUAL]],
            "v_free_tier_comparison": list(pivot.values()), "v_forecast_changes": [{**r, **prev} for r in add(f)], "v_scenario_changes": [{**r, **prev} for r in add(rec[de.T_SCENARIOS])]}


class RecordingRunner:
    def __init__(self, data, fail=None):
        self.data, self.sql, self.fail = data, [], fail

    def query(self, sql, params=None):
        self.sql.append(sql)
        if self.fail:
            raise self.fail
        return self.data[re.search(r"\.(v_\w+)`", sql).group(1)]


# ---------------------------------------------------------------- reading and writing

def test_it_reads_exactly_the_eleven_views_with_selects_only(book):
    r = RecordingRunner(view_rows(book))
    data = dh.fetch(r, "p", "d")
    assert list(data) == dh.VIEWS and len(dh.VIEWS) == 11 and len(r.sql) == 11
    assert all(s.strip().upper().startswith("SELECT") for s in r.sql) and all(re.fullmatch(r"SELECT \* FROM `p\.d\.v_\w+`", s) for s in r.sql)


def test_the_page_is_one_self_contained_file_with_no_external_reference(book):
    out = dh.render(view_rows(book), "2026-12-01T00:00:00+00:00", "p", "d")
    assert out.startswith("<!doctype html>") and out.count("<script") == 3 and "</html>" in out
    assert not re.search(r"https?://|src=|<link|@import|url\(|fetch\(|XMLHttpRequest|WebSocket|navigator\.sendBeacon", out)       # nothing is loaded or sent anywhere
    payload = re.search(r'<script id="data" type="application/json">(.*?)</script>', out, flags=re.S).group(1)
    assert set(json.loads(payload)) == set(dh.VIEWS) and json.loads(payload)["v_forecasts"]


def test_data_cannot_break_out_of_the_embedded_json(book):
    rows = view_rows(book)
    rows["v_runs"][0]["limitations_text"] = "</script><script>alert(1)</script> & <!-- x"
    out = dh.render(rows, "t", "p", "d")
    assert out.count("</script>") == 3 and out.count("<script") == 3 and "<script>alert" not in out
    payload = re.search(r'<script id="data" type="application/json">(.*?)</script>', out, flags=re.S).group(1)
    assert "<" not in payload and ">" not in payload and "&" not in payload                              # no '</script>', and no '<!--' + '<script' either
    assert json.loads(payload)["v_runs"][0]["limitations_text"] == "</script><script>alert(1)</script> & <!-- x"         # decodes back to the original text exactly


def test_dates_decimals_and_missing_views_are_handled(book):
    from datetime import date
    from decimal import Decimal
    out = dh.render({"v_runs": [{"d": date(2026, 12, 1), "t": datetime(2026, 12, 1, 8, tzinfo=timezone.utc), "x": Decimal("1.5")}]}, "t", "p", "d")
    payload = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', out, flags=re.S).group(1))
    assert payload["v_runs"][0] == {"d": "2026-12-01", "t": "2026-12-01T08:00:00+00:00", "x": 1.5} and payload["v_forecasts"] == []
    with pytest.raises(TypeError):
        dh.render({"v_runs": [{"bad": object()}]}, "t", "p", "d")


def test_the_command_writes_the_file_reads_only_and_never_exports(monkeypatch, capsys, tmp_path, book):
    runner = RecordingRunner(view_rows(book))
    monkeypatch.setattr(main, "make_runner", lambda project, location: runner)
    monkeypatch.setattr(main, "make_reporting_writer", lambda *a: (_ for _ in ()).throw(AssertionError("the dashboard must not write to BigQuery")))
    out = tmp_path / "sub" / "dash.html"
    saved = tmp_path / "rows.json"
    rc = main.main(["dashboard-html", "--out", str(out), "--save-data", str(saved)])
    err = capsys.readouterr().err
    assert rc == 0 and out.read_text(encoding="utf-8").startswith("<!doctype html>") and "1 run(s)" in err and "11 views" in err
    assert len(runner.sql) == 11 and set(json.loads(saved.read_text())) == set(dh.VIEWS)
    out2 = tmp_path / "again.html"
    assert main.main(["dashboard-html", "--out", str(out2), "--data-json", str(saved)]) == 0 and out2.exists()         # offline from saved rows, no BigQuery


def test_a_failing_read_is_a_clear_error_and_no_file_is_written(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(main, "make_runner", lambda project, location: RecordingRunner({}, fail=PermissionError("Access Denied: v_runs")))
    out = tmp_path / "dash.html"
    rc = main.main(["dashboard-html", "--out", str(out)])
    err = capsys.readouterr().err
    assert rc == 2 and "reporting views" in err and "Access Denied" in err and not out.exists()
    assert main.main(["dashboard-html", "--out", str(out), "--data-json", str(tmp_path / "missing.json")]) == 2


def test_an_empty_reporting_dataset_still_produces_a_page_and_a_warning(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(main, "make_runner", lambda project, location: RecordingRunner({v: [] for v in dh.VIEWS}))
    out = tmp_path / "dash.html"
    assert main.main(["dashboard-html", "--out", str(out)]) == 0
    assert "no completed run" in capsys.readouterr().err and "No published run yet" in out.read_text(encoding="utf-8")


# ---------------------------------------------------------------- the rendered page (needs Chrome; skipped when it is not installed)

def find_chrome():
    for p in (os.environ.get("CHROME_PATH"), r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              shutil.which("google-chrome") or "", shutil.which("chromium") or "", shutil.which("chrome") or ""):
        if p and os.path.exists(p):
            return p
    return None


CHROME = find_chrome()
needs_chrome = pytest.mark.skipif(CHROME is None, reason="Chrome is not installed: the rendered-page checks are skipped")


def render_text(path, query="", page="overview"):
    url = "file:///" + str(path).replace("\\", "/") + query + "#" + page
    p = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--virtual-time-budget=4000", "--dump-dom", url], capture_output=True, text=True, timeout=90)
    dom = p.stdout
    assert "Uncaught" not in dom and "SyntaxError" not in dom
    t = re.sub(r"<script.*?</script>|<style.*?</style>|<title>.*?</title>", " ", dom, flags=re.S)
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]*>", " ", t)))                # a tag is a word break: "...cost" + "USD 8.17" must not run together


@pytest.fixture(scope="module")
def page_file(tmp_path_factory, book):
    rows = view_rows(book)
    path = tmp_path_factory.mktemp("dash") / "d.html"
    path.write_text(dh.render(rows, "2026-12-01T00:00:00+00:00", "p", "d"), encoding="utf-8")
    return path, rows


def money(x):
    return "{:,.4f}".format(x)


@needs_chrome
def test_the_overview_page_shows_the_runs_own_figures(page_file):
    path, rows = page_file
    sc = {(r["scenario_name"], r["free_tier_mode"], r["forecast_horizon_months"]): r["total_estimated_cost"] for r in rows["v_scenarios"]}
    mode = rows["v_runs"][0]["free_tier_mode"]
    t = render_text(path)
    assert "BigQuery Cost Estimator" in t and "not a billed amount" in t and "Preliminary" in t
    assert "Monthly estimated cost USD %s" % money(sc[("baseline", mode, 1)]) in t and "Annual estimated cost USD %s" % money(sc[("baseline", mode, 12)]) in t
    for chart in ("Monthly forecast by scenario", "Cost comparison across scenarios", "Query processing versus storage", "Free-tier impact"):
        assert chart in t


@needs_chrome
def test_the_view_links_switch_mode_scenario_and_profile(page_file):
    path, rows = page_file
    sc = {(r["scenario_name"], r["free_tier_mode"], r["forecast_horizon_months"]): r["total_estimated_cost"] for r in rows["v_scenarios"]}
    t = render_text(path, "?mode=disabled&scenario=high", "forecast")
    assert money(sc[("high", "disabled", 12)]) in t and "free tier disabled" in t and "scenario high" in t
    t = render_text(path, "?mode=enabled&scenario=moderate", "overview")
    assert "Monthly estimated cost USD %s" % money(sc[("baseline", "enabled", 1)]) in t and "free tier enabled" in t and "selected view: enabled" in t
    assert "Baseline statistics, profile pipeline" in render_text(path, "?profile=pipeline", "usage")
    assert "Baseline statistics, profile all" in render_text(path, "?mode=nonsense&scenario=nope&profile=bogus&run=none", "usage")         # unknown values are ignored


@needs_chrome
def test_every_page_renders_without_script_errors_and_without_identities(page_file):
    path, rows = page_file
    pages = {pg: render_text(path, "", pg) for pg in ("overview", "usage", "cost", "forecast", "history")}
    assert all(len(t) > 400 for t in pages.values())
    assert "Actual billed versus estimated" in pages["cost"] and "ACTUAL (billed)" in pages["cost"] and "ESTIMATE (list price)" in pages["cost"] and "billing data is incomplete" in pages["cost"]
    assert "Q1 (2026-12 to 2027-02)" in pages["forecast"] and "Q4 (2027-09 to 2027-11)" in pages["forecast"] and "Empty until there is a second run" in pages["history"]
    alltext = " ".join(pages.values())
    assert not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}", alltext)
