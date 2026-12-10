-- Option B grain check (ticket acceptance: a store with 0, 1 and 2+ issues). Returns a row for any store whose row count is wrong:
-- a healthy store must have exactly 1 row, a store with N open issues must have exactly N rows.
-- Also: every active store in mv_store_health must appear, and no store may be missing or extra.
with b as (
  select fk_store as store_id, count(*) as row_count, max(issue_count) as issue_count
  from {{ ref('mv_store_health_option_B') }}
  group by fk_store
)
select
  coalesce(b.store_id, s.store_id) as store_id,
  b.row_count,
  b.issue_count
from {{ ref('mv_store_health') }} as s
full join b on b.store_id = s.store_id
where b.store_id is null
   or s.store_id is null
   or b.row_count != greatest(b.issue_count, 1)
