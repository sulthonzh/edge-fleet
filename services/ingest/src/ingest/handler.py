"""MQTT message handling: topic routing, payload validation, registry updates.

Malformed messages are counted and dropped, never crash the consumer — a fleet
of 100k devices will always contain a few emitting garbage, and the ingest
pipeline must survive them.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from ingest.registry import DeviceRegistry

log = logging.getLogger("ingest")

_TOPIC_RE = re.compile(
    r"^fleet/(?P<gw>[^/]+)/(?:(?P<kind>telemetry|status)|evt/(?P<evt>reconciled|update_ack))$"
)


@dataclass(frozen=True)
class RoutedTopic:
    gateway_id: str
    kind: str


def route_topic(topic: str) -> RoutedTopic | None:
    match = _TOPIC_RE.match(topic)
    if match is None:
        return None
    kind = match.group("kind") or match.group("evt")
    return RoutedTopic(gateway_id=match.group("gw"), kind=kind)


def validate_telemetry(payload: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not isinstance(payload.get("gw"), str) or not payload["gw"]:
        errors.append("gw must be a non-empty string")
    if not isinstance(payload.get("fw"), str):
        errors.append("fw must be a string")
    if not isinstance(payload.get("ts"), str):
        errors.append("ts must be an ISO string")
    if not isinstance(payload.get("seq"), int) or isinstance(payload.get("seq"), bool):
        errors.append("seq must be an integer")
    sensors = payload.get("sensors")
    if not isinstance(sensors, dict) or not sensors:
        errors.append("sensors must be a non-empty object")
    elif not all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        for value in sensors.values()
    ):
        errors.append("sensor values must be numeric")
    return errors


def parse_message(raw_payload: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw_payload)
    except (json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


class IngestHandler:
    def __init__(self, registry: DeviceRegistry, clock=time.time, ts_store=None) -> None:
        self._registry = registry
        self._clock = clock
        self._ts_store = ts_store
        self.processed = 0
        self.dropped = 0

    def on_message(self, topic: str, raw_payload: str) -> None:
        routed = route_topic(topic)
        if routed is None:
            log.debug("dropping message on unroutable topic %r", topic)
            self.dropped += 1
            return
        payload = parse_message(raw_payload)
        if payload is None:
            self._drop(routed.gateway_id, routed.kind, "malformed json")
            return

        if routed.kind == "telemetry":
            errors = validate_telemetry(payload)
            if errors:
                self._drop(routed.gateway_id, routed.kind, "; ".join(errors))
                return
            self._registry.on_telemetry(
                routed.gateway_id, payload["fw"], self._clock(), payload["seq"]
            )
            if self._ts_store is not None:
                sensors = payload["sensors"]
                self._ts_store.append(
                    routed.gateway_id,
                    self._clock(),
                    payload["seq"],
                    sensors.get("temp_c"),
                    sensors.get("vibration_mm_s"),
                    sensors.get("power_w"),
                )
        elif routed.kind == "status":
            state = payload.get("state")
            if state not in ("online", "offline"):
                self._drop(routed.gateway_id, routed.kind, "state must be online|offline")
                return
            self._registry.on_status(routed.gateway_id, state, self._clock())
        elif routed.kind == "reconciled":
            if not isinstance(payload.get("messages"), int):
                self._drop(routed.gateway_id, routed.kind, "messages must be an integer")
                return
            self._registry.on_reconciled(
                routed.gateway_id,
                payload["messages"],
                int(payload.get("remaining", 0)),
                payload.get("oldest_age_s"),
                self._clock(),
            )
        else:
            self._drop(routed.gateway_id, routed.kind, "unhandled kind")
        self.processed += 1

    def _drop(self, gateway_id: str, kind: str, reason: str) -> None:
        self.dropped += 1
        log.warning("dropping %s from %s: %s", kind, gateway_id, reason)

    @property
    def stats(self) -> dict[str, int]:
        return {"processed": self.processed, "dropped": self.dropped}
