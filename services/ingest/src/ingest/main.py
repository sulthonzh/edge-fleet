"""Ingest service entrypoint: MQTT subscription wired to the handler + API."""

from __future__ import annotations

import logging
import os
import threading
import time

from ingest.api import FleetApi
from ingest.handler import IngestHandler
from ingest.registry import DeviceRegistry

log = logging.getLogger("ingest")


def main() -> None:  # pragma: no cover - entrypoint wiring
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s"
    )
    import paho.mqtt.client as mqtt

    broker_host = os.environ.get("BROKER_HOST", "localhost")
    broker_port = int(os.environ.get("BROKER_PORT", "1883"))
    api_port = int(os.environ.get("API_PORT", "8080"))
    stale_after_s = float(os.environ.get("STALE_AFTER_S", "30"))

    persist_path = os.environ.get("PERSIST_PATH", "")
    store = None
    if persist_path:
        from ingest.store import DeviceStore

        store = DeviceStore(persist_path)
    registry = DeviceRegistry(stale_after_s=stale_after_s, on_change=store.upsert if store else None)
    if store is not None:
        for row in store.load_all():
            registry.load_row(row)
        log.info("registry restored from %s (%d devices)", persist_path, len(registry.snapshot(time.time())))
    ts_store = None
    ts_path = os.environ.get("TS_PATH", "")
    retention_hours = float(os.environ.get("RETENTION_HOURS", "168"))
    if ts_path:
        from ingest.tsdb import TelemetryStore

        ts_store = TelemetryStore(
            ts_path,
            flush_rows=int(os.environ.get("TS_FLUSH_ROWS", "200")),
            flush_interval_s=float(os.environ.get("TS_FLUSH_INTERVAL_S", "2")),
            queue_bound=int(os.environ.get("TS_QUEUE_BOUND", "5000")),
        )
        ts_store.start()
        log.info("tsdb historian at %s (retention=%sh)", ts_path, retention_hours)

        def _lifecycle():  # pragma: no cover - background loop
            while True:
                time.sleep(60)
                try:
                    ts_store.rollup()
                    purged = ts_store.retention_purge(retention_hours)
                    if purged:
                        log.info("retention purged %d raw rows", purged)
                except Exception:
                    log.exception("tsdb lifecycle pass failed")

        threading.Thread(target=_lifecycle, daemon=True).start()

    handler = IngestHandler(registry, clock=time.time, ts_store=ts_store)
    api = FleetApi(registry, handler, host="0.0.0.0", port=api_port, ts_store=ts_store)
    api.start()
    log.info("fleet api listening on :%d", api_port)

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="ingest")
    if os.environ.get("MQTT_TLS", "").strip().lower() in ("1", "true", "yes"):
        client.tls_set(
            ca_certs=os.environ.get("MQTT_CA", ""),
            certfile=os.environ.get("MQTT_CERT", ""),
            keyfile=os.environ.get("MQTT_KEY", ""),
        )
    client.on_message = lambda c, u, m: handler.on_message(
        m.topic, m.payload.decode("utf-8", errors="replace")
    )
    client.on_connect = lambda c, u, f, rc, props: c.subscribe("fleet/+/#", qos=1)
    while True:
        try:
            client.connect(broker_host, broker_port, keepalive=30)
            break
        except OSError as exc:
            # the broker may not be listening yet (co-scheduled start) or may
            # be restarting; ingest must wait, not crash
            log.warning("broker %s:%s not reachable (%s); retrying in 5s",
                        broker_host, broker_port, exc)
            time.sleep(5)
    while True:
        try:
            client.loop_forever()
        except OSError as exc:
            # loop_forever exits when an established session dies uncleanly
            # (broker SIGKILL, network partition). The ingest service is the
            # fleet's observability: it must outlive the broker.
            log.warning("broker session lost (%s); reconnecting in 5s", exc)
            time.sleep(5)
            try:
                client.reconnect()
            except OSError:
                pass


if __name__ == "__main__":  # pragma: no cover
    main()
