"""DQ42 (more than half of the CRM accounts change in one export -> the export is held, an alert is raised) as CI checks.

Where DQ42 lives. The plan puts it outside dbt: "DQ42 (CRM loader)" in the POC C validation guide, tested with
`crm-export --big-change`. The guard is code in poc-crm-loader (B5), so it is covered by tests of that code:

  * loaders/crm/tests/test_guard.py and test_run.py      the ratio, the threshold, the hold and the event
  * loaders/crm/tests/test_at21_chain.py                 the whole flow, from export files to load_log (AT-21)
  * this file                                            the contract around it: the threshold, the alert wiring,
                                                         the simulator hook, and the runbook an on-call person follows

The runbook text lives in the alert policy (terraform/modules/monitoring/main.tf). It was wrong once (columns that do not
exist, an approve command without the loader's required --bucket), so it is checked here against the loader itself.
"""
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MONITORING = ROOT / "terraform" / "modules" / "monitoring" / "main.tf"
CRM_EXPORTS_TF = ROOT / "terraform" / "shared" / "crm_exports.tf"
LOADER_SRC = ROOT / "loaders" / "crm" / "crm_loader.py"
RAW_CRM_SRC = ROOT / "loaders" / "crm" / "create_raw_crm.py"

EVENT = "crm_guard_tripped"


def text(path):
    return Path(path).read_text(encoding="utf-8").replace("\r\n", "\n")


def crm_alert_doc():
    """The documentation of the crm_guard_tripped alert policy, with the Terraform variable filled in."""
    source = text(MONITORING)
    start = source.index(f"    {EVENT} = {{\n      title")
    start = source.index("<<-EOT\n", start) + len("<<-EOT\n")
    end = source.index("      EOT", start)
    return source[start:end].replace("${var.project_id}", "proj")


def fenced(doc, language):
    return re.findall(rf"```{language}\n(.*?)```", doc, flags=re.S)


def load_log_columns():
    block = text(RAW_CRM_SRC)
    block = block[block.index('"load_log": Table('):]
    block = block[:block.index("\n    ),\n}")]
    return set(re.findall(r'Col\("([a-z_]+)"', block))


def loader_required_flags():
    return set(re.findall(r'add_argument\("(--[a-z]+)", required=True\)', text(LOADER_SRC)))


# ---------------------------------------------------------------- the runbook: the SQL (A3)

SQL_WORDS = {
    "select", "from", "where", "true", "qualify", "row_number", "over", "partition", "by", "order", "and", "not",
    "as", "round", "format_timestamp", "desc", "asc", "limit",
}


def sql_identifiers(sql):
    """The bare names in a query: table paths in backticks, string literals, numbers and aliases are not columns."""
    sql = re.sub(r"`[^`]*`", " ", sql)
    sql = re.sub(r"'[^']*'", " ", sql)
    aliases = set(re.findall(r"\bas\s+([a-z_]+)", sql, flags=re.I))
    names = set(re.findall(r"[A-Za-z_][A-Za-z_0-9]*", sql))
    return {n for n in names if n.lower() not in SQL_WORDS} - aliases


def test_the_runbook_sql_uses_only_columns_that_exist_in_load_log():
    (sql,) = fenced(crm_alert_doc(), "sql")
    columns = load_log_columns()
    assert {"export_ts", "status", "change_ratio", "approved", "logged_at", "folder", "error_message"} <= columns
    assert sql_identifiers(sql) <= columns, sql_identifiers(sql) - columns


def test_the_runbook_sql_would_have_failed_on_the_old_columns():
    """The names that were in the alert text before the fix are not in the table: the check above catches them."""
    old = "SELECT folder, changed_pct, row_count, loaded_at FROM `p.raw_crm.load_log` WHERE status = 'HELD'"
    assert sql_identifiers(old) - load_log_columns() == {"changed_pct", "row_count", "loaded_at"}


def test_the_runbook_sql_reads_the_newest_row_of_each_export_and_names_the_project():
    doc = crm_alert_doc()
    (sql,) = fenced(doc, "sql")
    assert "`proj.raw_crm.load_log`" in sql                       # not the caller's default project
    assert "ROW_NUMBER() OVER (PARTITION BY export_ts ORDER BY logged_at DESC) = 1" in sql
    assert "status = 'HELD'" in sql and "NOT approved" in sql
    # the value to pass to --approve is shown in the loader's own timestamp format
    loader_format = re.search(r'^TS_FORMAT = "([^"]+)"', text(LOADER_SRC), flags=re.M).group(1)
    assert f"FORMAT_TIMESTAMP('{loader_format}', export_ts) AS approve_with" in sql


# ---------------------------------------------------------------- the runbook: the commands (A3)

def commands(doc):
    return [c.replace("\\\n", " ") for c in fenced(doc, "bash")]


def test_the_approve_command_passes_every_argument_the_loader_requires():
    approve = next(c for c in commands(crm_alert_doc()) if "--approve" in c)
    args = re.search(r'--args="([^"]+)"', approve).group(1).split(",")
    flags = {a for a in args if a.startswith("--")}
    assert loader_required_flags() == {"--bucket"}                 # the loader exits with code 2 without it
    assert loader_required_flags() <= flags
    assert args[args.index("--bucket") + 1] == "proj-crm-exports"
    assert args[args.index("--prefix") + 1] == "crm"
    assert args[args.index("--project") + 1] == "proj"
    assert args[args.index("--approve") + 1] == "export_ts=<approve_with>"


def test_the_commands_name_the_real_job_bucket_prefix_and_region():
    job_tf = text(CRM_EXPORTS_TF)
    assert re.search(r'name\s*=\s*"poc-crm-loader"', job_tf)
    assert re.search(r'crm_exports_bucket\s*=\s*"\$\{var\.project_id\}-crm-exports"', job_tf)
    assert '"--prefix", "crm"' in job_tf
    region = re.search(r'variable "region"[^}]*default\s*=\s*"([^"]+)"', text(ROOT / "terraform" / "shared" / "variables.tf"))
    assert region, "the shared stack's default region could not be read"
    for command in commands(crm_alert_doc()):
        assert "gcloud run jobs execute poc-crm-loader" in command
        assert "--project=proj" in command and "--wait" in command
        assert f"--region={region.group(1)}" in command


def test_a_second_command_loads_the_released_export_with_the_jobs_own_arguments():
    """Approving only releases an export: the loader has to run again to load it."""
    run_again = [c for c in commands(crm_alert_doc()) if "--approve" not in c]
    assert len(run_again) == 1 and "--args" not in run_again[0]


def test_the_alert_text_interpolates_nothing_but_the_project():
    source = text(MONITORING)
    start = source.index(f"    {EVENT} = {{\n      title")
    end = source.index("      EOT", start)
    interpolations = set(re.findall(r"(?<!\$)\$\{([^}]+)\}", source[start:end]))
    assert interpolations == {"var.project_id"}


# ---------------------------------------------------------------- the contract around the guard (B5)

@pytest.fixture(scope="module")
def loader():
    pytest.importorskip("google.cloud.bigquery")
    pytest.importorskip("google.cloud.storage")
    sys.path.insert(0, str(ROOT / "loaders" / "crm"))
    import crm_loader
    return crm_loader


def test_the_threshold_is_half_and_the_hold_is_strictly_above_it(loader):
    assert loader.THRESHOLD == 0.5
    assert [loader.guard_trips(r) for r in (None, 0.0, 0.49, 0.5, 0.5001, 0.6)] == [False, False, False, False, True, True]


def test_the_load_log_documentation_states_the_same_threshold(loader):
    assert f"Above {loader.THRESHOLD} means HELD (DQ42)" in text(RAW_CRM_SRC)


def test_the_loader_event_is_the_one_the_alert_listens_for(loader):
    source = text(MONITORING)
    assert loader.guard_event("20261130T070000Z", 0.6)["event"] == EVENT
    assert f'{EVENT} = "' in source[source.index("log_events"):]          # a log-based metric exists for it
    assert f"{EVENT} = {{\n      title" in source                          # and an alert policy with the runbook


def simulator_ratios(loader, big_change, seed, hours=6):
    """Measure consecutive simulator exports with the loader's own functions (what the guard really sees)."""
    sys.path.insert(0, str(ROOT))
    from simulator.crm_export import CRMState, generate_export
    state = CRMState.initialize(n_accounts=50, n_stores=40, seed=seed)
    previous, ratios = None, []
    for hour in range(hours):
        files = generate_export(state, datetime(2026, 11, 30, 4, tzinfo=timezone.utc) + timedelta(hours=hour),
                                big_change=big_change)
        pairs = loader.read_account_pairs(files["account.csv"].encode("utf-8"))
        if previous is not None:
            ratios.append(loader.change_ratio(previous, pairs))
        previous = pairs
    return ratios


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_normal_simulator_exports_are_never_held(loader, seed):
    """Otherwise every hourly export would be held and the pipeline would stall."""
    ratios = simulator_ratios(loader, big_change=False, seed=seed)
    assert ratios and not any(loader.guard_trips(r) for r in ratios), ratios


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_simulator_big_change_option_trips_the_guard(loader, seed):
    """The plan's test hook for DQ42: `crm-export --big-change`, measured the way the loader measures."""
    ratios = simulator_ratios(loader, big_change=True, seed=seed)
    assert ratios and all(loader.guard_trips(r) for r in ratios), ratios
