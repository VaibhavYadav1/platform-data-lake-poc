{#
  A10: current state per key from Datastream's append-only change log (docs/poc2/cdc.md, A4).

  - Newest change per key decides is_deleted / deleted_at / _source_updated_at.
  - Newest non-delete change supplies the column values (a DELETE row carries only the key).
  - Order: source_timestamp, then the WAL position (LSN) from sort_keys[1], parsed from hex.
    change_sequence_number is NOT used: it isn't zero-padded, so it doesn't sort as text (cdc.md 4.5).
    Backfill rows have no LSN (NULL here) and lose a tie against a change with the same timestamp.
  - empty_columns: {column: BigQuery type} for a source table that may not exist yet. Datastream creates no table
    for an empty source table (g2_store_access until its first row); without this the build fails. The view is then
    empty but typed, and the next dbt build after the table appears reads the real change log.
#}
{% macro cdc_current_state(source_relation, key_columns, empty_columns=none) %}
{%- set keys = key_columns | join(', ') -%}
{%- set newest_first = '_source_updated_at desc, _lsn_hi desc nulls last, _lsn_lo desc nulls last' -%}
{%- set source_exists = true -%}
{%- if execute and empty_columns is not none -%}
  {%- set source_exists = adapter.get_relation(
        database=source_relation.database,
        schema=source_relation.schema,
        identifier=source_relation.identifier) is not none -%}
{%- endif -%}
{%- if not source_exists %}
-- {{ source_relation }} doesn't exist yet (no rows in the source table): typed, empty
select
  {%- for column, data_type in empty_columns.items() %}
  cast(null as {{ data_type }}) as {{ column }},
  {%- endfor %}
  cast(null as bool)      as is_deleted,
  cast(null as timestamp) as deleted_at,
  cast(null as timestamp) as _source_updated_at
from unnest([1])
where false
{%- else %}
with changes as (
  select
    t.* except (datastream_metadata),
    timestamp_millis(t.datastream_metadata.source_timestamp) as _source_updated_at,
    t.datastream_metadata.change_type = 'DELETE'             as _is_delete,
    safe_cast(concat('0x', split(nullif(t.datastream_metadata.sort_keys[safe_offset(1)], ''), '/')[safe_offset(0)]) as int64) as _lsn_hi,
    safe_cast(concat('0x', split(nullif(t.datastream_metadata.sort_keys[safe_offset(1)], ''), '/')[safe_offset(1)]) as int64) as _lsn_lo
  from {{ source_relation }} as t
),
latest_change as (   -- the newest change of any kind
  select {{ keys }}, _is_delete as is_deleted, _source_updated_at
  from changes
  qualify row_number() over (partition by {{ keys }} order by {{ newest_first }}) = 1
),
latest_image as (    -- the newest full row; a DELETE row may carry only the key
  select * except (_is_delete, _source_updated_at, _lsn_hi, _lsn_lo)
  from changes
  where not _is_delete
  qualify row_number() over (partition by {{ keys }} order by {{ newest_first }}) = 1
)
select
  i.* except (updated_at),
  c.is_deleted,
  if(c.is_deleted, c._source_updated_at, null) as deleted_at,
  c._source_updated_at
from latest_change as c
join latest_image as i using ({{ keys }})
{%- endif %}
{% endmacro %}
