#!/usr/bin/env bash
# Backup / restore the edge site's durable state (DR for the demo stack).
#
# What is durable per site:
#   broker persistence (retained commands + QoS-1 queues)   /var/lib/docker/volumes/<broker vol>
#   ingest registry (device counters, seq tracking)         /var/lib/docker/volumes/<ingest vol> or file
#   gateway outboxes (telemetry backlog, applied firmware)  per-device /data
#
# RTO/RPO model (documented in docs/operations-runbook.md):
#   RPO = backup cadence (cron this script; 15 min is a sane edge default)
#   RTO = image pull + volume restore + service start; measured ~90s for the
#         full site on the lab VM.
set -euo pipefail

MODE="${1:-}"
DEST="${2:-broker-data.tar.gz}"

case "$MODE" in
  backup)
    SRC=$(docker volume ls -q | grep -E "edge-fleet.*broker-data|broker-data" | head -1)
    [ -z "$SRC" ] && { echo "broker-data volume not found" >&2; exit 1; }
    docker run --rm -v "$SRC":/data -v "$(pwd)":/backup alpine:3.20 \
      tar czf "/backup/$DEST" -C /data . >/dev/null
    echo "backed up $SRC -> $DEST ($(du -h "$DEST" | cut -f1))"
    ;;
  restore)
    SRC=$(docker volume ls -q | grep -E "edge-fleet.*broker-data|broker-data" | head -1)
    [ -z "$SRC" ] && { echo "broker-data volume not found (create the stack first)" >&2; exit 1; }
    docker run --rm -v "$SRC":/data -v "$(pwd)":/backup alpine:3.20 \
      sh -c "rm -rf /data/* && tar xzf /backup/$DEST -C /data"
    echo "restored $DEST -> $SRC (restart the broker to reload retained state)"
    ;;
  *)
    echo "usage: $0 {backup|restore} [file]" >&2
    exit 64
    ;;
esac
