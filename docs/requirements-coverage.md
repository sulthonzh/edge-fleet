# Job Requirements Coverage

Mapping of a typical *Edge Platform Engineer* role's requirements to where
this repository demonstrates them. Everything marked **implemented** is
exercised by the unit suites (180 tests, Docker-run) and/or the e2e script.

## Required

| Requirement | Where |
|---|---|
| Docker and Docker Compose | multi-stage images, compose reference stack (`docker-compose.yml`); 178 MB runtimes, 49 kB app layers |
| IoT / IIoT | gateway fleet, industrial sensor model, PLC integration (`services/plc`, Modbus) |
| Linux in production | non-root containers (uid 10001-10003), WAL SQLite, signal handling, journald-oriented logging, heartbeat-based liveness |
| Deploying to remote/distributed edge | deterministic connectivity profiles (stable/flaky/satellite/long-haul), per-device identity, daemon-agnostic stack (runs on remote SSH contexts) |
| Unreliable / high-latency / constrained networks | store-and-forward with bounded drain, QoS 1 PUBACK-confirmed delivery, gap/dup accounting (`docs/offline-reconnect.md`) |
| Container networking | compose network + mTLS listener isolation + nomad host-vs-bridge placement (the gotcha table in `docs/nomad.md` is live-debugged) |
| Edge computing | the entire system; plus edge-local docker registry pattern (`docs/nomad.md`) |
| Troubleshooting production systems remotely | `docs/operations-runbook.md` symptom→diagnosis→action playbook; live-debugged nomad deployment (7 distinct failure classes found and fixed) |
| Container image optimization / multi-stage builds | `docs/fleet-updates.md` with measured numbers (1.62 GB → 178 MB → 49 kB deltas) |
| Linux troubleshooting skills | volume-ownership, port-squatting, netns, image-tag normalization — all documented from this build |

## Highly desirable — domains

IoT gateways ✓ (the whole fleet) · Manufacturing automation ✓ (Modbus PLC sim
feeding gw-003) · Smart factories ✓ (sensor model + factory-floor profile) ·
Industrial networking ✓ (Modbus TCP + MQTT coexisting on the gateway)

## Highly desirable — technologies

| Technology | Status | Where |
|---|---|---|
| **Docker Swarm** | config provided | `deploy/swarm/edge-fleet.yml` — staged update_config, rollback, spread placement |
| **Portainer** | integrated | Portainer CE in the compose stack (`profile: ui`, `make ui`); Edge Agent / staged-deployment mapping in the runbook |
| **MQTT** | core | mosquitto, QoS 1, retained commands, Last Will presence |
| **OPC-UA** | implemented + live-verified | `gateway/opcua.py` + `services/opc-sim` plant simulator; reader polls walking values over the gateway image |
| **Modbus** | implemented | PLC simulator + gateway ModbusSensorReader with sim fallback |
| **Edge gateways** | implemented | the gateway service |
| **VPN technologies** | documented | runbook: WireGuard hub-spoke for the management plane |
| **Reverse proxies** | implemented | nginx edge proxy with rate limiting (`services/edge-proxy`) |
| **mTLS** | implemented + probed | per-device client certs, identity-as-username, per-device ACLs; cross-device delivery verified blocked |
| **Embedded Linux / ARM** | **verified build** | `linux/arm64` gateway image built + executed (`aarch64`, py3.12) under binfmt emulation |
| **Systemd** | config provided | `deploy/systemd/edge-gateway.service` unit for real device hosts |
| **Shell scripting** | throughout | `scripts/` (gen-certs, e2e, demo, test-unit) |

## "What makes someone successful" — the five questions

| Update security | **implemented** | ed25519 signed manifests; unsigned command probe rejected by gateways (live) |
| Auto-rollback | **implemented** | aborted rollouts restore updated devices to the fleet's previous version (tested + live) |
| Post-wave health gating | **implemented** | rollout aborts when applied devices stop reporting fresh telemetry |
| Metrics/alerting | **implemented** | `/metrics` on ingest + obs-profile prometheus |
| Registry persistence | **implemented** | sqlite write-through store, restored on restart |
| Edge historian | **implemented + measured** | embedded sqlite tsdb: 115k rows / 57.8 B/row / 29 ms query / 23.6 MiB RSS / 0 drops; retention + 1-minute rollups (`docs/data-lifecycle.md`) |
| Chaos harness | **implemented + live** | `make chaos`: broker SIGKILL (all-dark 21s + recovery), gateway SIGKILL (LWT + restart), 50 forged commands (firmware unchanged) |
| Scale receipts | **measured** | 100 concurrent mTLS connections, 9k msgs, 174 msg/s sustained, 0 errors; 150 conns burst 1,316 msg/s publish |
| CI pipeline | **implemented** | GitHub Actions: unit matrix (5 suites, coverage-gated) + e2e |

| Question | Demonstrated answer |
|---|---|
| Why didn't a remote device receive its update? | it was offline → *deferred*, not failed; retained command converges on reconnect (measured: full fleet on new version seconds after rollout end, on both compose and Nomad) |
| Safely update 100,000 devices? | canary → waves with per-wave ack windows, error-ack aborts, `deferred` catch-up (`deploy/rollout.py`, verified twice) |
| Reduce a 900 MB update to 40 MB? | layer discipline: 49 kB app deltas, measured table in `docs/fleet-updates.md` |
| Device reconnects after 3 months? | durable WAL outbox + bounded drain + reconciliation events + seq gaps/dups; the nomad verification drained hours of buffered telemetry after reconnect |
| Deploy across satellite/cellular? | satellite/long-haul profiles with keepalive-tuned Last Will and batch windows |
| Detect unhealthy apps on gateways? | three-state presence (online/offline/**stale**) — stale isolates hung-app-on-live-TCP; fleet API exposes it per device |

## Deployment options (all from one codebase)

| Target | Entry point | Status |
|---|---|---|
| Local / single host | `make up` (compose) | e2e-verified |
| Portainer-managed | `make ui` → Portainer CE on :19443 | running in stack |
| Docker Swarm | `docker stack deploy -c deploy/swarm/edge-fleet.yml` | **live-verified** in an isolated swarm: stack up, gw streaming mTLS telemetry, staged update_config confirmed |
| Nomad | `deploy/nomad/*.hcl` + `docs/nomad.md` | **live-verified incl. signed rollout to 3.0.0** |
| Bare device host | `deploy/systemd/edge-gateway.service` | **live-verified**: gw-006 enrolled via CA-issued cert under systemd, streaming to the live fleet |
