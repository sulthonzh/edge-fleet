"""Tests for gateway configuration loading."""

from __future__ import annotations

import pytest

from gateway.config import ConfigError, GatewayConfig, load_config

BASE_ENV = {
    "GATEWAY_ID": "gw-001",
    "BROKER_HOST": "broker",
    "BROKER_PORT": "1883",
}


def test_defaults_applied():
    cfg = load_config(BASE_ENV)
    assert cfg == GatewayConfig(
        gateway_id="gw-001",
        broker_host="broker",
        broker_port=1883,
        telemetry_interval_s=2.0,
        profile="stable",
        buffer_path="/tmp/gateway-buffer.db",
        firmware_version="1.0.0",
        online_s=0,
        offline_s=0,
        drain_batch=50,
    )


def test_env_overrides():
    env = {
        **BASE_ENV,
        "CONNECTIVITY_PROFILE": "satellite",
        "TELEMETRY_INTERVAL_S": "5",
        "BUFFER_PATH": "/data/buffer.db",
        "FIRMWARE_VERSION": "2.1.0",
        "PROFILE_ONLINE_S": "12",
        "PROFILE_OFFLINE_S": "36",
        "DRAIN_BATCH": "10",
    }
    cfg = load_config(env)
    assert cfg.profile == "satellite"
    assert cfg.telemetry_interval_s == 5.0
    assert cfg.buffer_path == "/data/buffer.db"
    assert cfg.firmware_version == "2.1.0"
    assert (cfg.online_s, cfg.offline_s) == (12, 36)
    assert cfg.drain_batch == 10


def test_gateway_id_required():
    with pytest.raises(ConfigError, match="GATEWAY_ID is required"):
        load_config({})


@pytest.mark.parametrize("bad_id", ["", "gw 001", "gw/001", "gw.001"])
def test_invalid_gateway_id_rejected(bad_id):
    with pytest.raises(ConfigError, match="GATEWAY_ID"):
        load_config({**BASE_ENV, "GATEWAY_ID": bad_id})


@pytest.mark.parametrize("bad_profile", ["dialup", "STABLE"])
def test_invalid_profile_rejected(bad_profile):
    with pytest.raises(ConfigError, match="CONNECTIVITY_PROFILE"):
        load_config({**BASE_ENV, "CONNECTIVITY_PROFILE": bad_profile})


def test_empty_profile_falls_back_to_default():
    assert load_config({**BASE_ENV, "CONNECTIVITY_PROFILE": ""}).profile == "stable"


def test_invalid_port_rejected():
    with pytest.raises(ConfigError, match="BROKER_PORT"):
        load_config({**BASE_ENV, "BROKER_PORT": "70000"})


def test_non_numeric_port_rejected():
    with pytest.raises(ConfigError, match="BROKER_PORT"):
        load_config({**BASE_ENV, "BROKER_PORT": "http"})


def test_negative_interval_rejected():
    with pytest.raises(ConfigError, match="TELEMETRY_INTERVAL_S"):
        load_config({**BASE_ENV, "TELEMETRY_INTERVAL_S": "-1"})


def test_half_set_cycle_overrides_rejected():
    with pytest.raises(ConfigError, match="together"):
        load_config({**BASE_ENV, "PROFILE_ONLINE_S": "10"})


def test_drain_batch_must_be_positive():
    with pytest.raises(ConfigError, match="DRAIN_BATCH"):
        load_config({**BASE_ENV, "DRAIN_BATCH": "0"})


class TestTlsConfig:
    def test_tls_disabled_by_default(self):
        cfg = load_config(BASE_ENV)
        assert cfg.use_tls is False
        assert cfg.ca_path == cfg.cert_path == cfg.key_path == ""

    @pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes"])
    def test_tls_enabled_with_existing_files(self, tmp_path, value):
        ca = tmp_path / "ca.crt"
        cert = tmp_path / "device.crt"
        key = tmp_path / "device.key"
        for path in (ca, cert, key):
            path.write_text("x")
        cfg = load_config(
            {
                **BASE_ENV,
                "MQTT_TLS": value,
                "MQTT_CA": str(ca),
                "MQTT_CERT": str(cert),
                "MQTT_KEY": str(key),
            }
        )
        assert cfg.use_tls is True
        assert cfg.cert_path == str(cert)

    @pytest.mark.parametrize("value", ["0", "false", "no"])
    def test_tls_explicitly_disabled(self, value):
        assert load_config({**BASE_ENV, "MQTT_TLS": value}).use_tls is False

    def test_tls_missing_paths_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="MQTT_CA is required"):
            load_config({**BASE_ENV, "MQTT_TLS": "true"})

    def test_tls_nonexistent_files_rejected(self, tmp_path):
        with pytest.raises(ConfigError, match="file not found"):
            load_config(
                {
                    **BASE_ENV,
                    "MQTT_TLS": "true",
                    "MQTT_CA": str(tmp_path / "missing-ca.crt"),
                    "MQTT_CERT": str(tmp_path / "missing.crt"),
                    "MQTT_KEY": str(tmp_path / "missing.key"),
                }
            )

    def test_tls_garbage_value_rejected(self):
        with pytest.raises(ConfigError, match="MQTT_TLS"):
            load_config({**BASE_ENV, "MQTT_TLS": "maybe"})
