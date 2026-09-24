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

## Deployment targets (one codebase, five delivery paths)

| Target | Entry point | Notes |
|---|---|---|
| Compose (reference) | `make up` | e2e-verified |
| Portainer | `make ui` → CE on :19443 | manage the compose stack through Portainer; Edge Agent pattern below |
| Docker Swarm | `docker stack deploy -c deploy/swarm/edge-fleet.yml edge_fleet` | staged updates + rollback via `update_config` |
| Nomad | `deploy/nomad/*.hcl` (see `docs/nomad.md`) | live-verified incl. staged rollout |
| systemd (bare device) | `deploy/systemd/edge-gateway.service` | for hosts without an orchestrator |

### Portainer in the real fleet

The demo runs Portainer CE against the stack's docker socket. In production
the pattern inverts per site: each edge host runs the **Portainer Edge Agent**
(enrolled via `EDGE_ID`/`EDGE_KEY`), pulling home over the WAN — the operator
manages all sites from one Portainer server, and **Portainer Edge Groups +
Staged Deployments** provide the same wave/abort semantics as
`deploy/rollout.py`, executed through the Portainer API instead of MQTT.
Mapping: our canary wave = Portainer staging environment; `error`-ack abort =
failing healthcheck pausing the deployment; deferred catch-up = devices that
were offline receive the update when they reconnect.

### Management-plane VPN (WireGuard hub-spoke)

Edge hosts sit behind NAT/cellular; the broker, ingest and Portainer Edge
Agents need a management plane that tolerates it:

```ini
# hub: wg0.conf — one peer per edge site; AllowedIPs per site subnet
[Interface] Address = 10.8.0.1/24 ListenPort = 51820 PrivateKey = <hub>
[Peer]  # edge site gw-003 (factory floor)
PublicKey = <site> AllowedIPs = 10.8.0.3/32 PersistentKeepalive = 25
```

Spoke peers use `PersistentKeepalive = 25` so NAT mappings survive — the same
trick as MQTT keepalive, one layer down. Broker mTLS rides inside the tunnel;
the tunnel is transport, the certs are identity.

## Backup / restore of edge state (DR)

`scripts/broker-dr.sh {backup|restore}` snapshots the broker's durable
volume (retained update commands + queued QoS-1 sessions). The ingest
registry persists itself (`PERSIST_PATH`); gateway outboxes are per-device
`/data` volumes.

| Objective | Target | How | Lab-measured |
|---|---|---|---|
| RPO | broker + registry state | cron `broker-dr.sh backup` (15 min default) | seconds of data at risk at 0.5 Hz fleets |
| RTO | full site back | volume restore + service start | ~90 s on the lab VM |

Verified live: 100-connection mTLS load (9,000 QoS-1 messages, ~174 msg/s
sustained, zero publish errors) against the running site — see
`scripts/scale-sim.py`.

## Backup / restore of edge state

The gateway's entire durable state is one SQLite file (`/data/outbox.db`,
WAL): telemetry outbox, `seq` counter, applied firmware version. Restoring a
device = restoring that volume. The demo's named volumes (`gw-buffer-N`)
demonstrate the pattern; on real devices this maps to whatever persistent
media survives re-imaging.
