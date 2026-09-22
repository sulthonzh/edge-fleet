"""MQTT topic scheme, payload envelopes, reconnect policy, and the paho-backed
transport.

Pure functions (topics, envelopes, backoff) carry the fleet's wire contract and
are fully unit-tested. ``MqttTransport`` is a thin paho wrapper; the paho
surface itself is exercised by the integration suite.
"""

from __future__ import annotations

import json
from typing import Any, Callable

import paho.mqtt.client as mqtt

QOS_AT_LEAST_ONCE = 1
DEFAULT_KEEPALIVE_S = 10


def telemetry_topic(gateway_id: str) -> str:
    return f"fleet/{gateway_id}/telemetry"


def status_topic(gateway_id: str) -> str:
    return f"fleet/{gateway_id}/status"


def reconciled_topic(gateway_id: str) -> str:
    return f"fleet/{gateway_id}/evt/reconciled"


def update_command_topic(gateway_id: str) -> str:
    return f"fleet/{gateway_id}/cmd/update"


def update_ack_topic(gateway_id: str) -> str:
    return f"fleet/{gateway_id}/evt/update_ack"


def backoff_delay_s(attempt: int, base_s: float = 1.0, cap_s: float = 60.0) -> float:
    """Exponential backoff for broker reconnects: 1s, 2s, 4s ... capped."""
    return min(cap_s, base_s * (2 ** max(0, attempt)))


def telemetry_payload(
    gateway_id: str,
    firmware_version: str,
    ts: str,
    seq: int,
    sensors: dict[str, float],
) -> str:
    return json.dumps(
        {
            "gw": gateway_id,
            "fw": firmware_version,
            "ts": ts,
            "seq": seq,
            "sensors": sensors,
        }
    )


def status_payload(gateway_id: str, state: str, ts: str, reason: str = "") -> str:
    return json.dumps({"gw": gateway_id, "state": state, "ts": ts, "reason": reason})


def reconciled_payload(
    gateway_id: str, messages: int, remaining: int, oldest_age_s: float | None, ts: str
) -> str:
    return json.dumps(
        {
            "gw": gateway_id,
            "messages": messages,
            "remaining": remaining,
            "oldest_age_s": oldest_age_s,
            "ts": ts,
        }
    )


def update_command_payload(target_version: str) -> str:
    return json.dumps({"version": target_version})


def update_ack_payload(gateway_id: str, from_version: str, to_version: str, status: str) -> str:
    return json.dumps({"gw": gateway_id, "from": from_version, "to": to_version, "status": status})


class MqttTransport:
    """Thin paho client wrapper with a Last Will for fleet presence.

    The Last Will matters: if the gateway dies without a clean disconnect,
    the broker announces it offline — that is how the fleet detects crashed
    devices on flaky links (keepalive is short on purpose).
    """

    def __init__(
        self,
        host: str,
        port: int,
        client_id: str,
        will_topic: str,
        will_payload: str,
        on_connect: Callable[[], None] | None = None,
        on_publish: Callable[[int], None] | None = None,
        keepalive_s: int = DEFAULT_KEEPALIVE_S,
        tls_ca: str | None = None,
        tls_cert: str | None = None,
        tls_key: str | None = None,
    ) -> None:  # pragma: no cover - paho wiring, covered by integration suite
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        self._client.on_connect = self._handle_connect
        self._client.on_publish = self._handle_publish
        self._on_connect = on_connect
        self._on_publish = on_publish
        self._client.will_set(will_topic, will_payload, qos=QOS_AT_LEAST_ONCE, retain=True)
        if tls_ca is not None:
            self._client.tls_set(ca_certs=tls_ca, certfile=tls_cert, keyfile=tls_key)
        self._client.connect_async(host, port, keepalive_s)

    def _handle_connect(self, client, userdata, flags, reason_code, properties):  # pragma: no cover
        if not reason_code.is_failure and self._on_connect is not None:
            self._on_connect()

    def _handle_publish(self, client, userdata, mid, *extra):  # pragma: no cover
        # paho v2 passes (client, userdata, mid) on MQTTv3.1.1 and
        # (client, userdata, mid, reason_code, properties) on v5.
        if self._on_publish is not None:
            self._on_publish(mid)

    def start(self) -> None:  # pragma: no cover
        self._client.loop_start()

    def stop(self) -> None:  # pragma: no cover
        self._client.disconnect()
        self._client.loop_stop()

    def is_connected(self) -> bool:  # pragma: no cover
        return self._client.is_connected()

    def publish(
        self, topic: str, payload: str, qos: int = QOS_AT_LEAST_ONCE, retain: bool = False
    ) -> int | None:  # pragma: no cover
        """Enqueue a publish; returns the message id used for PUBACK matching,
        or None when the client could not accept the message."""
        info = self._client.publish(topic, payload, qos=qos, retain=retain)
        return info.mid if info.rc == mqtt.MQTT_ERR_SUCCESS else None

    def subscribe(self, topic: str, callback: Callable[[str, str], None]) -> None:  # pragma: no cover
        def _route(client, userdata, message):
            callback(message.topic, message.payload.decode("utf-8", errors="replace"))

        self._client.message_callback_add(topic, _route)
        self._client.subscribe(topic, qos=QOS_AT_LEAST_ONCE)


def parse_json_payload(raw: str) -> dict[str, Any] | None:
    """Parse a JSON object payload; return None on any malformed input."""
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None
