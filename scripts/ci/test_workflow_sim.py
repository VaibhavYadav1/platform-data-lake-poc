"""The workflow interpreter used by test_micro_batch_loader.py must itself be trustworthy: it has to follow the documented
Cloud Workflows semantics for the constructs it models, and refuse (not guess) anything it does not model."""
import pytest
import yaml

from workflow_sim import Interpreter, WorkflowError, evaluate, translate, wrap


def run(text, scope=None, connectors=None, start="a"):
    doc = yaml.safe_load(text)
    return Interpreter(doc, connectors or {}).run_main_from(start, scope or {})


# ---------------------------------------------------------------- expressions

@pytest.mark.parametrize("expression, scope, expected", [
    ('${1 + 2}', {}, 3),
    ('${"a" + "b"}', {}, "ab"),
    ('${x == null}', {"x": None}, True),
    ('${x != null and y == true}', {"x": 1, "y": True}, True),
    ('${false or not false}', {}, True),
    ('${default(x, "d")}', {"x": None}, "d"),
    ('${default(x, "d")}', {"x": "v"}, "v"),
    ('${map.get(m, "k")}', {"m": {"k": 5}}, 5),
    ('${map.get(m, "missing")}', {"m": {"k": 5}}, None),
    ('${len(default(map.get(r, "rows"), [])) > 0}', {"r": {}}, False),
    ('${r.rows[0].f[1].v}', {"r": {"rows": [{"f": [{"v": "a"}, {"v": "b"}]}]}}, "b"),
    ('${if(x, "yes", "no")}', {"x": False}, "no"),
    ('${list.concat(["a"], ["b"])}', {}, ["a", "b"]),
    ('${int("7") + 1}', {}, 8),
    ('${string(x)}', {"x": None}, "null"),
    ('${double("2.5") > 2}', {}, True),
])
def test_expressions_follow_the_workflows_semantics(expression, scope, expected):
    assert evaluate(expression, wrap(scope)) == expected


def test_words_inside_string_literals_are_left_alone():
    """null, true and map.get inside a quoted string (for example in SQL) must not be rewritten."""
    assert evaluate('${"is null or true: map.get(" + x}', {"x": "ok"}) == "is null or true: map.get(ok"
    assert "None" not in translate('"null" + y')


def test_a_whole_string_is_an_expression_and_other_strings_are_literals():
    assert evaluate("plain text", {}) == "plain text"
    assert evaluate({"a": "${1 + 1}", "b": ["${2 + 2}", "x"]}, {}) == {"a": 2, "b": [4, "x"]}


def test_a_function_the_interpreter_does_not_model_is_refused_not_guessed():
    with pytest.raises(NotImplementedError):
        evaluate('${json.encode_to_string(x)}', {"x": 1})


# ---------------------------------------------------------------- steps

def test_assign_and_switch_run_the_first_true_case_only():
    text = """
main:
  steps:
    - a:
        assign:
          - x: 1
    - b:
        switch:
          - condition: ${x == 2}
            assign:
              - y: "two"
          - condition: ${x == 1}
            assign:
              - y: "one"
          - condition: true
            assign:
              - y: "default"
    - c:
        return: ${y}
"""
    assert run(text) == "one"


def test_try_except_catches_a_raise_and_binds_the_error():
    text = """
main:
  steps:
    - a:
        try:
          steps:
            - boom:
                raise: {message: "bad", code: 9}
        except:
          as: e
          steps:
            - keep:
                assign:
                  - seen: ${e.message + ":" + string(e.code)}
    - b:
        return: ${seen}
"""
    assert run(text) == "bad:9"


def test_an_error_that_is_not_caught_ends_the_run_with_its_payload():
    text = """
main:
  steps:
    - a:
        raise: {message: "fatal"}
"""
    with pytest.raises(WorkflowError) as error:
        run(text)
    assert error.value.value == {"message": "fatal"}


def test_a_failed_connector_inside_try_is_caught_and_without_try_it_propagates():
    text = """
main:
  steps:
    - a:
        try:
          call: googleapis.thing
          args: {n: 1}
          result: r
        except:
          as: e
          steps:
            - keep:
                assign:
                  - r: "caught"
    - b:
        return: ${r}
"""
    def failing(args):
        raise WorkflowError({"message": "down"})

    assert run(text, connectors={"googleapis.thing": failing}) == "caught"

    without_try = """
main:
  steps:
    - a:
        call: googleapis.thing
"""
    with pytest.raises(WorkflowError, match="down"):
        run(without_try, connectors={"googleapis.thing": failing})


def test_subworkflows_run_with_their_own_variables_and_return_a_value():
    text = """
main:
  steps:
    - a:
        assign:
          - n: 5
    - b:
        call: double_it
        args: {n: 3}
        result: r
    - c:
        return: ${string(n) + "/" + string(r)}
double_it:
  params: [n]
  steps:
    - x:
        return: ${n * 2}
"""
    assert run(text) == "5/6"                       # the subworkflow's n is its own, the caller's n is untouched


def test_a_call_with_no_subworkflow_and_no_connector_is_refused():
    text = """
main:
  steps:
    - a:
        call: googleapis.unknown.thing
"""
    with pytest.raises(NotImplementedError):
        run(text)


@pytest.mark.parametrize("construct", ["next: end", "retry: {}", "parallel: {}", "for: {value: v, in: [1]}"])
def test_constructs_the_interpreter_does_not_model_are_refused(construct):
    text = f"main:\n  steps:\n    - a:\n        {construct}\n"
    with pytest.raises(NotImplementedError):
        run(text)


def test_the_real_workflow_runs_without_hitting_anything_unmodelled():
    """If micro_batch.workflow.yaml starts to use a construct the interpreter does not model, this fails and says which."""
    from test_micro_batch_loader import run_cycle
    out = run_cycle()
    assert out.error is None
