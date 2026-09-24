"""Tests for the staged rollout orchestrator: wave math, ack tracking,
health-gate verdicts, and end-to-end rollout driving with fake transports."""

from __future__ import annotations

import json

import pytest

from rollout import (
    AckTracker,
    RolloutPlan,
    build_plan_json,
    build_report,
    compute_waves,
    evaluate_wave,
    parse_wave_fractions,
    run_rollout,
)


class TestComputeWaves:
    def test_empty_fleet_yields_no_waves(self):
        assert compute_waves([]) == ()

    def test_canary_has_at_least_one_device(self):
        waves = compute_waves([f"gw-{i}" for i in range(10)])
        assert len(waves[0]) >= 1

    def test_hundred_devices_partition(self):
        devices = [f"gw-{i:03d}" for i in range(100)]
        waves = compute_waves(devices)
        assert [len(wave) for wave in waves] == [5, 20, 75]

    def test_five_devices_partition(self):
        devices = [f"gw-{i}" for i in range(5)]
        waves = compute_waves(devices)
        assert [len(wave) for wave in waves] == [1, 1, 3]

    def test_single_device_rolls_out_alone(self):
        waves = compute_waves(["gw-only"])
        assert waves == (["gw-only"],)

    def test_waves_cover_every_device_exactly_once_in_order(self):
        devices = [f"gw-{i}" for i in range(37)]
        waves = compute_waves(devices)
        flat = [device for wave in waves for device in wave]
        assert flat == devices
        assert len(set(flat)) == len(devices)

    def test_no_empty_waves(self):
        for n in range(1, 12):
            waves = compute_waves([f"gw-{i}" for i in range(n)])
            assert all(wave for wave in waves), n


class TestParseWaveFractions:
    def test_fraction_form(self):
        assert parse_wave_fractions("0.05,0.25,1.0") == (0.05, 0.25, 1.0)

    def test_percent_form_normalizes(self):
        assert parse_wave_fractions("5,25,100") == (0.05, 0.25, 1.0)

    def test_rejects_garbage(self):
        with pytest.raises(ValueError, match="comma-separated"):
            parse_wave_fractions("five")

    def test_rejects_empty(self):
        with pytest.raises(ValueError, match="at least one wave"):
            parse_wave_fractions(",")

    def test_rejects_out_of_range(self):
        with pytest.raises(ValueError, match=r"\(0, 1\]"):
            parse_wave_fractions("0,50,100")


class TestAckTrackerAndVerdicts:
    def tracker(self, wave, acks):
        tracker = AckTracker(wave=wave)
        for gateway_id, status in acks.items():
            tracker.record(gateway_id, status)
        return tracker

    def test_all_applied_passes(self):
        verdict = evaluate_wave(self.tracker(["a", "b"], {"a": "applied", "b": "noop"}))
        assert verdict.ok
        assert verdict.applied == ["a"]
        assert verdict.noop == ["b"]
        assert verdict.deferred == []

    def test_offline_device_is_deferred_not_failed(self):
        verdict = evaluate_wave(self.tracker(["a", "b"], {"a": "applied"}))
        assert verdict.ok
        assert verdict.deferred == ["b"]

    def test_error_ack_fails_the_wave(self):
        verdict = evaluate_wave(self.tracker(["a", "b"], {"a": "applied", "b": "error"}))
        assert not verdict.ok
        assert verdict.failed == ["b"]

    def test_unknown_status_ignored(self):
        tracker = self.tracker(["a"], {"a": "confused"})
        assert tracker.deferred == {"a"}


class TestRunRollout:
    def test_happy_path_all_waves(self):
        commands = []

        def publish(gateway_id):
            commands.append(gateway_id)

        def await_acks(wave, started_at=0.0):
            tracker = AckTracker(wave=wave)
            for gateway_id in wave:
                tracker.record(gateway_id, "applied")
            return tracker

        devices = [f"gw-{i}" for i in range(10)]
        report = run_rollout(
            "2.1.0", devices, (0.2, 1.0), publish, await_acks, log=lambda *_: None
        )
        assert commands == devices
        assert report["aborted"] is False
        assert report["applied"] == devices
        assert report["failed"] == []
        assert len(report["waves"]) == 2

    def test_failure_in_canary_aborts_before_rest_of_fleet(self):
        commands = []

        def publish(gateway_id):
            commands.append(gateway_id)

        def await_acks(wave, started_at=0.0):
            tracker = AckTracker(wave=wave)
            for gateway_id in wave:
                tracker.record(
                    gateway_id, "error" if gateway_id == "gw-0" else "applied"
                )
            return tracker

        devices = [f"gw-{i}" for i in range(10)]
        report = run_rollout(
            "2.1.0", devices, (0.1, 1.0), publish, await_acks, log=lambda *_: None
        )
        assert report["aborted"] is True
        assert report["failed"] == ["gw-0"]
        canary_size = len(report["waves"][0]["applied"]) + len(report["waves"][0]["failed"])
        assert len(commands) == canary_size

    def test_deferred_devices_reported_but_not_aborting(self):
        def await_acks(wave, started_at=0.0):
            return AckTracker(wave=wave)

        report = run_rollout(
            "2.1.0", ["gw-1", "gw-2"], (1.0,), lambda _: None, await_acks, log=lambda *_: None
        )
        assert report["aborted"] is False
        assert report["deferred"] == ["gw-1", "gw-2"]


def test_build_report_merges_waves():
    verdicts = [
        evaluate_wave(AckTracker(wave=["a"], applied={"a"})),
        evaluate_wave(AckTracker(wave=["b", "c"], noop={"b"}, applied={"c"})),
    ]
    report = build_report("1.2.3", verdicts)
    assert report["applied"] == ["a", "b", "c"]
    assert report["aborted"] is False


def test_plan_json_shape():
    plan = RolloutPlan(target_version="9.9.9", waves=(["a"], ["b", "c"]))
    body = build_plan_json(plan)
    assert body == {
        "target_version": "9.9.9",
        "total": 3,
        "waves": [["a"], ["b", "c"]],
    }


class TestFetchHelpers:
    @pytest.fixture()
    def api_server(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        routes = {
            "/api/fleet": {"devices": [{"gw": "gw-1"}, {"gw": "gw-2"}]},
            "/api/fleet/gw-1": {"gw": "gw-1", "state": "online"},
        }

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path in routes:
                    body = json.dumps(routes[self.path]).encode()
                    self.send_response(200)
                else:
                    body = b'{"error": "not found"}'
                    self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{server.server_address[1]}"
        server.shutdown()
        server.server_close()

    def test_fetch_fleet_lists_devices(self, api_server):
        from rollout import fetch_fleet

        assert fetch_fleet(api_server) == ["gw-1", "gw-2"]

    def test_fetch_device_returns_payload(self, api_server):
        from rollout import fetch_device

        device = fetch_device(api_server, "gw-1")
        assert device is not None
        assert device["state"] == "online"

    def test_fetch_device_unknown_returns_none(self, api_server):
        from rollout import fetch_device

        assert fetch_device(api_server, "nobody") is None


class TestSignedManifests:
    @pytest.fixture(scope="class")
    def keypair(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        private = Ed25519PrivateKey.generate()
        pem = private.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        pub = private.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        return pem, pub

    def test_canonical_form(self):
        from rollout import canonical_manifest

        assert canonical_manifest("2.3.0") == b'{"version":"2.3.0"}'

    def test_signed_payload_carries_signature(self, keypair):
        import base64
        import json as jsonlib

        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        pem, pub = keypair
        from rollout import signed_command_payload

        raw = jsonlib.loads(signed_command_payload("2.3.0", pem))
        key = serialization.load_pem_public_key(pub)
        assert isinstance(key, Ed25519PublicKey)
        key.verify(base64.b64decode(raw["sig"]), b'{"version":"2.3.0"}')

    def test_rejected_ack_counts_as_failure(self):
        from rollout import AckTracker, evaluate_wave

        tracker = AckTracker(wave=["a"])
        tracker.record("a", "rejected")
        verdict = evaluate_wave(tracker)
        assert not verdict.ok
        assert verdict.failed == ["a"]


class TestWaveHealthGate:
    def devices(self, **per_gw):
        return [
            {"gw": gw, "state": fields.get("state", "online"),
             "last_seen_ts": fields.get("last_seen_ts", 1000.0)}
            for gw, fields in per_gw.items()
        ]

    def test_all_fresh_passes(self):
        from rollout import wave_health_ok

        ok, offenders = wave_health_ok(
            self.devices(a={}, b={}), ["a", "b"], now_ts=1010.0
        )
        assert ok and offenders == []

    def test_stale_device_breaches(self):
        from rollout import wave_health_ok

        ok, offenders = wave_health_ok(
            self.devices(a={}, b={"state": "stale", "last_seen_ts": 500.0}),
            ["a", "b"],
            now_ts=1010.0,
        )
        assert not ok and offenders == ["b"]

    def test_missing_device_breaches(self):
        from rollout import wave_health_ok

        ok, offenders = wave_health_ok(self.devices(a={}), ["a", "ghost"], now_ts=1010.0)
        assert not ok and "ghost" in offenders


class TestHealthGatedRun:
    def test_gate_failure_aborts_before_next_wave(self):
        from rollout import AckTracker, run_rollout

        waves_touched = []

        def publish(gateway_id):
            waves_touched.append(gateway_id)

        def await_acks(wave, started_at=0.0):
            tracker = AckTracker(wave=wave)
            for gateway_id in wave:
                tracker.record(gateway_id, "applied")
            return tracker

        devices = [f"gw-{i}" for i in range(4)]
        report = run_rollout(
            "4.0.0",
            devices,
            (0.25, 1.0),
            publish,
            await_acks,
            log=lambda *_: None,
            health_gate=lambda applied: (False, applied),
        )
        assert report["aborted"] is False
        canary = compute_waves(devices, (0.25, 1.0))[0]
        assert waves_touched == canary

    def test_gate_pass_proceeds(self):
        from rollout import AckTracker, run_rollout

        touched = []

        def publish(gateway_id):
            touched.append(gateway_id)

        def await_acks(wave, started_at=0.0):
            tracker = AckTracker(wave=wave)
            for gateway_id in wave:
                tracker.record(gateway_id, "applied")
            return tracker

        devices = [f"gw-{i}" for i in range(4)]
        report = run_rollout(
            "4.0.0",
            devices,
            (0.25, 1.0),
            publish,
            await_acks,
            log=lambda *_: None,
            health_gate=lambda applied: (True, []),
            sleep=lambda _: None,
        )
        assert touched == devices
        assert report["applied"] == devices


class TestAutoRollback:
    def acks_ok(self, wave, started_at=0.0):
        from rollout import AckTracker

        tracker = AckTracker(wave=wave)
        for gateway_id in wave:
            tracker.record(gateway_id, "applied")
        return tracker

    def test_gate_failure_triggers_rollback(self):
        from rollout import run_rollout

        commands, rollbacks = [], []

        def publish(gateway_id, version=None):
            commands.append((gateway_id, version))

        def rollback_cmd(devices):
            rollbacks.append(list(devices))

        devices = ["a", "b", "c", "d"]
        report = run_rollout(
            "5.0.0", devices, (0.25, 1.0), publish, self.acks_ok,
            log=lambda *_: None,
            health_gate=lambda applied: (False, applied),
            sleep=lambda _: None,
            previous_version="4.0.0",
            rollback_command=rollback_cmd,
        )
        canary = ["a"]
        assert rollbacks == [canary]
        assert report["rollback"]["to_version"] == "4.0.0"
        assert report["rollback"]["applied"] == canary
        # only the canary wave was touched by forward commands
        assert [c[0] for c in commands if c[1] != "4.0.0"] == canary

    def test_no_rollback_without_previous_version(self):
        from rollout import run_rollout

        rollbacks = []

        def rollback_cmd(devices):
            rollbacks.append(devices)

        report = run_rollout(
            "5.0.0", ["a", "b"], (0.5, 1.0), lambda gw, version=None: None, self.acks_ok,
            log=lambda *_: None,
            health_gate=lambda applied: (False, applied),
            sleep=lambda _: None,
            previous_version=None,
            rollback_command=rollback_cmd,
        )
        assert rollbacks == []
        assert report["rollback"] is None

    def test_healthy_rollout_never_rolls_back(self):
        from rollout import run_rollout

        rollbacks = []
        report = run_rollout(
            "5.0.0", ["a", "b"], (0.5, 1.0), lambda gw, version=None: None, self.acks_ok,
            log=lambda *_: None,
            health_gate=lambda applied: (True, []),
            sleep=lambda _: None,
            previous_version="4.0.0",
            rollback_command=lambda d: rollbacks.append(d),
        )
        assert rollbacks == []
        assert report["applied"] == ["a", "b"]
        assert report["rollback"] is None
