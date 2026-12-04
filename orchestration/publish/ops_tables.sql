-- E6: the ops_{env} table that full_load.py writes. full_load.py runs this file at the start of
-- every run (CREATE TABLE IF NOT EXISTS), so it exists before the first DQ39 result is written.
-- Keep only CREATE TABLE IF NOT EXISTS statements here.
-- (ops_{env}.full_load_log is created by the poc-full-load workflow itself.)

-- Data-quality results, shared with dbt: the on-run-end macro log_dq_results (C7) appends one row per
-- dbt test, and full_load.py appends the DQ39 rows. The schema MUST stay identical to the one in
-- dbt/macros/log_dq_results.sql: whichever runs first creates the table, the other only inserts.
-- DQ39 rows: test_name 'dq39_<fact>', test_unique_id 'dq39.<fact>.incremental_only' or
-- 'dq39.<fact>.full_refresh_only', failures = the differing row count, invocation_id = the run id.
CREATE TABLE IF NOT EXISTS `{project}.ops_{env}.dq_result`
(
  invocation_id     STRING,
  run_started_at    TIMESTAMP,
  test_name         STRING,
  test_unique_id    STRING,
  severity          STRING,
  status            STRING,
  failures          INT64,
  failures_relation STRING,
  execution_seconds FLOAT64,
  logged_at         TIMESTAMP
)
PARTITION BY DATE(run_started_at);
