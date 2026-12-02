"""Tests for `simulator probe` (AT-16, AT-22) and `simulator batch --changes-only`."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from simulator import baseline, case_events, probe
from simulator.cli import _changes_match_shape, main


class _FakeFuture:
    def result(self) -> str:
        return "probe-msg-1"


class _FakePublisher:
    def __init__(self):
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, data: bytes) -> _FakeFuture:
        self.published.append((topic, json.loads(data.decode("utf-8"))))
        return _FakeFuture()


class _FakeCursor:
    def __init__(self):
        self.queries: list[tuple[str, tuple | list | None]] = []
        self.open_incidents: list[tuple[str, str]] = []
        self._last_fetchone = None
        self._last_fetchall = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql: str, params=None):
        self.queries.append((sql, params))
        low = sql.lower()
        if "from g2.stores" in low:
            self._last_fetchone = ("B01",)
        elif "from g2.device_locations" in low:
            self._last_fetchone = ("Door Manager", "MAIN DOOR")
        elif "from g2.statuses" in low:
            self._last_fetchall = [("Not Started", "Investigate alert"), ("Resolved", "No further action required")]
        elif "from g2.alert_incidents" in low and "resolved_at is null" in low:
            self._last_fetchall = list(self.open_incidents)
        elif "select max(history_id)" in low:
            self._last_fetchone = ("H0001490",)
        elif "select max(incident_id)" in low:
            self._last_fetchone = ("INC910550",)
        elif "from g2.alert_types" in low:
            self._last_fetchone = ("AT01", "CRITICAL", "Inspect door sensor")
        else:
            self._last_fetchone = None
            self._last_fetchall = []

    def fetchone(self):
        return self._last_fetchone

    def fetchall(self):
        return self._last_fetchall


class _FakeConn:
    def __init__(self, cursor: _FakeCursor):
        self._cursor = cursor
        self.committed = 0

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed += 1


def test_probe_does_not_need_data_lake_schema():
    code = (
        "import sys, simulator.cli, simulator.probe; "
        "bad = [m for m in sys.modules if m.startswith(('data_lake_schema', 'simulator.vendor', "
        "'simulator.seed', 'simulator.batches'))]; sys.exit(1 if bad else 0)"
    )
    run = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=Path(probe.__file__).resolve().parents[1],
    )
    assert run.returncode == 0, run.stdout + run.stderr


def test_probe_g2_opens_then_resolves_offline():
    cur = _FakeCursor()
    conn = _FakeConn(cur)
    t1 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    opened = probe.probe_g2(conn, now=t1)
    assert opened["mode"] == "g2"
    assert opened["action"] == "opened"
    assert opened["store_id"] == baseline.PROBE_STORE_ID
    assert opened["device_id"] == baseline.PROBE_DEVICE_ID
    assert opened["incident_id"] == "INC910551"
    assert opened["expected_open"] is True
    assert conn.committed == 1

    cur.open_incidents = [("INC910551", "Not Started")]
    t2 = datetime(2026, 11, 20, 9, 25, tzinfo=timezone.utc)
    resolved = probe.probe_g2(conn, now=t2)
    assert resolved["action"] == "resolved"
    assert resolved["incident_id"] == "INC910551"
    assert resolved["expected_open"] is False
    assert conn.committed == 2


def test_probe_case_publishes_single_event_and_cli(monkeypatch, capsys):
    fake = _FakePublisher()
    monkeypatch.setattr(case_events, "pubsub_v1", SimpleNamespace(PublisherClient=lambda: fake))
    monkeypatch.setenv("CASE_TOPIC", "projects/p/topics/poc-case-events")

    rc = main(["probe", "--case"])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    payload = json.loads(out)
    assert payload["mode"] == "case"
    assert payload["event_id"].startswith("probe-")
    assert payload["g2_store_id"] == "S101"
    assert len(fake.published) == 1
    assert fake.published[0][1]["event_id"] == payload["event_id"]


def test_probe_case_missing_topic_returns_1(monkeypatch):
    monkeypatch.delenv("CASE_TOPIC", raising=False)
    assert main(["probe", "--case"]) == 1


def test_changes_match_shape():
    expected = {"changed_twice": ["INC1", "INC2"], "planted": {"DQ34": "INC3"}, "history_rows_inserted": 5}
    same_shape = {"changed_twice": ["INC9", "INC10"], "planted": {"DQ34": "INC99"}, "history_rows_inserted": 7}
    bad_shape = {"changed_twice": ["INC9"], "planted": {"DQ34": "INC99"}, "history_rows_inserted": 7}
    assert _changes_match_shape(same_shape, expected) is True
    assert _changes_match_shape(bad_shape, expected) is False
    assert main(["batch", "--n", "1", "--changes-only", "--write-expected"]) == 1


def test_probe_g2_db_roundtrip(g2_db, capsys):
    assert main(["seed", "--batch", baseline.BATCH]) == 0
    assert main(["probe"]) == 0
    first = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert first["action"] == "opened"
    assert first["store_id"] == baseline.PROBE_STORE_ID

    assert main(["probe"]) == 0
    second = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert second["action"] == "resolved"
    assert second["incident_id"] == first["incident_id"]
    with psycopg.connect(**g2_db) as conn:
        open_cnt = conn.execute(
            "SELECT count(*) FROM g2.alert_incidents WHERE store_id = %s AND resolved_at IS NULL",
            (baseline.PROBE_STORE_ID,),
        ).fetchone()[0]
    assert open_cnt == 0
