# Running the Edge Fleet on Nomad

Verified end-to-end on a single-host Nomad 1.10 agent (dev config in
`deploy/nomad/dev-agent.hcl`), including a live staged rollout to `fw 2.2.0`
with deferred-device convergence.

## Why Nomad at the edge

- one static binary per site; no quorum required at the far edge (a single
  client+server agent runs an entire site)
- Docker workloads with restart/reschedule/update semantics comparable to the
  compose reference deployment
- jobs split so a gateway rollout can never block the site core:
  `edge-core.nomad.hcl` (broker + ingest + proxy) and
  `edge-gateways.nomad.hcl` (one task per device identity)

## Verified bring-up sequence

```bash
# 0. images: build via compose, then serve from the edge-local registry
docker compose build
docker run -d --name edge-registry --restart=unless-stopped \
  -p 127.0.0.1:5000:5000 -v /tmp/edgefleet-registry:/var/lib/registry registry:2
for img in broker ingest edge-proxy gw-001 gw-002 gw-003 gw-004 gw-005; do
  docker tag edge-fleet-$img:latest localhost:5000/edge-fleet-$img:latest
  docker push localhost:5000/edge-fleet-$img:latest
done

# 1. agent (single-node lab config)
mkdir -p /tmp/edgefleet/gw-{001,002,003,004,005} /tmp/nomad-dev
for i in 1 2 3 4 5; do chown -R 10001:10001 /tmp/edgefleet/gw-00$i; done
nomad agent -config deploy/nomad/dev-agent.hcl &

# 2. deploy
nomad job run deploy/nomad/edge-core.nomad.hcl
nomad job run deploy/nomad/edge-gateways.nomad.hcl

# 3. verify
nomad job status edge-core && nomad job status edge-gateways
curl http://127.0.0.1:18081/api/fleet        # ingest (host netns)
curl http://<node-ip>:18090/api/fleet        # edge proxy (published port)

# 4. staged rollout against the nomad fleet
docker run --rm --network host \
  -e MQTT_TLS=true -e MQTT_CA=/certs/ca.crt -e MQTT_CERT=/certs/ops.crt -e MQTT_KEY=/certs/ops.key \
  edge-fleet-ops:latest run \
  --api http://127.0.0.1:18081 --broker 127.0.0.1:8883 \
  --target-version 2.2.0 --ack-timeout 25
```

## Gotchas found during live verification (all fixed in the job files)

These are the reasons the job files look the way they do — each cost a real
debugging cycle:

| Symptom | Root cause | Fix in job files |
|---|---|---|
| tasks start, die in ~2 s, exit 1, logs vanish with the container | alloc dirs GC'd fast on a busy host; crash loop hides the traceback | gateway tasks tee output into the durable outbox volume (`/data/task-output.log`) |
| ingest crash-loops at co-start | synchronous `connect()` hits broker before it listens → ConnectionRefused → exit | ingest now retries connect every 5 s (code fix, `ingest.main`), restart policy rides the rest |
| broker "Up" but 8883 refused | a zombie container from an earlier alloc still held a published binding on 8883 | purge old jobs before redeploy; `docker ps` for ancestors of the same image |
| groups with static ports land on bridge network with published ports, not host netns | nomad's group-level networking publishes static ports via docker-proxy on the node IP — breaking the 127.0.0.1 wiring | per-task `config { network_mode = "host" }` for broker/ingest/gateways (the proxy intentionally stays bridge+published) |
| `service {}` blocks queue all allocations forever | services default to the Consul provider → auto-added `consul.version >= 1.8` constraint excludes the node | drop the service blocks (fleet wiring uses host ports) or set `provider = "nomad"` |
| reschedule deadlocks after early failures | default restart policy `mode = "fail"` + ambiguous `unlimited` reschedule | explicit restart/reschedule blocks per group |
| `docker tag docker.io/library/X` is a no-op for local images | docker normalizes the reference; nomad's exact-match image lookup then pulls from Docker Hub and fails | the edge-local registry — which is the pattern you want at a constrained site anyway |

## Resource model (per site, as placed)

| Task | CPU | Memory |
|---|---|---|
| broker | 100 MHz | 64 MiB |
| ingest | 100 MHz | 96 MiB |
| edge-proxy | 50 MHz | 48 MiB |
| each gateway | 100 MHz | 96 MiB |

Total for the verified 5-device site: ~750 MHz / 720 MiB — comfortably inside
a fanless edge box, with headroom for the local registry.

## Staged updates

The `gateways` group carries `update { max_parallel = 1, min_healthy_time = 15s,
auto... }`: a `nomad job run` with a new image tag updates one task at a time
with an observation window — the swarm-comparable counterpart of
`deploy/rollout.py`'s MQTT-level waves (which remain the in-band mechanism for
firmware the orchestrator cannot re-image).
