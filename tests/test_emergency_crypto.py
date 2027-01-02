"""Tests for emergency store key ring and authenticated JSON encryption."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from pda_persistence.emergency.crypto import EmergencyCipher
from pda_persistence.emergency.schema import (
    CorruptionDetected,
    EmergencyError,
    KeyMismatchError,
)


def _key_path(tmp_path: Path, name: str = "emergency-keys.json") -> Path:
    return tmp_path / name


def test_cipher_creates_separate_key_ring_and_derives_key_id(
    tmp_path: Path,
) -> None:
    key_path = _key_path(tmp_path)
    cipher = EmergencyCipher(key_path, 1, create_if_missing=True)

    assert key_path.is_file()
    assert cipher.key_path == key_path
    assert cipher.key_version == 1
    raw = json.loads(key_path.read_text(encoding="utf-8"))
    assert set(raw) == {"1"}
    key_bytes = base64.b64decode(raw["1"], validate=True)
    expected = (
        "sha256:"
        + hashlib.sha256(b"pda-emergency-key-id|" + key_bytes).hexdigest()[:32]
    )
    assert cipher.key_id == expected
    assert len(cipher.key_id) == len("sha256:") + 32
    if os.name != "nt":
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600


def test_cipher_reopens_existing_key_ring(tmp_path: Path) -> None:
    key_path = _key_path(tmp_path)
    first = EmergencyCipher(key_path, 1, create_if_missing=True)
    second = EmergencyCipher.open(key_path, 1)
    assert second.key_id == first.key_id
    assert second.key_version == first.key_version


def test_cipher_missing_key_ring_is_rejected_without_create(
    tmp_path: Path,
) -> None:
    key_path = _key_path(tmp_path)
    with pytest.raises(KeyMismatchError):
        EmergencyCipher(key_path, 1)
    assert not key_path.exists()


def test_cipher_missing_key_ring_for_existing_database_is_rejected(
    tmp_path: Path,
) -> None:
    key_path = _key_path(tmp_path)
    with pytest.raises(KeyMismatchError):
        EmergencyCipher(
            key_path,
            1,
            create_if_missing=True,
            database_exists=True,
        )
    assert not key_path.exists()


def test_cipher_invalid_key_ring_is_rejected(tmp_path: Path) -> None:
    key_path = _key_path(tmp_path)
    key_path.write_text("not-json", encoding="utf-8")
    with pytest.raises(KeyMismatchError):
        EmergencyCipher(key_path, 1)

    key_path.write_text(json.dumps({"1": "not-base64!!"}), encoding="utf-8")
    with pytest.raises(KeyMismatchError):
        EmergencyCipher(key_path, 1)

    key_path.write_text(
        json.dumps({"2": base64.b64encode(b"x" * 32).decode()}), encoding="utf-8"
    )
    with pytest.raises(KeyMismatchError):
        EmergencyCipher(key_path, 1)

    key_path.write_text(
        json.dumps({"1": base64.b64encode(b"short").decode()}), encoding="utf-8"
    )
    with pytest.raises(KeyMismatchError):
        EmergencyCipher(key_path, 1)


def test_encrypt_json_round_trip_and_checksum(tmp_path: Path) -> None:
    cipher = EmergencyCipher(_key_path(tmp_path), 1, create_if_missing=True)
    payload = {"message": "비상 저장", "count": 3, "nested": {"ok": True}}
    ciphertext, digest = cipher.encrypt_json(payload, "journal:message:1")

    assert isinstance(ciphertext, bytes)
    assert digest == hashlib.sha256(ciphertext).hexdigest()
    assert b"message" not in ciphertext
    assert cipher.decrypt_json(ciphertext, digest, "journal:message:1") == payload

    second_ciphertext, second_digest = cipher.encrypt_json(payload, "journal:message:1")
    assert second_ciphertext != ciphertext
    assert second_digest != digest


def test_decrypt_json_rejects_checksum_mismatch(tmp_path: Path) -> None:
    cipher = EmergencyCipher(_key_path(tmp_path), 1, create_if_missing=True)
    ciphertext, digest = cipher.encrypt_json({"value": 1}, "aad")
    with pytest.raises(CorruptionDetected):
        cipher.decrypt_json(ciphertext, "0" * 64, "aad")
    with pytest.raises(CorruptionDetected):
        cipher.decrypt_json(ciphertext, digest.upper(), "wrong-aad")


def test_decrypt_json_rejects_tampered_ciphertext(tmp_path: Path) -> None:
    cipher = EmergencyCipher(_key_path(tmp_path), 1, create_if_missing=True)
    ciphertext, _digest = cipher.encrypt_json({"value": 1}, "aad")
    tampered = ciphertext[:-1] + bytes([ciphertext[-1] ^ 0x01])
    tampered_digest = hashlib.sha256(tampered).hexdigest()
    with pytest.raises(CorruptionDetected):
        cipher.decrypt_json(tampered, tampered_digest, "aad")


def test_decrypt_json_rejects_wrong_key(tmp_path: Path) -> None:
    first = EmergencyCipher(
        _key_path(tmp_path, "first.json"), 1, create_if_missing=True
    )
    second = EmergencyCipher(
        _key_path(tmp_path, "second.json"), 1, create_if_missing=True
    )
    ciphertext, digest = first.encrypt_json({"value": 1}, "aad")
    with pytest.raises(CorruptionDetected):
        second.decrypt_json(ciphertext, digest, "aad")


def test_encrypt_json_requires_object_and_serializable_values(
    tmp_path: Path,
) -> None:
    cipher = EmergencyCipher(_key_path(tmp_path), 1, create_if_missing=True)
    with pytest.raises(TypeError):
        cipher.encrypt_json(
            ["not", "an", "object"],  # ty: ignore[invalid-argument-type]
            "aad",
        )
    with pytest.raises(EmergencyError):
        cipher.encrypt_json({"value": object()}, "aad")
