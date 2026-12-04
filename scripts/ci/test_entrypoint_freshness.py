"""G-a: the freshness check runs even when dbt build or publish failed (dbt/entrypoint.sh, command `microbatch`).

The real entrypoint.sh is run with stand-ins for `dbt` and `python` that log every call and exit with a chosen code.
Nothing touches dbt, BigQuery or GCP. The point is the order of the calls and the exit code of the whole job:
the check always runs when RUN_FRESHNESS_CHECK=true, and the job still exits with the build's own failure code.
"""
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ENTRYPOINT = Path(__file__).resolve().parents[2] / "dbt" / "entrypoint.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash (the CI image has it)")

DBT_STUB = """#!/usr/bin/env bash
echo "dbt $*" >> "$STUB_LOG"
case "$1" in
  build)         exit "${FAKE_BUILD_RC:-0}" ;;
  run-operation) exit "${FAKE_FRESHNESS_RC:-0}" ;;
  source)        exit "${FAKE_SOURCE_RC:-0}" ;;
esac
exit 0
"""

PYTHON_STUB = """#!/usr/bin/env bash
echo "python $*" >> "$STUB_LOG"
case "$1" in
  */publish.py) exit "${FAKE_PUBLISH_RC:-0}" ;;
esac
exit 0
"""


def run_microbatch(tmp_path, build=0, publish=0, freshness=0, check="true", source="false", source_rc=0, extra_args=()):
    """Run `entrypoint.sh microbatch` and return (exit code, list of logged calls)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("dbt", DBT_STUB), ("python", PYTHON_STUB)):
        path = bin_dir / name
        path.write_text(body, encoding="utf-8", newline="\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.log"
    env = dict(
        os.environ,
        PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
        STUB_LOG=str(log),
        FAKE_BUILD_RC=str(build),
        FAKE_PUBLISH_RC=str(publish),
        FAKE_FRESHNESS_RC=str(freshness),
        FAKE_SOURCE_RC=str(source_rc),
        DBT_TARGET="dev",
        RUN_FRESHNESS_CHECK=check,
        RUN_SOURCE_FRESHNESS=source,
    )
    done = subprocess.run(
        [BASH, str(ENTRYPOINT), "microbatch", *extra_args],
        capture_output=True, text=True, env=env, cwd=tmp_path, timeout=60,
    )
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done.returncode, calls


def kinds(calls):
    """The calls reduced to what the tests compare: build, publish, upload, freshness."""
    out = []
    for call in calls:
        if call.startswith("dbt build"):
            out.append("build")
        elif "publish.py" in call:
            out.append("publish")
        elif "upload_artifacts.py" in call:
            out.append("upload")
        elif call.startswith("dbt run-operation freshness_check"):
            out.append("freshness")
        elif call.startswith("dbt source freshness"):
            out.append("source_freshness")
    return out


# ---------------------------------------------------------------- the normal path is unchanged

def test_a_good_build_runs_build_publish_upload_then_the_freshness_check(tmp_path):
    code, calls = run_microbatch(tmp_path)
    assert code == 0
    assert kinds(calls) == ["build", "publish", "upload", "freshness"]


def test_a_failing_freshness_check_fails_the_job_when_the_build_was_fine(tmp_path):
    code, calls = run_microbatch(tmp_path, freshness=7)
    assert code == 7
    assert kinds(calls) == ["build", "publish", "upload", "freshness"]


# ---------------------------------------------------------------- G-a: the check still runs after a failed build

def test_the_freshness_check_runs_when_dbt_build_fails_and_the_job_exits_with_the_build_code(tmp_path):
    code, calls = run_microbatch(tmp_path, build=3)
    assert code == 3
    assert "freshness" in kinds(calls)
    assert kinds(calls) == ["build", "publish", "upload", "freshness"]  # the check comes last, after the upload
    # publish still learns that dbt failed (it logs PUBLISH_SKIPPED), as before
    assert any(c.startswith("python") and "publish.py" in c and "--dbt-exit-code 3" in c for c in calls)


def test_the_freshness_check_runs_when_publish_fails_and_the_job_exits_with_the_publish_code(tmp_path):
    code, calls = run_microbatch(tmp_path, publish=5)
    assert code == 5
    assert kinds(calls) == ["build", "publish", "upload", "freshness"]


def test_the_build_code_wins_when_the_freshness_check_fails_too(tmp_path):
    code, calls = run_microbatch(tmp_path, build=3, freshness=7)
    assert code == 3
    assert "freshness" in kinds(calls)


def test_a_dbt_failure_takes_precedence_over_a_publish_failure(tmp_path):
    code, _ = run_microbatch(tmp_path, build=3, publish=5)
    assert code == 3


# ---------------------------------------------------------------- the switch still works

@pytest.mark.parametrize("check", ["false", ""])
def test_no_freshness_check_when_it_is_not_switched_on(tmp_path, check):
    ok_code, ok_calls = run_microbatch(tmp_path / "ok", build=0, check=check)
    bad_code, bad_calls = run_microbatch(tmp_path / "bad", build=3, check=check)
    assert ok_code == 0 and "freshness" not in kinds(ok_calls)
    assert bad_code == 3 and "freshness" not in kinds(bad_calls)


def test_the_extra_arguments_still_go_to_dbt_build_only(tmp_path):
    """E11 passes --vars to the build. The freshness check and the source freshness must not receive them."""
    code, calls = run_microbatch(tmp_path, source="true", extra_args=("--vars", "{force_fail: true}"))
    assert code == 0
    build = next(c for c in calls if c.startswith("dbt build"))
    assert "--vars {force_fail: true}" in build
    for call in calls:
        if call.startswith("dbt run-operation") or call.startswith("dbt source"):
            assert "--vars" not in call
    assert kinds(calls)[0] == "source_freshness"  # warn-only source freshness still runs first


def test_a_failing_source_freshness_still_does_not_stop_the_build_or_the_check(tmp_path):
    code, calls = run_microbatch(tmp_path, source="true", source_rc=1)
    assert code == 0
    assert kinds(calls) == ["source_freshness", "build", "publish", "upload", "freshness"]
