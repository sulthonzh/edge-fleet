#!/usr/bin/env bash
# End-to-end verification: boots the full stack and proves the operational
# stories — fleet presence, store-and-forward reconciliation, Last-Will crash
# detection, and a staged rollout with retained-command catch-up.
# Daemon-agnostic: all checks run through containers, no bind mounts, no
# host port assumptions.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

FLEET_QUERY='import urllib.request,json,sys;
body=json.load(urllib.request.urlopen("http://127.0.0.1:8080/api/fleet",timeout=5));
print(json.dumps(body))'

fleet() {
  docker compose exec -T ingest python -c "$FLEET_QUERY"
}

# fleet_filter <python-expr over devices list> — exits 0 when expr truthy for any device
any_device() {
  local expr="$1"
  fleet | python3 -c "
import json,sys
body=json.load(sys.stdin)
devices=body.get('devices',[])
sys.exit(0 if any($expr for d in devices) else 1)
"
}

all_devices() {
  local expr="$1"
  fleet | python3 -c "
import json,sys
body=json.load(sys.stdin)
devices=body.get('devices',[])
sys.exit(0 if devices and all($expr for d in devices) else 1)
"
}

wait_for() {
  local description="$1" deadline="$2"; shift 2
  local waited=0
  while ! "$@" >/dev/null 2>&1; do
    if [ "$waited" -ge "$deadline" ]; then
      echo "TIMEOUT after ${deadline}s: $description" >&2
      return 1
    fi
    sleep 3; waited=$((waited + 3))
  done
  echo "ok (${waited}s): $description"
}

step() { echo; echo "=== $1 ==="; }

step "build and start the stack"
bash scripts/gen-manifest-keys.sh
docker compose up -d --build >/dev/null 2>&1
echo "stack up"

step "wait for ingest healthy"
wait_for "ingest /health" 90 docker compose exec -T ingest python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3)"

step "wait for all 5 gateways discovered"
fleet_total() {
  fleet | python3 -c 'import json,sys; print(json.load(sys.stdin)["total"])' 2>/dev/null || echo 0
}
registered_5() {
  [ "$(fleet_total)" = "5" ]
}
wait_for "5 devices registered" 300 registered_5

step "wait for every device to be seen online at least once (connectivity profiles)"
wait_for "every device has telemetry" 180 all_devices "d['telemetry_count'] > 0"

step "store-and-forward: wait for a natural reconciliation event (satellite profile)"
wait_for "some device drained buffered telemetry" 240 any_device "d['reconciliation_count'] > 0"

step "crash detection: SIGKILL gw-001 (stable profile) and watch the Last Will fire"
GW_ID=$(docker compose ps -q gw-001)
docker update --restart=no "$GW_ID" >/dev/null
docker kill "$GW_ID" >/dev/null
wait_for "gw-001 announced offline via LWT" 60 any_device "d['gw']=='gw-001' and d['state']=='offline'"
docker start "$GW_ID" >/dev/null
docker update --restart=unless-stopped "$GW_ID" >/dev/null
wait_for "gw-001 back online after restart" 90 any_device "d['gw']=='gw-001' and d['state']=='online'"

step "staged rollout to 2.1.0 (canary -> waves, health-gated)"
docker compose --profile tools run --rm --build ops run \
  --api http://ingest:8080 --broker broker:8883 \
  --target-version 2.1.0 --ack-timeout 30

step "convergence: offline devices catch up via retained commands"
wait_for "all devices on fw 2.1.0" 300 all_devices "d['fw'] == '2.1.0'"

step "final fleet snapshot"
fleet | python3 -c "
import json,sys
body=json.load(sys.stdin)
print(json.dumps({'total': body['total'], 'by_state': body['by_state'],
                  'devices': [{'gw': d['gw'], 'state': d['state'], 'fw': d['fw'],
                               'telemetry_count': d['telemetry_count'],
                               'reconciliation_count': d['reconciliation_count']}
                              for d in body['devices']]}, indent=2))
"

step "E2E PASS"
