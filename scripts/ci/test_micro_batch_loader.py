"""H-e: what a micro-batch cycle does when the CRM loader succeeds, holds an export, or fails.

The real orchestration/micro_batch.workflow.yaml (from the `load_crm` step to the end, including the real `run_job`
subworkflow) is run by the small interpreter in workflow_sim.py. Cloud Run, BigQuery and logging are stand-ins that record
what the workflow asked of them. So these tests see what a cycle really did: which jobs it started and in which order, which
rows it wrote to pipeline_run_steps, and whether it ended in an error (which is what fires the "failed poc-* workflow" alert).

The rules being tested:
  * a clean load goes on to the dbt build, publish and the freshness check;
  * a HELD export is not a failure: the cycle succeeds, and a separate WARNING row says an export is waiting for approval;
  * a failed loader does not stop the build, publish and freshness check, is logged FAILED, and the workflow still ends in
    error afterwards so the failed-workflow alert fires;
  * a failing lookup of held exports never blocks anything.
"""
from pathlib import Path

import pytest
import yaml

from workflow_sim import Interpreter, WorkflowError

FILE = Path(__file__).resolve().parents[2] / "orchestration" / "micro_batch.workflow.yaml"
CRM_JOB, DBT_JOB = "poc-crm-loader", "poc-dbt-runner-dev"


class Cloud:
    """The stand-ins for everything outside the workflow, and a record of what the workflow did, in order."""

    def __init__(self, loader="ok", build="ok", held=(), held_query_fails=False):
        self.loader, self.build, self.held, self.held_query_fails = loader, build, list(held), held_query_fails
        self.events = []      # ("job", name) | ("row", step, status) | ("query", kind) | ("log", severity), in order
        self.runs = []        # (job, container overrides) of every job the workflow started
        self.rows = []        # the pipeline_run_steps rows
        self.queries = []     # the SQL of every BigQuery query
        self.logs = []        # (severity, text)

    def connectors(self):
        return {
            "log_step": self.log_step,
            "sys.log": self.sys_log,
            "googleapis.run.v2.projects.locations.jobs.run": self.run_job,
            "googleapis.bigquery.v2.jobs.query": self.query,
        }

    def log_step(self, args):
        row = {k: args[k] for k in ("step", "status", "error", "entity", "step_order")}
        self.rows.append(row)
        self.events.append(("row", row["step"], row["status"]))

    def sys_log(self, args):
        self.logs.append((args.get("severity"), args.get("text")))
        self.events.append(("log", args.get("severity")))

    def run_job(self, args):
        job = args["name"].rsplit("/", 1)[1]
        overrides = (args["body"].get("overrides") or {}).get("containerOverrides", [{}])[0]
        self.runs.append((job, overrides))
        self.events.append(("job", job))
        if job == CRM_JOB and self.loader == "fail":
            raise WorkflowError({"message": "Execution poc-crm-loader-x2k9f failed: task 0 exited with code 1", "code": 9})
        if job == CRM_JOB and self.loader == "timeout":
            raise WorkflowError({"message": "Connector timed out after 900 seconds", "tags": ["TimeoutError"]})
        if job == DBT_JOB and self.build == "fail":
            raise WorkflowError({"message": "Execution poc-dbt-runner-dev-q7 failed: dbt build exited with code 1", "code": 9})
        return {}

    def query(self, args):
        sql = args["body"]["query"]
        self.queries.append(sql)
        if "load_log" in sql:
            self.events.append(("query", "held"))
            if self.held_query_fails:
                raise WorkflowError({"message": "Access Denied: raw_crm.load_log", "code": 403})
            return {"rows": [{"f": [{"v": str(len(self.held))}, {"v": ",".join(self.held) or None}]}]}
        self.events.append(("query", "freshness_gate"))
        return {}                                   # no earlier freshness check: the check runs

    # ---- what the tests ask
    def jobs(self):
        return [job for job, _ in self.runs]

    def statuses(self):
        return [(r["step"], r["status"]) for r in self.rows]

    def row(self, step, status=None):
        found = [r for r in self.rows if r["step"] == step and (status is None or r["status"] == status)]
        assert len(found) == 1, (step, status, self.rows)
        return found[0]

    def position(self, event):
        return self.events.index(event)


class Outcome:
    def __init__(self, cloud, returned, error):
        self.cloud, self.returned, self.error = cloud, returned, error


def run_cycle(cloud=None, run_crm_loader=True, crm_bucket="b", **kw):
    cloud = cloud or Cloud(**kw)
    doc = yaml.safe_load(FILE.read_text(encoding="utf-8"))
    scope = {
        "run_crm_loader": run_crm_loader, "crm_bucket": crm_bucket, "crm_prefix": "crm", "crm_job": CRM_JOB,
        "crm_dataset": "raw_crm", "crm_timeout_seconds": 900, "project_id": "p", "dbt_job": DBT_JOB,
        "dbt_timeout_seconds": 1200, "dbt_vars": None, "run_freshness": True, "freshness_threshold_seconds": 480,
        "workflow_id": "poc-micro-batch-dev", "run_id": "run-1", "env_name": "dev", "started": 0.0,
        "ctx": {"project_id": "p", "location": "us-central1", "run_id": "run-1", "ops_dataset": "ops_dev",
                "table_id": "pipeline_run_steps"},
    }
    names = [next(iter(step)) for step in doc["main"]["steps"]]
    start = "init_loader_status" if "init_loader_status" in names else "load_crm"       # the older workflow has no such step
    try:
        returned, error = Interpreter(doc, cloud.connectors()).run_main_from(start, scope), None
    except WorkflowError as e:
        returned, error = None, e.value
    return Outcome(cloud, returned, error)


# ---------------------------------------------------------------- a clean load

def test_a_clean_cycle_loads_then_builds_publishes_and_succeeds():
    out = run_cycle()
    cloud = out.cloud
    assert out.error is None and out.returned["status"] == "SUCCESS"
    assert cloud.jobs() == [CRM_JOB, DBT_JOB]
    assert cloud.statuses() == [("load_crm", "SUCCESS"), ("build_publish", "SUCCESS"), ("freshness", "SUCCESS"), ("run_total", "SUCCESS")]
    assert cloud.position(("job", CRM_JOB)) < cloud.position(("job", DBT_JOB))


def test_the_loader_is_started_with_the_bucket_prefix_and_project_and_nothing_else():
    out = run_cycle(crm_bucket="gks-datalake-poc2-dev-crm-exports")
    (job, overrides) = out.cloud.runs[0]
    assert job == CRM_JOB
    assert overrides == {"args": ["--bucket", "gks-datalake-poc2-dev-crm-exports", "--prefix", "crm", "--project", "p"]}


def test_the_dbt_build_still_gets_the_freshness_check_switched_on():
    out = run_cycle()
    (_, overrides) = out.cloud.runs[1]
    assert {"name": "RUN_FRESHNESS_CHECK", "value": "true"} in overrides["env"]


def test_the_loader_is_skipped_and_logged_when_it_is_switched_off():
    out = run_cycle(run_crm_loader=False)
    assert out.error is None and out.cloud.jobs() == [DBT_JOB]
    assert out.cloud.row("load_crm", "SKIPPED")["error"] == "run_crm_loader is false"
    assert out.cloud.queries and all("load_log" not in q for q in out.cloud.queries)   # nothing to check for held exports


# ---------------------------------------------------------------- a held export

def test_a_held_export_is_not_a_failure_and_is_recorded_separately():
    out = run_cycle(held=["20261130T070000Z"])
    cloud = out.cloud
    assert out.error is None and out.returned["status"] == "SUCCESS"                   # the cycle succeeds
    assert cloud.jobs() == [CRM_JOB, DBT_JOB]                                           # and the build runs
    assert ("load_crm", "SUCCESS") in cloud.statuses()                                  # the loader itself exited 0
    held = cloud.row("load_crm_held", "WARNING")
    assert held["error"] == "1 export(s) held, waiting for approval: 20261130T070000Z"
    assert not any(status == "FAILED" for _, status in cloud.statuses())                # not mixed up with a failure
    assert cloud.position(("row", "load_crm_held", "WARNING")) < cloud.position(("job", DBT_JOB))


def test_several_held_exports_are_all_named():
    out = run_cycle(held=["20261130T070000Z", "20261130T080000Z"])
    assert out.cloud.row("load_crm_held")["error"] == "2 export(s) held, waiting for approval: 20261130T070000Z,20261130T080000Z"


def test_no_held_row_is_written_when_nothing_is_held():
    out = run_cycle(held=[])
    assert all(step != "load_crm_held" for step, _ in out.cloud.statuses())


def test_the_held_lookup_is_scoped_to_the_loaders_own_bucket_and_prefix():
    """The same load_log table also holds rows of hand tests in another bucket. Those exports are not in the folder the
    loader reads, so they must never be reported as waiting (the live table has such a row)."""
    out = run_cycle(held=[], crm_bucket="gks-datalake-poc2-dev-crm-exports")
    (sql,) = [q for q in out.cloud.queries if "load_log" in q]
    assert "`p.raw_crm.load_log`" in sql
    assert "STARTS_WITH(folder, 'gs://gks-datalake-poc2-dev-crm-exports/crm/')" in sql
    assert "status = 'HELD' AND NOT approved" in sql
    assert "ROW_NUMBER() OVER (PARTITION BY export_ts ORDER BY logged_at DESC) = 1" in sql     # the newest row is the state


def test_a_failing_lookup_of_held_exports_blocks_nothing():
    out = run_cycle(held_query_fails=True)
    cloud = out.cloud
    assert out.error is None and cloud.jobs() == [CRM_JOB, DBT_JOB]
    assert all(step != "load_crm_held" for step, _ in cloud.statuses())
    severity, text = cloud.logs[0]
    assert severity == "WARNING" and "Could not read raw_crm.load_log for held exports" in text and "Access Denied" in text


# ---------------------------------------------------------------- a failed loader

@pytest.mark.parametrize("kind, marker", [("fail", "exited with code 1"), ("timeout", "timed out")])
def test_a_failed_loader_does_not_stop_the_build_publish_and_freshness_check(kind, marker):
    out = run_cycle(loader=kind)
    cloud = out.cloud
    assert cloud.jobs() == [CRM_JOB, DBT_JOB]                                    # the dbt job ran after the loader failed
    assert ("build_publish", "SUCCESS") in cloud.statuses() and ("freshness", "SUCCESS") in cloud.statuses()
    assert marker in cloud.row("load_crm", "FAILED")["error"]                    # logged FAILED, with the loader's own message
    (_, overrides) = cloud.runs[1]
    assert {"name": "RUN_FRESHNESS_CHECK", "value": "true"} in overrides["env"]  # a stale CRM export is still reported


@pytest.mark.parametrize("kind, marker", [("fail", "exited with code 1"), ("timeout", "timed out")])
def test_a_failed_loader_still_ends_the_workflow_in_error_after_the_cycle_ran(kind, marker):
    """The failed-workflow alert fires for a workflow that ends FAILED, so the failure must not be swallowed."""
    out = run_cycle(loader=kind)
    cloud = out.cloud
    assert out.error is not None and out.returned is None
    assert marker in out.error["message"]                                              # the loader's own error, not a new one
    total = cloud.row("run_total", "FAILED")
    assert total["error"].startswith("the CRM loader failed, the rest of the cycle ran: ")
    assert ("run_total", "SUCCESS") not in cloud.statuses()
    # order: the loader fails, the build runs, and only then does the workflow fail
    assert (cloud.position(("row", "load_crm", "FAILED")) < cloud.position(("job", DBT_JOB))
            < cloud.position(("row", "run_total", "FAILED")))


def test_no_held_lookup_is_made_after_a_failed_loader():
    out = run_cycle(loader="fail")
    assert all("load_log" not in q for q in out.cloud.queries)


def test_a_failed_loader_and_a_failed_build_are_both_visible_and_the_build_error_ends_the_run():
    out = run_cycle(loader="fail", build="fail")
    cloud = out.cloud
    assert ("load_crm", "FAILED") in cloud.statuses() and ("build_publish", "FAILED") in cloud.statuses()
    assert "dbt build exited with code 1" in out.error["message"]                 # the later, build error ends the workflow


def test_a_missing_bucket_is_a_loader_failure_that_still_lets_the_cycle_run():
    out = run_cycle(crm_bucket="")
    cloud = out.cloud
    assert cloud.jobs() == [DBT_JOB]                                              # the loader could not start; the build ran
    assert "no crm_bucket is set" in cloud.row("load_crm", "FAILED")["error"]
    assert out.error == "run_crm_loader is true but no crm_bucket is set"         # and the workflow fails at the end


# ---------------------------------------------------------------- what ends in error (the alert), and what does not

@pytest.mark.parametrize("scenario, ends_in_error", [
    ({}, False),                                          # a clean load
    ({"held": ["20261130T070000Z"]}, False),              # a held export is not a failure
    ({"held_query_fails": True}, False),                  # an informational lookup that failed
    ({"run_crm_loader": False}, False),                   # the loader is switched off
    ({"loader": "fail"}, True),                           # the loader exited non-zero
    ({"loader": "timeout"}, True),                        # the loader did not finish in time
    ({"crm_bucket": ""}, True),                           # the loader could not be started
])
def test_only_a_real_loader_problem_ends_the_workflow_in_error(scenario, ends_in_error):
    assert (run_cycle(**scenario).error is not None) is ends_in_error
