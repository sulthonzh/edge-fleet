"""Factory-floor PLC simulator.

Exposes three holding registers (unit id 1) driven by a bounded random walk,
mimicking a small Modbus TCP PLC feeding line sensors to an edge gateway:

    address 0 (40001): temperature_c   x 100
    address 1 (40002): vibration_mm_s  x 100
    address 2 (40003): power_w         x 10
"""

from __future__ import annotations

import random

MODBUS_PORT = 502
UNIT_ID = 1
REGISTER_COUNT = 3

BOUNDS = {
    "temp_c": (18.0, 85.0),
    "vibration_mm_s": (0.0, 12.0),
    "power_w": (40.0, 400.0),
}
STEP = {
    "temp_c": 0.8,
    "vibration_mm_s": 0.4,
    "power_w": 20.0,
}
SCALE = {
    "temp_c": 100,
    "vibration_mm_s": 100,
    "power_w": 10,
}


def initial_values(rng: random.Random) -> dict[str, float]:
    return {name: round(rng.uniform(low, high), 2) for name, (low, high) in BOUNDS.items()}


def walk(values: dict[str, float], rng: random.Random) -> dict[str, float]:
    """One tick of the bounded random walk — slow drift, no jumps."""
    walked = {}
    for name, value in values.items():
        low, high = BOUNDS[name]
        moved = value + rng.uniform(-STEP[name], STEP[name])
        walked[name] = round(min(high, max(low, moved)), 2)
    return walked


def encode_registers(values: dict[str, float]) -> list[int]:
    return [
        int(round(values["temp_c"] * SCALE["temp_c"])),
        int(round(values["vibration_mm_s"] * SCALE["vibration_mm_s"])),
        int(round(values["power_w"] * SCALE["power_w"])),
    ]


def decode_registers(registers: list[int]) -> dict[str, float]:
    order = ["temp_c", "vibration_mm_s", "power_w"]
    return {
        name: round(registers[i] / SCALE[name], 2) for i, name in enumerate(order)
    }


def start(host: str = "0.0.0.0", port: int = MODBUS_PORT, tick_s: float = 1.0) -> None:  # pragma: no cover - server loop
    """Run the Modbus TCP server forever, walking values every tick."""
    import asyncio

    from pymodbus.datastore import (
        ModbusSequentialDataBlock,
        ModbusServerContext,
        ModbusSlaveContext,
    )
    from pymodbus.server import StartAsyncTcpServer

    rng = random.Random("plc-line-1")
    values = initial_values(rng)

    slave = ModbusSlaveContext(hr=ModbusSequentialDataBlock(0, encode_registers(values) + [0] * 13))
    # pymodbus 3.8 removed the zero_mode kwarg; the attribute still governs
    # address mapping. True keeps our register map at 40001..40003 == offset 0.
    slave.zero_mode = True
    context = ModbusServerContext(slaves={UNIT_ID: slave}, single=False)

    async def refresh() -> None:
        while True:
            await asyncio.sleep(tick_s)
            values_new = walk(values, rng)
            values.update(values_new)
            context[UNIT_ID].setValues(3, 0, encode_registers(values))

    async def serve() -> None:
        await StartAsyncTcpServer(
            context=context,
            address=(host, port),
        )

    async def main() -> None:
        await asyncio.gather(refresh(), serve())

    asyncio.run(main())


if __name__ == "__main__":  # pragma: no cover
    import logging
    import os

    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    start(port=int(os.environ.get("MODBUS_PORT", MODBUS_PORT)))
