-- Test JSON query functions and helper string filtering
-- Part 1: Verify JSON_VALUE works on first issue
with first_issue_check as (
  select
    fk_store,
    json_value(issues, '$[0].issue') as first_issue_text
  from {{ ref('mv_store_health_json') }}
  where issue_count > 0
),

-- Part 2: UNNEST filter on issue_type = 'Network'
unnest_network_stores as (
  select distinct fk_store
  from {{ ref('mv_store_health_json') }},
  unnest(json_query_array(issues)) as issue
  where json_value(issue, '$.issue_type') = 'Network'
),

-- Part 3: Helper string filter issue_types LIKE '%,Network,%'
helper_network_stores as (
  select fk_store
  from {{ ref('mv_store_health_json') }}
  where issue_types like '%,Network,%'
),

-- Compare UNNEST and helper string results
mismatch as (
  select fk_store, 'in unnest but not in helper' as issue
  from unnest_network_stores
  where fk_store not in (select fk_store from helper_network_stores)
  
  union all
  
  select fk_store, 'in helper but not in unnest' as issue
  from helper_network_stores
  where fk_store not in (select fk_store from unnest_network_stores)
)

-- Fail if JSON_VALUE returns null for stores with issues, or if UNNEST and helper don't match
select
  fk_store,
  'JSON_VALUE returned null for store with issues' as failure_reason
from first_issue_check
where first_issue_text is null

union all

select
  fk_store,
  issue as failure_reason
from mismatch
