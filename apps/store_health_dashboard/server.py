"""Lightweight HTTP server for Store Health & Operations Dashboard."""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
from dataclasses import replace
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .demo_data import generate_demo_bundle
from .queries import DashboardConfig, fetch_live_bundle, load_config

HERE = Path(__file__).resolve().parent
STATIC_INDEX = HERE / "static" / "index.html"


def build_dashboard_payload(
    cfg: DashboardConfig,
    mode: str = "auto",
    days: int = 30,
    cli_tenant: str | None = None,
    requested_tenant: str | None = None,
) -> dict[str, Any]:
    """Resolve live BigQuery data or deterministic demo data."""
    effective_tenant = cli_tenant if cli_tenant is not None else requested_tenant
    if effective_tenant == "":
        effective_tenant = None

    if mode == "demo":
        return generate_demo_bundle(days=days, tenant=effective_tenant)

    try:
        # In live mode, never allow browser query param to escalate beyond cli_tenant.
        return fetch_live_bundle(cfg, days=days, tenant=cli_tenant)
    except Exception as exc:  # noqa: BLE001
        if mode == "live":
            raise
        bundle = generate_demo_bundle(days=days, tenant=effective_tenant)
        bundle["fallback_reason"] = f"{type(exc).__name__}: {str(exc)[:240]}"
        return bundle


class DashboardHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, cfg: DashboardConfig, mode: str, cli_tenant: str | None, **kwargs):
        self.cfg = cfg
        self.mode = mode
        self.cli_tenant = cli_tenant
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        sys.stderr.write(f"[dashboard] {self.address_string()} - {format % args}\n")

    def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_bytes: bytes) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html_bytes)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(html_bytes)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            if not STATIC_INDEX.exists():
                self._send_json({"error": "static/index.html missing"}, status=HTTPStatus.NOT_FOUND)
                return
            self._send_html(STATIC_INDEX.read_bytes())
            return

        if parsed.path == "/api/health":
            self._send_json({
                "status": "ok",
                "mode": self.mode,
                "project": self.cfg.project,
                "dataset": f"{self.cfg.layer}_{self.cfg.env}",
                "locked_tenant": self.cli_tenant,
            })
            return

        if parsed.path == "/api/dashboard":
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                days = int(qs.get("days", [str(self.cfg.default_days)])[0])
            except ValueError:
                days = self.cfg.default_days
            days = max(1, min(days, 365))
            req_tenant = qs.get("tenant", [None])[0]
            if req_tenant not in (None, "", "A", "B"):
                req_tenant = None
            req_mode = qs.get("mode", [self.mode])[0]
            if req_mode not in ("auto", "live", "demo"):
                req_mode = self.mode
            if self.mode == "demo":
                req_mode = "demo"
            try:
                payload = build_dashboard_payload(
                    self.cfg,
                    mode=req_mode,
                    days=days,
                    cli_tenant=self.cli_tenant,
                    requested_tenant=req_tenant,
                )
                self._send_json(payload)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": f"{type(exc).__name__}: {exc}"}, status=HTTPStatus.BAD_GATEWAY)
            return

        self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m store_health_dashboard", description="Store Health & Operations Dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8501)
    p.add_argument("--mode", choices=("auto", "live", "demo"), default="auto",
                   help="auto tries BigQuery then falls back to demo; live requires BigQuery; demo is offline")
    p.add_argument("--layer", choices=("wh", "build"), default="wh",
                   help="BigQuery dataset layer: wh (default, RLS-enforced) or build (dbt staging build)")
    p.add_argument("--tenant", choices=("A", "B"), default=None,
                   help="Optional tenant SA to impersonate (locks dashboard to that tenant's RLS view)")
    p.add_argument("--config", type=Path, default=HERE / "config.yaml")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    cfg = replace(load_config(args.config), layer=args.layer)
    handler = partial(DashboardHandler, cfg=cfg, mode=args.mode, cli_tenant=args.tenant)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(
        f"Store Health Dashboard running at http://{args.host}:{args.port} "
        f"(mode={args.mode}, project={cfg.project}, dataset={cfg.layer}_{cfg.env}, tenant={args.tenant or 'ADC'})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down dashboard server.", flush=True)
    finally:
        server.server_close()
    return 0
