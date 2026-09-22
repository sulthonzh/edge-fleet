# Fleet Updates

## The staged rollout

`deploy/rollout.py` updates the fleet in waves with health gates:

```
$ docker compose --profile tools run --rm ops run \
    --api http://ingest:8080 --broker broker:1883 --target-version 2.1.0

wave 1/3: 1 device(s): gw-001
wave 1 verdict: pass (applied=1 noop=0 deferred=0 failed=0)
wave 2/3: 1 device(s): gw-002
wave 2 verdict: pass (applied=1 noop=0 deferred=0 failed=0)
wave 3/3: 3 device(s): gw-003, gw-004, gw-005
wave 3 verdict: pass (applied=1 noop=0 deferred=2 failed=0)
```

Design rules:

1. **Canary first, always.** The first wave is at least one device (5% of the
   fleet at scale). The blast radius of a bad release is one device, never the
   fleet.
2. **`error` acks abort the rollout.** A device that explicitly fails its
   update stops the waves — the remaining devices are never touched.
3. **Offline devices are `deferred`, not failed.** Update commands are
   published retained; a device in an offline window receives the command on
   reconnect and converges on its own. In the verified e2e run, the two
   deferred devices (satellite and long-haul profiles) reached `fw 2.1.0`
   within 21 seconds of the rollout completing — without operator action.

Only acks observed **after** a wave's commands were published count toward
that wave's verdict — an earlier wave's retained-command redelivery (a `noop`
ack) must never mask a later wave's outcome.

## Update commands are idempotent

Gateways treat `cmd/update {version}` idempotently:

- same version → `noop` ack (redelivery after reconnect is harmless)
- new version → apply + **persist to the durable outbox meta store**, then
  `applied` ack — the firmware survives a restart immediately after update
- failure → `error` ack; the MQTT callback thread never dies (an exception in
  a paho callback would silently deafen the gateway)

## The "900 MB → 40 MB" problem

This is image engineering, and the repo proves it with measured sizes:

| Image | Size | What it is |
|---|---|---|
| `python:3.12` (full) | **1.62 GB** | the naive base — build toolchain, docs, headers |
| `edgefleet-gw-builder` | 194 MB | slim + deps + build state |
| `edge-fleet-gw-001` (runtime) | **178 MB** | multi-stage result, non-root |
| `edge-fleet-broker` | 23.9 MB | mosquitto |

Mechanics, each visible in `services/gateway/Dockerfile`:

1. **Multi-stage build.** The builder installs dependencies into a `--prefix`;
   the runtime copies only the installed artifacts. No pip, no caches, no
   intermediate state.
2. **Slim base.** `python:3.12-slim` instead of `python:3.12` — 1.62 GB →
   179 MB before a single line of app code.
3. **Layer reuse is the real win at fleet scale.** The app layer of the
   gateway image is **49 kB** and the dependency layer **831 kB**. A firmware
   update that changes only application code ships ~50 kB of new layers —
   every device pulls three orders of magnitude less than the "full image"
   number. This is the same mechanism that shrinks a 900 MB release to 40 MB
   on constrained links: unchanged base layers are already on the device.
4. **At real scale** the remaining gap is closed by registry-side deltas
   (zstd-compressed layer diffs / chunked pulls) and by shipping application
   layers separately from rarely-changing runtime layers — which this layout
   already prepares for.

## Non-negotiables baked into the images

- non-root users (`gateway` uid 10001, `ingest` uid 10002, mosquitto unprivileged)
- `PYTHONDONTWRITEBYTECODE`, no build toolchain in the runtime layer
- healthchecks: ingest answers `/health`; gateways prove process liveness via
  a heartbeat file refreshed every loop tick (an offline-window gateway still
  passes — connectivity state is the broker's job, process liveness is the
  container's)
- config baked into images (no bind mounts) so the stack runs on any docker
  daemon, including remote contexts over SSH
