"""A small interpreter for the part of Google Cloud Workflows that orchestration/micro_batch.workflow.yaml uses.

It exists so that tests can run the REAL workflow YAML (including the real `run_job` subworkflow) against stand-ins for the
cloud calls, and look at what a cycle did: which jobs it started and in which order, which rows it wrote to
pipeline_run_steps, and whether it ended in an error. Structural checks of the YAML cannot show that.

Supported: assign, call (subworkflows, and stubbed connectors), switch, steps, try/except (with `as`), raise, return, and
the expression language used in the file (strings, numbers, lists, maps, null/true/false, and/or/not, comparisons, +,
attribute and index access, and the functions default, map.get, list.concat, if, len, int, double, string, sys.now,
sys.get_env). Anything else (next, for, parallel, retry, an unknown function or call) raises NotImplementedError, so a test fails
loudly when the workflow starts to use something this interpreter does not model, instead of passing by accident.

It is not Google's engine. It follows the documented semantics for the constructs above; the real engine has not been run.
"""
import itertools
import re


class WorkflowError(Exception):
    """An error raised inside the workflow (a `raise:` step or a failed connector call). `value` is the error payload."""

    def __init__(self, value):
        super().__init__(str(value))
        self.value = value


class _Return(Exception):
    def __init__(self, value):
        super().__init__("return")
        self.value = value


class Dot(dict):
    """A map that also allows attribute access, like `response.rows[0].f[0].v` in the workflow."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def wrap(value):
    if isinstance(value, dict):
        return Dot({k: wrap(v) for k, v in value.items()})
    if isinstance(value, list):
        return [wrap(v) for v in value]
    return value


# ---------------------------------------------------------------- expressions

def _map_get(m, key):
    if not isinstance(m, dict):
        raise TypeError(f"map.get needs a map, got {type(m).__name__}")
    return m.get(key)


def _default(value, fallback):
    return fallback if value is None else value


def _string(value):
    return {None: "null", True: "true", False: "false"}.get(value, str(value)) if not isinstance(value, (list, dict)) else str(value)


def _int(value):
    return int(float(value)) if isinstance(value, str) else int(value)


def _list_concat(a, b):
    return list(a) + (list(b) if isinstance(b, list) else [b])


_clock = itertools.count(1000)

FUNCTIONS = {
    "map_get": _map_get, "default_": _default, "string_": _string, "int_": _int, "double_": float, "len": len,
    "if_": lambda c, a, b: a if c else b, "list_concat": _list_concat,
    "sys_now": lambda: float(next(_clock)), "sys_get_env": lambda name, default=None: default,
}

_CODE_RULES = [
    (r"\bnull\b", "None"), (r"\btrue\b", "True"), (r"\bfalse\b", "False"),
    (r"\bmap\.get\(", "map_get("), (r"\blist\.concat\(", "list_concat("), (r"\bsys\.now\(\)", "sys_now()"),
    (r"\bsys\.get_env\(", "sys_get_env("), (r"\bif\(", "if_("), (r"\bdefault\(", "default_("),
    (r"\bstring\(", "string_("), (r"\bint\(", "int_("), (r"\bdouble\(", "double_("),
]
_UNSUPPORTED = re.compile(r"\b(json|text|time|base64|http|events|uuid|math|hash|retry)\.")


def translate(expression):
    """Workflows expression -> Python. String literals are copied untouched; only the code between them is rewritten."""
    out, code, i, n = [], [], 0, len(expression)

    def flush():
        segment = "".join(code)
        code.clear()
        if _UNSUPPORTED.search(segment):
            raise NotImplementedError(f"expression uses a function this interpreter does not model: {expression[:80]}")
        for pattern, replacement in _CODE_RULES:
            segment = re.sub(pattern, replacement, segment)
        out.append(segment)

    while i < n:
        ch = expression[i]
        if ch == '"':
            flush()
            j = i + 1
            while j < n and expression[j] != '"':
                j += 2 if expression[j] == "\\" else 1
            out.append(expression[i:j + 1])
            i = j + 1
        else:
            code.append(ch)
            i += 1
    flush()
    return "".join(out)


def evaluate(value, scope):
    """Evaluate a YAML value: a whole `${...}` string is an expression; maps and lists are evaluated element by element."""
    if isinstance(value, str):
        m = re.fullmatch(r"\$\{(.*)\}", value, flags=re.S)
        if not m:
            return value
        return wrap(eval(translate(m.group(1)), {"__builtins__": {}, **FUNCTIONS}, scope))  # noqa: S307 - our own YAML
    if isinstance(value, dict):
        return {k: evaluate(v, scope) for k, v in value.items()}
    if isinstance(value, list):
        return [evaluate(v, scope) for v in value]
    return value


# ---------------------------------------------------------------- the interpreter

class Interpreter:
    """doc: the parsed workflow. connectors: {call name: function(args) -> result}. They take priority over subworkflows, so a
    test can replace a subworkflow (for example log_step) and must supply every other connector the run uses."""

    def __init__(self, doc, connectors):
        self.doc, self.connectors = doc, connectors

    def run_main_from(self, start_step, scope):
        """Run main from the step called `start_step` to the end with the given variables. Returns the value of
        `return`, or raises WorkflowError."""
        steps = self.doc["main"]["steps"]
        names = [next(iter(s)) for s in steps]
        scope = {k: wrap(v) for k, v in scope.items()}
        try:
            self.run_steps(steps[names.index(start_step):], scope)
        except _Return as r:
            return r.value
        return None

    def run_steps(self, steps, scope):
        for step in steps:
            ((name, body),) = step.items()
            self.run_step(name, body, scope)

    def run_step(self, name, body, scope):
        unsupported = {"next", "for", "parallel", "retry"} & set(body)
        if unsupported:
            raise NotImplementedError(f"step {name}: {sorted(unsupported)} is not modelled")
        if "assign" in body:
            for item in body["assign"]:
                ((variable, value),) = item.items()
                scope[variable] = wrap(evaluate(value, scope))
        if "call" in body:
            self.call(body, scope)
        if "switch" in body:
            for case in body["switch"]:
                condition = case["condition"]
                if condition if isinstance(condition, bool) else evaluate(condition, scope):
                    self.run_step(name, {k: v for k, v in case.items() if k != "condition"}, scope)
                    break
        if "try" in body:
            self.run_try(name, body, scope)
        if "steps" in body:
            self.run_steps(body["steps"], scope)
        if "raise" in body:
            raise WorkflowError(evaluate(body["raise"], scope))
        if "return" in body:
            raise _Return(evaluate(body["return"], scope))

    def run_try(self, name, body, scope):
        try:
            self.run_step(name + ".try", body["try"], scope)
        except WorkflowError as error:
            handler = body.get("except")
            if handler is None:
                raise
            scope[handler["as"]] = wrap(error.value)
            self.run_steps(handler["steps"], scope)

    def call(self, body, scope):
        name, args = body["call"], evaluate(body.get("args", {}), scope)
        if name in self.connectors:
            value = self.connectors[name](args)
        elif name in self.doc and name != "main":
            sub = self.doc[name]
            sub_scope = {p: wrap(args.get(p)) for p in sub.get("params", [])}
            try:
                self.run_steps(sub["steps"], sub_scope)
                value = None
            except _Return as r:
                value = r.value
        else:
            raise NotImplementedError(f"call {name}: not a subworkflow and no connector is supplied for it")
        if "result" in body:
            scope[body["result"]] = wrap(value)
