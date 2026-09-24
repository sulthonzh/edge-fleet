"""In-memory fleet device registry: presence, telemetry counters,
reconciliation history, and stale-state inference.

State model:
- ``online``   telemetry seen recently or an explicit online status
- ``offline``  explicit offline status (graceful leave, or broker-published
               Last Will after a crash) with no newer telemetry
- ``stale``    connection believed alive but telemetry stopped arriving —
               the signature of a hung application on a live TCP session
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from typing import Any


@dataclass
class DeviceState:
    gateway_id: str
    firmware: str | None = None
    last_seen_ts: float | None = None
    last_status: str | None = None
    last_status_ts: float | None = None
    last_seq: int | None = None
    gap_count: int = 0
    dup_count: int = 0
    telemetry_count: int = 0
    reconciliation_count: int = 0
    last_reconciliation: dict[str, Any] | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, state: str) -> dict[str, Any]:
        return {
            "gw": self.gateway_id,
            "state": state,
            "fw": self.firmware,
            "last_seen_ts": self.last_seen_ts,
            "telemetry_count": self.telemetry_count,
            "last_seq": self.last_seq,
            "gap_count": self.gap_count,
            "dup_count": self.dup_count,
            "reconciliation_count": self.reconciliation_count,
            "last_reconciliation": self.last_reconciliation,
        }


class DeviceRegistry:
    def __init__(self, stale_after_s: float = 30.0, on_change=None) -> None:
        self._lock = threading.Lock()
        self._devices: dict[str, DeviceState] = {}
        self._stale_after_s = stale_after_s
        self._on_change = on_change

    def on_telemetry(self, gateway_id: str, firmware: str, ts: float, seq: int) -> None:
        with self._lock:
            state = self._devices.setdefault(gateway_id, DeviceState(gateway_id=gateway_id))
            state.firmware = firmware
            state.last_seen_ts = max(state.last_seen_ts or 0.0, ts)
            state.telemetry_count += 1
            if state.last_seq is None or seq > state.last_seq:
                if state.last_seq is not None:
                    state.gap_count += seq - state.last_seq - 1
                state.last_seq = seq
            else:
                state.dup_count += 1
            self._notify(state)

    def on_status(self, gateway_id: str, status: str, ts: float) -> None:
        with self._lock:
            state = self._devices.setdefault(gateway_id, DeviceState(gateway_id=gateway_id))
            state.last_status = status
            state.last_status_ts = ts
            self._notify(state)

    def on_reconciled(
        self, gateway_id: str, messages: int, remaining: int, oldest_age_s: float | None, ts: float
    ) -> None:
        with self._lock:
            state = self._devices.setdefault(gateway_id, DeviceState(gateway_id=gateway_id))
            state.reconciliation_count += 1
            state.last_reconciliation = {
                "messages": messages,
                "remaining": remaining,
                "oldest_age_s": oldest_age_s,
                "ts": ts,
            }
            state.last_seen_ts = max(state.last_seen_ts or 0.0, ts)
            self._notify(state)

    def compute_state(self, state: DeviceState, now_ts: float) -> str:
        if state.last_status == "offline" and (
            state.last_seen_ts is None or (state.last_status_ts or 0.0) >= state.last_seen_ts
        ):
            return "offline"
        if state.last_seen_ts is not None and now_ts - state.last_seen_ts <= self._stale_after_s:
            return "online"
        if state.last_seen_ts is not None:
            return "stale"
        return "offline"

    def _notify(self, state: DeviceState) -> None:
        if self._on_change is not None:
            self._on_change(
                (
                    state.gateway_id,
                    state.firmware,
                    state.last_seen_ts,
                    state.last_status,
                    state.last_status_ts,
                    state.telemetry_count,
                    state.reconciliation_count,
                    json.dumps(state.last_reconciliation) if state.last_reconciliation else None,
                    state.last_seq,
                    state.gap_count,
                    state.dup_count,
                )
            )

    def load_row(self, row: tuple) -> None:
        with self._lock:
            state = DeviceState(gateway_id=row[0])
            state.firmware = row[1]
            state.last_seen_ts = row[2]
            state.last_status = row[3]
            state.last_status_ts = row[4]
            state.telemetry_count = row[5] or 0
            state.reconciliation_count = row[6] or 0
            state.last_reconciliation = json.loads(row[7]) if row[7] else None
            state.last_seq = row[8]
            state.gap_count = row[9] or 0
            state.dup_count = row[10] or 0
            self._devices[row[0]] = state

    def snapshot(self, now_ts: float) -> list[dict[str, Any]]:
        with self._lock:
            devices = [d for _, d in sorted(self._devices.items())]
            return [d.to_dict(self.compute_state(d, now_ts)) for d in devices]

    def device(self, gateway_id: str, now_ts: float) -> dict[str, Any] | None:
        with self._lock:
            state = self._devices.get(gateway_id)
            if state is None:
                return None
            return state.to_dict(self.compute_state(state, now_ts))
