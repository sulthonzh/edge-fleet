#!/usr/bin/env python3
"""Fleet throughput scale simulation.

Spawns N MQTT publishers spread across the enrolled gateway identities
(each connection uses a real per-device certificate, so the broker's mTLS
and ACL layers are exercised, not bypassed). Measures messages/sec through
the live broker+ingest pipeline by sampling the ingest /metrics counters.

Usage (against the live nomad stack on the site host):
    python scale-sim.py --duration 60 --connections 100 \
        --broker 127.0.0.1:8883 --metrics http://127.0.0.1:18081/metrics

Certificates are read from /tmp/gw6-build/certs (or --certs-dir): each
connection picks gw-001..gw-005 round-robin and publishes telemetry under
that identity's topic prefix (ACL-confined, exactly like real devices).
"""

from __future__ import annotations

import argparse
import json
import threading
import time
import urllib.request

import paho.mqtt.client as mqtt

IDENTITIES = ["gw-001", "gw-002", "gw-003", "gw-004", "gw-005"]


def fetch_processed(metrics_url: str) -> int:
    with urllib.request.urlopen(metrics_url, timeout=10) as response:
        for line in response.read().decode().splitlines():
            if line.startswith('edgefleet_ingest_messages_total{kind="processed"}'):
                return int(line.split()[-1])
    raise RuntimeError("processed counter not found in /metrics")


class Publisher(threading.Thread):
    def __init__(self, identity: str, cert_dir: str, broker_host: str, broker_port: int,
                 duration_s: float, interval_s: float):
        super().__init__(daemon=True)
        self.identity = identity
        self.cert_dir = cert_dir
        self.broker_host = broker_host
        self.broker_port = broker_port
        self.duration_s = duration_s
        self.interval_s = interval_s
        self.published = 0
        self.errors = 0

    def run(self) -> None:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2, client_id=f"scale-{self.identity}-{id(self)}"
        )
        client.tls_set(
            ca_certs=f"{self.cert_dir}/ca.crt",
            certfile=f"{self.cert_dir}/device-{self.identity}.crt",
            keyfile=f"{self.cert_dir}/device-{self.identity}.key",
        )
        try:
            client.connect(self.broker_host, self.broker_port, 30)
            client.loop_start()
        except Exception:
            self.errors += 1
            return
        deadline = time.monotonic() + self.duration_s
        seq = 0
        while time.monotonic() < deadline:
            seq += 1
            from datetime import UTC, datetime

            ts = datetime.fromtimestamp(time.time(), tz=UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            payload = json.dumps({
                "gw": self.identity, "fw": "scale", "ts": ts, "seq": seq,
                "sensors": {"temp_c": 42.0, "vibration_mm_s": 1.0, "power_w": 100.0},
            })
            info = client.publish(
                f"fleet/{self.identity}/telemetry", payload, qos=1
            )
            # count only broker-acknowledged messages: fire-and-forget
            # counting lies when the client queue is discarded at stop
            try:
                info.wait_for_publish(timeout=5)
                if info.is_published():
                    self.published += 1
                else:
                    self.errors += 1
            except (ValueError, RuntimeError):
                self.errors += 1
            time.sleep(self.interval_s)
        client.loop_stop()
        client.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--broker", default="127.0.0.1:8883")
    parser.add_argument("--metrics", default="http://127.0.0.1:18081/metrics")
    parser.add_argument("--certs-dir", default="/tmp/gw6-build/certs")
    parser.add_argument("--connections", type=int, default=100)
    parser.add_argument("--duration", type=float, default=60)
    parser.add_argument("--interval", type=float, default=1.0,
                        help="seconds between messages per connection")
    args = parser.parse_args()

    host, _, port = args.broker.partition(":")
    processed_before = fetch_processed(args.metrics)

    publishers = []
    for i in range(args.connections):
        identity = IDENTITIES[i % len(IDENTITIES)]
        publishers.append(Publisher(
            identity, args.certs_dir, host, int(port or 8883), args.duration, args.interval
        ))
    started = time.monotonic()
    for p in publishers:
        p.start()
        time.sleep(0.02)  # stagger connects; arrival rate ramps like a real fleet
    for p in publishers:
        p.join()

    time.sleep(5)  # let in-flight QoS 1 messages land and be ingested
    processed_after = fetch_processed(args.metrics)
    elapsed = time.monotonic() - started
    published = sum(p.published for p in publishers)
    errors = sum(p.errors for p in publishers)
    ingested = processed_after - processed_before
    print(json.dumps({
        "connections": args.connections,
        "identities": len(IDENTITIES),
        "duration_s": round(elapsed, 1),
        "published": published,
        "publish_errors": errors,
        "ingested_delta": ingested,
        "throughput_msgs_per_sec": round(published / elapsed, 1),
        "ingest_rate_msgs_per_sec": round(ingested / elapsed, 1),
    }, indent=2))


if __name__ == "__main__":
    main()
