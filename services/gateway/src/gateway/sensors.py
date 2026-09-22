"""Sensor sources for the gateway telemetry stream.

Two interchangeable readers:

- ``SimSensorReader`` — deterministic per-gateway RNG (sites without a PLC)
- ``ModbusSensorReader`` — polls a Modbus TCP PLC (unit 1, holding registers
  40001-40003: temp_c x100, vibration_mm_s x100, power_w x10). Returns None
  on any transport/protocol failure so the caller can fall back to the sim —
  a gateway must keep telemetry alive even when its PLC is down.
"""

from __future__ import annotations

import random
from typing import Protocol

UNIT_ID = 1
REGISTER_ADDRESS = 0
REGISTER_COUNT = 3
_SCALE = [100.0, 100.0, 10.0]
_KEYS = ["temp_c", "vibration_mm_s", "power_w"]


class SensorReader(Protocol):
    def read(self) -> dict[str, float] | None: ...


class SimSensorReader:
    def __init__(self, seed: str) -> None:
        self._rng = random.Random(f"sensors-{seed}")

    def read(self) -> dict[str, float]:
        return {
            "temp_c": round(self._rng.uniform(18.0, 85.0), 2),
            "vibration_mm_s": round(self._rng.uniform(0.0, 12.0), 2),
            "power_w": round(self._rng.uniform(40.0, 400.0), 1),
        }


def decode_modbus_registers(registers: list[int]) -> dict[str, float]:
    return {
        key: round(registers[i] / _SCALE[i], 2)
        for i, key in enumerate(_KEYS[: len(registers)])
    }


class ModbusSensorReader:
    def __init__(self, host: str, port: int = 502, client_factory=None) -> None:
        self._host = host
        self._port = port
        self._client_factory = client_factory or self._default_client

    @staticmethod
    def _default_client(host: str, port: int):  # pragma: no cover - pymodbus wiring
        from pymodbus.client import ModbusTcpClient

        return ModbusTcpClient(host=host, port=port)

    def read(self) -> dict[str, float] | None:
        client = self._client_factory(self._host, self._port)
        try:
            if not client.connect():
                return None
            response = client.read_holding_registers(
                REGISTER_ADDRESS, count=REGISTER_COUNT, slave=UNIT_ID
            )
            if response.isError():
                return None
            return decode_modbus_registers(list(response.registers))
        except Exception:
            return None
        finally:
            try:
                client.close()
            except Exception:
                pass
