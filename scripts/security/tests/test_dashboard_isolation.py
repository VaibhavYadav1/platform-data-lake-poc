"""Offline tests for dashboard_isolation.py: a fake BigQuery that applies (or forgets) the tenant row policy."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard_isolation as di  # noqa: E402

A, B = "sa-app-tenant-a@p.iam.gserviceaccount.com", "sa-app-tenant-b@p.iam.gserviceaccount.com"
OWN = {A: {"ACC00001"}, B: {"ACC00005"}}
ROWS = {  # tenant_id -> measure, the same for every dashboard table in this fake
    "ACC00001": 10, "ACC00005": 7, "ACC00031": 3, None: 4,
}


class FakeRLS:
    """identity None = all-rows caller; a tenant sees only its own tenants unless leaky."""

    def __init__(self, leaky_for=None, empty=False):
        self.leaky_for, self.empty, self.seq = leaky_for, empty, 0

    def next_job_id(self):
        self.seq += 1
        return f"j{self.seq}"

    def visible(self, identity):
        if self.empty:
            return {}
        if identity is None or identity == self.leaky_for:
            return dict(ROWS)
        return {t: n for t, n in ROWS.items() if t in OWN[identity]}

    def query(self, sql, identity=None, params=None, job_id=None):
        rows = self.visible(identity)
        if "@other" in sql:
            return [{"n": rows.get(params["other"][1], 0)}]
        return [{"tenant_id": t, "n": n} for t, n in rows.items()]


def test_isolated_tenants_pass_every_check():
    checks = di.verify(FakeRLS(), "p.ds", OWN)
    assert checks and all(c.passed for c in checks), [c.as_dict() for c in checks if not c.passed]


def test_a_leaking_policy_is_caught():
    failed = [c for c in di.verify(FakeRLS(leaky_for=A), "p.ds", OWN) if not c.passed]
    kinds = {c.check for c in failed}
    assert "only own tenants" in kinds  # A saw B, the vendor and NULL-tenant rows
    assert any(c.check.startswith("filter on other tenant") for c in failed)
    assert "no shared tenant" in kinds  # A and B both saw ACC00005


def test_no_data_proves_nothing():
    failed = {c.check for c in di.verify(FakeRLS(empty=True), "p.ds", OWN) if not c.passed}
    assert "has data" in failed


def test_main_exit_code_and_default_identities(capsys):
    assert di.main(["--dataset", "p.ds", "--tenant", f"{A}=ACC00001", "--tenant", f"{B}=ACC00005"], runner=FakeRLS()) == 0
    assert "ISOLATION PROVEN" in capsys.readouterr().out
    assert di.main(["--dataset", "p.ds", "--tenant", f"{A}=ACC00001", "--tenant", f"{B}=ACC00005"],
                   runner=FakeRLS(leaky_for=B)) == 1
