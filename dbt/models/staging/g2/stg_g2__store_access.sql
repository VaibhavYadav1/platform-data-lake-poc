{{ config(enabled=var('enable_store_access', false)) }}
-- Current state per key from the append-only change stream (A10).
-- Declared empty_columns allow a typed empty fallback if raw_g2.g2_store_access has not been created yet.
{{ cdc_current_state(
    source('raw_g2', 'g2_store_access'),
    ['principal', 'crm_account_id'],
    empty_columns={'principal': 'string', 'crm_account_id': 'string', 'granted_at': 'timestamp'}
) }}
