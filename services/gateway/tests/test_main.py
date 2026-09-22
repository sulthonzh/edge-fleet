"""Tests for the gateway device loop: buffering, bounded drain, reconciliation,
update commands, persistence, and the run loop."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any

import pytest

from gateway.buffer import TelemetryBuffer
from gateway.config import GatewayConfig
from gateway.connectivity import phase_offset
from gateway.main import DeviceLoop, iso_utc
from gateway.mqtt_client import reconciled_topic, status_topic, telemetry_topic

GW = "gw-test"


class FakeTransport:
    def __init__(self, on_connect=None, on_publish=None, publish_ok=True):
        self.connected = False
        self.on_connect = on_connect
        self.on_publish = on_publish
        self.publish_ok = publish_ok
        self.published: list[tuple[str, str, bool, int]] = []
        self.subscriptions: dict[str, Callable[[str, str], None]] = {}
        self._next_mid = 0
        self._unacked: list[int] = []

    def start(self):
        self.connected = True
        if self.on_connect is not None:
            self.on_connect()

    def stop(self):
        self.connected = False

    def is_connected(self):
        return self.connected

    def publish(self, topic, payload, qos=1, retain=False):
        if not self.publish_ok:
            return None
        self._next_mid += 1
        mid = self._next_mid
        self.published.append((topic, payload, retain, mid))
        self._unacked.append(mid)
        return mid

    def subscribe(self, topic, callback):
        self.subscriptions[topic] = callback

    def deliver(self, topic, payload):
        self.subscriptions[topic](topic, payload)

    def published_on(self, topic):
        return [payload for (t, payload, _, _) in self.published if t == topic]

    def mids_on(self, topic):
        return [mid for (t, _, _, mid) in self.published if t == topic]

    def payloads_of(self, payload):
        return [p for (_, p, _, _) in self.published if p == payload]

    @property
    def unacked_mids(self):
        return list(self._unacked)

    def ack(self, mid):
        """Simulate the broker's PUBACK for one message."""
        self._unacked.remove(mid)
        if self.on_publish is not None:
            self.on_publish(mid)

    def ack_all(self):
        while self._unacked:
            self.ack(self._unacked[0])


class FakeClock:
    def __init__(self, start=0.0):
        self.t = start

    def __call__(self):
        return self.t


def make_config(tmp_path, **overrides: Any) -> GatewayConfig:
    from pathlib import Path

    Path(tmp_path).mkdir(parents=True, exist_ok=True)
    defaults: dict[str, Any] = dict(
        gateway_id=GW,
        broker_host="broker",
        broker_port=1883,
        telemetry_interval_s=0.001,
        profile="stable",
        buffer_path=str(tmp_path / "outbox.db"),
        firmware_version="1.0.0",
        online_s=0,
        offline_s=0,
        drain_batch=50,
    )
    defaults.update(overrides)
    return GatewayConfig(**defaults)


def make_loop(config, clock, publish_ok=True):
    holder = {}

    def factory(on_connect=None, on_publish=None):
        holder["transport"] = FakeTransport(
            on_connect=on_connect, on_publish=on_publish, publish_ok=publish_ok
        )
        return holder["transport"]

    buffer = TelemetryBuffer(config.buffer_path)
    loop = DeviceLoop(config=config, buffer=buffer, transport_factory=factory, clock=clock)
    return loop, buffer, holder


class TestOfflineBehaviour:
    def test_offline_tick_buffers_telemetry(self, tmp_path):
        config = make_config(tmp_path, online_s=0, offline_s=60)
        loop, buffer, holder = make_loop(config, FakeClock(100.0))
        report = loop.tick()
        assert report.online is False
        assert report.buffered == 1
        assert report.published_live == 0
        assert report.transition is None
        assert holder.get("transport") is None
        assert buffer.pending_count() == 1

    def test_offline_transition_publishes_scheduled_status(self, tmp_path):
        off = phase_offset(GW)
        config = make_config(tmp_path, online_s=10, offline_s=10)
        clock = FakeClock(5.0 - off)
        loop, buffer, holder = make_loop(config, clock)
        online_report = loop.tick()
        assert online_report.transition == "online"
        transport = holder["transport"]

        clock.t = 10 - off
        offline_report = loop.tick()
        assert offline_report.transition == "offline"
        assert transport.connected is False
        statuses = transport.published_on(status_topic(GW))
        assert json.loads(statuses[-1])["state"] == "offline"
        assert json.loads(statuses[-1])["reason"] == "scheduled"

    def test_live_publish_failure_falls_back_to_buffer(self, tmp_path):
        config = make_config(tmp_path, online_s=60, offline_s=0)
        loop, buffer, _ = make_loop(config, FakeClock(5.0), publish_ok=False)
        report = loop.tick()
        assert report.buffered == 1
        assert report.published_live == 0


class TestOnlineBehaviour:
    def test_online_tick_publishes_live_and_presence(self, tmp_path):
        config = make_config(tmp_path, online_s=60, offline_s=0)
        loop, buffer, holder = make_loop(config, FakeClock(5.0))
        report = loop.tick()
        assert report.transition == "online"
        assert report.published_live == 1
        assert report.drained == 0
        assert buffer.pending_count() == 0
        transport = holder["transport"]
        statuses = transport.published_on(status_topic(GW))
        assert json.loads(statuses[-1])["state"] == "online"
        telemetry = json.loads(transport.published_on(telemetry_topic(GW))[-1])
        assert telemetry["gw"] == GW
        assert telemetry["fw"] == "1.0.0"
        assert set(telemetry["sensors"]) == {"temp_c", "vibration_mm_s", "power_w"}

    def test_sensor_stream_is_deterministic_per_gateway(self, tmp_path):
        clock = FakeClock(0.0)
        config_a = make_config(tmp_path / "a", online_s=60, offline_s=0)
        loop_a, _, holder_a = make_loop(config_a, clock)
        loop_a.tick()
        config_b = make_config(tmp_path / "b", online_s=60, offline_s=0)
        loop_b, _, holder_b = make_loop(config_b, clock)
        loop_b.tick()
        sensors_a = json.loads(holder_a["transport"].published_on(telemetry_topic(GW))[-1])[
            "sensors"
        ]
        sensors_b = json.loads(holder_b["transport"].published_on(telemetry_topic(GW))[-1])[
            "sensors"
        ]
        assert sensors_a == sensors_b


class TestDrainAndReconciliation:
    def _buffer_while_offline(self, loop, clock, times):
        for t in times:
            clock.t = t
            report = loop.tick()
            assert report.buffered == 1

    def test_reconnect_drains_backlog_fifo_with_reconciliation(self, tmp_path):
        off = phase_offset(GW)
        config = make_config(tmp_path, online_s=10, offline_s=10)
        clock = FakeClock(0.0)
        loop, buffer, holder = make_loop(config, clock)

        self._buffer_while_offline(loop, clock, [10 - off, 11 - off])
        assert buffer.pending_count() == 2
        buffered_payloads = [
            json.loads(r.payload) for r in buffer.next_batch(10)
        ]

        clock.t = 25 - off
        report = loop.tick()
        assert report.transition == "online"
        assert report.drained == 2
        assert report.remaining == 0
        transport = holder["transport"]
        transport.ack_all()
        assert buffer.pending_count() == 0
        published = [
            json.loads(p) for p in transport.published_on(telemetry_topic(GW))
        ]
        drained_backlog = published[-2:]
        assert drained_backlog[0]["seq"] == buffered_payloads[0]["seq"]
        assert drained_backlog[1]["seq"] == buffered_payloads[1]["seq"]

        events = [json.loads(p) for p in transport.published_on(reconciled_topic(GW))]
        assert events[-1]["messages"] == 2
        assert events[-1]["remaining"] == 0
        assert events[-1]["oldest_age_s"] == pytest.approx(25 - off - (10 - off))

    def test_drain_is_bounded_by_batch_size(self, tmp_path):
        off = phase_offset(GW)
        config = make_config(tmp_path, online_s=10, offline_s=10, drain_batch=2)
        clock = FakeClock(0.0)
        loop, buffer, holder = make_loop(config, clock)

        offline_times = [10 - off + i for i in range(5)]
        self._buffer_while_offline(loop, clock, offline_times)
        assert buffer.pending_count() == 5

        clock.t = 25 - off
        first = loop.tick()
        assert first.drained == 2
        assert first.remaining == 3
        holder["transport"].ack_all()
        assert buffer.pending_count() == 3

        clock.t = 26 - off
        second = loop.tick()
        assert second.drained == 2
        assert second.remaining == 1
        holder["transport"].ack_all()

        clock.t = 27 - off
        third = loop.tick()
        assert third.drained == 1
        assert third.remaining == 0
        holder["transport"].ack_all()
        assert buffer.pending_count() == 0


class TestPubackConfirmedDrain:
    """QoS 1 at-least-once: outbox rows survive until the broker PUBACKs."""

    def _loop_with_backlog(self, tmp_path, count):
        off = phase_offset(GW)
        config = make_config(tmp_path, online_s=10, offline_s=10)
        clock = FakeClock(0.0)
        loop, buffer, holder = make_loop(config, clock)
        for i in range(count):
            clock.t = 10 - off + i
            loop.tick()
        assert buffer.pending_count() == count
        return loop, buffer, holder, clock, off

    def test_rows_survive_until_acked(self, tmp_path):
        loop, buffer, holder, clock, off = self._loop_with_backlog(tmp_path, 2)
        clock.t = 25 - off
        report = loop.tick()
        assert report.drained == 2
        transport = holder["transport"]
        assert len(transport.unacked_mids) >= 2
        assert buffer.pending_count() == 2
        transport.ack_all()
        assert buffer.pending_count() == 0

    def test_partial_ack_deletes_only_acked_rows(self, tmp_path):
        loop, buffer, holder, clock, off = self._loop_with_backlog(tmp_path, 2)
        clock.t = 25 - off
        loop.tick()
        transport = holder["transport"]
        # wire order on connect: retained status, live telemetry, then the two
        # buffered records — the drained backlog is the last two telemetry mids
        buffered_mids = transport.mids_on(telemetry_topic(GW))[-2:]
        transport.ack(buffered_mids[0])
        assert buffer.pending_count() == 1
        transport.ack_all()
        assert buffer.pending_count() == 0

    def test_unacked_rows_resent_after_offline_cycle(self, tmp_path):
        loop, buffer, holder, clock, off = self._loop_with_backlog(tmp_path, 1)
        clock.t = 25 - off
        loop.tick()
        first_transport = holder["transport"]
        stale_payload = first_transport.published_on(telemetry_topic(GW))[-1]
        assert len(first_transport.payloads_of(stale_payload)) == 1

        clock.t = 30 - off
        loop.tick()
        clock.t = 45 - off
        report = loop.tick()
        # the offline tick buffered its own live message too, so the drain
        # carries the stale record plus the newer one
        assert report.drained == 2
        second_transport = holder["transport"]
        assert second_transport is not first_transport
        assert len(second_transport.payloads_of(stale_payload)) == 1

    def test_inflight_rows_not_resent_while_awaiting_ack(self, tmp_path):
        loop, buffer, holder, clock, off = self._loop_with_backlog(tmp_path, 1)
        clock.t = 25 - off
        loop.tick()
        transport = holder["transport"]
        stale_payload = transport.published_on(telemetry_topic(GW))[0]
        clock.t = 26 - off
        report = loop.tick()
        assert report.drained == 0
        assert len(transport.payloads_of(stale_payload)) == 1


class TestPersistence:
    def test_seq_survives_loop_restart(self, tmp_path):
        config = make_config(tmp_path, online_s=0, offline_s=60)
        clock = FakeClock(0.0)
        loop_one, buffer_one, _ = make_loop(config, clock)
        loop_one.tick()
        loop_one.tick()
        buffer_one.close()

        loop_two, buffer_two, _ = make_loop(config, clock)
        report = loop_two.tick()
        buffered = json.loads(buffer_two.next_batch(10)[-1].payload)
        assert buffered["seq"] == 3

    def test_firmware_survives_loop_restart(self, tmp_path):
        config = make_config(tmp_path, online_s=60, offline_s=0)
        clock = FakeClock(0.0)
        loop_one, buffer_one, _ = make_loop(config, clock)
        loop_one.tick()
        loop_one.apply_update("2.1.0")
        buffer_one.close()

        loop_two, _, _ = make_loop(config, clock)
        assert loop_two.firmware_version == "2.1.0"


class TestUpdateCommands:
    def _connected_loop(self, tmp_path):
        config = make_config(tmp_path, online_s=60, offline_s=0)
        loop, _, holder = make_loop(config, FakeClock(0.0))
        loop.tick()
        return loop, holder["transport"]

    def test_update_command_applies_and_acks(self, tmp_path):
        loop, transport = self._connected_loop(tmp_path)
        transport.deliver(f"fleet/{GW}/cmd/update", json.dumps({"version": "9.9.9"}))
        assert loop.firmware_version == "9.9.9"
        acks = [json.loads(p) for p in transport.published_on(f"fleet/{GW}/evt/update_ack")]
        assert acks[-1] == {
            "gw": GW, "from": "1.0.0", "to": "9.9.9", "status": "applied",
        }

    def test_update_command_same_version_is_noop(self, tmp_path):
        loop, transport = self._connected_loop(tmp_path)
        transport.deliver(f"fleet/{GW}/cmd/update", json.dumps({"version": "1.0.0"}))
        acks = [json.loads(p) for p in transport.published_on(f"fleet/{GW}/evt/update_ack")]
        assert acks[-1]["status"] == "noop"

    def test_malformed_command_ignored(self, tmp_path):
        loop, transport = self._connected_loop(tmp_path)
        before = len(transport.published)
        transport.deliver(f"fleet/{GW}/cmd/update", "{not json")
        transport.deliver(f"fleet/{GW}/cmd/update", json.dumps({"version": 42}))
        assert len(transport.published) == before
        assert loop.firmware_version == "1.0.0"

    def test_foreign_topic_ignored(self, tmp_path):
        loop, transport = self._connected_loop(tmp_path)
        before = len(transport.published)
        loop._on_update_command("fleet/other-gw/cmd/update", json.dumps({"version": "9.9.9"}))
        assert len(transport.published) == before
        assert loop.firmware_version == "1.0.0"

    def test_apply_failure_publishes_error_ack(self, tmp_path, monkeypatch):
        loop, transport = self._connected_loop(tmp_path)

        def broken_apply(target_version):
            raise RuntimeError("sqlite exploded")

        monkeypatch.setattr(loop, "apply_update", broken_apply)
        transport.deliver(f"fleet/{GW}/cmd/update", json.dumps({"version": "9.9.9"}))
        acks = [json.loads(p) for p in transport.published_on(f"fleet/{GW}/evt/update_ack")]
        assert acks[-1]["status"] == "error"
        assert acks[-1]["to"] == "9.9.9"

    def test_new_telemetry_carries_new_firmware(self, tmp_path):
        loop, transport = self._connected_loop(tmp_path)
        transport.deliver(f"fleet/{GW}/cmd/update", json.dumps({"version": "2.1.0"}))
        loop.tick()
        latest = json.loads(transport.published_on(telemetry_topic(GW))[-1])
        assert latest["fw"] == "2.1.0"


class TestRunLoop:
    def test_run_forever_stops_on_event(self, tmp_path):
        config = make_config(tmp_path, online_s=0, offline_s=60)
        clock = FakeClock(0.0)
        loop, buffer, _ = make_loop(config, clock)
        stop = threading.Event()
        thread = threading.Thread(target=loop.run_forever, kwargs={"stop_event": stop}, daemon=True)
        thread.start()
        assert thread.is_alive()
        stop.set()
        thread.join(timeout=2.0)
        assert not thread.is_alive()

    def test_heartbeat_file_touched_each_tick(self, tmp_path):
        heartbeat = tmp_path / "heartbeat"
        config = make_config(tmp_path, online_s=0, offline_s=60)
        buffer = TelemetryBuffer(config.buffer_path)
        loop = DeviceLoop(
            config=config,
            buffer=buffer,
            transport_factory=lambda on_connect=None: FakeTransport(on_connect),
            clock=FakeClock(0.0),
            heartbeat_path=str(heartbeat),
        )
        loop.tick()
        assert heartbeat.exists()


def test_iso_utc_format():
    assert iso_utc(0.0) == "1970-01-01T00:00:00.000Z"
