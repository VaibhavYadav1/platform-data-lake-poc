"""Unit tests for simulator.case_events (task A7). Offline, no GCP access required."""

from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from simulator import case_events
from simulator.cli import main

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "terraform" / "shared" / "schemas" / "case_event.avsc"


class _FakeFuture:
    def __init__(self, msg_id: str):
        self._msg_id = msg_id

    def result(self) -> str:
        return self._msg_id


class _FakePublisher:
    def __init__(self):
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, data: bytes) -> _FakeFuture:
        self.published.append((topic, json.loads(data.decode("utf-8"))))
        return _FakeFuture(f"msg-{len(self.published)}")


def _install_fake_pubsub(monkeypatch) -> _FakePublisher:
    fake = _FakePublisher()
    monkeypatch.setattr(case_events, "pubsub_v1", SimpleNamespace(PublisherClient=lambda: fake))
    return fake


def test_build_case_event_message_matches_avro_schema_wrapped_json():
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    expected_fields = {f["name"] for f in schema["fields"]}

    ts = datetime(2026, 11, 20, 12, 0, 0, 123456, tzinfo=timezone.utc)
    full = case_events._build_case_event_message(
        event_id="evt-1",
        case_id="case-1",
        event_type="CASE_OPENED",
        event_ts=ts,
        g2_store_id="S101",
        case_status="OPEN",
        offender_token="off-abc",
        loss_amount=42.5,
        items_count=3,
    )
    assert set(full) == expected_fields
    assert full["event_ts"] == int(ts.timestamp() * 1_000_000)
    assert full["offender_token"] == {"string": "off-abc"}
    assert full["loss_amount"] == {"double": 42.5}
    assert full["items_count"] == {"int": 3}

    minimal = case_events._build_case_event_message(
        event_id="evt-2",
        case_id="case-2",
        event_type="CASE_CLOSED",
        event_ts=ts,
        g2_store_id="S140",
        case_status="CLOSED",
    )
    assert set(minimal) == expected_fields
    assert minimal["offender_token"] is None
    assert minimal["loss_amount"] is None
    assert minimal["items_count"] is None


def test_action_mappings():
    assert (case_events._map_event_type("opened"), case_events._map_case_status("opened")) == ("CASE_OPENED", "OPEN")
    assert (case_events._map_event_type("updated"), case_events._map_case_status("updated")) == (
        "CASE_UPDATED",
        "UNDER_REVIEW",
    )
    assert (case_events._map_event_type("closed"), case_events._map_case_status("closed")) == ("CASE_CLOSED", "CLOSED")


def test_publish_case_events_uses_baseline_store_ids_duplicates_and_unknown_store(monkeypatch):
    fake = _install_fake_pubsub(monkeypatch)
    topic = "projects/p/topics/poc-case-events"

    total = case_events.publish_case_events(topic, 1000, random.Random(42))

    assert total == len(fake.published)
    assert total > 1000  # ~2% duplicates planted for DQ35

    stores = [msg["g2_store_id"] for _, msg in fake.published]
    valid_baseline_stores = {f"S{i:03d}" for i in range(101, 141)}
    assert set(stores) <= (valid_baseline_stores | {"S990"})
    assert "S999" not in stores
    assert not any(s.startswith("S0") for s in stores)

    unknown_rate = sum(s == "S990" for s in stores) / len(stores)
    assert 0.002 < unknown_rate < 0.03

    event_ids = [msg["event_id"] for _, msg in fake.published]
    duplicate_count = len(event_ids) - len(set(event_ids))
    assert 5 <= duplicate_count <= 45


def test_publish_case_events_zero_count_does_not_connect(monkeypatch):
    monkeypatch.setattr(case_events, "pubsub_v1", None)
    assert case_events.publish_case_events("projects/p/topics/t", 0, random.Random(1)) == 0


def test_publish_case_events_missing_dependency_raises(monkeypatch):
    monkeypatch.setattr(case_events, "pubsub_v1", None)
    with pytest.raises(ImportError, match="google-cloud-pubsub"):
        case_events.publish_case_events("projects/p/topics/t", 1, random.Random(1))


def test_cli_case_events_command(monkeypatch, capsys):
    fake = _install_fake_pubsub(monkeypatch)
    rc = main(["case-events", "--topic", "projects/p/topics/poc-case-events", "--count", "3", "--seed", "7"])
    assert rc == 0
    assert len(fake.published) >= 3
    assert "Published" in capsys.readouterr().out
