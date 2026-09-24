"""Signed update manifests.

Rollout commands are signed with an Ed25519 private key held by the operator;
gateways verify against a public key baked into the image before applying.
A gateway configured with a public key rejects unsigned or badly signed
commands - a compromised broker cannot push firmware onto the fleet.

Wire format (the retained MQTT command payload):

    {"version": "2.3.0",
     "sig": "<base64 ed25519 signature over the canonical manifest>"}

Canonical manifest: json.dumps({"version": v}, sort_keys=True,
separators=(",", ":")) - sign exactly those bytes.
"""

from __future__ import annotations

import base64
import json


def canonical_manifest(version: str) -> bytes:
    return json.dumps({"version": version}, sort_keys=True, separators=(",", ":")).encode()


def sign_manifest(version: str, private_key_pem: bytes) -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("manifest key must be Ed25519")
    return base64.b64encode(key.sign(canonical_manifest(version))).decode()


def signed_command_payload(version: str, private_key_pem: bytes) -> str:
    return json.dumps({"version": version, "sig": sign_manifest(version, private_key_pem)})


def verify_command(raw_payload: str, public_key_pem: bytes) -> str | None:
    """Return the verified version, or None when the command must be rejected
    (malformed JSON, missing signature, or bad signature)."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        parsed = json.loads(raw_payload)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    version = parsed.get("version")
    signature = parsed.get("sig")
    if not isinstance(version, str) or not isinstance(signature, str):
        return None
    try:
        key = serialization.load_pem_public_key(public_key_pem)
        if not isinstance(key, Ed25519PublicKey):
            return None
        key.verify(base64.b64decode(signature), canonical_manifest(version))
    except (InvalidSignature, ValueError, TypeError):
        return None
    return version
