"""Tests for topic routing, payload validation, and handler dispatch."""

from __future__ import annotations

import json

import pytest

from ingest.handler import IngestHandler, parse_message, route_topic, validate_telemetry
from ingest.registry import DeviceRegistry


def get_device(registry, gw, now_ts):
    device = registry.device(gw, now_ts=now_ts)
    assert device is not None
    return device


def valid_telemetry(**overrides):
    payload = {
        "gw": "gw-1",
        "fw": "1.0.0",
        "ts": "2026-09-22T00:00:00Z",
        "seq": 1,
        "sensors": {"temp_c": 42.5},
    }
    payload.update(overrides)
    return payload


class TestRouteTopic:
    @pytest.mark.parametrize(
        "topic,gw,kind",
        [
            ("fleet/gw-1/telemetry", "gw-1", "telemetry"),
            ("fleet/gw-1/status", "gw-1", "status"),
            ("fleet/gw-1/evt/reconciled", "gw-1", "reconciled"),
            ("fleet/gw-1/evt/update_ack", "gw-1", "update_ack"),
            ("fleet/site-a/gw-1/telemetry", "site-a", None),  # gw segment is [^/]+... see below
        ],
    )
    def test_routing(self, topic, gw, kind):
        routed = route_topic(topic)
        if kind is None:
            assert routed is None
        else:
            assert routed is not None
            assert (routed.gateway_id, routed.kind) == (gw, kind)

    @pytest.mark.parametrize(
        "topic",
        [
            "fleet/gw-1",
            "fleet/gw-1/other",
            "fleet/gw-1/evt/unknown",
            "other/gw-1/telemetry",
            "fleet//telemetry",
            "fleet/gw-1/telemetry/extra",
        ],
    )
    def test_unroutable_topics(self, topic):
        assert route_topic(topic) is None


class TestValidateTelemetry:
    def test_valid_payload_has_no_errors(self):
        assert validate_telemetry(valid_telemetry()) == []

    @pytest.mark.parametrize(
        "overrides,expected_error",
        [
            ({"gw": ""}, "gw must be a non-empty string"),
            ({"gw": 5}, "gw must be a non-empty string"),
            ({"fw": None}, "fw must be a string"),
            ({"ts": 123}, "ts must be an ISO string"),
            ({"seq": "1"}, "seq must be an integer"),
            ({"seq": True}, "seq must be an integer"),
            ({"sensors": {}}, "sensors must be a non-empty object"),
            ({"sensors": "hot"}, "sensors must be a non-empty object"),
            ({"sensors": {"temp": "hot"}}, "sensor values must be numeric"),
        ],
    )
    def test_invalid_payloads(self, overrides, expected_error):
        errors = validate_telemetry(valid_telemetry(**overrides))
        assert expected_error in errors


def test_parse_message_rejects_garbage():
    assert parse_message("{nope") is None
    assert parse_message("[1]") is None
    assert parse_message('{"ok": true}') == {"ok": True}


class TestIngestHandler:
    def make_handler(self):
        registry = DeviceRegistry()
        handler = IngestHandler(registry, clock=lambda: 1000.0)
        return handler, registry

    def test_telemetry_updates_registry(self):
        handler, registry = self.make_handler()
        handler.on_message("fleet/gw-1/telemetry", json.dumps(valid_telemetry()))
        device = get_device(registry, "gw-1", now_ts=1005.0)
        assert device["telemetry_count"] == 1
        assert device["fw"] == "1.0.0"

    def test_status_updates_registry(self):
        handler, registry = self.make_handler()
        handler.on_message(
            "fleet/gw-1/status", json.dumps({"gw": "gw-1", "state": "offline", "ts": "x"})
        )
        assert get_device(registry, "gw-1", now_ts=1005.0)["state"] == "offline"

    def test_reconciled_updates_registry(self):
        handler, registry = self.make_handler()
        handler.on_message(
            "fleet/gw-1/evt/reconciled",
            json.dumps({"gw": "gw-1", "messages": 12, "remaining": 3, "oldest_age_s": 99.0}),
        )
        device = get_device(registry, "gw-1", now_ts=1005.0)
        assert device["reconciliation_count"] == 1
        assert device["last_reconciliation"]["messages"] == 12

    def test_malformed_json_dropped_not_crashed(self):
        handler, registry = self.make_handler()
        handler.on_message("fleet/gw-1/telemetry", "{garbage")
        assert registry.snapshot(now_ts=1005.0) == []
        assert handler.stats == {"processed": 0, "dropped": 1}

    def test_invalid_telemetry_dropped(self):
        handler, _ = self.make_handler()
        handler.on_message("fleet/gw-1/telemetry", json.dumps(valid_telemetry(seq="one")))
        assert handler.stats["dropped"] == 1

    def test_unroutable_topic_dropped(self):
        handler, _ = self.make_handler()
        handler.on_message("junk/topic", "{}")
        assert handler.stats["dropped"] == 1

    def test_unknown_status_state_dropped(self):
        handler, _ = self.make_handler()
        handler.on_message("fleet/gw-1/status", json.dumps({"state": "sleeping"}))
        assert handler.stats["dropped"] == 1

    def test_stats_counts_processed(self):
        handler, _ = self.make_handler()
        handler.on_message("fleet/gw-1/telemetry", json.dumps(valid_telemetry()))
        handler.on_message(
            "fleet/gw-1/status", json.dumps({"gw": "gw-1", "state": "online", "ts": "x"})
        )
        assert handler.stats == {"processed": 2, "dropped": 0}


def test_seq_tracking_wired_through_handler():
    registry = DeviceRegistry()
    handler = IngestHandler(registry, clock=lambda: 1000.0)
    for seq in (1, 2, 5):
        handler.on_message("fleet/gw-9/telemetry", json.dumps(valid_telemetry(seq=seq)))
    device = registry.device("gw-9", now_ts=1005.0)
    assert device["last_seq"] == 5
    assert device["gap_count"] == 2
