"""Shared helpers for POC A acceptance scripts (`scripts/acceptance/`)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

REPO = Path(__file__).resolve().parents[2]
DEFAULT_PROJECT = "gks-datalake-poc2-dev"
DEFAULT_LOCATION = "us-central1"
EVIDENCE_DIR = REPO / "docs" / "poc2" / "evidence"
SCHEDULER_JOB = "poc-simulator-tick"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_stamp(now: datetime | None = None) -> str:
    return (now or utc_now()).strftime("%Y%m%dT%H%M%SZ")


def gcloud_bin() -> str:
    return shutil.which("gcloud.cmd") or shutil.which("gcloud") or "gcloud"


def git_head_sha(repo: Path = REPO) -> str | None:
    run = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo, capture_output=True, text=True)
    return run.stdout.strip() if run.returncode == 0 else None


def run_command(
    cmd: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(cmd, cwd=cwd or REPO, env=merged_env, capture_output=True, text=True, check=check)


def run_gcloud(args: list[str], project: str = DEFAULT_PROJECT) -> subprocess.CompletedProcess[str]:
    cmd = [gcloud_bin(), *args, f"--project={project}"]
    return subprocess.run(cmd, capture_output=True, text=True)


def secret(name: str, project: str = DEFAULT_PROJECT) -> str:
    """Read latest Secret Manager version value via gcloud CLI."""
    res = run_gcloud(["secrets", "versions", "access", "latest", f"--secret={name}"], project=project)
    if res.returncode != 0:
        raise RuntimeError(f"Could not read secret {name}: {res.stderr.strip()}")
    return res.stdout.strip()


def pg_scalar(
    sql: str,
    host: str = "127.0.0.1",
    port: int = 5433,
    db: str = "g2",
    project: str = DEFAULT_PROJECT,
    password: str | None = None,
) -> Any:
    """Execute SQL against G2 Cloud SQL (via proxy) and return first scalar."""
    import psycopg

    pwd = password if password is not None else secret("poc-ops-db-simulator", project=project)
    with psycopg.connect(host=host, port=port, dbname=db, user="simulator_user", password=pwd, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            row = cur.fetchone()
            return row[0] if row else None


def scheduler_state(
    job_name: str = SCHEDULER_JOB,
    project: str = DEFAULT_PROJECT,
    location: str = DEFAULT_LOCATION,
) -> str | None:
    """Return Cloud Scheduler job state (`ENABLED`, `PAUSED`, ...) or None if not found."""
    res = run_gcloud(["scheduler", "jobs", "describe", job_name, f"--location={location}", "--format=value(state)"], project=project)
    if res.returncode != 0:
        err = res.stderr.lower()
        if "not_found" in err or "not found" in err:
            return None
        raise RuntimeError(f"Could not describe scheduler job {job_name}: {res.stderr.strip()}")
    return res.stdout.strip() or None


def pause_scheduler(
    job_name: str = SCHEDULER_JOB,
    project: str = DEFAULT_PROJECT,
    location: str = DEFAULT_LOCATION,
) -> bool:
    """Pause a Cloud Scheduler job if it exists; return True when paused by this call."""
    prior = scheduler_state(job_name, project=project, location=location)
    if prior is None:
        return False
    res = run_gcloud(["scheduler", "jobs", "pause", job_name, f"--location={location}"], project=project)
    if res.returncode != 0:
        raise RuntimeError(f"Could not pause scheduler job {job_name}: {res.stderr.strip()}")
    return prior != "PAUSED"


def resume_scheduler(
    job_name: str = SCHEDULER_JOB,
    project: str = DEFAULT_PROJECT,
    location: str = DEFAULT_LOCATION,
) -> None:
    """Resume a Cloud Scheduler job."""
    res = run_gcloud(["scheduler", "jobs", "resume", job_name, f"--location={location}"], project=project)
    if res.returncode != 0:
        raise RuntimeError(f"Could not resume scheduler job {job_name}: {res.stderr.strip()}")


def poll_until(
    check_fn: Callable[[], Any],
    timeout_s: float,
    poll_s: float = 10.0,
    description: str = "condition",
    sleep_fn: Callable[[float], None] = time.sleep,
    clock_fn: Callable[[], float] = time.monotonic,
) -> tuple[Any, float]:
    """Poll `check_fn()` until truthy or `timeout_s` expires; returns `(value, elapsed_s)`."""
    start = clock_fn()
    while True:
        val = check_fn()
        elapsed = clock_fn() - start
        if val:
            return val, elapsed
        if elapsed >= timeout_s:
            raise TimeoutError(f"Timed out after {elapsed:.1f}s waiting for {description}")
        sleep_fn(min(poll_s, max(0.0, timeout_s - elapsed)))


def run_simulator_probe(
    case: bool = False,
    topic: str | None = None,
    store_id: str = "S101",
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run `python -m simulator probe [--case]` and parse its JSON output line."""
    cmd = [sys.executable, "-m", "simulator", "probe"]
    if case:
        cmd.append("--case")
        if topic:
            cmd.extend(["--topic", topic])
        if store_id:
            cmd.extend(["--store-id", store_id])
    res = run_command(cmd, cwd=REPO, env=extra_env, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"simulator probe failed ({res.returncode}): {res.stdout}\n{res.stderr}")
    for line in reversed(res.stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            return json.loads(line)
    raise RuntimeError(f"Could not parse JSON output from simulator probe: {res.stdout!r}")


def write_evidence(prefix: str, payload: dict[str, Any], evidence_dir: Path = EVIDENCE_DIR) -> Path:
    """Write timestamped acceptance evidence JSON under `docs/poc2/evidence/`."""
    evidence_dir.mkdir(parents=True, exist_ok=True)
    stamp = payload.get("timestamp") or utc_stamp()
    path = evidence_dir / f"{prefix}_{stamp}.json"
    path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    return path


def display_path(path: Path) -> Path:
    """Return path relative to REPO when inside the repo, otherwise the full path."""
    return path.relative_to(REPO) if path.is_relative_to(REPO) else path


def acceptance_result_ddl(project: str, env: str) -> str:
    return f"""
    CREATE TABLE IF NOT EXISTS `{project}.ops_{env}.acceptance_result`
    (
      test_id       STRING NOT NULL,
      passed        BOOL NOT NULL,
      checked_at    TIMESTAMP NOT NULL,
      details_json  STRING,
      evidence_file STRING,
      git_sha       STRING
    )
    PARTITION BY DATE(checked_at)
    OPTIONS (
      description = "Acceptance test run outcomes written by scripts/acceptance/run_all.py"
    )
    """


def record_acceptance_result(
    bq_client: Any,
    project: str,
    env: str,
    test_id: str,
    passed: bool,
    details: dict[str, Any],
    evidence_file: str | None = None,
    git_sha: str | None = None,
) -> None:
    """Ensure `ops_<env>.acceptance_result` exists and append one acceptance outcome row."""
    from google.cloud import bigquery

    bq_client.query(f"CREATE SCHEMA IF NOT EXISTS `{project}.ops_{env}` OPTIONS(location='{DEFAULT_LOCATION}')").result()
    bq_client.query(acceptance_result_ddl(project, env)).result()
    sql = f"""
        INSERT INTO `{project}.ops_{env}.acceptance_result`
          (test_id, passed, checked_at, details_json, evidence_file, git_sha)
        VALUES (@test_id, @passed, CURRENT_TIMESTAMP(), @details_json, @evidence_file, @git_sha)
    """
    cfg = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("test_id", "STRING", test_id),
            bigquery.ScalarQueryParameter("passed", "BOOL", passed),
            bigquery.ScalarQueryParameter("details_json", "STRING", json.dumps(details, default=str)),
            bigquery.ScalarQueryParameter("evidence_file", "STRING", evidence_file),
            bigquery.ScalarQueryParameter("git_sha", "STRING", git_sha or git_head_sha()),
        ]
    )
    bq_client.query(sql, job_config=cfg).result()
