"""Tests for post_plan_comment.py (the Terraform plan comment on pull requests)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import post_plan_comment as ppc  # noqa: E402

PLAN = """
Terraform will perform the following actions:

  # google_cloud_run_v2_job.simulator will be updated in-place
  ~ resource "google_cloud_run_v2_job" "simulator" {
        name = "poc-source-simulator"
    }

  # google_cloudbuild_trigger.main_deploy will be destroyed
  - resource "google_cloudbuild_trigger" "main_deploy" {
    }

Plan: 0 to add, 1 to change, 1 to destroy.
"""


def write(d: Path, stack: str, rc: str, txt: str = "", log: str = ""):
    (d / f"{stack}.rc").write_text(rc)
    if txt:
        (d / f"{stack}.txt").write_text(txt)
    if log:
        (d / f"{stack}.log").write_text(log)


def test_read_stack_ok_lists_changed_resources(tmp_path):
    write(tmp_path, "shared", "0", PLAN)
    r = ppc.read_stack(tmp_path, "shared")
    assert r["status"] == "ok"
    assert r["summary"] == "Plan: 0 to add, 1 to change, 1 to destroy."
    assert r["resources"] == ["google_cloud_run_v2_job.simulator will be updated in-place",
                              "google_cloudbuild_trigger.main_deploy will be destroyed"]


def test_read_stack_no_changes_skip_and_error(tmp_path):
    write(tmp_path, "shared", "0", "\nNo changes. Your infrastructure matches the configuration.\n")
    write(tmp_path, "dev", "skip")
    write(tmp_path, "int", "1", log="\x1b[31mError:\x1b[0m 403 permission denied")
    assert ppc.read_stack(tmp_path, "shared")["summary"].startswith("No changes.")
    assert ppc.read_stack(tmp_path, "dev")["status"] == "skip"
    err = ppc.read_stack(tmp_path, "int")
    assert err["status"] == "error" and err["error"] == "Error: 403 permission denied"  # ANSI colours stripped


def test_body_has_marker_table_and_destroy_warning(tmp_path):
    write(tmp_path, "shared", "0", PLAN)
    write(tmp_path, "dev", "0", "No changes.")
    write(tmp_path, "int", "skip")
    results = [ppc.read_stack(tmp_path, s) for s in ppc.STACKS]
    body = ppc.build_body(results, "abc1234", "https://example.test/build", fmt_ok=True)
    assert body.startswith(ppc.MARKER)
    assert "| `shared` | ⚠️ Plan: 0 to add, 1 to change, 1 to destroy. |" in body
    assert "| `dev` | ✅ No changes. |" in body
    assert "> - `shared`: google_cloudbuild_trigger.main_deploy will be destroyed" in body
    assert 'resource "google_cloud_run_v2_job"' not in body  # attribute-level diff stays in the build log


def test_long_resource_list_is_cut(tmp_path):
    many = "\n".join(f"  # google_x.r{i} will be created" for i in range(ppc.MAX_LIST_LINES + 5)) + "\nPlan: 65 to add."
    write(tmp_path, "shared", "0", many)
    body = ppc.build_body([ppc.read_stack(tmp_path, "shared")], "c", "u", fmt_ok=True)
    assert "... and 5 more (see the build log)" in body


def test_upsert_updates_existing_comment_else_creates():
    calls = []

    def fake(method, url, token, payload=None):
        calls.append((method, url))
        if method == "GET":
            return [{"id": 1, "body": "unrelated"}, {"id": 7, "body": ppc.MARKER + "\nold plan"}]
        return {}

    assert ppc.upsert_comment("o/r", "5", "new", "t", call=fake) == "updated"
    assert calls[-1] == ("PATCH", f"{ppc.API}/repos/o/r/issues/comments/7")

    calls.clear()
    assert ppc.upsert_comment("o/r", "5", "new", "t", call=lambda m, u, t, p=None: [] if m == "GET" else {}) == "created"


def test_main_without_token_prints_and_passes(tmp_path, monkeypatch, capsys):
    write(tmp_path, "shared", "0", "No changes.")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    rc = ppc.main(["--plans-dir", str(tmp_path), "--repo", "o/r", "--pr", "5", "--commit", "c", "--build-url", "u"])
    assert rc == 0
    assert "NOT POSTED" in capsys.readouterr().out
