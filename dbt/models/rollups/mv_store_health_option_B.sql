{{ config(materialized='table', cluster_by=['tenant_id', 'fk_store']) }}
-- Option B (multi-row) for the mv_store_health research ticket.
-- Built and published like mv_store_health: dbt build puts it in build_<env>, publish.py copies it to wh_<env> (tables.yaml).
-- Columns 1 to 38 copy the real gks-dw-dev01.g2_dwh.mv_store_health schema (same names, types and order).
-- Columns 39 onward are the Option B additions: one row per open issue, one row when the store is healthy, plus tenant_id last.
-- A store with 2 open issues gives 2 rows. Store-level columns repeat on every row of the store: do not sum them across rows.
-- Real columns the POC has no data for are typed nulls (marked NO POC SOURCE). health_status maps our colours:
-- RED to Critical, YELLOW to Warning, GREEN to Healthy.
with issues as (
  select
    h.store_id,
    h.incident_id,
    h.alert_name,
    h.effective_color,
    h.alert_time,
    h.is_unclassified,
    fa.device_id,
    fa.assignee_team_name,
    fa.status_id,
    h.alert_type_id,
    row_number() over (
      partition by h.store_id
      order by case when h.effective_color = 'RED' then 4
                    when h.effective_color = 'YELLOW' and not h.is_unclassified then 3
                    when h.is_unclassified then 2
                    else 1 end desc,
               h.alert_time, h.incident_id
    ) as issue_rank
  from {{ ref('mv_incident_health') }} as h
  join {{ ref('fct_alert') }}          as fa on fa.incident_id = h.incident_id
  where h.is_open
),
per_store as (
  select
    store_id,
    count(*)        as issue_count,
    min(alert_time) as first_open_alert_time
  from issues
  group by store_id
),
top_type as (   -- most frequent open alert name at the store, ties: oldest first
  select store_id, alert_name as top_alert_type
  from (
    select store_id, alert_name, count(*) as n, min(alert_time) as first_time
    from issues
    group by store_id, alert_name
  )
  where true   -- BigQuery needs a WHERE, GROUP BY or HAVING beside QUALIFY
  qualify row_number() over (partition by store_id order by n desc, first_time, alert_name) = 1
),
devices as (
  select store_id, count(*) as total_device_count
  from {{ ref('dim_device') }}
  group by store_id
),
open_wo as (   -- store level: a work order is not linked to one alert
  -- Reads the CRM intermediate tables, not fct_work_order: same open rule (OPEN, IN_PROGRESS) and the same store link,
  -- without the account chain (and its PII column) that fct_work_order builds on.
  select
    cs.g2_store_id                                                as store_id,
    count(*)                                                      as open_work_order_count,
    string_agg(wo.work_order_id order by wo.opened_at, wo.work_order_id) as open_work_orders
  from {{ ref('int_crm__work_order') }} as wo
  join {{ ref('int_crm__store') }}      as cs on cs.crm_store_id = wo.crm_store_id
  where wo.status in ('OPEN', 'IN_PROGRESS') and cs.g2_store_id is not null
  group by cs.g2_store_id
)
select
  -- real mv_store_health columns, in the real order
  s.store_id                                                          as fk_store,
  s.store_name,
  case s.status_color when 'RED' then 'Critical'
                      when 'YELLOW' then 'Warning'
                      else 'Healthy' end                              as health_status,
  cast(null as int64)                                                 as urgent_alert_count,      -- NO POC SOURCE (suppression flag)
  cast(null as int64)                                                 as other_alert_count,       -- reserved in the real table too
  cast(s.total_alert_count as int64)                                  as total_alert_count,
  cast(s.red_alert_count as int64)                                    as critical_alert_count,
  cast(s.yellow_alert_count + s.unclassified_alert_count as int64)    as warning_alert_count,
  tt.top_alert_type,
  cast(null as int64)                                                 as containment_alert_count, -- NO POC SOURCE
  cast(null as int64)                                                 as purchek_alert_count,     -- NO POC SOURCE
  cast(null as int64)                                                 as system_down_count,       -- NO POC SOURCE
  cast(null as int64)                                                 as connected_device_count,  -- NO POC SOURCE
  cast(coalesce(dv.total_device_count, 0) as int64)                   as total_device_count,
  cast(null as int64)                                                 as total_carts,             -- NO POC SOURCE
  cast(null as int64)                                                 as pushout_24h,             -- reserved in the real table too
  cast(coalesce(wo.open_work_order_count, 0) as int64)                as open_work_order_count,
  coalesce(wo.open_work_order_count, 0) > 0                           as has_open_work_order,
  cast(s.total_downtime_minutes_30d as int64)                         as total_downtime_minutes_30d,
  cast(s.uptime_pct_30d as float64)                                   as uptime_pct_30d,
  s.last_alert_start,
  timestamp_diff(s.snapshot_ts, ps.first_open_alert_time, minute)     as current_outage_minutes,
  cast(null as timestamp)                                             as last_video_at,           -- NO POC SOURCE
  s.snapshot_ts                                                       as last_refreshed_at,
  s.brand,
  s.ultimate_parent,
  s.level_1, s.level_2, s.level_3, s.level_4, s.level_5, s.level_6, s.level_7,
  cast(null as bool)                                                  as has_purchek,             -- NO POC SOURCE
  cast(null as string)                                                as purchek_install_date,    -- NO POC SOURCE
  cast(null as bool)                                                  as has_containment,         -- NO POC SOURCE
  cast(null as string)                                                as containment_install_date,-- NO POC SOURCE
  cast(null as int64)                                                 as open_case_count,         -- NO POC SOURCE
  cast(null as bool)                                                  as has_open_case,           -- NO POC SOURCE
  -- Option B additions: one row per issue
  concat(s.store_id, '|', coalesce(i.incident_id, '-'))               as row_key,
  cast(coalesce(ps.issue_count, 0) as int64)                          as issue_count,
  cast(i.issue_rank as int64)                                         as issue_rank,
  i.incident_id                                                       as issue_id,
  coalesce(i.alert_name, 'No open issues')                            as issue,
  i.effective_color                                                   as issue_color,
  dd.installed_location                                               as location,
  coalesce(stt.next_step_action, aty.not_started_next_step_action)    as next_steps,
  i.assignee_team_name                                                as responsible,
  cast(null as string)                                                as open_case,               -- NO POC SOURCE (no case link)
  wo.open_work_orders,
  cast(null as string)                                                as pending_po,              -- NO POC SOURCE
  i.alert_time                                                        as issue_started_at,
  s.tenant_id                                                         as tenant_id   -- not in the real table; publish.py needs it for the tenant row policy
from {{ ref('mv_store_health') }} as s
left join issues                          as i   on i.store_id = s.store_id
left join per_store                       as ps  on ps.store_id = s.store_id
left join top_type                        as tt  on tt.store_id = s.store_id
left join devices                         as dv  on dv.store_id = s.store_id
left join open_wo                         as wo  on wo.store_id = s.store_id
left join {{ ref('dim_device') }}         as dd  on dd.device_id = i.device_id
left join {{ ref('status') }}             as stt on stt.status_id = i.status_id
left join {{ ref('dim_alert_type') }}     as aty on aty.alert_type_id = i.alert_type_id
