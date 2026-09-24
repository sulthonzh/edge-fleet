#!/usr/bin/env bash
# Interactive demo: boots the fleet and walks through the operational stories
# with narrated fleet snapshots. Safe to re-run.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

fleet() {
  docker compose exec -T ingest python -c "
import urllib.request,json
body=json.load(urllib.request.urlopen('http://127.0.0.1:8080/api/fleet',timeout=5))
print(json.dumps({'by_state': body['by_state'],
                  'devices': [{'gw': d['gw'], 'state': d['state'], 'fw': d['fw'],
                               'tele': d['telemetry_count'],
                               'recon': d['reconciliation_count']}
                              for d in body['devices']]}, indent=2))
"
}

say() { echo; echo -e "\033[1;34m=== $* ===\033[0m"; }
pause() { echo "--- $* (waiting) ---"; sleep "$1"; }

say "building and starting the edge fleet"
bash scripts/gen-manifest-keys.sh
docker compose up -d --build
pause "fleet coming online" 15

say "fleet status — 5 gateways, mixed connectivity profiles"
fleet

say "watching store-and-forward in action (satellite + longhaul gateways cycle offline)"
for i in 1 2 3 4 5; do
  pause "cycle $i" 20
  fleet
done

say "rolling out firmware 2.1.0 in staged waves (canary -> fleet)"
docker compose --profile tools run --rm --build ops run \
  --api http://ingest:8080 --broker broker:8883 \
  --target-version 2.1.0 --ack-timeout 30

say "fleet after rollout — deferred devices converge as they reconnect"
pause "catch-up window" 45
fleet

say "done"
echo "Explore:"
echo "  make fleet                  # live fleet snapshot"
echo "  docker compose logs -f gw-004   # watch store-and-forward drain logs"
echo "  make down                   # stop the stack"
