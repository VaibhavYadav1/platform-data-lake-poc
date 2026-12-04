#!/usr/bin/env python3
"""A12 / AT-17 & AT-18: Incremental build vs full rebuild + CDC update/delete guards.

Follows POC A guide §9.6 and Phase 11:
  1. Pause `poc-simulator-tick` scheduler and wait for a quiet `raw_g2` window (no new changes for 2 min).
  2. Build baseline incremental `fct_alert` and `fct_alert_history` into `local` (`dbt_<me>_build`).
  3. Apply scripted batches 1, 2, 3 (use `--changes-only` on a previously ticked database), waiting for each
     `batch-<n>` heartbeat to replicate into `raw_g2.g2_heartbeat` and building incrementally after each batch.
  4. Build full refresh into `local_full` (`dbt_<me>_full_build`) and run two-way `EXCEPT DISTINCT` comparisons.
  5. Verify AT-18 SQL checks (batch 2 soft deletes, batch 3 twice-updated incidents), `dbt test`, and
     re-run fingerprint invariance on `fct_alert` and `fct_alert_history`.
  6. Always resume `poc-simulator-tick` in `finally` if this script paused it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

FACTS = ("fct_alert", "fct_alert_history")


def compare_both_ways_sql(project: str, incr_dataset: str, full_dataset: str, table: str) -> str:
    """Two-way EXCEPT DISTINCT query for `fct_alert` (converting `_dq_reasons` ARRAY) or `fct_alert_history`."""
    if table == "fct_alert":
        cols = (
            "* EXCEPT (_dbt_loaded_at, _dbt_invocation_id, _dq_reasons), "
            "ARRAY_TO_STRING(_dq_reasons, ',') AS dq_reasons"
        )
    else:
        cols = "* EXCEPT (_dbt_loaded_at, _dbt_invocation_id)"
    return f"""
        WITH incr AS (
          SELECT {cols} FROM `{project}.{incr_dataset}.{table}`
        ),
        rebuilt AS (
          SELECT {cols} FROM `{project}.{full_dataset}.{table}`
        )
        SELECT 'only_incremental' AS side, COUNT(*) AS n_rows
        FROM (SELECT * FROM incr EXCEPT DISTINCT SELECT * FROM rebuilt)
        UNION ALL
        SELECT 'only_full_rebuild' AS side, COUNT(*) AS n_rows
        FROM (SELECT * FROM rebuilt EXCEPT DISTINCT SELECT * FROM incr)
    """


def fingerprint_sql(project: str, dataset: str, table: str) -> str:
    """Row count + order-independent hash ignoring `_dbt_loaded_at` and `_dbt_invocation_id`."""
    return f"""
        SELECT COUNT(*) AS n_rows,
               BIT_XOR(FARM_FINGERPRINT(TO_JSON_STRING(t))) AS fingerprint
        FROM (
          SELECT * EXCEPT (_dbt_loaded_at, _dbt_invocation_id)
          FROM `{project}.{dataset}.{table}`
        ) AS t
    """


def raw_quiet_count_sql(project: str, raw_dataset: str = "raw_g2", quiet_s: int = 120) -> str:
    return f"""
        SELECT COUNT(*)
        FROM `{project}.{raw_dataset}.g2_alert_incidents`
        WHERE datastream_metadata.source_timestamp >= UNIX_MILLIS(TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {quiet_s} SECOND))
    """


def at18_deleted_check_sql(project: str, dataset: str) -> str:
    return f"""
        SELECT incident_id, is_deleted, deleted_at
        FROM `{project}.{dataset}.fct_alert`
        WHERE incident_id IN UNNEST(@deleted_ids)
    """


def at18_twice_updated_sql(project: str, dataset: str) -> str:
    return f"""
        SELECT incident_id, status_name, _source_updated_at
        FROM `{project}.{dataset}.fct_alert`
        WHERE incident_id IN UNNEST(@twice_updated_ids)
    """


def evaluate_at17_at18(
    diffs: dict[str, dict[str, int]],
    before_fps: dict[str, tuple[int, int | None]],
    after_fps: dict[str, tuple[int, int | None]],
    deleted_rows: list[dict[str, Any]],
    expected_deleted_ids: list[str],
    twice_rows: list[dict[str, Any]],
    expected_twice_ids: list[str],
    dbt_tests_ok: bool,
) -> tuple[bool, list[str]]:
    """Pure assertion evaluator for AT-17 and AT-18 checks."""
    problems: list[str] = []

    for table in FACTS:
        table_diff = diffs.get(table, {})
        only_incr = table_diff.get("only_incremental", -1)
        only_full = table_diff.get("only_full_rebuild", -1)
        if only_incr != 0 or only_full != 0:
            problems.append(f"AT-17 diff in {table}: only_incremental={only_incr}, only_full_rebuild={only_full}")
        if before_fps.get(table) != after_fps.get(table):
            problems.append(f"AT-17 re-run fingerprint changed for {table}: {before_fps.get(table)} -> {after_fps.get(table)}")

    deleted_map = {r["incident_id"]: r for r in deleted_rows}
    for inc_id in expected_deleted_ids:
        row = deleted_map.get(inc_id)
        if not row or not row.get("is_deleted") or row.get("deleted_at") is None:
            problems.append(f"AT-18 deleted incident {inc_id} missing or not soft-deleted in fct_alert: {row}")

    twice_map = {r["incident_id"]: r for r in twice_rows}
    for inc_id in expected_twice_ids:
        row = twice_map.get(inc_id)
        if not row or row.get("status_name") != "Case Updated":
            problems.append(f"AT-18 twice-updated incident {inc_id} did not settle at 'Case Updated': {row}")

    if not dbt_tests_ok:
        problems.append("dbt unit/data tests failed during incremental/full-refresh verification")

    return not problems, problems


def _extract_batch_changes(batch_n: int, changes_only: bool = True, pg_port: int | None = None) -> dict[str, Any]:
    cmd = [sys.executable, "-m", "simulator", "batch", "--n", str(batch_n)]
    if changes_only:
        cmd.append("--changes-only")
    env = {"PG_PORT": str(pg_port)} if pg_port is not None else None
    res = common.run_command(cmd, cwd=common.REPO, env=env, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"simulator batch --n {batch_n} failed ({res.returncode}): {res.stdout}\n{res.stderr}")
    start = res.stdout.find("{")
    end = res.stdout.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise RuntimeError(f"Could not parse JSON changes from simulator batch output: {res.stdout!r}")
    return json.loads(res.stdout[start : end + 1])


def _load_expected_changes(batch_n: int) -> dict[str, Any]:
    path = common.REPO / "simulator" / "expected" / f"batch_{batch_n}.json"
    return json.loads(path.read_text(encoding="utf-8"))["changes"]


def run_at17_workflow(
    me: str,
    project: str,
    run_dbt_fn: Callable[[list[str], str], tuple[int, str]],
    run_batch_fn: Callable[[int], dict[str, Any]],
    wait_quiet_fn: Callable[[], None],
    wait_heartbeat_fn: Callable[[int], None],
    query_diffs_fn: Callable[[str, str, str], dict[str, int]],
    query_fingerprints_fn: Callable[[str, str], tuple[int, int | None]],
    query_deleted_fn: Callable[[str, list[str]], list[dict[str, Any]]],
    query_twice_fn: Callable[[str, list[str]], list[dict[str, Any]]],
    pause_fn: Callable[[], bool] = lambda: common.pause_scheduler(project=project),
    resume_fn: Callable[[], None] = lambda: common.resume_scheduler(project=project),
    skip_batches: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Orchestrate full AT-17 and AT-18 run (injected dependencies allow offline testing)."""
    incr_ds = f"dbt_{me}_build"
    full_ds = f"dbt_{me}_full_build"
    paused_by_us = False
    dbt_tests_ok = True

    try:
        paused_by_us = pause_fn()
        wait_quiet_fn()

        rc, out = run_dbt_fn(["build", "--target", "local", "--select", "+fct_alert", "+fct_alert_history"], me)
        if rc != 0:
            raise RuntimeError(f"Baseline incremental dbt build failed:\n{out}")

        if skip_batches:
            b2 = _load_expected_changes(2)
            b3 = _load_expected_changes(3)
        else:
            run_batch_fn(1)
            wait_heartbeat_fn(1)
            rc, out = run_dbt_fn(["build", "--target", "local", "--select", "+fct_alert", "+fct_alert_history"], me)
            if rc != 0:
                dbt_tests_ok = False

            b2 = run_batch_fn(2)
            wait_heartbeat_fn(2)
            rc, out = run_dbt_fn(["build", "--target", "local", "--select", "+fct_alert", "+fct_alert_history"], me)
            if rc != 0:
                dbt_tests_ok = False

            b3 = run_batch_fn(3)
            wait_heartbeat_fn(3)
            rc, out = run_dbt_fn(["build", "--target", "local", "--select", "+fct_alert", "+fct_alert_history"], me)
            if rc != 0:
                dbt_tests_ok = False

        rc, out = run_dbt_fn(
            ["build", "--target", "local_full", "--full-refresh", "--select", "+fct_alert", "+fct_alert_history"], me
        )
        if rc != 0:
            dbt_tests_ok = False

        diffs = {table: query_diffs_fn(incr_ds, full_ds, table) for table in FACTS}
        before_fps = {table: query_fingerprints_fn(incr_ds, table) for table in FACTS}

        rc, _ = run_dbt_fn(["build", "--target", "local", "--select", "fct_alert", "fct_alert_history"], me)
        if rc != 0:
            dbt_tests_ok = False
        after_fps = {table: query_fingerprints_fn(incr_ds, table) for table in FACTS}

        deleted_ids = list(b2.get("deleted") or [])
        twice_ids = list(b3.get("changed_twice") or [])
        deleted_rows = query_deleted_fn(incr_ds, deleted_ids) if deleted_ids else []
        twice_rows = query_twice_fn(incr_ds, twice_ids) if twice_ids else []

        passed, problems = evaluate_at17_at18(
            diffs=diffs,
            before_fps=before_fps,
            after_fps=after_fps,
            deleted_rows=deleted_rows,
            expected_deleted_ids=deleted_ids,
            twice_rows=twice_rows,
            expected_twice_ids=twice_ids,
            dbt_tests_ok=dbt_tests_ok,
        )
        details = {
            "incr_dataset": incr_ds,
            "full_dataset": full_ds,
            "diffs": diffs,
            "before_fingerprints": {k: list(v) for k, v in before_fps.items()},
            "after_fingerprints": {k: list(v) for k, v in after_fps.items()},
            "deleted_ids": deleted_ids,
            "twice_updated_ids": twice_ids,
            "dbt_tests_ok": dbt_tests_ok,
            "problems": problems,
        }
        return passed, details
    finally:
        if paused_by_us:
            resume_fn()


def _default_dbt_exe() -> str:
    venv_dbt = common.REPO / "dbt" / ".venv" / ("Scripts" if os.name == "nt" else "bin") / "dbt"
    if venv_dbt.exists():
        return str(venv_dbt)
    return "dbt"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AT-17 & AT-18: incremental vs full rebuild validation")
    parser.add_argument("--me", required=True, help="DBT_USER value used for dbt_<me>_build / dbt_<me>_full_build")
    parser.add_argument("--project", default=common.DEFAULT_PROJECT)
    parser.add_argument("--quiet-seconds", type=int, default=120)
    parser.add_argument("--pg-port", type=int, default=None)
    parser.add_argument("--changes-only", action="store_true", help="Pass --changes-only to simulator batch")
    parser.add_argument("--skip-batches", action="store_true", help="Compare existing builds without re-running batches")
    args = parser.parse_args(argv)

    from google.cloud import bigquery

    bq = bigquery.Client(project=args.project)
    dbt_exe = _default_dbt_exe()
    dbt_dir = common.REPO / "dbt"

    def run_dbt(dbt_args: list[str], me: str) -> tuple[int, str]:
        env = {"DBT_USER": me, "DBT_PROFILES_DIR": str(dbt_dir), "GCP_PROJECT": args.project, "PYTHONUTF8": "1"}
        res = common.run_command([dbt_exe, *dbt_args], cwd=dbt_dir, env=env, check=False)
        return res.returncode, res.stdout + "\n" + res.stderr

    def wait_quiet() -> None:
        sql = raw_quiet_count_sql(args.project, quiet_s=args.quiet_seconds)
        common.poll_until(
            lambda: list(bq.query(sql).result())[0][0] == 0,
            timeout_s=args.quiet_seconds + 300,
            poll_s=10,
            description=f"raw_g2 quiet for {args.quiet_seconds}s",
        )

    def wait_hb(n: int) -> None:
        sql = f"SELECT COUNT(*) FROM `{args.project}.raw_g2.g2_heartbeat` WHERE source = @s"
        cfg = bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("s", "STRING", f"batch-{n}")])
        common.poll_until(
            lambda: list(bq.query(sql, job_config=cfg).result())[0][0] > 0,
            timeout_s=600,
            poll_s=5,
            description=f"batch-{n} heartbeat in raw_g2",
        )

    def query_diffs(incr_ds: str, full_ds: str, table: str) -> dict[str, int]:
        rows = bq.query(compare_both_ways_sql(args.project, incr_ds, full_ds, table)).result()
        return {r["side"]: int(r["n_rows"]) for r in rows}

    def query_fp(ds: str, table: str) -> tuple[int, int | None]:
        row = list(bq.query(fingerprint_sql(args.project, ds, table)).result())[0]
        return int(row["n_rows"]), row["fingerprint"]

    def query_deleted(ds: str, ids: list[str]) -> list[dict[str, Any]]:
        cfg = bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("deleted_ids", "STRING", ids)])
        return [dict(r.items()) for r in bq.query(at18_deleted_check_sql(args.project, ds), job_config=cfg).result()]

    def query_twice(ds: str, ids: list[str]) -> list[dict[str, Any]]:
        cfg = bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter("twice_updated_ids", "STRING", ids)])
        return [dict(r.items()) for r in bq.query(at18_twice_updated_sql(args.project, ds), job_config=cfg).result()]

    passed, details = run_at17_workflow(
        me=args.me,
        project=args.project,
        run_dbt_fn=run_dbt,
        run_batch_fn=lambda n: _extract_batch_changes(n, changes_only=args.changes_only, pg_port=args.pg_port),
        wait_quiet_fn=wait_quiet,
        wait_heartbeat_fn=wait_hb,
        query_diffs_fn=query_diffs,
        query_fingerprints_fn=query_fp,
        query_deleted_fn=query_deleted,
        query_twice_fn=query_twice,
        skip_batches=args.skip_batches,
    )

    stamp = common.utc_stamp()
    evidence = {"test": "AT-17/AT-18", "timestamp": stamp, "project": args.project, "passed": passed, **details}
    path = common.write_evidence("at17", evidence)
    print(f"AT-17/AT-18 {'PASS' if passed else 'FAIL'}. Evidence: {common.display_path(path)}")
    if not passed:
        for p in details["problems"]:
            print(f"  - {p}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
