"""D10 / AT-24 (dashboard part): run the dashboard's own queries as each tenant identity and prove isolation.

A Looker Studio data source runs these queries as the identity in its credentials (with Viewer's credentials, the
viewer's own account), so the row policies filter them by SESSION_USER(). Running them here as each tenant identity
proves what that tenant's dashboard will show, before (and independently of) the Looker report. Looker Studio's
service-account credentials need a Google Workspace / Cloud Identity organization: not available in this project.
Checks:

  1. a tenant sees only its own tenant ids: no other tenant, no NULL-tenant rows;
  2. a tenant sees all of its own rows: its totals equal the internal (all-rows) totals for its tenants;
  3. a tenant has at least some rows, or the test proves nothing;
  4. a tenant filtering on another tenant's id gets 0 rows;
  5. two tenants never see the same tenant id.

Usage (the caller needs token creator on the tenant accounts and must be an all-rows principal):
    python scripts/security/dashboard_isolation.py                       # wh_<env>, tenant app identities
    python scripts/security/dashboard_isolation.py --dataset my_ds --tenant sa-app-tenant-a=ACC00001 ...
Exit code 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass

from security_lib import Config, BigQueryRunner, new_run_id, run

# The dashboard's questions: each returns tenant_id and one measure, grouped by tenant.
DASHBOARD_QUERIES = {
    "store_status": "SELECT tenant_id, COUNT(*) AS n FROM `{ds}.mv_store_health` GROUP BY tenant_id",
    "alert_trend": "SELECT tenant_id, SUM(incident_count) AS n FROM `{ds}.mv_alert_trend_weekly` GROUP BY tenant_id",
    "current_issues": "SELECT tenant_id, COUNT(*) AS n FROM `{ds}.mv_current_issues` GROUP BY tenant_id",
}
OTHER_TENANT_SQL = "SELECT COUNT(*) AS n FROM `{ds}.mv_store_health` WHERE tenant_id = @other"


@dataclass
class Check:
    identity: str
    query: str
    check: str
    expected: str
    actual: str
    passed: bool

    def as_dict(self) -> dict:
        return self.__dict__


def judge(identity: str, query: str, own: set, seen: dict, internal: dict) -> list[Check]:
    """seen/internal: {tenant_id: measure} for this query, as the tenant and as an all-rows principal."""
    foreign = sorted(str(t) for t in seen if t not in own)
    own_seen = sum(v or 0 for t, v in seen.items() if t in own)
    own_expected = sum(v or 0 for t, v in internal.items() if t in own)
    return [
        Check(identity, query, "only own tenants", f"subset of {sorted(own)}", f"foreign={foreign}", not foreign),
        Check(identity, query, "all own rows", str(own_expected), str(own_seen), own_seen == own_expected),
        Check(identity, query, "has data", "> 0", str(own_seen), own_seen > 0),
    ]


def disjoint(results: dict) -> list[Check]:
    """results: {identity: set of tenant ids seen}. No tenant id may be visible to two identities."""
    out, ids = [], sorted(results)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            both = sorted(str(t) for t in results[a] & results[b])
            out.append(Check(f"{a} vs {b}", "all", "no shared tenant", "[]", str(both), not both))
    return out


def verify(runner, dataset: str, tenants: dict) -> list[Check]:
    """tenants: {identity email: {own tenant ids}}."""
    checks, seen_by = [], {i: set() for i in tenants}
    for name, sql in DASHBOARD_QUERIES.items():
        sql = sql.format(ds=dataset)
        ref = run(runner, sql)  # internal reference, as the caller (an all-rows principal)
        if ref.kind != "ok":
            checks.append(Check("internal", name, "reference query", "ok", ref.kind, False))
            continue
        internal = {r["tenant_id"]: r["n"] for r in ref.rows}
        for identity, own in tenants.items():
            o = run(runner, sql, identity=identity)
            if o.kind != "ok":
                checks.append(Check(identity, name, "query runs", "ok", f"{o.kind} {o.reason}", False))
                continue
            seen = {r["tenant_id"]: r["n"] for r in o.rows}
            seen_by[identity] |= set(seen)
            checks += judge(identity, name, own, seen, internal)
    for identity, own in tenants.items():
        for other in sorted({t for o in tenants.values() for t in o} - own):
            o = run(runner, OTHER_TENANT_SQL.format(ds=dataset), identity=identity, params={"other": ("STRING", other)})
            n = o.rows[0]["n"] if o.kind == "ok" else None
            checks.append(Check(identity, "store_status", f"filter on other tenant {other}", "0",
                                str(n) if o.kind == "ok" else o.kind, o.kind == "ok" and n == 0))
    return checks + disjoint(seen_by)


def parse_tenants(values: list[str], cfg: Config) -> dict:
    if not values:
        return {cfg.sa("sa-app-tenant-a"): {cfg.tenants["A"]}, cfg.sa("sa-app-tenant-b"): {cfg.tenants["B"]}}
    out: dict = {}
    for v in values:  # name=TENANT[,TENANT]
        name, ids = v.split("=", 1)
        out[name if "@" in name else cfg.sa(name)] = set(ids.split(","))
    return out


def main(argv=None, runner=None) -> int:
    cfg = Config.from_env()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dataset", default=f"{cfg.project}.{cfg.ds('wh')}", help="project.dataset with the dashboard tables")
    ap.add_argument("--tenant", action="append", default=[], help="identity=TENANT_ID[,TENANT_ID] (repeatable)")
    args = ap.parse_args(argv)
    dataset = args.dataset if "." in args.dataset else f"{cfg.project}.{args.dataset}"
    tenants = parse_tenants(args.tenant, cfg)
    runner = runner or BigQueryRunner(cfg, new_run_id())
    checks = verify(runner, dataset, tenants)
    for c in checks:
        print(json.dumps(c.as_dict()), flush=True)
    failed = [c for c in checks if not c.passed]
    print(f"RESULT: {len(checks) - len(failed)}/{len(checks)} checks passed" + (" - ISOLATION PROVEN" if not failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
