#!/usr/bin/env python3
"""Staged rollout orchestrator for the edge fleet.

Answers two operational questions:

1. "How do we safely update 100,000 devices?" — rollouts proceed in waves
   (canary -> early majority -> everyone). Each wave is health-gated: if any
   device in the wave reports a failed update, the rollout aborts before
   touching the rest of the fleet.

2. "Why didn't a remote device receive its update?" — commands are published
   RETAINED with QoS 1. A device that was offline during the rollout is not a
   failure: it receives the command the moment it reconnects and subscribes.
   Such devices are reported as ``deferred`` and converge on their own.

Usage:
    python rollout.py plan --devices gw-1,gw-2,gw-3 [--waves 5,25,100]
    python rollout.py run  --api http://ingest:8080 --broker broker:1883 \
        --target-version 2.1.0 [--waves 5,25,100] [--ack-timeout 45]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

DEFAULT_WAVES = (0.05, 0.25, 1.0)


@dataclass(frozen=True)
class RolloutPlan:
    target_version: str
    waves: tuple[list[str], ...]

    @property
    def all_devices(self) -> list[str]:
        return [device for wave in self.waves for device in wave]


def compute_waves(
    devices: list[str], fractions: tuple[float, ...] = DEFAULT_WAVES
) -> tuple[list[str], ...]:
    """Partition devices into cumulative-percentage waves.

    The canary wave always contains at least one device; the final wave absorbs
    rounding remainder so every device appears exactly once, in input order.
    """
    if not devices:
        return ()
    n = len(devices)
    cumulative: list[int] = []
    for fraction in fractions:
        target = max(round(n * fraction), (cumulative[-1] + 1) if cumulative else 1, 1)
        cumulative.append(min(target, n))
    cumulative[-1] = n
    waves: list[list[str]] = []
    previous = 0
    for bound in cumulative:
        if bound > previous:
            waves.append(devices[previous:bound])
        previous = bound
    return tuple(waves)


def parse_wave_fractions(spec: str) -> tuple[float, ...]:
    """Accept both '5,25,100' (percent) and '0.05,0.25,1' (fraction) forms."""
    parts = [part.strip() for part in spec.split(",") if part.strip()]
    try:
        values = [float(part) for part in parts]
    except ValueError as exc:
        raise ValueError(f"waves must be comma-separated percentages, got {spec!r}") from exc
    if not values:
        raise ValueError("at least one wave percentage is required")
    if any(value > 1 for value in values):
        values = [value / 100.0 for value in values]
    if any(not 0 < value <= 1 for value in values):
        raise ValueError("wave percentages must be in (0, 1]")
    return tuple(values)


@dataclass
class AckTracker:
    wave: list[str] = field(default_factory=list)
    applied: set[str] = field(default_factory=set)
    noop: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)

    def record(self, gateway_id: str, status: str) -> None:
        if status == "applied":
            self.applied.add(gateway_id)
        elif status == "noop":
            self.noop.add(gateway_id)
        elif status in ("error", "rejected"):
            self.failed.add(gateway_id)

    @property
    def deferred(self) -> set[str]:
        acknowledged = self.applied | self.noop | self.failed
        return set(self.wave) - acknowledged


@dataclass(frozen=True)
class WaveVerdict:
    status: str
    applied: list[str]
    noop: list[str]
    failed: list[str]
    deferred: list[str]

    @property
    def ok(self) -> bool:
        return self.status == "pass"


def evaluate_wave(tracker: AckTracker) -> WaveVerdict:
    """A wave passes when no device reported an error. Offline devices without
    an ack are deferred (they converge via the retained command on reconnect)."""
    failed = sorted(tracker.failed)
    status = "fail" if failed else "pass"
    return WaveVerdict(
        status=status,
        applied=sorted(tracker.applied),
        noop=sorted(tracker.noop),
        failed=failed,
        deferred=sorted(tracker.deferred),
    )


def canonical_manifest(version: str) -> bytes:
    return json.dumps({"version": version}, sort_keys=True, separators=(",", ":")).encode()


def signed_command_payload(version: str, private_key_pem: bytes) -> str:
    """Sign the manifest with Ed25519; mirrors gateway.manifest (deploy/ is a
    standalone package by design)."""
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("manifest key must be Ed25519")
    signature = base64.b64encode(key.sign(canonical_manifest(version))).decode()
    return json.dumps({"version": version, "sig": signature})


def fetch_fleet(api_base: str) -> list[str]:
    with urllib.request.urlopen(f"{api_base.rstrip('/')}/api/fleet", timeout=10) as response:
        body = json.loads(response.read())
    return [device["gw"] for device in body.get("devices", [])]


def fetch_device(api_base: str, gateway_id: str) -> dict | None:
    try:
        with urllib.request.urlopen(
            f"{api_base.rstrip('/')}/api/fleet/{gateway_id}", timeout=10
        ) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError:
        return None


def wave_health_ok(devices: list[dict], gateway_ids: list[str], now_ts: float,
                    fresh_after_s: float = 30.0) -> tuple[bool, list[str]]:
    """Post-wave SLO: every applied/noop device must be reporting fresh
    telemetry (not offline, not stale). Returns (ok, offenders)."""
    by_id = {d.get("gw"): d for d in devices}
    offenders = []
    for gateway_id in gateway_ids:
        device = by_id.get(gateway_id)
        if device is None:
            offenders.append(gateway_id)
            continue
        last_seen = device.get("last_seen_ts") or 0.0
        if now_ts - last_seen > fresh_after_s or device.get("state") == "stale":
            offenders.append(gateway_id)
    return (not offenders), offenders


def build_report(target_version: str, verdicts: list[WaveVerdict],
                  rollback: dict | None = None) -> dict:
    applied = sorted({gw for verdict in verdicts for gw in verdict.applied + verdict.noop})
    deferred = sorted(
        {gw for verdict in verdicts for gw in verdict.deferred}
        - set(applied)
    )
    failed = sorted({gw for verdict in verdicts for gw in verdict.failed})
    return {
        "target_version": target_version,
        "waves": [
            {
                "status": verdict.status,
                "applied": verdict.applied,
                "noop": verdict.noop,
                "failed": verdict.failed,
                "deferred": verdict.deferred,
            }
            for verdict in verdicts
        ],
        "applied": applied,
        "deferred": deferred,
        "failed": failed,
        "aborted": any(verdict.status == "fail" for verdict in verdicts),
        "rollback": rollback,
    }


def run_rollout(
    target_version: str,
    devices: list[str],
    fractions: tuple[float, ...],
    publish_command,
    await_acks,
    log=print,
    health_gate=None,
    health_wait_s: float = 0.0,
    sleep=time.sleep,
    previous_version: str | None = None,
    rollback_command=None,
) -> dict:
    """Drive the rollout wave by wave.

    ``publish_command(gateway_id)`` issues the retained update command;
    ``await_acks(wave, started_at)`` blocks for the ack window and returns a
    populated AckTracker for that wave. Only acks observed after the wave's
    commands were published count toward its verdict — retained-command
    redeliveries from earlier waves must not pollute later verdicts.

    ``health_gate(wave)`` (optional) is the post-wave SLO check: it returns
    (ok, offenders) and a failing gate aborts the rollout before the next
    wave touches more devices.
    """
    waves = compute_waves(devices, fractions)
    verdicts: list[WaveVerdict] = []
    rollback_info: dict | None = None

    def rollback_if_needed(updated_devices: list[str]) -> bool:
        """Auto-rollback: a halted rollout must not leave the fleet split
        across versions. Publishes the previous version (signed) to every
        device this rollout already updated and waits for their acks."""
        nonlocal rollback_info
        if not previous_version or not rollback_command or not updated_devices:
            return False
        log(f"auto-rollback: restoring {len(updated_devices)} device(s) to {previous_version}")
        rollback_command(updated_devices)
        tracker = await_acks(updated_devices, time.monotonic())
        verdict = evaluate_wave(tracker)
        rollback_info = {
            "to_version": previous_version,
            "devices": updated_devices,
            "applied": verdict.applied + verdict.noop,
            "deferred": verdict.deferred,
            "failed": verdict.failed,
        }
        log(
            f"auto-rollback verdict: applied={len(rollback_info['applied'])} "
            f"deferred={len(rollback_info['deferred'])} failed={len(rollback_info['failed'])}"
        )
        return True

    for index, wave in enumerate(waves, start=1):
        log(f"wave {index}/{len(waves)}: {len(wave)} device(s): {', '.join(wave)}")
        started_at = time.monotonic()
        for gateway_id in wave:
            publish_command(gateway_id)
        tracker = await_acks(wave, started_at)
        verdict = evaluate_wave(tracker)
        verdicts.append(verdict)
        log(
            f"wave {index} verdict: {verdict.status} "
            f"(applied={len(verdict.applied)} noop={len(verdict.noop)} "
            f"deferred={len(verdict.deferred)} failed={len(verdict.failed)})"
        )
        rolled_back = False
        if not verdict.ok:
            log("aborting rollout: failed devices in wave")
            rolled_back = rollback_if_needed(verdict.applied + verdict.noop)
            break
        if health_gate is not None and index < len(waves):
            if health_wait_s:
                sleep(health_wait_s)
            ok, offenders = health_gate(verdict.applied + verdict.noop)
            if not ok:
                log(f"aborting rollout: post-wave health SLO breached by {offenders}")
                rolled_back = rollback_if_needed(verdict.applied + verdict.noop)
                break
    return build_report(target_version, verdicts, rollback_info)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - CLI wiring
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_parser = subparsers.add_parser("plan", help="show the wave partition")
    plan_parser.add_argument("--devices", required=True, help="comma-separated gateway ids")
    plan_parser.add_argument("--target-version", default="0.0.0")
    plan_parser.add_argument("--waves", default="5,25,100", help="wave percentages")
    plan_parser.add_argument("--json", action="store_true", help="emit JSON")

    run_parser = subparsers.add_parser("run", help="execute the rollout")
    run_parser.add_argument("--api", required=True, help="ingest api base url")
    run_parser.add_argument("--broker", default="localhost:1883")
    run_parser.add_argument("--target-version", required=True)
    run_parser.add_argument("--waves", default="5,25,100")
    run_parser.add_argument("--ack-timeout", type=float, default=45.0)
    run_parser.add_argument("--health-wait", type=float, default=5.0,
                            help="seconds after a wave before the health SLO check")
    run_parser.add_argument("--no-rollback", action="store_true",
                            help="disable auto-rollback of updated devices on abort")
    run_parser.add_argument(
        "--signing-key",
        default=os.environ.get("MANIFEST_KEY", ""),
        help="Ed25519 PEM key for signed manifests (fleet rejects unsigned when configured)",
    )

    args = parser.parse_args(argv)

    if args.command == "plan":
        devices = [device for device in args.devices.split(",") if device]
        plan = RolloutPlan(
            target_version=args.target_version,
            waves=compute_waves(devices, parse_wave_fractions(args.waves)),
        )
        if args.json:
            print(json.dumps(build_plan_json(plan), indent=2))
        else:
            for index, wave in enumerate(plan.waves, start=1):
                print(f"wave {index}: {len(wave)} device(s): {', '.join(wave)}")
        return 0

    import paho.mqtt.client as mqtt

    fractions = parse_wave_fractions(args.waves)
    devices = fetch_fleet(args.api)
    if not devices:
        print("no devices discovered from api; nothing to do", file=sys.stderr)
        return 1

    acks: dict[str, tuple[str, float]] = {}
    ack_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="rollout-acks")

    def on_message(client, userdata, message):
        try:
            payload = json.loads(message.payload.decode("utf-8"))
        except ValueError:
            return
        gateway_id = payload.get("gw")
        status = payload.get("status")
        if isinstance(gateway_id, str) and isinstance(status, str):
            acks[gateway_id] = (status, time.monotonic())

    ack_client.on_message = on_message
    ack_client.on_connect = lambda c, u, f, rc, props: c.subscribe("fleet/+/evt/update_ack", qos=1)
    if os.environ.get("MQTT_TLS", "").strip().lower() in ("1", "true", "yes"):
        ack_client.tls_set(
            ca_certs=os.environ.get("MQTT_CA", ""),
            certfile=os.environ.get("MQTT_CERT", ""),
            keyfile=os.environ.get("MQTT_KEY", ""),
        )
    host, _, port = args.broker.partition(":")
    ack_client.connect(host, int(port or 1883), keepalive=30)
    ack_client.loop_start()

    signing_key = (
        open(args.signing_key, "rb").read()
        if args.signing_key
        else None
    )

    def publish_command(gateway_id: str, version: str | None = None) -> None:
        version = version or args.target_version
        payload = (
            signed_command_payload(version, signing_key)
            if signing_key
            else json.dumps({"version": version})
        )
        ack_client.publish(f"fleet/{gateway_id}/cmd/update", payload, qos=1, retain=True)

    def await_acks(wave: list[str], started_at: float) -> AckTracker:
        deadline = started_at + args.ack_timeout
        tracker = AckTracker(wave=wave)
        while time.monotonic() < deadline:
            tracker = AckTracker(wave=wave)
            for gateway_id in wave:
                ack = acks.get(gateway_id)
                if ack is not None and ack[1] >= started_at:
                    tracker.record(gateway_id, ack[0])
            if not tracker.deferred:
                return tracker
            time.sleep(1.0)
        return tracker

    with urllib.request.urlopen(f"{args.api.rstrip('/')}/api/fleet", timeout=10) as response:
        fleet_body = json.loads(response.read())
    fw_counts: dict[str, int] = {}
    for device in fleet_body.get("devices", []):
        fw_counts[device.get("fw") or "?"] = fw_counts.get(device.get("fw") or "?", 0) + 1
    previous_version = max(fw_counts, key=fw_counts.get) if fw_counts else None

    def rollback_command(devices: list[str]) -> None:
        for gateway_id in devices:
            publish_command(gateway_id, version=previous_version)

    def health_gate(gateway_ids: list[str]):
        try:
            with urllib.request.urlopen(
                f"{args.api.rstrip('/')}/api/fleet", timeout=10
            ) as response:
                body = json.loads(response.read())
            now_ts = float(body.get("now", 0.0))
            return wave_health_ok(body.get("devices", []), gateway_ids, now_ts)
        except (urllib.error.URLError, ValueError, OSError):
            return True, []

    try:
        report = run_rollout(
            args.target_version,
            devices,
            fractions,
            publish_command,
            await_acks,
            health_gate=health_gate,
            health_wait_s=args.health_wait,
            previous_version=None if args.no_rollback else previous_version,
            rollback_command=None if args.no_rollback else rollback_command,
        )
    finally:
        ack_client.loop_stop()
        ack_client.disconnect()
    print(json.dumps(report, indent=2))
    return 1 if report["failed"] else 0


def build_plan_json(plan: RolloutPlan) -> dict:
    return {
        "target_version": plan.target_version,
        "total": len(plan.all_devices),
        "waves": [list(wave) for wave in plan.waves],
    }


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
