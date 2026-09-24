"""Tests for signed update manifests: sign/verify roundtrip, tamper
rejection, and the gateway command handler enforcing signatures."""

from __future__ import annotations

import base64
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gateway.buffer import TelemetryBuffer
from gateway.config import GatewayConfig
from gateway.main import DeviceLoop
from gateway.manifest import canonical_manifest, sign_manifest, verify_command
from tests.test_main import FakeTransport

GW = "gw-test"


@pytest.fixture(scope="module")
def keypair():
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


class TestManifestPrimitives:
    def test_canonical_form_is_stable(self):
        assert canonical_manifest("2.3.0") == b'{"version":"2.3.0"}'

    def test_sign_verify_roundtrip(self, keypair):
        pem, pub = keypair
        payload = json.dumps({"version": "2.3.0", "sig": sign_manifest("2.3.0", pem)})
        assert verify_command(payload, pub) == "2.3.0"

    def test_tampered_version_rejected(self, keypair):
        pem, pub = keypair
        payload = json.loads(json.dumps({"version": "2.3.0", "sig": sign_manifest("2.3.0", pem)}))
        payload["version"] = "9.9.9"
        assert verify_command(json.dumps(payload), pub) is None

    def test_wrong_key_rejected(self, keypair):
        pem, _ = keypair
        other_pub = Ed25519PrivateKey.generate().public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        payload = json.dumps({"version": "2.3.0", "sig": sign_manifest("2.3.0", pem)})
        assert verify_command(payload, other_pub) is None

    def test_unsigned_rejected_when_expected(self, keypair):
        _, pub = keypair
        assert verify_command(json.dumps({"version": "2.3.0"}), pub) is None

    def test_garbage_rejected(self, keypair):
        _, pub = keypair
        assert verify_command("{nope", pub) is None
        assert verify_command(json.dumps({"version": 1, "sig": "x"}), pub) is None


class TestGatewayEnforcement:
    def make_loop(self, tmp_path, pubkey: bytes | None):
        config = GatewayConfig(
            gateway_id=GW,
            broker_host="broker",
            broker_port=8883,
            telemetry_interval_s=1.0,
            profile="stable",
            buffer_path=str(tmp_path / "outbox.db"),
            firmware_version="1.0.0",
            online_s=60,
            offline_s=0,
            drain_batch=10,
            manifest_pubkey_path="",
        )
        pubkey_file = tmp_path / "manifest-pub.pem"
        pubkey_file.write_bytes(pubkey or b"")
        if pubkey is not None:
            object.__setattr__(config, "manifest_pubkey_path", str(pubkey_file))
        loop = DeviceLoop(
            config=config,
            buffer=TelemetryBuffer(config.buffer_path),
            transport_factory=lambda **kwargs: FakeTransport(on_connect=kwargs.get("on_connect")),
            clock=lambda: 0.0,
        )
        return loop

    def _connected(self, tmp_path, pubkey=None):
        loop = self.make_loop(tmp_path, pubkey)
        loop.tick()
        return loop, loop.transport

    def test_signed_command_applies(self, tmp_path, keypair):
        pem, pub = keypair
        loop, transport = self._connected(tmp_path, pub)
        transport.deliver(
            f"fleet/{GW}/cmd/update",
            json.dumps({"version": "2.3.0", "sig": sign_manifest("2.3.0", pem)}),
        )
        assert loop.firmware_version == "2.3.0"
        acks = [json.loads(p) for p in transport.published_on(f"fleet/{GW}/evt/update_ack")]
        assert acks[-1]["status"] == "applied"

    def test_unsigned_command_rejected_when_key_configured(self, tmp_path, keypair):
        _, pub = keypair
        loop, transport = self._connected(tmp_path, pub)
        transport.deliver(f"fleet/{GW}/cmd/update", json.dumps({"version": "9.9.9"}))
        assert loop.firmware_version == "1.0.0"
        acks = [json.loads(p) for p in transport.published_on(f"fleet/{GW}/evt/update_ack")]
        assert acks[-1]["status"] == "rejected"

    def test_unsigned_command_still_accepted_without_key(self, tmp_path):
        loop, transport = self._connected(tmp_path, None)
        transport.deliver(f"fleet/{GW}/cmd/update", json.dumps({"version": "9.9.9"}))
        assert loop.firmware_version == "9.9.9"

    def test_forged_signature_rejected(self, tmp_path, keypair):
        _, pub = keypair
        loop, transport = self._connected(tmp_path, pub)
        forged = base64.b64encode(b"\x00" * 64).decode()
        transport.deliver(
            f"fleet/{GW}/cmd/update",
            json.dumps({"version": "9.9.9", "sig": forged}),
        )
        assert loop.firmware_version == "1.0.0"
        acks = [json.loads(p) for p in transport.published_on(f"fleet/{GW}/evt/update_ack")]
        assert acks[-1]["status"] == "rejected"


class TestRolloutSigningSpec:
    """The deploy/ rollout signs with the same canonical form this gateway
    verifies (deploy/tests mirrors this from its side; per-service test
    containers cannot import across packages)."""

    def test_gateway_verify_accepts_spec_compliant_signature(self, keypair):
        import base64 as b64

        pem, pub = keypair
        key = serialization.load_pem_private_key(pem, password=None)
        payload = json.dumps(
            {
                "version": "3.0.0",
                "sig": b64.b64encode(key.sign(canonical_manifest("3.0.0"))).decode(),
            }
        )
        assert verify_command(payload, pub) == "3.0.0"
