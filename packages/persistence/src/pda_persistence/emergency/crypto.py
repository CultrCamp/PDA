"""Authenticated encryption for emergency local store payloads (FR-19/20, #37)."""

from __future__ import annotations

import hashlib
import hmac
import json
from base64 import b64decode
from pathlib import Path
from typing import Any

from pda_persistence.emergency.schema import (
    CorruptionDetected,
    EmergencyError,
    KeyMismatchError,
)
from pda_persistence.env_config import ensure_key_ring
from pda_persistence.settings import ChatCipher

_KEY_ID_PREFIX = b"pda-emergency-key-id|"
_KEY_BYTES = 32


def _derive_key_id(active_key_bytes: bytes) -> str:
    digest = hashlib.sha256(_KEY_ID_PREFIX + active_key_bytes).hexdigest()[:32]
    return f"sha256:{digest}"


def _read_active_key_bytes(key_path: Path, active_version: int) -> bytes:
    try:
        raw = json.loads(key_path.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise KeyMismatchError("emergency key ring is unreadable") from exc
    if not isinstance(raw, dict):
        raise KeyMismatchError("emergency key ring format is invalid")
    value = raw.get(str(active_version))
    if not isinstance(value, str):
        raise KeyMismatchError("emergency active key version is missing")
    try:
        key_bytes = b64decode(value, validate=True)
    except ValueError as exc:
        raise KeyMismatchError("emergency key ring entry is invalid") from exc
    if len(key_bytes) != _KEY_BYTES:
        raise KeyMismatchError("emergency key ring entry has an invalid length")
    return key_bytes


class EmergencyCipher:
    """JSON payload encryption bound to an AAD and a payload SHA-256.

    The emergency key ring is separate from the chat key ring. A missing key
    ring for an existing database is rejected rather than silently recreated,
    because a new key would make existing ciphertext unrecoverable.
    """

    def __init__(
        self,
        key_path: Path | str,
        active_version: int = 1,
        *,
        create_if_missing: bool = False,
        database_exists: bool = False,
    ) -> None:
        self._key_path = Path(key_path)
        if active_version <= 0:
            raise KeyMismatchError("emergency active key version must be positive")
        if not self._key_path.is_file():
            if self._key_path.exists():
                raise KeyMismatchError("emergency key ring path is not a file")
            if database_exists:
                raise KeyMismatchError(
                    "emergency key ring is missing for an existing database"
                )
            if not create_if_missing:
                raise KeyMismatchError("emergency key ring is missing")
            try:
                cipher = ensure_key_ring(self._key_path, active_version)
            except (OSError, ValueError) as exc:
                raise KeyMismatchError(
                    "emergency key ring could not be created"
                ) from exc
        else:
            try:
                cipher = ChatCipher.read(self._key_path, active_version)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise KeyMismatchError(
                    "emergency key ring does not match the active version"
                ) from exc

        active_key_bytes = _read_active_key_bytes(self._key_path, active_version)
        self._cipher = cipher
        self._active_key_bytes = active_key_bytes
        self._key_version = active_version
        self._key_id = _derive_key_id(active_key_bytes)

    @classmethod
    def open(
        cls,
        key_path: Path | str,
        active_version: int = 1,
        *,
        create_if_missing: bool = False,
        database_exists: bool = False,
    ) -> EmergencyCipher:
        """Open or create the separate emergency key ring."""
        return cls(
            key_path,
            active_version,
            create_if_missing=create_if_missing,
            database_exists=database_exists,
        )

    @classmethod
    def from_key_ring(
        cls,
        key_path: Path | str,
        active_version: int = 1,
        *,
        create_if_missing: bool = False,
        database_exists: bool = False,
    ) -> EmergencyCipher:
        """Alias for :meth:`open`."""
        return cls.open(
            key_path,
            active_version,
            create_if_missing=create_if_missing,
            database_exists=database_exists,
        )

    @property
    def key_id(self) -> str:
        return self._key_id

    @property
    def key_version(self) -> int:
        return self._key_version

    @property
    def key_path(self) -> Path:
        return self._key_path

    def encrypt_json(self, payload: dict[str, Any], aad: str) -> tuple[bytes, str]:
        """Encrypt a JSON object, returning ``(ciphertext, payload_sha256)``.

        ``payload_sha256`` is the SHA-256 of the ciphertext bytes so it can be
        verified before attempting AEAD decryption.
        """
        if not isinstance(payload, dict):
            raise TypeError("emergency payload must be a JSON object")
        if not isinstance(aad, str):
            raise TypeError("emergency AAD must be a string")
        try:
            plaintext = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise EmergencyError("emergency payload is not JSON serializable") from exc
        try:
            ciphertext, version = self._cipher.encrypt_bytes(
                plaintext, aad.encode("utf-8")
            )
        except (ValueError, TypeError) as exc:
            raise EmergencyError("emergency payload encryption failed") from exc
        if version != self._key_version:
            raise KeyMismatchError("emergency encryption used an unexpected key")
        payload_sha256 = hashlib.sha256(ciphertext).hexdigest()
        return ciphertext, payload_sha256

    def decrypt_json(
        self,
        ciphertext: bytes,
        expected_sha256: str,
        aad: str,
        *,
        key_version: int | None = None,
    ) -> dict[str, Any]:
        """Verify the payload checksum and authenticate/decrypt a JSON object."""
        if not isinstance(ciphertext, (bytes, bytearray, memoryview)):
            raise CorruptionDetected("emergency ciphertext is not bytes")
        if not isinstance(expected_sha256, str):
            raise CorruptionDetected("emergency payload checksum is missing")
        if not isinstance(aad, str):
            raise CorruptionDetected("emergency AAD is invalid")
        content = bytes(ciphertext)
        actual_sha256 = hashlib.sha256(content).hexdigest()
        if not hmac.compare_digest(actual_sha256, expected_sha256.lower()):
            raise CorruptionDetected("emergency payload checksum mismatch")
        version = self._key_version if key_version is None else key_version
        if version <= 0:
            raise CorruptionDetected("emergency payload key version is invalid")
        try:
            plaintext = self._cipher.decrypt_bytes(
                content, version, aad.encode("utf-8")
            )
        except Exception as exc:
            raise CorruptionDetected("emergency payload authentication failed") from exc
        try:
            payload = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise CorruptionDetected("emergency payload is not valid JSON") from exc
        if not isinstance(payload, dict):
            raise CorruptionDetected("emergency payload is not a JSON object")
        return payload
