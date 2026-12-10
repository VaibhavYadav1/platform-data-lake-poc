-- Test that every issues_json in the seed is valid JSON and an array
select
  fk_store,
  issues_json,
  'issues_json is not valid JSON or not an array' as failure_reason
from {{ ref('seed_store_health_json') }}
where safe.parse_json(issues_json) is null
   or json_type(safe.parse_json(issues_json)) != 'array'
