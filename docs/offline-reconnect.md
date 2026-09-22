# Offline & Reconnect Design

## The problem shape

Industrial edge devices are not servers with predictable networks. They are
behind satellite links, cellular modems, factory NATs, and maintenance
windows. Three concrete behaviors must be designed for:

1. **Short, frequent dropouts** (factory floor Wi-Fi, interference)
2. **Scheduled long gaps** (satellite pass windows: minutes online, tens of
   minutes offline)
3. **Extreme absence** (device powered down or disconnected for weeks/months)

This project simulates all three with deterministic connectivity profiles:

| Profile | Cycle (online/offline) | Models |
|---|---|---|
| `stable` | 24 h / 60 s | healthy site, daily maintenance window |
| `flaky` | 40 s / 20 s (demo-tuned) | factory floor dropouts |
| `satellite` | 12 s / 36 s (demo-tuned) | store-and-forward batch windows |
| `longhaul` | 15 s / 75 s (demo-tuned) | remote site, long absence |

Profiles are **time-deterministic and phase-shifted per device** (each gateway
hashes to a stable offset), so the fleet is never synchronized — dropouts
scatter across devices exactly like real fleets, and behavior is reproducible
in tests (`gateway.connectivity` is fully unit-tested against hand-computed
cycle boundaries).

## Store-and-forward: the outbox

While offline, the device loop appends every telemetry message to a local
SQLite outbox:

- **WAL journal mode** — crash-safe across power loss, the failure mode that
  actually matters on edge hardware
- **Single-writer discipline** — all buffer operations are lock-guarded; the
  MQTT network thread (update commands) and the main loop share it safely
- **Monotonic `seq` persisted in the outbox** — gaps in the sequence are
  detectable by consumers even across device restarts

On reconnect the drain is **bounded** (`DRAIN_BATCH`, default 50 messages per
loop tick): a device with a three-month backlog trickles it out over multiple
ticks instead of saturating the uplink the second it returns. Verified in the
e2e run:

```
gw-005 | drained 50 buffered messages (21 remaining, oldest 161.9s old)
gw-005 | drained 21 buffered messages (0 remaining, oldest 44.4s old)
```

Every drain publishes a `reconciled` event:

```json
{"gw": "gw-005", "messages": 50, "remaining": 21, "oldest_age_s": 161.9, "ts": "..."}
```

so the fleet API can watch catch-up converge (`reconciliation_count` and
`last_reconciliation` per device) instead of guessing.

## What happens after three months offline?

Exactly the same code path, with three additions that make it safe:

1. **Firmware catch-up via retained command.** The device's update command is
   retained by the broker. Whenever the device reconnects — three minutes or
   three months later — the subscription delivers the current command and the
   device converges (idempotently: if it already ran that version during a
   previous reconnect, the ack is `noop`).
2. **Sequence gaps, not silence.** The `seq` counter persists across restarts
   in the outbox. A long absence is visible as buffered messages with old
   `ts` values and a large `oldest_age_s` in reconciliation events — the data
   is honest about when it was sampled.
3. **Presence is announced, not inferred.** The reconnecting device publishes
   a retained `online` status, and the broker's retained `offline` will (crash
   case) is overwritten by real traffic. No polling loop required.

## Presence during the offline window: graceful vs crash

| Exit path | What the broker sees | What ingest shows |
|---|---|---|
| Scheduled offline window / shutdown | retained `offline(reason=scheduled|shutdown)` published before clean disconnect | `offline` immediately |
| Crash / power loss / `SIGKILL` | **Last Will** `offline(reason=crash)` published by broker after keepalive expiry (~15 s at keepalive 10 s) | `offline` within ~15 s |
| Hung app, live TCP | nothing — no will fires | `stale` after `stale_after_s` |

The third row is why `stale` exists as a distinct state: it isolates
"application unhealthy" from "device unreachable" — different runbooks,
different responders.
