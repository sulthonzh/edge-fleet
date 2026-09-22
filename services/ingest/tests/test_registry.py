"""Tests for the device registry: presence states, counters, snapshots."""

from __future__ import annotations

from ingest.registry import DeviceRegistry


def get_device(registry, gw, now_ts):
    device = registry.device(gw, now_ts=now_ts)
    assert device is not None
    return device


def test_unknown_device_returns_none():
    registry = DeviceRegistry()
    assert registry.device("gw-x", now_ts=0.0) is None
    assert registry.snapshot(now_ts=0.0) == []


def test_telemetry_makes_device_online_and_counts():
    registry = DeviceRegistry(stale_after_s=30)
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=100.0)
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=101.0)
    snapshot = registry.snapshot(now_ts=110.0)
    assert len(snapshot) == 1
    device = snapshot[0]
    assert device["state"] == "online"
    assert device["fw"] == "1.0.0"
    assert device["telemetry_count"] == 2
    assert device["last_seen_ts"] == 101.0


def test_telemetry_goes_stale_without_offline_status():
    registry = DeviceRegistry(stale_after_s=30)
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=100.0)
    device = get_device(registry, "gw-1", now_ts=200.0)
    assert device["state"] == "stale"


def test_explicit_offline_status_wins_when_no_newer_telemetry():
    registry = DeviceRegistry(stale_after_s=30)
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=100.0)
    registry.on_status("gw-1", "offline", ts=110.0)
    assert get_device(registry, "gw-1", now_ts=115.0)["state"] == "offline"


def test_newer_telemetry_overrides_offline_status():
    registry = DeviceRegistry(stale_after_s=30)
    registry.on_status("gw-1", "offline", ts=110.0)
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=120.0)
    assert get_device(registry, "gw-1", now_ts=125.0)["state"] == "online"


def test_status_only_device_is_offline_before_status_arrives():
    registry = DeviceRegistry(stale_after_s=30)
    registry.on_status("gw-1", "online", ts=100.0)
    device = get_device(registry, "gw-1", now_ts=105.0)
    assert device["state"] == "offline"


def test_status_only_device_stays_online_while_fresh():
    registry = DeviceRegistry(stale_after_s=30)
    registry.on_status("gw-1", "online", ts=100.0)
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=101.0)
    assert get_device(registry, "gw-1", now_ts=110.0)["state"] == "online"


def test_stale_telemetry_ignored_for_last_seen():
    registry = DeviceRegistry(stale_after_s=30)
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=100.0)
    registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=50.0)
    assert get_device(registry, "gw-1", now_ts=115.0)["last_seen_ts"] == 100.0


def test_reconciliation_recorded_and_updates_last_seen():
    registry = DeviceRegistry(stale_after_s=30)
    registry.on_reconciled("gw-1", messages=87, remaining=0, oldest_age_s=1234.0, ts=200.0)
    device = get_device(registry, "gw-1", now_ts=205.0)
    assert device["state"] == "online"
    assert device["reconciliation_count"] == 1
    assert device["last_reconciliation"] == {
        "messages": 87, "remaining": 0, "oldest_age_s": 1234.0, "ts": 200.0,
    }


def test_snapshot_sorted_by_gateway_id():
    registry = DeviceRegistry()
    for gw in ("gw-3", "gw-1", "gw-2"):
        registry.on_telemetry(gw, "1.0.0", seq=1, ts=10.0)
    assert [d["gw"] for d in registry.snapshot(now_ts=15.0)] == ["gw-1", "gw-2", "gw-3"]


class TestSeqTracking:
    def test_first_seq_sets_baseline_without_gap(self):
        registry = DeviceRegistry()
        registry.on_telemetry("gw-1", "1.0.0", seq=5, ts=10.0)
        device = get_device(registry, "gw-1", now_ts=15.0)
        assert device["last_seq"] == 5
        assert device["gap_count"] == 0
        assert device["dup_count"] == 0

    def test_sequence_jump_counts_missing_messages(self):
        registry = DeviceRegistry()
        registry.on_telemetry("gw-1", "1.0.0", seq=1, ts=10.0)
        registry.on_telemetry("gw-1", "1.0.0", seq=4, ts=11.0)
        device = get_device(registry, "gw-1", now_ts=15.0)
        assert device["last_seq"] == 4
        assert device["gap_count"] == 2
        assert device["dup_count"] == 0

    def test_resent_seq_counts_as_duplicate_not_gap(self):
        registry = DeviceRegistry()
        registry.on_telemetry("gw-1", "1.0.0", seq=3, ts=10.0)
        registry.on_telemetry("gw-1", "1.0.0", seq=3, ts=12.0)
        device = get_device(registry, "gw-1", now_ts=15.0)
        assert device["last_seq"] == 3
        assert device["gap_count"] == 0
        assert device["dup_count"] == 1

    def test_out_of_order_stale_delivery_counts_as_duplicate(self):
        registry = DeviceRegistry()
        registry.on_telemetry("gw-1", "1.0.0", seq=5, ts=10.0)
        registry.on_telemetry("gw-1", "1.0.0", seq=4, ts=11.0)
        device = get_device(registry, "gw-1", now_ts=15.0)
        assert device["last_seq"] == 5
        assert device["dup_count"] == 1
