-- Demo seed for mv_store_health_option_B: stores with 0, 1, 2 and 3 open issues, written straight into the output table.
-- Run it in the BigQuery console (or: bq query --use_legacy_sql=false < this file).
-- Project and dataset: your local dbt build dataset. Change them here if yours differ.
-- Demo rows are all keyed DEMO-*, so the script can be re-run and removing them is one DELETE (last statement).
-- A later `dbt run` of mv_store_health_option_B rebuilds the table and wipes these rows; run this script again after it.
-- The case, work order and PO values are made-up demo values (the ticket's own example), not POC data.

-- 1. Create the table if dbt has not built it yet (same columns, types and order as the model).
CREATE TABLE IF NOT EXISTS `gks-datalake-poc2-dev.dbt_dev_build.mv_store_health_option_B` (
  fk_store STRING, store_name STRING, health_status STRING,
  urgent_alert_count INT64, other_alert_count INT64, total_alert_count INT64, critical_alert_count INT64, warning_alert_count INT64,
  top_alert_type STRING,
  containment_alert_count INT64, purchek_alert_count INT64, system_down_count INT64, connected_device_count INT64,
  total_device_count INT64, total_carts INT64, pushout_24h INT64,
  open_work_order_count INT64, has_open_work_order BOOL,
  total_downtime_minutes_30d INT64, uptime_pct_30d FLOAT64, last_alert_start TIMESTAMP, current_outage_minutes INT64,
  last_video_at TIMESTAMP, last_refreshed_at TIMESTAMP,
  brand STRING, ultimate_parent STRING,
  level_1 STRING, level_2 STRING, level_3 STRING, level_4 STRING, level_5 STRING, level_6 STRING, level_7 STRING,
  has_purchek BOOL, purchek_install_date STRING, has_containment BOOL, containment_install_date STRING,
  open_case_count INT64, has_open_case BOOL,
  row_key STRING, issue_count INT64, issue_rank INT64, issue_id STRING, issue STRING, issue_color STRING,
  location STRING, next_steps STRING, responsible STRING, open_case STRING, open_work_orders STRING, pending_po STRING,
  issue_started_at TIMESTAMP,
  tenant_id STRING
)
CLUSTER BY tenant_id, fk_store;

-- 2. Remove earlier demo rows so the script can be re-run.
DELETE FROM `gks-datalake-poc2-dev.dbt_dev_build.mv_store_health_option_B` WHERE STARTS_WITH(fk_store, 'DEMO-');

-- 3. Insert the demo rows.
INSERT INTO `gks-datalake-poc2-dev.dbt_dev_build.mv_store_health_option_B` (
  fk_store, store_name, health_status, total_alert_count, critical_alert_count, warning_alert_count, top_alert_type,
  total_device_count, open_work_order_count, has_open_work_order, total_downtime_minutes_30d, uptime_pct_30d,
  last_alert_start, current_outage_minutes, last_refreshed_at, brand, ultimate_parent,
  open_case_count, has_open_case,
  row_key, issue_count, issue_rank, issue_id, issue, issue_color, location, next_steps, responsible,
  open_case, open_work_orders, pending_po, issue_started_at
) VALUES
  -- DEMO-S0: healthy store, 0 issues -> 1 row
  ('DEMO-S0', 'Demo Store 0 (healthy)', 'Healthy', 0, 0, 0, NULL,
   12, 0, FALSE, 0, 1.0,
   NULL, NULL, TIMESTAMP '2026-12-09 12:00:00', 'Demo Brand', 'Demo Parent',
   0, FALSE,
   'DEMO-S0|-', 0, NULL, NULL, 'No open issues', NULL, NULL, NULL, NULL,
   NULL, NULL, NULL, NULL),

  -- DEMO-S1: 1 issue -> 1 row
  ('DEMO-S1', 'Demo Store 1 (one issue)', 'Critical', 1, 1, 0, 'Connectivity lost',
   14, 0, FALSE, 45, 0.9990,
   TIMESTAMP '2026-12-09 10:00:00', 120, TIMESTAMP '2026-12-09 12:00:00', 'Demo Brand', 'Demo Parent',
   1, TRUE,
   'DEMO-S1|INC-D101', 1, 1, 'INC-D101', 'Connectivity lost', 'RED', 'Lane 3 - reader', 'Replace NIC', 'Field Tech',
   'CASE-00441', NULL, NULL, TIMESTAMP '2026-12-09 10:00:00'),

  -- DEMO-S2: 2 simultaneous issues -> 2 rows (the ticket's example: connectivity fault plus an offline camera)
  ('DEMO-S2', 'Demo Store 2 (two issues)', 'Critical', 2, 1, 1, 'Connectivity lost',
   18, 1, TRUE, 210, 0.9951,
   TIMESTAMP '2026-12-09 11:00:00', 180, TIMESTAMP '2026-12-09 12:00:00', 'Demo Brand', 'Demo Parent',
   2, TRUE,
   'DEMO-S2|INC-D201', 2, 1, 'INC-D201', 'Connectivity lost', 'RED', 'Lane 3 - reader', 'Replace NIC', 'Field Tech',
   'CASE-00441', 'WO-8821', 'PO-12045', TIMESTAMP '2026-12-09 09:00:00'),
  ('DEMO-S2', 'Demo Store 2 (two issues)', 'Critical', 2, 1, 1, 'Connectivity lost',
   18, 1, TRUE, 210, 0.9951,
   TIMESTAMP '2026-12-09 11:00:00', 180, TIMESTAMP '2026-12-09 12:00:00', 'Demo Brand', 'Demo Parent',
   2, TRUE,
   'DEMO-S2|INC-D202', 2, 2, 'INC-D202', 'Camera offline', 'YELLOW', 'Entrance - overhead cam',
   'Reboot encoder; escalate if unresolved after 24 h', 'Remote Support',
   'CASE-00448', 'WO-8821', NULL, TIMESTAMP '2026-12-09 11:00:00'),

  -- DEMO-S3: 3 issues -> 3 rows
  ('DEMO-S3', 'Demo Store 3 (three issues)', 'Critical', 3, 2, 1, 'Power supply fault',
   22, 2, TRUE, 640, 0.9852,
   TIMESTAMP '2026-12-09 11:30:00', 300, TIMESTAMP '2026-12-09 12:00:00', 'Demo Brand', 'Demo Parent',
   3, TRUE,
   'DEMO-S3|INC-D301', 3, 1, 'INC-D301', 'Power supply fault', 'RED', 'Back office - rack', 'Replace PSU', 'Field Tech',
   'CASE-00452', 'WO-9001, WO-9002', 'PO-12102', TIMESTAMP '2026-12-09 07:00:00'),
  ('DEMO-S3', 'Demo Store 3 (three issues)', 'Critical', 3, 2, 1, 'Power supply fault',
   22, 2, TRUE, 640, 0.9852,
   TIMESTAMP '2026-12-09 11:30:00', 300, TIMESTAMP '2026-12-09 12:00:00', 'Demo Brand', 'Demo Parent',
   3, TRUE,
   'DEMO-S3|INC-D302', 3, 2, 'INC-D302', 'Connectivity lost', 'RED', 'Lane 1 - reader', 'Replace NIC', 'Field Tech',
   'CASE-00453', 'WO-9001, WO-9002', NULL, TIMESTAMP '2026-12-09 09:30:00'),
  ('DEMO-S3', 'Demo Store 3 (three issues)', 'Critical', 3, 2, 1, 'Power supply fault',
   22, 2, TRUE, 640, 0.9852,
   TIMESTAMP '2026-12-09 11:30:00', 300, TIMESTAMP '2026-12-09 12:00:00', 'Demo Brand', 'Demo Parent',
   3, TRUE,
   'DEMO-S3|INC-D303', 3, 3, 'INC-D303', 'Camera offline', 'YELLOW', 'Entrance - overhead cam', 'Reboot encoder', 'Remote Support',
   NULL, 'WO-9001, WO-9002', NULL, TIMESTAMP '2026-12-09 11:30:00');

-- 4. Demo query: one row per store would hide the second issue, so show every row.
-- SELECT fk_store, health_status, issue_count, issue_rank, issue, issue_color, location, next_steps, responsible,
--        open_case, open_work_orders, pending_po
-- FROM `gks-datalake-poc2-dev.dbt_dev_build.mv_store_health_option_B`
-- WHERE STARTS_WITH(fk_store, 'DEMO-')
-- ORDER BY fk_store, issue_rank;

-- 5. Remove the demo rows when you are done.
-- DELETE FROM `gks-datalake-poc2-dev.dbt_dev_build.mv_store_health_option_B` WHERE STARTS_WITH(fk_store, 'DEMO-');
