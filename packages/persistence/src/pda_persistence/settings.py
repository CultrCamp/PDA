import json
from base64 import b64decode
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.keywrap import aes_key_unwrap, aes_key_wrap
from pydantic import BaseModel, ConfigDict, PositiveInt


class ChatSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1]
    owner_id: UUID
    postgres_ref: Path
    redis_ref: Path
    chat_keys_ref: Path
    active_key_version: PositiveInt
    gateway_slot_directory: Path
    owner_ref: Path | None = None
    origin: str | None = None

    @classmethod
    def read(cls, path: Path) -> ChatSettings:
        return cls.model_validate_json(path.read_bytes())


class ChatCipher:
    """Use one data key per record and wrap it with a versioned master key."""

    def __init__(self, keys: dict[int, bytes], active_version: int) -> None:
        if active_version not in keys or any(len(key) != 32 for key in keys.values()):
            raise ValueError("Invalid chat encryption key ring")
        self._keys = MappingProxyType(keys.copy())
        self._active_version = active_version

    @classmethod
    def read(cls, path: Path, active_version: int) -> ChatCipher:
        return cls(
            {
                int(version): b64decode(value, validate=True)
                for version, value in json.loads(path.read_bytes()).items()
            },
            active_version,
        )

    def encrypt(self, text: str, binding: bytes) -> tuple[bytes, int]:
        return self.encrypt_bytes(text.encode(), binding)

    def encrypt_bytes(self, data: bytes, binding: bytes) -> tuple[bytes, int]:
        from secrets import token_bytes

        data_key = AESGCM.generate_key(bit_length=256)
        nonce = token_bytes(12)
        version = self._active_version
        wrapped = aes_key_wrap(self._keys[version], data_key)
        encrypted = AESGCM(data_key).encrypt(nonce, data, binding)
        return wrapped + nonce + encrypted, version

    def decrypt(self, content: bytes, version: int, binding: bytes) -> str:
        return self.decrypt_bytes(content, version, binding).decode()

    def decrypt_bytes(self, content: bytes, version: int, binding: bytes) -> bytes:
        key = aes_key_unwrap(self._keys[version], content[:40])
        return AESGCM(key).decrypt(content[40:52], content[52:], binding)
