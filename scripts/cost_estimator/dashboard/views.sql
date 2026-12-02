-- Looker Studio views for the BigQuery cost estimator reporting dataset.
-- NOT run by the estimator. A person runs this file after the tables (dashboard/schema.sql) exist and the dataset has been approved.
-- Replace `gks-datalake-poc2-dev.cost_estimator_reporting` throughout if the project or dataset name differs.
--
-- Rules these views follow
--   * They only select, join and filter numbers the Python estimator already calculated. No price, rate, free tier or growth is calculated here.
--     (The two *_changes views subtract one stored run's figure from another's, to show change between runs: presentation, not costing.)
--   * A run is visible only when its metadata has a SUCCEEDED row (the commit marker), and only the rows of THAT export attempt are joined.
--     Rows from an attempt that stopped half way are never shown.
--   * No ARRAY columns are exposed: Looker Studio cannot chart them.
--   * Every data view carries run_label, run_rank (1 = latest) and is_latest_run, so a report page can default to the latest successful run.
-- Connect Looker Studio to the v_* views, not to the base tables.

-- 1. v_runs: one row per published (SUCCEEDED) run. The latest successful run has run_rank = 1.
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs` AS
WITH published AS (
  SELECT m.*
  FROM `gks-datalake-poc2-dev.cost_estimator_reporting.cost_estimator_metadata` AS m
  WHERE m.execution_status = 'SUCCEEDED'
  QUALIFY ROW_NUMBER() OVER (PARTITION BY m.run_id ORDER BY m.published_at DESC, m.export_id DESC) = 1
)
SELECT
  p.* EXCEPT (assumptions, limitations),
  ARRAY_TO_STRING(p.assumptions, '\n') AS assumptions_text,
  ARRAY_TO_STRING(p.limitations, '\n') AS limitations_text,
  ROW_NUMBER() OVER (ORDER BY p.execution_timestamp DESC, p.run_id DESC) AS run_rank,
  ROW_NUMBER() OVER (ORDER BY p.execution_timestamp DESC, p.run_id DESC) = 1 AS is_latest_run,
  FORMAT_TIMESTAMP('%Y-%m-%d %H:%M UTC', p.execution_timestamp) || ' | ' || p.selected_source_profile || ' | free tier ' || p.free_tier_mode AS run_label
FROM published AS p;

-- 2. v_usage_daily: daily historical usage of published runs (page 2).
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_usage_daily` AS
SELECT d.*, r.run_label, r.run_rank, r.is_latest_run, r.execution_timestamp, r.selected_source_profile, r.data_sufficiency_status
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.cost_estimator_usage_daily` AS d
JOIN `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs` AS r ON d.run_id = r.run_id AND d.export_id = r.export_id;

-- 3. v_usage_baseline: mean / median / peak / P95 per metric and profile (page 2 KPI cards).
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_usage_baseline` AS
SELECT b.*, r.run_label, r.run_rank, r.is_latest_run, r.execution_timestamp, r.selected_source_profile, r.data_sufficiency_status
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.cost_estimator_usage_baseline` AS b
JOIN `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs` AS r ON b.run_id = r.run_id AND b.export_id = r.export_id;

-- 4. v_forecasts: monthly forecast per scenario, free-tier mode and month (pages 1, 3, 4).
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_forecasts` AS
SELECT f.*, r.run_label, r.run_rank, r.is_latest_run, r.execution_timestamp, r.selected_source_profile, r.data_sufficiency_status
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.cost_estimator_forecasts` AS f
JOIN `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs` AS r ON f.run_id = r.run_id AND f.export_id = r.export_id;

-- 5. v_cost_breakdown: the same months by component (query processing, free-tier deduction, storage) for stacked charts (pages 1, 3).
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_cost_breakdown` AS
SELECT c.*, r.run_label, r.run_rank, r.is_latest_run, r.execution_timestamp, r.selected_source_profile
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.cost_estimator_cost_breakdown` AS c
JOIN `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs` AS r ON c.run_id = r.run_id AND c.export_id = r.export_id;

-- 6. v_scenarios: 1 / 3 / 6 / 12-month totals per scenario and free-tier mode (pages 1, 4).
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_scenarios` AS
SELECT s.*, r.run_label, r.run_rank, r.is_latest_run, r.execution_timestamp, r.selected_source_profile
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.cost_estimator_scenarios` AS s
JOIN `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs` AS r ON s.run_id = r.run_id AND s.export_id = r.export_id;

-- 7. v_actual_vs_estimated: actual billed (A) next to the estimates (B, C). source_type tells them apart (page 3).
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_actual_vs_estimated` AS
SELECT a.*, r.run_label, r.run_rank, r.is_latest_run, r.execution_timestamp, r.selected_source_profile, r.actual_comparison_status
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.cost_estimator_actual_vs_estimated` AS a
JOIN `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs` AS r ON a.run_id = r.run_id AND a.export_id = r.export_id;

-- 8. v_kpi_latest: one row for the latest successful run, for the Overview KPI cards.
--    "Monthly" = the 1-month total and "annual" = the 12-month total of the LOWEST-growth scenario (the baseline) in the run's own free-tier mode.
--    Always returns exactly one row for the latest run: a figure the run does not have (for example no 12-month total after --horizon 6) is NULL, not a missing row.
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_kpi_latest` AS
SELECT
  r.run_id,
  r.run_label,
  r.execution_timestamp AS latest_forecast_execution_time,
  (SELECT s.total_estimated_cost FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_scenarios` AS s
   WHERE s.is_latest_run AND s.is_primary_mode AND s.forecast_horizon_months = 1 ORDER BY s.growth_percentage LIMIT 1) AS latest_monthly_estimated_cost,
  (SELECT s.total_estimated_cost FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_scenarios` AS s
   WHERE s.is_latest_run AND s.is_primary_mode AND s.forecast_horizon_months = 12 ORDER BY s.growth_percentage LIMIT 1) AS latest_annual_estimated_cost,
  (SELECT s.currency FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_scenarios` AS s WHERE s.is_latest_run AND s.is_primary_mode LIMIT 1) AS currency,
  (SELECT MIN(s.growth_percentage) FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_scenarios` AS s WHERE s.is_latest_run AND s.is_primary_mode) AS baseline_scenario_growth_percentage,
  r.free_tier_mode,
  (SELECT u.mean_value FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_usage_baseline` AS u
   WHERE u.is_latest_run AND u.source_profile = u.selected_source_profile AND u.metric = 'queries' LIMIT 1) AS avg_daily_queries,
  (SELECT u.mean_value FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_usage_baseline` AS u
   WHERE u.is_latest_run AND u.source_profile = u.selected_source_profile AND u.metric = 'bytes_billed' LIMIT 1) AS avg_daily_bytes_billed,
  (SELECT SUM(d.total_queries) FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_usage_daily` AS d
   WHERE d.is_latest_run AND d.source_profile = d.selected_source_profile) AS total_historical_queries,
  r.current_storage_bytes,
  r.storage_snapshot_at,
  r.data_sufficiency_status,
  r.historical_days_available,
  r.pricing_retrieval_date
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs` AS r
WHERE r.is_latest_run;

-- 9. v_free_tier_comparison: the two free-tier modes side by side for the same scenario and month (pages 1, 4).
--    Both modes are exported by default. free_tier_deduction comes from the enabled rows (what the allowance took off).
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_free_tier_comparison` AS
SELECT
  f.run_id, f.run_label, f.run_rank, f.is_latest_run, f.execution_timestamp, f.selected_source_profile, f.scenario_name, f.growth_percentage, f.forecast_month,
  MAX(IF(f.free_tier_mode = 'enabled', f.total_estimated_cost, NULL)) AS total_cost_free_tier_enabled,
  MAX(IF(f.free_tier_mode = 'disabled', f.total_estimated_cost, NULL)) AS total_cost_free_tier_disabled,
  MAX(IF(f.free_tier_mode = 'enabled', f.free_tier_deduction, NULL)) AS free_tier_deduction_when_enabled,
  MAX(f.currency) AS currency
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_forecasts` AS f
GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9;

-- 10. v_forecast_changes: each run's monthly forecast next to the previous run's, for the same source profile, scenario, mode and month (page 5).
--     A run on a different source profile (all versus pipeline) is a different baseline, not a change, so it is never compared with.
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_forecast_changes` AS
SELECT
  f.run_id, f.run_label, f.run_rank, f.is_latest_run, f.execution_timestamp, f.selected_source_profile, f.scenario_name, f.free_tier_mode, f.is_primary_mode, f.forecast_month,
  f.total_estimated_cost, f.currency,
  LAG(f.total_estimated_cost) OVER w AS previous_run_total_estimated_cost,
  f.total_estimated_cost - LAG(f.total_estimated_cost) OVER w AS change_vs_previous_run,
  SAFE_DIVIDE(f.total_estimated_cost - LAG(f.total_estimated_cost) OVER w, LAG(f.total_estimated_cost) OVER w) AS change_vs_previous_run_ratio
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_forecasts` AS f
WINDOW w AS (PARTITION BY f.selected_source_profile, f.scenario_name, f.free_tier_mode, f.forecast_month ORDER BY f.execution_timestamp);

-- 11. v_scenario_changes: the same for the 1 / 3 / 6 / 12-month totals, so annual changes are visible (page 5).
CREATE OR REPLACE VIEW `gks-datalake-poc2-dev.cost_estimator_reporting.v_scenario_changes` AS
SELECT
  s.run_id, s.run_label, s.run_rank, s.is_latest_run, s.execution_timestamp, s.selected_source_profile, s.scenario_name, s.free_tier_mode, s.is_primary_mode, s.forecast_horizon_months,
  s.total_estimated_cost, s.currency,
  LAG(s.total_estimated_cost) OVER w AS previous_run_total_estimated_cost,
  s.total_estimated_cost - LAG(s.total_estimated_cost) OVER w AS change_vs_previous_run,
  SAFE_DIVIDE(s.total_estimated_cost - LAG(s.total_estimated_cost) OVER w, LAG(s.total_estimated_cost) OVER w) AS change_vs_previous_run_ratio
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_scenarios` AS s
WINDOW w AS (PARTITION BY s.selected_source_profile, s.scenario_name, s.free_tier_mode, s.forecast_horizon_months ORDER BY s.execution_timestamp);
