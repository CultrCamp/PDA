"""Web Push protocol helpers: VAPID JWT (RFC 8292) and aes128gcm (RFC 8291).

Uses only the `cryptography` package; no additional dependencies are added.
"""

from __future__ import annotations

import base64
import json
import struct
import time
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_RECORD_SIZE = 4096


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


@dataclass(frozen=True, slots=True)
class VapidKeys:
    """VAPID (application server) key pair, P-256 uncompressed public point."""

    private_key: ec.EllipticCurvePrivateKey
    public_key: bytes

    def private_key_bytes(self) -> bytes:
        return self.private_key.private_numbers().private_value.to_bytes(32, "big")

    @classmethod
    def from_private_bytes(cls, private_bytes: bytes, public_key: bytes) -> VapidKeys:
        if len(public_key) != 65 or public_key[0] != 0x04:
            raise ValueError("VAPID public key must be an uncompressed P-256 point")
        private_key = ec.derive_private_key(
            int.from_bytes(private_bytes, "big"), ec.SECP256R1()
        )
        derived = private_key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        if derived != public_key:
            raise ValueError("VAPID public key does not match private key")
        return cls(private_key=private_key, public_key=public_key)


def generate_vapid_keys() -> VapidKeys:
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    return VapidKeys(private_key=private_key, public_key=public_key)


def _validate_subject(subject: str) -> None:
    if not subject.startswith(("mailto:", "https://")):
        raise ValueError("VAPID subject must be mailto: or https://")
    if subject == "mailto:":
        raise ValueError("VAPID subject must be mailto: or https://")


def _audience(endpoint: str) -> str:
    from urllib.parse import urlsplit

    parts = urlsplit(endpoint)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("Web Push endpoint must be HTTPS")
    host = parts.hostname
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    return f"https://{host}"


def _sign_es256(private_key: ec.EllipticCurvePrivateKey, message: bytes) -> bytes:
    der = private_key.sign(message, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def build_vapid_headers(
    keys: VapidKeys,
    *,
    endpoint: str,
    subject: str,
    now: int | None = None,
    expires: int | None = None,
    ttl: int = 3600,
) -> dict[str, str]:
    _validate_subject(subject)
    if not 0 < ttl <= 86400:
        raise ValueError("VAPID TTL must be within 24 hours (RFC 8292)")
    issued = int(time.time() if now is None else now)
    expiry = issued + ttl if expires is None else int(expires)
    if expiry - issued > 86400:
        raise ValueError("VAPID exp must be at most 24 hours ahead (RFC 8292)")
    header = {"typ": "JWT", "alg": "ES256"}
    claims = {
        "aud": _audience(endpoint),
        "exp": expiry,
        "sub": subject,
    }
    header_b64 = _b64url(json.dumps(header, separators=(",", ":")).encode())
    claims_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{header_b64}.{claims_b64}".encode("ascii")
    signature = _sign_es256(keys.private_key, signing_input)
    token = f"{header_b64}.{claims_b64}.{_b64url(signature)}"
    return {
        "Authorization": f"vapid t={token}, k={_b64url(keys.public_key)}",
        "TTL": str(ttl),
    }


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(
        ikm
    )


def encrypt_payload(
    plaintext: bytes,
    *,
    receiver_public_key: bytes,
    receiver_auth_secret: bytes,
    salt: bytes | None = None,
    sender_private_key: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """Encrypt a Web Push body using RFC 8291 aes128gcm content coding."""
    if len(receiver_public_key) != 65 or receiver_public_key[0] != 0x04:
        raise ValueError("invalid receiver public key")
    if len(receiver_auth_secret) != 16:
        raise ValueError("invalid receiver auth secret")
    try:
        receiver = ec.EllipticCurvePublicKey.from_encoded_point(
            ec.SECP256R1(), receiver_public_key
        )
    except ValueError as exc:
        raise ValueError("invalid receiver public key") from exc
    sender = sender_private_key or ec.generate_private_key(ec.SECP256R1())
    sender_public = sender.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    shared = sender.exchange(ec.ECDH(), receiver)
    import secrets as _secrets

    salt = salt if salt is not None else _secrets.token_bytes(16)
    if len(salt) != 16:
        raise ValueError("salt must be 16 bytes")

    # RFC 8291 §3.3: key_info = "WebPush: info" || 0x00 || ua_public || as_public
    key_info = b"WebPush: info\x00" + receiver_public_key + sender_public
    ikm = _hkdf(receiver_auth_secret, shared, key_info, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)

    # Single record: plaintext || 0x02 (last record delimiter).
    record = plaintext + b"\x02"
    ciphertext = AESGCM(cek).encrypt(nonce, record, None)

    header = (
        salt
        + struct.pack(">I", _RECORD_SIZE)
        + bytes([len(sender_public)])
        + sender_public
    )
    return header + ciphertext


def decrypt_payload_for_test(
    body: bytes,
    *,
    receiver_private_key: ec.EllipticCurvePrivateKey,
    receiver_auth_secret: bytes,
) -> bytes:
    """Inverse of encrypt_payload, used to verify round-trip encryption in tests."""
    if len(body) < 21:
        raise ValueError("body too short")
    salt = body[:16]
    record_size = struct.unpack(">I", body[16:20])[0]
    if record_size != _RECORD_SIZE:
        raise ValueError("unexpected record size")
    id_len = body[20]
    sender_public = body[21 : 21 + id_len]
    ciphertext = body[21 + id_len :]
    receiver_public = receiver_private_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    sender = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender_public)
    shared = receiver_private_key.exchange(ec.ECDH(), sender)
    key_info = b"WebPush: info\x00" + receiver_public + sender_public
    ikm = _hkdf(receiver_auth_secret, shared, key_info, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    record = AESGCM(cek).decrypt(nonce, ciphertext, None)
    if not record.endswith(b"\x02"):
        raise ValueError("missing last-record delimiter")
    return record[:-1]
