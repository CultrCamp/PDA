from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError

from pda_persistence.settings import ChatCipher, ChatSettings


def test_chat_envelopes_bind_to_records_and_read_across_key_rotation() -> None:
    keys = {version: AESGCM.generate_key(bit_length=256) for version in (1, 2)}
    record_id = uuid4()
    text = "합성 대화 원문"
    older, older_version = ChatCipher(keys, 1).encrypt(text, record_id.bytes)
    cipher = ChatCipher(keys, 2)
    newer, newer_version = cipher.encrypt(text, record_id.bytes)
    assert (older_version, newer_version) == (1, 2)
    assert text.encode() not in older and text.encode() not in newer
    assert cipher.decrypt(older, older_version, record_id.bytes) == text
    assert cipher.decrypt(newer, newer_version, record_id.bytes) == text
    with pytest.raises(InvalidTag):
        cipher.decrypt(older, older_version, uuid4().bytes)


def test_chat_settings_schema_validates_version_and_forbids_inline_secrets(
    tmp_path: Path,
) -> None:
    config = tmp_path / "chat.json"
    config.write_text(
        f'{{"schema_version": 1, "owner_id": "{uuid4()}", '
        '"postgres_ref": "/run/secrets/pg", "redis_ref": "/run/secrets/redis", '
        '"chat_keys_ref": "/run/secrets/keys.json", "active_key_version": 1, '
        '"gateway_slot_directory": "/state/slot"}',
        encoding="utf-8",
    )
    settings = ChatSettings.read(config)
    assert settings.schema_version == 1
    assert settings.active_key_version == 1

    with pytest.raises(ValidationError):
        ChatSettings.model_validate(
            {**settings.model_dump(), "postgres_password": "inline-secret"}
        )

    with pytest.raises(ValidationError):
        ChatSettings.model_validate({**settings.model_dump(), "schema_version": 2})

    with pytest.raises(ValueError):
        ChatCipher({1: b"too-short"}, 1)

    with pytest.raises(ValueError):
        ChatCipher({1: AESGCM.generate_key(bit_length=256)}, 2)
