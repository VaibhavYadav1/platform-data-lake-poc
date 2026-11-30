"""Post the Terraform plans of a pull request as one PR comment (cloudbuild/pr-terraform-plan.yaml).

The build writes, per stack (shared, dev, int), into --plans-dir:
    <stack>.rc    exit code of init + plan: "0" ok, "skip" stack not set up yet, anything else = failed
    <stack>.txt   `terraform show -no-color` of the plan (when rc is 0)
    <stack>.log   init and plan output (read when rc is not 0, for the error)

The comment holds a summary table and, per stack, only the list of resources that would change. The full plan stays
in the build log: the repository is public, and the log is readable only with access to the GCP project.
Secret values never appear either way: Terraform prints them as (sensitive value).

One comment per pull request: it is found by MARKER and edited on every new push, so the PR shows the plan of its
latest commit instead of a pile of old ones.

Needs GITHUB_TOKEN in the environment (fine-grained token, this repository only, "Pull requests: Read and write").
Standard library only, so the build step needs no pip install.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

MARKER = "<!-- poc-terraform-plan -->"
STACKS = ("shared", "dev", "int")
MAX_LIST_LINES = 60       # resource lines shown per stack; the rest is counted, not listed
MAX_ERROR_CHARS = 3000    # tail of a failed init/plan shown in the comment
API = "https://api.github.com"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def read_stack(plans_dir: Path, stack: str) -> dict:
    """Result of one stack: status (ok, skip, error), summary line, changed resources, error text."""
    rc_file = plans_dir / f"{stack}.rc"
    if not rc_file.exists():
        return {"stack": stack, "status": "missing", "summary": "not run", "resources": [], "error": ""}
    rc = rc_file.read_text().strip()
    if rc == "skip":
        return {"stack": stack, "status": "skip", "summary": "skipped (stack not set up yet)", "resources": [], "error": ""}
    if rc != "0":
        log = plans_dir / f"{stack}.log"
        text = _ANSI.sub("", log.read_text(errors="replace")) if log.exists() else "(no log)"
        return {"stack": stack, "status": "error", "summary": f"plan failed (exit {rc})", "resources": [],
                "error": text[-MAX_ERROR_CHARS:]}
    plan = _ANSI.sub("", (plans_dir / f"{stack}.txt").read_text(errors="replace"))
    return {"stack": stack, "status": "ok", "summary": summary_line(plan), "resources": changed_resources(plan),
            "error": ""}


def summary_line(plan: str) -> str:
    """'Plan: 1 to add, 2 to change, 0 to destroy.' or 'No changes.'"""
    for line in plan.splitlines():
        line = line.strip()
        if line.startswith("Plan:") or line.startswith("No changes."):
            return line
    return "No changes." if "No changes" in plan else "(no summary line in the plan)"


def changed_resources(plan: str) -> list[str]:
    """The '# <address> will be <action>' lines, e.g. '# google_cloud_run_v2_job.simulator will be updated in-place'."""
    out = []
    for line in plan.splitlines():
        s = line.strip()
        if s.startswith("# ") and (" will be " in s or " must be " in s or " has moved to " in s):
            out.append(s[2:])
    return out


def icon(result: dict) -> str:
    if result["status"] == "error":
        return "❌"
    if result["status"] in ("skip", "missing"):
        return "➖"
    if any(" destroyed" in r or "must be replaced" in r for r in result["resources"]):
        return "⚠️"
    return "✅" if result["summary"].startswith("No changes") else "📝"


def build_body(results: list[dict], commit: str, build_url: str, fmt_ok: bool) -> str:
    lines = [
        MARKER,
        f"### Terraform plan for `{commit}`",
        "",
        "| Stack | Result |",
        "| --- | --- |",
    ]
    for r in results:
        lines.append(f"| `{r['stack']}` | {icon(r)} {r['summary']} |")
    lines.append(f"| format | {'✅ terraform fmt OK' if fmt_ok else '❌ run `terraform fmt -recursive terraform`'} |")
    lines.append("")

    destroys = [f"`{r['stack']}`: {x}" for r in results for x in r["resources"]
                if " destroyed" in x or "must be replaced" in x]
    if destroys:
        lines += ["> [!WARNING]", "> This plan destroys or replaces resources. Check each one is intended:"]
        lines += [f"> - {d}" for d in destroys]
        lines.append("")

    for r in results:
        if r["status"] == "ok" and r["resources"]:
            shown = r["resources"][:MAX_LIST_LINES]
            more = len(r["resources"]) - len(shown)
            lines += [f"<details><summary><code>{r['stack']}</code>: {len(r['resources'])} resource(s) change</summary>",
                      "", "```"]
            lines += shown
            if more:
                lines.append(f"... and {more} more (see the build log)")
            lines += ["```", "", "</details>", ""]
        if r["status"] == "error":
            lines += [f"<details open><summary><code>{r['stack']}</code>: error</summary>", "", "```",
                      r["error"].rstrip(), "```", "", "</details>", ""]

    lines += [
        f"Full plan (attribute-level diff): [build log]({build_url}) (needs access to the GCP project).",
        "On merge, `poc-infra-apply` plans again from `main` and applies, so keep this branch up to date with `main`.",
    ]
    return "\n".join(lines)


def github(method: str, url: str, token: str, payload: dict | None = None):
    req = urllib.request.Request(url, method=method, data=json.dumps(payload).encode() if payload else None, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "poc-terraform-plan-comment",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read() or b"null")


def upsert_comment(repo: str, pr: str, body: str, token: str, call=github) -> str:
    """Edit this check's earlier comment on the PR, or create one. Returns 'updated' or 'created'."""
    page = 1
    while page <= 10:  # 1000 comments is plenty for a PR
        comments = call("GET", f"{API}/repos/{repo}/issues/{pr}/comments?per_page=100&page={page}", token)
        for c in comments:
            if (c.get("body") or "").startswith(MARKER):
                call("PATCH", f"{API}/repos/{repo}/issues/comments/{c['id']}", token, {"body": body})
                return "updated"
        if len(comments) < 100:
            break
        page += 1
    call("POST", f"{API}/repos/{repo}/issues/{pr}/comments", token, {"body": body})
    return "created"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--plans-dir", type=Path, required=True)
    p.add_argument("--repo", required=True, help="owner/name")
    p.add_argument("--pr", required=True, help="pull request number")
    p.add_argument("--commit", required=True)
    p.add_argument("--build-url", required=True)
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # emoji in the body; a Windows console defaults to cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    results = [read_stack(args.plans_dir, s) for s in STACKS]
    fmt_ok = (args.plans_dir / "fmt.rc").exists() and (args.plans_dir / "fmt.rc").read_text().strip() == "0"
    body = build_body(results, args.commit, args.build_url, fmt_ok)
    print(body)  # also in the build log

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token or args.pr in ("", "0"):
        print("\nNOT POSTED: no GITHUB_TOKEN or no pull request number (a run by hand). The plan is above.")
        return 0
    try:
        print(f"\nPR comment {upsert_comment(args.repo, args.pr, body, token)} on {args.repo}#{args.pr}")
    except urllib.error.HTTPError as e:
        # A broken token must not hide a good or bad plan: the gate step decides pass/fail, not the comment
        print(f"\nNOT POSTED: GitHub API {e.code} {e.reason}. Check the token in secret github-pr-comment-token "
              "(fine-grained, this repo, Pull requests: Read and write) and that it has not expired.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
