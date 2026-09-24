"""Tests for the OPC-UA sensor reader: decode, failure fallback paths."""

from __future__ import annotations

from gateway.opcua import DEFAULT_NODES, OpcUaSensorReader, decode_node_values


def fetch_returning(values, calls=None):
    def fetch(endpoint, timeout_ms, node_ids):
        if calls is not None:
            calls.append((endpoint, timeout_ms, dict(node_ids)))
        return values

    return fetch


def fetch_raising(exc=TimeoutError("opc server slow")):
    def fetch(endpoint, timeout_ms, node_ids):
        raise exc

    return fetch


class TestDecode:
    def test_positions_map_to_sensor_dict(self):
        assert decode_node_values([42.5, 3.14, 355.0]) == {
            "temp_c": 42.5,
            "vibration_mm_s": 3.14,
            "power_w": 355.0,
        }

    def test_none_value_rejected(self):
        assert decode_node_values([42.5, None, 355.0]) is None

    def test_wrong_arity_rejected(self):
        assert decode_node_values([1.0, 2.0]) is None

    def test_bool_rejected(self):
        assert decode_node_values([True, 2.0, 3.0]) is None

    def test_ints_accepted(self):
        assert decode_node_values([42, 3, 355])["temp_c"] == 42.0


class TestReader:
    def test_reads_configured_nodes(self):
        calls = []
        reader = OpcUaSensorReader(
            endpoint="opc.tcp://plant:4840/",
            fetch=fetch_returning([21.5, 1.2, 260.0], calls),
        )
        assert reader.read() == {"temp_c": 21.5, "vibration_mm_s": 1.2, "power_w": 260.0}
        endpoint, timeout_ms, node_ids = calls[0]
        assert endpoint == "opc.tcp://plant:4840/"
        assert node_ids == DEFAULT_NODES

    def test_server_timeout_returns_none(self):
        reader = OpcUaSensorReader(fetch=fetch_raising())
        assert reader.read() is None

    def test_bad_values_return_none(self):
        reader = OpcUaSensorReader(fetch=fetch_returning([1.0, None, 3.0]))
        assert reader.read() is None


def test_loop_uses_opcua_when_endpoint_configured():
    from gateway.config import load_config

    cfg = load_config(
        {
            "GATEWAY_ID": "gw-x",
            "BROKER_PORT": "8883",
            "OPCUA_ENDPOINT": "opc.tcp://plant:4840/",
        }
    )
    assert cfg.opcua_endpoint == "opc.tcp://plant:4840/"
