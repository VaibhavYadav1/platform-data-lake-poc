#!/usr/bin/env python3
"""AT-16: End-to-end latency probe (G2 -> Datastream -> dbt -> wh_<env>.fct_alert & mv_store_health).

Runs `python -m simulator probe` (internal probe store S999 / device D999) N times and verifies each probe
becomes visible in both `wh_<env>.fct_alert` and `wh_<env>.mv_store_health` within the 20-minute SLA.

Usage:
    python scripts/acceptance/at16_latency_probe.py [--probes 5] [--wh-dataset wh_dev] [--sla-minutes 20]
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

PROBE_STORE_ID = "S999"


def fct_alert_probe_sql(project: str, wh_dataset: str) -> str:
    return f"""
        SELECT incident_id, status_name, is_open, is_deleted, _source_updated_at
        FROM `{project}.{wh_dataset}.fct_alert`
        WHERE store_id = '{PROBE_STORE_ID}'
          AND alert_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)
          AND incident_id = @incident_id
        LIMIT 1
    """


def mv_store_health_probe_sql(project: str, wh_dataset: str) -> str:
    return f"""
        SELECT store_id, status_color, status_reason, total_alert_count, driving_incident_id,
               last_alert_start, _source_updated_at
        FROM `{project}.{wh_dataset}.mv_store_health`
        WHERE store_id = '{PROBE_STORE_ID}'
        LIMIT 1
    """


def _parse_ts(val: Any) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if isinstance(val, str):
        return datetime.fromisoformat(val.replace("Z", "+00:00"))
    return None


def alert_is_visible(row: dict[str, Any] | None, probe_info: dict[str, Any]) -> bool:
    """True when `wh.fct_alert` shows the probed incident state at or after `probed_at`."""
    if not row:
        return False
    probed_at = _parse_ts(probe_info["probed_at"])
    seen_ts = _parse_ts(row.get("_source_updated_at"))
    if probed_at is None or seen_ts is None or seen_ts < probed_at:
        return False
    return bool(row.get("is_open")) is bool(probe_info["expected_open"])


def store_health_reflects_probe(row: dict[str, Any] | None, probe_info: dict[str, Any]) -> bool:
    """True when `wh.mv_store_health` reflects the S999 probe update."""
    if not row:
        return False
    probed_at = _parse_ts(probe_info["probed_at"])
    seen_ts = _parse_ts(row.get("_source_updated_at"))
    if probed_at is None or seen_ts is None or seen_ts < probed_at:
        return False
    if probe_info["expected_open"]:
        return row.get("driving_incident_id") == probe_info["incident_id"] or int(row.get("total_alert_count") or 0) >= 1
    return True


def evaluate_probe_results(results: list[dict[str, Any]], sla_seconds: float) -> bool:
    """Pass iff every probe appeared in both `fct_alert` and `mv_store_health` within `sla_seconds`."""
    if not results:
        return False
    return all(
        r.get("passed")
        and r.get("fct_alert_latency_s") is not None
        and r.get("mv_store_health_latency_s") is not None
        and r["fct_alert_latency_s"] <= sla_seconds
        and r["mv_store_health_latency_s"] <= sla_seconds
        for r in results
    )


def run_probes(
    trigger_probe_fn: Callable[[], dict[str, Any]],
    query_fct_alert_fn: Callable[[str], dict[str, Any] | None],
    query_store_health_fn: Callable[[], dict[str, Any] | None],
    probes: int = 5,
    sla_seconds: float = 1200.0,
    poll_seconds: float = 15.0,
    interval_seconds: float = 0.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> tuple[bool, list[dict[str, Any]]]:
    """Execute N probes and measure latency into `fct_alert` and `mv_store_health`."""
    results: list[dict[str, Any]] = []
    for idx in range(probes):
        if idx > 0 and interval_seconds > 0:
            sleep_fn(interval_seconds)

        info = trigger_probe_fn()
        incident_id = info["incident_id"]
        entry: dict[str, Any] = {
            "probe_index": idx + 1,
            "incident_id": incident_id,
            "action": info.get("action"),
            "probed_at": info["probed_at"],
            "fct_alert_latency_s": None,
            "mv_store_health_latency_s": None,
            "passed": False,
        }
        try:
            def check_alert():
                row = query_fct_alert_fn(incident_id)
                return row if alert_is_visible(row, info) else None

            alert_row, alert_elapsed = common.poll_until(
                check_alert,
                timeout_s=sla_seconds,
                poll_s=poll_seconds,
                description=f"wh.fct_alert probe {incident_id}",
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
            )
            entry["fct_alert_latency_s"] = round(alert_elapsed, 2)
            entry["fct_alert_status"] = alert_row.get("status_name")

            def check_health():
                row = query_store_health_fn()
                return row if store_health_reflects_probe(row, info) else None

            remaining = max(1.0, sla_seconds - alert_elapsed)
            health_row, health_extra = common.poll_until(
                check_health,
                timeout_s=remaining,
                poll_s=poll_seconds,
                description=f"wh.mv_store_health probe {incident_id}",
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
            )
            entry["mv_store_health_latency_s"] = round(alert_elapsed + health_extra, 2)
            entry["mv_store_health_color"] = health_row.get("status_color")
            entry["passed"] = (
                entry["fct_alert_latency_s"] <= sla_seconds and entry["mv_store_health_latency_s"] <= sla_seconds
            )
        except TimeoutError as exc:
            entry["error"] = str(exc)
            entry["passed"] = False

        results.append(entry)

    return evaluate_probe_results(results, sla_seconds), results


def _bq_fetch_one(bq_client: Any, sql: str, params: list[Any] | None = None) -> dict[str, Any] | None:
    from google.cloud import bigquery

    cfg = bigquery.QueryJobConfig(query_parameters=params or [])
    rows = list(bq_client.query(sql, job_config=cfg).result())
    return dict(rows[0].items()) if rows else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AT-16: latency probe from G2 S999 to wh_<env>.mv_store_health")
    parser.add_argument("--project", default=common.DEFAULT_PROJECT)
    parser.add_argument("--wh-dataset", default="wh_dev")
    parser.add_argument("--probes", type=int, default=5, help="Number of probes to send (default: 5)")
    parser.add_argument("--sla-minutes", type=float, default=20.0, help="Latency SLA in minutes (default: 20)")
    parser.add_argument("--poll-seconds", type=float, default=15.0)
    parser.add_argument("--interval-seconds", type=float, default=0.0, help="Wait between probes in seconds")
    parser.add_argument("--pg-port", type=int, default=None, help="Override PG_PORT when calling simulator probe")
    args = parser.parse_args(argv)

    from google.cloud import bigquery

    client = bigquery.Client(project=args.project)
    env_overrides = {"PG_PORT": str(args.pg_port)} if args.pg_port is not None else None
    alert_sql = fct_alert_probe_sql(args.project, args.wh_dataset)
    health_sql = mv_store_health_probe_sql(args.project, args.wh_dataset)

    passed, results = run_probes(
        trigger_probe_fn=lambda: common.run_simulator_probe(case=False, extra_env=env_overrides),
        query_fct_alert_fn=lambda inc_id: _bq_fetch_one(
            client, alert_sql, [bigquery.ScalarQueryParameter("incident_id", "STRING", inc_id)]
        ),
        query_store_health_fn=lambda: _bq_fetch_one(client, health_sql),
        probes=args.probes,
        sla_seconds=args.sla_minutes * 60.0,
        poll_seconds=args.poll_seconds,
        interval_seconds=args.interval_seconds,
    )

    stamp = common.utc_stamp()
    evidence = {
        "test": "AT-16",
        "timestamp": stamp,
        "project": args.project,
        "wh_dataset": args.wh_dataset,
        "sla_minutes": args.sla_minutes,
        "passed": passed,
        "results": results,
    }
    path = common.write_evidence("at16", evidence)
    print(f"AT-16 {'PASS' if passed else 'FAIL'} ({sum(r['passed'] for r in results)}/{len(results)} probes). "
          f"Evidence: {common.display_path(path)}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
