# scripts/acceptance

**Owner:** Each test's owner  
**Tasks:** AT-15..AT-37

One script per acceptance test: `at<nn>_<name>.py`. Owner is in plan section 12.

## POC A scripts

| Script | Task / AT | Purpose |
|---|---|---|
| [`at15_cdc_initial.py`](at15_cdc_initial.py) | A5 / AT-15 | Compares Cloud SQL counts against `raw_g2` (`--raw`) or `stg_g2__*` (`--stg-dataset`) for all 11 tables |
| [`at16_latency_probe.py`](at16_latency_probe.py) | A12 / AT-16 | Runs `simulator probe` on `S999`/`D999` and polls `wh_<env>.fct_alert` & `wh_<env>.mv_store_health` (<= 20 min SLA) |
| [`at17_incremental_vs_full.py`](at17_incremental_vs_full.py) | A12 / AT-17, AT-18 | Runs scripted batches, incremental vs `local_full` two-way `EXCEPT DISTINCT`, re-run fingerprint invariance, & AT-18 soft-delete / update-order checks |
| [`at22_case_events.py`](at22_case_events.py) | A12 / AT-22 | Runs `simulator probe --case`, polls `raw_lpos.case_event` (<= 5 min), checks DQ35 deduplication in staging & `fct_case` |
| [`at23_dead_letter.py`](at23_dead_letter.py) | A12 / AT-23 | Publishes year-10000 poison `event_ts` message to verify publish rejection or `poc-case-events-dlq-sub` delivery |
| [`run_all.py`](run_all.py) | A5, A12 | Runs the POC A suite (`AT-15..AT-23`) and records rows into `ops_<env>.acceptance_result` |

## Quick usage

```powershell
# Offline unit tests
python -m pytest scripts/acceptance -v

# AT-15 (requires Cloud SQL Auth Proxy on port 5433)
python scripts/acceptance/at15_cdc_initial.py --stg-dataset stg_dev

# AT-16 (5 probes within 20 min SLA)
python scripts/acceptance/at16_latency_probe.py --wh-dataset wh_dev --probes 5

# AT-17 / AT-18 (against local + local_full dbt targets)
python scripts/acceptance/at17_incremental_vs_full.py --me <your_user> --changes-only

# AT-22 / AT-23
python scripts/acceptance/at22_case_events.py --stg-dataset stg_dev --wh-dataset wh_dev
python scripts/acceptance/at23_dead_letter.py

# Run all & write ops_dev.acceptance_result
python scripts/acceptance/run_all.py --me <your_user> --env dev
```

See `docs/GKS-POC-Phase2-detailed-plan.md` and `docs/GKS-POC-Phase2-POC-A-real-time-path.html` for acceptance criteria.
