#!/usr/bin/env bash
# Chaos harness: the operations runbook, executable.
#
# Injects the failure classes this project actually lived through and
# asserts the recovery SLOs instead of eyeballing them:
#
#   C1 broker-kill   - SIGKILL the broker; devices must go dark in the
#                      fleet view, then fully recover + drain backlogs
#   C2 gateway-kill  - SIGKILL a gateway; Last Will must announce it within
#                      the keepalive window; restart must restore telemetry
#   C3 unsigned-flood- 50 forged update commands; fleet firmware must not
#                      move (signed-manifest enforcement under noise)
#
# Usage: scripts/chaos.sh          (against the compose stack)
# Exits non-zero on any SLO breach.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# --- fleet query helpers (clean quoting: bash double quotes, python single) ---

fleet_raw() {
  docker compose exec -T ingest python3 -c "
import urllib.request, json
body = json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/fleet', timeout=5))
print(json.dumps(body))
" 2>/dev/null || printf '{"devices": []}'
}

field() { # field <python-expr over b (body) and d (devices)>
  fleet_raw | python3 -c "
import json, sys
b = json.load(sys.stdin)
d = b.get('devices', [])
v = $1
if isinstance(v, (list, dict)):
    print(json.dumps(v))
else:
    print(v)
" 2>/dev/null
}

# --- assertions ---

online_count()  { field "sum(1 for x in d if x['state'] == 'online')"; }
all_dark()      { [ "$(online_count)" = "0" ]; }
gw001_online()  { [ "$(field "next((x['state'] for x in d if x['gw'] == 'gw-001'), 'none')")" = "online" ]; }
recon_total()   { field "sum(x.get('reconciliation_count', 0) for x in d)"; }
gw002_state()   { field "next((x['state'] for x in d if x['gw'] == 'gw-002'), 'none')"; }
gw002_online()  { [ "$(gw002_state)" = "online" ]; }
gw002_offline() { [ "$(gw002_state)" = "offline" ]; }

tele_growing() {
  local a b
  a=$(field "next((x['telemetry_count'] for x in d if x['gw'] == 'gw-002'), 0)")
  sleep 6
  b=$(field "next((x['telemetry_count'] for x in d if x['gw'] == 'gw-002'), 0)")
  [ "$b" -gt "$a" ]
}

fw_set() { field "sorted(set(str(x['fw']) for x in d))"; }

# --- polling ---

wait_until() { # wait_until <seconds> <desc> <cmd...>
  local deadline="$1" desc="$2"; shift 2
  local waited=0
  until "$@" >/dev/null 2>&1; do
    if [ "$waited" -ge "$deadline" ]; then
      echo "  FAIL (${waited}s): $desc"
      return 1
    fi
    sleep 3; waited=$((waited + 3))
  done
  echo "  ok (${waited}s): $desc"
}

# === C1: broker-kill ===
echo "=== chaos: broker-kill (C1) ==="
BROKER_CID=$(docker compose ps -q broker)
BEFORE_RECON=$(recon_total)
docker update --restart=no "$BROKER_CID" >/dev/null
docker kill "$BROKER_CID" >/dev/null
wait_until 90 "every device dark (offline/stale) with the broker dead" all_dark
docker start "$BROKER_CID" >/dev/null
docker update --restart=unless-stopped "$BROKER_CID" >/dev/null
wait_until 300 "stable gateway (gw-001) reconnected and online" gw001_online

recon_grew() { [ "$(recon_total)" -gt "$BEFORE_RECON" ]; }
wait_until 300 "backlogged telemetry drained (reconciliation grew)" recon_grew

# === C2: gateway-kill + Last Will ===
echo "=== chaos: gateway-kill + Last Will (C2) ==="
GW_ID=$(docker compose ps -q gw-002)
docker update --restart=no "$GW_ID" >/dev/null
docker kill "$GW_ID" >/dev/null
wait_until 45 "gw-002 announced offline via broker Last Will" gw002_offline
docker start "$GW_ID" >/dev/null
docker update --restart=unless-stopped "$GW_ID" >/dev/null
wait_until 90 "gw-002 back online after restart" gw002_online
wait_until 60 "gw-002 telemetry flowing again" tele_growing

# === C3: unsigned-flood ===
echo "=== chaos: unsigned-flood (C3) ==="
FW_BEFORE=$(fw_set)
docker compose --profile tools run --rm --build --entrypoint python ops -c "
import paho.mqtt.client as mqtt, time, os
def on_connect(c, u, f, rc, props):
    for i in range(50):
        c.publish('fleet/gw-00%d/cmd/update' % ((i % 5) + 1),
                  '{\"version\": \"666.%d\"}' % i, qos=1, retain=False)
c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='chaos-flood')
c.on_connect = on_connect
c.tls_set(ca_certs=os.environ['MQTT_CA'], certfile=os.environ['MQTT_CERT'],
          keyfile=os.environ['MQTT_KEY'])
c.connect('broker', 8883, 10)
c.loop_start(); time.sleep(4); c.loop_stop()
" >/dev/null 2>&1
sleep 5
FW_AFTER=$(fw_set)
if [ "$FW_AFTER" = "$FW_BEFORE" ]; then
  echo "  ok: fleet firmware unchanged under 50 forged commands ($FW_BEFORE)"
else
  echo "  FAIL: firmware moved: $FW_BEFORE -> $FW_AFTER"
  exit 1
fi

echo
echo "=== CHAOS PASS: broker death, device death, forged-command flood all survived ==="
