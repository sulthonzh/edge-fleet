# edge-fleet

Industrial edge fleet simulator and update orchestrator. A portfolio project that
demonstrates the hard problems of operating containerized workloads on 100,000+
remote edge devices: intermittent connectivity, constrained bandwidth, staged
fleet updates, and offline state reconciliation.

## What it demonstrates

Each pillar maps to a real operational question from large-scale edge computing:

| Problem | Where it is solved |
|---|---|
| Why didn't a remote device receive its update? | Retained QoS-1 update commands + per-device ack tracking (`deploy/rollout.py`) |
| How do we safely update 100,000 devices? | Canary waves with health gates and abort-on-failure (`deploy/rollout.py`) |
| How can we reduce a 900 MB update to 40 MB? | Multi-stage builds, slim runtime, layer reuse — measured in `docs/fleet-updates.md` |
| What happens when a device reconnects after months offline? | Durable SQLite store-and-forward buffer + reconciliation events (`services/gateway`) |
| Deploy across satellite/cellular links? | Deterministic connectivity profiles (satellite, flaky, long-haul) with bounded drain |
| How do we detect unhealthy applications on gateways? | MQTT Last-Will, heartbeats, stale-state detection, fleet API (`services/ingest`) |

## Architecture

```
                        +-----------------+
                        |   mosquitto     |  MQTT broker (persistence on)
                        |   :1883         |
                        +--------+--------+
      telemetry/status/ |        |  commands (retained) / acks
     reconciliation evt |        |
   +--------------------+        +--------------------+
   |                    |        |                    |
   |  gateway fleet     |        |  ingest service    |
   |  gw-001..gw-005    |        |  - validation      |
   |  - sensor sim      |        |  - device registry |
   |  - conn profiles   |        |  - fleet API :8080 |
   |  - SQLite outbox   |        +--------------------+
   |  - update agent    |                 |
   +--------------------+                 | HTTP /api/fleet
                                          v
                                   rollout operator (deploy/rollout.py)
                                   staged waves: 5% -> 25% -> 100%
```

## Quickstart

```bash
make up          # build + start broker, ingest, and the 5-gateway fleet
make fleet       # fleet snapshot via the ingest API (daemon-agnostic)
make demo        # guided chaos walkthrough: buffering, drain, rollout
make test-unit   # all unit tests in Docker (145 tests, coverage-gated at 90%)
make e2e         # full verification: LWT crash, reconciliation, staged rollout
```

On a local docker daemon the ingest API is also reachable directly at
`http://localhost:18080` (override with `INGEST_PORT`). Every workflow uses
containers only — no bind mounts — so the stack behaves identically on Docker
Desktop, OrbStack, or a remote daemon over SSH (`docker context`).

## Verified behaviors

The e2e suite (`make e2e`) proves, against the running stack:

- all five gateways register and stream validated telemetry
- store-and-forward: satellite/long-haul gateways buffer while offline and
  drain in bounded batches on reconnect (`reconciliation_count > 0`)
- crash detection: a `SIGKILL`ed gateway is announced offline by the broker's
  Last Will within ~15 s, and recovers on restart
- staged rollout: canary applies, waves gate on acks, an `error` ack aborts,
  offline devices defer and converge via retained commands (measured: full
  fleet on the new version 21 s after rollout end)

## Deployment targets

One codebase, five delivery paths — compose (reference, e2e-verified),
**Portainer CE** (`make ui`), **Docker Swarm** (`deploy/swarm/`), **Nomad**
(`deploy/nomad/`, live-verified including a staged rollout — see
[docs/nomad.md](docs/nomad.md)), and **systemd** for bare device hosts
(`deploy/systemd/`). Full mapping in
[docs/requirements-coverage.md](docs/requirements-coverage.md).

## Layout

- `services/gateway` — edge gateway simulator: connectivity model, store-and-forward outbox, QoS-1 MQTT, update agent
- `services/ingest` — telemetry ingestion: schema validation, device registry, fleet health API
- `deploy/rollout.py` — staged rollout orchestrator with health gates and ack tracking
- `broker/` — mosquitto configuration (persistence, Last Will friendly)
- `docs/` — [architecture](docs/architecture.md) · [fleet updates](docs/fleet-updates.md) · [offline & reconnect](docs/offline-reconnect.md) · [operations runbook](docs/operations-runbook.md)

## Image discipline

| Image | Size |
|---|---|
| gateway / ingest runtime (multi-stage, non-root) | 178 MB |
| of which: app layer / dependency layer | 49 kB / 831 kB |
| mosquitto broker | 23.9 MB |
| naive `python:3.12` full base (for comparison) | 1.62 GB |

A firmware update that changes only app code ships ~50 kB of new layers —
layer reuse, not heroics. Details and measured numbers in
[docs/fleet-updates.md](docs/fleet-updates.md).

## Note on history

This repository is a portfolio project built in a focused session; commit
dates reflect real development time.
