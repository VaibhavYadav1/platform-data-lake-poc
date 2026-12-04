#!/usr/bin/env python3
"""AT-22: Case events arrive in raw_lpos within 5 minutes and deduplicate once in staging & fct_case.

Usage:
    python scripts/acceptance/at22_case_events.py [--raw-only] [--stg-dataset stg_dev] [--wh-dataset wh_dev]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def raw_case_probe_sql(project: str, raw_dataset: str = "raw_lpos") -> str:
    return f"""
        SELECT event_id, case_id, publish_time
        FROM `{project}.{raw_dataset}.case_event`
        WHERE publish_time > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 MINUTE)
          AND event_id = @event_id
        LIMIT 1
    """


def stg_duplicate_events_sql(project: str, stg_dataset: str) -> str:
    return f"""
        SELECT event_id, COUNT(*) AS row_count
        FROM `{project}.{stg_dataset}.stg_lpos__case_event`
        GROUP BY event_id
        HAVING COUNT(*) > 1
    """


def stg_collapsed_duplicates_sql(project: str, stg_dataset: str) -> str:
    return f"""
        SELECT COUNTIF(copies_received > 1) AS deduplicated_events,
               COALESCE(SUM(copies_received - 1), 0) AS extra_copies_dropped
        FROM `{project}.{stg_dataset}.stg_lpos__case_event`
    """


def fct_case_probe_sql(project: str, wh_dataset: str) -> str:
    return f"""
        SELECT case_id, g2_store_id, current_status, copies_received
        FROM `{project}.{wh_dataset}.fct_case`
        WHERE case_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)
          AND case_id = @case_id
    """


def run_at22(
    trigger_probe_fn: Callable[[], dict[str, Any]],
    poll_raw_fn: Callable[[str], dict[str, Any] | None],
    query_stg_dupes_fn: Callable[[], list[dict[str, Any]]],
    query_stg_dedup_stats_fn: Callable[[], dict[str, Any]],
    poll_fct_case_fn: Callable[[str], list[dict[str, Any]]] | None = None,
    raw_only: bool = False,
    raw_sla_s: float = 300.0,
    e2e_sla_s: float = 1200.0,
    poll_s: float = 5.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> tuple[bool, dict[str, Any]]:
    """Run AT-22 checks with injectable probe and BigQuery queries."""
    info = trigger_probe_fn()
    event_id = info["event_id"]
    case_id = info["case_id"]
    problems: list[str] = []

    raw_row, raw_latency_s = common.poll_until(
        lambda: poll_raw_fn(event_id),
        timeout_s=raw_sla_s,
        poll_s=poll_s,
        description=f"raw_lpos.case_event event_id={event_id}",
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )

    stg_dupes = query_stg_dupes_fn()
    dedup_stats = query_stg_dedup_stats_fn()
    if stg_dupes:
        problems.append(f"stg_lpos__case_event contains {len(stg_dupes)} un-deduplicated event_ids")

    fct_rows: list[dict[str, Any]] = []
    fct_latency_s: float | None = None
    if not raw_only and poll_fct_case_fn is not None:
        try:
            fct_rows, fct_latency_s = common.poll_until(
                lambda: poll_fct_case_fn(case_id) or None,
                timeout_s=e2e_sla_s,
                poll_s=max(poll_s, 10.0),
                description=f"wh.fct_case case_id={case_id}",
                sleep_fn=sleep_fn,
                clock_fn=clock_fn,
            )
            if len(fct_rows) != 1:
                problems.append(f"Expected 1 row in fct_case for {case_id}, got {len(fct_rows)}")
        except TimeoutError as exc:
            problems.append(str(exc))

    passed = raw_row is not None and raw_latency_s <= raw_sla_s and not problems
    return passed, {
        "probe": info,
        "raw_latency_s": round(raw_latency_s, 2),
        "stg_duplicate_rows": len(stg_dupes),
        "stg_dedup_stats": dedup_stats,
        "fct_case_rows": len(fct_rows),
        "fct_case_latency_s": round(fct_latency_s, 2) if fct_latency_s is not None else None,
        "raw_only": raw_only,
        "problems": problems,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AT-22: case-event probe, latency, and DQ35 deduplication")
    parser.add_argument("--project", default=common.DEFAULT_PROJECT)
    parser.add_argument("--topic", default=None, help="Full Pub/Sub topic (default: CASE_TOPIC or poc-case-events)")
    parser.add_argument("--stg-dataset", default="stg_dev")
    parser.add_argument("--wh-dataset", default="wh_dev")
    parser.add_argument("--raw-sla-seconds", type=float, default=300.0)
    parser.add_argument("--e2e-sla-seconds", type=float, default=1200.0)
    parser.add_argument("--raw-only", action="store_true", help="Gate G6 mode: skip fct_case check")
    args = parser.parse_args(argv)

    from google.cloud import bigquery

    bq = bigquery.Client(project=args.project)
    topic = args.topic or f"projects/{args.project}/topics/poc-case-events"

    raw_sql = raw_case_probe_sql(args.project)
    dupe_sql = stg_duplicate_events_sql(args.project, args.stg_dataset)
    dedup_sql = stg_collapsed_duplicates_sql(args.project, args.stg_dataset)
    fct_sql = fct_case_probe_sql(args.project, args.wh_dataset)

    def poll_raw(ev_id: str) -> dict[str, Any] | None:
        cfg = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("event_id", "STRING", ev_id)])
        rows = list(bq.query(raw_sql, job_config=cfg).result())
        return dict(rows[0].items()) if rows else None

    def query_dupes() -> list[dict[str, Any]]:
        return [dict(r.items()) for r in bq.query(dupe_sql).result()]

    def query_dedup_stats() -> dict[str, Any]:
        rows = [dict(r.items()) for r in bq.query(dedup_sql).result()]
        return rows[0] if rows else {"deduplicated_events": 0, "extra_copies_dropped": 0}

    def poll_fct(cid: str) -> list[dict[str, Any]]:
        cfg = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("case_id", "STRING", cid)])
        return [dict(r.items()) for r in bq.query(fct_sql, job_config=cfg).result()]

    try:
        passed, details = run_at22(
            trigger_probe_fn=lambda: common.run_simulator_probe(case=True, topic=topic),
            poll_raw_fn=poll_raw,
            query_stg_dupes_fn=query_dupes,
            query_stg_dedup_stats_fn=query_dedup_stats,
            poll_fct_case_fn=poll_fct,
            raw_only=args.raw_only,
            raw_sla_s=args.raw_sla_seconds,
            e2e_sla_s=args.e2e_sla_seconds,
        )
    except TimeoutError as exc:
        passed = False
        details = {"problems": [str(exc)], "raw_only": args.raw_only}

    stamp = common.utc_stamp()
    evidence = {"test": "AT-22", "timestamp": stamp, "project": args.project, "passed": passed, **details}
    path = common.write_evidence("at22", evidence)
    print(f"AT-22 {'PASS' if passed else 'FAIL'}. Evidence: {common.display_path(path)}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
