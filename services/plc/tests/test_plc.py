"""Tests for the PLC register map and random walk."""

from __future__ import annotations

import random

import pytest

from plc_sim.main import (
    BOUNDS,
    REGISTER_COUNT,
    decode_registers,
    encode_registers,
    initial_values,
    walk,
)


def test_initial_values_within_bounds():
    values = initial_values(random.Random(7))
    for name, (low, high) in BOUNDS.items():
        assert low <= values[name] <= high


def test_encode_roundtrips_through_decode():
    values = {"temp_c": 42.5, "vibration_mm_s": 3.14, "power_w": 355.0}
    assert len(encode_registers(values)) == REGISTER_COUNT
    assert decode_registers(encode_registers(values)) == values


def test_encode_is_uint16():
    registers = encode_registers({"temp_c": 85.0, "vibration_mm_s": 12.0, "power_w": 400.0})
    assert all(0 <= r <= 65535 for r in registers)


def test_walk_stays_bounded():
    rng = random.Random(1)
    values = initial_values(rng)
    for _ in range(500):
        values = walk(values, rng)
        for name, (low, high) in BOUNDS.items():
            assert low <= values[name] <= high


def test_walk_moves_slowly():
    rng = random.Random(2)
    before = initial_values(rng)
    after = walk(before, rng)
    assert abs(after["temp_c"] - before["temp_c"]) <= 0.8
    assert abs(after["power_w"] - before["power_w"]) <= 20.0


@pytest.mark.parametrize("name", list(BOUNDS))
def test_register_scaling_matches_field(name):
    # scaled values must survive integer truncation without losing signal
    value = BOUNDS[name][0]
    encoded = encode_registers({k: value for k in BOUNDS})
    assert decode_registers(encoded)[name] == pytest.approx(value, abs=0.05)
