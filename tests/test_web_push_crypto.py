"""Seam: Web Push VAPID JWT and aes128gcm payload encryption (RFC 8030/8291/8292)."""

from __future__ import annotations

import base64
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from pda_notifications.webpush import (
    VapidKeys,
    build_vapid_headers,
    encrypt_payload,
    generate_vapid_keys,
)


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def test_generate_vapid_keys_roundtrip_and_public_key_length() -> None:
    keys = generate_vapid_keys()
    assert len(keys.public_key) == 65
    assert keys.public_key[0] == 0x04
    restored = VapidKeys.from_private_bytes(keys.private_key_bytes(), keys.public_key)
    assert restored.public_key == keys.public_key


def test_vapid_authorization_header_is_es256_jwt_with_aud_and_exp() -> None:
    keys = generate_vapid_keys()
    headers = build_vapid_headers(
        keys,
        endpoint="https://push.example.test/send/abc123",
        subject="mailto:owner@example.test",
        now=1_700_000_000,
        expires=1_700_003_600,
    )
    auth = headers["Authorization"]
    assert auth.startswith("vapid t=")
    token = auth.removeprefix("vapid t=").split(",", 1)[0]
    parts = token.split(".")
    assert len(parts) == 3
    header = json.loads(_b64url_decode(parts[0]))
    claims = json.loads(_b64url_decode(parts[1]))
    assert header == {"typ": "JWT", "alg": "ES256"}
    assert claims["aud"] == "https://push.example.test"
    assert claims["exp"] == 1_700_003_600
    assert claims["sub"] == "mailto:owner@example.test"
    assert headers["Authorization"].endswith(f"k={_b64url(keys.public_key)}")
    assert headers["TTL"] == "3600"

    # Signature verifies against the VAPID public key.
    public = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), keys.public_key
    )
    signature = _b64url_decode(parts[2])
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec as ec_mod
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    raw_sig = encode_dss_signature(
        int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    )
    public.verify(
        raw_sig,
        f"{parts[0]}.{parts[1]}".encode(),
        ec_mod.ECDSA(hashes.SHA256()),
    )


def test_encrypt_payload_roundtrip_with_receiver_key() -> None:
    # Receiver (browser) subscription keys.
    receiver_private = ec.generate_private_key(ec.SECP256R1())
    receiver_public = receiver_private.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    auth_secret = b"\x01" * 16
    plaintext = b'{"type":"notification","id":"n-1"}'
    body = encrypt_payload(
        plaintext,
        receiver_public_key=receiver_public,
        receiver_auth_secret=auth_secret,
        salt=b"\x02" * 16,
        sender_private_key=ec.generate_private_key(ec.SECP256R1()),
    )
    # RFC 8291 aes128gcm content-coding header: salt(16) | rs(4) | idlen(1) | keyid(65)
    assert len(body) > 16 + 4 + 1 + 65
    assert body[20] == 65
    assert body[21] == 0x04

    from pda_notifications.webpush import decrypt_payload_for_test

    decoded = decrypt_payload_for_test(
        body,
        receiver_private_key=receiver_private,
        receiver_auth_secret=auth_secret,
    )
    assert decoded == plaintext


def test_encrypt_payload_rejects_invalid_receiver_key() -> None:
    with pytest.raises(ValueError):
        encrypt_payload(
            b"x",
            receiver_public_key=b"\x04" + b"\x00" * 10,
            receiver_auth_secret=b"\x01" * 16,
        )


def test_vapid_subject_must_be_mailto_or_https() -> None:
    keys = generate_vapid_keys()
    with pytest.raises(ValueError):
        build_vapid_headers(
            keys,
            endpoint="https://push.example.test/send",
            subject="ftp://invalid",
        )


def test_vapid_expiry_is_capped_to_24_hours() -> None:
    keys = generate_vapid_keys()
    with pytest.raises(ValueError):
        build_vapid_headers(
            keys,
            endpoint="https://push.example.test/send",
            subject="mailto:owner@example.test",
            now=1_700_000_000,
            expires=1_700_000_000 + 86401,
        )
    with pytest.raises(ValueError):
        build_vapid_headers(
            keys,
            endpoint="https://push.example.test/send",
            subject="mailto:owner@example.test",
            ttl=0,
        )


def test_endpoint_audience_is_scheme_and_host_only() -> None:
    keys = generate_vapid_keys()
    headers = build_vapid_headers(
        keys,
        endpoint="https://push.example.test:443/send/abc?token=secret",
        subject="mailto:owner@example.test",
        now=1_700_000_000,
    )
    token = headers["Authorization"].removeprefix("vapid t=").split(",", 1)[0]
    claims = json.loads(_b64url_decode(token.split(".")[1]))
    assert claims["aud"] == "https://push.example.test:443"
    assert "token" not in claims["aud"]
