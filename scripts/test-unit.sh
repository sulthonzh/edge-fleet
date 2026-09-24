#!/usr/bin/env bash
# Run unit test suites inside Docker images (daemon-agnostic: works with any
# docker context, including remote daemons, because no bind mounts are used).
# Usage: scripts/test-unit.sh [gateway|ingest|rollout|all]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SUITE="${1:-all}"

status=0
run_suite() {
  local dir="$1" name="$2"
  echo "=== unit tests: ${name} ==="
  docker build -q --target test -t "edgefleet/${name}-test" "${dir}" >/dev/null \
    && docker run --rm "edgefleet/${name}-test" || status=1
}

if [[ "${SUITE}" == "gateway" || "${SUITE}" == "all" ]]; then
  run_suite "${ROOT}/services/gateway" gateway "paho-mqtt==2.1.0 pymodbus==3.8.6 cryptography>=43,<46"
fi
if [[ "${SUITE}" == "plc" || "${SUITE}" == "all" ]]; then
  run_suite "${ROOT}/services/plc" plc "pymodbus==3.8.6" || status=1
fi
if [[ "${SUITE}" == "opc" || "${SUITE}" == "all" ]]; then
  run_suite "${ROOT}/services/opc-sim" opc "asyncua==1.1.8" || status=1
fi
if [[ "${SUITE}" == "ingest" || "${SUITE}" == "all" ]]; then
  run_suite "${ROOT}/services/ingest" ingest
fi
if [[ "${SUITE}" == "rollout" || "${SUITE}" == "all" ]]; then
  run_suite "${ROOT}/deploy" rollout "paho-mqtt==2.1.0 cryptography>=43,<46"
fi
exit "${status}"
