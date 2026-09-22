"""Deterministic connectivity model for intermittent-network simulation.

Each gateway hashes to a stable phase offset so that a fleet is not
synchronized: devices drop offline at different times even when they share a
connectivity profile. Window arithmetic is time-based and deterministic, which
makes offline/reconnect behaviour reproducible in tests and demos.
"""

from __future__ import annotations

import zlib

# profile -> (online_seconds, offline_seconds)
DEFAULT_CYCLES: dict[str, tuple[int, int]] = {
    "stable": (86_400, 60),   # brief daily maintenance window
    "flaky": (180, 20),       # factory floor: short dropouts
    "satellite": (30, 90),    # store-and-forward batch window
    "longhaul": (20, 160),    # remote site: long offline gaps
}


def phase_offset(gateway_id: str) -> int:
    """Stable per-device offset (seconds) into the connectivity cycle."""
    return zlib.crc32(gateway_id.encode("utf-8")) % 3_600


def cycle_seconds(profile: str, online_s: int | None, offline_s: int | None) -> tuple[int, int]:
    """Resolve (online, offline) seconds: explicit overrides win over profile defaults."""
    if online_s is not None and offline_s is not None:
        if online_s <= 0:
            return 0, max(offline_s, 1)
        return online_s, offline_s
    try:
        return DEFAULT_CYCLES[profile]
    except KeyError as exc:
        raise ValueError(f"unknown connectivity profile: {profile!r}") from exc


def is_online(
    profile: str,
    gateway_id: str,
    now_s: float,
    online_s: int | None = None,
    offline_s: int | None = None,
) -> bool:
    """Return True when the gateway has connectivity at time ``now_s``."""
    on, off = cycle_seconds(profile, online_s, offline_s)
    cycle = on + off
    position = (int(now_s) + phase_offset(gateway_id)) % cycle
    return position < on


def seconds_until_flip(
    profile: str,
    gateway_id: str,
    now_s: float,
    online_s: int | None = None,
    offline_s: int | None = None,
) -> float:
    """Seconds until the gateway's connectivity state changes (useful for logging/tests)."""
    on, off = cycle_seconds(profile, online_s, offline_s)
    cycle = on + off
    position = (int(now_s) + phase_offset(gateway_id)) % cycle
    boundary = on if position < on else cycle
    return float(boundary - position)
