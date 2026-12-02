import pytest

pytest.importorskip("google.cloud.bigquery")          # the real writer needs the client library; the rest of the suite does not
from google.api_core import exceptions as gax  # noqa: E402
from google.cloud import bigquery  # noqa: E402

import dashboard_export as de  # noqa: E402


class FakeJob:
    def __init__(self, job_id):
        self.job_id, self.waited = job_id, 0

    def result(self):
        self.waited += 1


class FakeClient:
    """Records every call so a test can prove the writer only reads and appends."""

    def __init__(self, missing=(), load_errors=None):
        self.calls, self.jobs, self.missing, self.load_errors = [], {}, set(missing), list(load_errors or [])

    def get_dataset(self, ref):
        self.calls.append(("get_dataset", ref))
        if "dataset" in self.missing:
            raise gax.NotFound("no dataset")

    def get_table(self, ref):
        self.calls.append(("get_table", ref))
        if ref.rsplit(".", 1)[-1] in self.missing:
            raise gax.NotFound("no table")

    def load_table_from_json(self, rows, ref, job_config=None, job_id=None, location=None):
        self.calls.append(("load_table_from_json", ref, job_id, location, len(rows), job_config))
        if self.load_errors:
            raise self.load_errors.pop(0)
        if job_id in self.jobs:
            raise gax.Conflict("Already Exists: Job " + job_id)
        self.jobs[job_id] = FakeJob(job_id)
        return self.jobs[job_id]

    def get_job(self, job_id, location=None):
        self.calls.append(("get_job", job_id, location))
        return self.jobs[job_id]


class FakeRunner:
    def __init__(self, client, rows=None):
        self.client, self.bq, self.rows, self.queries = client, bigquery, rows or [], []

    def query(self, sql, params=None):
        self.queries.append((sql, params))
        return self.rows


def writer(client=None, rows=None, sleeps=None):
    client = client or FakeClient()
    return de.BigQueryWriter("proj", "ds", "us-central1", runner=FakeRunner(client, rows), sleep=(sleeps.append if sleeps is not None else (lambda s: None))), client


def test_a_load_is_an_atomic_append_with_the_schema_and_a_deterministic_job_id():
    w, c = writer()
    w.load_rows(de.T_FORECASTS, [{"run_id": "r"}], "x1-" + de.T_FORECASTS)
    name, ref, job_id, location, n, cfg = c.calls[0]
    assert (name, ref, job_id, location, n) == ("load_table_from_json", "proj.ds." + de.T_FORECASTS, "x1-" + de.T_FORECASTS, "us-central1", 1)
    assert cfg.write_disposition == bigquery.WriteDisposition.WRITE_APPEND and cfg.source_format == bigquery.SourceFormat.NEWLINE_DELIMITED_JSON
    assert [(f.name, f.field_type, f.mode) for f in cfg.schema] == [(col.name, col.type, col.mode) for col in de.SCHEMAS[de.T_FORECASTS]]
    assert c.jobs["x1-" + de.T_FORECASTS].waited == 1


def test_the_same_load_sent_again_waits_for_the_first_job_and_never_loads_twice():
    w, c = writer()
    w.load_rows(de.T_SCENARIOS, [{"run_id": "r"}], "x1-s")
    w.load_rows(de.T_SCENARIOS, [{"run_id": "r"}], "x1-s")                          # BigQuery answers Already Exists for a reused job id
    assert [k[0] for k in c.calls] == ["load_table_from_json", "load_table_from_json", "get_job"] and len(c.jobs) == 1 and c.jobs["x1-s"].waited == 2


def test_transient_errors_are_retried_with_the_same_job_id_and_backoff():
    sleeps = []
    w, c = writer(FakeClient(load_errors=[gax.ServiceUnavailable("503"), gax.InternalServerError("500")]), sleeps=sleeps)
    w.load_rows(de.T_USAGE_DAILY, [{"run_id": "r"}], "x1-u")
    assert [k[2] for k in c.calls if k[0] == "load_table_from_json"] == ["x1-u"] * 3 and sleeps == [1, 2] and "x1-u" in c.jobs


def test_permanent_errors_and_exhausted_retries_are_raised():
    w, c = writer(FakeClient(load_errors=[gax.Forbidden("no permission")]))
    with pytest.raises(gax.Forbidden):
        w.load_rows(de.T_USAGE_DAILY, [{"run_id": "r"}], "x1-u")
    assert len(c.calls) == 1                                                        # no retry for a permission error
    w, c = writer(FakeClient(load_errors=[gax.ServiceUnavailable("503")] * 4), sleeps=[])
    with pytest.raises(gax.ServiceUnavailable):
        w.load_rows(de.T_USAGE_DAILY, [{"run_id": "r"}], "x1-u")
    assert len(c.calls) == 4


def test_missing_checks_only_read():
    w, c = writer(FakeClient(missing={"dataset"}))
    assert w.missing_tables(de.ALL_TABLES)[0].startswith("dataset proj.ds") and len(w.missing_tables(de.ALL_TABLES)) == 8
    w, c = writer(FakeClient(missing={de.T_ACTUAL}))
    assert w.missing_tables(de.ALL_TABLES) == [de.T_ACTUAL]
    w, c = writer()
    assert w.missing_tables(de.ALL_TABLES) == []


def test_status_and_count_queries_are_parameterised_and_read_only():
    w, c = writer(rows=[{"export_id": "x1", "execution_timestamp": "t"}])
    assert w.published_run("run'; DROP TABLE x;--") == {"export_id": "x1", "execution_timestamp": "t"}
    sql, params = w._runner.queries[0]
    assert "@run_id" in sql and "DROP" not in sql and params == {"run_id": "run'; DROP TABLE x;--"} and "`proj.ds.%s`" % de.T_METADATA in sql
    w, c = writer(rows=[{"n": 5}])
    assert w.count_rows(de.T_FORECASTS, "r", "x") == 5 and w._runner.queries[0][1] == {"run_id": "r", "export_id": "x"} and sql.lstrip().upper().startswith("SELECT")
    w, c = writer(rows=[])
    assert w.published_run("r") is None


def test_the_writer_never_calls_anything_that_creates_changes_or_deletes():
    w, c = writer()
    w.missing_tables(de.ALL_TABLES)
    w.load_rows(de.T_USAGE_DAILY, [{"run_id": "r"}], "j")
    assert {k[0] for k in c.calls} <= {"get_dataset", "get_table", "load_table_from_json", "get_job"}
