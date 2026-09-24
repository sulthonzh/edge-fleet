"""Gateway device loop: telemetry generation, connectivity state machine,
store-and-forward buffering, bounded drain on reconnect, and remote updates.

The loop is driven by the deterministic connectivity model. While online it
publishes live telemetry and drains the outbox oldest-first in bounded batches
(never saturating a satellite uplink with a full backlog flush). While offline
it appends to the durable outbox. Every drain emits a reconciliation event so
the central fleet view can see catch-up progress.
"""

from __future__ import annotations

import logging
import os
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from gateway.buffer import TelemetryBuffer
from gateway.config import GatewayConfig
from gateway.connectivity import is_online
from gateway.opcua import OpcUaSensorReader
from gateway.sensors import ModbusSensorReader, SensorReader, SimSensorReader
from gateway.manifest import verify_command
from gateway.mqtt_client import (
    MqttTransport,
    parse_json_payload,
    reconciled_payload,
    reconciled_topic,
    status_payload,
    status_topic,
    telemetry_payload,
    telemetry_topic,
    update_ack_payload,
    update_ack_topic,
    update_command_topic,
)

log = logging.getLogger("gateway")


class Transport(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def is_connected(self) -> bool: ...
    def publish(self, topic: str, payload: str, qos: int = 1, retain: bool = False) -> int | None: ...
    def subscribe(self, topic: str, callback: Callable[[str, str], None]) -> None: ...


TransportFactory = Callable[..., Transport]


def iso_utc(epoch_s: float) -> str:
    return datetime.fromtimestamp(epoch_s, tz=timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


@dataclass
class TickReport:
    now: float
    online: bool
    transition: str | None = None
    published_live: int = 0
    buffered: int = 0
    drained: int = 0
    remaining: int = 0
    oldest_age_s: float | None = None


@dataclass
class UpdateResult:
    from_version: str
    to_version: str
    status: str


class DeviceLoop:
    def __init__(
        self,
        config: GatewayConfig,
        buffer: TelemetryBuffer,
        transport_factory: TransportFactory,
        clock: Callable[[], float] = time.time,
        heartbeat_path: str | None = None,
        sensor_reader: SensorReader | None = None,
    ) -> None:
        self._config = config
        self._buffer = buffer
        self._transport_factory = transport_factory
        self._clock = clock
        self._heartbeat_path = heartbeat_path
        self._sensor_fallback = SimSensorReader(config.gateway_id)
        if sensor_reader is not None:
            self._sensor_reader: SensorReader = sensor_reader
        elif config.opcua_endpoint:
            self._sensor_reader = OpcUaSensorReader(config.opcua_endpoint)
        elif config.modbus_host:
            self._sensor_reader = ModbusSensorReader(config.modbus_host, config.modbus_port)
        else:
            self._sensor_reader = self._sensor_fallback
        self._transport: Transport | None = None
        self._fw_lock = threading.Lock()
        # QoS 1 at-least-once contract: outbox rows are deleted only on broker
        # PUBACK (_on_puback); on disconnect the map is dropped so unacked
        # rows re-send in a later drain (consumers dedup via seq).
        self._manifest_pubkey = (
            Path(config.manifest_pubkey_path).read_bytes()
            if config.manifest_pubkey_path
            else None
        )
        self._inflight: dict[int, list[int]] = {}
        self._inflight_lock = threading.Lock()
        persisted_fw = buffer.get_meta("fw")
        self._firmware = persisted_fw if persisted_fw is not None else config.firmware_version
        self._seq = int(buffer.get_meta("seq", "0") or "0")
        if config.online_s or config.offline_s:
            self._cycle_overrides: tuple[int | None, int | None] = (config.online_s, config.offline_s)
        else:
            self._cycle_overrides = (None, None)

    @property
    def firmware_version(self) -> str:
        with self._fw_lock:
            return self._firmware

    @property
    def transport(self) -> Transport | None:
        return self._transport

    def _read_sensors(self) -> dict[str, float]:
        return self._sensor_reader.read() or self._sensor_fallback.read()

    def _make_transport(self) -> Transport:
        def _on_connect() -> None:
            self._transport_publish(
                status_topic(self._config.gateway_id),
                status_payload(
                    self._config.gateway_id, "online", iso_utc(self._clock()), reason="connected"
                ),
                retain=True,
            )
            self._transport_subscribe(
                update_command_topic(self._config.gateway_id), self._on_update_command
            )

        transport = self._transport_factory(on_connect=_on_connect, on_publish=self._on_puback)
        self._transport = transport
        transport.start()
        return transport

    def _on_puback(self, mid: int) -> None:
        with self._inflight_lock:
            record_ids = self._inflight.pop(mid, None)
        if record_ids:
            self._buffer.mark_sent(record_ids)

    def _transport_publish(self, topic: str, payload: str, retain: bool = False) -> int | None:
        transport = self._transport
        if transport is None:
            return None
        return transport.publish(topic, payload, retain=retain)

    def _transport_subscribe(self, topic: str, callback: Callable[[str, str], None]) -> None:
        if self._transport is not None:
            self._transport.subscribe(topic, callback)

    def apply_update(self, target_version: str) -> UpdateResult:
        """Idempotent firmware switch: same version is a no-op, new version
        applies and persists to the outbox meta store so it survives restarts."""
        with self._fw_lock:
            from_version = self._firmware
            if target_version == from_version:
                status = "noop"
            else:
                self._firmware = target_version
                self._buffer.set_meta("fw", target_version)
                status = "applied"
        return UpdateResult(from_version=from_version, to_version=target_version, status=status)

    def _on_update_command(self, topic: str, payload: str) -> None:
        """Runs on the MQTT network thread: must never raise (an exception
        here kills paho's callback loop and deafens the gateway), so failures
        surface as an error ack the rollout orchestrator treats as a failure."""
        if topic != update_command_topic(self._config.gateway_id):
            return
        if self._manifest_pubkey is not None:
            version = verify_command(payload, self._manifest_pubkey)
            if version is None:
                log.warning("rejecting update command: bad or missing signature")
                self._transport_publish(
                    update_ack_topic(self._config.gateway_id),
                    update_ack_payload(
                        self._config.gateway_id,
                        self.firmware_version,
                        "?",
                        "rejected",
                    ),
                )
                return
        else:
            parsed = parse_json_payload(payload)
            if parsed is None or not isinstance(parsed.get("version"), str):
                log.warning("ignoring malformed update command: %r", payload)
                return
            version = parsed["version"]
        try:
            result = self.apply_update(version)
        except Exception:
            log.exception("failed to apply update to %s", parsed["version"])
            self._transport_publish(
                update_ack_topic(self._config.gateway_id),
                update_ack_payload(
                    self._config.gateway_id, self.firmware_version, version, "error"
                ),
            )
            return
        self._transport_publish(
            update_ack_topic(self._config.gateway_id),
            update_ack_payload(
                self._config.gateway_id, result.from_version, result.to_version, result.status
            ),
        )
        log.info(
            "update command: %s -> %s (%s)", result.from_version, result.to_version, result.status
        )

    def _touch_heartbeat(self) -> None:
        if self._heartbeat_path:
            Path(self._heartbeat_path).touch(exist_ok=True)

    def tick(self) -> TickReport:
        now = self._clock()
        gw = self._config.gateway_id
        online = is_online(
            self._config.profile, gw, now, *self._cycle_overrides
        )
        report = TickReport(now=now, online=online)

        if online and self._transport is None:
            self._make_transport()
            report.transition = "online"
            log.info("connectivity: online")
        if not online and self._transport is not None:
            self._transport_publish(
                status_topic(gw),
                status_payload(gw, "offline", iso_utc(now), reason="scheduled"),
                retain=True,
            )
            self._transport.stop()
            self._transport = None
            with self._inflight_lock:
                self._inflight.clear()
            report.transition = "offline"
            log.info("connectivity: offline (scheduled window)")

        self._seq += 1
        self._buffer.set_meta("seq", str(self._seq))
        payload = telemetry_payload(gw, self.firmware_version, iso_utc(now), self._seq,
                                    self._read_sensors())
        topic = telemetry_topic(gw)

        if online and self._transport is not None and self._transport.is_connected():
            if self._transport.publish(topic, payload):
                report.published_live = 1
            else:
                self._buffer.append(topic, payload, now)
                report.buffered = 1
            report.drained, report.remaining, report.oldest_age_s = self._drain_outbox(now)
        else:
            self._buffer.append(topic, payload, now)
            report.buffered = 1

        self._touch_heartbeat()
        return report

    def _drain_outbox(self, now: float) -> tuple[int, int, float | None]:
        backlog = self._buffer.pending_count()
        if backlog == 0:
            return 0, 0, None
        oldest_age_s = self._buffer.oldest_age_s(now)
        with self._inflight_lock:
            inflight_ids = {rid for ids in self._inflight.values() for rid in ids}
        candidates = [
            record
            for record in self._buffer.next_batch(backlog)
            if record.id not in inflight_ids
        ]
        batch = candidates[: self._config.drain_batch]
        if not batch:
            return 0, backlog, oldest_age_s
        for record in batch:
            mid = self._transport_publish(record.topic, record.payload)
            if mid is not None:
                with self._inflight_lock:
                    self._inflight.setdefault(mid, []).append(record.id)
        remaining = backlog - len(batch)
        self._transport_publish(
            reconciled_topic(self._config.gateway_id),
            reconciled_payload(
                self._config.gateway_id, len(batch), remaining, oldest_age_s, iso_utc(now)
            ),
        )
        log.info(
            "drained %d buffered messages (%d remaining, oldest %.1fs old)",
            len(batch), remaining, oldest_age_s or 0.0,
        )
        return len(batch), remaining, oldest_age_s

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        stop_event = stop_event or threading.Event()
        while not stop_event.is_set():
            self.tick()
            stop_event.wait(self._config.telemetry_interval_s)


def build_transport_factory(config: GatewayConfig) -> TransportFactory:
    def factory(on_connect: Callable[[], None], on_publish: Callable[[int], None]) -> Transport:
        return MqttTransport(  # pragma: no cover - thin wiring
            host=config.broker_host,
            port=config.broker_port,
            client_id=f"gateway-{config.gateway_id}",
            will_topic=status_topic(config.gateway_id),
            will_payload=status_payload(config.gateway_id, "offline", "", reason="crash"),
            on_connect=on_connect,
            on_publish=on_publish,
            tls_ca=config.ca_path or None,
            tls_cert=config.cert_path or None,
            tls_key=config.key_path or None,
        )

    return factory


def main() -> None:  # pragma: no cover - entrypoint wiring
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s"
    )
    from gateway.config import load_config

    config = load_config()
    buffer = TelemetryBuffer(config.buffer_path)
    loop = DeviceLoop(
        config=config,
        buffer=buffer,
        transport_factory=build_transport_factory(config),
        heartbeat_path=os.environ.get("HEARTBEAT_PATH", "/tmp/gateway-heartbeat"),
    )
    stop = threading.Event()

    def _shutdown(signum, frame):
        log.info("signal %s received, shutting down", signum)
        stop.set()

    import signal

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        loop.run_forever(stop)
    finally:
        transport = loop.transport
        if transport is not None:
            transport.publish(
                status_topic(config.gateway_id),
                status_payload(
                    config.gateway_id,
                    "offline",
                    iso_utc(time.time()),
                    reason="shutdown",
                ),
                retain=True,
            )
            transport.stop()
        buffer.close()


if __name__ == "__main__":  # pragma: no cover
    main()
