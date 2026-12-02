#!/usr/bin/env python3
"""E3: archive dbt run artifacts (run_results.json, manifest.json) to GCS.

Uploads files from `<target_dir>` to `gs://<bucket>/<env>/<run_id>/<filename>` after each
poc-dbt-runner-<env> run so failed and historical runs remain inspectable after the Cloud Run
container exits.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

DEFAULT_FILES = ("run_results.json", "manifest.json")


def log(event: str, severity: str = "INFO", **fields) -> None:
    print(json.dumps({"severity": severity, "event": event, **fields}, default=str), flush=True)


def resolve_run_id(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    return (
        env.get("RUN_ID")
        or env.get("CLOUD_RUN_EXECUTION")
        or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    )


def resolve_bucket(
    bucket: str | None = None,
    project: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    env = os.environ if environ is None else environ
    if bucket:
        return bucket
    if env.get("DBT_ARTIFACTS_BUCKET"):
        return env["DBT_ARTIFACTS_BUCKET"]
    proj = project or env.get("GCP_PROJECT") or env.get("POC_PROJECT")
    return f"{proj}-dbt-artifacts" if proj else None


def upload_artifacts(
    target_dir: Path,
    env_name: str,
    run_id: str,
    bucket_name: str,
    files: tuple[str, ...] = DEFAULT_FILES,
    client=None,
) -> list[str]:
    """Upload existing artifact files to gs://<bucket_name>/<env_name>/<run_id>/."""
    existing = [target_dir / name for name in files if (target_dir / name).is_file()]
    if not existing:
        return []

    if client is None:
        from google.cloud import storage

        client = storage.Client()

    bucket = client.bucket(bucket_name)
    uploaded = []
    for path in existing:
        blob_name = f"{env_name}/{run_id}/{path.name}"
        bucket.blob(blob_name).upload_from_filename(str(path), content_type="application/json")
        uploaded.append(f"gs://{bucket_name}/{blob_name}")
    return uploaded


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Upload dbt target artifacts to GCS (E3).")
    ap.add_argument("--env", default=os.environ.get("DBT_TARGET", "dev"))
    ap.add_argument("--target-dir", type=Path, default=Path("target"))
    ap.add_argument("--run-id")
    ap.add_argument("--bucket")
    ap.add_argument("--project")
    ap.add_argument(
        "--best-effort",
        action="store_true",
        help="Log a warning and exit 0 if the upload fails (so dbt/publish controls the job exit code).",
    )
    return ap.parse_args(argv)


def main(argv=None, client=None) -> int:
    args = parse_args(argv)
    bucket_name = resolve_bucket(args.bucket, args.project)
    if not bucket_name:
        log("dbt_artifacts_skipped", severity="INFO", reason="no bucket or GCP_PROJECT set")
        return 0

    existing = [name for name in DEFAULT_FILES if (args.target_dir / name).is_file()]
    if not existing:
        return 0

    run_id = args.run_id or resolve_run_id()
    try:
        uploaded = upload_artifacts(
            args.target_dir,
            args.env,
            run_id,
            bucket_name,
            client=client,
        )
        log("dbt_artifacts_uploaded", env=args.env, run_id=run_id, uris=uploaded)
        return 0
    except Exception as exc:
        log(
            "dbt_artifacts_upload_failed",
            severity="WARNING" if args.best_effort else "ERROR",
            bucket=bucket_name,
            env=args.env,
            run_id=run_id,
            message=str(exc),
        )
        return 0 if args.best_effort else 1


if __name__ == "__main__":
    sys.exit(main())
