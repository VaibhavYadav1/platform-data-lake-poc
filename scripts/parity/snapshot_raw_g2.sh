#!/usr/bin/env bash
# Task A4 (guide §18, docs/poc2/cdc.md §6): freeze a read-only BigQuery snapshot of raw_g2 into raw_g2_parity
# after Datastream's initial backfill finishes and before continuous simulator ticks begin.
#
# Checks each table for flushed streaming buffers (numRows > 0, no active streamingBuffer) so CLONE never
# snapshots an empty table while Datastream rows sit in the BigQuery write buffer.
set -euo pipefail

PROJECT="${GCP_PROJECT:-gks-datalake-poc2-dev}"
LOCATION="${GCP_LOCATION:-us-central1}"
RAW_DATASET="${RAW_G2_DATASET:-raw_g2}"
PARITY_DATASET="${PARITY_DATASET:-raw_g2_parity}"
WAIT_SECONDS="${BUFFER_WAIT_SECONDS:-120}"

TABLES=(
  g2_brands
  g2_teams
  g2_statuses
  g2_users
  g2_alert_types
  g2_stores
  g2_device_locations
  g2_alert_incidents
  g2_alert_history
  g2_heartbeat
)

bq --project_id="$PROJECT" show --format=none "${PROJECT}:${PARITY_DATASET}" >/dev/null 2>&1 || \
  bq --project_id="$PROJECT" mk --dataset --location="$LOCATION" \
    --description="A4/C4 frozen parity snapshot of ${RAW_DATASET}" \
    "${PROJECT}:${PARITY_DATASET}"

wait_for_flush() {
  local table="$1"
  local elapsed=0
  while (( elapsed <= WAIT_SECONDS )); do
    local meta
    meta="$(bq --project_id="$PROJECT" show --format=json "${PROJECT}:${RAW_DATASET}.${table}")"
    local ready
    ready="$(python3 -c 'import json, sys; d = json.loads(sys.stdin.read()); buf = (d.get("streamingBuffer") or {}).get("estimatedRows", "0"); print("yes" if int(d.get("numRows", "0")) > 0 and int(buf) == 0 else "no")' <<<"$meta")"
    if [[ "$ready" == "yes" ]]; then
      return 0
    fi
    sleep 10
    elapsed=$((elapsed + 10))
  done
  echo "Warning: ${RAW_DATASET}.${table} still reports numRows=0 or pending streamingBuffer; cloning current state anyway." >&2
}

for table in "${TABLES[@]}"; do
  echo "Checking buffer and snapshotting ${RAW_DATASET}.${table} -> ${PARITY_DATASET}.${table}..."
  wait_for_flush "$table"
  bq --project_id="$PROJECT" query --use_legacy_sql=false --location="$LOCATION" \
    "CREATE SNAPSHOT TABLE IF NOT EXISTS \`${PROJECT}.${PARITY_DATASET}.${table}\` CLONE \`${PROJECT}.${RAW_DATASET}.${table}\`;"
done

# Snapshot g2_store_access if Datastream has created it (skipped cleanly if G2 store_access was empty at backfill).
if bq --project_id="$PROJECT" show --format=none "${PROJECT}:${RAW_DATASET}.g2_store_access" >/dev/null 2>&1; then
  echo "Snapshotting optional ${RAW_DATASET}.g2_store_access..."
  wait_for_flush "g2_store_access"
  bq --project_id="$PROJECT" query --use_legacy_sql=false --location="$LOCATION" \
    "CREATE SNAPSHOT TABLE IF NOT EXISTS \`${PROJECT}.${PARITY_DATASET}.g2_store_access\` CLONE \`${PROJECT}.${RAW_DATASET}.g2_store_access\`;"
fi

echo "Comparing row counts:"
for table in "${TABLES[@]}"; do
  bq --project_id="$PROJECT" query --use_legacy_sql=false --format=csv --quiet \
    "SELECT '${table}' AS table_name, (SELECT COUNT(*) FROM \`${PROJECT}.${RAW_DATASET}.${table}\`) AS raw_rows, (SELECT COUNT(*) FROM \`${PROJECT}.${PARITY_DATASET}.${table}\`) AS parity_rows;"
done
