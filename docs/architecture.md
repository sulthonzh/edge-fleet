# Architecture

## Components

```
                              +--------------------+
                              |     mosquitto      |  MQTT broker
                              |  persistence: on   |  (WAL-style DB survives restarts)
                              +---------+----------+
        telemetry / status /  |         |  retained update commands (QoS 1)
        reconciliation events |         |  + update acks
      +-----------------------+         +----------------------+
      |                       |                |                |
      |  gateway fleet        |                |                |
      |  (5 profiles)         |                |                |
      |                       |                |                |
      |  +-----------------+  |                |  +-----------+ |
      |  | DeviceLoop      |  |                |  | ingest    | |
      |  |  sensors        |  |                |  |  validate | |
      |  |  outbox (SQLite)|  |                |  |  registry | |
      |  |  bounded drain  |  |                |  |  API :8080| |
      |  |  update agent   |  |                |  +-----------+ |
      |  +-----------------+  |                |        ^       |
      +-----------------------+                |        |       |
                                               |   rollout.py   |
                                               |  (operator CLI) |
                                               +-----------------+
```

## MQTT topic contract

| Topic | Direction | QoS | Retained | Purpose |
|---|---|---|---|---|
| `fleet/{gw}/telemetry` | gw → ingest | 1 | no | sensor readings with `fw` + `seq` |
| `fleet/{gw}/status` | gw → ingest | 1 | **yes** | presence: `online` / `offline(reason)` |
| `fleet/{gw}/evt/reconciled` | gw → ingest | 1 | no | buffered-drain progress report |
| `fleet/{gw}/cmd/update` | rollout → gw | 1 | **yes** | firmware update command |
| `fleet/{gw}/evt/update_ack` | gw → rollout | 1 | no | `applied` / `noop` / `error` |

Two retained flags are the load-bearing design choices:

- **Retained status** = the fleet's current presence view survives broker
  restarts and is available to any late subscriber.
- **Retained update commands** = an offline device receives its update the
  moment it reconnects and subscribes. This is the mechanism that turns
  "device missed the rollout" from an error into a normal, self-healing
  state (`deferred`).

## Presence: three signals, one state machine

The ingest registry derives each device's state from:

1. **Live telemetry freshness** (`stale_after_s`, default 30s)
2. **Explicit status** (graceful `offline(reason=scheduled|shutdown)` before a
   clean disconnect)
3. **Last Will** — the gateway registers a will (`offline(reason=crash)`,
   retained) at connect time with keepalive 10s. If the process dies without
   a clean disconnect, the broker announces it within ~15s.

Derived states:

| State | Meaning |
|---|---|
| `online` | telemetry seen within `stale_after_s` |
| `offline` | explicit offline status newer than last telemetry (graceful **or** LWT crash) |
| `stale` | connection believed alive but telemetry stopped — hung app on a live TCP session |

`stale` is the operational signal for "unhealthy application on a remote
gateway": the network path is fine (no LWT fired) but the workload is not
producing. That distinction is impossible with ping-based monitoring alone.

## Store-and-forward (gateway)

- Telemetry produced during an offline window is appended to a local SQLite
  outbox (WAL mode) — durable across restarts and power loss.
- Sequence numbers (`seq`) persist in the same database, so ingest can detect
  gaps across device restarts.
- On reconnect the outbox drains **oldest-first in bounded batches**
  (`DRAIN_BATCH`, default 50) so a device with a huge backlog cannot saturate
  a satellite uplink; the drain continues across multiple loop ticks.
- Each drain publishes a `reconciled` event with `{messages, remaining,
  oldest_age_s}` so the central view can watch catch-up converge.

## Update agent (gateway)

Subscribes to its own `cmd/update` topic on every (re)connect. The command is
idempotent: same version → `noop` ack; new version → apply, **persist to the
outbox meta store** (survives restart), ack `applied`. Handler failures are
converted to `error` acks — an exception on the MQTT callback thread never
kills the client loop.

## Rollout orchestration (deploy/rollout.py)

Waves default to 5% → 25% → 100% (canary always ≥ 1 device). Per wave:

1. Publish retained update commands to the wave's devices.
2. Wait the ack window, counting only acks observed **after** the wave started
   (stale redelivery acks from earlier waves are ignored).
3. Verdict:
   - any `error` ack → **abort the rollout** (fleet protected)
   - acks or noops → pass
   - offline/no ack → `deferred` — not a failure; converges via retained cmd

The final report is a JSON audit record of what applied, what deferred, and
what failed, per wave.

## Container topology

- `broker` — mosquitto 2.0, config baked into the image (23.9 MB)
- `ingest` — Python 3.12-slim, non-root (uid 10002), 178 MB, healthcheck on `/health`
- `gw-001..005` — same runtime image (178 MB, non-root uid 10001), named
  volumes for the durable outbox, healthcheck on heartbeat-file freshness
  (liveness of the process, distinct from connectivity — an offline-window
  gateway still passes its healthcheck)
- `ops` (profile `tools`) — one-shot rollout CLI

The whole stack is daemon-agnostic: no bind mounts anywhere, so it runs
identically on a local Docker Desktop, OrbStack, or a remote daemon over SSH.

## Deliberate simplifications (documented trade-offs)

- **Live telemetry path is fire-and-forget** — one live sample may be lost if
  the connection drops mid-flight; the buffered/drain path is different:
  QoS-1 PUBACK-confirmed, at-least-once (see below). Losing a single live
  sample is accepted; losing buffered history is not.
- **In-memory registry**: ingest keeps fleet state in memory; the natural
  extension is a time-series sink (the validation boundary already exists).
- **Demo CA**: certs come from `scripts/gen-certs.sh` and are baked into demo
  images for portability (remote daemons, no bind mounts). Production
  provisions device identity at enrollment and keeps the CA offline.

## Security posture (implemented, not aspirational)

- Broker requires client certificates (`require_certificate`); the cert CN
  becomes the MQTT username (`use_identity_as_username`).
- Per-device ACL: `pattern readwrite fleet/%u/#` — each gateway is confined to
  its own topic prefix. Cross-device delivery is blocked at the broker
  (verified: a gateway subscribed to a neighbor's topic receives nothing).
- `ingest` may only read; the rollout `ops` identity may only write
  `fleet/+/cmd/update` and read `fleet/+/evt/update_ack` — a compromised
  operator host cannot read fleet telemetry.
- The plain MQTT listener is bound to loopback inside the broker container
  and exists solely for the container healthcheck.

## Delivery guarantees

| Path | Guarantee | Mechanism |
|---|---|---|
| Buffered drain | at-least-once | outbox rows deleted only on broker PUBACK (`on_publish` → mid → record ids); on disconnect unacked rows re-send in a later window |
| Dedup / loss visibility | per-device `gap_count` / `dup_count` | monotonic `seq` tracked by ingest across restarts (persisted in the gateway outbox) |
| Update commands | exactly-once effect | retained + idempotent apply (same version → `noop`) |
