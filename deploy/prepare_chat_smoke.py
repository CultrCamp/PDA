"""Generate disposable local Compose settings and fixture secret files."""

import json
from base64 import b64encode
from pathlib import Path
from secrets import token_bytes, token_urlsafe
from uuid import uuid4


def main() -> None:
    directory = Path(__file__).resolve().parent / ".smoke-secrets"
    directory.mkdir(exist_ok=False)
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
        (directory / name).write_text(value, encoding="utf-8")


if __name__ == "__main__":
    main()
