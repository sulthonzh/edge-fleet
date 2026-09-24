"""Tests for the OPC-UA simulator value model."""

from __future__ import annotations

import random

from opc_sim.main import BOUNDS, NODE_IDS, walk


def test_walk_stays_bounded():
    rng = random.Random(3)
    values = {name: (low + high) / 2 for name, (low, high) in BOUNDS.items()}
    for _ in range(300):
        values = walk(values, rng)
        for name, (low, high) in BOUNDS.items():
            assert low <= values[name] <= high


def test_walk_moves_slowly():
    rng = random.Random(4)
    before = {name: (low + high) / 2 for name, (low, high) in BOUNDS.items()}
    after = walk(before, rng)
    for name in before:
        assert abs(after[name] - before[name]) <= 0.6
