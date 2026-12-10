{{ config(materialized='table', cluster_by=['tenant_id', 'fk_store']) }}
-- Option B (multi-row) for the mv_store_health research ticket.
-- Built and published like mv_store_health: dbt build puts it in build_<env>, publish.py copies it to wh_<env> (tables.yaml).
-- NOW USES SAME LOGIC AS OPTION A: reads from fct_alert directly, severity-based health status.
-- One row per open issue per store, and one row (issue = 'No open issues') for a healthy store.
-- Store-level columns repeat on every row of the store: do not sum them across rows.

with snap as (
  select {{ snapshot_ts() }} as snapshot_ts
),

-- Get all active stores
stores as (
  select *
  from {{ ref('dim_store') }}
  where is_active
),

-- Open alerts with severity-based ranking (same as Option A)
open_alerts as (
  select
    a.store_id,
    a.incident_id,
    a.alert_name,
    a.alert_time,
    a.device_id,
    a.assignee_team_name,
    a.status_id,
    a.alert_type_id,
    alert_type.severity,
    alert_type.customer_category_name,
    -- Rank issues: Critical > Urgent > Store Action Needed > Warning > others, then oldest first
    row_number() over (
      partition by a.store_id
      order by 
        case alert_type.severity
          when 'Critical' then 1
          when 'Urgent' then 2
          when 'Store Action Needed' then 3
          when 'Warning' then 4
          else 5
        end,
        a.alert_time,
        a.incident_id
    ) as issue_rank
  from {{ ref('fct_alert') }} as a
  left join {{ ref('dim_alert_type') }} as alert_type on alert_type.alert_type_id = a.alert_type_id
  where a.is_open
    and not a.is_deleted
    and a.alert_name != 'No Alert'
),

-- Store-level aggregates
per_store as (
  select
    store_id,
    count(*) as issue_count,
    countif(severity in ('Critical', 'Urgent', 'Store Action Needed')) as critical_alert_count,
    countif(severity = 'Warning') as warning_alert_count,
    min(alert_time) as first_open_alert_time,
    max(alert_time) as last_alert_start
  from open_alerts
  group by store_id
),

-- Health status (same logic as Option A)
store_status as (
  select
    store_id,
    case
      when critical_alert_count > 0 then 'RED'
      when warning_alert_count > 0 then 'YELLOW'
      else 'GREEN'
    end as status_color,
    issue_count,
    critical_alert_count,
    warning_alert_count,
    first_open_alert_time,
    last_alert_start
  from per_store
),

-- Top alert type (most frequent)
top_type as (
  select store_id, alert_name as top_alert_type
  from (
    select store_id, alert_name, count(*) as n, min(alert_time) as first_time
    from open_alerts
    group by store_id, alert_name
  )
  where true
  qualify row_number() over (partition by store_id order by n desc, first_time, alert_name) = 1
),

-- Device counts
devices as (
  select store_id, count(*) as total_device_count
  from {{ ref('dim_device') }}
  group by store_id
),

-- Downtime metrics
downtime as (
  select
    store_id,
    sum(downtime_minutes) as total_downtime_minutes_30d,
    round(1.0 - (sum(downtime_minutes) / 43200.0), 6) as uptime_pct_30d
  from {{ ref('mv_downtime_interval') }}
  cross join snap
  where downtime_end >= timestamp_sub(snap.snapshot_ts, interval 30 day)
  group by store_id
),

-- Work orders (store level)
open_wo as (
  select
    cs.g2_store_id as store_id,
    count(*) as open_work_order_count,
    string_agg(wo.work_order_id order by wo.opened_at, wo.work_order_id) as open_work_orders
  from {{ ref('int_crm__work_order') }} as wo
  join {{ ref('int_crm__store') }} as cs on cs.crm_store_id = wo.crm_store_id
  where wo.status in ('OPEN', 'IN_PROGRESS') and cs.g2_store_id is not null
  group by cs.g2_store_id
)

select
  -- Store identification
  s.store_id as fk_store,
  s.store_name,
  
  -- Health status (RED/YELLOW/GREEN)
  coalesce(ss.status_color, 'GREEN') as health_status,
  
  -- Alert counts
  cast(null as int64) as urgent_alert_count,      -- NO POC SOURCE (suppression flag)
  cast(null as int64) as other_alert_count,       -- reserved
  cast(coalesce(ss.issue_count, 0) as int64) as total_alert_count,
  cast(coalesce(ss.critical_alert_count, 0) as int64) as critical_alert_count,
  cast(coalesce(ss.warning_alert_count, 0) as int64) as warning_alert_count,
  tt.top_alert_type,
  
  -- System-specific counts (not available in POC)
  cast(null as int64) as containment_alert_count,
  cast(null as int64) as purchek_alert_count,
  cast(null as int64) as system_down_count,
  cast(null as int64) as connected_device_count,
  
  -- Device/cart metrics
  cast(coalesce(dv.total_device_count, 0) as int64) as total_device_count,
  cast(null as int64) as total_carts,
  cast(null as int64) as pushout_24h,
  
  -- Work orders
  cast(coalesce(wo.open_work_order_count, 0) as int64) as open_work_order_count,
  coalesce(wo.open_work_order_count, 0) > 0 as has_open_work_order,
  
  -- Downtime
  cast(coalesce(dt.total_downtime_minutes_30d, 0) as int64) as total_downtime_minutes_30d,
  cast(coalesce(dt.uptime_pct_30d, 1.0) as float64) as uptime_pct_30d,
  
  -- Timestamps
  ss.last_alert_start,
  timestamp_diff(sn.snapshot_ts, ss.first_open_alert_time, minute) as current_outage_minutes,
  cast(null as timestamp) as last_video_at,
  sn.snapshot_ts as last_refreshed_at,
  
  -- Store hierarchy
  s.brand,
  s.ultimate_parent,
  s.level_1, s.level_2, s.level_3, s.level_4, s.level_5, s.level_6, s.level_7,
  
  -- System install (not available in POC)
  cast(null as bool) as has_purchek,
  cast(null as string) as purchek_install_date,
  cast(null as bool) as has_containment,
  cast(null as string) as containment_install_date,
  
  -- Cases (not available in POC)
  cast(null as int64) as open_case_count,
  cast(null as bool) as has_open_case,
  
  -- Option B: issue-level columns
  concat(s.store_id, '|', coalesce(oa.incident_id, '-')) as row_key,
  cast(coalesce(ss.issue_count, 0) as int64) as issue_count,
  cast(oa.issue_rank as int64) as issue_rank,
  oa.incident_id as issue_id,
  coalesce(oa.alert_name, 'No open issues') as issue,
  case 
    when oa.severity in ('Critical', 'Urgent', 'Store Action Needed') then 'RED'
    when oa.severity = 'Warning' then 'YELLOW'
    else null
  end as issue_color,
  dd.installed_location as location,
  coalesce(st.next_step_action, aty.not_started_next_step_action) as next_steps,
  oa.assignee_team_name as responsible,
  cast(null as string) as open_case,
  wo.open_work_orders,
  cast(null as string) as pending_po,
  oa.alert_time as issue_started_at,
  
  -- Tenant (for row policy)
  s.tenant_id

from stores as s
cross join snap as sn
left join store_status as ss on ss.store_id = s.store_id
left join open_alerts as oa on oa.store_id = s.store_id
left join top_type as tt on tt.store_id = s.store_id
left join devices as dv on dv.store_id = s.store_id
left join downtime as dt on dt.store_id = s.store_id
left join open_wo as wo on wo.store_id = s.store_id
left join {{ ref('dim_device') }} as dd on dd.device_id = oa.device_id
left join {{ ref('status') }} as st on st.status_id = oa.status_id
left join {{ ref('dim_alert_type') }} as aty on aty.alert_type_id = oa.alert_type_id
