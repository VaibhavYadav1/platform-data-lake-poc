"""Unit and HTTP smoke tests for store_health_dashboard (offline, no GCP required)."""
from __future__ import annotations

import datetime as dt
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # apps/

from store_health_dashboard import demo_data as dd  # noqa: E402
from store_health_dashboard import queries as q  # noqa: E402
from store_health_dashboard import server as srv  # noqa: E402

CFG = q.load_config()


def test_config_is_valid():
    assert CFG.project == "gks-datalake-poc2-dev"
    assert CFG.env == "dev"
    assert set(CFG.tenants) == {"A", "B"}


def test_all_catalog_queries_target_wh_and_enforce_partition_filters():
    d_from = dt.date(2026, 11, 1)
    d_to = dt.date(2026, 11, 30)
    for name in q.CATALOG:
        sql, params = q.build_query(CFG, name, date_from=d_from, date_to=d_to)
        assert "`gks-datalake-poc2-dev.wh_dev." in sql
        assert "{" not in sql
        if name == "alert_trend_daily":
            assert "alert_date BETWEEN @date_from AND @date_to" in sql
        if name == "work_orders":
            assert "opened_date BETWEEN @date_from AND @date_to" in sql
        if name == "loss_cases":
            assert "case_date BETWEEN @date_from AND @date_to" in sql
        if name == "alert_trend_weekly":
            assert "week_start BETWEEN @week_from AND @date_to" in sql
        if name in ("last_run_ingestion", "recent_runs", "last_run_events"):
            assert "alert_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)" in sql
            assert "event_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)" in sql
            assert "case_date >= DATE_SUB(@date_to, INTERVAL 365 DAY)" in sql
            assert ("date_to", "DATE", d_to) in params
        if name in ("alert_trend_daily", "work_orders", "loss_cases", "incident_causes"):
            assert ("date_from", "DATE", d_from) in params
            assert ("date_to", "DATE", d_to) in params


def test_unknown_query_raises():
    with pytest.raises(q.DashboardConfigError):
        q.build_query(CFG, "non_existent_query")


def test_layer_selection_and_validation():
    build_cfg = q.DashboardConfig(
        project=CFG.project,
        env=CFG.env,
        maximum_bytes_billed=CFG.maximum_bytes_billed,
        default_days=CFG.default_days,
        tenants=CFG.tenants,
        layer="build",
    )
    sql, _ = q.build_query(build_cfg, "store_health")
    assert "`gks-datalake-poc2-dev.build_dev.mv_store_health`" in sql

    bad_cfg = q.DashboardConfig(
        project=CFG.project,
        env=CFG.env,
        maximum_bytes_billed=CFG.maximum_bytes_billed,
        default_days=CFG.default_days,
        tenants=CFG.tenants,
        layer="raw",
    )
    with pytest.raises(q.DashboardConfigError):
        q.build_query(bad_cfg, "store_health")


def test_demo_bundle_counts_and_tenant_isolation():
    full = dd.generate_demo_bundle(days=30, tenant=None)
    assert len(full["store_health"]) == 41
    assert full["current_issues"]
    assert full["downtime_intervals"]
    assert len(full["alert_trend_daily"]) == 31
    assert len(full["last_run_ingestion"]) == 5
    assert full["last_run_meta"]["dbt_loaded_at"]
    assert full["last_run_meta"]["incremental_rows"] > 0
    assert full["recent_runs"]
    assert full["last_run_events"]

    ten_a = dd.generate_demo_bundle(days=30, tenant="A")
    assert len(ten_a["store_health"]) == 16
    assert {r["tenant_id"] for r in ten_a["store_health"]} == {"ACC00001"}
    assert {r["tenant_id"] for r in ten_a["current_issues"]} <= {"ACC00001"}
    assert {r["tenant_id"] for r in ten_a["last_run_events"]} <= {"ACC00001"}

    ten_b = dd.generate_demo_bundle(days=30, tenant="B")
    assert len(ten_b["store_health"]) == 8
    assert {r["tenant_id"] for r in ten_b["store_health"]} == {"ACC00005"}


def test_build_dashboard_payload_fallback_and_tenant_lock(monkeypatch):
    def fail_live(*_args, **_kwargs):
        raise RuntimeError("No network in sandbox")

    monkeypatch.setattr(srv, "fetch_live_bundle", fail_live)

    # Auto mode falls back cleanly to demo
    out = srv.build_dashboard_payload(CFG, mode="auto", days=14, cli_tenant=None, requested_tenant="A")
    assert out["mode"] == "demo"
    assert "No network in sandbox" in out["fallback_reason"]
    assert len(out["store_health"]) == 16

    # Live mode raises on failure
    with pytest.raises(RuntimeError):
        srv.build_dashboard_payload(CFG, mode="live", days=14)

    # Locked cli_tenant overrides requested_tenant in live mode
    seen = {}

    def fake_live(cfg, days=30, tenant=None):
        seen["tenant"] = tenant
        return {"mode": "live", "store_health": []}

    monkeypatch.setattr(srv, "fetch_live_bundle", fake_live)
    srv.build_dashboard_payload(CFG, mode="live", days=30, cli_tenant="A", requested_tenant=None)
    assert seen["tenant"] == "A"


def _invoke_handler(path: str) -> tuple[int, bytes]:
    """Invoke DashboardHandler in memory without binding a TCP socket."""
    out = io.BytesIO()
    handler = srv.DashboardHandler.__new__(srv.DashboardHandler)
    handler.cfg = CFG
    handler.mode = "demo"
    handler.cli_tenant = None
    handler.path = path
    handler.request_version = "HTTP/1.1"
    handler.headers = {}
    handler.wfile = out
    status_holder = {}

    def send_response(code, _message=None):
        status_holder["code"] = int(code)

    handler.send_response = send_response
    handler.send_header = lambda _k, _v: None
    handler.end_headers = lambda: None
    handler.do_GET()
    return status_holder["code"], out.getvalue()


def test_http_handler_endpoints():
    code, body = _invoke_handler("/api/health")
    health = json.loads(body.decode("utf-8"))
    assert code == 200 and health["status"] == "ok" and health["mode"] == "demo"

    code, body = _invoke_handler("/api/dashboard?days=7&tenant=B")
    dash = json.loads(body.decode("utf-8"))
    assert code == 200 and dash["mode"] == "demo" and len(dash["store_health"]) == 8
    assert dash["last_run_meta"]["dbt_loaded_at"]
    assert len(dash["last_run_ingestion"]) == 5

    code, body = _invoke_handler("/")
    html_text = body.decode("utf-8")
    assert code == 200 and "Store Health &amp; Fleet Operations" in html_text
    assert "Last Run Data Received by Warehouse" in html_text
    assert "Warehouse Ingestion (Last Run)" in html_text

    code, _ = _invoke_handler("/does-not-exist")
    assert code == 404
