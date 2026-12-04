"""E4: the micro-batch workflow keeps the plan's step order and logs every step.

These are structural checks on the YAML. They cannot prove the workflow runs (that needs the
Cloud Run jobs from E3), but they catch the mistakes that are cheap to make and costly to find
in the cloud: a step moved, a freshness failure that stops the build, a job that is not logged.
"""
from pathlib import Path

import pytest
import yaml

FILE = Path(__file__).resolve().parents[2] / "orchestration" / "micro_batch.workflow.yaml"
ENTRYPOINT = Path(__file__).resolve().parents[2] / "dbt" / "entrypoint.sh"


@pytest.fixture(scope="module")
def doc():
    return yaml.safe_load(FILE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def entrypoint_text():
    return ENTRYPOINT.read_text(encoding="utf-8")


def steps_of(workflow):
    return workflow["steps"]


def name_of(step):
    return next(iter(step))


def walk(node):
    """Yield every dict and list nested in node."""
    yield node
    if isinstance(node, dict):
        for v in node.values():
            yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)


def step_names(workflow):
    """Names of every step in a (sub)workflow, nested ones included."""
    names = list(map(name_of, workflow["steps"]))
    for node in walk(workflow["steps"]):
        # Only a list under a `steps:` key holds steps; `assign:` lists look similar but are not.
        if isinstance(node, dict) and isinstance(node.get("steps"), list):
            names += [name_of(s) for s in node["steps"]]
    return names


def main_step(doc, name):
    return next(s[name] for s in steps_of(doc["main"]) if name in s)


def test_plan_step_order(doc):
    order = ["init", "ensure_log_table", "single_run", "load_crm", "evaluate_freshness_gate", "build_publish", "freshness"]
    names = [name_of(s) for s in steps_of(doc["main"])]
    positions = [names.index(s) for s in order]
    assert positions == sorted(positions), names


def test_build_publish_runs_microbatch_and_fails_the_workflow(doc):
    step = main_step(doc, "build_publish")
    assert step["call"] == "run_job"
    assert step["args"]["job_args"] == "${build_args}"
    assert step["args"]["job_env"] == "${build_env}"
    assert main_step(doc, "prepare_build_args")["assign"] == [{"build_args": ["microbatch"]}]
    assert step["args"]["warn_only"] is False
    # Only one dbt Cloud Run job invocation per micro-batch cycle (load_crm + build_publish = 2 run_job calls)
    calls = [n for n in walk(doc["main"]) if isinstance(n, dict) and n.get("call") == "run_job"]
    assert len(calls) == 2


def test_source_freshness_is_warn_only(doc, entrypoint_text):
    env_vars = {item["name"]: item["value"] for item in main_step(doc, "prepare_build_env")["assign"][0]["build_env"]}
    assert env_vars["RUN_SOURCE_FRESHNESS"] == "true"
    assert "RUN_SOURCE_FRESHNESS" in entrypoint_text
    assert "dbt source freshness --target \"$TARGET\" ||" in entrypoint_text


def test_freshness_check_runs_after_publish_with_run_operation(doc, entrypoint_text):
    names = [name_of(s) for s in steps_of(doc["main"])]
    assert names.index("freshness") > names.index("build_publish")
    env_vars = {item["name"]: item["value"] for item in main_step(doc, "prepare_build_env")["assign"][0]["build_env"]}
    assert env_vars["RUN_FRESHNESS_CHECK"] == '${if(should_run_freshness, "true", "false")}'
    assert "RUN_FRESHNESS_CHECK" in entrypoint_text
    assert 'dbt run-operation freshness_check --target "$TARGET"' in entrypoint_text
    assert entrypoint_text.index("publish.py") < entrypoint_text.index("freshness_check")


def test_freshness_check_is_throttled_by_the_last_successful_check(doc):
    steps = main_step(doc, "evaluate_freshness_gate")["switch"][0]["steps"]
    gate = named(steps, "check_last_freshness")
    query = named(gate["try"]["steps"], "query_last_check")["args"]["body"]["query"]
    assert "step = 'freshness' AND status = 'SUCCESS'" in query
    freshness_cases = main_step(doc, "freshness")["switch"]
    included = named(freshness_cases[0]["steps"], "log_freshness_included")
    assert included["args"]["status"] == "SUCCESS"
    skipped = named(freshness_cases[1]["steps"], "log_freshness_throttled")
    assert skipped["args"]["status"] == "SKIPPED"
    # a failed lookup must run the check, never skip it
    assert named(steps, "init_freshness_gate")["assign"][0] == {"should_run_freshness": True}


def named(steps, name):
    return next(s[name] for s in steps if name in s)


def load_crm_cases(doc):
    return main_step(doc, "load_crm")["switch"]


def crm_steps(doc):
    """The steps that run when the loader is switched on and has a bucket."""
    return next(c for c in load_crm_cases(doc) if c["condition"] == "${run_crm_loader}")["steps"]


def test_crm_loader_is_gated_by_run_crm_loader(doc):
    cases = load_crm_cases(doc)
    # a missing bucket is checked first, then the loader runs, otherwise the skip is logged
    assert [c["condition"] for c in cases] == ['${run_crm_loader and crm_bucket == ""}', "${run_crm_loader}", True]
    assert named(crm_steps(doc), "run_crm_loader_job")["try"]["args"]["warn_only"] is False   # run_job logs FAILED and raises
    assert cases[2]["steps"][0]["log_load_crm_skipped"]["call"] == "log_step"


def test_a_missing_crm_bucket_is_logged_as_a_failure_and_the_loader_is_not_started(doc):
    guard = load_crm_cases(doc)[0]
    assert [next(iter(s)) for s in guard["steps"]] == ["log_no_crm_bucket", "remember_no_crm_bucket"]
    assert named(guard["steps"], "log_no_crm_bucket")["args"]["status"] == "FAILED"
    assert "run_crm_loader_job" not in [next(iter(s)) for s in guard["steps"]]
    assert not any("raise" in s[next(iter(s))] for s in guard["steps"])          # kept, raised at the end (H-e)


def test_the_loader_gets_bucket_prefix_and_project_as_arguments(doc):
    job_args = named(crm_steps(doc), "run_crm_loader_job")["try"]["args"]["job_args"]
    for flag in ('"--bucket", crm_bucket', '"--prefix", crm_prefix', '"--project", project_id'):
        assert flag in job_args


def test_a_loader_failure_is_kept_and_not_raised_where_it_happens(doc):
    """H-e: the failure is remembered, the cycle goes on, and fail_if_loader_failed raises it afterwards."""
    handler = named(crm_steps(doc), "run_crm_loader_job")["except"]
    assert handler["as"] == "loader_err"
    assert not any("raise" in s[next(iter(s))] for s in handler["steps"])
    assert named(handler["steps"], "remember_loader_failure")["assign"][0] == {"loader_error": "${loader_err}"}


def test_the_loader_failure_is_raised_after_the_cycle_has_run(doc):
    names = [name_of(s) for s in steps_of(doc["main"])]
    order = ["init_loader_status", "load_crm", "build_publish", "freshness", "fail_if_loader_failed", "log_run_total"]
    positions = [names.index(n) for n in order]
    assert positions == sorted(positions), names
    gate = main_step(doc, "fail_if_loader_failed")["switch"][0]
    assert gate["condition"] == "${loader_error != null}"
    assert named(gate["steps"], "raise_loader_failure")["raise"] == "${loader_error}"       # the loader's own error
    assert named(gate["steps"], "log_run_failed_by_loader")["args"]["status"] == "FAILED"


def test_a_held_export_is_recorded_as_a_warning_and_never_raised(doc):
    held = named(crm_steps(doc), "check_crm_held")["switch"][0]
    assert held["condition"] == "${loader_error == null}"                                    # only after a loader that worked
    report = named(held["steps"], "report_held_exports")["switch"][0]["steps"][0]["log_crm_held"]["args"]
    assert report["step"] == "load_crm_held" and report["status"] == "WARNING"
    lookup = named(held["steps"], "query_held_exports")
    assert "except" in lookup and named(lookup["except"]["steps"], "log_held_query_failure")["args"]["severity"] == "WARNING"
    assert not any("raise" in s[next(iter(s))] for s in lookup["except"]["steps"])           # a failed lookup blocks nothing


def test_the_dataset_of_load_log_is_a_setting_with_the_loaders_default(doc):
    init = named(steps_of(doc["main"]), "init")["assign"]
    assert next(i["crm_dataset"] for i in init if "crm_dataset" in i) == '${default(map.get(cfg, "crm_dataset"), "raw_crm")}'


def test_every_job_step_is_logged_by_run_job(doc):
    run_job = doc["run_job"]
    calls = [n["call"] for n in walk(run_job["steps"]) if isinstance(n, dict) and "call" in n]
    assert calls.count("log_step") == 2  # one on failure, one on success
    assert any(n.get("raise") for n in walk(run_job["steps"]) if isinstance(n, dict))


def test_run_job_only_warns_when_asked(doc):
    failure = next(
        s["run"]["except"]["steps"] for s in doc["run_job"]["steps"] if "run" in s
    )
    names = [name_of(s) for s in failure]
    assert names == ["log_failure", "warn_and_go_on", "raise_failure"]
    assert failure[1]["warn_and_go_on"]["switch"][0]["condition"] == "${warn_only}"


def test_skipped_overlap_returns_before_any_job(doc):
    names = [name_of(s) for s in steps_of(doc["main"])]
    skip_at = names.index("single_run")
    job_calls = [i for i, s in enumerate(steps_of(doc["main"])) if s[name_of(s)].get("call") == "run_job"]
    assert all(i > skip_at for i in job_calls)
    returns = [n for n in walk(main_step(doc, "single_run")) if isinstance(n, dict) and "return_skipped" in n]
    assert returns


def test_all_calls_resolve(doc):
    subworkflows = {k for k in doc if k != "main"}
    for node in walk(doc):
        if isinstance(node, dict) and "call" in node:
            target = node["call"]
            assert target in subworkflows or target.startswith(("googleapis.", "sys.", "http.")), target


def test_step_names_are_unique_within_each_workflow(doc):
    for name, workflow in doc.items():
        names = step_names(workflow)
        assert len(names) == len(set(names)), (name, sorted(n for n in names if names.count(n) > 1))


def test_no_hard_coded_environment(doc):
    """One file serves dev and int: the environment comes from POC_ENV or args."""
    text = FILE.read_text(encoding="utf-8")
    assert "ops_dev" not in text and "ops_int" not in text
    assert "gks-datalake" not in text


def test_no_reserved_variable_names(doc):
    """Workflows rejects a variable named like a reserved word, and only at deploy time."""
    reserved = {"env"}  # add a word here whenever Workflows rejects one
    assigned = set()
    for workflow in doc.values():
        assigned |= set(workflow.get("params", []))
        for node in walk(workflow["steps"]):
            if isinstance(node, dict) and isinstance(node.get("assign"), list):
                for item in node["assign"]:
                    assigned |= set(item)
    assert not assigned & reserved, assigned & reserved
