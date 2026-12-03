"""H-b: only one CRM loader processes exports at a time.

Two layers are tested.

1. run() with an in-memory warehouse whose lock behaves like the real one (taking it is one atomic step). Several loaders are
   started as real threads, so they genuinely overlap: a second loader started while the first is loading must exit without
   loading anything, the lock must be released on every way out (success, a failed folder, an unexpected exception, SIGTERM),
   and a lock left behind by a process that died must not block anyone for ever.
2. The real Warehouse lock methods against a fake BigQuery client: which statement is sent, with which parameters, and what a
   changed-row count of 1 or 0, or a "could not serialize access" collision, means.

What these tests cannot prove is BigQuery's own guarantee that two MERGE statements on the lock row do not both change it.
That is BigQuery's documented serializable DML. It is listed as a gap in docs/poc2/POC-B-pending-changes.md, section L.

Run: python -m pytest loaders/crm/tests
"""
import json
import re
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from google.api_core.exceptions import BadRequest, Conflict, Forbidden, NotFound

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import crm_loader  # noqa: E402
import create_raw_crm  # noqa: E402
from crm_loader import HELD, LOADED, LOCK_TTL_SECONDS, State  # noqa: E402
from test_run import ARGS, FakeWarehouse, ts, use  # noqa: E402

UTC = timezone.utc


def now():
    return datetime.now(UTC)


class Env:
    folders = []


@pytest.fixture
def env(monkeypatch):
    e = Env()
    monkeypatch.setattr(crm_loader.storage, "Client", lambda **kw: object())
    monkeypatch.setattr(crm_loader, "discover", lambda gcs, b, p: {t: {} for t in e.folders})
    monkeypatch.setattr(crm_loader, "validate", lambda files, t: {n: b"" for n in crm_loader.FILE_TABLE})
    monkeypatch.setattr(crm_loader, "check_csv", lambda n, data, t: 5)
    monkeypatch.setattr(crm_loader, "read_account_pairs", lambda data: set())
    monkeypatch.setattr(crm_loader, "change_ratio", lambda prev, cur: None)
    return e


class SlowWarehouse(FakeWarehouse):
    """Loads take time and can be held open, so that loaders really overlap. `active` counts the loaders that hold the lock
    and have started to work; it must never be above 1."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.gate = threading.Event()
        self.gate.set()                     # open; a test closes it to freeze a loader in the middle of a load
        self.in_load = threading.Event()
        self._count = threading.Lock()
        self.active = 0
        self.max_active = 0

    def states(self):
        with self._count:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        return super().states()

    def release_lock(self, holder):
        ok = super().release_lock(holder)
        if ok:
            with self._count:
                self.active -= 1
        return ok

    def load_csv(self, uri, table):
        self.in_load.set()
        assert self.gate.wait(10), "the test never opened the gate"
        time.sleep(0.002)
        return super().load_csv(uri, table)


def events(text):
    out = []
    for line in text.splitlines():
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            out.append(parsed)
    return out


def run_loader(approve=None):
    return crm_loader.run(*ARGS, approve)


# ---------------------------------------------------------------- concurrent executions

def test_a_loader_started_while_another_is_loading_exits_without_loading(env, monkeypatch, capsys):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    wh.gate.clear()
    use(monkeypatch, wh)
    result = {}
    first = threading.Thread(target=lambda: result.update(first=run_loader()))
    first.start()
    assert wh.in_load.wait(5)                      # the first loader holds the lock and is in the middle of a load

    second_code = run_loader()
    second_out = capsys.readouterr().out

    assert second_code == 0                        # not a failure: the pipeline goes on with what is loaded
    assert wh.loads == []                          # the first loader is still blocked inside its first load; the second started none
    (busy,) = [e for e in events(second_out) if e["event"] == "crm_loader_busy"]
    assert busy["severity"] == "WARNING" and busy["holder"] == wh.lock_info()["holder"]
    assert "another loader holds the lock" in second_out
    assert len(wh.calls("renew")) == 1                   # only the first loader renewed ...
    assert wh.calls("release") == []                      # ... and nobody has released yet

    wh.gate.set()
    first.join(10)
    assert result["first"] == 0
    assert wh.loads == [ts(7)] * 3                 # the export was loaded once, by the first loader
    assert wh.landed == {ts(7): {"account.csv": 5, "store.csv": 5, "work_order.csv": 5}}
    assert [r for r in wh.log_rows] == [(ts(7), LOADED)]
    assert wh.lock_is_free()


def test_loaders_started_at_the_same_moment_never_overlap_and_load_each_export_once(env, monkeypatch, capsys):
    env.folders = [ts(7), ts(8)]
    wh = SlowWarehouse()
    use(monkeypatch, wh)
    n = 8
    barrier = threading.Barrier(n)
    codes = []

    def loader():
        barrier.wait(5)
        codes.append(run_loader())

    threads = [threading.Thread(target=loader) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)

    out = capsys.readouterr().out
    assert codes == [0] * n
    assert wh.max_active == 1                      # never two loaders working at once
    assert sorted(wh.loads) == [ts(7)] * 3 + [ts(8)] * 3     # each export loaded once, by whoever got there first
    assert sorted(r for r in wh.log_rows) == [(ts(7), LOADED), (ts(8), LOADED)]
    acquired = [c for c in wh.calls("acquire") if c[2]]
    busy = [e for e in events(out) if e["event"] == "crm_loader_busy"]
    assert len(acquired) + len(busy) == n          # every loader either worked or stepped aside, none did both
    assert len(acquired) >= 1 and wh.lock_is_free()


def test_the_lock_is_taken_before_anything_is_read_or_loaded(env, monkeypatch):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    order = []
    orig_states, orig_acquire = wh.states, wh.acquire_lock
    monkeypatch.setattr(wh, "acquire_lock", lambda *a: order.append("acquire") or orig_acquire(*a))
    monkeypatch.setattr(wh, "states", lambda: order.append("states") or orig_states())
    use(monkeypatch, wh)
    run_loader()
    assert order == ["acquire", "states"]


def test_each_run_asks_for_the_lock_under_its_own_name(env, monkeypatch):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    use(monkeypatch, wh)
    run_loader()
    run_loader()
    first, second = [c[1] for c in wh.calls("acquire")]
    assert first != second
    monkeypatch.setenv("CLOUD_RUN_EXECUTION", "poc-crm-loader-abc12")
    assert re.fullmatch(r"poc-crm-loader-abc12:[0-9a-f]{8}", crm_loader.new_holder())
    monkeypatch.delenv("CLOUD_RUN_EXECUTION")
    assert re.fullmatch(r"local:[0-9a-f]{8}", crm_loader.new_holder())


# ---------------------------------------------------------------- the lock is released however the run ends

def only_release_of(wh):
    (release,) = wh.calls("release")
    assert release[2] is True
    return release


def test_the_lock_is_released_after_a_successful_run(env, monkeypatch):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    use(monkeypatch, wh)
    assert run_loader() == 0
    only_release_of(wh)
    assert wh.lock_is_free()


def test_the_lock_is_released_when_a_folder_fails(env, monkeypatch):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    wh.fail_load_for = {ts(7)}
    use(monkeypatch, wh)
    assert run_loader() == 1
    only_release_of(wh)
    assert wh.lock_is_free()


def test_the_lock_is_released_when_a_run_that_held_an_export_ends(env, monkeypatch):
    env.folders = [ts(7)]
    wh = SlowWarehouse(states={ts(6): State(LOADED, False)}, accounts={ts(6): {("a", None)}})
    use(monkeypatch, wh)
    monkeypatch.setattr(crm_loader, "change_ratio", lambda prev, cur: 0.9)
    assert run_loader() == 0
    only_release_of(wh)
    assert wh.lock_is_free()


def test_the_lock_is_released_when_an_unexpected_exception_escapes(env, monkeypatch):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    use(monkeypatch, wh)
    monkeypatch.setattr(wh, "states", lambda: (_ for _ in ()).throw(RuntimeError("BigQuery is down")))
    with pytest.raises(RuntimeError, match="BigQuery is down"):
        run_loader()
    only_release_of(wh)
    assert wh.lock_is_free()


def test_the_lock_is_released_on_sigterm_and_the_interrupted_export_is_redone_cleanly(env, monkeypatch):
    """SIGTERM (a Cloud Run timeout or a cancel) becomes SystemExit, which is not an Exception: the loader's own failure
    handler does not catch it, and the lock is released by the finally block. The half-loaded export is cleaned up by the next
    run, which loads it exactly once."""
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    use(monkeypatch, wh)
    real_load = wh.load_csv
    calls = {"n": 0}

    def load(uri, table):
        calls["n"] += 1
        if calls["n"] == 2:                      # killed in the middle of the export, after the first file
            crm_loader.terminate(signal.SIGTERM, None)
        return real_load(uri, table)

    monkeypatch.setattr(wh, "load_csv", load)
    with pytest.raises(SystemExit) as stopped:
        run_loader()
    assert stopped.value.code == 128 + signal.SIGTERM
    only_release_of(wh)
    assert wh.lock_is_free()
    assert wh.landed == {ts(7): {"account.csv": 5}}      # half an export is in the tables ...
    assert wh.states() == {}                             # ... and it is not logged as loaded

    monkeypatch.setattr(wh, "load_csv", real_load)
    assert run_loader() == 0                             # ... so the next run removes it and loads it whole
    assert wh.landed == {ts(7): {"account.csv": 5, "store.csv": 5, "work_order.csv": 5}}
    assert wh.lock_is_free()


def test_main_installs_the_sigterm_handler(monkeypatch):
    previous = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(crm_loader, "run", lambda *a: 0)
    try:
        assert crm_loader.main(["--bucket", "b"]) == 0
        assert signal.getsignal(signal.SIGTERM) is crm_loader.terminate
    finally:
        signal.signal(signal.SIGTERM, previous)
    with pytest.raises(SystemExit) as stopped:
        crm_loader.terminate(signal.SIGTERM, None)
    assert stopped.value.code == 143


def test_a_failing_release_does_not_hide_the_result_and_the_lock_frees_itself_by_expiry(env, monkeypatch, capsys):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    wh.ensure_lock_table()
    offset = {"seconds": 0}
    wh.lock_clock = lambda: now() + timedelta(seconds=offset["seconds"])
    use(monkeypatch, wh)
    wh.release_error = RuntimeError("BigQuery is down")

    assert run_loader() == 0                                   # the run's own result is unchanged
    (warning,) = [e for e in events(capsys.readouterr().out) if e["event"] == "crm_loader_lock_release_failed"]
    assert warning["severity"] == "WARNING" and str(LOCK_TTL_SECONDS) in warning["note"]
    assert not wh.lock_is_free()                               # still held: nobody could release it

    wh.release_error = None
    env.folders = [ts(7), ts(8)]
    assert run_loader() == 0                                   # while it is held, the next loader steps aside
    assert wh.landed.get(ts(8)) is None
    assert "crm_loader_busy" in [e["event"] for e in events(capsys.readouterr().out)]

    offset["seconds"] = LOCK_TTL_SECONDS + 1                   # time passes: the lock expires without anyone releasing it
    assert wh.lock_is_free()
    assert run_loader() == 0
    assert set(wh.landed) == {ts(7), ts(8)}
    assert wh.lock_is_free()


# ---------------------------------------------------------------- stale locks

def test_a_lock_left_by_a_dead_loader_is_taken_over_once_it_has_expired(env, monkeypatch, capsys):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    wh.ensure_lock_table()
    wh.set_lock("poc-crm-loader-dead1:abcd1234", now() - timedelta(minutes=5))
    use(monkeypatch, wh)

    assert run_loader() == 0
    (stale,) = [e for e in events(capsys.readouterr().out) if e["event"] == "crm_loader_stale_lock_taken"]
    assert stale["severity"] == "WARNING" and stale["previous_holder"] == "poc-crm-loader-dead1:abcd1234"
    assert wh.landed == {ts(7): {"account.csv": 5, "store.csv": 5, "work_order.csv": 5}}
    assert wh.lock_is_free()


def test_a_lock_that_has_not_expired_is_respected(env, monkeypatch, capsys):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    wh.ensure_lock_table()
    expires = now() + timedelta(minutes=10)
    wh.set_lock("poc-crm-loader-live:11112222", expires)
    use(monkeypatch, wh)

    assert run_loader() == 0
    (busy,) = [e for e in events(capsys.readouterr().out) if e["event"] == "crm_loader_busy"]
    assert busy["holder"] == "poc-crm-loader-live:11112222"
    assert wh.loads == [] and wh.landed == {}
    assert wh.calls("renew") == [] and wh.calls("release") == []          # it did not touch the other loader's lock
    assert wh.lock_info()["holder"] == "poc-crm-loader-live:11112222" and wh.lock_info()["expires_at"] == expires


def test_a_released_lock_and_a_missing_lock_row_are_both_free(env, monkeypatch):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    use(monkeypatch, wh)
    assert wh.lock_info() is None                  # first ever run: no row yet
    assert run_loader() == 0 and wh.landed
    row = wh.lock_info()
    assert row["holder"] is None                   # released: the row stays, the holder is empty
    assert run_loader() == 0 and len(wh.calls("acquire")) == 2


# ---------------------------------------------------------------- losing the lock, and not being able to use it

def test_a_run_that_loses_its_lock_stops_before_the_next_export(env, monkeypatch, capsys):
    env.folders = [ts(7), ts(8)]
    wh = SlowWarehouse()
    use(monkeypatch, wh)
    real_renew, renewed = wh.renew_lock, {"n": 0}

    def renew(holder, ttl):
        renewed["n"] += 1
        return real_renew(holder, ttl) if renewed["n"] == 1 else False     # the lock is gone before the second export

    monkeypatch.setattr(wh, "renew_lock", renew)
    assert run_loader() == 1
    (lost,) = [e for e in events(capsys.readouterr().out) if e["event"] == "crm_loader_lock_lost"]
    assert lost["severity"] == "ERROR"
    assert set(wh.landed) == {ts(7)} and wh.log_rows == [(ts(7), LOADED)]    # the second export was not touched
    assert len(wh.calls("release")) == 1


def test_a_renewal_that_fails_counts_as_a_lost_lock(env, monkeypatch, capsys):
    env.folders = [ts(7)]
    wh = SlowWarehouse()
    wh.renew_error = RuntimeError("BigQuery is down")
    use(monkeypatch, wh)
    assert run_loader() == 1
    assert "crm_loader_lock_lost" in [e["event"] for e in events(capsys.readouterr().out)]
    assert wh.loads == [] and wh.lock_is_free()


def test_the_lock_is_renewed_before_each_export_that_gets_processed_and_not_for_skipped_ones(env, monkeypatch):
    env.folders = [ts(7), ts(8), ts(9)]
    wh = SlowWarehouse(states={ts(7): State(LOADED, False)})
    use(monkeypatch, wh)
    assert run_loader() == 0
    assert len(wh.calls("renew")) == 2             # ts(8) and ts(9); ts(7) was already loaded

    held = SlowWarehouse(states={ts(7): State(HELD, False)})
    use(monkeypatch, held)
    assert run_loader() == 0
    assert held.calls("renew") == []               # a HELD folder stops the run before any work


def test_when_the_lock_cannot_be_used_nothing_is_loaded(env, monkeypatch, capsys):
    """Without the lock exclusivity is not guaranteed, so the loader fails closed: exit 1, no load, no release."""
    env.folders = [ts(7)]
    for failure in ("lock_table_error", "acquire_error"):
        wh = SlowWarehouse()
        wh.ensure_lock_table()
        setattr(wh, failure, Forbidden("no permission on raw_crm.load_lock"))
        use(monkeypatch, wh)
        assert run_loader() == 1
        (event,) = [e for e in events(capsys.readouterr().out) if e["event"] == "crm_loader_lock_unavailable"]
        assert event["severity"] == "ERROR"
        assert wh.loads == [] and wh.landed == {} and wh.calls("release") == []


def test_approving_an_export_does_not_need_the_lock(env, monkeypatch):
    """--approve writes one log row for an export that is already HELD and loads nothing, so it works while a loader runs."""
    wh = SlowWarehouse(states={ts(7): State(HELD, False)})
    wh.ensure_lock_table()
    expires = now() + timedelta(minutes=10)
    wh.set_lock("poc-crm-loader-live:11112222", expires)
    use(monkeypatch, wh)

    assert run_loader(approve="export_ts=20261126T070000Z") == 0
    assert wh.states()[ts(7)].approved
    assert wh.lock_calls == []
    assert wh.lock_info()["holder"] == "poc-crm-loader-live:11112222"


# ---------------------------------------------------------------- the real Warehouse lock methods, against a fake BigQuery

class FakeJob:
    def __init__(self, changed=0, rows=(), error=None):
        self.num_dml_affected_rows, self._rows, self._error = changed, list(rows), error

    def result(self):
        if self._error:
            raise self._error
        return iter(self._rows)


class FakeBigQuery:
    """script: one item per query(): a number (rows changed), an Exception (raised when the result is read), or a list of
    rows to return."""

    def __init__(self, script=()):
        self.script, self.queries, self.created, self.table_exists = list(script), [], [], True

    def query(self, sql, job_config=None):
        params = {p.name: (p.type_, p.value) for p in (job_config.query_parameters if job_config else [])}
        self.queries.append((sql, params))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            return FakeJob(error=item)
        if isinstance(item, list):
            return FakeJob(rows=item)
        return FakeJob(changed=item)

    def get_table(self, name):
        if not self.table_exists:
            raise NotFound("no such table")
        return object()

    def create_table(self, table, exists_ok=False):
        self.created.append((table, exists_ok))


@pytest.fixture
def bq(monkeypatch):
    def make(script=()):
        fake = FakeBigQuery(script)
        monkeypatch.setattr(crm_loader.bigquery, "Client", lambda **kw: fake)
        monkeypatch.setattr(crm_loader.time, "sleep", lambda s: fake.queries.append(("sleep", s)))
        return crm_loader.Warehouse("p", "d", "l"), fake
    return make


def collision():
    return BadRequest("Could not serialize access to table p:d.load_lock due to concurrent update")


def test_acquire_is_one_merge_that_changes_a_row_only_for_the_winner(bq):
    wh, fake = bq([1])
    assert wh.acquire_lock("h1", 960) is True
    ((sql, params),) = fake.queries
    assert sql.lstrip().startswith("MERGE `p.d.load_lock`")
    assert "WHEN MATCHED AND (t.holder IS NULL OR t.expires_at <= CURRENT_TIMESTAMP()) THEN" in sql   # free or expired
    assert "WHEN NOT MATCHED THEN" in sql and "INSERT (lock_name, holder, acquired_at, expires_at)" in sql
    assert "INTERVAL @ttl SECOND" in sql
    assert params == {"name": ("STRING", "crm_loader"), "holder": ("STRING", "h1"), "ttl": ("INT64", 960)}

    loser, fake2 = bq([0])
    assert loser.acquire_lock("h2", 960) is False                  # the row is held by someone else: no row changed


def test_a_collision_between_two_loaders_is_retried_and_then_counts_as_not_obtained(bq):
    wh, fake = bq([collision(), collision(), 1])
    assert wh.acquire_lock("h1", 960) is True                      # the third attempt wins
    assert [q[0] for q in fake.queries if q[0] == "sleep"] == ["sleep", "sleep"]

    wh, fake = bq([collision(), collision(), collision()])
    assert wh.acquire_lock("h1", 960) is False                     # still colliding after the retries: stand aside
    assert len([q for q in fake.queries if q[0] != "sleep"]) == crm_loader.LOCK_RETRIES


def test_other_bigquery_errors_are_not_swallowed(bq):
    wh, _ = bq([Forbidden("access denied")])
    with pytest.raises(Forbidden):
        wh.acquire_lock("h1", 960)
    wh, _ = bq([Conflict("something else")])
    with pytest.raises(Conflict):
        wh.acquire_lock("h1", 960)


def test_renew_and_release_only_touch_the_row_of_the_holder(bq):
    wh, fake = bq([1, 1, 0, 0])
    assert wh.renew_lock("h1", 960) is True
    assert wh.release_lock("h1") is True
    assert wh.renew_lock("h1", 960) is False                       # taken over meanwhile: not ours any more
    assert wh.release_lock("h1") is False
    renew_sql, release_sql = fake.queries[0][0], fake.queries[1][0]
    assert "WHERE lock_name = @name AND holder = @holder AND expires_at > CURRENT_TIMESTAMP()" in renew_sql
    assert "SET holder = NULL, expires_at = CURRENT_TIMESTAMP()" in release_sql
    assert "WHERE lock_name = @name AND holder = @holder" in release_sql
    assert fake.queries[0][1]["holder"] == ("STRING", "h1")


def test_lock_info_returns_the_row_or_none(bq):
    row = type("R", (), {"holder": "h1", "acquired_at": 1, "expires_at": 2})()
    wh, _ = bq([[row]])
    assert wh.lock_info() == {"holder": "h1", "acquired_at": 1, "expires_at": 2}
    wh, _ = bq([[]])
    assert wh.lock_info() is None


def test_the_lock_table_is_created_only_when_it_is_missing(bq):
    wh, fake = bq()
    wh.ensure_lock_table()
    assert fake.created == []                                       # it exists: nothing to create
    fake.table_exists = False
    wh.ensure_lock_table()
    ((table, exists_ok),) = fake.created
    assert table.table_id == "load_lock" and exists_ok is True      # safe if two loaders create it at the same moment
    assert [f.name for f in table.schema] == ["lock_name", "holder", "acquired_at", "expires_at"]


def test_the_lock_table_definition_matches_what_the_statements_use():
    columns = {c.name: (c.type, c.mode) for c in create_raw_crm.TABLES["load_lock"].columns}
    assert columns == {"lock_name": ("STRING", "REQUIRED"), "holder": ("STRING", "NULLABLE"),
                       "acquired_at": ("TIMESTAMP", "NULLABLE"), "expires_at": ("TIMESTAMP", "NULLABLE")}
    source = Path(crm_loader.__file__).read_text(encoding="utf-8")
    statements = source[source.index("def acquire_lock"):source.index("def lock_info")]
    used = set(re.findall(r"\b(lock_name|holder|acquired_at|expires_at)\b", statements))
    assert used <= set(columns)
    assert crm_loader.LOCK_NAME == "crm_loader"
