"""
Read Cloud Run job settings (cpu, memory, timeout) straight from Terraform source files,
so job_configs.yaml does not repeat values that Terraform already owns.

No terraform binary and no HCL library is needed: the files are scanned for
`resource "google_cloud_run_v2_job" "<label>" { ... }` blocks.
"""

import re
from pathlib import Path
from typing import Dict, List, Optional

RESOURCE_TYPE = "google_cloud_run_v2_job"
_RESOURCE_RE = re.compile(r'resource\s+"%s"\s+"([^"]+)"\s*\{' % RESOURCE_TYPE)
_NAME_RE = re.compile(r'^\s*name\s*=\s*"([^"]+)"', re.MULTILINE)
_TIMEOUT_RE = re.compile(r'^\s*timeout\s*=\s*"(\d+)s"', re.MULTILINE)
_CPU_RE = re.compile(r'\bcpu\s*=\s*"([0-9.]+)(m?)"')
_MEMORY_RE = re.compile(r'\bmemory\s*=\s*"([0-9.]+)(Gi|Mi|Ki|G|M|K)"')

# Cloud Run memory suffix -> GiB
_MEMORY_TO_GIB = {
    "Gi": 1.0, "Mi": 1 / 1024, "Ki": 1 / 1024 ** 2,
    "G": 1e9 / 2 ** 30, "M": 1e6 / 2 ** 30, "K": 1e3 / 2 ** 30,
}


def _block_body(text: str, open_brace: int) -> str:
    """Text between the brace at `open_brace` and its matching close brace (strings and # comments skipped)."""
    depth, i, in_str = 0, open_brace, False
    while i < len(text):
        c = text[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "#" or text.startswith("//", i):
            i = text.find("\n", i)
            if i == -1:
                break
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace + 1:i]
        i += 1
    raise ValueError("unbalanced braces in Terraform file")


def _strip_comments(body: str) -> str:
    return re.sub(r'(?m)^\s*(#|//).*$|\s+#.*$', "", body)


def _parse_block(body: str) -> Dict:
    body = _strip_comments(body)
    out: Dict = {}
    name = _NAME_RE.search(body)
    if name:
        out["name_pattern"] = name.group(1)
    if m := _TIMEOUT_RE.search(body):
        out["timeout_seconds"] = int(m.group(1))
    if m := _CPU_RE.search(body):
        out["cpu"] = float(m.group(1)) / (1000 if m.group(2) else 1)
    if m := _MEMORY_RE.search(body):
        out["memory_gib"] = float(m.group(1)) * _MEMORY_TO_GIB[m.group(2)]
    return out


def read_terraform_jobs(tf_files: List[Path]) -> List[Dict]:
    """One dict per Cloud Run job resource: name_pattern, cpu, memory_gib, timeout_seconds, source."""
    jobs = []
    for path in tf_files:
        text = Path(path).read_text(encoding="utf-8")
        for m in _RESOURCE_RE.finditer(text):
            info = _parse_block(_block_body(text, m.end() - 1))
            if "name_pattern" not in info:
                continue
            info["source"] = f"{Path(path).name}:{m.group(1)}"
            jobs.append(info)
    return jobs


def _name_regex(pattern: str) -> "re.Pattern":
    """'poc-dbt-runner-${var.env}' -> regex matching 'poc-dbt-runner-dev'."""
    parts = re.split(r"\$\{[^}]*\}", pattern)
    return re.compile("^" + ".+".join(re.escape(p) for p in parts) + "$")


def find_job(tf_jobs: List[Dict], job_name: str) -> Optional[Dict]:
    for job in tf_jobs:
        if _name_regex(job["name_pattern"]).match(job_name):
            return job
    return None


# ---- variables, scheduler jobs and cron ---------------------------------------------------------

def read_variable(tf_files: List[Path], name: str) -> Optional[str]:
    """String value of a Terraform variable: a .tfvars assignment wins over the `default` in a variable block."""
    for path in tf_files:
        if Path(path).suffix == ".tfvars":
            m = re.search(r'(?m)^\s*%s\s*=\s*"([^"]*)"' % re.escape(name), Path(path).read_text(encoding="utf-8"))
            if m:
                return m.group(1)
    for path in tf_files:
        if Path(path).suffix != ".tf":
            continue
        text = Path(path).read_text(encoding="utf-8")
        m = re.search(r'variable\s+"%s"\s*\{' % re.escape(name), text)
        if m:
            d = re.search(r'(?m)^\s*default\s*=\s*"([^"]*)"', _strip_comments(_block_body(text, m.end() - 1)))
            if d:
                return d.group(1)
    return None


def read_scheduler_cron(tf_files: List[Path], scheduler_name: str) -> Optional[str]:
    """`schedule` of the google_cloud_scheduler_job whose name is `scheduler_name`."""
    for path in tf_files:
        if Path(path).suffix != ".tf":
            continue
        text = Path(path).read_text(encoding="utf-8")
        for m in re.finditer(r'resource\s+"google_cloud_scheduler_job"\s+"[^"]+"\s*\{', text):
            body = _strip_comments(_block_body(text, m.end() - 1))
            name = _NAME_RE.search(body)
            sched = re.search(r'(?m)^\s*schedule\s*=\s*"([^"]+)"', body)
            if name and sched and name.group(1) == scheduler_name:
                return sched.group(1)
    return None


TERRAFORM_DIR = Path(__file__).resolve().parents[2] / "terraform"


def terraform_default(variable: str, fallback: str) -> str:
    """Value of a root Terraform variable (shared/terraform.tfvars, then env/dev.tfvars, then the variable's default in
    shared/variables.tf). `fallback` is used only when none of those files can be read, e.g. the script runs outside the repo."""
    files = [TERRAFORM_DIR / "shared" / "terraform.tfvars", TERRAFORM_DIR / "env" / "dev.tfvars",
             TERRAFORM_DIR / "shared" / "variables.tf"]
    try:
        return read_variable([f for f in files if f.is_file()], variable) or fallback
    except OSError:
        return fallback


def _cron_values(field: str, lo: int, hi: int) -> List[int]:
    """Expand one cron field ('*', '*/15', '1-5', '0,30', '10') into the values it matches."""
    values = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            start, end = (int(x) for x in part.split("-"))
        else:
            start = int(part)
            end = hi if step > 1 else start
        values.update(range(start, end + 1, step))
    return sorted(values)


def cron_runs_per_hour(cron: str) -> int:
    """Runs in one hour of a cron that fires every hour ('*/15 * * * *' -> 4). Other hour fields are an error."""
    minute, hour = cron.split()[:2]
    if hour != "*":
        raise ValueError(f"cron '{cron}' does not run every hour; set runs_per_hour in the YAML")
    return len(_cron_values(minute, 0, 59))


def active_window(off_cron: str, on_cron: str) -> Dict[str, int]:
    """hours_per_day and days_per_week from a night-off cron ('0 20 * * 1-5') and a morning-on cron ('0 8 * * 1-5').
    Running time is from the on hour to the off hour; running days are the days the on cron fires."""
    off_hour = _cron_values(off_cron.split()[1], 0, 23)[0]
    on_hour = _cron_values(on_cron.split()[1], 0, 23)[0]
    days = _cron_values(on_cron.split()[4], 0, 6)
    return {"hours_per_day": (off_hour - on_hour) % 24, "days_per_week": len(days)}
