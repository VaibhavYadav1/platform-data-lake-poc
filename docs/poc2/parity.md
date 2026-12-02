# Parity

**Owner:** Dev 1, Dev 5  
**Tasks:** C4, C6  
**Status:** To be executed

## C4: Parity for Alert Tables and Dimensions (AT-26a)

### Overview

This document explains the parity verification between POC 2 (dbt implementation) and POC 1 (baseline) for alert tables and dimensions.

### Baseline

- **Location:** `data-lake-poc-512405.poc1_baseline`
- **Source:** POC 1 tables frozen after one `clean` batch (task 0.3)
- **Tables included:**
  - `fct_alert_incident` → `fct_alert`
  - `fct_alert_history` → `fct_alert_history`
  - `dim_store` → `dim_store`
  - `dim_device` → `dim_device`
  - `dim_alert_type` → `dim_alert_type`
  - `dim_brand` → (folded into `dim_store`)

### Parity Scripts

Located in `scripts/parity/`:

| Script | Compares | Key Differences Expected |
|--------|----------|--------------------------|
| `fct_alert.sql` | POC 1 `fct_alert_incident` vs POC 2 `fct_alert` | New columns: tenant_id, is_deleted, deleted_at, assignee_token, assignee_team_name, lineage columns |
| `fct_alert_history.sql` | POC 1 `fct_alert_history` vs POC 2 `fct_alert_history` | New columns: tenant_id, is_deleted, deleted_at, lineage columns |
| `dim_store.sql` | POC 1 `dim_store` + `dim_brand` vs POC 2 `dim_store` | Brand columns folded in; new: tenant_id, is_customer_store |
| `dim_device.sql` | POC 1 `dim_device` vs POC 2 `dim_device` | New columns: tenant_id, lineage columns |
| `dim_alert_type.sql` | POC 1 `dim_alert_type` vs POC 2 `dim_alert_type` | Minimal changes; lineage columns added |
| `assignee_users.sql` | POC 1 user count vs POC 2 distinct assignee_token count | Verifies tokenization preserves distinct users |

### How to Run

```bash
cd scripts/parity
python run_parity.py --project gks-datalake-poc2-dev --user <your_user>
```

**Prerequisites:**
1. Build dbt models locally: `dbt build --target local --vars '{g2_raw_dataset: raw_g2_parity}'`
2. Requires read access to `data-lake-poc-512405.poc1_baseline`

### Expected Results

**Zero differences** in business keys and comparable columns, except:

1. **New columns in POC 2** (not compared):
   - `tenant_id` (new in every tenant-scoped table)
   - `is_customer_store` (new in dim_store)
   - `is_deleted`, `deleted_at` (soft delete columns)
   - `assignee_token`, `assignee_team_name` (replaces user/team foreign keys)
   - Lineage columns: `_source_system`, `_source_updated_at`, `_dbt_loaded_at`, `_dbt_invocation_id`

2. **Column renames** (mapped in queries):
   - `created_at` → `alert_time` (fct_alert)
   - `resolved_at` → `resolved_time` (fct_alert)
   - `event_timestamp` → timestamp columns in history

3. **Brand folding** (dim_store):
   - POC 1: separate `dim_brand` table
   - POC 2: brand columns joined into `dim_store`

### Acceptable Differences

Document any rows that differ and explain why:

- **Quarantined incidents:** POC 2 may exclude rows that fail DQ33, DQ34, DQ38 (unknown device/store, future time, resolved before opened)
- **Deleted incidents:** POC 2 marks with `is_deleted=true` instead of removing
- **Data type differences:** Timestamps may have microsecond precision differences

### Results (To Be Completed)

**Last Run:** [DATE]  
**Run By:** [NAME]  
**Command:** `python run_parity.py --project [PROJECT] --user [USER]`

#### fct_alert
- **Rows compared:** [COUNT]
- **Differences:** [COUNT]
- **Status:** ✅ PASS / ⚠️ ACCEPTABLE / ❌ FAIL
- **Notes:** [EXPLANATION]

#### fct_alert_history
- **Rows compared:** [COUNT]
- **Differences:** [COUNT]
- **Status:** ✅ PASS / ⚠️ ACCEPTABLE / ❌ FAIL
- **Notes:** [EXPLANATION]

#### dim_store
- **Rows compared:** [COUNT]
- **Differences:** [COUNT]
- **Status:** ✅ PASS / ⚠️ ACCEPTABLE / ❌ FAIL
- **Notes:** [EXPLANATION]

#### dim_device
- **Rows compared:** [COUNT]
- **Differences:** [COUNT]
- **Status:** ✅ PASS / ⚠️ ACCEPTABLE / ❌ FAIL
- **Notes:** [EXPLANATION]

#### dim_alert_type
- **Rows compared:** [COUNT]
- **Differences:** [COUNT]
- **Status:** ✅ PASS / ⚠️ ACCEPTABLE / ❌ FAIL
- **Notes:** [EXPLANATION]

#### assignee_users (tokenization check)
- **POC 1 distinct users:** [COUNT]
- **POC 2 distinct tokens:** [COUNT]
- **Status:** ✅ PASS / ❌ FAIL
- **Notes:** Counts should match; tokens should be SHA-256 hex strings

---

## C6: Mart Parity / Golden Scenarios (AT-26b)

### Overview

Golden scenarios verify `mv_store_health` logic when POC 1 marts are unavailable.

### Golden Scenarios Seed

**File:** `dbt/seeds/golden_store_health.csv`

Expected scenarios (from task 0.7, docs/poc2/specs.md):

| Scenario | Store ID | Description | Expected Color | Expected Reason |
|----------|----------|-------------|----------------|-----------------|
| 1 | [ID] | [Description] | RED/YELLOW/GREEN | [Reason] |
| 2 | [ID] | [Description] | RED/YELLOW/GREEN | [Reason] |
| 3 | [ID] | [Description] | RED/YELLOW/GREEN | [Reason] |
| 4 | [ID] | [Description] | RED/YELLOW/GREEN | [Reason] |
| 5 | [ID] | [Description] | RED/YELLOW/GREEN | [Reason] |

**Minimum 5 scenarios required, covering:**
- RED: Critical alert (main door open 2+ hours)
- YELLOW_DEGRADED: Degraded service
- YELLOW_UNCLASSIFIED: Alert with no health rule
- GREEN_INFO_ONLY: Only informational alerts
- GREEN_NO_OPEN_ALERTS: All clear

### How to Run

```bash
cd dbt
dbt test --select golden_store_health
```

### Expected Results

**Test passes:** All golden scenario stores match their expected `status_color` and `status_reason` in `mv_store_health`.

### Results (To Be Completed)

**Last Run:** [DATE]  
**Command:** `dbt test --select golden_store_health`  
**Result:** ✅ PASS / ❌ FAIL  
**Rows tested:** [COUNT]  
**Notes:** [EXPLANATION]

---

## Summary

**AT-26a (Parity):** ⏳ Pending execution  
**AT-26b (Golden):** ⏳ Pending execution

**Next Steps:**
1. Run parity queries against frozen baseline
2. Document all differences with explanations
3. Verify golden scenarios seed contains all required scenarios
4. Run golden test and document results
5. Update this document with actual results
