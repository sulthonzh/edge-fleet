"""Tests for the MQTT wire contract: topics, envelopes, backoff, parsing."""

from __future__ import annotations

import json

import pytest

from gateway.mqtt_client import (
    backoff_delay_s,
    parse_json_payload,
    reconciled_payload,
    reconciled_topic,
    status_payload,
    status_topic,
    telemetry_payload,
    telemetry_topic,
    update_ack_payload,
    update_ack_topic,
    update_command_payload,
    update_command_topic,
)


class TestTopics:
    def test_all_topics_share_fleet_root(self):
        gw = "gw-042"
        assert telemetry_topic(gw) == "fleet/gw-042/telemetry"
        assert status_topic(gw) == "fleet/gw-042/status"
        assert reconciled_topic(gw) == "fleet/gw-042/evt/reconciled"
        assert update_command_topic(gw) == "fleet/gw-042/cmd/update"
        assert update_ack_topic(gw) == "fleet/gw-042/evt/update_ack"


class TestBackoff:
    def test_doubles_from_one_second(self):
        assert [backoff_delay_s(a) for a in range(5)] == [1.0, 2.0, 4.0, 8.0, 16.0]

    def test_caps_at_sixty_seconds(self):
        assert backoff_delay_s(10) == 60.0

    def test_negative_attempt_clamped_to_zero(self):
        assert backoff_delay_s(-3) == 1.0

    def test_base_and_cap_overridable(self):
        assert backoff_delay_s(3, base_s=0.5, cap_s=3.0) == 3.0


class TestEnvelopes:
    def test_telemetry_payload_shape(self):
        raw = telemetry_payload("gw-1", "1.0.0", "2026-09-22T00:00:00Z", 7, {"temp_c": 42.5})
        parsed = json.loads(raw)
        assert parsed == {
            "gw": "gw-1",
            "fw": "1.0.0",
            "ts": "2026-09-22T00:00:00Z",
            "seq": 7,
            "sensors": {"temp_c": 42.5},
        }

    def test_status_payload_with_and_without_reason(self):
        assert json.loads(status_payload("gw-1", "offline", "t0"))["reason"] == ""
        assert json.loads(status_payload("gw-1", "offline", "t0", reason="scheduled"))[
            "reason"
        ] == "scheduled"

    def test_reconciled_payload_allows_null_age(self):
        parsed = json.loads(reconciled_payload("gw-1", 10, 0, None, "t0"))
        assert parsed["oldest_age_s"] is None
        assert parsed["messages"] == 10
        assert parsed["remaining"] == 0

    def test_update_command_and_ack_shapes(self):
        assert json.loads(update_command_payload("2.1.0")) == {"version": "2.1.0"}
        ack = json.loads(update_ack_payload("gw-1", "1.0.0", "2.1.0", "applied"))
        assert ack["from"] == "1.0.0" and ack["to"] == "2.1.0" and ack["status"] == "applied"


class TestParseJsonPayload:
    def test_valid_object(self):
        assert parse_json_payload('{"a": 1}') == {"a": 1}

    def test_invalid_json_returns_none(self):
        assert parse_json_payload("{not json") is None

    def test_non_object_returns_none(self):
        assert parse_json_payload("[1, 2]") is None
        assert parse_json_payload('"string"') is None
        assert parse_json_payload("null") is None

    @pytest.mark.parametrize("raw", ["", "  ", "\x00binary"])
    def test_hostile_inputs_return_none(self, raw):
        assert parse_json_payload(raw) is None
