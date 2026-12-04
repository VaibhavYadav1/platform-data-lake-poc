# Looker Studio setup guide

**The report has not been created.** This guide says how to build it once the reporting dataset, tables and views exist (see `README.md`). Looker Studio's menus change over time: use the names below as a map and check them against the current UI. Credential and freshness behaviour is described in Google's [Data credentials](https://docs.cloud.google.com/looker/docs/studio/data-credentials-article) and [Manage data freshness](https://docs.cloud.google.com/looker/docs/studio/manage-data-freshness) pages.

## 0. Prerequisites

- `dashboard/schema.sql` and `dashboard/views.sql` have been run, and at least one `python scripts/cost_estimator/main.py forecast ... --export-bigquery` has succeeded.
- Confirm there is a published run; this must return a row with `run_rank = 1`:

```sql
SELECT run_label, run_rank
FROM `gks-datalake-poc2-dev.cost_estimator_reporting.v_runs`
ORDER BY run_rank;
```
- The person who will own the data sources has the BigQuery permissions in `AUTOMATION_AND_SECURITY.md` (the "Looker Studio data source owner" row).

## 1. Create the report and connect the data

**Who can do this today.** The data source uses the credentials of the account that creates it. That account needs read access to the reporting dataset and permission to run queries in the project. Right now only the five project Owners have that, through inherited access (the IAM decisions from Stage 3 have not been applied). To let a different account, for example a team or Workspace account, own the report, that access must be granted first. Sign in to Looker Studio as the account you want to own the data sources before you start.

**Optional shortcut (untested).** Google's [Linking API](https://developers.google.com/looker-studio/integrate/linking-api) can open a new report with data sources already attached. This link attaches all 11 views, using the documented BigQuery parameters (`connector`, `type=TABLE`, `projectId`, `datasetId`, `tableId`, `billingProjectId`, `datasourceName`). Google's page documents several data sources in one link, but does not say that a link without a template report opens a blank report with them attached, and I could not open it from here. Try it, and if the report opens without all 11 sources, use the manual steps below.

```
https://datastudio.google.com/reporting/create?r.reportName=BigQuery%20Cost%20Estimator&ds.ds0.connector=bigQuery&ds.ds0.type=TABLE&ds.ds0.projectId=gks-datalake-poc2-dev&ds.ds0.billingProjectId=gks-datalake-poc2-dev&ds.ds0.datasetId=cost_estimator_reporting&ds.ds0.tableId=v_kpi_latest&ds.ds0.datasourceName=KPI%20latest&ds.ds1.connector=bigQuery&ds.ds1.type=TABLE&ds.ds1.projectId=gks-datalake-poc2-dev&ds.ds1.billingProjectId=gks-datalake-poc2-dev&ds.ds1.datasetId=cost_estimator_reporting&ds.ds1.tableId=v_usage_daily&ds.ds1.datasourceName=Usage%20daily&ds.ds2.connector=bigQuery&ds.ds2.type=TABLE&ds.ds2.projectId=gks-datalake-poc2-dev&ds.ds2.billingProjectId=gks-datalake-poc2-dev&ds.ds2.datasetId=cost_estimator_reporting&ds.ds2.tableId=v_usage_baseline&ds.ds2.datasourceName=Usage%20baseline&ds.ds3.connector=bigQuery&ds.ds3.type=TABLE&ds.ds3.projectId=gks-datalake-poc2-dev&ds.ds3.billingProjectId=gks-datalake-poc2-dev&ds.ds3.datasetId=cost_estimator_reporting&ds.ds3.tableId=v_forecasts&ds.ds3.datasourceName=Forecasts&ds.ds4.connector=bigQuery&ds.ds4.type=TABLE&ds.ds4.projectId=gks-datalake-poc2-dev&ds.ds4.billingProjectId=gks-datalake-poc2-dev&ds.ds4.datasetId=cost_estimator_reporting&ds.ds4.tableId=v_cost_breakdown&ds.ds4.datasourceName=Cost%20breakdown&ds.ds5.connector=bigQuery&ds.ds5.type=TABLE&ds.ds5.projectId=gks-datalake-poc2-dev&ds.ds5.billingProjectId=gks-datalake-poc2-dev&ds.ds5.datasetId=cost_estimator_reporting&ds.ds5.tableId=v_scenarios&ds.ds5.datasourceName=Scenarios&ds.ds6.connector=bigQuery&ds.ds6.type=TABLE&ds.ds6.projectId=gks-datalake-poc2-dev&ds.ds6.billingProjectId=gks-datalake-poc2-dev&ds.ds6.datasetId=cost_estimator_reporting&ds.ds6.tableId=v_free_tier_comparison&ds.ds6.datasourceName=Free-tier%20comparison&ds.ds7.connector=bigQuery&ds.ds7.type=TABLE&ds.ds7.projectId=gks-datalake-poc2-dev&ds.ds7.billingProjectId=gks-datalake-poc2-dev&ds.ds7.datasetId=cost_estimator_reporting&ds.ds7.tableId=v_actual_vs_estimated&ds.ds7.datasourceName=Actual%20vs%20estimated&ds.ds8.connector=bigQuery&ds.ds8.type=TABLE&ds.ds8.projectId=gks-datalake-poc2-dev&ds.ds8.billingProjectId=gks-datalake-poc2-dev&ds.ds8.datasetId=cost_estimator_reporting&ds.ds8.tableId=v_runs&ds.ds8.datasourceName=Runs&ds.ds9.connector=bigQuery&ds.ds9.type=TABLE&ds.ds9.projectId=gks-datalake-poc2-dev&ds.ds9.billingProjectId=gks-datalake-poc2-dev&ds.ds9.datasetId=cost_estimator_reporting&ds.ds9.tableId=v_forecast_changes&ds.ds9.datasourceName=Forecast%20changes&ds.ds10.connector=bigQuery&ds.ds10.type=TABLE&ds.ds10.projectId=gks-datalake-poc2-dev&ds.ds10.billingProjectId=gks-datalake-poc2-dev&ds.ds10.datasetId=cost_estimator_reporting&ds.ds10.tableId=v_scenario_changes&ds.ds10.datasourceName=Scenario%20changes
```

**Manual steps (always works):**

1. Open Looker Studio and create a **Blank report**.
2. In **Add data**, choose the **BigQuery** connector and authorise it.
3. Pick **My projects** -> `gks-datalake-poc2-dev` -> dataset `cost_estimator_reporting`.
4. Add **the views, not the base tables**, one data source per view. Views appear in the table list:

| Data source name | View | Used on pages |
|---|---|---|
| Runs | `v_runs` | 5 (and run labels everywhere) |
| KPI latest | `v_kpi_latest` | 1 |
| Usage daily | `v_usage_daily` | 2 |
| Usage baseline | `v_usage_baseline` | 2 |
| Forecasts | `v_forecasts` | 1, 3, 4 |
| Cost breakdown | `v_cost_breakdown` | 1, 3 |
| Scenarios | `v_scenarios` | 1, 4 |
| Free-tier comparison | `v_free_tier_comparison` | 1, 4 |
| Actual vs estimated | `v_actual_vs_estimated` | 3 |
| Forecast changes | `v_forecast_changes` | 5 |
| Scenario changes | `v_scenario_changes` | 5 |

5. In each data source, check the field types: dates (`usage_date`, `forecast_month`) as **Date**, `execution_timestamp` as **Date & Time**, costs as **Number** with **Currency** display where wanted, `is_latest_run` as **Boolean**.
6. Do not add calculated fields that price anything. Calculations belong in the Python estimator. A calculated field that only formats (for example, bytes to GiB for display) is fine.

## 2. The latest successful run

Every data view carries `is_latest_run` (TRUE for the newest published run), `run_rank` (1 = newest) and `run_label` (for example `2026-11-30 07:15 UTC | all | free tier disabled`).

- On pages **1 to 4**, add a **page-level filter**: *Include* `is_latest_run` *equals* `True`. These pages then always show the newest successful run, with no manual selection.
- Do not add a run drop-down on pages 1 to 4: without a filter on the latest run, a chart that sums several runs would double count. Comparing runs is page 5's job, where each row is one run.

## 3. Page 1: Overview

Source `KPI latest` (one row), no filter needed.

| Element | Type | Field |
|---|---|---|
| Latest monthly estimated cost | Scorecard | `latest_monthly_estimated_cost` (currency `currency`) |
| Latest annual estimated cost | Scorecard | `latest_annual_estimated_cost` |
| Average daily query consumption | Scorecard | `avg_daily_queries` |
| Total historical queries | Scorecard | `total_historical_queries` |
| Current storage size | Scorecard | `current_storage_bytes` (display as GiB or MiB) |
| Latest forecast execution time | Scorecard (Date & Time) | `latest_forecast_execution_time` |
| Data sufficiency | Scorecard (text) | `data_sufficiency_status` and `historical_days_available`: shows "preliminary" until there are 30 days |

The monthly and annual figures are the first-month and 12-month totals of the lowest-growth scenario, in the run's own free-tier mode.

Charts (page filter `is_latest_run = True`):

| Chart | Type | Source | Setup |
|---|---|---|---|
| Monthly forecast trend | Time series | Forecasts | Dimension `forecast_month`, metric `total_estimated_cost` (Sum), breakdown dimension `scenario_name`, filter `is_primary_mode = True` |
| Cost comparison across scenarios | Bar chart | Scenarios | Dimension `scenario_name`, metric `total_estimated_cost`, filters `is_primary_mode = True` and `forecast_horizon_months = 12` |
| Query versus storage cost | Stacked column | Cost breakdown | Dimension `forecast_month`, breakdown `component_name`, metric `estimated_cost`, filters `is_primary_mode = True`, `scenario_name` = one scenario (use a drop-down control with a default), component `storage` and `query_processing` only (leave the deduction out of this chart) |
| Free-tier impact | Time series or column | Free-tier comparison | Dimension `forecast_month`, metrics `total_cost_free_tier_enabled`, `total_cost_free_tier_disabled`, `free_tier_deduction_when_enabled` |

## 4. Page 2: Usage analytics

Sources `Usage daily` and `Usage baseline`. Page filter `is_latest_run = True`. Add a **Date range control** on `usage_date` and a **Drop-down control** on `source_profile` (`all`, `pipeline`), single select.

| Element | Type | Source and fields |
|---|---|---|
| Daily query volume | Time series | Usage daily: `usage_date`, `total_queries` and `billed_queries` |
| Daily bytes processed | Time series | `bytes_processed` |
| Daily bytes billed | Time series | `bytes_billed` |
| Failed queries per day | Column chart | `failed_queries` |
| Pipeline versus all-user consumption | Time series with breakdown | Dimension `usage_date`, breakdown `source_profile`, metric `bytes_billed`. Remove the `source_profile` control on this chart so both lines show |
| Average, median and peak daily usage | Table or scorecards | Usage baseline: filter the `metric` field to the value `bytes_billed` (or `queries`); fields `mean_calendar_days`, `mean_active_days`, `median_value`, `peak_value`, `p95_value`. Filter `source_profile` with the page control |
| Spike days | Table | Usage daily: `usage_date`, `bytes_billed`, filter `is_spike_day = True` |

Idle days are present with zeros, so a calendar-day average matches the baseline table.

## 5. Page 3: Cost analysis

Keep the actual and the estimate visibly apart.

| Element | Source | Setup |
|---|---|---|
| Estimated cost per month: query processing, free-tier deduction, storage, total | Forecasts | Table with `forecast_month`, `query_cost_before_free_tier`, `free_tier_deduction`, `query_cost_after_free_tier`, `storage_cost`, `total_estimated_cost`; filters `is_primary_mode = True` and a scenario drop-down. Title it **"Estimated (list price)"** |
| Component breakdown | Cost breakdown | Stacked column as on page 1, including the deduction |
| Actual billed cost | Actual vs estimated | Filter `source_type = ACTUAL_BILLED`. Table with `figure_name`, `gross`, `credits`, `net`, `billing_currency`. Title it **"Actual billed (Cloud Billing export)"** |
| Gross, credits and net in USD | Actual vs estimated | Same filter, fields `gross_usd`, `credits_usd`, `net_usd` |
| Estimates for the same days | Actual vs estimated | Filter `source_type = ESTIMATE_LIST_PRICE`, field `estimated_cost_usd`, with `figure_name` (B before free tier, C after) |
| Warning | Text box | A text box: "Actual and estimated are different things. Net actual (after credits) is never comparable with a list-price estimate. Compare actual query gross with C, not B." Add a scorecard on `actual_comparison_status` and `is_incomplete` |

If the run has no billing data, `v_actual_vs_estimated` has no rows for it and `v_runs.actual_comparison_status` says why. Show that field on the page.

## 6. Page 4: Forecasting

Sources `Forecasts`, `Scenarios`, `Free-tier comparison`. Page filter `is_latest_run = True`. Controls: **Drop-down** on `scenario_name`, **Drop-down** on `free_tier_mode`, **Drop-down** on `selected_source_profile`.

| Element | Type | Setup |
|---|---|---|
| 1, 3, 6, 12-month forecast | Scorecards or a table | Scenarios: dimension `forecast_horizon_months`, metric `total_estimated_cost`; filter `scenario_name` and `free_tier_mode` from the controls |
| Baseline, moderate, high | Table | Scenarios: rows `scenario_name`, columns `forecast_horizon_months`; metric `total_estimated_cost` (a pivot table) |
| Monthly cost trend | Time series | Forecasts: `forecast_month`, `total_estimated_cost`, breakdown `scenario_name`, filtered by the `free_tier_mode` control |
| Free-tier enabled versus disabled | Time series, two metrics | Free-tier comparison: `forecast_month`, `total_cost_free_tier_enabled`, `total_cost_free_tier_disabled` |

Always set **one** value in the `free_tier_mode` control (single select, default `disabled` or `enabled`): with both modes shown, a sum would add them together. Both modes exist in every run unless `--export-single-free-tier-mode` was used. "Forecast run" is the latest run (section 2). To look at an older run, use page 5.

## 7. Page 5: Forecast history

Sources `Runs`, `Forecast changes`, `Scenario changes`. **No** latest-run filter on this page.

| Element | Type | Setup |
|---|---|---|
| Previous forecast runs | Table | Runs: `run_rank`, `run_label`, `execution_timestamp`, `selected_source_profile`, `free_tier_mode`, `historical_start_date`, `historical_end_date`, `historical_days_available`, `data_sufficiency_status`; sort by `run_rank` |
| Annual cost per run | Time series or column | Scenario changes: dimension `execution_timestamp`, metric `total_estimated_cost`, breakdown `scenario_name`; filters `forecast_horizon_months = 12`, `free_tier_mode` (one value) |
| Change in annual cost | Table | Scenario changes: `run_label`, `scenario_name`, `total_estimated_cost`, `previous_run_total_estimated_cost`, `change_vs_previous_run`, `change_vs_previous_run_ratio` (format as %); filter `forecast_horizon_months = 12` |
| Change in monthly cost | Table | Forecast changes: `run_label`, `forecast_month`, same change fields; add a `scenario_name` and `free_tier_mode` control |
| Assumptions and limitations | Table | Runs: `run_label`, `assumptions_text`, `limitations_text`, `pricing_retrieval_date` |
| Compare two runs | Drop-down on `run_label` | Add a drop-down on the Runs data and a table of Forecast changes: because each row already carries its run, selecting runs filters rows, it never adds them |

## 8. Data freshness

In each data source: **Edit data source** -> **Data freshness**. Google's help examples show 12 hours as the BigQuery default (check your data source), so a forecast published at 07:00 could look stale until evening. For a daily export, set **1 hour** (or 4 hours). With **owner's credentials** all viewers share one freshness clock. Viewers can still choose **Refresh data** on the report. Each refresh runs small queries against the views (kilobytes of data, each billed at BigQuery's 10 MiB minimum per table), which fall in the monthly free tier at this volume.

## 9. Credentials and sharing

- **Data credentials:** a BigQuery data source normally uses **Owner's credentials** (confirm under the data source's *Data credentials*). Viewers then need **no BigQuery access**: they see only what the data source's views expose. This is the recommended setup here. With **Viewer's credentials**, every viewer would need BigQuery permissions on the dataset and a project to run queries in. Use it only if each viewer must be individually authorised.
- **Service account credentials** (BigQuery only) avoid tying the report to one person leaving the team. Google says a Workspace or Cloud Identity administrator must set them up; check the current documentation.
- **Share:** use **Share** and add named people or a Google group as **Viewer**. Do not turn on link sharing for "anyone with the link": the report shows cost and billing figures. Looker Studio access is separate from BigQuery IAM, so the report's sharing list is the access control.
- **Ownership:** keep the data sources owned by a team account (or use a service account), so the report does not break when one person's account changes.

## 10. Validate against the sheet

`LOOKER_STUDIO_VALIDATION_SHEET.md` lists, for every element on the five pages, its data source, fields and filters, and the exact values it should show for the first export (run `first-manual-export-20261130`). Its figures come from the views in BigQuery and were checked against the Python report of the same run. Build each element, then compare what Looker Studio shows with the sheet. Any difference is either a field, filter or aggregation set up wrongly in the report, or a real problem to investigate, so do not adjust the sheet to match the dashboard.

Aggregations: use **Sum** for cost, byte and count metrics. The charts above already have one row per month or day, and the scorecards on `v_kpi_latest` read a single row, so Sum is also the same as any other aggregation there. Set `forecast_month` and `usage_date` to type **Date** and show `forecast_month` as year-month.

## 11. Checks after the first export

1. `v_runs` has one row, `is_latest_run = TRUE`.
2. Page 1 monthly cost equals the first row of the forecast table in `forecast.md` for the same run.
3. Page 3's actual rows and the estimate rows differ in `source_type`.
4. Run the export a second time: page 5 shows two runs, page 1 changes to the newer one, and no figure doubles.
