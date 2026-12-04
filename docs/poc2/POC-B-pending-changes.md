# POC B – changes still to make

**Status:** list only. No change below has been made. Nothing here is committed.
**Source:** POC B review and the AT-20 / AT-21 test runs of 2026-12-02. Reference documents: `GKS-POC-Phase2-POC-B-crm-data-model-and-integration.html` and `GKS-POC-Phase2-schema.html`.
**Test evidence:** AT-20 passed. AT-21 passed for the loader guard; the alert and email were not proven.

Priority: **P0** blocks sign-off, **P1** should be done before sign-off, **P2** improvement, **P3** optional or decision.

## A. Code changes (found by the tests)

| # | Pri | File | Change | Why / evidence |
|---|---|---|---|---|
| A1 | P0 | `loaders/crm/crm_loader.py` line 265 | **DONE 2026-12-03 (section I).** Add `"severity": "ERROR"` to the `crm_guard_tripped` JSON event that is printed. | The log metric counts only `severity>=ERROR`. Without it the alert would probably never fire (Cloud Run logs a stdout line without severity as DEFAULT). The dbt freshness check already sets it. Not yet proven in Cloud Logging. |
| A2 | P0 | `loaders/crm/tests/` (new test) | **DONE 2026-12-03 (section I).** Test that the printed event is valid JSON with `event`, `export_ts`, `change_ratio` and `severity == "ERROR"`. | Keeps A1 from regressing. |
| A3 | P1 | `terraform/modules/monitoring/main.tf` lines 236–241 | **DONE 2026-12-03 in the repo, not applied (section J).** Fix the runbook SQL in the `crm_guard_tripped` alert text to use real `raw_crm.load_log` columns (`export_ts`, `change_ratio`, `status`, `account_rows`). | The text uses `folder`, `changed_pct`, `row_count`, `loaded_at`, which do not exist. Applying it is a production change and needs approval. |
| A4 | P2 | `loaders/crm/crm_loader.py` lines 234–242 (`--approve`) | Stop writing an extra HELD row with `approved=true` and a NULL ratio, or fill the ratio and document the row. | Observed in `load_log` during AT-21. The latest-row logic works, but the log is harder to read. |
| A5 | P2 | `simulator/cli.py` lines 122, 125, 132, 154 | Replace the `✓` and `✅` characters in print output with ASCII (or set UTF-8 output). | `UnicodeEncodeError` on the Windows console after the files were written; the run looks failed. |
| A6 | P1 | `cloudbuild/pr.yaml` lines 72–74 | **DONE 2026-12-02 (see F5).** Remove the "SKIPPED ... not merged yet (B8)" branch so the check always runs and fails when the script is missing. Details and the other CI findings are in section F. | `check_single_definition.py` exists and passes (0 problems). The skip can hide a future deletion. |

## B. Missing automated tests (new files)

| # | Pri | Where | Test to add | Covers |
|---|---|---|---|---|
| B1 | P0 | new, e.g. `scripts/ci/` or `loaders/crm/tests/` plus a dbt run | AT-20: load export 1 twice (second loads nothing); run dbt twice (0 rows merged); load an export with exactly 5 edited accounts; compare a per-row fingerprint of `int_crm__account`; expect exactly 5 changed rows, same 5 ids, 46 identical. | AT-20. Done once by hand on 2026-12-02. |
| B2 | P0 | new | **DONE 2026-12-03 (section J).** AT-21 chain test: 0%, 49% load; 51%, 60% held with zero landing rows; later export waits behind a held one; approve then load; final re-run loads nothing. | AT-21 loader part. Done once by hand. |
| B3 | P1 | new | Alert end-to-end: a held export produces a Cloud Logging entry that increments `crm_guard_tripped` and an incident opens within 5 minutes. Needs a safe target (test channel or test project). | AT-21 alert condition, not yet proven. |
| B4 | P0 | `dbt/tests/` and POC D suite | AT-19 test 4: plant a vendor account with two stores; both have `is_customer_store = false`; no tenant can see them (run the POC D security suite). | AT-19. |
| B5 | P1 | `dbt/tests/` | **DQ42 DECIDED and DONE 2026-12-03 as CI checks, not dbt (section J); DQ40 is separate (section G).** DQ40 (CRM export freshness) and DQ42 (large change) as named dbt or CI checks, like DQ36, DQ37, DQ41. | Today DQ40 is a freshness setting in `sources.yml` plus the `freshness_check` macro, and DQ42 only a loader log event. DQ40 review and test list: section G. |
| B6 | P2 | `loaders/crm/tests/` | Exactly 50% loads (already covered), plus a 100% change, a disappeared-accounts case, and a held export approved twice. | Guard edge cases. |

## C. Specification and document changes

| # | Pri | File | Change |
|---|---|---|---|
| C1 | P0 | `docs/poc2/specs.md` (B1 section, written) | Resolve open questions Q1–Q8: folder timestamp format (`Z` or not), manifest shape (`batch`/`timestamp` or `export_ts`), MD5 encoding (Base64 or hex), proposed types and ID patterns, work-type list (`MAINTENANCE`, `UPGRADE` are produced but not in the proposal), CSV value format, optional fields, bucket name. Then either change the spec or the code to match. |
| C2 | P2 | POC B document, section 21 | Record the decisions for the open items: clustering of `fct_work_order`, `hierarchy_depth`, `tenant_reason`, `is_open`, DQ45–DQ47, extra load-log columns, IAM for the Cloud Run service account, tokenization key and access controls. |

## D. Operations and configuration (decisions, not code)

| # | Pri | Item | Note |
|---|---|---|---|
| D1 | P1 | Scheduler `poc-crm-loader-hourly` is PAUSED (`terraform/shared/crm_exports.tf` line 127, `ignore_changes = [paused]`) | Decide when to resume. `micro_batch` can also start the loader, so only one caller should be active. |
| D2 | P3 | B10, type-2 store history snapshot on `dim_store` | Optional, after gate G7. Not built. |
| D3 | P3 | Running dbt for a test in one dataset | `dbt/macros/generate_schema_name.sql` writes to `<target.schema>_<layer>` for local targets (`dbt_at20_stg`, `dbt_at20_prep`). The AT-20 run needed a scratch copy of the project with a one-line macro. Consider a variable that collapses layers for tests, so tests need no project copy. Not required for the POC. |
| D4 | P3 | Python client quota project | The BigQuery client used the default credentials' other project (403). Document `GOOGLE_CLOUD_QUOTA_PROJECT=gks-datalake-poc2-dev` in `loaders/crm/README.md`. |

## E. Not changed and why

- The loader guard logic and the change-ratio formula passed all cases. No change needed.
- `check_single_definition.py` passes. No change needed.
- Live resources (`raw_crm`, `crm/` prefix, schedulers, IAM) were not touched by the tests. The scratch datasets `raw_crm_at20`, `raw_crm_at21`, `dbt_at20` and the prefixes `crm_at20/`, `crm_at21/` were deleted on 2026-12-02 with approval.

## F. CI single-definition check – review (2026-12-02)

Review only. No code or configuration was changed. Scope: `scripts/ci/check_single_definition.py` (task B8) and the pipeline that runs it, `cloudbuild/pr.yaml`, step `rule-single-definition`.

### F1. Current status

| Question | Answer | Evidence |
|---|---|---|
| Does the check run in CI? | **Yes.** | The trigger `poc-pr-checks` (global, enabled, runs `cloudbuild/pr.yaml` on pull requests to `^main$`) ran five times on 2026-12-02. Step 3, `rule-single-definition`, was SUCCESS in all five. The logs of the two builds I read (`402e8c91` and `23047d49`, branch `fix/e1-pr-checks`) show `single-definition check: 0 problems`, so the script really ran. It was not skipped. |
| Does the check pass today? | Yes. | `0 problems` locally and in CI. |
| Does CI fail when the check finds a violation? | **Yes.** | The script exits 1 and prints `FAIL <file>:<line>`. The step uses `set -eu`, so the step and the build fail. The final `done` step waits for it. Reproduced in a scratch copy with `'CUSTOMER'` in a model and with `100000000` in a dbt test: both exit 1. |
| Does CI fail when the script is missing? | **No.** | Lines 72–74: `if [ ! -f scripts/ci/check_single_definition.py ]; then echo "SKIPPED ..."; exit 0; fi`. Reproduced: with the script removed the step prints SKIPPED and exits 0, so the build passes. |
| Does a failed check block the merge? | **Not confirmed.** | A failing build fails the status check. Whether GitHub refuses the merge depends on branch protection requiring `poc-pr-checks`. `main` is protected, but the required-check list is not readable with my access (the API returned 404, which needs admin rights). `docs/poc2/cicd-monorepo-plan.md` line 672 shows the required-check setting was being changed on 2026-12-01. |

### F2. Gaps and findings

| # | Pri | Finding | Evidence |
|---|---|---|---|
| F-1 | P1 | **Missing script passes CI.** The skip was meant to switch itself off when the script landed (header of `pr.yaml`), but it stays a hole: if the script is deleted or renamed, CI passes silently. | Reproduced (above). |
| F-2 | P1 | **No test of the script itself.** None of the `scripts/ci/test_*.py` files reference it, so nothing proves it still fails on a violation after a change. The negative tests above were run by hand in a scratch folder. | `grep` of `scripts/ci/` and `loaders/`. |
| F-3 | P2 | **The pattern misses some spellings.** It matches only `'CUSTOMER'`, `"CUSTOMER"` and the bare code `100000000`. These pass wrongly: lowercase `'customer'`, and `CUSTOMER` without quotes (for example `values: [CUSTOMER]` in YAML, or `= CUSTOMER` in SQL). | Scratch tests: exit 0. `100000000.0` and double-quoted `"CUSTOMER"` are caught. |
| F-4 | P2 | **Narrow scan scope.** Only `dbt/models`, `dbt/macros`, `dbt/tests`, `dbt/seeds`, `scripts` and `orchestration`, and only `.sql .yml .yaml .csv .py` files. Not scanned: `dbt/analyses`, `dbt/dbt_project.yml`, `loaders/`, `simulator/`, `sql/`, `apps/`, `terraform/`, and `.json .md .tf .sh` files anywhere. | A literal in `loaders/`, `sql/` or a `.json` file under `models` passed in scratch tests. |
| F-5 | P2 | **Literals exist outside the scanned folders today.** `simulator/crm_export.py` lines 31 and 97 (the source-system stand-in; it must emit raw CRM codes, so this is probably legitimate), `loaders/crm/create_raw_crm.py` line 68 (a description string), and docs. | `grep`. |
| F-6 | P2 | **Exemptions are wider than needed.** `dbt/models/validation_e2e_unit_tests.yml` (5 literals) is exempt as a whole, so any new literal in it passes. `dbt/seeds/seeds.yml` is exempt but contains no literal. | `grep -c` per exempt file. |
| F-7 | P3 | **Needless network install.** The step runs `pip install pyyaml`, but the script uses only the standard library. An unrelated pip failure could fail the check. | Script imports. |
| F-8 | P3 | **Wording.** `docs/poc2/specs.md` line 335 says the literals "appear nowhere else". The simulator, loader description and docs also contain them. | F-5. |
| F-9 | P1 | **Required-check status unknown.** Without branch protection requiring `poc-pr-checks`, a red build does not stop a merge. | Branch-protection API returned 404 (admin only). |

### F3. Pending changes (not made)

| # | Pri | File | Change |
|---|---|---|---|
| F-a | P1 | `cloudbuild/pr.yaml` lines 72–74 | **DONE 2026-12-02 (F5).** Replace the skip branch with a failure (print an error and `exit 1`) when the script is missing. Same as A6. |
| F-b | P1 | new test in `scripts/ci/` | **DONE 2026-12-02 (F5).** Unit tests that run the script on temporary trees: clean passes; `'CUSTOMER'` in a model fails; `100000000` in a test fails; a literal in an exempt file passes; script output names the file and line. |
| F-c | P2 | `scripts/ci/check_single_definition.py` | Decide and apply: case-insensitive match and unquoted `CUSTOMER` in YAML, CSV and SQL; add `.json`, `.md`, `.tf`, `.sh` if wanted; add `dbt/analyses`, `dbt/dbt_project.yml`, `loaders/`, `sql/`. |
| F-d | P2 | same script | Narrow the exemption for `validation_e2e_unit_tests.yml` (for example, allow only lines inside the fixture block), and remove the unused `seeds.yml` exemption. |
| F-e | P3 | `cloudbuild/pr.yaml` | Drop `pip install pyyaml` from this step. |
| F-f | P3 | `docs/poc2/specs.md` line 335 | Reword "appear nowhere else" to say which code is allowed to hold the literals (seed, macro, the source-system simulator). |
| F-g | P1 | GitHub settings (admin) | Confirm `poc-pr-checks` is a required status check on `main`. |

### F4. Recommendations

1. Do F-a and F-b first. They are small and close the one hole where CI passes without running the check. Keep the other rule steps in `pr.yaml` as they are until their owners' tasks land.
2. Ask a repository admin to confirm that `poc-pr-checks` is required on `main` (F-g). Without it, the check can fail and the merge still goes through.
3. Decide the scope question in F-5 before widening the scan (F-c): either the simulator may hold raw CRM codes (recommended, it plays the CRM) and is added to an explicit allow-list, or its dictionary is read from the seed.
4. Tighten the unit-test exemption (F-d) so test fixtures cannot become a second definition of the customer.
5. Do not widen the patterns in F-c until F-b exists, so each new rule has a test.

### F5. Implementation of F-a and F-b (2026-12-02)

Committed on branch `feat/poc-b-completion` (not merged). Only F-a and F-b were done. The checker script, its scan scope, matching rules and exemptions (F-c, F-d) were not changed. No GCP, Terraform, IAM or Scheduler change.

**Files modified or added**

| File | Change |
|---|---|
| `cloudbuild/pr.yaml` (modified) | Step `rule-single-definition`: the "SKIPPED ... not merged yet (B8)" branch that exited 0 is replaced by an error message on stderr and `exit 1`: `ERROR rule-single-definition: scripts/ci/check_single_definition.py is missing. The single-definition check (B8) is required: restore the script.` The header comment is updated so it no longer lists the Dev 5 script among the skippable steps. The `pip install pyyaml` line is unchanged (F-e is a separate item). |
| `scripts/ci/test_check_single_definition.py` (new) | 9 tests, below. |

**Tests added** (they copy the real, unmodified checker into a temporary tree and run it there)

| Test | What it proves |
|---|---|
| `test_clean_files_pass` | Files without the literals: exit 0, no FAIL line, "0 problems". |
| `test_customer_literal_in_a_model_fails` | The quoted enum literal in a model: exit 1, one FAIL line. |
| `test_customer_code_in_a_dbt_test_fails` | The type code in a dbt test: exit 1, one FAIL line. |
| `test_allowed_literal_in_an_exempt_file_passes` (2 cases) | The seed file and the `is_customer` macro may hold the literals: exit 0. |
| `test_the_exemption_is_for_that_file_only` | The same literal passes in the macro file and fails in a sibling file. |
| `test_failure_output_names_the_file_and_the_line_number` | Two violations are reported as `FAIL <file>:<line>: <text>` with the right file and line (3 and 4), and "2 problems". |
| `test_ci_step_has_no_skip_branch` | The CI step text contains no SKIPPED branch. |
| `test_ci_step_fails_with_a_clear_error_when_the_script_is_missing` | Runs the step's own shell text in a folder without the script: non-zero exit and the message above on stderr. Skipped only if no `sh` is available; the CI image has one. |

**Results**

| Run | Result |
|---|---|
| New test file | 9 passed. |
| Tests against the old `pr.yaml` (taken from git) | 2 failed: the two CI-step tests. So they detect the old skip behaviour. |
| Tests against a checker changed to always exit 0 (scratch copy) | 4 failed: both violation tests, the sibling-file test and the file/line test. So they detect a checker that stopped failing. |
| All of `scripts/ci/` | 106 passed (97 before plus the 9 new). |
| Loader tests and simulator CRM tests | 25 passed and 25 passed (unchanged areas, sanity run). |
| Real checker on the real repository | `single-definition check: 0 problems`, exit 0. |
| `cloudbuild/pr.yaml` | Parses as YAML; step order unchanged; the `done` step still waits on `rule-single-definition`. |

CI picks the new tests up with no pipeline change: the existing `pytest` step runs `python -m pytest ... scripts/` and installs `pyyaml`. The tests were run locally on Windows (Python 3.10). They have not been run in Cloud Build yet.

**Problem found while implementing**

The checker scans `scripts/`, which includes `scripts/ci/test_*.py`. My first version of the test file wrote the literals out as test data, and the real checker then failed on the repository (10 problems). I did not change the checker. The tests now build the literals at run time (`"CUS" + "TOMER"`, `"1000" + "00000"`), and the file's docstring explains why. Result: the repository check is back to 0 problems. Any later test that needs the literals must do the same, unless the exemption question in F-d is decided differently.

**Remaining gaps (unchanged by this work)**

| Item | Status |
|---|---|
| F-c: pattern and scan-scope gaps (lowercase, unquoted enum, `loaders/`, `sql/`, `.json`, `.md`, `.tf`, `.sh`, `dbt/analyses`, `dbt_project.yml`) | Open, decision needed. |
| F-d: narrow the `validation_e2e_unit_tests.yml` exemption and drop the unused `seeds.yml` one. A path-based exemption for test files would also remove the need to build literals at run time. | Open, decision needed. |
| F-e: needless `pip install pyyaml` in the step | Open (P3). |
| F-f: wording in `docs/poc2/specs.md` line 335 | Open (P3). |
| F-g: confirm `poc-pr-checks` is a required check on `main` (admin) | Open (P1). Until then a red build may not block a merge. |
| New tests not yet run in Cloud Build | Will run on the next pull request build. |

## G. DQ40 – CRM export freshness (75 minutes) – review (2026-12-02)

> **Status 2026-12-03: the freshness code changes were reverted at the user's request.** Everything done for G-a, G-b, G-c, T-1, T-2 and T-5 (the macro changes, the workflow changes, the new Scheduler job in Terraform, the night-off and morning-on changes and their tests, including `scripts/ci/test_freshness_job.py`) is out of the repository. The affected files are back to the committed state. Sections G1 to G6 (the review) and G8 (the design) are kept as a record. Sections G7 and G9 describe work that is **no longer in the repo**; read them as what was tried. A patch of the reverted work is kept outside the repo, in the session scratchpad folder `freshness_revert_backup` (`freshness_changes.patch` and `test_freshness_job.py`). All the gaps in G3 are open again.
>
> **Decision 2026-12-03: the freshness check stays a step of the micro-batch workflow. There will be no separate Scheduler job (G-b is closed, not pursued).** Consequences: the check still stops when the micro-batch is paused or fails before its freshness step (G-1, G-2, G-3 stay open as known limits), and it still follows night-off and morning-on through the micro-batch's own job. Ideas that were considered and not chosen: a Cloud Monitoring "missing data" alert on the export bucket, and moving the check into the watchdog. **G-a was re-applied on 2026-12-03 (see G10), in a new place.** Still available from the reverted work if wanted later (they do not need a new job): G-c (raw dataset var and the future-dated rule), T-1 and T-2 (boundary and threshold-consistency tests).

Review only. No code or configuration was changed. Requirement (POC B document, 13.4): no new CRM export may be loaded for more than 75 minutes without detection; a violation must produce an alert.

### G1. Current implementation

| Part | What exists | Where |
|---|---|---|
| Promise | Entity `crm_export`: measured on `raw_crm.account_landing`, column `export_ts`, promise 75 minutes, checked by `micro-batch`, owner Dev 3 | `dbt/seeds/entity_registry.csv` |
| Check (alerting) | Macro `freshness_check` (run as `dbt run-operation freshness_check`) measures `now - max(export_ts)` per entity, writes a row to `ops_<env>.freshness_result`, and prints one JSON line `{"severity":"ERROR","event":"freshness_breach","entity":"crm_export",...}` when the age is above the promise or the table is empty or missing. A breach does not fail the run. | `dbt/macros/freshness_check.sql` |
| Source freshness (warning only) | `dbt source freshness` on `account_landing`: warn after 65 minutes, error after 75, loaded-at field `export_ts`. The workflow step has `warn_only: true`, so it only logs a warning and never alerts. | `dbt/models/sources/sources.yml` lines 54–57; `orchestration/micro_batch.workflow.yaml` `freshness_src` |
| When it runs | Inside the `poc-micro-batch-<env>` workflow, after `build_publish`, throttled to once per 8 minutes (`freshness_threshold_seconds` = 480). Dev scheduler every 15 minutes, int hourly. | `orchestration/micro_batch.workflow.yaml`; `terraform/env/micro_batch.tf` |
| Alert | Log metric `freshness_breach` (`jsonPayload.event="freshness_breach" AND severity>=ERROR`, label `entity`) → policy "POC: a freshness promise is broken" (5-minute window, count 1) → email channel "POC team email". | `terraform/modules/monitoring/main.tf`; live project |
| Existing tests | `scripts/ci/test_freshness.py`: registry holds `crm_export` with 75 and `micro-batch`; stale entity prints one ERROR line; empty table and missing table count as breaches; each entity uses its own promise. `scripts/ci/test_micro_batch.py`: step order, source freshness is warn-only, check runs after publish and is throttled. | `scripts/ci/` |

### G2. What I verified live (read-only)

| Check | Result |
|---|---|
| The check detects a stale CRM export | **Yes.** `ops_dev.freshness_result` holds 70 checks of `crm_export` with 2 breaches. Example: 2026-12-01 07:24 UTC, age 144.6 minutes against 75. A second breach was logged 2026-11-30 13:00 (age 120.3). |
| The breach log line has the right severity | **Yes.** Both lines are severity ERROR from a `cloud_run_job`. Healthy lines are INFO. |
| The log metric counts it | **Yes.** The `freshness_breach` metric for `entity=crm_export` has a count in the hours of 2026-11-30 13:xx and 2026-12-01 07:xx. |
| The alert policy opens | **Yes.** The policy "a freshness promise is broken" opened incidents on 2026-12-01 (08:59, 09:14, 10:38, 12:15, 12:31) and each closed after about 4–6 minutes. Example: check at 12:27:22, incident at 12:31. This is consistent with the 5-minute window. |
| The email was delivered, and within 5 minutes | **Not verified.** The channel is enabled, but I cannot read mailbox delivery. I could not map an incident to the single `crm_export` breach at 07:24 (the incident list I could read starts at 08:59). |
| It is detecting now | **No.** The newest loaded export is 2026-12-01 11:57 UTC, about 23 hours old. The last freshness check ran 2026-12-01 12:27. `poc-micro-batch-dev` and `poc-crm-loader-hourly` are both PAUSED, so nothing measures or alerts. |

### G3. Findings and gaps

| # | Pri | Finding | Evidence |
|---|---|---|---|
| G-1 | P1 | **DQ40 detects nothing while the micro-batch is paused.** The check is not a separate job. It runs only inside the micro-batch workflow. With the scheduler paused, a 23-hour-old CRM export raises no alert. | G2, last row. |
| G-2 | P1 | **The check is skipped when the dbt build fails.** `freshness` runs after `build_publish`, which has `warn_only: false` and raises on failure, ending the workflow. A broken build combined with a missing CRM export therefore gives no DQ40 alert. | Workflow lines 196–258; `test_micro_batch.py` checks the order only. |
| G-3 | P1 | **Detection time can exceed 75 minutes.** The alert fires when a check runs and finds age above 75. In dev the check runs at most every 15 minutes (8-minute throttle), then the 5-minute alert window and the email follow. Worst case is about 75 + 15 + 5 minutes. The requirement says "without detection" and does not define the allowed delay. | Scheduler 15 minutes; metric alignment 300 s. |
| G-4 | P2 | **A held export looks like a stale export.** A HELD export (AT-21) is not loaded, so `max(export_ts)` stops advancing and DQ40 breaches 75 minutes later, in addition to `crm_guard_tripped`. Probably wanted, but the runbook and the alert text do not say so. | Loader behaviour, AT-21. |
| G-5 | P2 | **Measures the export time, not the load time.** `export_ts` is the writer's stamp. It detects a stopped simulator and a stopped loader, but cannot tell which. A future-dated `export_ts` gives a negative age, which is never a breach, and would hide an outage. | `freshness_check.sql` (`age > promise`). |
| G-6 | P2 | **Two thresholds, one real alert.** `sources.yml` (65/75) and the registry (75) are separate copies of the promise. Only the registry path alerts. If one changes, the other is not updated. | Both files. |
| G-7 | P2 | **Tight margin in steady state.** Exports are written at :00 and loaded at :10. Just before the next load the newest export is about 70 minutes old, so a late loader run of more than 5 minutes can cause a false breach. The 65-minute warning in `sources.yml` fires every hour by design. | Schedule in `terraform/shared/crm_exports.tf`. |
| G-8 | P2 | **Not testable without touching shared data.** The macro reads `raw_crm.account_landing` by a literal dataset name (raw datasets are "used as written"), so it ignores the `crm_raw_dataset` variable. A test with a 76-minute-old export would have to write to the live `raw_crm`. | `freshness_check.sql` dataset logic; `sources.yml` uses the variable, the macro does not. |
| G-9 | P2 | **No boundary tests.** No test for exactly 75.0 minutes (`>` means not breached), 75.1, 74.9, or a negative age. | `scripts/ci/test_freshness.py`. |
| G-10 | P3 | **Alert text says nothing specific to CRM.** The email names the entity (label `entity`) but the runbook text is generic. | `terraform/modules/monitoring/main.tf`. |

### G4. Pending changes (not made)

| # | Pri | File | Change |
|---|---|---|---|
| G-a | P1 | `orchestration/micro_batch.workflow.yaml` | **RE-APPLIED 2026-12-03 in `dbt/entrypoint.sh` (G10); the earlier workflow version (G7) stays reverted.** Run the freshness step even when `build_publish` fails (wrap the build in try/except, run freshness, then re-raise). Or run the check from its own scheduler job. |
| G-b | P1 | `terraform/` (scheduler) or a decision | **CLOSED 2026-12-03: decided to keep the check in the micro-batch; no separate job. The local implementation (G9) was reverted.** Decide how DQ40 stays active while the micro-batch is paused, for example a separate `freshness_check` job that is never paused. Confirm which scheduler states are intended. |
| G-c | P2 | `dbt/macros/freshness_check.sql` | **REVERTED 2026-12-03 (it had been done in G7).** Treat a negative age (export time in the future) as a breach or as a separate event; honour a dataset variable for raw datasets so tests need not touch live data. |
| G-d | P2 | `dbt/models/sources/sources.yml` | Read the 65/75 values from one place (registry) or add a test that keeps them equal. |
| G-e | P2 | `terraform/modules/monitoring/main.tf` | Add CRM-specific runbook text to the freshness alert (check the loader job, the scheduler state, and whether an export is HELD). |
| G-f | P3 | docs | Define the allowed detection delay in the requirement, and state that a HELD export also raises DQ40. |

### G5. Test requirements

| # | Pri | Test | Kind |
|---|---|---|---|
| T-1 | P1 | **REVERTED 2026-12-03 (it had been done in G7).** Macro boundary: age 74.9 and 75.0 are not breaches; 75.1 is; negative age is handled as decided in G-c; entity label is `crm_export`. | Unit, `scripts/ci/test_freshness.py` |
| T-2 | P1 | **REVERTED 2026-12-03 (it had been done in G7).** `sources.yml` `account_landing`: `loaded_at_field` is `export_ts`, error is 75, warn is below error, and the value equals the registry promise. | Config test |
| T-3 | P1 | End to end in a scratch raw dataset (needs G-c): last export 76 minutes old gives a `freshness_result` row with `breached=true` and an ERROR line; 74 minutes gives none. | Integration, scratch only |
| T-4 | P1 | Alert chain: the breach line increments the `freshness_breach` metric for `entity=crm_export`, a policy incident opens, and the email arrives within 5 minutes. Evidence so far covers the metric and incident only. | Live, needs a safe test target |
| T-5 | P1 | **REVERTED 2026-12-03.** Workflow: freshness runs when `build_publish` fails (after G-a), and does not run more often than every 8 minutes. | Workflow structure test, `scripts/ci/test_micro_batch.py` |
| T-6 | P2 | A HELD export is not loaded and DQ40 breaches after 75 minutes while `crm_guard_tripped` is also logged (G-4). | Combined with AT-21 |
| T-7 | P2 | Steady state: hourly exports loaded at :10 never produce an error-level breach in 24 hours. | Soak check on `freshness_result` |

### G6. Recommendations

1. Treat DQ40 as detecting correctly when the micro-batch runs, and as **not detecting** at the moment (G-1). Decide first whether the freshness check should live outside the micro-batch (G-b), because that decision also settles G-2.
2. Do G-a (freshness after a failed build) next. It is a small workflow change and closes the case where a broken build hides a missing CRM export.
3. Add T-1 and T-2 now. They need no GCP access and protect the 75-minute value.
4. Make the macro honour a raw-dataset variable (G-c) before writing T-3, so the end-to-end test can run in a scratch dataset and not in the live `raw_crm`.
5. State the allowed detection delay (G-f) so G-3 can be judged pass or fail. With the dev cadence the worst case is about 95 minutes.
6. Confirm email delivery and timing (T-4) together with the AT-21 alert test, since both use the same alert chain.

### G7. Implementation of G-a, G-c, T-1, T-2 and T-5 (2026-12-02) – REVERTED 2026-12-03

> **Update (G9, same day):** the workflow part of this section (try/except around `build_publish`, `init_build_status`, `fail_if_build_failed`, the `build_call()` adapter and the four workflow tests) was **removed** when the freshness step moved out of the micro-batch into its own job (G-b). The macro changes (G-c, future-dated exports, the `reason` field) and their tests (T-1, T-2) stand.

Repo changes only. Not committed or pushed, **not deployed**. No live CRM data was read for writing or written, no Scheduler job was enabled, paused or changed, and no Terraform, IAM, alert policy or other GCP resource was changed. The only live access was read-only queries of `ops_dev.freshness_result` (below).

**Files modified**

| File | Change |
|---|---|
| `orchestration/micro_batch.workflow.yaml` | New step `init_build_status` sets `build_error: null`. `build_publish` now wraps the same `run_job` call in `try:`; its `except` (variable `build_err`) only stores the error in `build_error` and goes on. The existing `freshness` step then runs as before. New step `fail_if_build_failed` (after `freshness`, before `log_run_total`) raises `build_error` unchanged when it is set, so a failed build still fails the workflow with its own error and the "poc-* workflow failed" alert still fires. `run_job` is unchanged, so the build step is still logged FAILED. The header comment says so. |
| `dbt/macros/freshness_check.sql` | **G-c:** raw datasets can be redirected with the project vars the sources already use: `crm_raw_dataset`, `g2_raw_dataset`, `lpos_raw_dataset`. They default to `raw_crm`, `raw_g2`, `raw_lpos`, so a normal run is unchanged. A test passes `--vars '{crm_raw_dataset: <scratch>}'`. Only the measured table moves; result rows still go to `ops_<env>.freshness_result`. **Future dates:** an age below minus `future_tolerance_minutes` (the existing DQ34 variable, 5) is a breach. **Reason:** every breach line now carries `reason`: `stale`, `no_data`, `table_missing` or `future_dated`. The event name, severity and `entity` label are unchanged, so the log metric and alert policy are unaffected. |
| `scripts/ci/test_freshness.py` | Fixture: supplies dbt's `var()` and records which dataset and table were looked up. 17 new tests (below). |
| `scripts/ci/test_micro_batch.py` | A `build_call()` helper reads the build call through the new `try:` (the existing build test keeps its assertions). 4 new tests (below). |
| `scripts/ci/test_forced_failure.py` | One assertion reads `build_publish` through `try:`. Same check as before. |

**Tests added (21)**

| Group | Tests |
|---|---|
| T-1 boundary (macro) | `crm_export`: 74.9 and 75.0 minutes are not breaches, 75.1 is (ERROR, reason `stale`, the `freshness_result` row says true or false). Future-dated: -1.0 and -5.0 pass, -5.1 and -600.0 breach with reason `future_dated`. The tolerance follows `future_tolerance_minutes` (-2.0 passes by default and breaches with the var set to 1). The rule applies to every entity. Each breach names its reason (`stale`, `no_data`, `table_missing`). |
| G-c raw dataset | Without a var the live `raw_crm.account_landing` is measured. With `crm_raw_dataset` the query and the table lookup use the scratch dataset and never `raw_crm`. Other datasets are untouched. `lpos_raw_dataset` works. The result table stays in `ops_<env>`. |
| T-2 consistency | `sources.yml` `account_landing` and the registry entity `crm_export` agree: same table, same `export_ts`, `error_after` is 75 minutes and equals the registry promise, `warn_after` is lower. The registry has `crm_export` as `micro-batch`, `batch`. |
| T-5 workflow (structure) | Order is `init_build_status`, `build_publish`, `freshness`, `fail_if_build_failed`, `log_run_total`. The handler keeps the error and does not raise. The final step raises `${build_error}` only when it is not null. `freshness` does not depend on the build result. |

**Results**

| Run | Result |
|---|---|
| `test_freshness.py`, `test_micro_batch.py`, `test_forced_failure.py` | 56 passed. |
| All of `scripts/ci/` | 127 passed (106 before, plus the 21 new). |
| Watchdog/alerts, full-load and night-off workflow tests | 45 passed. |
| `orchestration/publish`, `loaders`, `apps` (the CI pytest scope) | 99 passed. |
| `check_single_definition.py` on the repository | 0 problems (the new tests contain none of its literals). |
| New tests against the old macro (from git) | 8 of the new tests fail, so they detect the missing future rule, reason and dataset var. |
| New tests against the old workflow (from git) | 3 new workflow tests fail. |
| New tests against a macro using `>=` instead of `>` | The 75.0-minute boundary test fails. |
| New tests against `sources.yml` with `error_after` 90 | The consistency test fails. |
| Real dbt (1.9.11) `dbt parse` of the changed macro, in a scratch project copy | Parses; the macro is in the manifest. No query was run. |
| Read-only look at `ops_dev.freshness_result` | 70–73 checks per entity, none with a negative age, so the new future-dated rule would not have raised any alert so far. Minimum ages: alert 3.6, crm_export 9.2 minutes. |

**Remaining gaps**

| # | Pri | Gap |
|---|---|---|
| R-1 | P1 | **Not deployed.** The live `poc-micro-batch-dev` workflow (updated 2026-11-30) and the dbt runner image still have the old behaviour. G-2 remains true in the live project until the workflow and the macro are deployed through the normal pipeline. Deployment needs approval. |
| R-2 | P1 | **Workflow syntax is checked structurally only.** The tests read the YAML. Cloud Workflows has not parsed or run it; a deploy and one forced build failure (E11 style) are needed. |
| R-3 | P1 | **G-1: nothing runs while the micro-batch is paused.** Addressed in the repo by G-b (G9); not deployed. |
| R-4 | P2 | **CLOSED in the repo by G-b (G9).** A failed CRM load skipped the freshness check. `load_crm` has `warn_only: false` and raises before `freshness_src`. The "poc-* workflow failed" alert fires, but no `freshness_breach` line is produced. Same pattern as G-a for the loader step (see H-6, H-e). |
| R-5 | P2 | **T-3 not run.** The macro can now target a scratch raw dataset, but no integration run was made: it also needs an `ops_<target>` dataset for the result table, and I created no resources. |
| R-6 | P2 | **T-4 (email within 5 minutes), T-6 (held export) and T-7 (24-hour soak)** are open. |
| R-7 | P2 | **G-d is open.** The 65/75 values are still written in two places. The new test now fails if they drift, but there is still no single source. |
| R-8 | P3 | G-e (CRM runbook text in the alert) and G-f (define the allowed detection delay) are open. |
| R-9 | P3 | The `reason` field is new in the log line. Nothing reads it yet; the alert text could use it. |

**Proposal for G-b (approved and implemented locally: see G8 and G9)**

Goal: keep DQ40 active when the micro-batch workflow is paused or fails before its freshness step.

1. A new Scheduler job, for example `poc-freshness-<env>`, every 15 minutes, started by `sa-orchestrator`. It runs the existing Cloud Run job `poc-dbt-runner-<env>` directly with the arguments `dbt run-operation freshness_check --target <env>`, the same call the workflow makes. No new service account and no new IAM: `sa-orchestrator` already runs that job.
2. Add it to the night-off and morning-on job lists. This is deliberate: when the whole pipeline is stopped at night, every entity is stale and an always-on check would alert all night. The job covers an accidental pause or a failing micro-batch, not a planned one.
3. Decide how it relates to the workflow's own freshness step. The workflow throttles itself with `pipeline_run_steps`, which a direct job would not write to, so both could run in the same interval. That is harmless (rows in `freshness_result` appear twice, alerts group by entity) but noisy. Options: keep the workflow step and accept duplicates; or remove the workflow step and let the job own the check (then T-5 and G-a matter less).
4. Terraform change in `terraform/modules/micro_batch/` and the two orchestration workflows, planned and applied through the normal infra pipeline.

Open questions for you: which option in point 3, the interval (15 minutes keeps the worst-case detection about 95 minutes, see G-3), and whether a planned night-off should alert at all.

### G8. G-b design: a separate scheduled freshness job (2026-12-02, written before implementation; the implementation was reverted, the design is kept)

Approved conditions: a separate scheduled job every 15 minutes; it is the sole owner of the freshness checks (so the micro-batch freshness step is removed and no duplicate `freshness_result` rows are written); it is part of night-off and morning-on; it does not depend on the CRM loader or the dbt build; existing infrastructure and IAM are reused. Local repo changes only: nothing is deployed, no live Scheduler job is changed, no IAM is changed.

**Design**

| Part | Decision |
|---|---|
| Job | Cloud Scheduler job `poc-freshness-<env>` (`poc-freshness-dev`, and `poc-freshness-int` when int exists). Cron `7-59/15 * * * *` (minutes 7, 22, 37, 52, UTC), time zone UTC. POST to the Cloud Run job API `.../jobs/poc-dbt-runner-<env>:run` with the container arguments `dbt run-operation freshness_check --target <env>`. These are the arguments the micro-batch workflow used, so the macro, its result table `ops_<env>.freshness_result` and the alert chain (log metric, policy, email) are unchanged. |
| Reuse | The existing dbt runner Cloud Run job and its service account; `sa-orchestrator` as the Scheduler caller. It already holds `roles/run.developer` (runs a job with argument overrides) and `roles/cloudscheduler.admin` at project level (`terraform/modules/workflows/night_off.tf`), so **no IAM change**. Same Scheduler pattern as `poc-simulator-tick` and `poc-crm-loader-hourly`: retry count 0 (the next slot is the retry), 60 s attempt deadline, `paused` set at creation and ignored afterwards (night-off, morning-on and people pause it with gcloud). |
| Where defined | In the existing `terraform/modules/micro_batch` module, next to the micro-batch scheduler job (per environment, same variables). New variable `freshness_schedule`. |
| Sole owner | The `freshness` step, its throttle (`freshness_threshold_seconds`) and the `run_freshness` switch are removed from `micro_batch.workflow.yaml`. The G-a change (keep the build error, run freshness, then fail) is no longer needed and is removed too: the job does not run inside the workflow, so a failed build or a failed CRM loader cannot stop it. `dbt source freshness` (step `freshness_src`) stays: it is warn-only, writes no records and cannot alert. |
| Scope | The macro checks every entity the registry marks `checked_by = micro-batch` (alert, alert_history, case_raw, case, crm_export, wheel_event). Moving the call therefore moves all of them to the new job, not only DQ40. The entity named `micro-batch` in the registry is unchanged; it now means "checked by the freshness job". |
| Night-off | The job is added to the night-off pause list (all environments). |
| Morning-on | A new last stage: after resuming micro-batch and watchdog, wait `freshness_delay_seconds` (default 1200) and then resume the freshness jobs. |
| Offset | Minute 7 of each quarter hour, not minute 0: the micro-batch runs at 0, 15, 30, 45 and its cycle takes under 4 minutes, so a check always sees the result of the run before it. |

**How the 75-minute requirement behaves during planned night-off hours**

Times are in the team time zone of `poc-night-off` and `poc-morning-on` (default `Asia/Kolkata`: night-off 20:00, morning-on 08:00, Monday to Friday; 20:00 IST is 14:30 UTC).

| Situation | Behaviour |
|---|---|
| **Planned off window** (Mon–Thu 20:00 to 08:00 next day, 12 hours; Friday 20:00 to Monday 08:00, 60 hours) | **DQ40 is suspended.** Night-off pauses the freshness job together with the simulator, micro-batch and watchdog, so no check runs and no `freshness_breach` is logged or emailed. The newest loaded export passes 75 minutes at about 21:15, and that is expected: nothing is meant to produce data. The 75-minute rule applies only while the pipeline is scheduled to run. |
| Last check before the pause | The slot at 19:52 (and 19:37 before it). At that point the newest export is under 75 minutes old, so a normal evening ends without a breach. |
| **Morning-on** | Order: Cloud SQL, stream, simulator (first), then 5 minutes (`delay_seconds`) before micro-batch and watchdog, then **20 minutes** (`freshness_delay_seconds`) before the freshness job. The first freshness slot is therefore about 25–30 minutes after morning-on starts. By then the simulator has written this hour's export (and any of the last 3 hours that are missing) and at least one micro-batch run has loaded it, so the first check measures fresh data and does not raise a false morning alert. |
| **Unplanned stop while the pipeline should run** (loader failing, micro-batch paused by hand, simulator stopped, dbt build failing) | **DQ40 applies in full and is independent of those jobs.** The first check after the newest loaded export passes 75 minutes records a breach (ERROR line, `freshness_result` row) and the alert emails within the 5-minute window. Detection is at most 15 minutes (check interval) plus 5 minutes (alert window) after the 75 minutes: about 95 minutes after the last export. |
| **Steady state** | Exports are written at minutes 0–4 and loaded at the next micro-batch (minute 0 or 15). Checks run at minute 7, 22, 37, 52. The oldest the newest loaded export can be at a check is about 67 minutes (export of hour H not yet loaded when the check at H+1:07 runs), leaving 8 minutes of margin. |
| **Someone pauses only the freshness job** | DQ40 is off. This is the only way to silence it and it is deliberate and manual. |
| **Night-off did not pause the freshness job** (for example a mistake in the job list) | It would alert every 15 minutes all night, because everything is stale. A test pins the job in the night-off list. |
| **Morning-on fails halfway** | The freshness job stays paused, so DQ40 is off until someone fixes it. The "failed poc-* workflow" alert covers the failed morning-on run. |

**Not changed by this design:** the alert policy, the log metric, the email channel, the macro's checks, the registry promises (75 minutes for `crm_export`), and the live Scheduler jobs (all remain as they are today; nothing is created in GCP).

### G9. Implementation of G-b: the freshness job (2026-12-02) – REVERTED 2026-12-03

> Not in the repo any more. Kept as a record of what was built and what was tested.

Local repo changes only, as approved. **Not deployed, not committed, not pushed.** No Scheduler job was created, enabled, paused or changed, no IAM was changed, and nothing was applied in GCP. Terraform was only formatted and validated locally, in a scratch copy (no state, no credentials used). The design and the night-off behaviour are in G8.

**Files modified or added**

| File | Change |
|---|---|
| `terraform/modules/micro_batch/main.tf` | New `google_cloud_scheduler_job.freshness` (`poc-freshness-<env>`): cron from `var.freshness_schedule`, UTC, retry 0, 60 s attempt deadline, `paused = var.schedule_paused` with `ignore_changes = [paused]`. It POSTs to the Cloud Run API to run `poc-dbt-runner-<env>` with the arguments `dbt run-operation freshness_check --target <env>`, as `sa-orchestrator`. No IAM, service account or Cloud Run resource is added. The micro-batch workflow description no longer mentions a freshness check. |
| `terraform/modules/micro_batch/variables.tf`, `outputs.tf` | New variable `freshness_schedule` (default `7-59/15 * * * *`) and output `freshness_scheduler_job_id`. |
| `terraform/env/micro_batch.tf` | New variable `freshness_schedule` passed to the module. No `dev.tfvars` change is needed. |
| `terraform/modules/workflows/variables.tf` | New `freshness_scheduler_jobs` (default `poc-freshness-dev`, `poc-freshness-int`) and `freshness_delay_seconds` (default 1200). |
| `terraform/modules/workflows/night_off.tf` | Night-off argument `scheduler_jobs` now also contains the freshness jobs; morning-on arguments carry `freshness_jobs` and `freshness_delay_seconds`. File formatted with `terraform fmt`. |
| `orchestration/micro_batch.workflow.yaml` | The `freshness` step (run-operation, 8-minute throttle query, `run_freshness` switch, `freshness_threshold_seconds`) is removed, so the workflow is the loader, `freshness_src` (warn-only `dbt source freshness`, writes no records) and the build. The G7 workflow change (try/except around `build_publish`, `init_build_status`, `fail_if_build_failed`) is removed too, because it is no longer needed. The header says where the check runs now. |
| `orchestration/night_off.workflow.yaml` | Default pause list also has `poc-freshness-dev` and `poc-freshness-int`; header explains why. |
| `orchestration/morning_on.workflow.yaml` | New stage 5: `wait_for_first_cycle` (default 1200 s) then `resume_freshness`, after the micro-batch and watchdog are resumed. New arguments `freshness_jobs` and `freshness_delay_seconds`. |
| `dbt/macros/freshness_check.sql` | Header comment only: who runs it now. |
| `scripts/ci/test_freshness_job.py` (new) | 14 tests, below. |
| `scripts/ci/test_micro_batch.py`, `scripts/ci/test_forced_failure.py` | The G7 adapters and the four G7 workflow tests are removed; the tests for the old `freshness` step and its throttle are replaced by one test that the micro-batch has no freshness step. |

**Tests added or changed**

| Group | What is checked |
|---|---|
| Job definition | Runs `poc-dbt-runner-<env>` (the job `terraform/env/dbt_runner.tf` creates) with `dbt run-operation freshness_check --target <env>`; retry 0; UTC; paused at creation and `ignore_changes = [paused]`; the module has no IAM, service account or Cloud Run job resource; `sa-orchestrator` already holds `run.developer` and `cloudscheduler.admin`; the env stack passes the schedule and the module outputs the job id. |
| Schedule | Default `7-59/15 * * * *` in the module and in the env stack = minutes 7, 22, 37, 52; each is at least 4 minutes (the micro-batch budget) after a micro-batch start (dev `*/15`, read from `dev.tfvars`). |
| Margin | A small model of the steady state (exports written in minutes 0–4, loader at the micro-batch start, checks at minute 7, 22, 37, 52) gives a worst age of **67 minutes**, so **8 minutes of margin** on the 75-minute promise. The same model with checks at the micro-batch minutes gives exactly 75 (no margin), which is why the job is offset. |
| Sole owner | No workflow file calls `freshness_check` with `run-operation`; the only place in `terraform/` that does is the new job in the `micro_batch` module; the micro-batch workflow has no `freshness` step, `run_freshness` or throttle. |
| Night-off | Default pause list contains both freshness jobs and still contains simulator, micro-batch (dev, int) and watchdog; Terraform concatenates `freshness_scheduler_jobs` into the night-off argument. |
| Morning-on | Order is simulator, 5-minute wait, micro-batch and watchdog, then the freshness wait, then the freshness jobs; they are not in the `delayed_jobs` default; the delay is at least 19 minutes (15 until the first micro-batch run starts plus 4 for its cycle), equals the Terraform default (1200), and Terraform passes both arguments. |
| Names and lists | The Terraform list equals the workflow defaults; job names follow `poc-freshness-<env>`. |

**Results**

| Run | Result |
|---|---|
| New file `test_freshness_job.py` | 14 passed. |
| Related suites (freshness job, micro-batch, forced failure, night-off order, freshness macro, watchdog and alerts, full-load workflow) | 110 passed. |
| All of `scripts/ci/` | 136 passed. |
| CI pytest scope (`orchestration/publish`, `loaders`, `apps`) | 99 passed. |
| `check_single_definition.py` | 0 problems. |
| `terraform fmt -check` on `modules/micro_batch`, `modules/workflows`, `env` (the CI format check) | Clean after formatting `night_off.tf`. |
| `terraform init -backend=false` and `terraform validate` on both modules, in a scratch copy equal to the repo | Both "Success! The configuration is valid." |
| Real `dbt parse` after the macro header edit | Parses. |
| Mutation checks (scratch copies): freshness dropped from the night-off list; cron without the offset; old micro-batch workflow with the freshness step; morning-on delay of 300 s; an IAM resource added to the module; the job calling another macro | Each is caught by the test meant for it (6 of 6). |

**Remaining gaps**

| # | Pri | Gap |
|---|---|---|
| S-1 | P1 | **Nothing is deployed.** The live project still has the micro-batch with its freshness step, no `poc-freshness-*` job, and the old night-off and morning-on workflows. The live behaviour in sections G and H is unchanged until deploy. |
| S-2 | P1 | **Merging to `main` applies Terraform.** `poc-infra-apply` runs on pushes, so merging would create the job (paused at creation, because `schedule_paused` defaults to true), update the two on/off workflows and the micro-batch workflow in one apply. It then has to be tested by hand and resumed with gcloud. Suggested order: apply; run the job once by hand (`gcloud scheduler jobs run poc-freshness-dev`) and read `ops_dev.freshness_result` and the log lines; check that the micro-batch no longer writes a `freshness` step; resume the job. |
| S-3 | P1 | **Live checks that only a deploy can answer.** That Cloud Scheduler accepts the cron `7-59/15 * * * *`; that the `:run` call with a `containerOverrides` body works as `sa-orchestrator` (the `run.developer` role should allow it, as the workflow's own call relies on the same permission, but it is not proven for the Scheduler path); that the new morning-on steps run (a morning-on run now lasts about 25 minutes longer). |
| S-4 | P2 | **Gap while deploying.** Between the apply and resuming the job, no freshness check runs anywhere. Today everything is paused anyway. |
| S-5 | P2 | **Cost and overlap.** The job starts the 2 CPU / 2 Gi dbt runner about 96 times a day. Runs can overlap the micro-batch in theory (different minutes, under 4 minutes), and several executions of the job may run in parallel without harm. Worth watching in the first days. |
| S-6 | P2 | **Docs still describe the old step.** `docs/poc2/runbook.md` line 374 (a `freshness` step failing in the micro-batch) and `docs/poc2/poc-e-execution-plan.md` line 200 (morning-on order). They describe the deployed state today and should be updated at deploy time. `dbt/seeds/entity_registry.yml` still calls the value `micro-batch`. |
| S-7 | P2 | **`pipeline_run_steps` has no `freshness` rows any more** after deploy. Nothing in the repo reads them besides the removed throttle; the job's own record is `freshness_result` and the Cloud Run job executions. |
| S-8 | P2 | **First-morning behaviour is a design estimate.** The 20-minute freshness delay and the CDC entities (promise 20 minutes) are reasoned, not observed. Watch the first morning-on after deploy for a false alert. |
| S-9 | P2 | Still open from G7: T-3 (integration run against a scratch raw dataset; the job would need an `ops_<target>` dataset), T-4 (email within 5 minutes), T-6 (held export), T-7 (24-hour soak), G-d (one source for the 65/75 values), G-e (CRM runbook text in the alert), G-f (define the allowed detection delay). |
| S-10 | P3 | `poc-freshness-int` is listed in the pause and resume lists but the int job does not exist yet; both workflows already treat a missing job as a warning. |

**Superseded or closed by G-b:** G-1 (nothing detects while the micro-batch is paused), G-2 (freshness skipped after a failed build) and R-4 in G7 (a failed CRM load skips freshness) are closed in the repo, because the check no longer runs inside the micro-batch. G-3 (detection delay) is unchanged: at most about 95 minutes after the last export (15-minute check interval plus the 5-minute alert window on top of 75). A planned night-off intentionally suspends DQ40, see G8.

### G10. G-a re-applied: the freshness check runs after a failed build (2026-12-03)

Local repo change only. **Not deployed.** Committed on branch `feat/poc-b-completion` (not merged). No GCP call, Scheduler job, IAM or Terraform change.

**Why it is in a different place than in G7.** While this was reverted, the micro-batch changed upstream (PR #25 merge): the freshness check no longer is a separate workflow step. The workflow starts one dbt runner job execution (`microbatch`) and passes `RUN_FRESHNESS_CHECK=true` when its own gate is open; `dbt/entrypoint.sh` then runs the build, `publish.py` and, last, `dbt run-operation freshness_check`. The old entrypoint exited as soon as `dbt build` or `publish.py` failed, so the check ran only after a clean build. That is the gap G-2 described, so the fix belongs in the entrypoint. The workflow logic did not need to change.

**What changed**

| File | Change |
|---|---|
| `dbt/entrypoint.sh` (`microbatch`) | After `dbt build`, `publish.py` and the artifact upload, the script works out the build's exit code (the dbt code if dbt failed, otherwise the publish code), runs the freshness check when `RUN_FRESHNESS_CHECK=true` whether or not the build worked, and then exits with the build's code. If the build was fine, a failing freshness check is the exit code, as before. A good run is unchanged: build, publish, upload, freshness, exit 0. The header comment says so. |
| `orchestration/micro_batch.workflow.yaml` | Header comment only: the check also runs when the build failed; the job then exits with the build's code. No step changed. |
| `scripts/ci/test_entrypoint_freshness.py` (new) | 10 tests that run the real `entrypoint.sh` with stand-ins for `dbt` and `python` (they log each call and exit with a chosen code). |

**Behaviour, by case** (as tested)

| Build | Publish | Freshness check | Job exit code | Check runs? |
|---|---|---|---|---|
| ok | ok | ok | 0 | yes (last) |
| ok | ok | fails (7) | 7 | yes |
| **fails (3)** | (skipped by publish) | ok | **3** | **yes (new)** |
| ok | **fails (5)** | ok | **5** | **yes (new)** |
| fails (3) | ok | fails (7) | 3 (the build's code wins) | yes |
| fails (3) | fails (5) | ok | 3 (dbt takes precedence) | yes |
| any | any | `RUN_FRESHNESS_CHECK` false or unset | the build's code | no |

Also tested: the extra `--vars` (E11) still go to `dbt build` only; the warn-only `dbt source freshness` still runs first and cannot stop the build or the check; publish still receives `--dbt-exit-code`.

**Results**

| Run | Result |
|---|---|
| New file `test_entrypoint_freshness.py` | 10 passed. |
| Related suites (micro-batch, forced failure, freshness macro, full-load workflow, night-off order, new tests) | 73 passed. |
| All of `scripts/ci/` | 116 passed (106 before, plus the 10 new). |
| CI pytest scope (`orchestration/publish`, `loaders`, `apps`) | 107 passed. |
| `bash -n dbt/entrypoint.sh`; `check_single_definition.py`; workflow YAML parse | All fine. |
| New tests against the old entrypoint | 3 fail (build fails, publish fails, build code wins). |
| New tests against three wrong versions (a freshness failure overriding the build code; the switch ignored; a failing check no longer failing the job) | Each is caught by one or two tests. |

**Remaining gaps**

| # | Pri | Gap |
|---|---|---|
| A-1 | P1 | **Not deployed.** The image is built from `dbt/` by `cloudbuild/deploy-dbt-runner.yaml` on pushes that touch `dbt/`, so the change goes live only when merged and deployed. Until then a failed build still skips the check in the live job. |
| A-2 | P2 | **The throttle record is not written after a failed build.** The workflow's `freshness` step logs SUCCESS (used by the 8-minute throttle) only after `build_publish` succeeds. When the build fails, the check ran in the container but no row is written, so the next run runs it again. That is harmless (a check that runs too often costs little), and I did not change the workflow because it cannot know whether the check itself succeeded. |
| A-3 | P2 | **If dbt cannot start at all** (for example the project does not parse), `dbt run-operation` cannot run either, so no check happens. The build failure alert still fires. |
| A-4 | P2 | **Only a stand-in test.** The tests prove the order of calls and exit codes with stubs. They do not run real dbt against BigQuery; a forced build failure (E11 style) after deploy would confirm it end to end. |
| A-5 | P2 | (The failed-CRM-load part is closed in the repo by H-e, section M: the cycle, including the freshness check, now runs after a loader failure.) G-1 (nothing runs while the micro-batch is paused), G-3 (detection delay) and a failed CRM load (`load_crm` stops the workflow before the dbt job starts, so the check is skipped; see H-6 and R-4) are still open. G-a does not cover the loader failure. |

## H. CRM loader execution schedule – review (2026-12-02)

Review only. No Scheduler job was enabled, paused or changed, and no code or configuration was changed. Everything below was read from the repo and the live project.

### H1. Approved architecture

| Source | What it says |
|---|---|
| POC B plan, task B3 | "Configure the dev micro-batch to start the loader and int to skip it (`run_crm_loader = false`)." |
| POC B document, 11.5 | The dev micro-batch starts the CRM loader on every run. The int micro-batch does not, because `raw_crm` is shared and the export must not be loaded a second time by int. |
| POC B document, B2 / 10.4 | An export folder is written every hour. |
| POC B document, 11.4 | The loader must be safe to run repeatedly (idempotent, verified by AT-20). |
| Loader design | Skips folders already LOADED, loads oldest first, stops at the first HELD folder. |

The approved design names **one** trigger for the loader: the dev micro-batch. It does not mention a separate hourly scheduler.

### H2. Current status

| Piece | Configuration | Live state |
|---|---|---|
| Export writer | `poc-simulator-tick`, every 5 minutes. Each tick writes this hour's export and any missing export of the previous 3 hours (`simulator/tick.py` lines 270–331). `CRM_BUCKET` is set on the job. | **PAUSED** |
| Trigger 1, approved: dev micro-batch | `poc-micro-batch-dev`, cron `*/15 * * * *` (`terraform/env/dev.tfvars`). The workflow step `load_crm` runs `poc-crm-loader` with `--bucket ... --prefix crm --project ...` when `POC_RUN_CRM_LOADER` is `true`. Live workflow: `POC_RUN_CRM_LOADER=true`, bucket set. Step has `warn_only: false`. | **PAUSED** |
| Trigger 2, not in the plan: `poc-crm-loader-hourly` | Cron `10 * * * *` (UTC), POST to the job's `:run` endpoint as `sa-orchestrator`, retry count 0, defined in `terraform/shared/crm_exports.tf` with `paused = true` and `ignore_changes = [paused]`. | **PAUSED** (never run: no execution started at minute 10) |
| Loader job | `poc-crm-loader`: 1 task, `max_retries = 0`, timeout 900 s, 1 CPU / 512 Mi. Reads no environment variables; arguments are passed by the caller. | n/a |
| int environment | `run_crm_loader` defaults to `false`. Only `terraform/env/dev.tfvars` exists. | No int scheduler or workflow job exists in the project, so "int skips the loader" is by default value only. |
| Overlap protection | Workflow step `single_run` ends a micro-batch run when an older execution of the same workflow is active. | Covers micro-batch runs only. |
| Night-off / morning-on | `poc-night-off` (ENABLED, 20:00 Mon–Fri) pauses `poc-simulator-tick`, `poc-micro-batch-dev`, `poc-micro-batch-int`, `poc-watchdog`. `poc-morning-on` (PAUSED) resumes the simulator, then micro-batch and watchdog. | `poc-crm-loader-hourly` is in neither list. |

Loader execution history (79 executions, 2026-11-27 to 2026-12-01 12:17 UTC): 74 started by `sa-orchestrator` at minutes :00, :15, :30 and :45, which matches the micro-batch and not the hourly job; 5 manual runs by people; 0 overlapping pairs; 2 failures, both manual runs on 11-27 that omitted `--bucket` (exit code 2, no failure since). The last run was 2026-12-01 12:17.

### H3. Findings

| # | Pri | Finding | Evidence |
|---|---|---|---|
| H-1 | P1 | **Duplicate trigger (resolved in the repo by H-a, section K; the live job goes at the next apply).** Two callers can start the loader: the micro-batch (every 15 minutes) and `poc-crm-loader-hourly` (minute 10). The plan has only the first. If someone resumes the hourly job while the micro-batch is active, both run. | `crm_exports.tf` lines 5–8 and 120–145; `micro_batch.workflow.yaml` `load_crm`. |
| H-2 | P1 | **No lock between loaders (fixed in the repo by H-b, section L; not deployed).** The loader reads `load_log` at start, then validates and loads each folder. Two runs at once can both see a folder as not loaded and both load it, doubling its rows in the landing tables. The Terraform comment says so: "there is no lock yet". The workflow `single_run` guard does not protect against the hourly job or a manual run. | `crm_exports.tf` lines 8–9; `crm_loader.py` `run()`; 5 manual executions in history. |
| H-3 | P1 | **The loader is not running at all.** Every trigger is paused and the export writer is paused, so no new export or load since 2026-12-01. This is the cause of the stale CRM data in section G. | Live scheduler states. |
| H-4 | P2 | **The hourly job is outside the on/off cycle.** If it is ever enabled it keeps running at night and at weekends, and morning-on does not resume it. `ignore_changes = [paused]` means Terraform will not correct its state either. | `night_off.workflow.yaml` line 34; `morning_on.workflow.yaml` lines 33–34. |
| H-5 | P2 | **Cadence does not match the export.** Exports are hourly, the micro-batch runs the loader every 15 minutes, so about three of four runs find nothing new. Harmless in cost, but it adds executions and log noise, and the latency from export to load is up to 15 minutes (this feeds DQ40). | History: 74 orchestrator-started runs between 11-27 and 12-01 (about 3 days of activity), against one export per hour. |
| H-6 | P2 | **A loader failure stops the whole micro-batch (resolved in the repo by H-e, section M; not deployed).** `load_crm` has `warn_only: false`; exit 1 (a FAILED folder) or a start error raises and ends the workflow before the dbt build and publish. One bad CRM folder can then block unrelated CDC and alert processing. A HELD export exits 0 and does not. | `micro_batch.workflow.yaml` lines 146–155. |
| H-7 | P2 | **Two owners for two triggers.** The hourly job and the loader job live in `terraform/shared`; the micro-batch trigger and its `run_crm_loader` flag live in `terraform/env`. Nothing ties the two together, so they can drift. | File locations. |
| H-8 | P2 | **int is not realised.** The rule "int skips the loader" is only a default value. No int scheduler exists and there is no `int.tfvars`, so nothing proves it. | `terraform/env/` listing; live scheduler list. |
| H-9 | P3 | **Manual runs need care.** Two manual runs on 11-27 failed because `--bucket` was missing, since the job takes all settings as arguments. `--approve` is also run by hand through the same job. | History; `crm_exports.tf` line 6. |
| H-10 | P3 | **Catch-up creates a burst.** After a pause the simulator writes up to 4 exports (this hour and 3 previous) in one tick, and the loader then loads them oldest first in one run. Fine for the loader, but the change-size guard compares each with the one before, and a long pause makes the first catch-up export differ more. | `simulator/tick.py` `CRM_CATCHUP_HOURS = 3`. |

### H4. Pending changes (not made, and no Scheduler job touched)

| # | Pri | Where | Change |
|---|---|---|---|
| H-a | P1 | **DONE 2026-12-03 in the repo, not applied (section K).** Decision, then `terraform/shared/crm_exports.tf` | Decide the single trigger. Recommended: the dev micro-batch, as approved. Then remove `poc-crm-loader-hourly`, or keep it only as a documented standby that is never enabled while the micro-batch loader step is on. |
| H-b | P1 | `loaders/crm/crm_loader.py` | **DONE 2026-12-03 in the repo, not deployed (section L).** Add a lock so only one loader runs at a time (for example, a lock row in `raw_crm.load_log` or a lock object in the bucket) and a second start exits cleanly. Closes H-2 whatever the triggers are. |
| H-c | P1 | Decision | Decide when to resume `poc-simulator-tick` and `poc-micro-batch-dev`, and in which order (exports before loader), so DQ40 and AT-20/AT-21 run on live data. |
| H-d | P2 | `orchestration/night_off.workflow.yaml`, `morning_on.workflow.yaml` | If the hourly job is kept, add it to both lists. |
| H-e | P2 | `orchestration/micro_batch.workflow.yaml` | **DONE 2026-12-03 in the repo, not deployed (section M).** Decide whether a failed loader should stop the build (H-6). If not, run the loader step with `warn_only: true` and rely on the alert. |
| H-f | P2 | `terraform/env/` | Add `int.tfvars` (or a variable check) that sets `run_crm_loader = false` explicitly, when int is created. |
| H-g | P3 | `terraform/modules/micro_batch/main.tf` | Optional: run the loader step only at minute 0–14 of each hour, or keep every 15 minutes and accept H-5. |
| H-h | P3 | `loaders/crm/README.md` | Document the manual run command with all arguments and the `--approve` form. |

### H5. Test requirements

| # | Pri | Test |
|---|---|---|
| S-1 | P1 | Structure test in `scripts/ci/`: exactly one enabled trigger path for the loader per environment (micro-batch step on in dev, off in int), and a failing test if both the micro-batch step and an hourly job are configured to run. |
| S-2 | P1 | Concurrency test (scratch dataset): two loader processes started at the same time on one new export load it once (needs H-b). **Done with in-memory fakes and real threads (section L); the run against BigQuery itself is still open (L-1).** |
| S-3 | P2 | **Done 2026-12-03 (section M, `test_micro_batch_loader.py`).** Workflow test: `load_crm` is skipped when `run_crm_loader` is false, fails the workflow when the loader exits non-zero (or does not, after H-e), and runs before `build_publish`. Part exists in `test_micro_batch.py`. |
| S-4 | P2 | Night-off and morning-on lists contain every scheduler job that starts the loader or the exporter. |
| S-5 | P2 | Soak check after resuming (H-c): exports every hour, each loaded within 15 minutes, no duplicate `export_ts` in the landing tables, no overlapping executions. |

### H6. Recommendations

1. Keep the approved design: the dev micro-batch is the only loader trigger. Remove or clearly retire `poc-crm-loader-hourly` (H-a), because it duplicates the approved trigger and nothing protects against both running.
2. Add the loader lock (H-b) whichever way H-a is decided. Manual runs and `--approve` can overlap with scheduled runs even with a single scheduler.
3. Decide how the pipeline is restarted (H-c): `poc-simulator-tick` first so an export exists, then `poc-micro-batch-dev`. Until then raw CRM data is stale and DQ40 detects nothing (section G).
4. Decide whether a failed CRM folder should block the whole micro-batch (H-e).
5. When int is created, set `run_crm_loader = false` explicitly and add S-1 so the rule is tested.

## I. DQ42 severity fix, A1 and A2 (2026-12-03)

Local repo change only. **Not deployed.** Committed on branch `feat/poc-b-completion` (not merged). No GCP call, no alert policy, Terraform, IAM or Scheduler change.

**The problem (from the AT-21 review).** The loader printed the held-export event as `{"event": "crm_guard_tripped", ...}` with no `severity`. The log metric `crm_guard_tripped` counts only `jsonPayload.event="crm_guard_tripped" AND severity>=ERROR`, and Cloud Run logs a JSON line without a `severity` key at DEFAULT severity. So a held export would not have been counted and the alert would not have fired. The dbt freshness check already sets `severity: ERROR`, and its breaches reached the same alert chain in the live project (section G2), which is the evidence that Cloud Run maps the key as expected.

**What changed**

| File | Change |
|---|---|
| `loaders/crm/crm_loader.py` | New pure function `guard_event(export_name, ratio)` that returns `{"severity": "ERROR", "event": "crm_guard_tripped", "export_ts": ..., "change_ratio": ...}`. `run()` prints `json.dumps(guard_event(name, ratio))` instead of the inline dict. Nothing else changed: the threshold, the hold, the plain-text hold line, `--approve` and the log row are as before. The line now printed is `{"severity": "ERROR", "event": "crm_guard_tripped", "export_ts": "20261130T070000Z", "change_ratio": 0.5098}`. |
| `loaders/crm/tests/test_run.py` | 6 new tests (below). |

**Tests added (6)**

| Test | What it proves |
|---|---|
| `test_the_guard_event_is_an_error_with_the_fields_the_alert_needs` | The event has severity ERROR, the event name, the export timestamp and the ratio rounded to 4 places. |
| `test_a_held_export_prints_one_error_event_and_the_plain_hold_line` | A real `run()` that holds an export prints exactly one JSON line (the event) and still prints the readable HELD line. |
| `test_the_event_printed_by_run_is_counted_by_the_alert_metric` | The line `run()` prints satisfies the metric's own filter. The test reads `terraform/modules/monitoring/main.tf`, checks the filter text (`jsonPayload.event="${each.key}" AND severity>=ERROR`) and applies it to the printed line. |
| `test_without_a_severity_the_event_would_not_be_counted` | The old line (no severity) is not counted, the fixed line is. This documents the bug. |
| `test_only_the_guard_event_is_a_json_line_so_nothing_else_counts_toward_the_alert` | A normal load prints no JSON line. |
| `test_an_approved_export_loads_without_raising_the_event_again` | A released (approved) export loads and prints no event. |

**Results**

| Run | Result |
|---|---|
| Loader tests | 31 passed (25 before, plus the 6 new). |
| All of `scripts/ci/` (includes the alert and monitoring checks) | 116 passed. |
| CI pytest scope (`orchestration/publish`, `loaders`, `apps`) | 113 passed. |
| `check_single_definition.py` | 0 problems. |
| New tests against the old loader (from git) | 3 fail. |
| New tests against severity WARNING, an event-name typo, the event not printed, and a loosened metric filter | Each caught by 2 or 3 tests. |

**DQ42 status after this change**

| Part | Status |
|---|---|
| Guard, hold, no rows loaded, later exports wait, approve and release | Done and tested (unit tests, plus the by-hand run in AT-21). |
| Event carries severity ERROR so the metric counts it | **Done in the repo (this section).** |
| Deployed | **No.** The loader image is built from `loaders/crm/` by `cloudbuild/deploy-crm-loader.yaml` on a push, so the live job still prints the old line until merged and deployed. |
| Alert and email within 5 minutes proven end to end (B3) | **Not yet.** Needs the fixed loader deployed and a held export on the live loader, which would email the real team address. |
| Runbook SQL in the alert text (A3) | Open. It still uses columns that do not exist in `raw_crm.load_log`. Fixing it is a Terraform change to the monitoring module. |
| Extra HELD row from `--approve` (A4) | Open (P2). |
| Automated AT-21 chain test and DQ42 as a named dbt/CI check (B2, B5) | Open. |
| Loader scheduler and micro-batch | Still paused in the live project, so nothing runs the guard on live data. |


## J. DQ42: runbook fix (A3), AT-21 automation (B2) and DQ42 as CI checks (B5) (2026-12-03)

Local repo changes only. **Not deployed.** Committed on branch `feat/poc-b-completion` (not merged). Nothing was applied in GCP. The only live access was two read-only things: a BigQuery **dry run** of the new runbook SQL (validates the columns, executes nothing) and read-only IAM and job lookups for the B3 plan. Order followed: A3, B2, B5, then the B3 plan (not executed).

### J1. A3: the alert runbook text

**Problem.** The text of the "a CRM export was held" alert (`terraform/modules/monitoring/main.tf`) had two errors that would send an on-call person the wrong way: the SQL used columns that do not exist (`changed_pct`, `row_count`, `loaded_at`; the table has `change_ratio`, `account_rows`, `logged_at`), and the approve command passed only `--approve`, but the loader requires `--bucket`, so the job would exit with code 2. It also never said that approving only releases an export and that the loader has to run again.

**What changed** (the documentation string of `crm_guard_tripped` only; no resource, filter, threshold or channel changed)

| Step | Before | After |
|---|---|---|
| 1. Find the held export | `SELECT folder, changed_pct, row_count, loaded_at ... WHERE status = 'HELD'` (fails) | Reads the newest row of each export (the state of an export), project-qualified, only `HELD` and not approved, with `change_ratio`, `folder`, `error_message`, `logged_at` and a ready-made `approve_with` value in the loader's own timestamp format (`FORMAT_TIMESTAMP('%Y%m%dT%H%M%SZ', export_ts)`). |
| 3. Approve | `--args="--approve,export_ts=<timestamp>"` | `--args="--bucket,<project>-crm-exports,--prefix,crm,--project,<project>,--approve,export_ts=<approve_with>"` with `--region` and `--project` set. |
| 4. (new) Load it | missing | Run the job again with its own arguments (the next micro-batch run also does it). |
| 5. Data error | "ask Dev 3" | Same, plus "do not approve it: later exports keep waiting". |

The text interpolates only `${var.project_id}` (an existing module variable).

**Verification**

| Check | Result |
|---|---|
| BigQuery **dry run** of the new SQL against the live `raw_crm.load_log` | "Query successfully validated". Nothing executed. |
| The same dry run for the old SQL | Fails: `Unrecognized name: changed_pct`. |
| `terraform fmt -check` and `terraform validate` (module copied to a scratch folder, initialised there) | Clean; "The configuration is valid." |

**Not applied.** The text reaches the live alert policy only through the normal Terraform apply.

### J2. B2: AT-21 as an automated test

New file `loaders/crm/tests/test_at21_chain.py` (4 tests). Only GCS and BigQuery are in-memory fakes. Everything between them is the real loader code: folder discovery, the manifest-last rule, the MD5 and size checks, the CSV checks, the change ratio computed from real `account.csv` files, the guard, the HELD stop, the approval, and the load. The exports are real CSV files with 100 accounts, so "n changed accounts" is exactly n percent.

| Test | What it covers |
|---|---|
| `test_the_change_size_guard_from_export_files_to_load_log` | The whole sequence: first export loads (no ratio); **0%** (0.00), **49%** (0.49) and **exactly 50%** (0.50) load; **51%** is HELD with no landing rows, no load job started, one `crm_guard_tripped` ERROR event with the right ratio, and a log row that names the `--approve` command; a re-run neither loads nor raises the event again; a **60%** export that arrives behind it waits (not logged, not loaded); `--approve` releases the 51% export but loads nothing by itself; the next run loads it (approved, no new event) and then measures the 60% export against it: HELD with its own event; approve and run loads it; a final run loads nothing twice (6 exports, 3 files each, once). |
| `test_the_guard_compares_with_the_last_loaded_export_not_the_held_one` | After a held export is approved and loaded it is the new baseline: the next export with 5 changed accounts shows 0.05 and loads. Against the older baseline the same file would show 0.51 and be held. |
| `test_an_export_after_a_held_one_in_the_same_run_is_not_looked_at` | A catch-up run that finds the 51% and the 60% export together holds the first and stops: the second is not measured, logged or loaded and raises no event. |
| `test_an_export_without_its_manifest_is_not_loaded_yet` | The manifest-last rule: a folder without its manifest is ignored until the manifest appears. |

**Do the tests catch a broken guard?** Run against copies of the loader with a deliberate fault (scratch folder): threshold 0.4; `>=` instead of `>` (exactly 50% held); guard disabled; approval ignored; a held export no longer stopping later ones in the same run. All five are caught. The last one was **not** caught by my first version of the tests (my sequence never had two exports in one run), which is why the same-run test exists.

### J3. B5: how DQ42 is represented as an automated check (decision)

**Decision: DQ42 stays in the loader and is checked in CI. It is not a dbt test.**

| Reason | Detail |
|---|---|
| The plan puts it outside dbt | The detailed plan names `poc-crm-loader (B5)` as DQ42's place, and the POC C validation guide lists "OUTSIDE dbt: DQ39 (daily full load), DQ42 (CRM loader)". The planned test hook is `crm-export --big-change`. |
| A dbt test on `load_log` would act too late | The guard has to hold the export **before** it is loaded. A dbt test runs after loading and can only report. |
| It would put a loader concern into every micro-batch build | All singular tests run in `dbt build`; an error-level one could stop publishing. A warning-level audit of `load_log` ("a LOADED export above 0.5 without approval") is possible later as a defence in depth, but it is a pipeline behaviour change and I did not add it. |

New file `scripts/ci/test_dq42.py` (16 tests) is the named CI representation of DQ42:

| Group | Tests |
|---|---|
| Runbook SQL (A3) | Uses only columns that exist in `load_log` (read from `create_raw_crm.py`); the old names are shown to be rejected; reads the newest row per export, names the project, and shows `approve_with` in the loader's own format. |
| Runbook commands (A3) | The approve command passes every argument the loader requires (read from its `argparse`: `--bucket`), with the real bucket naming, prefix `crm` and project; the job name, bucket, prefix and region match `terraform/shared`; a second command loads the released export with the job's own arguments; the alert text interpolates only the project. |
| Contract (B5) | The threshold is 0.5 and the hold is strictly above it (None, 0, 0.49, 0.5 pass; 0.5001 and 0.6 hold); the `load_log` documentation states the same threshold; the loader's event name is the one the log metric and alert policy listen for. |
| Simulator hook | Measured with the loader's own functions on real simulator output: normal hourly exports are **never** held (measured 0.09 to 0.16 of accounts changed, 3 seeds) and `--big-change` exports **always** trip the guard (0.585 to 0.64, 3 seeds). |

Faults injected in scratch copies and caught: the old alert text; an approve command without `--bucket`; a SQL column that does not exist; threshold 0.4; the simulator's big change weakened to 30%; an event name that no longer matches the alert.

### J4. Results

| Run | Result |
|---|---|
| Loader tests | 35 passed (31 before, plus 4). |
| All of `scripts/ci/` | 132 passed (116 before, plus 16). Includes the existing alert and monitoring tests. |
| CI pytest scope (`orchestration/publish`, `loaders`, `apps`) | 117 passed. |
| Simulator CRM tests | 25 passed. |
| `check_single_definition.py`; `terraform fmt -check` on the monitoring module | 0 problems; clean. |

**Modified or added files**

| File | Change |
|---|---|
| `terraform/modules/monitoring/main.tf` | Documentation text of the `crm_guard_tripped` policy (A3). |
| `loaders/crm/tests/test_at21_chain.py` (new) | B2. |
| `scripts/ci/test_dq42.py` (new) | A3 checks and B5. |
| `docs/poc2/POC-B-pending-changes.md` | This section. |

### J5. B3: live alert verification (plan only, nothing executed, waiting for your approval)

What is still unproven is the live chain: the deployed loader prints the line, Cloud Run logs it at ERROR, the metric counts it, the policy opens an incident, and the email arrives within 5 minutes. Facts found read-only:

| Fact | Consequence |
|---|---|
| The loader job runs the **old image** (`crm-loader:606156e...`); the severity fix (section I) is not deployed. | The fix has to be merged and deployed by the normal pipeline (`cloudbuild/deploy-crm-loader.yaml`) before a real test can pass. |
| `sa-crm-loader` already has project-level `roles/bigquery.dataEditor` and `roles/bigquery.jobUser`, plus read access to the exports bucket. | A scratch dataset and a scratch bucket prefix can be used with the **real job and no IAM change**. |
| The job takes all its settings as arguments, and `gcloud run jobs execute --args` replaces them for one execution only. | The test can point the real job at scratch data and leave the job definition and live data alone. |
| The freshness alert chain already works live (its ERROR lines were counted and opened incidents, section G2). | The log-to-incident part is known to work for another event; what is unproven is this event from this job. |

**Proposed controlled test** (needs your approval; it sends **one real alert email** to the team address, so the team should be told first)

| Step | Action | Touches |
|---|---|---|
| 0 | Merge and deploy the loader fix through the normal pipeline. You or the team do this. | Live loader image |
| 1 | `python loaders/crm/create_raw_crm.py --project gks-datalake-poc2-dev --dataset raw_crm_alert_test` | New scratch dataset |
| 2 | Generate two exports locally (a baseline and a 60% change, as in AT-21) and upload them, manifest last, to `gs://gks-datalake-poc2-dev-crm-exports/crm_alert_test/export_ts=.../` | New scratch prefix |
| 3 | `gcloud run jobs execute poc-crm-loader --region=us-central1 --project=gks-datalake-poc2-dev --wait --args="--bucket,gks-datalake-poc2-dev-crm-exports,--prefix,crm_alert_test,--project,gks-datalake-poc2-dev,--dataset,raw_crm_alert_test"` on the baseline: loads, no alert. | Scratch only |
| 4 | Upload the 60% export and run the same command again: HELD, the event is logged. | Scratch only, **one alert email** |
| 5 | Evidence: `gcloud logging read` for the `crm_guard_tripped` entry (time, severity ERROR, resource type `cloud_run_job`); the metric count; the incident open and close times (`gcloud monitoring alerts list`); a person confirms when the email arrived. Pass: email within 5 minutes of the log entry. | Read only |
| 6 | After you review, remove `raw_crm_alert_test` and the `crm_alert_test/` objects (separate approval). | Scratch only |

Live `raw_crm`, the `crm/` prefix, schedulers, IAM and alert policies are not touched. A lighter option that needs no deploy is to write one synthetic ERROR entry shaped like the loader's event into Cloud Logging with `gcloud logging write` (resource type `cloud_run_job`). It exercises only the second half of the chain (metric, policy, email) and also sends one email. I recommend the real-job test above after the deploy, because it covers the whole chain.

### J6. Remaining gaps for DQ42

| # | Pri | Gap |
|---|---|---|
| J-1 | P1 | The loader fix (section I) and the new runbook text (A3) are not deployed or applied. The text needs a Terraform apply. |
| J-2 | P1 | B3 (live alert and email within 5 minutes) is not proven: plan in J5, waiting for approval and for the deploy. |
| J-3 | P2 | A4: `--approve` still writes an extra HELD row with a NULL ratio. The new runbook SQL filters `NOT approved`, so it behaves correctly, but the log is harder to read. |
| J-4 | P2 | The loader scheduler and the micro-batch are paused, so nothing runs the guard on live data. |
| J-5 | P3 | The B2 test uses in-memory fakes for GCS and BigQuery. It proves the loader logic and the load_log contents, not the real BigQuery load jobs. The by-hand run of 2026-12-02 covered those. |
| J-6 | P3 | An optional warning-level dbt audit of `load_log` (a LOADED export above 0.5 without approval) was not added; see J3. |


## K. H-a: the separate CRM loader scheduler is removed from Terraform (2026-12-03)

Local repo changes only. **Not applied.** Committed on branch `feat/poc-b-completion` (not merged). I ran no `terraform apply`, plan against the live state or destroy. The live Scheduler job `poc-crm-loader-hourly` was not touched: it is still PAUSED and still exists. No IAM, deployment configuration or other resource was changed. Live access was read-only (workflow settings, the scheduler list, and the arguments of the latest loader execution).

### K1. What changed

| File | Change |
|---|---|
| `terraform/shared/crm_exports.tf` | The resource `google_cloud_scheduler_job.crm_loader_hourly` (`poc-crm-loader-hourly`, cron `10 * * * *`, paused at creation) is **removed**. The header comment now says that the micro-batch workflow is the one trigger, that it passes the same arguments as the job's defaults, that the hourly job used to exist and was removed (H-a), and that there is still no lock. The comment on the job-level `run.invoker` binding says it was added for the removed scheduler and is kept for now. |
| `docs/poc2/cicd-monorepo-plan.md` | Line 73: the hourly job is described as removed from Terraform and deleted by the next apply, and the micro-batch as the only loader trigger. Line 347: "The micro-batch workflow runs it" (was "The hourly scheduler or workflow runs it"). |
| `scripts/ci/test_crm_loader_trigger.py` (new) | 12 tests (K3). |

Nothing else in Terraform, the workflows or the tests referenced the hourly job (searched the whole repo; the only other mentions are in this file). The night-off and morning-on lists never contained it.

### K2. Kept on purpose

| Item | Why |
|---|---|
| `google_cloud_run_v2_job_iam_member.orchestrator_runs_crm_loader` (job-level `run.invoker` for `sa-orchestrator`) | Added for the removed scheduler, and nothing in Terraform uses it now. The micro-batch needs no job-level binding because `sa-orchestrator` already has the project-level `roles/run.developer`. You asked for no IAM change, so it stays; removing it is a separate decision. |
| The `poc-micro-batch-dev` scheduler, the workflow, the loader job definition | Unchanged. |
| The unused module `terraform/modules/run_jobs` | Not part of H-a. It contains an optional second definition of `poc-crm-loader` (guarded by `create_crm_loader`), but no stack calls the module, so it creates nothing. See K5, gap K-4. |

### K3. Verification that the micro-batch still calls the loader correctly

| Check | Result |
|---|---|
| `poc-micro-batch-dev` is the only trigger of the loader | Tests: no `google_cloud_scheduler_job` in the repo mentions the loader (the scan does find the scheduler jobs that exist); `crm_exports.tf` defines the loader job and no scheduler; only `micro_batch.workflow.yaml` mentions `poc-crm-loader` among the workflows; night-off and morning-on do not. |
| The arguments are right, end to end | Tests follow the values from `terraform/env/dev.tfvars` (`run_crm_loader = true`, `crm_bucket = gks-datalake-poc2-dev-crm-exports`) through `env/micro_batch.tf` and the module's workflow environment variables (`POC_RUN_CRM_LOADER`, `POC_CRM_BUCKET`) to the workflow, whose step `load_crm` calls job `poc-crm-loader` with `["--bucket", crm_bucket, "--prefix", crm_prefix, "--project", project_id]` and `warn_only: false`. The bucket equals `<project>-crm-exports` (the bucket the loader reads), the prefix default is `crm` (also the simulator's prefix), and the three flags, in order, equal the loader job's own default arguments in `crm_exports.tf`. |
| int does not run the loader | `run_crm_loader` defaults to false in the env stack and the module. |
| **Live, read-only** | The deployed workflow has `POC_RUN_CRM_LOADER=true` and `POC_CRM_BUCKET=gks-datalake-poc2-dev-crm-exports`. The latest loader execution (started by `sa-orchestrator`, 2026-12-03 04:43 UTC) ran with `--bucket gks-datalake-poc2-dev-crm-exports --prefix crm --project gks-datalake-poc2-dev`, exactly as above. `poc-micro-batch-dev` is PAUSED (`*/15 * * * *`) and targets the micro-batch workflow. |

**The 12 tests:** no scheduler job starts the loader; the hourly job is gone (no resource name, no job name); `crm_exports.tf` has no scheduler job; only the micro-batch workflow starts the loader; the loader job is created only by the shared stack; the job-level binding is still there; dev turns the loader on and names the right bucket; Terraform hands the flag and the bucket to the workflow; the workflow calls the job with bucket, prefix and project; what the micro-batch passes equals the job defaults; the simulator writes the prefix the loader reads; int does not run the loader by default.

### K4. Validation results

| Run | Result |
|---|---|
| New tests | 12 passed. |
| All of `scripts/ci/` | 144 passed (132 before, plus 12). |
| CI pytest scope (`orchestration/publish`, `loaders`, `apps`) | 117 passed. |
| Micro-batch, night-off, forced-failure and DQ42 tests | 46 passed. |
| `check_single_definition.py` | 0 problems. |
| `terraform fmt -check -recursive` on `shared`, `env`, `modules` | Clean. |
| `terraform init -backend=false` and `terraform validate` on the **whole shared stack**, in a scratch copy equal to the repo (so any leftover reference to the removed resource would fail) | "Success! The configuration is valid." |
| Faults injected in scratch copies: the old `crm_exports.tf` with the hourly job; a different dev bucket; a different workflow prefix; a wrong project in the workflow arguments; a differently named scheduler job that runs the loader; the `run_jobs` module wired into a stack; int defaulting to `true` | Each caught by the test meant for it (7 of 7). |

### K5. What happens at deploy, and remaining gaps

| # | Pri | Item |
|---|---|---|
| K-1 | P1 | **The live job is deleted by the next apply.** The Terraform state still holds `crm_loader_hourly`. When this change goes through the normal pipeline (`poc-infra-apply` on `main`), the plan will show one **destroy** of `google_cloud_scheduler_job.crm_loader_hourly`. That is intended, and it is a paused job that has never run, but check the plan shows exactly that destroy and nothing unexpected. I did not run a plan. |
| K-2 | P1 | **The pull request carries other local changes too.** The working tree also holds the DQ42 runbook text (A3, a Terraform change to the monitoring module, which the same apply would update), the loader severity fix, the dbt entrypoint change, the CI single-definition work and new tests. Review the plan for those as well, or split the pull request. |
| K-3 | P1 | **Lock added in the repo (H-b, section L), not deployed.** Before: no lock (H-b). With one scheduled trigger, a manual run or an `--approve` run can still overlap a micro-batch run and double an export. The lock is not done. |
| K-4 | P3 | **Orphan module.** `terraform/modules/run_jobs` has an optional second definition of `poc-crm-loader` and no caller. A new test fails if someone wires the module in, so it cannot silently conflict. Removing or fixing the module is a separate cleanup. |
| K-5 | P2 | **The orphaned IAM binding** (job-level `run.invoker`) stays until you decide to remove it. |
| K-6 | P2 | **Nothing runs the loader right now.** `poc-micro-batch-dev` and the simulator tick are paused, so the single approved trigger is configured correctly but idle (H-c is the restart decision). |
| K-7 | P2 | The other H gaps are unchanged: the loader failure stops the whole micro-batch (H-6, H-e), the 15-minute cadence against hourly exports (H-5), int is not created (H-8). |


## L. H-b: the loader lock (2026-12-03)

Local code changes only. **Not deployed.** Committed on branch `feat/poc-b-completion` (not merged). No GCP resource, IAM, Scheduler or Terraform change, and no shared production data read or written by the tests. The only live access was **dry runs** of the lock SQL (validate, execute nothing, create nothing).

### L1. The design, and why this mechanism

| Question | Answer |
|---|---|
| What was available? | The loader job runs as `sa-crm-loader`. Terraform gives it **read-only** access to the exports bucket (`objectViewer`), dataset-level **Data Editor** on `raw_crm` (`terraform/modules/service_accounts/main.tf`) and project-level BigQuery `jobUser`. It already writes `raw_crm` (the landing tables and `load_log`). |
| Why not a GCS lock object? | The natural atomic primitive is creating an object only if it does not exist (generation match 0). That needs object-create rights on a bucket, which `sa-crm-loader` does not have, so it would need an **IAM change**, which is out of scope. |
| Why not Firestore, Cloud SQL or Redis? | None is part of this loader's architecture or permissions. A new service would be a Terraform and IAM change. |
| Chosen: a **BigQuery lock row** | One row in a new table `raw_crm.load_lock` (columns `lock_name`, `holder`, `acquired_at`, `expires_at`). Inside the existing dataset and rights: no IAM, Terraform or Scheduler change. |
| Why is it atomic? | The lock is taken with **one `MERGE` statement**: `WHEN MATCHED AND (holder IS NULL OR expires_at <= CURRENT_TIMESTAMP()) THEN UPDATE ... WHEN NOT MATCHED THEN INSERT`. BigQuery runs DML on one table as serializable transactions and fails the later of two colliding statements with "could not serialize access". The statement changes **1 row for the winner and 0 rows for the loser**, and the loader trusts only that count. Time comes from `CURRENT_TIMESTAMP()` on the server, so there is no client clock skew. |

### L2. How it works

| Step | Behaviour |
|---|---|
| Start | `run()` first takes the lock, before it reads `load_log` or lists any folder. The table is created if it is missing (`get_table`, then `create_table(exists_ok=True)`, so two loaders creating it at once is safe). |
| Another loader holds it | This run exits **0** with a WARNING `crm_loader_busy` event and loads nothing. The micro-batch carries on with the data already loaded. It is not an alert: only `crm_guard_tripped` and the freshness and watchdog events feed alert policies. |
| Collision in BigQuery | A "could not serialize access" error is retried up to 3 times with a short pause. If it still collides the run counts as "not obtained" and steps aside. Any other BigQuery error is raised. |
| During the run | Before each export it processes, the run renews the lock (`UPDATE ... WHERE holder = me AND expires_at > now`). Skipped (already loaded) and held folders do not renew. If the renewal fails or finds the lock gone, the run stops before the next export with an ERROR `crm_loader_lock_lost`, exit 1. |
| End | The lock is released in a `finally` block, on every way out: success, a held export, a failed folder, an unexpected exception, and SIGTERM. `main()` turns SIGTERM (a Cloud Run timeout or a cancel) into `SystemExit`, which the `finally` handles. A release only changes the row if this run is still the holder, and it never raises: a failed release logs a WARNING and the lock frees itself by expiry. |
| Stale locks | Every lock expires `LOCK_TTL_SECONDS` = **960 s** after it was taken or last renewed. The Cloud Run job is killed at 900 s (`terraform/shared/crm_exports.tf`), so a live loader can never lose its lock to expiry, and a loader that was killed leaves it for at most about 16 minutes (one micro-batch cycle). The next loader takes over an expired lock (WARNING `crm_loader_stale_lock_taken`, naming the previous holder). |
| Lock cannot be used | If the table or the statements fail, the loader **fails closed**: exit 1, ERROR `crm_loader_lock_unavailable`, nothing loaded. Without the lock, exclusivity cannot be guaranteed. |
| `--approve` | It does not take the lock. It writes one log row for an export that is already HELD and loads nothing, so an operator can approve while a loader runs. |
| Holder name | `<Cloud Run execution>:<8 random hex>` (`local:...` outside Cloud Run). Unique per run. |
| Kept as a second line of defence | The existing per-export duplicate protection (delete leftover rows, count rows after loading). |

### L3. Modified and added files

| File | Change |
|---|---|
| `loaders/crm/crm_loader.py` | Lock constants; `new_holder`, `lock_event`, `terminate`; `Warehouse.ensure_lock_table`, `acquire_lock`, `renew_lock`, `release_lock`, `lock_info`; `run()` now takes the lock, then calls `process_exports()` (the previous loop, moved unchanged except for one `keep_lock` call) inside `try/finally`; `keep_lock`, `release_lock`; SIGTERM handler in `main()`; docstring. |
| `loaders/crm/create_raw_crm.py` | New table definition `load_lock`, so `create_raw_crm.py` creates it too. |
| `loaders/crm/README.md` | A section on the lock, five new rows in the "when something is not normal" table, and the old "do not run by hand" advice replaced. |
| `loaders/crm/tests/test_lock.py` (new) | 26 tests (L4). |
| `loaders/crm/tests/fake_lock.py` (new) | In-memory lock stand-in with an atomic step, an injectable clock and failure injection. |
| `loaders/crm/tests/test_run.py`, `test_at21_chain.py` | Their fake warehouses now include the lock stand-in (a one-line change each), so the existing flows run under the lock. |
| `scripts/ci/test_crm_loader_lock.py` (new) | 7 contract tests (L4). |
| `docs/poc2/POC-B-pending-changes.md` | This section. |

The Dockerfile already copies both files that changed, so the image needs no change. `google.api_core` (used for the error classes) comes with `google-cloud-bigquery`.

### L4. Tests

| Group | Tests (all in `loaders/crm/tests/test_lock.py` unless noted) |
|---|---|
| **Concurrent executions** (real threads) | A loader started while another is frozen in the middle of a load exits 0 without starting any load, logs one `crm_loader_busy` naming the holder, never renews or releases, and the first loader then finishes: the export is loaded once and the lock is free. Eight loaders released by a barrier at the same moment never overlap (a counter of loaders working at once never exceeds 1), every export is loaded exactly once, and each loader either worked or stepped aside. The lock is taken before anything is read. Each run asks under its own holder name. |
| **Release on every exit** | After success; after a failed folder (exit 1); after a held export; after an unexpected exception (which still propagates); on SIGTERM, which also leaves a half-loaded export that the next run removes and loads whole. `main()` installs the SIGTERM handler. A failing release does not hide the run's result, logs a warning, and the lock then expires and is taken over by the next run. |
| **Stale locks** | A lock left by a dead loader with a past expiry is taken over, with a `stale_lock_taken` event naming it. A lock that has not expired is respected, untouched and not renewed or released by the other run. A released lock and a missing row are both free. |
| **Lock loss and failure** | A run whose renewal fails (or finds the lock gone) stops before the next export and does not touch it. Renewal happens once per processed export and not for skipped or held ones. If the lock table or the statements fail, nothing is loaded, exit 1, and no release is attempted. `--approve` works while another loader holds the lock and touches no lock row. |
| **The real `Warehouse` methods, against a fake BigQuery client** | Acquire is one `MERGE` with the free-or-expired condition, the insert branch and the right parameters; 1 row changed means obtained, 0 means not. A collision is retried and then counts as not obtained; any other error is raised. Renew and release only change the holder's row and say so by their count. `lock_info` returns the row or `None`. The lock table is created only when missing. The table definition matches the columns the statements use. |
| **CI contract** (`scripts/ci/test_crm_loader_lock.py`, 7 tests) | The TTL is longer than the job timeout read from Terraform (900 s) and at most 5 minutes longer; one task and no retries; the lock's events are not alert events and the alert event set is unchanged; the image copies every local module the loader imports; the roles Terraform already grants `sa-crm-loader` (dataset Data Editor on `raw_crm`, project `jobUser`) are enough, so no IAM change; the lock table is part of the `raw_crm` definition. |

### L5. Results

| Run | Result |
|---|---|
| Loader tests | **61 passed** (35 before, plus 26). The thread tests were repeated 15 times with no failure. |
| All of `scripts/ci/` | **151 passed** (144 before, plus 7). |
| CI pytest scope (`orchestration/publish`, `loaders`, `apps`) | **143 passed.** |
| Simulator CRM tests; `check_single_definition.py` | 25 passed; 0 problems. |
| `create_raw_crm.py --dry-run` | Lists `load_lock` (4 columns). |
| **Faults injected** into the loader (scratch copies): no lock at all; the lock never released; released only after a normal return; a busy loader exiting 1; a busy loader loading anyway; no SIGTERM handler; SQL that ignores expiry; a renewal result ignored; failing open on a lock error; a release without the holder guard; a collision raised instead of treated as not obtained | **11 of 11 caught.** |
| **Faults injected** into the configuration: a TTL shorter than the job timeout; a TTL of two hours; the job timeout raised in Terraform; job retries enabled; the image no longer copying `create_raw_crm.py`; `sa-crm-loader` losing Data Editor; a lock event wired into alerting | **7 of 7 caught.** |
| **BigQuery dry run** of the four lock statements, taken from the real code, against a temporary table in the same script | "Query successfully validated" for all four. A deliberate syntax error is rejected, so the **syntax** of the statements is proven. Unknown column names were **not** rejected: a dry run cannot resolve names against a table created in the same script. Column names are therefore checked only by the unit test against the table definition (L4). |

### L6. Remaining gaps

| # | Pri | Gap |
|---|---|---|
| L-1 | P1 | **BigQuery's own atomicity is relied on, not tested.** The tests prove that the loader acts correctly on the row count and on collisions. They cannot prove that two real `MERGE` statements never both change the row. That is BigQuery's documented serializable DML on one table. A controlled test against a scratch dataset, with two real loader executions started together, would prove it. It needs a scratch dataset and a deployed loader, so it needs your approval. |
| L-2 | P1 | **Not deployed.** The live job runs the old image. During the roll-out an old-version loader (no lock) and a new one can overlap once. After that, every loader uses the lock. |
| L-3 | P1 | **The first live run creates a table.** If `raw_crm.load_lock` does not exist, the loader creates it (it has the rights). That is a live change made by the loader, not by Terraform. To avoid a surprise, create it first with `create_raw_crm.py` (a manual step that needs approval), or accept the self-creation. |
| L-4 | P2 | **SQL column names are not validated by BigQuery yet** (see L5). The first real run, or the scratch test in L-1, validates them. |
| L-5 | P2 | **Added latency.** A run now does about three to four extra BigQuery statements (check the table, take the lock, one renewal per processed export, release), roughly 2 to 4 seconds each. That is an estimate, not measured. The micro-batch cycle budget is 4 minutes. Check it on the first live runs. |
| L-6 | P2 | **A crash can block the next cycle.** A killed loader leaves the lock for up to 960 s, so one micro-batch run (15-minute cadence) may find the loader busy. The freshness promise (75 minutes) has margin for that. |
| L-7 | P2 | **`--approve` is not locked on purpose** (it writes one row for an export that is already HELD). I found no harmful interleaving, but it is a reasoned argument, not a test against a running loader on real BigQuery. |
| L-8 | P3 | **Transient contention shows as "busy".** If BigQuery keeps rejecting the lock statement after three retries, the run steps aside with exit 0. That is harmless and self-correcting, but it could hide a persistent problem. The WARNING events are logs only; there is no alert on repeated busy results. |
| L-9 | P3 | The stale-lock log line compares the lock's expiry with the local clock. It is informational only; the decision itself uses BigQuery's clock. |


## M. H-e: a failed CRM loader no longer stops the rest of the cycle (2026-12-03)

Local changes only. **Not deployed.** Committed on branch `feat/poc-b-completion` (not merged). No GCP resource, Scheduler, IAM or Terraform change. Live access was read-only: BigQuery dry runs and reads of `raw_crm.load_log` to validate the new query, and read-only IAM and runbook lookups.

### M1. Review: what the workflow did, and what should change

| Situation | Before | After (this change) |
|---|---|---|
| Loader exits 1 (a failed export), times out, crashes, or the job cannot start | `load_crm` ran with `warn_only: false`, so the error was raised at once. The workflow ended before the freshness gate, the dbt build and publish. One bad CRM folder stopped alert, CDC and every other model for as long as it kept failing. | The failure is **logged FAILED** (as before) and **kept**. The cycle goes on: freshness gate, dbt build, publish, freshness check. Then the workflow **ends in error with the loader's own error**, so the "failed poc-* workflow" alert fires exactly as it did. |
| Loader exits 0 because it **held** an export (DQ42) | Looked like a clean load: a plain `load_crm` SUCCESS row. | Not a failure. The cycle succeeds. After a loader that worked, a lookup of `raw_crm.load_log` writes a separate **WARNING** row `load_crm_held` naming the held exports, so a hold can be told apart from a clean load. The alert for a hold is still the loader's `crm_guard_tripped`. |
| `run_crm_loader` is true but no bucket is set | Raised at once. | Logged FAILED, the loader is not started, the cycle runs, the workflow ends in error at the end. |
| `run_crm_loader` is false | SKIPPED row. | Unchanged. |

**Why not block, and why it is safe.** The loader removes the rows of an export it could not finish, so after an ordinary failure `raw_crm` holds only complete exports and the build runs on what is loaded. The CDC and case-event models, `fct_alert`, publish and the freshness check do not read the CRM files at all. The loader is retried by the next cycle.

**Why not just `warn_only: true`.** That would log a WARNING and let the workflow end successfully, so no "failed workflow" alert would fire and a failing loader could go unnoticed. A new alert on the step status would need a Terraform change, which was out of scope. Deferring the failure to the end keeps the existing alert and the existing log row.

### M2. What changed

| File | Change |
|---|---|
| `orchestration/micro_batch.workflow.yaml` | New step `init_loader_status` (variables `loader_error`, `loader_error_message`, `held_count` "0", `held_exports` ""). `load_crm` now has three cases: a missing bucket (logs FAILED, remembers the error, does not start the loader), the loader (wrapped in `try`/`except` that remembers the failure and does not raise; then `check_crm_held`), and skipped. `check_crm_held` runs only when the loader worked: it queries `load_log` (inside its own `try`, a failed lookup is logged as a WARNING and ignored) and writes the `load_crm_held` WARNING row when something is held. New step `fail_if_loader_failed`, after the freshness step and before `log_run_total`: it logs a `run_total` row with status FAILED and the loader's message, then raises the loader's own error. New setting `crm_dataset` (default `raw_crm`). The header comment explains the rules. |
| `scripts/ci/test_micro_batch.py` | The three tests that described the old `load_crm` shape are rewritten, and structural tests are added: a loader failure is kept and not raised where it happens; it is raised after the cycle (step order); a held export is a warning and never raised; the lookup cannot block; `crm_dataset` has the loader's default. |
| `scripts/ci/test_crm_loader_trigger.py` | One assertion adapted to the new step shape (the loader call now sits under `try`). |
| `scripts/ci/test_micro_batch_loader.py` (new) | 23 tests that run the real workflow (M3). |
| `scripts/ci/workflow_sim.py` (new) | A small interpreter for the Cloud Workflows constructs this file uses, so the tests can run the real YAML. |
| `scripts/ci/test_workflow_sim.py` (new) | 30 tests of the interpreter itself. |
| `docs/poc2/POC-B-pending-changes.md` | This section. |

**The held-exports query.** `SELECT COUNT(*), STRING_AGG(export_ts) FROM (newest row of each export in <project>.raw_crm.load_log) WHERE status = 'HELD' AND NOT approved AND STARTS_WITH(folder, 'gs://<bucket>/<prefix>/')`. Two things came out of testing it against the live table:

* **Scope.** The live `load_log` holds a stale HELD row (`20261126T070000Z`, ratio 1.7) from a hand test in another bucket, `gks-datalake-poc2-dev-crm-test`. The live loader never sees that folder. Without the `STARTS_WITH` scope the new step would have reported "1 export held" on every cycle for ever. With the scope the live result is 0, and the same query pointed at the test bucket does return the orphan, which proves the filter. The orphan row was not touched.
* **Length.** Workflows rejects an expression longer than 400 characters, and only at deploy time. An existing test (`test_no_expression_is_longer_than_400_characters`) caught that my first version of the query was 480 characters. The SQL is now built from two plain string literals and a 105-character expression.

### M3. Tests

`test_micro_batch_loader.py` runs the real workflow from `load_crm` to the end, including the real `run_job` subworkflow, with stand-ins for Cloud Run, BigQuery and logging that record what the workflow asked of them.

| Group | What is checked |
|---|---|
| **Successful load** | The loader runs, then the dbt job; rows `load_crm`, `build_publish`, `freshness`, `run_total` all SUCCESS; no error. The loader is started with exactly `--bucket <bucket> --prefix crm --project <project>` and no other override. The dbt job still gets `RUN_FRESHNESS_CHECK=true`. With the loader switched off: SKIPPED row, build runs, no held lookup. |
| **Held export** | The cycle succeeds and the build runs; the loader's own row stays SUCCESS; a separate `load_crm_held` WARNING row names the export (and several, when several are held), written before the build starts; no FAILED row anywhere. Nothing is written when nothing is held. The query is scoped to the loader's own bucket and prefix and reads the newest row of each export. A failing lookup (access denied) writes a WARNING log line and blocks nothing. |
| **Failed loader** (non-zero exit, and a timeout) | The dbt job still runs after the loader failed, publish and the freshness check succeed, and the freshness check is still switched on. `load_crm` is logged FAILED with the loader's own message. The workflow then ends in error with that same error, after a `run_total` FAILED row ("the CRM loader failed, the rest of the cycle ran: ..."), and never writes a SUCCESS `run_total`. Order: loader FAILED, then the dbt job, then the workflow failure. No held lookup is made after a failed loader. Loader and build both failing: both FAILED rows are written and the build's error ends the run. A missing bucket: the loader is not started, the build runs, the workflow ends in error. |
| **What ends in error** (the alert) | Seven scenarios in one table: clean, held, failed held lookup and loader off end **without** error; a failed loader, a timeout and a missing bucket end **in** error. |

**Do the tests catch the old behaviour and plausible mistakes?** Against the old workflow (from git) **10 of the 23 fail**: the build does not run after a loader failure, there is no held row, no scoped lookup, and so on. Eight deliberate mistakes in the new workflow were each caught: the failure swallowed (no alert); the failure raised before the build (blocking again); a held export logged as FAILED; the held lookup not scoped to the loader's bucket; a held lookup after a failed loader; a failing lookup not caught; a wrong prefix in the loader arguments; a missing bucket raising at once.

**About the interpreter.** It is a model, not Google's engine, so it is tested too (`test_workflow_sim.py`): expression semantics (null, and/or, default, `map.get`, indexing, `if`, `list.concat`, numbers and strings), words inside string literals left alone (SQL), `switch` running the first true case, `try`/`except` binding the error, an uncaught error ending the run, a failing connector inside and outside `try`, subworkflows with their own variables, and **refusing** `next`, `for`, `parallel`, `retry`, an unknown function or an unknown call. A final test runs the real workflow and fails if it starts to use something unmodelled.

### M4. Results

| Run | Result |
|---|---|
| New and changed workflow tests (`test_micro_batch_loader.py`, `test_workflow_sim.py`, `test_micro_batch.py`) | 72 passed. |
| All of `scripts/ci/` | **208 passed** (178 before the interpreter tests were added; 151 before this task). |
| CI pytest scope (`orchestration/publish`, `loaders`, `apps`) | 143 passed. |
| Loader tests | 61 passed. |
| `check_single_definition.py` | 0 problems. |
| The existing 400-character expression test | Passes (it failed on my first query, see M2). |
| BigQuery **dry run** of the final query, rendered by running the workflow itself | "Query successfully validated": syntax and column names resolve against the real `load_log`. A wrong column is rejected. |
| The same query, read-only, against the live table | `n = 0`: no false warning. |

### M5. Remaining gaps

| # | Pri | Gap |
|---|---|---|
| M-1 | P1 | **Not deployed.** The live workflow still stops the cycle on a loader failure. |
| M-2 | P1 | **The real Cloud Workflows engine has not run this.** The tests use my interpreter, the existing 400-character rule and the YAML structure. Things only a deploy can confirm: that the engine accepts the new shapes. `try` with `steps` plus `except`, and a nested `switch`, are already used elsewhere in this file. A variable **assigned inside an `except` block** and read afterwards (`loader_error`) is not used elsewhere in this file; it is standard Workflows behaviour, but it is the one construct here that this file has not exercised in the cloud. A deploy and one forced loader failure on the dev workflow (for example `run_crm_loader` true with no bucket) would confirm the whole flow. |
| M-3 | P2 | **The failure signal comes later.** The "failed workflow" alert now fires after the rest of the cycle has run (about the cycle time, a few minutes), not immediately. It still fires every cycle while the loader keeps failing, as before. |
| M-4 | P2 | **The held lookup needs read access.** `sa-orchestrator` has project-level `bigquery.dataEditor` and `jobUser`, which should include reading `raw_crm.load_log` (the watchdog reads other raw datasets with the same account). Not tried with that account. If it is denied, the step logs a WARNING and the cycle is unaffected, but no `load_crm_held` row is written. |
| M-5 | P2 | **A hold is visible but not re-alerted.** `crm_guard_tripped` emails once when the export is held. While it stays held, a `load_crm_held` WARNING row is written every cycle, but nobody is alerted again. A repeat alert would be a Terraform change. |
| M-6 | P2 | **A hung loader still blocks the cycle for up to `crm_timeout_seconds` (900 s)** before the failure is kept and the build runs. I did not change the wait. Lowering it is possible now that a timeout is no longer fatal, but is a tuning decision. |
| M-7 | P2 | **A killed loader can leave a partial export.** If the loader is killed mid-load (not an ordinary failure), rows of that export can remain in a landing table until the next run removes them. Because the build now runs after such a failure, it can read them: each table is internally consistent, the models merge idempotently, and the next run reloads the export, but the CRM tables can be one export out of step for one cycle. Before this change the build was blocked instead. |
| M-8 | P2 | **The runbook still describes the old behaviour.** `docs/poc2/runbook.md` line 418 ("`load_crm` step FAILED") should say that the rest of the cycle runs and the workflow ends FAILED afterwards, and should mention the new `load_crm_held` WARNING row. Not edited. |
| M-9 | P3 | **A stale HELD row from another bucket sits in the live `load_log`** (`20261126T070000Z`). It is harmless now (excluded by the scope) and untouched. It could be cleaned up separately. |
| M-10 | P3 | The loader lock's "busy" result (H-b) exits 0, so a cycle that finds another loader running goes on to the build while that loader may still be loading. That overlap existed before and is unchanged. |
