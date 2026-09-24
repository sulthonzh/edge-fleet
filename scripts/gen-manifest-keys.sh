#!/usr/bin/env bash
# Ed25519 update-manifest keypair. The PUBLIC key is baked into gateway
# images; the PRIVATE key lives with the rollout operator (demo keeps it in
# the ops image context - production uses a KMS/HSM, never an image).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KEYS="${ROOT}/deploy/keys"

mkdir -p "${KEYS}"
if [ -f "${KEYS}/manifest.key" ]; then
  echo "manifest keys already exist in ${KEYS}" >&2
  exit 0
fi

openssl genpkey -algorithm ed25519 -out "${KEYS}/manifest.key"
openssl pkey -in "${KEYS}/manifest.key" -pubout -out "${KEYS}/manifest-pub.pem"

cp "${KEYS}/manifest-pub.pem" "${ROOT}/services/gateway/manifest-pub.pem"
chmod 600 "${KEYS}/manifest.key"
echo "done: ${KEYS}/manifest.key + manifest-pub.pem (pub copied to gateway build context)"
