# Security Report

**Owner:** Dev 2  
**Tasks:** D5-D8

POC D evidence: tenant isolation (AT-24), access removal (AT-25), read-only access with audit evidence (AT-27) and
no personal data in the warehouse (AT-28). Design: `poc-d-security-design.md`. Identities and grants:
`access-matrix.md`. Personal data: `pii-inventory.md`.

**Status (2 Dec 2026):** tenant isolation and read-only access are proven on live `dev` data. Access removal,
the Looker Studio screenshots on `wh_dev` and the personal-data tags still have to run; section 7 lists what each
one waits for.

| Step | Tool | State |
|---|---|---|
| D1 spikes | `scripts/spikes/poc_d/` → `spikes.md` | Done (`spikes.md`) |
| D2 identities, IAM, audit sink | `terraform/shared/security.tf`, `terraform/env/security.tf` | Applied; three grants missing (section 7, items 1-3) |
| D3 test grants and mapping | `g2.store_access` → `sec_dev.map_tenant_access` | Live since 1 Dec 2026 (PR #13) |
| D4 policies | `orchestration/publish/policies/` (applied by `publish.py`) | Live on every tenant-scoped `wh_dev` table |
| D5 suite | `scripts/security/test_access.py` | Run 2 Dec: 24 passed, 2 failed (setup), 1 skipped |
| D6 access removal | `scripts/security/access_removal.py` | Not run (section 3) |
| D7 test app | `apps/tenant_reader` | Run 2 Dec: all checks pass |
| D8 evidence | `scripts/security/evidence.sql` | Run 2 Dec: every refusal linked |
| D9 tags | `terraform/modules/policy_tags`, `scripts/security/tag_raw_columns.py` | Taxonomy only; no column tagged yet (section 5) |
| D10 Looker Studio | checklist in 2.3 | Proven on a copy 1 Dec; `wh_dev` screenshots pending |

## 1. Access matrix (as applied)

The identities, dataset grants and rules are those of `access-matrix.md` sections 1-6, applied by Terraform
(`terraform/shared`, `terraform/env`). Changes caused by the spikes and by this run:

| Change | Why |
|---|---|
| Tenant readers have viewer on `sec_dev`, and `map_tenant_access` holds `SHA-256(lower(email))`, not emails | Spike 1: the tenant policy reads the mapping as the reader, and neither a row policy on the mapping nor a view in its place is allowed |
| The two Looker Studio test accounts are in `tenant_principals` and `human_readers` | D10 on `wh_dev`. Remove after the screenshots (section 7, item 6) |
| The security-suite runner may impersonate `sa-test-app` (local change, not applied) | D5 case 4 checks, as `sa-test-app`, that it reaches the two app identities |
| `writers_exist = true`, `writer_envs = ["dev"]`, `crm_landing_dataset = "raw_crm"` in `terraform/shared/terraform.tfvars` (local change, not applied) | The dbt writer must read tagged columns in full before D9 tags anything; `sa-pii-probe` needs read on `raw_crm` for case 5 |

## 2. Tenant isolation (AT-24)

Data on 2 Dec 2026: tenant A = `ACC00001` (16 stores, with child accounts `ACC00002`-`ACC00004` folded in),
tenant B = `ACC00005` (8 stores), vendor `ACC00031` (6 stores, never a tenant), probe store `S999` (no tenant).

### 2.1 Command line (D5 cases 1 and 6)

Suite run `20261202T064254_de18a8`, results in `ops_dev.security_test_result`. Case 1 compares each identity's
count with the internal (all-rows) count for its own tenants, on all 13 published tenant tables; case 6 checks that
vendor, NULL-tenant and probe-store rows are invisible.

| Identity | Table | Own rows | Internal count | Other tenants' rows | Pass |
|---|---|---|---|---|---|
| `sa-tenant-a-user` | `mv_store_health` | 16 | 16 | 0 | yes |
| `sa-tenant-a-user` | `mv_current_issues` | 41 | 41 | 0 | yes |
| `sa-tenant-a-user` | `fct_alert` | 17 | 17 | 0 | yes |
| `sa-app-tenant-a` | `mv_store_health` | 16 | 16 | 0 | yes |
| `sa-tenant-b-user` | `mv_store_health` | 8 | 8 | 0 | yes |
| `sa-tenant-b-user` | `mv_current_issues` | 18 | 18 | 0 | yes |
| `sa-tenant-b-user` | `fct_alert` | 7 | 7 | 0 | yes |
| `sa-app-tenant-b` | `mv_store_health` | 8 | 8 | 0 | yes |
| all four identities | all 13 tables (case 1) | | | 0 | 52 of 52 |
| all four identities | vendor, NULL-tenant, `S999` rows (case 6) | 0 | | | 52 of 52 |

Finding: `fct_alert` and `fct_alert_history` carry a tenant only on rows built after the CRM fix of 1 Dec
(43 of 1,774 and 44 of 5,280). The facts are incremental, so older rows get their tenant at the next full rebuild
plus `publish.py --all` (the daily full load, blocked by DQ39). This fails closed: a tenant sees fewer rows,
never another tenant's. The dashboard tables (`mv_*`) take the tenant from `dim_store` and are complete.

### 2.2 Test application (D7)

Run on 2 Dec 2026 from `apps/` as the security-suite runner (token creator on the two app identities, like
`sa-test-app`; running as `sa-test-app` itself waits for section 7, item 1).

| Run | Expected | Result |
|---|---|---|
| `--tenant A --query tenant_summary` | tenant A only | `ACC00001`, 16 stores; job `56f5905b-4911-476d-86e6-98e1c84c5895` |
| `--tenant B --query tenant_summary` | tenant B only | `ACC00005`, 8 stores; job `0079ffe9-9264-45ff-ac54-668f07095a3c` |
| `--tenant A --query store_health --filter-tenant ACC00005` | 0 rows | 0 rows; job `fbbce356-2e23-44ad-a2df-080a6e389327` |
| `--tenant B --query store_health --filter-tenant ACC00001` | 0 rows | 0 rows; job `2ee595c2-b1fb-4267-a49f-5ee4b66f633e` |
| `--impersonate-writer` | refused | refused: `iam.serviceAccounts.getAccessToken` denied |

### 2.3 Looker Studio (D10)

Data credentials must be **Viewer's**: Looker Studio service-account credentials need a Google Workspace or Cloud
Identity organization, which this project does not have.

1. The two Looker test accounts are in `tenant_principals`, `human_readers` and `g2.store_access`
   (A → `ACC00001`, B → `ACC00005`); published 1 Dec 2026.
2. Set the report's four data sources to **Viewer's credentials**; share the report with both accounts.
3. Open the report as user A, user B and the internal analyst. Take a screenshot of each.
4. Pass: A and B see different stores, none of the other's; the analyst sees all.
5. Remove both users again (section 7, item 6).

| Viewer | Stores seen | Screenshot | Pass |
|---|---|---|---|
| Internal analyst, `wh_dev` | 41 | _pending_ | |
| Looker user A, `wh_dev` | expected 16 (`ACC00001`) | _pending_ | |
| Looker user B, `wh_dev` | expected 8 (`ACC00005`) | _pending_ | |
| Same three, on the temporary copy `dash_iso_test` (1 Dec 2026, deleted after) | 41 / 16 / 8 | checked live | yes |

## 3. Access removal (AT-25, D6)

Not run yet. It needs the micro-batch running (the schedulers are paused) and a G2 connection for
`simulator revoke` / `grant`, or the same two statements in Cloud SQL Studio.

Fixed before the run: the script revoked `sa-tenant-a-user → ACC00001` by default, but that identity also holds
`ACC00002`, a child of `ACC00001`, so it would keep every tenant A row and the test would fail. The default is now
`sa-app-tenant-a`, whose only grant is `ACC00001` (baseline: 17 `fct_alert` rows, 16 stores).

| Step | Time | Tenant A rows (`sa-app-tenant-a`, `fct_alert`) |
|---|---|---|
| before revoke | 2 Dec 2026 06:43 UTC | 17 |
| revoke | | |
| rows reach 0 | | |
| grant | | |
| rows back | | |

Pass: 0 rows within 20 minutes; rows back after `grant`.

## 4. Read-only access (AT-27, D5 cases 2–4, D8)

Suite run `20261202T064254_de18a8`, linked with `evidence.sql` (window 06:40-07:00 UTC). Every refusal was a real
`403 accessDenied` or IAM `PERMISSION_DENIED`, not an error.

| Identity | Attempt | Denied | Job id | Audit log entry |
|---|---|---|---|---|
| 5 readers (`sa-tenant-a-user`, `-b-user`, `sa-app-tenant-a`, `-b`, `sa-pii-probe`) | `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `CREATE TABLE`, `ALTER TABLE`, `DROP TABLE` on `wh_dev` (case 2) | 35 of 35 | each in `JOBS_BY_PROJECT` with `accessDenied` | `cloudaudit_googleapis_com_data_access`, status 7 |
| same 5 | `SELECT` from `raw_g2`, `raw_crm`, `raw_lpos`, `stg`, `prep`, `build`, `dq`, `ops`, `keys` (case 3) | 45 of 45 | each in `JOBS_BY_PROJECT` with `accessDenied` | same |
| same 5 | impersonate `sa-dwh-writer-dev` (case 4) | 6 of 6 | none (refused before a job) | `iamcredentials.googleapis.com` `GenerateAccessToken`, status 7 |

Audit query (a) found 173 refused calls in the window: 32-34 BigQuery refusals per reader identity, plus the
refused token requests. `evidence.sql` was fixed for this run: the sink exports the payload as
`protopayload_auditlog` (not `protoPayload`), and the two audit tables' payload structs differ, so the union
selects the fields first.

Not yet passing (setup, not isolation):

| Case | Result | Cause | Fix |
|---|---|---|---|
| 4, positive control: `sa-test-app` reaches `sa-app-tenant-a` / `-b` | failed | the runner holds no token creator on `sa-test-app`, so the chain can't start | runner may impersonate `sa-test-app` (section 7, item 1) |
| 7, no mixed versions during a publish | skipped | needs a publish running (`RUN_PUBLISH_CONSISTENCY=1`) | run during a micro-batch |

## 5. Personal data (AT-28)

| Check | Result |
|---|---|
| DQ41 column deny list on every build | pass: 76 of 76 builds from 30 Nov to 2 Dec 2026 (`ops_dev.dq_result`, test `dq41_no_personal_data_columns`) |
| DQ41 email-value scan (daily full load) | not run: the full load stops at DQ39 first (fix on branch `fix/full-load-dq39`) |
| D5 case 5: `sa-pii-probe` reads `raw_crm.account_landing.primary_contact_email` | failed at the precondition: `sa-pii-probe` can't read `raw_crm` at all, so the tag isn't tested (section 7, item 2) |
| D9 tags present on the columns in `pii-inventory.md` section 4 | no: taxonomy `poc-pii` exists, 0 columns tagged in `raw_crm` and `raw_g2` |

Do not run `tag_raw_columns.py` yet. `pii_direct` has no fine-grained reader today (`writers_exist` was never set),
so tagging would stop `sa-dwh-writer-dev` reading the email and principal columns: every dbt build would fail and
`map_tenant_access` could not be built. Order: section 7 item 3, then tag, then case 5.

## 6. Open decisions

| Decision | Recommendation |
|---|---|
| Who may be a tenant user without a code change | Grant `rls_tenant` and `human_readers` to one Google Group instead of individual emails; `g2.store_access` alone then decides the tenant, and onboarding is group membership plus one row |
| When fact rows get their tenant | At the daily full load. Until the DQ39 fix merges, run a one-off full rebuild with `publish.py --all` once, or accept that only new fact rows are visible to tenants |
| Looker Studio credentials | Viewer's credentials only (no Workspace organization for service-account credentials) |

## 7. Remaining work

| # | Item | Needs | Unblocks |
|---|---|---|---|
| 1 | Runner may impersonate `sa-test-app` (`terraform/modules/service_accounts/main.tf`) | merge + apply (local change ready) | D5 case 4 control, D7 as `sa-test-app` |
| 2 | `crm_landing_dataset = "raw_crm"` (`terraform/shared/terraform.tfvars`) | merge + apply (local change ready) | D5 case 5 precondition |
| 3 | `writers_exist = true`, `writer_envs = ["dev"]` (`terraform/shared`) | merge + apply (local change ready) | D9 tagging without breaking dbt |
| 4 | D9: `tag_raw_columns.py`, then `create_raw_crm.py --pii-tag`; rerun case 5 | items 2, 3 | AT-28 |
| 5 | D6 access removal | micro-batch running; revoke/grant in G2 | AT-25 |
| 6 | D10 screenshots, then remove the Looker accounts (config, both tfvars, `g2.store_access`) | Looker Studio | AT-24 dashboard part |
| 7 | Case 7 during a publish | a micro-batch run | AT-27 |
| 8 | Facts' tenant on old rows; DQ41 value scan | DQ39 fix merged, full load | AT-28 warehouse part |
