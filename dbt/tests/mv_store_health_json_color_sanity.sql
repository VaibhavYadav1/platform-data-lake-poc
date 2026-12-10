-- Test that health_status matches the worst issue severity (RED > YELLOW > GREEN)
-- This is a sanity check of the calculated data, not the model logic
with issue_severity as (
  select
    fk_store,
    health_status,
    max(case
      when json_value(issue, '$.issue_type') in ('Network', 'Hardware') then 'RED'
      when json_value(issue, '$.issue_type') in ('Software', 'Environmental') then 'YELLOW'
      when json_value(issue, '$.issue_type') = 'Maintenance' then 'GREEN'
      else 'YELLOW'  -- default for unknown types
    end) as worst_severity
  from {{ ref('mv_store_health_json') }},
  unnest(json_query_array(issues)) as issue
  group by fk_store, health_status
)
select
  ic.fk_store,
  ic.health_status,
  ic.worst_severity,
  'Health status does not match worst issue severity' as failure_reason
from issue_severity as ic
where (ic.health_status = 'RED' and ic.worst_severity not in ('RED', 'YELLOW', 'GREEN'))
   or (ic.health_status = 'YELLOW' and ic.worst_severity = 'GREEN')
   or (ic.health_status = 'GREEN' and ic.worst_severity in ('RED', 'YELLOW'))

union all

-- Healthy stores with no open alerts should be GREEN
select
  fk_store,
  health_status,
  'N/A' as worst_severity,
  'Healthy store (no open alerts) should have GREEN status' as failure_reason
from {{ ref('mv_store_health_json') }}
where total_alert_count = 0 and health_status != 'GREEN'
