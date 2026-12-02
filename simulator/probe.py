"""Latency probes for POC A acceptance tests (AT-16 and AT-22).

- `probe_g2(conn)`: creates or resolves an alert incident on the internal-only probe store S999 / D999 (AT-16),
  writing matching g2.alert_incidents and g2.alert_history rows.
- `probe_case(topic)`: publishes one unique case event to Pub/Sub `poc-case-events` (AT-22).

This module deliberately avoids `simulator.seed`, `simulator.batches`, and `data_lake_schema` so it works inside the
lightweight `poc-source-simulator` runtime image as well as local developer environments.
"""

from __future__ import annotations

import json
import random
import uuid
from datetime import datetime, timezone
from typing import Any

from . import baseline, case_events

INCIDENT_COLS = [
    "incident_id",
    "alert_id",
    "store_id",
    "alert_type_id",
    "brand_id",
    "assigned_user_id",
    "device_id",
    "location_name",
    "next_step_action",
    "created_at",
    "resolved_at",
    "current_status",
    "priority",
]
NOT_STARTED = "Not Started"
RESOLVED = "Resolved"


class ProbeError(Exception):
    """Raised when a latency probe cannot run (missing seed rows, missing topic/dependencies)."""


def _next_id(cur, query: str, prefix: str, width: int) -> str:
    cur.execute(query)
    val = cur.fetchone()[0]
    num = int(val[len(prefix):]) + 1 if val else 1
    return f"{prefix}{num:0{width}d}"


def _insert_history(
    cur,
    history_id: str,
    incident_id: str,
    at: datetime,
    event_type: str,
    previous_status: str | None,
    new_status: str,
) -> None:
    cur.execute(
        "INSERT INTO g2.alert_history (history_id, incident_id, event_timestamp, event_type, "
        "previous_status, new_status, changed_by_user_id, comments) "
        "VALUES (%s, %s, %s, %s, %s, %s, NULL, %s)",
        (history_id, incident_id, at, event_type, previous_status, new_status, "AT-16 latency probe"),
    )


def probe_g2(conn, now: datetime | None = None) -> dict[str, Any]:
    """Toggle an alert incident on probe store S999 / device D999 in G2 (AT-16).

    If S999/D999 currently has open incident(s), resolves them so `mv_store_health` transitions toward GREEN.
    Otherwise opens a new incident on S999/D999 so `fct_alert` receives a new incident and `mv_store_health` reflects
    the open probe alert.
    """
    now = now or datetime.now(timezone.utc)
    with conn.cursor() as cur:
        cur.execute("SELECT brand_id FROM g2.stores WHERE store_id = %s", (baseline.PROBE_STORE_ID,))
        store_row = cur.fetchone()
        if not store_row:
            raise ProbeError(f"Probe store {baseline.PROBE_STORE_ID} not found in g2.stores (run seed first)")
        brand_id = store_row[0]

        cur.execute(
            "SELECT device_type, installed_location FROM g2.device_locations WHERE device_id = %s",
            (baseline.PROBE_DEVICE_ID,),
        )
        device_row = cur.fetchone()
        if not device_row:
            raise ProbeError(f"Probe device {baseline.PROBE_DEVICE_ID} not found in g2.device_locations (run seed first)")
        device_type, installed_location = device_row

        cur.execute("SELECT status_name, next_step_action FROM g2.statuses")
        status_actions = dict(cur.fetchall())
        resolved_action = status_actions.get(RESOLVED, "No further action required")

        cur.execute(
            "SELECT incident_id, current_status FROM g2.alert_incidents "
            "WHERE store_id = %s AND device_id = %s AND resolved_at IS NULL "
            "ORDER BY created_at DESC, incident_id DESC",
            (baseline.PROBE_STORE_ID, baseline.PROBE_DEVICE_ID),
        )
        open_rows = cur.fetchall()

        history_id = _next_id(cur, "SELECT max(history_id) FROM g2.alert_history", "H", 7)
        if open_rows:
            next_h_num = int(history_id[1:])
            for incident_id, prev_status in open_rows:
                cur.execute(
                    "UPDATE g2.alert_incidents "
                    "SET resolved_at = %s, current_status = %s, next_step_action = %s "
                    "WHERE incident_id = %s",
                    (now, RESOLVED, resolved_action, incident_id),
                )
                _insert_history(cur, f"H{next_h_num:07d}", incident_id, now, "RESOLVED", prev_status, RESOLVED)
                next_h_num += 1
            conn.commit()
            return {
                "mode": "g2",
                "action": "resolved",
                "incident_id": open_rows[0][0],
                "resolved_count": len(open_rows),
                "store_id": baseline.PROBE_STORE_ID,
                "device_id": baseline.PROBE_DEVICE_ID,
                "status": RESOLVED,
                "expected_open": False,
                "probed_at": now.isoformat(),
            }

        cur.execute(
            "SELECT alert_type_id, default_priority, not_started_next_step_action "
            "FROM g2.alert_types WHERE is_active AND device_type = %s "
            "ORDER BY CASE default_priority WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1 ELSE 2 END, alert_type_id "
            "LIMIT 1",
            (device_type,),
        )
        at_row = cur.fetchone()
        if not at_row:
            raise ProbeError(f"No active alert_type for probe device_type {device_type!r}")
        alert_type_id, priority, not_started_action = at_row

        incident_id = _next_id(cur, "SELECT max(incident_id) FROM g2.alert_incidents", "INC", 6)
        alert_id = f"ALR-{baseline.PROBE_DEVICE_ID}-{alert_type_id}"
        row = {
            "incident_id": incident_id,
            "alert_id": alert_id,
            "store_id": baseline.PROBE_STORE_ID,
            "alert_type_id": alert_type_id,
            "brand_id": brand_id,
            "assigned_user_id": None,
            "device_id": baseline.PROBE_DEVICE_ID,
            "location_name": installed_location,
            "next_step_action": not_started_action or status_actions.get(NOT_STARTED, "Investigate alert"),
            "created_at": now,
            "resolved_at": None,
            "current_status": NOT_STARTED,
            "priority": priority,
        }
        cur.execute(
            f"INSERT INTO g2.alert_incidents ({', '.join(INCIDENT_COLS)}) "
            f"VALUES ({', '.join(['%s'] * len(INCIDENT_COLS))})",
            [row[c] for c in INCIDENT_COLS],
        )
        _insert_history(cur, history_id, incident_id, now, "CREATED", None, NOT_STARTED)

    conn.commit()
    return {
        "mode": "g2",
        "action": "opened",
        "incident_id": incident_id,
        "alert_id": alert_id,
        "store_id": baseline.PROBE_STORE_ID,
        "device_id": baseline.PROBE_DEVICE_ID,
        "status": NOT_STARTED,
        "expected_open": True,
        "probed_at": now.isoformat(),
    }


def probe_case(
    topic: str | None,
    store_id: str = "S101",
    rng: random.Random | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Publish a single probe case event to Pub/Sub and record its timestamp and IDs (AT-22)."""
    if not topic:
        raise ProbeError("Pub/Sub topic is required for `probe --case` (pass --topic or set CASE_TOPIC)")

    now = now or datetime.now(timezone.utc)
    rng = rng or random.Random()
    event_id = f"probe-{uuid.uuid4().hex[:12]}"
    case_id = f"case-probe-{uuid.uuid4().hex[:8]}"
    message = case_events._build_case_event_message(
        event_id=event_id,
        case_id=case_id,
        event_type="CASE_OPENED",
        event_ts=now,
        g2_store_id=store_id,
        case_status="OPEN",
        offender_token=None,
        loss_amount=round(rng.uniform(25.0, 150.0), 2),
        items_count=1,
    )
    payload = json.dumps(message).encode("utf-8")
    try:
        message_ids = case_events.publish_payloads(topic, [payload])
    except ImportError as exc:
        raise ProbeError(f"google-cloud-pubsub not installed: {exc}") from exc

    return {
        "mode": "case",
        "topic": topic,
        "message_id": message_ids[0],
        "event_id": event_id,
        "case_id": case_id,
        "g2_store_id": store_id,
        "event_type": "CASE_OPENED",
        "probed_at": now.isoformat(),
    }
