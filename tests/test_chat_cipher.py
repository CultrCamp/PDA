from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from pda_persistence.settings import ChatCipher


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
