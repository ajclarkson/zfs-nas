#!/bin/bash
set -euo pipefail

# Snapshot a ZFS dataset and rclone-sync it to a Backblaze B2 remote,
# recording status for the host-metrics-exporter to pick up.
#
# Usage: zfs-b2-backup.sh <job-name> <dataset> <remote> <status-file> [filter-file]

if [ "$#" -lt 4 ] || [ "$#" -gt 5 ]; then
  echo "Usage: $0 <job-name> <dataset> <remote> <status-file> [filter-file]" >&2
  exit 2
fi

JOB="$1"
DATASET="$2"
REMOTE="$3"
STATUS_FILE="$4"
FILTER="${5:-}"

SNAPNAME="backup-$(date +%Y%m%d-%H%M%S)"
SNAP="${DATASET}@${SNAPNAME}"
SNAPPATH="/${DATASET}/.zfs/snapshot/${SNAPNAME}/"
RCLONE_CONFIG="/home/ajclarkson/.config/rclone/rclone.conf"

START_TS=$(date +%s)

write_status() {
  local exit_code=$1
  local end_ts
  end_ts=$(date +%s)
  local success
  local success_ts
  if [ "$exit_code" -eq 0 ]; then
    success="true"
    success_ts=$START_TS
  else
    success="false"
    if [ -f "$STATUS_FILE" ]; then
      success_ts=$(python3 -c "import json; print(json.load(open('$STATUS_FILE')).get('last_success_timestamp','null'))" 2>/dev/null || echo "null")
    else
      success_ts="null"
    fi
  fi
  mkdir -p "$(dirname "$STATUS_FILE")"
  cat > "$STATUS_FILE" <<JSON
{
  "job": "$JOB",
  "last_run_timestamp": $START_TS,
  "last_success_timestamp": $success_ts,
  "last_run_success": $success,
  "last_run_duration_seconds": $((end_ts - START_TS))
}
JSON
}

cleanup() {
  local exit_code=$?
  write_status "$exit_code"
  zfs destroy "$SNAP" 2>/dev/null || true
}
trap cleanup EXIT TERM INT

echo "[$JOB] Creating snapshot ${SNAP}"
zfs snapshot "$SNAP"

echo "[$JOB] Syncing ${SNAPPATH} -> ${REMOTE}"
if [ -n "$FILTER" ]; then
  rclone sync "$SNAPPATH" "$REMOTE" --filter-from "$FILTER" --config "$RCLONE_CONFIG"
else
  rclone sync "$SNAPPATH" "$REMOTE" --config "$RCLONE_CONFIG"
fi
echo "[$JOB] Sync complete"
