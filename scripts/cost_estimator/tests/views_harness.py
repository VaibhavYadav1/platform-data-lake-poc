"""Runs dashboard/views.sql against LOCAL records without creating anything in BigQuery.

Each reporting table is replaced by a CTE of typed literals built from the exporter's own rows, each view by a CTE holding its SELECT, and the final query reads
the view under test. Pure SELECT: read-only, no tables, no temp tables, no writes. Used by the live test (opt-in) and by hand to validate the SQL before the
dataset exists.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys

import dashboard_export as de

P, D = "gks-datalake-poc2-dev", "cost_estimator_reporting"


def _lit(col: de.Col, v) -> str:
    if col.mode == "REPEATED":
        return "[%s]" % ", ".join(_lit(de.Col(col.name, col.type, ""), x) for x in (v or []))
    if v is None:
        return "NULL"
    if col.type == "STRING":
        return json.dumps(v)                       # JSON string escaping is valid BigQuery string-literal escaping for these values
    if col.type == "BOOL":
        return "TRUE" if v else "FALSE"
    if col.type == "DATE":
        return "DATE '%s'" % v
    if col.type == "TIMESTAMP":
        return "TIMESTAMP '%s'" % v
    if col.type == "INT64":
        return str(int(v))
    return repr(float(v))


def cte(table: str, rows: list) -> str:
    cols = de.SCHEMAS[table]
    sig = ", ".join("%s %s" % (c.name, ("ARRAY<%s>" % c.type) if c.mode == "REPEATED" else c.type) for c in cols)
    body = ",\n".join("STRUCT(%s)" % ", ".join(_lit(c, r[c.name]) for c in cols) for r in rows)
    return "%s AS (SELECT * FROM UNNEST(ARRAY<STRUCT<%s>>[%s]))" % (table, sig, body) if rows else \
        "%s AS (SELECT * FROM UNNEST(ARRAY<STRUCT<%s>>[]))" % (table, sig)


def views() -> list:
    """[(view name, its SELECT)] in file order, with the fully qualified names replaced by bare CTE names."""
    sql = de.views_sql()
    out = []
    for m in re.finditer(r"CREATE OR REPLACE VIEW `%s\.%s\.(v_\w+)` AS\n(.*?);\s*(?=\n--|\Z)" % (re.escape(P), re.escape(D)), sql, flags=re.S):
        out.append((m.group(1), re.sub(r"`%s\.%s\.(\w+)`" % (re.escape(P), re.escape(D)), r"\1", m.group(2))))
    return out


def harness_sql(records: dict, final_select: str) -> str:
    parts = [cte(t, records.get(t, [])) for t in de.ALL_TABLES] + ["%s AS (%s)" % (name, body) for name, body in views()]
    return "WITH " + ",\n".join(parts) + "\n" + final_select


def run_select(sql: str, project: str = P, location: str = "us-central1") -> list:
    """Executes one SELECT through the bq CLI (read-only) and returns its rows."""
    p = subprocess.run(["bq", "query", "--project_id=" + project, "--location=" + location, "--use_legacy_sql=false", "--format=json", "--max_rows=1000"],
                       input=sql, capture_output=True, text=True, shell=(sys.platform == "win32"))
    if p.returncode != 0:
        raise RuntimeError((p.stdout + p.stderr)[:1500])
    return json.loads(p.stdout or "[]")
