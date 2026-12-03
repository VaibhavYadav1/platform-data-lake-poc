# Specs

**Owner:** Dev 5  
**Tasks:** 0.7, B1  
**Last Updated:** [Current Date] - Task 0.7 completed

---

## Task 0.7: Case Event Avro Schema ✅

**Status:** CONFIRMED (derived from main branch dbt models @ d5fbcaa)  
**Confirmed by:** Analysis of `stg_lpos__case_event` and `fct_case` models

### Avro Schema: `case_event.avsc`

```json
{
  "type": "record",
  "name": "CaseEvent",
  "namespace": "poc.lpos",
  "doc": "Case lifecycle event from LPOS simulator",
  "fields": [
    {
      "name": "event_id",
      "type": "string",
      "doc": "Unique event identifier (primary key for deduplication)"
    },
    {
      "name": "case_id",
      "type": "string",
      "doc": "Case identifier (multiple events per case)"
    },
    {
      "name": "event_type",
      "type": "string",
      "doc": "CASE_OPENED, CASE_UPDATED, or CASE_CLOSED"
    },
    {
      "name": "event_ts",
      "type": {
        "type": "long",
        "logicalType": "timestamp-micros"
      },
      "doc": "Event timestamp in MICROSECONDS (not milliseconds)"
    },
    {
      "name": "g2_store_id",
      "type": "string",
      "doc": "Store ID from G2 (validated in staging, DQ44)"
    },
    {
      "name": "offender_token",
      "type": ["null", "string"],
      "default": null,
      "doc": "Opaque offender identifier (personal data)"
    },
    {
      "name": "case_status",
      "type": "string",
      "doc": "OPEN, UNDER_REVIEW, or CLOSED"
    },
    {
      "name": "loss_amount",
      "type": ["null", "double"],
      "default": null,
      "doc": "Monetary loss amount (nullable)"
    },
    {
      "name": "items_count",
      "type": ["null", "int"],
      "default": null,
      "doc": "Number of items involved (nullable)"
    }
  ]
}
```

### Field Specifications

**Required Fields:**

- `event_id` (string): Unique event identifier - primary key
- `case_id` (string): Case identifier - business key
- `event_type` (string): CASE_OPENED | CASE_UPDATED | CASE_CLOSED
- `event_ts` (timestamp-micros): Event timestamp in **MICROSECONDS**
- `g2_store_id` (string): Store ID from G2 system
- `case_status` (string): OPEN | UNDER_REVIEW | CLOSED

**Nullable Fields:**

- `offender_token` (string?): Opaque offender identifier (PII)
- `loss_amount` (double?): Monetary loss amount
- `items_count` (int?): Number of items involved

### Critical Notes

1. **Timestamp Format:** `event_ts` uses `timestamp-micros` (MICROSECONDS, not milliseconds)
   - Correct: `1794996003000000` (μs)
   - Wrong: `1794996003000` (ms → year 1970)

2. **Store ID Field:** Uses `g2_store_id` (not `store_id`) for clarity
   - Validated against `stg_g2__stores` in staging
   - Unknown stores flagged with DQ44

3. **Personal Data:** `offender_token` is PII
   - Must be opaque (never actual names)
   - Requires anonymization for external sharing

### JSON Encoding for Nullable Fields ✅

**Status:** CONFIRMED via A6 Step 5 testing (2026-11-26)

**Result:** Google Pub/Sub with Avro schema validation requires **WRAPPED format** for union types.

**Wrapped Format (REQUIRED):**

```json
{
  "event_id": "evt-001",
  "case_id": "case-001",
  "event_type": "CASE_OPENED",
  "event_ts": 1704067200000000,
  "g2_store_id": "store-123",
  "case_status": "OPEN",
  "offender_token": { "string": "tok-abc" },
  "loss_amount": { "double": 240.5 },
  "items_count": { "int": 3 }
}
```

**For null values, use JSON null:**

```json
{
  "offender_token": null,
  "loss_amount": null,
  "items_count": null
}
```

**Critical Rules:**

1. **ALL fields must be present** in the JSON payload, even nullable ones
2. **Non-null union values must be wrapped**: `{"type": value}`
   - `{"string": "value"}` for string fields
   - `{"double": 123.45}` for double fields
   - `{"int": 42}` for int fields
3. **Null values use plain JSON null**: `"fieldName": null`
4. **Missing fields cause validation failure** even if they have defaults in Avro schema

**Test Results:**

- ✓ Message with all nulls: SUCCESS
- ✓ Message with wrapped non-null values: SUCCESS
- ✗ Message with plain (unwrapped) values: REJECTED (schema validation failed)
- ✗ Message with missing nullable fields: REJECTED (field not found error)

**A7 Implementation:** Use wrapped format for all nullable fields with non-null values

### Data Quality Rules

**DQ35: Duplicate Detection**

- ~2% of events published twice (same `event_id`, different `message_id`)
- Detected in staging: `count(*) over (partition by event_id) as copies_received`
- Deduplication: Keep first by `publish_time, message_id`

**DQ44: Unknown Store Validation**

- ~1% of events with invalid `g2_store_id` (not in `stg_g2__stores`)
- Never use probe store S999 for defects
- Flagged in staging: `is_unknown_store = true`
- Cases at unknown stores: `tenant_id = null`, `_dq_status = 'WARN'`

### Usage in dbt Models

**Source:** `raw_lpos.case_event`

- Dataset: `raw_lpos` (created by A6)
- Table: `case_event` (partitioned by `publish_time`)
- Loaded at: `publish_time`
- Freshness: warn 5min, error 30min

**Staging:** `stg_lpos__case_event`

- Input: `raw_lpos.case_event` (with duplicates)
- Output: 1 row per `event_id` (deduplicated)
- Validation: `is_unknown_store` flag (DQ44)
- Tests: unique `event_id`, not null, accepted event_types

**Facts:** `fct_case`

- Input: `stg_lpos__case_event`
- Output: 1 row per `case_id` (latest state)
- Incremental: merge on `case_id`
- Partitioned by: `case_date`

### Implementation Status

- [x] Schema confirmed from main branch dbt models (Task 0.7)
- [x] Documented in specs.md (Task 0.7)
- [x] Avro schema file created (A6 Step 1)
- [x] Pub/Sub infrastructure deployed (A6 Steps 2-4)
- [x] JSON encoding tested and confirmed (A6 Step 5-6)
- [ ] Publisher implemented with wrapped encoding (A7)
- [ ] Cloud deployment with sa-simulator (A8)

---

## Task B1: CRM Export Specification

**Status:** DRAFT for review. Sources: `GKS-POC-Phase2-POC-B-crm-data-model-and-integration` (sections 5.2, 5.3, 6.1, 7.1, 10, 11) and `GKS-POC-Phase2-schema.html` (CRM entities).  
**Owner:** Dev 5 · **Blocks:** B2 (simulator), B6 (customer type mapping)  
**Marking:** items are **Approved** (stated in the POC B plan) or **Proposed** (stated only in the schema proposal, awaiting confirmation). Nothing here is added from outside those two documents. What the code does today is listed separately in section B1.9.

### B1.1 Purpose

The CRM export is a stand-in for the client's CRM system. It delivers a full hourly snapshot of accounts, CRM stores and work orders. One agreed contract is shared by the simulator (B2, writer) and the loader `poc-crm-loader` (B3, reader).

### B1.2 Folder structure (Approved)

```text
crm/
  export_ts=<timestamp>/
    account.csv
    store.csv
    work_order.csv
    manifest.json
```

- One folder per export, written once and never changed.
- A new export every hour.
- Folder name format: `export_ts=<timestamp>`. The exact timestamp format is an open question (B1.10, Q1).

### B1.3 Manifest-last rule (Approved)

1. The three CSV files are written first.
2. `manifest.json` is written **last**. Its presence signals that the folder is complete.
3. The loader must not process a folder until its manifest exists and every listed file passes validation (file present, size matches, MD5 matches).
4. The check is the one already used by `upload-file-validator-data-lake-poc`.

### B1.4 Manifest structure

**Approved:** the manifest lists each export file with its file name, file size and MD5 checksum.

**Proposed (schema document):** the manifest has the same fields as `build_manifest()` in `data-gen-upload-data-lake-poc`, so the POC 1 check works unchanged.

| Field | Type | Required | Meaning | Status |
| --- | --- | --- | --- | --- |
| `batch` | string | yes | Folder name, `export_ts=<yyyymmddThhmmss>` | Proposed |
| `timestamp` | string | yes | The stamp, `yyyymmddThhmmss` | Proposed |
| `files` | array | yes | One entry per CSV, in order: `account.csv`, `store.csv`, `work_order.csv` | Proposed |
| `files[].name` | string | yes | File name | Approved |
| `files[].size` | integer | yes | Size in bytes | Approved |
| `files[].md5` | string | yes | MD5 checksum (the schema document says Base64, as Cloud Storage reports it) | Approved (MD5); encoding Proposed |

### B1.5 CSV files (Approved column lists)

General rules, from the approved plan:

- Each file is a full snapshot of its entity for that export.
- The loader skips the header row (`skip_leading_rows=1`), so each file has one header row.
- `export_ts` is a column in every file and is preserved when loading.
- Types and required columns below come from the schema document and are **Proposed**: the approved plan gives column lists only.

#### account.csv

| Column | Type | Required | Meaning |
| --- | --- | --- | --- |
| `account_id` | STRING | yes (key) | Unique CRM account identifier |
| `account_name` | STRING | yes | Account name |
| `customer_type_code` | STRING | yes | CRM option-set code (B1.7) |
| `status` | STRING | yes | `Active` or `Inactive` |
| `parent_account_id` | STRING | no | Parent account. Empty = top-level account (a tenant) |
| `primary_contact_name` | STRING | no | Primary contact name. Personal data |
| `primary_contact_email` | STRING | no | Primary contact email. Personal data |
| `updated_at` | TIMESTAMP | yes | When the account record was updated |
| `export_ts` | TIMESTAMP | yes | Export timestamp |

Rules (Approved): accounts are never deleted, they become `Inactive`. The export must show account type changes and status changes between snapshots, and must be able to plant at least one unknown customer type code.

#### store.csv

| Column | Type | Required | Meaning |
| --- | --- | --- | --- |
| `crm_store_id` | STRING | yes (key) | Unique CRM store identifier |
| `account_id` | STRING | yes | CRM account that owns the store |
| `g2_store_id` | STRING | yes | Matching G2 store identifier |
| `status` | STRING | yes | `Active` or `Inactive`. Only an Active record assigns a tenant |
| `updated_at` | TIMESTAMP | yes | When the store record was updated |
| `export_ts` | TIMESTAMP | yes | Export timestamp |

Rules (Approved): every CRM store record carries its `account_id`. `g2_store_id` is required for store matching.

#### work_order.csv

| Column | Type | Required | Meaning |
| --- | --- | --- | --- |
| `work_order_id` | STRING | yes (key) | Unique work-order identifier |
| `account_id` | STRING | yes | Associated CRM account |
| `crm_store_id` | STRING | yes | Associated CRM store |
| `g2_device_id` | STRING | no | Associated G2 device. Empty when the work is not on one device |
| `work_type` | STRING | yes | Work-order category |
| `status` | STRING | yes | Work-order status |
| `opened_at` | TIMESTAMP | yes | When the work order was opened |
| `closed_at` | TIMESTAMP | no | When it was closed. Empty while open |
| `updated_at` | TIMESTAMP | yes | When the work order was updated |
| `export_ts` | TIMESTAMP | yes | Export timestamp |

Rule (Approved): `g2_device_id` is part of the work-order source schema.

### B1.6 Proposed value lists and ID patterns (not approved)

These appear only in the schema proposal. They are not requirements until confirmed (B1.10, Q4, Q5).

| Item | Proposed |
| --- | --- |
| Account ID | `^ACC\d{5}$`, for example `ACC00001` |
| CRM store ID | `^CST\d{5}$`, for example `CST00001` |
| Work-order ID | `^WO\d{6}$`, for example `WO000001` |
| Customer type code | `^1000000\d{2}$` |
| `work_type` | `INSTALL`, `REPAIR`, `INSPECTION`, `REMOVAL` |
| Work-order `status` | `OPEN`, `IN_PROGRESS`, `CLOSED`, `CANCELLED` |

### B1.7 Customer type codes (Approved)

| CRM code | Enum | Meaning | Customer? |
| --- | --- | --- | --- |
| `100000000` | `CUSTOMER` | Customer | Yes |
| `100000001` | `VENDOR` | Vendor | No |
| `100000002` | `PARTNER` | Partner | No |
| `100000003` | `PROSPECT` | Prospect | No |
| any other code | `UNKNOWN` | Unrecognized type | No (raises DQ36) |

An account is a customer only when its type is `CUSTOMER` **and** its status is `Active`. The mapping lives in the dbt seed `seeds/map_customer_type.csv` and the `is_customer()` macro. The literals `'CUSTOMER'` and `100000000` appear nowhere else (checked by `scripts/ci/check_single_definition.py`).

### B1.8 Export behaviour the writer must support (Approved)

- Generate hourly snapshots.
- Generate account type changes and status changes between snapshots.
- Plant at least one unknown customer type code (for DQ36).
- Support `--big-change`: more than half of the accounts change; the approved acceptance scenario uses 60% (for DQ42 and AT-21).
- Compute file sizes and MD5 checksums and write `manifest.json` last.
- Done when an export folder appears every hour with a complete manifest.

### B1.9 What the current code does (observed, not part of the approved plan)

Recorded so reviewers can compare the code with this specification. Where they differ, see B1.10.

| Item | `simulator/crm_export.py` and `loaders/crm/crm_loader.py` today |
| --- | --- |
| Folder name | `export_ts=<YYYYMMDDTHHMMSSZ>`, for example `export_ts=20261120T080000Z` |
| Manifest fields | `export_ts` (the stamp) and `files[]` with `name`, `size`, `md5`. No `batch` or `timestamp` |
| MD5 encoding in the manifest | Hex. The loader converts the Base64 value Cloud Storage reports to hex before comparing |
| CSV timestamps | ISO 8601 UTC, `YYYY-MM-DDTHH:MM:SSZ`; empty string for no value |
| CSV encoding | UTF-8, written as bytes so that line endings are not changed (a Windows write once failed the size and MD5 check) |
| Header | Must equal the landing table columns exactly, in the order listed in B1.5 |
| Per-row check | Every row has one value per column and an `export_ts` equal to the folder's stamp |
| Unknown type code planted | `999999999` on account `ACC99999` |
| Loader file-to-table map | `account.csv` to `raw_crm.account_landing`, `store.csv` to `raw_crm.store_landing`, `work_order.csv` to `raw_crm.work_order_landing` |

### B1.10 Open questions

| # | Question | Why it matters |
| --- | --- | --- |
| Q1 | **Folder timestamp format.** The schema document shows `export_ts=<yyyymmddThhmmss>` (no `Z`, regex `^export_ts=\d{8}T\d{6}$`). The code writes and reads `...Z`. Which is the contract? | The loader's folder parsing and the manifest `batch` check depend on it |
| Q2 | **Manifest shape.** The schema document proposes `batch`, `timestamp`, `files[]` (same as the POC 1 manifest). The code writes `export_ts` and `files[]`. Keep one? | The POC 1 check "works unchanged" only with the schema-document shape |
| Q3 | **MD5 encoding.** The schema document says Base64. The code writes hex. Which one? | The loader and any reused POC 1 check must agree |
| Q4 | **ID patterns, value lists, types and required columns** (B1.6, B1.5) are proposals only. Confirm or reject. This is also a B1 sub-step in the plan | The plan lists the columns but not their types or which are required |
| Q5 | **Work-type list.** The proposal is `INSTALL, REPAIR, INSPECTION, REMOVAL`. The code also produces `MAINTENANCE` and `UPGRADE` | Values outside the list would be flagged or rejected |
| Q6 | **CSV value format.** The plan does not set the timestamp format, the encoding, the delimiter or how empty values are written | The loader's explicit schema must parse the files |
| Q7 | **Optional fields.** The plan says to confirm or reject the optional fields; which are kept (for example the extra load-log columns, `hierarchy_depth`, `tenant_reason`, `is_open`)? | They are built but not approved |
| Q8 | **Bucket name and environment folder configuration** are not specified in the plan | Required for deployment |

### B1.11 Implementation Status

- [x] Folder layout, manifest-last rule and the three file column lists documented (this section)
- [x] Customer type codes documented
- [ ] Open questions Q1–Q8 answered by the owner
- [ ] Proposed items (B1.6) confirmed or rejected
- [ ] Spec reviewed and agreed with the B2 and B3 owner (Dev 3)

---

## Appendix: Other Specifications

_To be written._

- Tenant model
- Appendix A mapping
- Personal-data inventory
- Store-health rules
- Golden scenarios
