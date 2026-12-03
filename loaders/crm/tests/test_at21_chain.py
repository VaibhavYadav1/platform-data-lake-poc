"""AT-21 as an automated test: the whole change-size guard (DQ42) flow, from export files to load_log.

Only the two cloud services are replaced by in-memory fakes. Everything between them is the real loader code: the
folder discovery, the manifest and MD5 checks, the CSV checks, the change ratio computed from the real account.csv
files, the guard, the HELD stop, the approval and the load. The exports are real CSV files with real manifests written
last, with 100 accounts so that "n changed accounts" is exactly n percent.

Sequence (each export changes n accounts against the export before it):

    baseline          first export      -> LOADED, no ratio
    0 %               ratio 0.00        -> LOADED
    49 %              ratio 0.49        -> LOADED
    50 %              ratio 0.50        -> LOADED  (the guard holds only ABOVE 50 %)
    51 %              ratio 0.51        -> HELD    nothing loaded, one ERROR event, later exports wait
    60 %              ratio 0.60        -> waits behind the 51 % export
    approve 51 %      releases it, loads nothing by itself
    run               51 % LOADED (approved), then the 60 % export is measured against it -> HELD
    approve 60 %, run                   -> LOADED
    run again                           -> nothing loaded twice

Run: python -m pytest loaders/crm/tests
"""
import base64
import hashlib
import io
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import crm_loader  # noqa: E402
from crm_loader import FILE_TABLE, HELD, LOADED, State, TABLES, TS_FORMAT  # noqa: E402
from fake_lock import FakeLockMixin  # noqa: E402

BUCKET, PREFIX = "b", "crm"
N_ACCOUNTS = 100
BASE = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)


def export_time(hour):
    return BASE + timedelta(hours=hour)


def stamp(hour):
    return export_time(hour).strftime(TS_FORMAT)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- export files (real CSV, real manifest)

def csv_text(table, rows):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([c.name for c in TABLES[table].columns])
    writer.writerows(rows)
    return out.getvalue()


class Exports:
    """The CRM as it changes hour by hour. Each export is a full snapshot: account i has the updated_at of the last
    export that changed it."""

    def __init__(self):
        self.updated_at = {f"ACC{i:05d}": datetime(2026, 11, 1, tzinfo=timezone.utc) for i in range(1, N_ACCOUNTS + 1)}

    def files(self, hour, changed):
        t = export_time(hour)
        ids = sorted(self.updated_at)
        for account_id in ids[:changed]:
            self.updated_at[account_id] = t
        accounts = [[a, f"Company {a}", "100000001", "Active", "", f"Contact {a}", f"{a.lower()}@example.test",
                     iso(self.updated_at[a]), iso(t)] for a in ids]
        stores = [[f"CST{i:05d}", ids[i - 1], f"S{100 + i}", "Active", iso(t), iso(t)] for i in range(1, 11)]
        orders = [[f"WO{i:06d}", ids[i - 1], f"CST{i:05d}", f"D{i:04d}", "REPAIR", "OPEN", iso(t), "", iso(t), iso(t)]
                  for i in range(1, 6)]
        return {
            "account.csv": csv_text("account_landing", accounts),
            "store.csv": csv_text("store_landing", stores),
            "work_order.csv": csv_text("work_order_landing", orders),
        }


class FakeBlob:
    def __init__(self, name, data):
        self.name, self.data = name, data
        self.size = len(data)
        self.md5_hash = base64.b64encode(hashlib.md5(data).digest()).decode()

    def download_as_bytes(self):
        return self.data


class FakeBucket:
    """The CRM bucket. publish() writes the three CSVs first and the manifest last, like the simulator."""

    def __init__(self):
        self.objects = {}

    def publish(self, hour, files, with_manifest=True):
        folder = f"{PREFIX}/export_ts={stamp(hour)}/"
        for name, text in files.items():
            self.objects[folder + name] = FakeBlob(folder + name, text.encode("utf-8"))
        if with_manifest:
            listed = [{"name": n, "size": self.objects[folder + n].size,
                       "md5": hashlib.md5(self.objects[folder + n].data).hexdigest()} for n in files]
            manifest = json.dumps({"export_ts": stamp(hour), "files": listed}).encode("utf-8")
            self.objects[folder + "manifest.json"] = FakeBlob(folder + "manifest.json", manifest)

    # the one google.cloud.storage.Client call the loader makes
    def list_blobs(self, bucket, prefix=""):
        assert bucket == BUCKET
        return [b for name, b in sorted(self.objects.items()) if name.startswith(prefix)]


class FakeWarehouse(FakeLockMixin):
    """raw_crm in memory. load_csv reads the file from the fake bucket, so the loaded row counts and the account
    pairs the guard compares against are the real ones."""

    def __init__(self, bucket):
        self.bucket = bucket
        self.log_rows = []          # dicts, oldest first
        self.landed = {}            # export_ts -> {file: rows}
        self.pairs = {}             # export_ts -> account pairs of the loaded account.csv
        self.loads = []             # (export_ts, file) for every load job

    def states(self):
        newest = {}
        for row in self.log_rows:
            newest[row["ts"]] = State(row["status"], row["approved"])
        return newest

    def last_loaded_accounts(self, states):
        loaded = [t for t, s in states.items() if s.status == LOADED]
        return self.pairs.get(max(loaded), set()) if loaded else set()

    def delete_export(self, t):
        self.landed.pop(t, None)
        self.pairs.pop(t, None)

    def load_csv(self, uri, table):
        folder, fname = uri.rsplit("/", 2)[-2:]
        t = datetime.strptime(folder.split("=")[1], TS_FORMAT).replace(tzinfo=timezone.utc)
        data = self.bucket.objects[f"{PREFIX}/{folder}/{fname}"].data
        rows = len(data.decode("utf-8").splitlines()) - 1
        self.loads.append((t, fname))
        self.landed.setdefault(t, {})[fname] = rows
        if fname == "account.csv":
            self.pairs[t] = crm_loader.read_account_pairs(data)
        return rows

    def count_export(self, t):
        return dict(self.landed.get(t, {}))

    def log(self, t, folder, status, *, file_count=None, rows=None, ratio=None, approved=False, error=None):
        self.log_rows.append({"ts": t, "status": status, "approved": approved, "ratio": ratio, "rows": rows, "error": error})


class Harness:
    def __init__(self, monkeypatch, capsys):
        self.bucket = FakeBucket()
        self.wh = FakeWarehouse(self.bucket)
        self.exports = Exports()
        self.capsys = capsys
        monkeypatch.setattr(crm_loader.storage, "Client", lambda **kw: self.bucket)
        monkeypatch.setattr(crm_loader, "Warehouse", lambda *a: self.wh)

    def publish(self, hour, changed, with_manifest=True):
        self.bucket.publish(hour, self.exports.files(hour, changed), with_manifest)

    def run(self, approve=None):
        code = crm_loader.run(BUCKET, PREFIX, "p", "d", "l", approve)
        out = self.capsys.readouterr().out
        events = []
        for line in out.splitlines():
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
        return code, out, events

    def landed_hours(self):
        return sorted(t.hour - BASE.hour for t in self.wh.landed)

    def last_log(self, hour):
        return [r for r in self.wh.log_rows if r["ts"] == export_time(hour)][-1]


@pytest.fixture
def h(monkeypatch, capsys):
    return Harness(monkeypatch, capsys)


# ---------------------------------------------------------------- the flow

def test_the_change_size_guard_from_export_files_to_load_log(h):
    # ---- 0 %, 49 % and exactly 50 % are loaded; the first export has no ratio
    h.publish(0, 0)
    h.publish(1, 0)
    h.publish(2, 49)
    h.publish(3, 50)
    code, out, events = h.run()
    assert code == 0 and events == []
    assert h.landed_hours() == [0, 1, 2, 3]
    ratios = [h.last_log(i)["ratio"] for i in range(4)]
    assert ratios == [None, 0.0, 0.49, 0.5]
    assert all(h.last_log(i)["status"] == LOADED for i in range(4))

    # ---- 51 %: held, nothing loaded, exactly one ERROR event, the log says why
    h.publish(4, 51)
    code, out, events = h.run()
    assert code == 0                                              # exit 0: the pipeline goes on with what is loaded
    assert h.landed_hours() == [0, 1, 2, 3]                       # no rows of the held export in any landing table
    assert not any(t == export_time(4) for t, _ in h.wh.loads)    # not even a load job was started for it
    assert events == [{"severity": "ERROR", "event": "crm_guard_tripped", "export_ts": stamp(4), "change_ratio": 0.51}]
    held = h.last_log(4)
    assert held["status"] == HELD and held["approved"] is False and held["ratio"] == 0.51
    assert f"--approve export_ts={stamp(4)}" in held["error"]

    # ---- still held: a re-run neither loads nor raises the event again
    code, out, events = h.run()
    assert code == 0 and events == [] and h.landed_hours() == [0, 1, 2, 3]
    assert "later exports wait behind it" in out

    # ---- 60 % arrives behind the held export: it waits, it is not even looked at
    h.publish(5, 60)
    code, out, events = h.run()
    assert events == [] and h.landed_hours() == [0, 1, 2, 3]
    assert [r for r in h.wh.log_rows if r["ts"] == export_time(5)] == []

    # ---- approval releases the held export but loads nothing by itself
    code, out, events = h.run(approve=f"export_ts={stamp(4)}")
    assert code == 0 and "approved" in out
    assert h.landed_hours() == [0, 1, 2, 3]
    assert h.wh.states()[export_time(4)] == State(HELD, True)

    # ---- the next run loads it (approved, so no event), then measures the 60 % export against it: held
    code, out, events = h.run()
    assert code == 0
    assert h.landed_hours() == [0, 1, 2, 3, 4]
    assert h.last_log(4)["status"] == LOADED and h.last_log(4)["approved"] is True and h.last_log(4)["ratio"] == 0.51
    assert events == [{"severity": "ERROR", "event": "crm_guard_tripped", "export_ts": stamp(5), "change_ratio": 0.6}]
    assert h.last_log(5)["status"] == HELD and h.last_log(5)["ratio"] == 0.6

    # ---- approve the 60 % export and load it
    assert h.run(approve=f"export_ts={stamp(5)}")[0] == 0
    code, out, events = h.run()
    assert code == 0 and events == []
    assert h.landed_hours() == [0, 1, 2, 3, 4, 5]
    assert h.last_log(5)["status"] == LOADED and h.last_log(5)["approved"] is True

    # ---- nothing is loaded twice, now or on a further run
    before = list(h.wh.loads)
    assert h.run()[0] == 0
    assert h.wh.loads == before
    assert len(before) == 6 * len(FILE_TABLE)
    assert all(sum(1 for t, f in before if t == export_time(i) and f == "account.csv") == 1 for i in range(6))
    # every landed export holds all its rows: 100 accounts, 10 stores, 5 work orders
    assert all(v == {"account.csv": 100, "store.csv": 10, "work_order.csv": 5} for v in h.wh.landed.values())


def test_the_guard_compares_with_the_last_loaded_export_not_the_held_one(h):
    """After a held export is approved and loaded it becomes the baseline. The next export changes 5 accounts against
    it (ratio 0.05, loaded). Measured against the older export that came before the held one, the same file would show
    0.51 and be held, so the right answer proves the baseline moved."""
    h.publish(0, 0)
    h.publish(1, 51)
    h.run()
    assert h.landed_hours() == [0]                                 # 51 % held
    h.run(approve=f"export_ts={stamp(1)}")
    h.run()
    assert h.landed_hours() == [0, 1]
    h.publish(2, 5)                                                # 5 accounts differ from the export that was just loaded
    code, out, events = h.run()
    assert events == [] and h.last_log(2)["ratio"] == 0.05 and h.last_log(2)["status"] == LOADED


def test_an_export_without_its_manifest_is_not_loaded_yet(h):
    h.publish(0, 0)
    h.publish(1, 0, with_manifest=False)         # the writer is still busy: the manifest comes last
    code, out, events = h.run()
    assert code == 0 and h.landed_hours() == [0]
    assert [r for r in h.wh.log_rows if r["ts"] == export_time(1)] == []
    h.bucket.publish(1, h.exports.files(1, 0), with_manifest=True)   # now it is complete
    h.run()
    assert h.landed_hours() == [0, 1]


def test_an_export_after_a_held_one_in_the_same_run_is_not_looked_at(h):
    """A catch-up run finds the 51 % and the 60 % export together (after a pause, for example). The first is held and
    the run stops there: the second is neither measured, nor logged, nor loaded, and no second event is raised."""
    h.publish(0, 0)
    h.publish(1, 51)
    h.publish(2, 60)
    code, out, events = h.run()
    assert code == 0
    assert h.landed_hours() == [0]
    assert events == [{"severity": "ERROR", "event": "crm_guard_tripped", "export_ts": stamp(1), "change_ratio": 0.51}]
    assert [r["status"] for r in h.wh.log_rows if r["ts"] == export_time(1)] == [HELD]
    assert [r for r in h.wh.log_rows if r["ts"] == export_time(2)] == []
