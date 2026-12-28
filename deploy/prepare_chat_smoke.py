"""Generate disposable local Compose settings and fixture secret files."""

import json
import os
from base64 import b64encode
from pathlib import Path
from secrets import token_bytes, token_urlsafe
from uuid import uuid4


def prepare(directory: Path) -> None:
    directory.mkdir(mode=0o700, exist_ok=False)
    if os.name != "nt":
        os.chmod(directory, 0o700)
    password = token_urlsafe(32)
    settings = {
        "schema_version": 1,
        "owner_id": str(uuid4()),
        "postgres_ref": "/run/smoke/postgres-url",
        "redis_ref": "/run/smoke/redis-url",
        "chat_keys_ref": "/run/smoke/keys.json",
        "active_key_version": 1,
        "gateway_slot_directory": "/state/chat-slot",
        "owner_ref": "/run/smoke/owner-password",
        "origin": "http://localhost:8080",
    }
    for name, value in {
        "postgres-password": password,
        "postgres-url": f"postgresql://smoke:{password}@postgres:5432/smoke",
        "redis-url": "redis://redis:6379/0",
        "keys.json": json.dumps({"1": b64encode(token_bytes(32)).decode()}),
        "owner-password": token_urlsafe(24),
        "chat.json": json.dumps(settings),
    }.items():
        _write_secret(directory / name, value)


def _write_secret(path: Path, value: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = -1
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if os.name != "nt":
        os.chmod(path, 0o600)


def main() -> None:
    directory = Path(__file__).resolve().parent / ".smoke-secrets"
    prepare(directory)


if __name__ == "__main__":
    main()
