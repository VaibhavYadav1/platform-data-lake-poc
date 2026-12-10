-- Test that the seed has stores with 0, 1 and 2+ issues
with issue_distribution as (
  select
    countif(issue_count = 0) as stores_with_0_issues,
    countif(issue_count = 1) as stores_with_1_issue,
    countif(issue_count >= 2) as stores_with_2plus_issues
  from {{ ref('mv_store_health_json') }}
)
select
  'Seed missing stores with 0, 1 or 2+ issues' as failure_reason
from issue_distribution
where stores_with_0_issues = 0
   or stores_with_1_issue = 0
   or stores_with_2plus_issues = 0
