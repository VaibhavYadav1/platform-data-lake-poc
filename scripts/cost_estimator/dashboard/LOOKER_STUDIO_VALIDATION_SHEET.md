# Looker Studio validation sheet

**Run `first-manual-export-20261130`** (the run the dashboard's latest-run filter will show), pricing retrieved 2026-11-30, free-tier mode of the run: disabled. Costs in USD unless stated; they are estimates at public list prices.

This is what each dashboard element should show once it is built. It was produced by querying the views in BigQuery, and the headline and chart figures were checked against the Python report of the same run (`forecast.json`): 41 figures, 0 differences. The dashboard has **not** been built or checked: compare it to this sheet, element by element.

Each element lists its data source (view), the fields it uses, and its filters. Every field named here was checked against the real column list of the view.

## Page 1 Overview

### KPI scorecards (Scorecard)

- Data source: `v_kpi_latest`. Dimensions: none. Metrics: `latest_monthly_estimated_cost`, `latest_annual_estimated_cost`, `avg_daily_queries`, `total_historical_queries`, `current_storage_bytes`, `latest_forecast_execution_time`, `data_sufficiency_status`, `historical_days_available`. Filters: none.
- Expected:

| Card | Should show |
|---|---|
| Latest monthly estimated cost | 1.1673 USD |
| Latest annual estimated cost | 13.7437 USD |
| Average daily queries | 1200 |
| Total historical queries | 13,200 |
| Current storage | 0.13 GiB (135,037,782 bytes) |
| Latest forecast execution time | 2026-11-30 08:51:04 UTC |
| Data sufficiency | preliminary (11 days) |

### Monthly forecast trend (Time series)

- Data source: `v_forecasts`. Dimensions: `forecast_month`, `scenario_name`. Metrics: `total_estimated_cost`. Filters: `is_latest_run`, `is_primary_mode`.
- Expected:

| forecast_month | baseline | moderate | high |
|---|---|---|---|
| 2026-12-01 | 1.1673 | 1.4007 | 1.7509 |
| 2027-01-01 | 1.1673 | 1.4007 | 1.7509 |
| 2027-02-01 | 1.0543 | 1.2652 | 1.5815 |
| 2027-03-01 | 1.1673 | 1.4007 | 1.7509 |
| 2027-04-01 | 1.1296 | 1.3555 | 1.6944 |
| 2027-05-01 | 1.1673 | 1.4007 | 1.7509 |
| 2027-06-01 | 1.1296 | 1.3555 | 1.6944 |
| 2027-07-01 | 1.1673 | 1.4007 | 1.7509 |
| 2027-08-01 | 1.1673 | 1.4007 | 1.7509 |
| 2027-09-01 | 1.1296 | 1.3555 | 1.6944 |
| 2027-10-01 | 1.1673 | 1.4007 | 1.7509 |
| 2027-11-01 | 1.1296 | 1.3555 | 1.6944 |

### Cost comparison across scenarios (12 months) (Bar chart)

- Data source: `v_scenarios`. Dimensions: `scenario_name`. Metrics: `total_estimated_cost`. Filters: `is_latest_run`, `is_primary_mode`, `forecast_horizon_months`.
- Expected:

| scenario | 12-month total |
|---|---|
| baseline | 13.7437 |
| moderate | 16.4924 |
| high | 20.6155 |

### Query versus storage cost (baseline) (Stacked column)

- Data source: `v_cost_breakdown`. Dimensions: `forecast_month`, `component_name`. Metrics: `estimated_cost`. Filters: `is_latest_run`, `is_primary_mode`, `scenario_name`.
- Expected:

| forecast_month | query_processing | storage |
|---|---|---|
| 2026-12-01 | 1.1673 | 0.0000 |
| 2027-01-01 | 1.1673 | 0.0000 |
| 2027-02-01 | 1.0543 | 0.0000 |
| 2027-03-01 | 1.1673 | 0.0000 |
| 2027-04-01 | 1.1296 | 0.0000 |
| 2027-05-01 | 1.1673 | 0.0000 |
| 2027-06-01 | 1.1296 | 0.0000 |
| 2027-07-01 | 1.1673 | 0.0000 |
| 2027-08-01 | 1.1673 | 0.0000 |
| 2027-09-01 | 1.1296 | 0.0000 |
| 2027-10-01 | 1.1673 | 0.0000 |
| 2027-11-01 | 1.1296 | 0.0000 |

### Free-tier impact (baseline) (Time series)

- Data source: `v_free_tier_comparison`. Dimensions: `forecast_month`. Metrics: `total_cost_free_tier_enabled`, `total_cost_free_tier_disabled`, `free_tier_deduction_when_enabled`. Filters: `is_latest_run`, `scenario_name`.
- Expected:

| forecast_month | enabled | disabled | deduction |
|---|---|---|---|
| 2026-12-01 | 0.0000 | 1.1673 | 1.1673 |
| 2027-01-01 | 0.0000 | 1.1673 | 1.1673 |
| 2027-02-01 | 0.0000 | 1.0543 | 1.0543 |
| 2027-03-01 | 0.0000 | 1.1673 | 1.1673 |
| 2027-04-01 | 0.0000 | 1.1296 | 1.1296 |
| 2027-05-01 | 0.0000 | 1.1673 | 1.1673 |
| 2027-06-01 | 0.0000 | 1.1296 | 1.1296 |
| 2027-07-01 | 0.0000 | 1.1673 | 1.1673 |
| 2027-08-01 | 0.0000 | 1.1673 | 1.1673 |
| 2027-09-01 | 0.0000 | 1.1296 | 1.1296 |
| 2027-10-01 | 0.0000 | 1.1673 | 1.1673 |
| 2027-11-01 | 0.0000 | 1.1296 | 1.1296 |

## Page 2 Usage analytics

### Daily usage, profile 'all' (Time series)

- Data source: `v_usage_daily`. Dimensions: `usage_date`, `source_profile`. Metrics: `total_queries`, `billed_queries`, `bytes_processed`, `bytes_billed`, `failed_queries`. Filters: `is_latest_run`.
- Expected:

| usage_date | total_queries | billed_queries | bytes_processed | bytes_billed | failed_queries | is_spike_day |
|---|---|---|---|---|---|---|
| 2026-11-19 | 14 | 2 | 73259 | 20971520 | 0 | False |
| 2026-11-20 | 77 | 23 | 17193 | 241172480 | 1 | False |
| 2026-11-21 | 0 | 0 | 0 | 0 | 0 | False |
| 2026-11-22 | 0 | 0 | 0 | 0 | 0 | False |
| 2026-11-23 | 8010 | 3218 | 453818225 | 47007662080 | 35 | True |
| 2026-11-24 | 994 | 276 | 13769058 | 4005560320 | 98 | False |
| 2026-11-25 | 526 | 198 | 355971659 | 2768240640 | 35 | False |
| 2026-11-26 | 1839 | 658 | 188106873 | 9384755200 | 35 | False |
| 2026-11-27 | 1650 | 625 | 335605586 | 9112125440 | 3 | False |
| 2026-11-28 | 0 | 0 | 0 | 0 | 0 | False |
| 2026-11-29 | 90 | 23 | 53094425 | 325058560 | 16 | False |

### Daily usage, profile 'pipeline' (Time series)

- Data source: `v_usage_daily`. Dimensions: `usage_date`, `source_profile`. Metrics: `total_queries`, `billed_queries`, `bytes_processed`, `bytes_billed`, `failed_queries`. Filters: `is_latest_run`.
- Expected:

| usage_date | total_queries | billed_queries | bytes_processed | bytes_billed | failed_queries | is_spike_day |
|---|---|---|---|---|---|---|
| 2026-11-19 | 0 | 0 | 0 | 0 | 0 | False |
| 2026-11-20 | 0 | 0 | 0 | 0 | 0 | False |
| 2026-11-21 | 0 | 0 | 0 | 0 | 0 | False |
| 2026-11-22 | 0 | 0 | 0 | 0 | 0 | False |
| 2026-11-23 | 0 | 0 | 0 | 0 | 0 | False |
| 2026-11-24 | 10 | 0 | 0 | 0 | 0 | False |
| 2026-11-25 | 49 | 6 | 853 | 62914560 | 21 | False |
| 2026-11-26 | 1598 | 553 | 114293242 | 8063549440 | 22 | True |
| 2026-11-27 | 1096 | 415 | 288652719 | 6029312000 | 1 | True |
| 2026-11-28 | 0 | 0 | 0 | 0 | 0 | False |
| 2026-11-29 | 29 | 0 | 0 | 0 | 13 | False |

### Average, median, peak (bytes billed) (Table)

- Data source: `v_usage_baseline`. Dimensions: `source_profile`, `metric`. Metrics: `mean_calendar_days`, `mean_active_days`, `median_value`, `peak_value`, `p95_value`. Filters: `is_latest_run`.
- Expected:

| source_profile | mean_calendar_days | mean_active_days | median_value | peak_value | p95_value |
|---|---|---|---|---|---|
| all | 6624140567 | 9108193280 | 325058560 | 47007662080 | None |
| pipeline | 1286888727 | 2831155200 | 0.0000 | 8063549440 | None |

### Spike days (Table)

- Data source: `v_usage_daily`. Dimensions: `usage_date`. Metrics: `bytes_billed`. Filters: `is_latest_run`, `is_spike_day`.
- Expected:

| usage_date | source_profile | bytes_billed |
|---|---|---|
| 2026-11-23 | all | 47007662080 |
| 2026-11-26 | pipeline | 8063549440 |
| 2026-11-27 | pipeline | 6029312000 |

## Page 3 Cost analysis

### Estimated cost per month (baseline, primary mode) (Table)

- Data source: `v_forecasts`. Dimensions: `forecast_month`. Metrics: `query_cost_before_free_tier`, `free_tier_deduction`, `query_cost_after_free_tier`, `storage_cost`, `total_estimated_cost`. Filters: `is_latest_run`, `is_primary_mode`, `scenario_name`.
- Expected:

| forecast_month | before_free | deduction | after_free | storage_cost | total |
|---|---|---|---|---|---|
| 2026-12-01 | 1.1673 | 0.0000 | 1.1673 | 0.0000 | 1.1673 |
| 2027-01-01 | 1.1673 | 0.0000 | 1.1673 | 0.0000 | 1.1673 |
| 2027-02-01 | 1.0543 | 0.0000 | 1.0543 | 0.0000 | 1.0543 |
| 2027-03-01 | 1.1673 | 0.0000 | 1.1673 | 0.0000 | 1.1673 |
| 2027-04-01 | 1.1296 | 0.0000 | 1.1296 | 0.0000 | 1.1296 |
| 2027-05-01 | 1.1673 | 0.0000 | 1.1673 | 0.0000 | 1.1673 |
| 2027-06-01 | 1.1296 | 0.0000 | 1.1296 | 0.0000 | 1.1296 |
| 2027-07-01 | 1.1673 | 0.0000 | 1.1673 | 0.0000 | 1.1673 |
| 2027-08-01 | 1.1673 | 0.0000 | 1.1673 | 0.0000 | 1.1673 |
| 2027-09-01 | 1.1296 | 0.0000 | 1.1296 | 0.0000 | 1.1296 |
| 2027-10-01 | 1.1673 | 0.0000 | 1.1673 | 0.0000 | 1.1673 |
| 2027-11-01 | 1.1296 | 0.0000 | 1.1296 | 0.0000 | 1.1296 |

### Actual billed versus estimates (Table)

- Data source: `v_actual_vs_estimated`. Dimensions: `figure_name`, `source_type`. Metrics: `gross`, `credits`, `net`, `gross_usd`, `credits_usd`, `net_usd`, `estimated_cost_usd`. Filters: `is_latest_run`, `is_incomplete`, `actual_comparison_status`.
- Expected:

| figure_code | source_type | billing_currency | gross | credits | net | gross_usd | credits_usd | net_usd | estimated_cost_usd | is_incomplete | days_compared |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A_ACTUAL_ALL_BIGQUERY | ACTUAL_BILLED | INR | 0.0966 | -0.0966 | 0.0000 | 0.0010 | -0.0010 | 0.0000 | None | True | 2 |
| A_ACTUAL_QUERY_PROCESSING | ACTUAL_BILLED | INR | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | 0.0000 | None | True | 2 |
| B_ESTIMATE_BEFORE_FREE_TIER | ESTIMATE_LIST_PRICE | None | None | None | None | None | None | None | 0.0691 | True | 2 |
| C_ESTIMATE_AFTER_FREE_TIER | ESTIMATE_LIST_PRICE | None | None | None | None | None | None | None | 0.0000 | True | 2 |

## Page 4 Forecasting

### 1, 3, 6, 12-month totals by scenario and mode (Pivot table)

- Data source: `v_scenarios`. Dimensions: `scenario_name`, `forecast_horizon_months`, `free_tier_mode`. Metrics: `total_estimated_cost`. Filters: `is_latest_run`.
- Expected:

| scenario | free-tier mode | 1 month(s) | 3 month(s) | 6 month(s) | 12 month(s) |
|---|---|---|---|---|---|
| baseline | enabled | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| baseline | disabled | 1.1673 | 3.3888 | 6.8530 | 13.7437 |
| moderate | enabled | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| moderate | disabled | 1.4007 | 4.0666 | 8.2236 | 16.4924 |
| high | enabled | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| high | disabled | 1.7509 | 5.0833 | 10.2795 | 20.6155 |

## Page 5 Forecast history

### Previous forecast runs (Table)

- Data source: `v_runs`. Dimensions: `run_label`. Metrics: `run_rank`, `execution_timestamp`, `selected_source_profile`, `free_tier_mode`, `historical_start_date`, `historical_end_date`, `historical_days_available`, `data_sufficiency_status`. Filters: none.
- Expected:

| run_rank | run_label | selected_source_profile | free_tier_mode | historical_start_date | historical_end_date | historical_days_available | data_sufficiency_status | pricing_retrieval_date |
|---|---|---|---|---|---|---|---|---|
| 1 | 2026-11-30 08:51 UTC | all | free tier disabled | all | disabled | 2026-11-19 | 2026-11-29 | 11 | preliminary | 2026-11-30 |

### Annual cost change vs previous run (12 months, primary mode) (Table)

- Data source: `v_scenario_changes`. Dimensions: `run_label`, `scenario_name`. Metrics: `total_estimated_cost`, `previous_run_total_estimated_cost`, `change_vs_previous_run`, `change_vs_previous_run_ratio`. Filters: `forecast_horizon_months`.
- Expected:

| run_label | scenario_name | total_estimated_cost | previous_run_total_estimated_cost | change_vs_previous_run |
|---|---|---|---|---|
| 2026-11-30 08:51 UTC | all | free tier disabled | baseline | 13.7437 | None | None |
| 2026-11-30 08:51 UTC | all | free tier disabled | high | 20.6155 | None | None |
| 2026-11-30 08:51 UTC | all | free tier disabled | moderate | 16.4924 | None | None |

### Assumptions and limitations (Table)

- Data source: `v_runs`. Dimensions: `run_label`. Metrics: `assumptions_text`, `limitations_text`, `pricing_retrieval_date`. Filters: none.
- Expected:

| run_label | assumption_lines | limitation_lines | pricing_retrieval_date |
|---|---|---|---|
| 2026-11-30 08:51 UTC | all | free tier disabled | 7 | 5 | 2026-11-30 |
