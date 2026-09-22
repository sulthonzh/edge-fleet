"""Tests for the deterministic connectivity model."""

from __future__ import annotations

import pytest

from gateway.connectivity import (
    cycle_seconds,
    is_online,
    phase_offset,
    seconds_until_flip,
)


def test_known_profiles_have_cycles():
    for profile in ("stable", "flaky", "satellite", "longhaul"):
        on, off = cycle_seconds(profile, None, None)
        assert on > 0 and off > 0, profile


def test_unknown_profile_raises():
    with pytest.raises(ValueError, match="unknown connectivity profile"):
        cycle_seconds("dialup", None, None)


def test_explicit_overrides_beat_profile_defaults():
    assert cycle_seconds("stable", 10, 10) == (10, 10)


def test_zero_online_means_always_offline():
    assert cycle_seconds("stable", 0, 60) == (0, 60)
    assert is_online("stable", "gw-x", 12345, 0, 60) is False


def test_phase_offset_is_stable_and_small():
    assert phase_offset("gw-001") == phase_offset("gw-001")
    assert 0 <= phase_offset("gw-001") < 3600


def test_phase_offset_differs_across_devices():
    offsets = {phase_offset(f"gw-{i:03d}") for i in range(20)}
    assert len(offsets) > 1


class TestCycleMath:
    # Explicit 10s online / 10s offline cycle; craft timestamps so that the
    # gateway sits exactly at the phase boundary.
    gw = "gw-001"
    off = phase_offset(gw)

    def test_inside_online_window(self):
        # now + offset mod 20 == 0 -> just came online
        now = -self.off
        assert is_online("stable", self.gw, now, 10, 10) is True

    def test_inside_offline_window(self):
        # position == 10 -> first second offline
        now = 10 - self.off
        assert is_online("stable", self.gw, now, 10, 10) is False

    def test_wraps_back_online(self):
        # position == 19 -> last second offline, next tick online
        now = 19 - self.off
        assert is_online("stable", self.gw, now, 10, 10) is False
        assert is_online("stable", self.gw, now + 1, 10, 10) is True

    def test_seconds_until_flip_from_online(self):
        now = 4 - self.off  # position 4 of 20, online for 6 more seconds
        assert seconds_until_flip("stable", self.gw, now, 10, 10) == 6.0

    def test_seconds_until_flip_from_offline(self):
        now = 14 - self.off  # position 14, offline for 6 more seconds
        assert seconds_until_flip("stable", self.gw, now, 10, 10) == 6.0


def test_stable_profile_is_almost_always_online():
    # One 60s maintenance window per 24h cycle: at 1-minute sampling we expect
    # at most one offline sample out of 1440.
    samples = [is_online("stable", "gw-009", t) for t in range(0, 86_400, 60)]
    assert samples.count(False) <= 1


def test_satellite_profile_alternates():
    states = [is_online("satellite", "gw-004", t) for t in range(0, 2400)]
    assert True in states and False in states
    # alternating: at least 2 transitions each way across the horizon
    flips = sum(1 for a, b in zip(states, states[1:]) if a != b)
    assert flips >= 4
