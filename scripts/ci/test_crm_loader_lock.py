"""H-b: the loader lock fits the infrastructure it runs in.

The behaviour of the lock is tested in loaders/crm/tests/test_lock.py. These checks tie the numbers and the permissions to
the real configuration, so that a change in Terraform or in the image cannot quietly break the lock:

  * the lock lasts longer than the job's timeout, so a loader that is still alive never loses it, and not much longer, so a
    dead loader frees it soon;
  * one task, no retries: an execution is one loader;
  * the image copies every module the loader imports;
  * the roles sa-crm-loader already has are enough to create and update raw_crm.load_lock (no IAM change is needed);
  * the lock's log events are warnings, not alerts, and the one alert event is unchanged.
"""
import ast
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LOADER_DIR = ROOT / "loaders" / "crm"
CRM_EXPORTS_TF = ROOT / "terraform" / "shared" / "crm_exports.tf"


def text(path):
    return Path(path).read_text(encoding="utf-8").replace("\r\n", "\n")


def block(source, header):
    start = source.index("{", source.index(header))
    depth = 0
    for i in range(start, len(source)):
        depth += {"{": 1, "}": -1}.get(source[i], 0)
        if depth == 0:
            return source[start + 1:i]
    raise AssertionError("unbalanced braces")


@pytest.fixture(scope="module")
def loader():
    pytest.importorskip("google.cloud.bigquery")
    pytest.importorskip("google.cloud.storage")
    sys.path.insert(0, str(LOADER_DIR))
    import crm_loader
    return crm_loader


def job_block():
    return block(text(CRM_EXPORTS_TF), 'resource "google_cloud_run_v2_job" "crm_loader"')


# ---------------------------------------------------------------- the numbers

def test_the_lock_outlives_the_job_timeout_but_not_by_much(loader):
    timeout = int(re.search(r'timeout\s*=\s*"(\d+)s"', job_block()).group(1))
    assert timeout == 900
    assert loader.LOCK_TTL_SECONDS > timeout            # a loader that is alive can never lose its lock to expiry
    assert loader.LOCK_TTL_SECONDS <= timeout + 300     # a dead one is not waited for much longer than a micro-batch cycle


def test_an_execution_is_one_loader_that_is_not_retried():
    job = job_block()
    assert re.search(r"task_count\s*=\s*1\b", job)      # two tasks in one execution would be two loaders
    assert re.search(r"max_retries\s*=\s*0\b", job)     # the next micro-batch run is the retry, under a fresh lock


def test_a_busy_run_and_a_lost_lock_are_distinguished_by_severity_and_exit_code(loader):
    source = text(LOADER_DIR / "crm_loader.py")
    assert 'lock_event("crm_loader_busy", "WARNING"' in source             # a loader stepping aside is not an alert
    assert 'lock_event("crm_loader_lock_lost", "ERROR"' in source          # losing a lock mid-run is
    assert 'lock_event("crm_loader_lock_unavailable", "ERROR"' in source   # and so is not being able to use it at all
    assert loader.lock_event("x", "WARNING")                                # a JSON line Cloud Run turns into a log entry


def test_the_lock_events_do_not_page_anyone():
    """Only crm_guard_tripped (and the freshness and watchdog events) feed an alert policy; the lock's events are plain logs."""
    monitoring = text(ROOT / "terraform" / "modules" / "monitoring" / "main.tf")
    log_events = block(monitoring, "log_events = ")
    keys = set(re.findall(r"^\s*(\w+)\s*=\s*\"", log_events, flags=re.M))
    assert keys == {"freshness_breach", "watchdog_stale", "crm_guard_tripped"}
    assert not any(k.startswith("crm_loader_") for k in keys)


# ---------------------------------------------------------------- the image and the permissions

def test_the_image_copies_every_local_module_the_loader_imports():
    tree = ast.parse(text(LOADER_DIR / "crm_loader.py"))
    local = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module and (LOADER_DIR / f"{n.module}.py").exists()}
    local |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names if (LOADER_DIR / f"{a.name}.py").exists()}
    copied = set()
    for line in re.findall(r"^COPY (.+)$", text(LOADER_DIR / "Dockerfile"), flags=re.M):
        copied |= set(line.split()[:-1])               # everything but the destination
    assert local == {"create_raw_crm"}
    assert {f"{m}.py" for m in local} <= copied and "crm_loader.py" in copied


def test_the_existing_roles_are_enough_for_the_lock_table_and_its_statements():
    """create table, MERGE and UPDATE on raw_crm.load_lock need the dataset's Data Editor role and the right to run query
    jobs. Terraform grants both to sa-crm-loader, so the lock needs no new IAM."""
    accounts = text(ROOT / "terraform" / "modules" / "service_accounts" / "main.tf")
    editor = block(accounts, 'resource "google_bigquery_dataset_iam_member" "crm_loader"')
    assert 'role       = "roles/bigquery.dataEditor"' in editor and 'local.email["sa-crm-loader"]' in editor
    jobuser_line = next(line for line in accounts.splitlines() if '"sa-crm-loader/jobUser"' in line)
    assert "roles/bigquery.jobUser" in jobuser_line
    assert "dataset_id = var.crm_landing_dataset" in editor     # raw_crm, where load_lock is created


def test_the_lock_table_is_in_the_raw_crm_definition_and_the_loader_uses_the_same_name(loader):
    import create_raw_crm
    assert "load_lock" in create_raw_crm.TABLES
    assert [c.name for c in create_raw_crm.TABLES["load_lock"].columns] == ["lock_name", "holder", "acquired_at", "expires_at"]
    assert create_raw_crm.TABLES["load_lock"].partition_field is None      # one row; DML on it must not span partitions
    source = text(LOADER_DIR / "crm_loader.py")
    assert source.count("load_lock") >= 5 and loader.LOCK_NAME == "crm_loader"
