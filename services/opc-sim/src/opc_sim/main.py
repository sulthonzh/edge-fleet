"""OPC-UA plant simulator.

Exposes three float nodes (ns=2;s=Sensor.*) driven by a bounded random walk,
mimicking a plant historian feed for an edge gateway:

    ns=2;s=Sensor.Temperature   temp_c
    ns=2;s=Sensor.Vibration     vibration_mm_s
    ns=2;s=Sensor.Power         power_w
"""

from __future__ import annotations

import asyncio
import random

BOUNDS = {
    "temp_c": (18.0, 85.0),
    "vibration_mm_s": (0.0, 12.0),
    "power_w": (40.0, 400.0),
}
NODE_IDS = {
    "temp_c": "ns=2;s=Sensor.Temperature",
    "vibration_mm_s": "ns=2;s=Sensor.Vibration",
    "power_w": "ns=2;s=Sensor.Power",
}


def walk(values: dict[str, float], rng: random.Random) -> dict[str, float]:
    walked = {}
    for name, value in values.items():
        low, high = BOUNDS[name]
        stepped = value + rng.uniform(-0.6, 0.6)
        walked[name] = round(min(high, max(low, stepped)), 2)
    return walked


async def start(endpoint: str = "opc.tcp://0.0.0.0:4840/edge/", tick_s: float = 1.0) -> None:  # pragma: no cover
    from asyncua import Server, ua

    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    idx = await server.register_namespace("http://edge-fleet.local/sensors/")
    assert idx == 2, f"sensor namespace expected at index 2, got {idx}"
    objects = server.nodes.objects
    sensor = await objects.add_object(ua.NodeId("Sensor", 2), "Sensor")
    nodes = {}
    for node_path in NODE_IDS.values():
        bare_name = node_path.split(";s=")[-1]
        node = await sensor.add_variable(ua.NodeId(bare_name, 2), bare_name, 0.0)
        await node.set_writable()
        nodes[node_path] = node

    rng = random.Random("opc-line-1")
    values = {name: round(rng.uniform(*bounds), 2) for name, bounds in BOUNDS.items()}

    async def refresh() -> None:
        while True:
            await asyncio.sleep(tick_s)
            values.update(walk(values, rng))
            for name, node_path in NODE_IDS.items():
                await nodes[node_path].write_value(
                    ua.Variant(values[name], ua.VariantType.Double)
                )

    async def serve() -> None:
        async with server:
            await asyncio.Future()

    await asyncio.gather(refresh(), serve())


if __name__ == "__main__":  # pragma: no cover
    import os

    asyncio.run(start(endpoint=os.environ.get("OPCUA_ENDPOINT", "opc.tcp://0.0.0.0:4840/edge/")))
