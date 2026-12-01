{{ config(enabled=var('enable_store_access', false)) }}
-- Current state per key from the append-only change stream (A10).
-- Off until raw_g2.g2_store_access exists: Datastream creates it once G2 store_access has rows
-- (python -m simulator store-access-seed). Then: dbt build --vars '{enable_store_access: true}' (or set it in
-- dbt_project.yml) and uncomment map_tenant_access in orchestration/publish/tables.yaml (D3).
{{ cdc_current_state(source('raw_g2', 'g2_store_access'), ['principal', 'crm_account_id']) }}
