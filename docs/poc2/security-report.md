# Security Report

**Owner:** Dev 2  
**Tasks:** D5-D8

POC D evidence: tenant isolation (AT-24), access removal (AT-25), read-only access with audit evidence (AT-27) and
no personal data in the warehouse (AT-28). Design: `poc-d-security-design.md`. Identities and grants:
`access-matrix.md`. Personal data: `pii-inventory.md`.

**Status (3 Dec 2026):** every POC D check passes on live `dev` data: tenant isolation (including Looker Studio on
`wh_dev`), access removal, read-only access, publish consistency and personal data (masking in `raw_*`, DQ41 in the
warehouse). Only the `int` checks remain (section 7).

| Step | Tool | State |
|---|---|---|
| D1 spikes | `scripts/spikes/poc_d/` → `spikes.md` | Done (`spikes.md`) |
| D2 identities, IAM, audit sink | `terraform/shared/security.tf`, `terraform/env/security.tf` | Applied, including the three D5/D9 grants (PR #15, 2 Dec) |
| D3 test grants and mapping | `g2.store_access` → `sec_dev.map_tenant_access` | Live since 1 Dec 2026 (PR #13) |
| D4 policies | `orchestration/publish/policies/` (applied by `publish.py`) | Live on every tenant-scoped `wh_dev` table |
| D5 suite | `scripts/security/test_access.py` | Cases 1-6 pass (2 Dec, re-run after PR #22); case 7 passes (3 Dec, during a publish) |
| D6 access removal | `scripts/security/access_removal.py` (statements run in Cloud SQL Studio) | Done 3 Dec: 0 rows 8 min after revoke, back 8 min after grant |
| D7 test app | `apps/tenant_reader` | Run 2 Dec: all checks pass |
| D8 evidence | `scripts/security/evidence.sql` | Run 2 Dec: every refusal linked |
| D9 tags | `terraform/modules/policy_tags`, `scripts/security/tag_raw_columns.py` | Done 2 Dec: 5 columns tagged `pii_direct`, masking checked |
| D10 Looker Studio | checklist in 2.3 | Done 2 Dec on `wh_dev`: analyst 41, A 16, B 8 stores; Looker accounts still to remove |

## 1. Access matrix (as applied)

The identities, dataset grants and rules are those of `access-matrix.md` sections 1-6, applied by Terraform
(`terraform/shared`, `terraform/env`). Changes caused by the spikes and by this run:

| Change | Why |
|---|---|
| Tenant readers have viewer on `sec_dev`, and `map_tenant_access` holds `SHA-256(lower(email))`, not emails | Spike 1: the tenant policy reads the mapping as the reader, and neither a row policy on the mapping nor a view in its place is allowed |
| Looker Studio viewers are one Google Group (`gks-poc-looker-viewers@googlegroups.com`) in `tenant_principals` and `human_readers` | D10 on `wh_dev`; kept for demos. Onboarding is group membership plus one `g2.store_access` row (section 7, item 6) |
| The security-suite runner may impersonate `sa-test-app` (applied, PR #15) | D5 case 4 checks, as `sa-test-app`, that it reaches the two app identities |
| `writers_exist = true`, `writer_envs = ["dev"]`, `crm_landing_dataset = "raw_crm"` in `terraform/shared/terraform.tfvars` (applied, PR #15) | The dbt writer must read tagged columns in full before D9 tags anything; `sa-pii-probe` needs read on `raw_crm` for case 5 |

## 2. Tenant isolation (AT-24)

Data on 2 Dec 2026: tenant A = `ACC00001` (16 stores, with child accounts `ACC00002`-`ACC00004` folded in),
tenant B = `ACC00005` (8 stores), vendor `ACC00031` (6 stores, never a tenant), probe store `S999` (no tenant).

### 2.1 Command line (D5 cases 1 and 6)

Suite run `20261202T083507_b1a6d5` (cases 1 and 6, after the full load of 2 Dec 07:00 UTC gave every fact row its
tenant; first run `20261202T064254_de18a8`), results in `ops_dev.security_test_result`. Case 1 compares each identity's
count with the internal (all-rows) count for its own tenants, on all 13 published tenant tables (15 since 2 Dec 12:00 UTC: `fct_case` and `dim_offender` added, re-run passes); case 6 checks that
vendor, NULL-tenant and probe-store rows are invisible.

| Identity | Table | Own rows | Internal count | Other tenants' rows | Pass |
|---|---|---|---|---|---|
| `sa-tenant-a-user` | `mv_store_health` | 16 | 16 | 0 | yes |
| `sa-tenant-a-user` | `mv_current_issues` | 41 | 41 | 0 | yes |
| `sa-tenant-a-user` | `fct_alert` | 876 | 876 | 0 | yes |
| `sa-tenant-a-user` | `fct_alert_history` | 2,562 | 2,562 | 0 | yes |
| `sa-app-tenant-a` | `mv_store_health` | 16 | 16 | 0 | yes |
| `sa-tenant-b-user` | `mv_store_health` | 8 | 8 | 0 | yes |
| `sa-tenant-b-user` | `mv_current_issues` | 18 | 18 | 0 | yes |
| `sa-tenant-b-user` | `fct_alert` | 411 | 411 | 0 | yes |
| `sa-tenant-b-user` | `fct_alert_history` | 1,168 | 1,168 | 0 | yes |
| `sa-app-tenant-b` | `mv_store_health` | 8 | 8 | 0 | yes |
| all four identities | all 13 tables (case 1) | | | 0 | 52 of 52 |
| all four identities | vendor, NULL-tenant, `S999` rows (case 6) | 0 | | | 52 of 52 |

Every fact row has a tenant (0 of 2,125 `fct_alert` and 0 of 6,169 `fct_alert_history` rows without one) since
the full load of 2 Dec 2026 07:00 UTC. Before it, only rows built after the CRM fix of 1 Dec had one; that
failed closed (tenants saw fewer rows, never another tenant's).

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
| Internal analyst, `wh_dev` | 41 (40 RED, 1 GREEN, fleet uptime 0.47) | 2 Dec 2026, Store Health page | yes |
| Looker user A, `wh_dev` | 16 (16 RED, fleet uptime 0.30); `ACC00001` | 2 Dec 2026, Store Health page | yes |
| Looker user B, `wh_dev` | 8 (8 RED, fleet uptime 0.59); `ACC00005` | 2 Dec 2026, Store Health page | yes |

All three screenshots show the same snapshot ("Data as of 2 Dec 2026 08:22:05"), so the difference comes from the
row policies alone. 16 + 8 = 24 of 41: the other 17 stores (vendor `ACC00031`, accounts `ACC00006`-`ACC00015`,
stores without a tenant) are visible only to the internal analyst. Report "POC2 - Issues and Downtime", data sources
on Viewer's credentials.
| Same three, on the temporary copy `dash_iso_test` (1 Dec 2026, deleted after) | 41 / 16 / 8 | checked live | yes |

## 3. Access removal (AT-25, D6)

Run on 3 Dec 2026: the two statements of `simulator revoke` / `grant` in Cloud SQL Studio, each followed by one
`poc-micro-batch-dev` run started by hand (the schedulers are paused). Counts are read as `sa-app-tenant-a`.
**Pass:** access gone 8 min 21 s after the revoke, back 7 min 44 s after the grant (limit 20 min).

Fixed before the run: the script revoked `sa-tenant-a-user → ACC00001` by default, but that identity also holds
`ACC00002`, a child of `ACC00001`, so it would keep every tenant A row and the test would fail. The default is now
`sa-app-tenant-a`, whose only grant is `ACC00001` (baseline: 17 `fct_alert` rows, 16 stores).

| Step | Time (3 Dec 2026, UTC) | Tenant A (`sa-app-tenant-a`): `fct_alert` rows / stores | Mapping rows |
|---|---|---|---|
| before revoke | 04:25 | 877 / 16 | 6 |
| revoke (`DELETE` in G2; CDC `DELETE` in `raw_g2` within 1 min) | 04:30:00 | | |
| micro-batch `98973bd2`, mapping published | 04:38:21 | **0 / 0** | 5 |
| grant (`INSERT` in G2) | 04:42:36 | | |
| micro-batch `31379fb8`, mapping published | 04:50:20 | **877 / 16** | 6 |

Dashboard isolation re-checked after the grant: 21/21.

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

Full suite re-run on 2 Dec 2026 12:52 UTC (run `20261202T125215_d426bb`), after `fct_case` and `dim_offender`
became tenant-scoped (15 tables with both policies): 25 passed, case 7 skipped, and one case 3 check failed:
`sa-pii-probe` can read `raw_crm`. That grant is deliberate (PR #15, `crm_landing_dataset`, for case 5), so case 3
now skips `raw_crm` for the probe only; case 5 still proves the probe sees only SHA-256 values. Case 3 re-run:
5 of 5 identities pass.

Case 7 on 3 Dec 2026 (run `20261203T041156_166d3f`), during micro-batch `fbec16e0` (04:11-04:21 UTC): 125 samples
of tenant A's `fct_alert` and `dim_store` counts over 15 minutes, only ever `(876, 16)` before the publish and
`(877, 16)` after it, never a mix. Pass.

Not yet passing (setup, not isolation):

| Case | Result | Cause | Fix |
|---|---|---|---|
| 4, positive control: `sa-test-app` reaches `sa-app-tenant-a` / `-b` | failed in run `20261202T064254_de18a8`, **passed** in run `20261202T075451_45c728` | the runner held no token creator on `sa-test-app` | applied in PR #15 |
| 7, no mixed versions during a publish | skipped | needs a publish running (`RUN_PUBLISH_CONSISTENCY=1`) | run during a micro-batch |

## 5. Personal data (AT-28)

| Check | Result |
|---|---|
| DQ41 column deny list on every build | pass: 76 of 76 builds from 30 Nov to 2 Dec 2026 (`ops_dev.dq_result`, test `dq41_no_personal_data_columns`) |
| DQ41 email-value scan (daily full load) | pass: full load of 2 Dec 2026 07:00 UTC finished `full_load_complete`, no `dq41_personal_data_found` (DQ39 drift 0 on all 4 facts) |
| D5 case 5: `sa-pii-probe` reads `raw_crm.account_landing.primary_contact_email` | **pass: masked** (SHA-256). Before tagging, the same probe read 20 real emails (run `20261202T075451_45c728`) |
| D9 tags present on the columns in `pii-inventory.md` section 4 | **yes**: `raw_g2.g2_users.user_name`, `.email`; `raw_g2.g2_store_access.principal`; `raw_crm.account_landing.primary_contact_name`, `.primary_contact_email` (`pii_direct`) |
| Pipeline after tagging | dbt writer (fine-grained reader) builds `stg_crm__account`, `stg_g2__users`, `stg_g2__store_access`, `map_tenant_access`: 16/16 pass, mapping identical to the published one. A CRM-loader-style append (schema without tags) into a tagged table succeeds and keeps the tag (tested on a throwaway table). A full micro-batch run after tagging (2 Dec 08:20 UTC) succeeded |

`tag_raw_columns.py` now also tags `raw_crm` (no `crm_landing` module exists, and `create_raw_crm.py` tags only a
table it creates). Re-run it whenever Datastream or the loader recreates a table.

## 6. Open decisions

| Decision | Recommendation |
|---|---|
| Who may be a tenant user without a code change | Done (item 6): `rls_tenant` and `human_readers` name one Google Group; `g2.store_access` alone decides the tenant, and onboarding is group membership plus one row |
| When fact rows get their tenant | At the daily full load. Until the DQ39 fix merges, run a one-off full rebuild with `publish.py --all` once, or accept that only new fact rows are visible to tenants |
| Looker Studio credentials | Viewer's credentials only (no Workspace organization for service-account credentials) |

## 7. Remaining work

| # | Item | Needs | Unblocks |
|---|---|---|---|
| 6 | Looker viewers group: config switched to `group:gks-poc-looker-viewers@googlegroups.com`; create the group and add the two accounts, then merge and apply | the group, a merge, `terraform apply`, one publish | onboarding without code changes |
| 8 | `int` checks (AT-29, AT-31, AT-35); add `int` to `writer_envs` before tagging there | `int` environment (POC E) | sign-off in `int` |

Done since the first draft: item 4 (PR #22), item 5 (D6, 3 Dec, section 3), item 7 (case 7, 3 Dec, section 4).
Case events now use real G2 stores (PR #25), so new `fct_case` / `dim_offender` rows get a tenant (7 of 7 new
cases on 3 Dec); the 183 older cases reference stores that don't exist and stay hidden from tenants.
