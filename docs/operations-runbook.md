# Operations Runbook

## Daily driver commands

```bash
make up          # build + start broker, ingest, 5 gateways
make fleet       # fleet snapshot (works on any docker daemon, incl. remote)
make logs        # tail all services
make test-unit   # full unit suites in Docker, coverage-gated at 90%
make e2e         # full behavioral verification (~5-8 min)
make rollout VERSION=2.2.0   # staged rollout to a version
make down        # stop (volumes kept)
make clean       # stop + remove volumes (outboxes wiped!)
```

## Symptom → diagnosis → action

### "Device never received its update"

1. `make fleet` → check the device's `state`.
   - `offline` (scheduled/longhaul window): **expected**. The command is
     retained; the device applies it on reconnect. Watch `fw` converge — no
     operator action required.
   - `stale`: the app is hung while TCP lives. Restart the container
     (`docker compose restart gw-XXX`); the retained command re-applies
     idempotently on reconnect.
   - Missing from `/api/fleet` entirely: never registered — check
     `docker compose logs gw-XXX` for broker connect errors.
2. If the rollout reported the device as `failed` (an `error` ack), the
   gateway log contains the exception — treat as a release blocker; the
   orchestrator already halted the waves.

### "Device shows offline but the site says it's running"

The Last Will fires on TCP death (keepalive 10 s → announced within ~15 s).
A device that is firewall-blocked but process-healthy will show `offline`
with reason `crash` — verify network path to the broker before touching the
device. A graceful `offline(reason=scheduled|shutdown)` is the device's own
announcement: check its connectivity profile window.

### "Telemetry stopped but device is online"

That is precisely the `stale` state: no Last Will (connection alive), no
telemetry within `stale_after_s` (30 s default). The application is wedged.
`docker compose restart gw-XXX` — the durable outbox replays everything
produced while wedged (the loop buffers when it cannot publish).

### "Fleet API shows devices flapping online/offline"

Normal for `flaky`/`satellite`/`longhaul` profiles — they model intermittent
connectivity on purpose. The `by_state` summary plus each device's
`reconciliation_count` tells you buffering+drain is working through the
flapping. For real fleets, alert on *growing* `remaining` across successive
`reconciled` events (drain can't keep up) rather than on offline transitions.

### "Broker restarted — did we lose anything?"

- Persisted QoS-1 queues and retained messages survive
  (`persistence true`, `broker-data` volume).
- In-flight telemetry from connected gateways is QoS 1: paho retransmits
  after the session drops.
- The ingest registry is in-memory — counts reset on ingest restart, devices
  re-register on their next message. (Extending persistence is a documented
  trade-off, see `docs/architecture.md`.)

## Verifying a rollout end-to-end

```bash
make rollout VERSION=2.3.0
make fleet   # expect fw=2.3.0 spreading; offline devices converge on reconnect
```

A healthy rollout shows, per wave: `pass`, with `deferred` ⊆ devices in
offline windows, and zero `failed`. Any `failed` halts later waves by design.

## Hardening path (beyond the demo)

| Area | State | Notes |
|---|---|---|
| MQTT authn/authz | **mTLS + per-device ACLs (implemented)** | demo CA via `make certs` (`scripts/gen-certs.sh`); broker `require_certificate` + `use_identity_as_username`; a gateway can only touch `fleet/<its-id>/#` — cross-device delivery verified blocked (0 foreign deliveries in probe); plain listener is loopback-only for the container healthcheck |
| Update payload | plain JSON version | next: signed manifest (image digest + version), gateway verifies before `applied` ack |
| Delivery semantics | **QoS 1 PUBACK-confirmed (implemented)** | outbox rows delete only on broker ack; unacked rows re-send after reconnect; ingest exposes `gap_count`/`dup_count` per device |
| Fleet state | in-memory | time-series sink behind the existing validation boundary |
| Rollout gating | ack/error only | add post-wave health SLO (error rate / heartbeat freshness) before next wave |
| Secrets | demo keys baked into demo images | production: provision per-device at enrollment, keep the CA offline, never ship private keys in registry images |

## Backup / restore of edge state

The gateway's entire durable state is one SQLite file (`/data/outbox.db`,
WAL): telemetry outbox, `seq` counter, applied firmware version. Restoring a
device = restoring that volume. The demo's named volumes (`gw-buffer-N`)
demonstrate the pattern; on real devices this maps to whatever persistent
media survives re-imaging.
