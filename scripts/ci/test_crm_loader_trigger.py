"""H-a: the dev micro-batch is the one trigger of poc-crm-loader (POC B, B3 and section 11.5 of the POC B document).

The separate hourly Scheduler job (poc-crm-loader-hourly) was a second caller that the plan does not have. With two callers
and no lock, two loaders could run at once and double an export. These tests keep it that way, and check that the
micro-batch passes the loader the same bucket, prefix and project as the job's own defaults.

Structural checks on Terraform and the workflow files. They cannot prove what runs in the cloud; the live values were
read once, read-only, and are recorded in docs/poc2/POC-B-pending-changes.md, section K.
"""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
TERRAFORM = ROOT / "terraform"
ORCH = ROOT / "orchestration"
CRM_EXPORTS_TF = TERRAFORM / "shared" / "crm_exports.tf"
WORKFLOW = ORCH / "micro_batch.workflow.yaml"


def read(path):
    return Path(path).read_text(encoding="utf-8").replace("\r\n", "\n")


def tf_files():
    return [p for p in TERRAFORM.rglob("*.tf") if ".terraform" not in p.parts]


def block_from(text, start):
    """The text between the braces of the block whose header starts at index `start`."""
    open_at = text.index("{", start)
    depth = 0
    for i in range(open_at, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[open_at + 1:i]
    raise AssertionError("unbalanced braces")


def scheduler_jobs():
    """{terraform resource name: block text} of every google_cloud_scheduler_job in the repo."""
    jobs = {}
    for path in tf_files():
        text = read(path)
        for m in re.finditer(r'resource "google_cloud_scheduler_job" "([^"]+)"', text):
            jobs[m.group(1)] = block_from(text, m.start())
    return jobs


def tfvars(path):
    return dict(re.findall(r'^(\w+)\s*=\s*"?([^"\n#]+?)"?\s*(?:#.*)?$', read(path), flags=re.M))


def init_defaults():
    init = next(s["init"] for s in yaml.safe_load(read(WORKFLOW))["main"]["steps"] if "init" in s)
    return {k: v for item in init["assign"] for k, v in item.items()}


def literal_default(expression, variable):
    """The literal default of `${default(map.get(cfg, "<variable>"), "<literal>")}`."""
    return re.search(r'default\(map\.get\(cfg, "' + variable + r'"\), "([^"]*)"\)', expression).group(1)


# ---------------------------------------------------------------- one trigger

def test_no_scheduler_job_in_terraform_starts_the_crm_loader():
    jobs = scheduler_jobs()
    assert {"simulator_tick", "micro_batch"} <= set(jobs)      # the scan finds the jobs that do exist
    for name, body in jobs.items():
        assert "crm_loader" not in body and "crm-loader" not in body, name
        assert "crm_loader" not in name


def test_the_hourly_loader_job_is_gone_from_terraform():
    for path in tf_files():
        text = read(path)
        assert "crm_loader_hourly" not in text, path
        assert not re.search(r'name\s*=\s*"poc-crm-loader-hourly"', text), path


def test_crm_exports_tf_defines_the_loader_job_and_no_scheduler_job():
    text = read(CRM_EXPORTS_TF)
    assert 'resource "google_cloud_run_v2_job" "crm_loader"' in text
    assert "google_cloud_scheduler_job" not in text


def test_only_the_micro_batch_workflow_starts_the_loader():
    mentioning = sorted(p.name for p in ORCH.glob("*.yaml") if "poc-crm-loader" in read(p))
    assert mentioning == ["micro_batch.workflow.yaml"]
    # night-off and morning-on pause and resume scheduler jobs; none of them is a loader trigger
    for name in ("night_off.workflow.yaml", "morning_on.workflow.yaml"):
        assert "crm-loader" not in read(ORCH / name)


def test_the_loader_job_is_created_only_by_the_shared_stack():
    defining = [p for p in tf_files() if 'resource "google_cloud_run_v2_job" "crm_loader"' in read(p)]
    assert CRM_EXPORTS_TF in defining
    # the only other definition is an optional one in the run_jobs module. No stack uses that module, so it creates
    # nothing today. If one ever does, this fails: two definitions of poc-crm-loader would fight over one job.
    assert [p.parent.name for p in defining if p != CRM_EXPORTS_TF] in ([], ["run_jobs"])
    users = [p for p in tf_files() if re.search(r'source\s*=\s*"[^"]*modules/run_jobs"', read(p))]
    assert users == []


def test_the_job_level_invoker_binding_is_still_there():
    """Kept on purpose when the hourly job was removed: removing an IAM binding is a separate decision (section K)."""
    text = read(CRM_EXPORTS_TF)
    assert 'resource "google_cloud_run_v2_job_iam_member" "orchestrator_runs_crm_loader"' in text
    assert re.search(r'role\s*=\s*"roles/run.invoker"', text)


# ---------------------------------------------------------------- the micro-batch passes the right arguments

def job_default_args():
    """The arguments poc-crm-loader runs with when nobody overrides them (terraform/shared/crm_exports.tf)."""
    text = read(CRM_EXPORTS_TF)
    job = block_from(text, text.index('resource "google_cloud_run_v2_job" "crm_loader"'))
    return re.search(r"args\s*=\s*\[([^\]]+)\]", job).group(1)


def test_dev_turns_the_loader_on_and_names_the_bucket_the_loader_reads():
    dev = tfvars(TERRAFORM / "env" / "dev.tfvars")
    assert dev["run_crm_loader"] == "true"
    assert dev["crm_bucket"] == f'{dev["project_id"]}-crm-exports'
    assert re.search(r'crm_exports_bucket\s*=\s*"\$\{var\.project_id\}-crm-exports"', read(CRM_EXPORTS_TF))


def test_terraform_hands_the_flag_and_the_bucket_to_the_workflow():
    env = read(TERRAFORM / "env" / "micro_batch.tf")
    assert "run_crm_loader                     = var.run_crm_loader" in env
    assert "crm_bucket                         = var.crm_bucket" in env
    module = read(TERRAFORM / "modules" / "micro_batch" / "main.tf")
    assert "POC_RUN_CRM_LOADER = tostring(var.run_crm_loader)" in module
    assert "POC_CRM_BUCKET     = var.crm_bucket" in module


def test_the_workflow_calls_the_loader_job_with_bucket_prefix_and_project():
    defaults = init_defaults()
    job = re.search(r'name\s*=\s*"([^"]+)"', block_from(read(CRM_EXPORTS_TF), read(CRM_EXPORTS_TF).index('resource "google_cloud_run_v2_job" "crm_loader"'))).group(1)
    assert literal_default(defaults["crm_job"], "crm_job") == job == "poc-crm-loader"
    assert 'sys.get_env("POC_CRM_BUCKET", "")' in defaults["crm_bucket"]
    assert defaults["project_id"] == '${sys.get_env("GOOGLE_CLOUD_PROJECT_ID")}'
    steps = next(s["load_crm"] for s in yaml.safe_load(read(WORKFLOW))["main"]["steps"] if "load_crm" in s)
    case = next(c for c in steps["switch"] if c["condition"] == "${run_crm_loader}")
    call = next(i["run_crm_loader_job"] for i in case["steps"] if "run_crm_loader_job" in i)["try"]   # H-e: under try/except
    assert call["call"] == "run_job" and call["args"]["job"] == "${crm_job}"
    assert call["args"]["job_args"] == '${["--bucket", crm_bucket, "--prefix", crm_prefix, "--project", project_id]}'
    assert call["args"]["warn_only"] is False


def test_what_the_micro_batch_passes_equals_the_job_defaults():
    """Resolve the three values the way the deployed workflow gets them and compare them with the job's own arguments."""
    dev = tfvars(TERRAFORM / "env" / "dev.tfvars")
    bucket = dev["crm_bucket"]                                   # POC_CRM_BUCKET
    prefix = literal_default(init_defaults()["crm_prefix"], "crm_prefix")
    project = dev["project_id"]                                  # GOOGLE_CLOUD_PROJECT_ID is the workflow's project
    default_args = [a.strip() for a in job_default_args().split(",")]
    resolved = ['"--bucket"', f'"{bucket}"', '"--prefix"', f'"{prefix}"', '"--project"', f'"{project}"']
    expected = ['"--bucket"', "google_storage_bucket.crm_exports.name", '"--prefix"', '"crm"', '"--project"', "var.project_id"]
    assert default_args == expected
    assert resolved[0::2] == expected[0::2]                      # the same flags, in the same order
    assert (bucket, prefix, project) == (f"{project}-crm-exports", "crm", "gks-datalake-poc2-dev")


def test_the_simulator_writes_the_prefix_the_loader_reads():
    assert 'crm_prefix="crm"' in read(ROOT / "simulator" / "tick.py")
    assert literal_default(init_defaults()["crm_prefix"], "crm_prefix") == "crm"


def test_int_does_not_run_the_loader_by_default():
    assert re.search(r'variable "run_crm_loader".*?default\s*=\s*false', read(TERRAFORM / "env" / "micro_batch.tf"), flags=re.S)
    assert re.search(r'variable "run_crm_loader".*?default\s*=\s*false', read(TERRAFORM / "modules" / "micro_batch" / "variables.tf"), flags=re.S)
