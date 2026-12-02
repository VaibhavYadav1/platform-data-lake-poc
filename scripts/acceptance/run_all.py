#!/usr/bin/env python3
"""Run POC A acceptance tests (`AT-15`, `AT-16`, `AT-17/AT-18`, `AT-22`, `AT-23`) and persist results.

Each check writes its own JSON evidence under `docs/poc2/evidence/`, and `run_all.py` writes a combined summary
plus one row per check into `{project}.ops_{env}.acceptance_result` (unless `--no-bq`).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402


def build_check_commands(
    me: str,
    project: str,
    env: str,
    pg_port: int = 5433,
    changes_only: bool = True,
    probes: int = 1,
    include_at37: bool = False,
) -> list[tuple[str, list[str]]]:
    """Return ordered `(test_id, argv)` commands for POC A acceptance checks."""
    here = Path(__file__).resolve().parent
    py = sys.executable
    at17_cmd = [py, str(here / "at17_incremental_vs_full.py"), "--me", me, "--project", project, "--pg-port", str(pg_port)]
    if changes_only:
        at17_cmd.append("--changes-only")

    checks: list[tuple[str, list[str]]] = [
        ("AT-15", [py, str(here / "at15_cdc_initial.py"), "--stg-dataset", f"stg_{env}", "--pg-port", str(pg_port)]),
        ("AT-16", [py, str(here / "at16_latency_probe.py"), "--project", project, "--wh-dataset", f"wh_{env}",
                   "--probes", str(probes), "--pg-port", str(pg_port)]),
        ("AT-17", at17_cmd),
        ("AT-22", [py, str(here / "at22_case_events.py"), "--project", project,
                   "--stg-dataset", f"stg_{env}", "--wh-dataset", f"wh_{env}"]),
        ("AT-23", [py, str(here / "at23_dead_letter.py"), "--project", project]),
    ]
    if include_at37:
        checks.append(("AT-37", [py, str(here / "at37_lineage_and_docs.py"), "--env", env, "--project", project]))
    return checks


def run_suite(
    checks: list[tuple[str, list[str]]],
    exec_fn: Callable[[list[str]], tuple[int, str]],
    record_fn: Callable[[str, bool, dict[str, Any]], None] | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """Run all selected acceptance commands, recording each outcome."""
    outcomes: list[dict[str, Any]] = []
    for test_id, cmd in checks:
        rc, output = exec_fn(cmd)
        passed = rc == 0
        row = {"test_id": test_id, "passed": passed, "returncode": rc, "command": cmd, "output_tail": output[-1000:]}
        outcomes.append(row)
        if record_fn is not None:
            record_fn(test_id, passed, row)
    return bool(outcomes) and all(o["passed"] for o in outcomes), outcomes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run POC A acceptance checks and write ops_<env>.acceptance_result")
    parser.add_argument("--me", required=True, help="DBT_USER for AT-17 local/local_full datasets")
    parser.add_argument("--project", default=common.DEFAULT_PROJECT)
    parser.add_argument("--env", default="dev", choices=["dev", "int"])
    parser.add_argument("--pg-port", type=int, default=5433)
    parser.add_argument("--probes", type=int, default=5, help="AT-16 probe count (default: 5)")
    parser.add_argument("--skip", nargs="*", default=[], help="Test IDs to skip (e.g. AT-17)")
    parser.add_argument("--include-at37", action="store_true")
    parser.add_argument("--no-changes-only", action="store_true", help="Do not pass --changes-only to AT-17")
    parser.add_argument("--no-bq", action="store_true", help="Skip inserting into ops_<env>.acceptance_result")
    args = parser.parse_args(argv)

    skipped = {s.upper() for s in args.skip}
    checks = [
        item
        for item in build_check_commands(
            me=args.me,
            project=args.project,
            env=args.env,
            pg_port=args.pg_port,
            changes_only=not args.no_changes_only,
            probes=args.probes,
            include_at37=args.include_at37,
        )
        if item[0].upper() not in skipped
    ]

    record_fn = None
    bq_client = None
    if not args.no_bq:
        from google.cloud import bigquery

        bq_client = bigquery.Client(project=args.project)

        def record_fn(tid: str, ok: bool, details: dict[str, Any]) -> None:
            common.record_acceptance_result(bq_client, args.project, args.env, tid, ok, details)

    def exec_cmd(cmd: list[str]) -> tuple[int, str]:
        res = common.run_command(cmd, cwd=common.REPO, check=False)
        return res.returncode, (res.stdout or "") + "\n" + (res.stderr or "")

    passed, outcomes = run_suite(checks, exec_fn=exec_cmd, record_fn=record_fn)
    stamp = common.utc_stamp()
    summary = {"test": "POC-A-RUN-ALL", "timestamp": stamp, "project": args.project, "env": args.env,
               "passed": passed, "outcomes": outcomes}
    path = common.write_evidence("run_all", summary)
    for o in outcomes:
        print(f"  {o['test_id']:<8} {'PASS' if o['passed'] else 'FAIL'} (exit {o['returncode']})")
    print(f"Summary written to {common.display_path(path)}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
