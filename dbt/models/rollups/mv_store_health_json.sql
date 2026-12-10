{{ config(materialized='table') }}
-- POC for the Jira story "Store Health view: rethink multi-issue row design (JSON vs. multi-row)".
-- Option A: one row per store with a JSON column holding an array of issue objects.
-- NOW READS FROM REAL ALERT PIPELINE, not the seed.
-- Cube cannot filter nested key-value pairs, so issue_types is a flat helper string for filtering.

with snap as (
  select {{ snapshot_ts() }} as snapshot_ts
),

-- Get all active stores
stores as (
  select *
  from {{ ref('dim_store') }}
  where is_active
),

-- Build JSON issues array from open alerts
store_alerts as (
  select
    a.store_id,
    -- Build JSON array of issues (one alert = one issue)
    array_agg(
      to_json(struct(
        alert_type.customer_category_name as issue_type,
        a.alert_name as issue,
        d.installed_location as location,
        st.next_step_action as next_steps,
        a.assignee_team_name as responsible,
        cast(null as string) as open_case,
        cast(null as string) as open_work_orders,
        cast(null as string) as pending_po
      ))
      order by 
        case alert_type.severity
          when 'Critical' then 1
          when 'Urgent' then 2
          when 'Store Action Needed' then 3
          when 'Warning' then 4
          else 5
        end,
        a.alert_time
    ) as issues_array,
    -- Alert counts
    count(*) as total_alert_count,
    countif(alert_type.severity in ('Critical', 'Urgent', 'Store Action Needed')) as critical_alert_count,
    countif(alert_type.severity = 'Warning') as warning_alert_count,
    -- Top alert type (most common)
    approx_top_count(a.alert_name, 1)[offset(0)].value as top_alert_type,
    -- System-specific counts (Containment/Purchek not in dim_alert_type, set to 0)
    0 as containment_alert_count,
    0 as purchek_alert_count,
    -- Timestamps
    max(a.alert_time) as last_alert_start,
    timestamp_diff(max(snap.snapshot_ts), max(a.alert_time), minute) as current_outage_minutes
  from {{ ref('fct_alert') }} as a
  cross join snap
  left join {{ ref('dim_alert_type') }} as alert_type on alert_type.alert_type_id = a.alert_type_id
  left join {{ ref('dim_device') }} as d on d.device_id = a.device_id
  left join {{ ref('status') }} as st on st.status_id = a.status_id
  where a.is_open
    and not a.is_deleted
    and a.alert_name != 'No Alert'
  group by a.store_id
),

-- Downtime metrics from last 30 days
downtime as (
  select
    store_id,
    sum(downtime_minutes) as total_downtime_minutes_30d,
    round(1.0 - (sum(downtime_minutes) / 43200.0), 6) as uptime_pct_30d
  from {{ ref('mv_downtime_interval') }}
  cross join snap
  where downtime_end >= timestamp_sub(snap.snapshot_ts, interval 30 day)
  group by store_id
)

-- Final assembly
select
  s.store_id as fk_store,
  s.store_name,
  -- Health status (RED/YELLOW/GREEN)
  case
    when coalesce(sa.critical_alert_count, 0) > 0 then 'RED'
    when coalesce(sa.warning_alert_count, 0) > 0 then 'YELLOW'
    else 'GREEN'
  end as health_status,
  -- Alert counts (using POC naming: critical/warning, not urgent/other)
  coalesce(sa.critical_alert_count, 0) as urgent_alert_count,
  coalesce(sa.warning_alert_count, 0) as other_alert_count,
  coalesce(sa.total_alert_count, 0) as total_alert_count,
  coalesce(sa.critical_alert_count, 0) as critical_alert_count,
  coalesce(sa.warning_alert_count, 0) as warning_alert_count,
  sa.top_alert_type,
  coalesce(sa.containment_alert_count, 0) as containment_alert_count,
  coalesce(sa.purchek_alert_count, 0) as purchek_alert_count,
  -- Device/system metrics (not available in POC)
  0 as system_down_count,
  0 as connected_device_count,
  0 as total_device_count,
  -- Cart metrics (not available in POC)
  0 as total_carts,
  0 as pushout_24h,
  -- Work order/case metrics (not available in POC)
  0 as open_work_order_count,
  false as has_open_work_order,
  -- Downtime metrics
  cast(coalesce(dt.total_downtime_minutes_30d, 0) as int64) as total_downtime_minutes_30d,
  coalesce(dt.uptime_pct_30d, 1.0) as uptime_pct_30d,
  -- Timestamps
  sa.last_alert_start,
  cast(sa.current_outage_minutes as int64) as current_outage_minutes,
  cast(null as timestamp) as last_video_at,
  sn.snapshot_ts as last_refreshed_at,
  -- Store hierarchy
  s.brand,
  s.ultimate_parent,
  s.level_1,
  s.level_2,
  s.level_3,
  s.level_4,
  s.level_5,
  s.level_6,
  s.level_7,
  -- System install info (not available in POC)
  false as has_purchek,
  cast(null as string) as purchek_install_date,
  false as has_containment,
  cast(null as string) as containment_install_date,
  -- Case metrics (not available in POC)
  0 as open_case_count,
  false as has_open_case,
  -- JSON columns
  parse_json(to_json_string(coalesce(sa.issues_array, []))) as issues,
  array_length(coalesce(sa.issues_array, [])) as issue_count,
  case
    when array_length(coalesce(sa.issues_array, [])) = 0 then ','
    else concat(',', array_to_string(
      array(
        select distinct json_value(issue, '$.issue_type')
        from unnest(coalesce(sa.issues_array, [])) as issue
      ), ','), ',')
  end as issue_types
from stores as s
cross join snap as sn
left join store_alerts as sa on sa.store_id = s.store_id
left join downtime as dt on dt.store_id = s.store_id
