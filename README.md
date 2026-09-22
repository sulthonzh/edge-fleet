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
make demo        # build + start the fleet, run a scripted chaos scenario
curl -s localhost:8080/api/fleet | python3 -m json.tool
make test-unit   # all unit tests in Docker (pytest, coverage-gated at 90%)
make e2e         # full integration: chaos, LWT, reconciliation, staged rollout
```

## Layout

- `services/gateway` — edge gateway simulator: connectivity model, store-and-forward outbox, QoS-1 MQTT, update agent
- `services/ingest` — telemetry ingestion: schema validation, device registry, fleet health API
- `deploy/rollout.py` — staged rollout orchestrator with health gates and ack tracking
- `broker/` — mosquitto configuration
- `docs/` — architecture, fleet update strategy, offline/reconnect design, operations runbook

## Status

Work in progress — see `docs/` for design documents as they land.

## Note on history

This repository is a portfolio project built in a focused session; commit dates
reflect real development time.
