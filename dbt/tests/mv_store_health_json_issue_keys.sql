-- Test that every element of issues has all eight required keys
with expanded as (
  select
    fk_store,
    issue_count,
    issue,
    json_value(issue, '$.issue_type') as has_issue_type,
    json_value(issue, '$.issue') as has_issue,
    json_value(issue, '$.location') as has_location,
    json_value(issue, '$.next_steps') as has_next_steps,
    json_value(issue, '$.responsible') as has_responsible,
    json_value(issue, '$.open_case') as has_open_case,
    json_value(issue, '$.open_work_orders') as has_open_work_orders,
    json_value(issue, '$.pending_po') as has_pending_po
  from {{ ref('mv_store_health_json') }},
  unnest(json_query_array(issues)) as issue
  where issue_count > 0
)
select
  fk_store,
  'Missing required keys in issue object' as failure_reason
from expanded
where has_issue_type is null
   or has_issue is null
   or has_location is null
   or has_next_steps is null
   or has_responsible is null
   or has_open_case is null
   or has_open_work_orders is null
   or has_pending_po is null
