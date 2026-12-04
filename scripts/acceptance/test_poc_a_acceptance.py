"""Offline unit tests for POC A acceptance harness (`common`, `at16`, `at17/18`, `at22`, `at23`, `run_all`)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import at16_latency_probe as at16  # noqa: E402
import at17_incremental_vs_full as at17  # noqa: E402
import at22_case_events as at22  # noqa: E402
import at23_dead_letter as at23  # noqa: E402
import common  # noqa: E402
import run_all  # noqa: E402


def _make_clock(step: float = 10.0):
    now = [0.0]

    def clock() -> float:
        return now[0]

    def sleep(secs: float) -> None:
        now[0] += max(secs, step)

    return clock, sleep


# --------------------------------------------------------------------------- common
def test_poll_until_succeeds_and_times_out():
    clock, sleep = _make_clock()
    calls = {"n": 0}

    def check():
        calls["n"] += 1
        return {"ok": True} if calls["n"] >= 3 else None

    val, elapsed = common.poll_until(check, timeout_s=100, poll_s=10, sleep_fn=sleep, clock_fn=clock)
    assert val == {"ok": True} and elapsed == 20.0

    clock2, sleep2 = _make_clock()
    with pytest.raises(TimeoutError, match="test item"):
        common.poll_until(lambda: None, timeout_s=25, poll_s=10, description="test item", sleep_fn=sleep2, clock_fn=clock2)


# --------------------------------------------------------------------------- AT-16
def test_at16_sql_has_partition_filter():
    sql = at16.fct_alert_probe_sql("proj", "wh_dev")
    assert "alert_date >=" in sql and "store_id = 'S999'" in sql


def test_at16_probes_pass_and_sla_breach():
    clock, sleep = _make_clock()
    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    seq = {"n": 0}

    def trigger():
        seq["n"] += 1
        opened = seq["n"] % 2 == 1
        return {
            "incident_id": f"INC99000{seq['n']}",
            "action": "opened" if opened else "resolved",
            "expected_open": opened,
            "probed_at": t0.isoformat(),
        }

    ok, rows = at16.run_probes(
        trigger_probe_fn=trigger,
        query_fct_alert_fn=lambda iid: {"incident_id": iid, "is_open": int(iid[-1]) % 2 == 1, "_source_updated_at": t0, "status_name": "Not Started"},
        query_store_health_fn=lambda: {"store_id": "S999", "status_color": "RED", "driving_incident_id": f"INC99000{seq['n']}", "total_alert_count": 1, "_source_updated_at": t0},
        probes=2,
        sla_seconds=1200,
        sleep_fn=sleep,
        clock_fn=clock,
    )
    assert ok is True and len(rows) == 2 and all(r["passed"] for r in rows)

    clock2, sleep2 = _make_clock(step=50.0)
    ok_fail, rows_fail = at16.run_probes(
        trigger_probe_fn=lambda: {"incident_id": "INC1", "action": "opened", "expected_open": True, "probed_at": t0.isoformat()},
        query_fct_alert_fn=lambda _: None,
        query_store_health_fn=lambda: None,
        probes=1,
        sla_seconds=60.0,
        poll_seconds=50.0,
        sleep_fn=sleep2,
        clock_fn=clock2,
    )
    assert ok_fail is False and rows_fail[0]["passed"] is False


# --------------------------------------------------------------------------- AT-17 & AT-18
def test_at17_sql_and_evaluator():
    fa_sql = at17.compare_both_ways_sql("p", "dbt_u_build", "dbt_u_full_build", "fct_alert")
    assert "ARRAY_TO_STRING(_dq_reasons" in fa_sql
    fh_sql = at17.compare_both_ways_sql("p", "dbt_u_build", "dbt_u_full_build", "fct_alert_history")
    assert "ARRAY_TO_STRING" not in fh_sql
    fp_sql = at17.fingerprint_sql("p", "dbt_u_build", "fct_alert")
    assert "_dbt_loaded_at" in fp_sql and "_dbt_invocation_id" in fp_sql

    diffs = {t: {"only_incremental": 0, "only_full_rebuild": 0} for t in at17.FACTS}
    fps = {t: (100, 999) for t in at17.FACTS}
    del_rows = [{"incident_id": "INC1", "is_deleted": True, "deleted_at": "2026-12-01T00:00:00Z"}]
    twice_rows = [{"incident_id": "INC2", "status_name": "Case Updated", "_source_updated_at": "2026-12-01T01:00:00Z"}]

    ok, problems = at17.evaluate_at17_at18(diffs, fps, fps, del_rows, ["INC1"], twice_rows, ["INC2"], True)
    assert ok is True and problems == []

    bad_diffs = {"fct_alert": {"only_incremental": 1, "only_full_rebuild": 0}, "fct_alert_history": {"only_incremental": 0, "only_full_rebuild": 0}}
    ok2, problems2 = at17.evaluate_at17_at18(bad_diffs, fps, {"fct_alert": (100, 111), "fct_alert_history": (100, 999)}, [], ["INC1"], [], ["INC2"], False)
    assert ok2 is False and len(problems2) >= 4


def test_at17_workflow_always_resumes_scheduler_on_error():
    resumed = []
    with pytest.raises(RuntimeError, match="Baseline"):
        at17.run_at17_workflow(
            me="alice",
            project="proj",
            run_dbt_fn=lambda *a: (1, "boom"),
            run_batch_fn=lambda n: {},
            wait_quiet_fn=lambda: None,
            wait_heartbeat_fn=lambda n: None,
            query_diffs_fn=lambda *a: {},
            query_fingerprints_fn=lambda *a: (0, None),
            query_deleted_fn=lambda *a: [],
            query_twice_fn=lambda *a: [],
            pause_fn=lambda: True,
            resume_fn=lambda: resumed.append("resumed"),
        )
    assert resumed == ["resumed"]


# --------------------------------------------------------------------------- AT-22
def test_at22_raw_and_e2e_paths():
    clock, sleep = _make_clock(step=5.0)
    ok, details = at22.run_at22(
        trigger_probe_fn=lambda: {"event_id": "probe-1", "case_id": "case-probe-1"},
        poll_raw_fn=lambda eid: {"event_id": eid},
        query_stg_dupes_fn=lambda: [],
        query_stg_dedup_stats_fn=lambda: {"deduplicated_events": 2, "extra_copies_dropped": 2},
        poll_fct_case_fn=lambda cid: [{"case_id": cid}],
        raw_only=False,
        sleep_fn=sleep,
        clock_fn=clock,
    )
    assert ok is True and details["fct_case_rows"] == 1

    # Duplicate event in staging causes failure
    ok_bad, details_bad = at22.run_at22(
        trigger_probe_fn=lambda: {"event_id": "probe-2", "case_id": "case-probe-2"},
        poll_raw_fn=lambda eid: {"event_id": eid},
        query_stg_dupes_fn=lambda: [{"event_id": "dup-1", "row_count": 2}],
        query_stg_dedup_stats_fn=lambda: {},
        raw_only=True,
        sleep_fn=sleep,
        clock_fn=clock,
    )
    assert ok_bad is False and details_bad["stg_duplicate_rows"] == 1


# --------------------------------------------------------------------------- AT-23
def test_at23_publish_rejection_and_dlq_routing():
    clock, sleep = _make_clock(step=10.0)
    poison = at23.build_poison_message()
    assert poison["event_ts"] == at23.YEAR_10000_MICROS

    # Branch 1: schema refuses at publish time
    ok_pub_rej, info1 = at23.run_at23(
        publish_fn=lambda _: (_ for _ in ()).throw(ValueError("Invalid TIMESTAMP range")),
        pull_dlq_fn=lambda _: None,
        raw_count_fn=lambda _: 0,
        sleep_fn=sleep,
        clock_fn=clock,
    )
    assert ok_pub_rej is True and info1["mode"] == "rejected_at_publish"

    # Branch 2: delivered to DLQ subscription and absent from raw_lpos
    ok_dlq, info2 = at23.run_at23(
        publish_fn=lambda _: "msg-99",
        pull_dlq_fn=lambda eid: {"message_id": "msg-dlq", "data": json.dumps({"event_id": eid})},
        raw_count_fn=lambda _: 0,
        sleep_fn=sleep,
        clock_fn=clock,
    )
    assert ok_dlq is True and info2["mode"] == "dead_letter_subscription"

    # Branch 3: poison somehow landed in raw_lpos -> FAIL
    ok_leaked, _ = at23.run_at23(
        publish_fn=lambda _: "msg-99",
        pull_dlq_fn=lambda eid: {"message_id": "msg-dlq"},
        raw_count_fn=lambda _: 1,
        sleep_fn=sleep,
        clock_fn=clock,
    )
    assert ok_leaked is False


# --------------------------------------------------------------------------- run_all
def test_run_all_builds_and_executes_suite():
    cmds = run_all.build_check_commands(me="dev", project="proj", env="dev", include_at37=True)
    assert [t for t, _ in cmds] == ["AT-15", "AT-16", "AT-17", "AT-22", "AT-23", "AT-37"]

    recorded = []
    ok, outcomes = run_all.run_suite(
        cmds[:2],
        exec_fn=lambda cmd: (0 if "at15" in cmd[1] else 1, "out"),
        record_fn=lambda tid, passed, row: recorded.append((tid, passed)),
    )
    assert ok is False
    assert recorded == [("AT-15", True), ("AT-16", False)]
    assert len(outcomes) == 2
