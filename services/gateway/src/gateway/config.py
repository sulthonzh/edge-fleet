"""Gateway configuration, loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass

VALID_PROFILES = frozenset({"stable", "flaky", "satellite", "longhaul"})


class ConfigError(ValueError):
    """Raised when gateway configuration is invalid."""


@dataclass(frozen=True)
class GatewayConfig:
    gateway_id: str
    broker_host: str
    broker_port: int
    telemetry_interval_s: float
    profile: str
    buffer_path: str
    firmware_version: str
    online_s: int
    offline_s: int
    drain_batch: int
    use_tls: bool = False
    ca_path: str = ""
    cert_path: str = ""
    key_path: str = ""
    modbus_host: str = ""
    modbus_port: int = 502
    manifest_pubkey_path: str = ""
    opcua_endpoint: str = ""


_TRUTHY = {"1", "true", "yes"}
_FALSY = {"0", "false", "no"}


def _flag(env: dict[str, str], key: str, default: bool) -> bool:
    raw = env.get(key, "").strip().lower()
    if raw == "":
        return default
    if raw in _TRUTHY:
        return True
    if raw in _FALSY:
        return False
    raise ConfigError(f"{key} must be one of {sorted(_TRUTHY | _FALSY)}, got {raw!r}")


def _require_str(env: dict[str, str], key: str, default: str | None = None) -> str:
    value = env.get(key)
    if value is None or value == "":
        if default is None:
            raise ConfigError(f"{key} is required")
        return default
    return value


def _require_int(env: dict[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from exc


def _require_float(env: dict[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from exc


def load_config(env: dict[str, str] | None = None) -> GatewayConfig:
    env = dict(os.environ) if env is None else env

    gateway_id = _require_str(env, "GATEWAY_ID")
    if not gateway_id.replace("-", "").replace("_", "").isalnum():
        raise ConfigError("GATEWAY_ID must be alphanumeric with -/_ separators")

    profile = _require_str(env, "CONNECTIVITY_PROFILE", "stable")
    if profile not in VALID_PROFILES:
        raise ConfigError(
            f"CONNECTIVITY_PROFILE must be one of {sorted(VALID_PROFILES)}, got {profile!r}"
        )

    broker_port = _require_int(env, "BROKER_PORT", 1883)
    if not 1 <= broker_port <= 65535:
        raise ConfigError(f"BROKER_PORT must be 1-65535, got {broker_port}")

    telemetry_interval_s = _require_float(env, "TELEMETRY_INTERVAL_S", 2.0)
    if telemetry_interval_s <= 0:
        raise ConfigError(f"TELEMETRY_INTERVAL_S must be positive, got {telemetry_interval_s}")

    online_s = _require_int(env, "PROFILE_ONLINE_S", 0)
    offline_s = _require_int(env, "PROFILE_OFFLINE_S", 0)
    if online_s < 0 or offline_s < 0:
        raise ConfigError("PROFILE_ONLINE_S/PROFILE_OFFLINE_S must be >= 0")
    if (online_s > 0) != (offline_s > 0):
        raise ConfigError("PROFILE_ONLINE_S and PROFILE_OFFLINE_S must be set together")

    drain_batch = _require_int(env, "DRAIN_BATCH", 50)
    if drain_batch < 1:
        raise ConfigError(f"DRAIN_BATCH must be >= 1, got {drain_batch}")

    use_tls = _flag(env, "MQTT_TLS", False)
    ca_path = cert_path = key_path = ""
    if use_tls:
        ca_path = _require_str(env, "MQTT_CA")
        cert_path = _require_str(env, "MQTT_CERT")
        key_path = _require_str(env, "MQTT_KEY")
        for label, path in (("MQTT_CA", ca_path), ("MQTT_CERT", cert_path), ("MQTT_KEY", key_path)):
            if not os.path.isfile(path):
                raise ConfigError(f"{label} file not found: {path}")

    return GatewayConfig(
        gateway_id=gateway_id,
        broker_host=_require_str(env, "BROKER_HOST", "localhost"),
        broker_port=broker_port,
        telemetry_interval_s=telemetry_interval_s,
        profile=profile,
        buffer_path=_require_str(env, "BUFFER_PATH", "/tmp/gateway-buffer.db"),
        firmware_version=_require_str(env, "FIRMWARE_VERSION", "1.0.0"),
        online_s=online_s,
        offline_s=offline_s,
        drain_batch=drain_batch,
        use_tls=use_tls,
        ca_path=ca_path,
        cert_path=cert_path,
        key_path=key_path,
        modbus_host=_require_str(env, "MODBUS_HOST", ""),
        modbus_port=_require_int(env, "MODBUS_PORT", 502),
        manifest_pubkey_path=_require_str(env, "MANIFEST_PUBKEY", ""),
        opcua_endpoint=_require_str(env, "OPCUA_ENDPOINT", ""),
    )
