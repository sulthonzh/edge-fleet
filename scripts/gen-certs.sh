#!/usr/bin/env bash
# Generate a DEMO-ONLY certificate hierarchy for mTLS between the fleet and
# the broker:
#   broker/certs/ca.crt            offline test CA (never leave this machine)
#   broker/certs/broker.{crt,key}  server cert (SAN: broker, localhost)
#   broker/certs/<client>.{crt,key}  client certs: gw-001..gw-005, ingest, ops
#
# Device certs are copied into each service build context so images bake their
# own identity (see docker-compose.yml build args). In a real deployment the
# CA is offline, devices are provisioned at manufacture/enrollment, and no
# private key ever sits in a shared registry image.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CERTS="${ROOT}/broker/certs"
DAYS=825

mkdir -p "${CERTS}"

if [ -f "${CERTS}/ca.key" ]; then
  echo "certs already exist in ${CERTS}; rm -rf that dir to regenerate" >&2
  exit 0
fi

echo "==> CA"
openssl req -x509 -newkey rsa:2048 -nodes -keyout "${CERTS}/ca.key" \
  -out "${CERTS}/ca.crt" -days "${DAYS}" -subj "/CN=edge-fleet-demo-ca" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign"

echo "==> broker server cert"
openssl req -newkey rsa:2048 -nodes -keyout "${CERTS}/broker.key" \
  -out "${CERTS}/broker.csr" -subj "/CN=broker"
openssl x509 -req -in "${CERTS}/broker.csr" -CA "${CERTS}/ca.crt" \
  -CAkey "${CERTS}/ca.key" -CAcreateserial -out "${CERTS}/broker.crt" \
  -days "${DAYS}" \
  -extfile <(printf "subjectAltName=DNS:broker,DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth")

issue_client() {
  local name="$1"
  echo "==> client cert: ${name}"
  openssl req -newkey rsa:2048 -nodes -keyout "${CERTS}/${name}.key" \
    -out "${CERTS}/${name}.csr" -subj "/CN=${name}"
  openssl x509 -req -in "${CERTS}/${name}.csr" -CA "${CERTS}/ca.crt" \
    -CAkey "${CERTS}/ca.key" -CAcreateserial -out "${CERTS}/${name}.crt" \
    -days "${DAYS}" \
    -extfile <(printf "extendedKeyUsage=clientAuth\n")
  rm -f "${CERTS}/${name}.csr"
}

for i in 1 2 3 4 5; do issue_client "gw-00${i}"; done
issue_client ingest
issue_client ops

rm -f "${CERTS}/broker.csr" "${CERTS}/ca.srl"

for svc in gateway ingest; do
  mkdir -p "${ROOT}/services/${svc}/certs"
  cp "${CERTS}/ca.crt" "${ROOT}/services/${svc}/certs/"
done
cp "${CERTS}/ca.crt" "${CERTS}/ingest.crt" "${CERTS}/ingest.key" \
   "${ROOT}/services/ingest/certs/"
mkdir -p "${ROOT}/deploy/certs"
cp "${CERTS}/ca.crt" "${CERTS}/ops.crt" "${CERTS}/ops.key" "${ROOT}/deploy/certs/"
for i in 1 2 3 4 5; do
  cp "${CERTS}/ca.crt" "${CERTS}/gw-00${i}.crt" "${CERTS}/gw-00${i}.key" \
     "${ROOT}/services/gateway/certs/"
done

echo "done: $(ls "${CERTS}" | wc -l | tr -d ' ') files in ${CERTS}"
