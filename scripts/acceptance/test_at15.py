"""Offline unit tests for AT-15 (`scripts/acceptance/at15_cdc_initial.py`)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from google.api_core.exceptions import NotFound

sys.path.insert(0, str(Path(__file__).resolve().parent))
import at15_cdc_initial as at15  # noqa: E402


def test_keys_cover_all_11_g2_tables():
    expected = {
        "brands",
        "teams",
        "statuses",
        "users",
        "alert_types",
        "stores",
        "device_locations",
        "alert_incidents",
        "alert_history",
        "store_access",
        "heartbeat",
    }
    assert set(at15.KEYS) == expected
    assert at15.KEYS["store_access"] == ["principal", "crm_account_id"]


def test_staged_count_from_raw_uses_lsn_ordering():
    seen_sql = []

    class _FakeBQ:
        def get_table(self, name):
            return name

        def query(self, sql):
            seen_sql.append(sql)

            class _Res:
                def result(self):
                    return [(40,)]

            return _Res()

    assert at15.staged_count_from_raw(_FakeBQ(), "stores", ["store_id"]) == 40
    assert "sort_keys[SAFE_OFFSET(1)]" in seen_sql[0]
    assert "NULLS LAST" in seen_sql[0]
    assert "ct != 'DELETE'" in seen_sql[0]


def test_staged_count_from_raw_returns_zero_when_table_missing():
    class _MissingBQ:
        def get_table(self, name):
            raise NotFound(name)

    assert at15.staged_count_from_raw(_MissingBQ(), "store_access", ["principal", "crm_account_id"]) == 0


def test_staged_count_from_view_returns_none_when_missing():
    class _MissingViewBQ:
        def query(self, sql):
            raise NotFound("view not found")

    assert at15.staged_count_from_view(_MissingViewBQ(), "stg_dev", "store_access") is None


def test_main_stg_dataset_pass_and_fail_resumes_scheduler(monkeypatch, tmp_path):
    resumed = []
    monkeypatch.setattr(at15, "REPO", tmp_path)
    monkeypatch.setattr(at15, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(at15.bigquery, "Client", lambda project=None: object())
    monkeypatch.setattr(at15, "pause_scheduler", lambda: True)
    monkeypatch.setattr(at15, "resume_scheduler", lambda: resumed.append(True))
    monkeypatch.setattr(at15, "wait_for_datastream", lambda port: "2026-11-24T00:00:00Z")

    counts = {t: idx + 1 for idx, t in enumerate(at15.KEYS)}
    monkeypatch.setattr(at15, "source_count", lambda t, port: counts[t])
    monkeypatch.setattr(at15, "staged_count_from_view", lambda client, ds, t: counts[t])
    monkeypatch.setattr(sys, "argv", ["at15_cdc_initial.py", "--stg-dataset", "dbt_dev_stg"])

    with pytest.raises(SystemExit) as exc:
        at15.main()
    assert exc.value.code == 0
    assert resumed == [True]
    files = list((tmp_path / "evidence").glob("at15_*.json"))
    assert len(files) == 1
    ev = json.loads(files[0].read_text(encoding="utf-8"))
    assert ev["all_match"] is True and len(ev["results"]) == 11

    # Missing staging view -> FAIL exit 1, still resumes scheduler
    monkeypatch.setattr(at15, "staged_count_from_view", lambda client, ds, t: None if t == "store_access" else counts[t])
    with pytest.raises(SystemExit) as exc2:
        at15.main()
    assert exc2.value.code == 1
    assert len(resumed) == 2
