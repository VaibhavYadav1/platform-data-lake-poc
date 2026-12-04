#!/usr/bin/env python3
"""AT-23: Unwritable/poison case events are rejected or routed to the dead-letter subscription.

Publishes a valid Avro case-event JSON payload whose `event_ts` is year 10000 (`253402300800000000`
microseconds), outside BigQuery's TIMESTAMP range (`0001-01-01`..`9999-12-31`).
Passes when EITHER:
  1. Pub/Sub refuses the message at publish time (`rejected_at_publish`), OR
  2. After Pub/Sub retry backoff, the message lands on `poc-case-events-dlq-sub` and never in `raw_lpos.case_event`.

Messages pulled from the DLQ are intentionally NOT acked (matching guide §17 Phase 12) so they remain as evidence.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

YEAR_10000_MICROS = 253402300800000000  # 10000-01-01T00:00:00Z in microseconds


def build_poison_message(event_id: str | None = None, store_id: str = "S101") -> dict[str, Any]:
    """Build wrapped Avro CaseEvent dict with out-of-range year-10000 BigQuery TIMESTAMP."""
    eid = event_id or f"at23-poison-{uuid.uuid4().hex[:10]}"
    return {
        "event_id": eid,
        "case_id": f"CASE-POISON-{uuid.uuid4().hex[:6]}",
        "event_type": "CASE_OPENED",
        "event_ts": YEAR_10000_MICROS,
        "g2_store_id": store_id,
        "offender_token": None,
        "case_status": "OPEN",
        "loss_amount": None,
        "items_count": None,
    }


def raw_contains_event_sql(project: str, raw_dataset: str = "raw_lpos") -> str:
    return f"""
        SELECT COUNT(*)
        FROM `{project}.{raw_dataset}.case_event`
        WHERE event_id = @event_id
    """


def run_at23(
    publish_fn: Callable[[bytes], str],
    pull_dlq_fn: Callable[[str], dict[str, Any] | None],
    raw_count_fn: Callable[[str], int],
    timeout_s: float = 420.0,
    poll_s: float = 15.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> tuple[bool, dict[str, Any]]:
    """Run AT-23 dead-letter / publish-rejection verification."""
    msg = build_poison_message()
    event_id = msg["event_id"]
    payload = json.dumps(msg).encode("utf-8")

    try:
        message_id = publish_fn(payload)
    except Exception as exc:
        # Guide §17 Phase 12: schema/publish rejection is also valid proof the poison pill cannot enter BigQuery.
        raw_hits = raw_count_fn(event_id)
        passed = raw_hits == 0
        return passed, {
            "event_id": event_id,
            "mode": "rejected_at_publish",
            "publish_error": str(exc),
            "raw_lpos_hits": raw_hits,
        }

    dlq_hit, elapsed = common.poll_until(
        lambda: pull_dlq_fn(event_id),
        timeout_s=timeout_s,
        poll_s=poll_s,
        description=f"DLQ message for event_id={event_id}",
        sleep_fn=sleep_fn,
        clock_fn=clock_fn,
    )
    raw_hits = raw_count_fn(event_id)
    passed = dlq_hit is not None and raw_hits == 0
    return passed, {
        "event_id": event_id,
        "mode": "dead_letter_subscription",
        "message_id": message_id,
        "dlq_latency_s": round(elapsed, 2),
        "dlq_message": dlq_hit,
        "raw_lpos_hits": raw_hits,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AT-23: dead-letter topic verification for unwritable case events")
    parser.add_argument("--project", default=common.DEFAULT_PROJECT)
    parser.add_argument("--topic", default="poc-case-events")
    parser.add_argument("--dlq-sub", default="poc-case-events-dlq-sub")
    parser.add_argument("--timeout-seconds", type=float, default=420.0)
    args = parser.parse_args(argv)

    from google.cloud import bigquery, pubsub_v1

    bq = bigquery.Client(project=args.project)
    publisher = pubsub_v1.PublisherClient()
    subscriber = pubsub_v1.SubscriberClient()

    topic_path = args.topic if args.topic.startswith("projects/") else f"projects/{args.project}/topics/{args.topic}"
    sub_path = (
        args.dlq_sub
        if args.dlq_sub.startswith("projects/")
        else f"projects/{args.project}/subscriptions/{args.dlq_sub}"
    )

    def publish(data: bytes) -> str:
        return publisher.publish(topic_path, data).result()

    def pull_dlq(event_id: str) -> dict[str, Any] | None:
        resp = subscriber.pull(request={"subscription": sub_path, "max_messages": 20})
        for received in resp.received_messages:
            raw_data = received.message.data.decode("utf-8", errors="replace")
            if event_id in raw_data:
                # Intentionally DO NOT acknowledge so the poison message remains inspectable as evidence.
                return {
                    "ack_id": received.ack_id,
                    "message_id": received.message.message_id,
                    "attributes": dict(received.message.attributes),
                    "data": raw_data,
                }
        return None

    def raw_count(event_id: str) -> int:
        cfg = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("event_id", "STRING", event_id)])
        return int(list(bq.query(raw_contains_event_sql(args.project), job_config=cfg).result())[0][0])

    try:
        passed, details = run_at23(
            publish_fn=publish,
            pull_dlq_fn=pull_dlq,
            raw_count_fn=raw_count,
            timeout_s=args.timeout_seconds,
        )
    except TimeoutError as exc:
        passed = False
        details = {"mode": "dead_letter_subscription", "error": str(exc)}

    stamp = common.utc_stamp()
    evidence = {"test": "AT-23", "timestamp": stamp, "project": args.project, "passed": passed, **details}
    path = common.write_evidence("at23", evidence)
    print(f"AT-23 {'PASS' if passed else 'FAIL'}. Evidence: {common.display_path(path)}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
