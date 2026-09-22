"""Tests for sensor readers: sim determinism, Modbus decode, PLC-down fallback."""

from __future__ import annotations

import pytest

from gateway.sensors import (
    ModbusSensorReader,
    SimSensorReader,
    decode_modbus_registers,
)


class FakeResponse:
    def __init__(self, registers=None, error=False):
        self.registers = registers or []
        self._error = error

    def isError(self):
        return self._error


class FakeClient:
    def __init__(self, response=None, connect_ok=True, raise_on_read=False):
        self.response = response or FakeResponse()
        self.connect_ok = connect_ok
        self.raise_on_read = raise_on_read
        self.closed = False

    def connect(self):
        return self.connect_ok

    def read_holding_registers(self, address, count, slave):
        assert address == 0 and count == 3 and slave == 1
        if self.raise_on_read:
            raise OSError("plc unreachable")
        return self.response

    def close(self):
        self.closed = True


def factory_returning(client):
    return lambda host, port: client


class TestSimSensorReader:
    def test_shape_and_bounds(self):
        reading = SimSensorReader("gw-1").read()
        assert 18.0 <= reading["temp_c"] <= 85.0
        assert 0.0 <= reading["vibration_mm_s"] <= 12.0
        assert 40.0 <= reading["power_w"] <= 400.0

    def test_deterministic_per_seed(self):
        assert SimSensorReader("gw-1").read() == SimSensorReader("gw-1").read()


class TestDecode:
    def test_decode_matches_plc_register_map(self):
        assert decode_modbus_registers([4250, 314, 3550]) == {
            "temp_c": 42.5,
            "vibration_mm_s": 3.14,
            "power_w": 355.0,
        }


class TestModbusSensorReader:
    def test_happy_path_reads_registers(self):
        client = FakeClient(FakeResponse([4250, 314, 3550]))
        reader = ModbusSensorReader("plc", 502, client_factory=factory_returning(client))
        assert reader.read() == {"temp_c": 42.5, "vibration_mm_s": 3.14, "power_w": 355.0}
        assert client.closed

    def test_connect_failure_returns_none(self):
        reader = ModbusSensorReader(
            "plc", 502, client_factory=factory_returning(FakeClient(connect_ok=False))
        )
        assert reader.read() is None

    def test_error_response_returns_none(self):
        reader = ModbusSensorReader(
            "plc", 502, client_factory=factory_returning(FakeClient(FakeResponse(error=True)))
        )
        assert reader.read() is None

    def test_transport_exception_returns_none_and_closes(self):
        client = FakeClient(raise_on_read=True)
        reader = ModbusSensorReader("plc", 502, client_factory=factory_returning(client))
        assert reader.read() is None
        assert client.closed

    def test_close_exception_is_swallowed(self):
        class ClientThatFailsClose(FakeClient):
            def close(self):
                raise RuntimeError("socket already gone")

        reader = ModbusSensorReader(
            "plc", 502, client_factory=factory_returning(ClientThatFailsClose())
        )
        assert reader.read() is not None


class TestLoopFallback:
    def test_loop_falls_back_to_sim_when_plc_down(self, tmp_path):
        from gateway.buffer import TelemetryBuffer
        from gateway.config import GatewayConfig
        from gateway.main import DeviceLoop

        class DeadPlc:
            def read(self):
                return None

        config = GatewayConfig(
            gateway_id="gw-x",
            broker_host="broker",
            broker_port=8883,
            telemetry_interval_s=1.0,
            profile="stable",
            buffer_path=str(tmp_path / "outbox.db"),
            firmware_version="1.0.0",
            online_s=0,
            offline_s=60,
            drain_batch=10,
        )
        loop = DeviceLoop(
            config=config,
            buffer=TelemetryBuffer(config.buffer_path),
            transport_factory=lambda **kwargs: _NoTransport(),
            clock=lambda: 0.0,
            sensor_reader=DeadPlc(),
        )
        reading = loop._read_sensors()
        assert set(reading) == {"temp_c", "vibration_mm_s", "power_w"}


class _NoTransport:
    def start(self): ...
    def stop(self): ...
    def is_connected(self): return False
    def publish(self, *args, **kwargs): return None
    def subscribe(self, *args, **kwargs): ...
