"""OPC-UA sensor reader.

Reads three float nodes from an OPC-UA server (the industrial counterpart of
the Modbus reader - many plants speak both). One connection per poll: the
plant historian is slow-changing and short sessions survive flaky plant
networks better than long-lived ones. Returns None on any failure so the
caller falls back to the sim reader; a gateway must keep telemetry alive
when its OT server is down.

Node ids follow the simulator's address space (ns=2;s=Sensor.*); override
per deployment via config when the plant namespace differs.
"""

from __future__ import annotations

import asyncio

DEFAULT_ENDPOINT = "opc.tcp://opc-sim:4840/edge/"
DEFAULT_NODES = {
    "temp_c": "ns=2;s=Sensor.Temperature",
    "vibration_mm_s": "ns=2;s=Sensor.Vibration",
    "power_w": "ns=2;s=Sensor.Power",
}


def decode_node_values(values: list[float | int | None]) -> dict[str, float] | None:
    """Map raw node values (positionally) to the sensor dict; None if any
    node is missing or not numeric."""
    keys = list(DEFAULT_NODES)
    if len(values) != len(keys):
        return None
    reading = {}
    for key, value in zip(keys, values):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        reading[key] = round(float(value), 2)
    return reading


def fetch_via_asyncua(endpoint: str, timeout_ms: int, node_ids: dict[str, str]) -> list:  # pragma: no cover - asyncua wiring
    """One synchronous poll: connect, read all nodes, disconnect."""

    async def _run() -> list:
        from asyncua import Client

        async with Client(endpoint, timeout=timeout_ms / 1000.0) as client:
            values = []
            for node_id in node_ids.values():
                node = client.get_node(node_id)
                values.append(await node.read_value())
            return values

    return asyncio.run(_run())


class OpcUaSensorReader:
    def __init__(self, endpoint: str = DEFAULT_ENDPOINT, nodes: dict[str, str] | None = None,
                 fetch=None, timeout_ms: int = 1500) -> None:
        self._endpoint = endpoint
        self._nodes = nodes or DEFAULT_NODES
        self._fetch = fetch or fetch_via_asyncua
        self._timeout_ms = timeout_ms

    def read(self) -> dict[str, float] | None:
        try:
            values = self._fetch(self._endpoint, self._timeout_ms, self._nodes)
        except Exception:
            return None
        return decode_node_values(list(values))
