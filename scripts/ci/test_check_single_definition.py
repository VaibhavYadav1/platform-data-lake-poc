"""Tests for scripts/ci/check_single_definition.py (B8, AT-19 test 3) and for the CI step that runs it.

The checker finds the repository from its own file location (parents[2]), so each test copies the real, unmodified
script into a temporary tree and runs it there. Nothing in the real repository is read or changed.

Not covered here on purpose: the scan scope and the matching rules (decisions F-c and F-d in
docs/poc2/POC-B-pending-changes.md). These tests only pin today's behaviour for the cases below.

The checker scans scripts/, including this file. So the literals it looks for are built at run time below and never
written out in this source, otherwise this file would fail the check it tests.
"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

CI_DIR = Path(__file__).resolve().parent
CHECKER = CI_DIR / "check_single_definition.py"
PR_YAML = CI_DIR.parent.parent / "cloudbuild" / "pr.yaml"

ENUM = "CUS" + "TOMER"            # the enum value of a customer account
QENUM = "'" + ENUM + "'"          # ... as it is written in SQL
CODE = "1000" + "00000"           # the CRM type code of a customer


def make_tree(tmp_path, files):
    """A temporary repository: the real checker at scripts/ci/ plus the given files (relative path -> text)."""
    (tmp_path / "scripts" / "ci").mkdir(parents=True)
    shutil.copy(CHECKER, tmp_path / "scripts" / "ci" / CHECKER.name)
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def run_checker(tree):
    """Run the copied checker. Returns (exit code, output lines with / as the path separator)."""
    done = subprocess.run(
        [sys.executable, str(tree / "scripts" / "ci" / CHECKER.name)],
        capture_output=True, text=True, cwd=tree, timeout=60,
    )
    return done.returncode, done.stdout.replace("\\", "/").splitlines()


def fail_lines(lines):
    return [line for line in lines if line.startswith("FAIL ")]


# ---------------------------------------------------------------- clean files pass

def test_clean_files_pass(tmp_path):
    tree = make_tree(tmp_path, {
        "dbt/models/marts/dim_thing.sql": "select account_id, status from {{ ref('stg_thing') }}\n",
        "dbt/tests/at99_something.sql": "select 1 where false\n",
        "dbt/macros/helper.sql": "{% macro helper() %}1{% endmacro %}\n",
        "scripts/other.py": "print('hello')\n",
    })
    code, lines = run_checker(tree)
    assert code == 0
    assert fail_lines(lines) == []
    assert "single-definition check: 0 problems" in lines


# ---------------------------------------------------------------- the enum literal in a model fails

def test_customer_literal_in_a_model_fails(tmp_path):
    tree = make_tree(tmp_path, {
        "dbt/models/marts/dim_account_copy.sql":
            "select account_id\nfrom {{ ref('stg_account') }}\nwhere customer_type_enum = " + QENUM + "\n",
    })
    code, lines = run_checker(tree)
    assert code == 1
    assert len(fail_lines(lines)) == 1
    assert "single-definition check: 1 problems" in lines


# ---------------------------------------------------------------- the type code in a dbt test fails

def test_customer_code_in_a_dbt_test_fails(tmp_path):
    tree = make_tree(tmp_path, {
        "dbt/tests/at99_bad.sql":
            "select account_id\nfrom {{ ref('stg_account') }}\nwhere customer_type_code = '" + CODE + "'\n",
    })
    code, lines = run_checker(tree)
    assert code == 1
    assert len(fail_lines(lines)) == 1
    assert "single-definition check: 1 problems" in lines


# ---------------------------------------------------------------- allowed literal in an exempt file passes

@pytest.mark.parametrize("rel, text", [
    ("dbt/seeds/map_customer_type.csv", "customer_type_code,customer_type_enum\n" + CODE + "," + ENUM + "\n"),
    ("dbt/macros/is_customer.sql",
     "{% macro is_customer(t, s) %}({{ t }} = " + QENUM + " and {{ s }} = 'Active'){% endmacro %}\n"),
])
def test_allowed_literal_in_an_exempt_file_passes(tmp_path, rel, text):
    tree = make_tree(tmp_path, {rel: text})
    code, lines = run_checker(tree)
    assert code == 0
    assert fail_lines(lines) == []
    assert "single-definition check: 0 problems" in lines


def test_the_exemption_is_for_that_file_only(tmp_path):
    """The same literal passes in the macro file and fails in a sibling file in the same folder."""
    literal = "select 1 where t = " + QENUM + "\n"
    tree = make_tree(tmp_path, {
        "dbt/macros/is_customer.sql": literal,
        "dbt/macros/another_macro.sql": literal,
    })
    code, lines = run_checker(tree)
    assert code == 1
    failed = fail_lines(lines)
    assert len(failed) == 1 and "dbt/macros/another_macro.sql:1:" in failed[0]
    assert not any("is_customer.sql" in line for line in failed)


# ---------------------------------------------------------------- failure output names the file and the line

def test_failure_output_names_the_file_and_the_line_number(tmp_path):
    tree = make_tree(tmp_path, {
        "dbt/models/marts/dim_account_copy.sql":
            "select account_id\nfrom {{ ref('stg_account') }}\nwhere customer_type_enum = " + QENUM + "\n",
        "dbt/tests/at99_bad.sql":
            "-- first line\n-- second line\n-- third line\nselect 1 where code = " + CODE + "\n",
    })
    code, lines = run_checker(tree)
    assert code == 1
    failed = sorted(fail_lines(lines))
    assert failed == [
        "FAIL dbt/models/marts/dim_account_copy.sql:3: where customer_type_enum = " + QENUM,
        "FAIL dbt/tests/at99_bad.sql:4: select 1 where code = " + CODE,
    ]
    assert "single-definition check: 2 problems" in lines


# ---------------------------------------------------------------- the CI step (F-a)

def rule_step():
    config = yaml.safe_load(PR_YAML.read_text(encoding="utf-8"))
    return next(step for step in config["steps"] if step["id"] == "rule-single-definition")


def test_ci_step_has_no_skip_branch():
    script = rule_step()["args"][-1]
    assert "SKIPPED" not in script
    assert "check_single_definition.py" in script


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell (the CI image has one)")
def test_ci_step_fails_with_a_clear_error_when_the_script_is_missing(tmp_path):
    """Runs the step's own shell text in a folder that has no scripts/ci/check_single_definition.py."""
    step = rule_step()
    assert step["entrypoint"] == "sh"
    done = subprocess.run(
        [shutil.which("sh"), "-c", step["args"][-1]],
        capture_output=True, text=True, cwd=tmp_path, timeout=60,
    )
    assert done.returncode != 0
    assert "rule-single-definition" in done.stderr
    assert "check_single_definition.py is missing" in done.stderr
