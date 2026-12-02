"""Post the Terraform plans of a pull request as one PR comment (cloudbuild/pr-terraform-plan.yaml).

The build writes, per stack (shared, dev, int), into --plans-dir:
    <stack>.rc    exit code of init + plan: "0" ok, "skip" stack not set up yet, anything else = failed
    <stack>.txt   `terraform show -no-color` of the plan (when rc is 0)
    <stack>.log   init and plan output (read when rc is not 0, for the error)

The comment holds a summary table, a warning for anything destroyed or replaced, the list of changed resources per
stack and, **only when the repository is private**, the full attribute-level diff per stack (collapsed). The script
asks GitHub for the repository's visibility on every run, so a repository made public again never gets diffs posted.
Secret values never appear either way: Terraform prints them as (sensitive value).

One comment per pull request: it is found by MARKER and edited on every new push, so the PR shows the plan of its
latest commit instead of a pile of old ones.

Needs GITHUB_TOKEN in the environment: a fine-grained token for this repository only, with "Pull requests: Read and
write" (to comment) and "Metadata: Read" (always included; used for the visibility check). Without a token the comment
is printed to the build log and not posted. Standard library only, so the build step needs no pip install.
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
MAX_BODY_CHARS = 60000    # GitHub refuses comments over 65536 characters; diffs are cut to fit
API = "https://api.github.com"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_DIFF_LINE = re.compile(r"^(\s*)(-/\+|\+/-|[+\-~]|<=)(\s.*)?$")


def read_stack(plans_dir: Path, stack: str) -> dict:
    """Result of one stack: status (ok, skip, error), summary line, changed resources, diff, error text."""
    base = {"stack": stack, "resources": [], "diff": "", "error": ""}
    rc_file = plans_dir / f"{stack}.rc"
    if not rc_file.exists():
        return {**base, "status": "missing", "summary": "not run"}
    rc = rc_file.read_text().strip()
    if rc == "skip":
        return {**base, "status": "skip", "summary": "skipped (stack not set up yet)"}
    if rc != "0":
        log = plans_dir / f"{stack}.log"
        text = _ANSI.sub("", log.read_text(errors="replace")) if log.exists() else "(no log)"
        return {**base, "status": "error", "summary": f"plan failed (exit {rc})", "error": text[-MAX_ERROR_CHARS:]}
    plan = _ANSI.sub("", (plans_dir / f"{stack}.txt").read_text(errors="replace"))
    return {**base, "status": "ok", "summary": summary_line(plan), "resources": changed_resources(plan),
            "diff": plan_diff(plan)}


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


def plan_diff(plan: str) -> str:
    """The resource changes of a plan, rewritten so a ```diff block colours them.

    Terraform indents its markers ("  + name = ..."); GitHub only colours a line whose FIRST character is the marker.
    So the marker moves to column 0: + stays +, - stays -, ~ (update) and -/+ (replace) become ! (highlighted).
    Only the part between the "following actions" header and the "Plan:" line is kept.
    """
    lines = plan.splitlines()
    start = next((i + 1 for i, l in enumerate(lines) if "will perform the following actions" in l), None)
    if start is None:
        return ""
    out = []
    for line in lines[start:]:
        if line.startswith("Plan:"):
            break
        m = _DIFF_LINE.match(line)
        if m:
            indent, marker, rest = m.group(1), m.group(2), m.group(3) or ""
            sign = {"+": "+", "-": "-"}.get(marker, "!")
            out.append(f"{sign}{indent}{marker}{rest}")
        else:
            out.append(f" {line}")
    return "\n".join(out).strip("\n")


def icon(result: dict) -> str:
    if result["status"] == "error":
        return "❌"
    if result["status"] in ("skip", "missing"):
        return "➖"
    if any(" destroyed" in r or "must be replaced" in r for r in result["resources"]):
        return "⚠️"
    return "✅" if result["summary"].startswith("No changes") else "📝"


def _cut(text: str, limit: int) -> str:
    """Cut at a line boundary to at most limit characters, saying so."""
    if len(text) <= limit:
        return text
    kept = text[: max(0, limit - 120)].rsplit("\n", 1)[0]
    return kept + "\n  ... cut to fit the comment: the full plan is in the build log"


def build_body(results: list[dict], commit: str, build_url: str, fmt_ok: bool, full_diff: bool = False) -> str:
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

    footer = [
        (f"Full plan also in the [build log]({build_url})." if full_diff else
         f"Full plan (attribute-level diff): [build log]({build_url}) (needs access to the GCP project). "
         "Diffs are added to this comment only while the repository is private."),
        "On merge, `poc-infra-apply` plans again from `main` and applies, so keep this branch up to date with `main`.",
    ]

    with_diff = [r for r in results if full_diff and r["status"] == "ok" and r["diff"]]
    if with_diff:
        room = MAX_BODY_CHARS - len("\n".join(lines + footer)) - 200 * len(with_diff)
        each = max(0, room // len(with_diff))
        for r in with_diff:
            lines += [f"<details><summary><code>{r['stack']}</code>: full diff</summary>", "", "```diff",
                      _cut(r["diff"], each), "```", "", "</details>", ""]

    return "\n".join(lines + footer)


def github(method: str, url: str, token: str, payload: dict | None = None):
    req = urllib.request.Request(url, method=method, data=json.dumps(payload).encode() if payload else None, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "poc-terraform-plan-comment",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read() or b"null")


def repo_is_private(repo: str, token: str, call=github) -> bool:
    """True only when GitHub says so. Any doubt (error, missing field) counts as public: no diffs are posted."""
    try:
        return (call("GET", f"{API}/repos/{repo}", token) or {}).get("private") is True
    except (urllib.error.URLError, ValueError):
        return False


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


def find_pr(repo: str, sha: str, token: str, call=github) -> str:
    """Number of the open pull request whose head is commit `sha`, or "" if none or GitHub can't say.

    Cloud Build's GitHub (1st gen) pull request trigger left _PR_NUMBER at the pipeline's default "0" (build
    dddc0601, 2026-12-01), so the PR is looked up from the commit instead.
    """
    if not sha:
        return ""
    try:
        pulls = call("GET", f"{API}/repos/{repo}/commits/{sha}/pulls", token) or []
    except (urllib.error.URLError, ValueError):
        return ""
    open_prs = [p for p in pulls if p.get("state") == "open"]
    exact = [p for p in open_prs if (p.get("head") or {}).get("sha") == sha]
    pick = (exact or open_prs or [None])[0]
    return str(pick["number"]) if pick else ""


def main(argv: list[str] | None = None, call=github) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--plans-dir", type=Path, required=True)
    p.add_argument("--repo", required=True, help="owner/name")
    p.add_argument("--pr", required=True, help="pull request number; 0 or empty = look it up from --sha")
    p.add_argument("--commit", required=True)
    p.add_argument("--sha", default="", help="full commit SHA, used to find the pull request when --pr is 0")
    p.add_argument("--build-url", required=True)
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):  # emoji in the body; a Windows console defaults to cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    results = [read_stack(args.plans_dir, s) for s in STACKS]
    fmt_ok = (args.plans_dir / "fmt.rc").exists() and (args.plans_dir / "fmt.rc").read_text().strip() == "0"

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token and args.pr in ("", "0"):
        args.pr = find_pr(args.repo, args.sha, token, call)
        print(f"Pull request found from commit {args.sha[:7]}: #{args.pr or 'none'}")
    if not token or args.pr in ("", "0"):
        print(build_body(results, args.commit, args.build_url, fmt_ok))
        print("\nNOT POSTED: no GitHub token (secret github-pr-comment-token has no version yet) or no pull request "
              "number (a run by hand). The plan is above.")
        return 0

    private = repo_is_private(args.repo, token, call)
    body = build_body(results, args.commit, args.build_url, fmt_ok, full_diff=private)
    print(body)  # also in the build log
    print(f"\nRepository private: {private} -> full diff in the comment: {private}")
    try:
        print(f"PR comment {upsert_comment(args.repo, args.pr, body, token, call)} on {args.repo}#{args.pr}")
    except urllib.error.HTTPError as e:
        # A broken token must not hide a good or bad plan: the gate step decides pass/fail, not the comment
        print(f"NOT POSTED: GitHub API {e.code} {e.reason}. Check the token in secret github-pr-comment-token "
              "(fine-grained, this repo, Pull requests: Read and write) and that it has not expired.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
