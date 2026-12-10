-- Test that issue_count equals array length and healthy stores have correct values
select
  fk_store,
  issue_count,
  array_length(json_query_array(issues)) as actual_length,
  to_json_string(issues) as issues_string,
  issue_types,
  'Mismatch between issue_count and actual array length, or incorrect healthy store values' as failure_reason
from {{ ref('mv_store_health_json') }}
where issue_count != array_length(json_query_array(issues))
   or (issue_count = 0 and (to_json_string(issues) != '[]' or issue_types != ','))
