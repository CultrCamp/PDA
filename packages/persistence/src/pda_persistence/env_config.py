"""Server configuration model loaded from the install YAML (ADR-026)."""

from __future__ import annotations

import json
import os
import secrets
from base64 import b64encode
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    PositiveFloat,
    PositiveInt,
    field_validator,
    model_validator,
)
from redis.asyncio import Redis

from pda_persistence.settings import ChatCipher


def validate_canonical_origin(value: str) -> str:
    parsed = urlsplit(value)
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("origin must be a canonical HTTPS origin") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
        or value != f"https://{parsed.netloc.lower()}"
    ):
        raise ValueError("origin must be a canonical HTTPS origin")
    return value


def validate_postgres_dsn(value: str) -> str:
    dsn = value.strip()
    if not dsn:
        raise ValueError("postgres_dsn is required")
    if any(char.isspace() for char in dsn):
        raise ValueError("postgres_dsn must not contain whitespace")
    parsed = urlsplit(dsn)
    if parsed.scheme not in ("postgresql", "postgres") or not parsed.hostname:
        raise ValueError("postgres_dsn must be a PostgreSQL URL")
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("postgres_dsn must be a PostgreSQL URL") from None
    return dsn


def validate_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError, ValueError:
        raise ValueError("timezone must be a valid IANA timezone") from None
    return value


def validate_redis_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("redis_url must be a redis:// URL") from None
    database = parsed.path.lstrip("/")
    if (
        parsed.scheme not in ("redis", "rediss")
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
        or (database and not database.isdigit())
    ):
        raise ValueError("redis_url must be a redis:// URL")
    return cleaned


class ServerEnvConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    postgres_dsn: str
    redis_url: str | None = None
    redis_host: str | None = None
    redis_port: PositiveInt = 6379
    redis_username: str | None = None
    redis_password: str | None = None
    redis_db: int = 0
    redis_key_prefix: str = ""
    redis_channel_prefix: str = ""

    origin: str = "https://localhost:9444"
    auth_mode: Literal["enforce", "disabled"] = "enforce"
    timezone: str = "Asia/Seoul"
    auth_idle_seconds: PositiveInt = 1800
    auth_absolute_seconds: PositiveInt = 86400
    auth_challenge_seconds: PositiveInt = 120
    auth_reauth_seconds: PositiveInt = 300
    auth_recovery_seconds: PositiveInt = 2592000

    chat_keys_ref: Path = Path("./deploy/.smoke-secrets/chat-keys.json")
    active_key_version: PositiveInt = 1
    provider_keys_ref: Path = Path("./deploy/.smoke-secrets/provider-keys.json")
    provider_active_key_version: PositiveInt = 1

    provider_slot_root: Path = Path("./deploy/.smoke-secrets/provider-slots")
    llm_timeout_seconds: PositiveFloat = 60.0
    llm_connect_timeout_seconds: PositiveFloat = 10.0
    llm_include_stream_usage: bool = True

    tool_call_ttl: PositiveInt = 300
    tool_timeout_seconds: PositiveFloat = 10.0
    ephemeral_ttl_seconds: PositiveInt = 1800

    # ADR-016: fail-closed allowlists for data-source MCP transports.
    mcp_http_allowlist: tuple[str, ...] = ()
    mcp_command_allowlist: tuple[str, ...] = ()
    mcp_cwd_allowlist: tuple[str, ...] = ()
    mcp_timeout_seconds: PositiveFloat = 10.0
    mcp_max_concurrency: PositiveInt = 4
    mcp_schedules_ref: Path | None = None

    vapid_keys_ref: Path = Path("./deploy/.smoke-secrets/vapid-keys.json")
    vapid_subject: str = "mailto:owner@example.invalid"

    chat_logging: bool = False
    debug: bool = False

    @field_validator("origin")
    @classmethod
    def _validate_origin(cls, value: str) -> str:
        return validate_canonical_origin(value)

    @field_validator("postgres_dsn")
    @classmethod
    def _validate_postgres(cls, value: str) -> str:
        return validate_postgres_dsn(value)

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        return validate_timezone(value)

    @field_validator("redis_url")
    @classmethod
    def _validate_redis(cls, value: str | None) -> str | None:
        return validate_redis_url(value)

    @model_validator(mode="after")
    def _validate(self) -> ServerEnvConfig:
        if self.redis_db < 0:
            raise ValueError("REDIS_DB must be >= 0")
        return self


def build_redis_client(config: ServerEnvConfig) -> Redis | None:
    if config.redis_url:
        return Redis.from_url(
            config.redis_url,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    if config.redis_host:
        return Redis(
            host=config.redis_host,
            port=config.redis_port,
            username=config.redis_username,
            password=config.redis_password,
            db=config.redis_db,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    return None


def ensure_vapid_keys(path: Path):
    """Read an existing VAPID key pair or create one atomically with 0o600 permissions."""
    import base64
    from json import loads

    from pda_notifications.webpush import VapidKeys, generate_vapid_keys

    if path.is_file():
        raw = loads(path.read_bytes())
        private = base64.urlsafe_b64decode(
            raw["private_key"] + "=" * (-len(raw["private_key"]) % 4)
        )
        public = base64.urlsafe_b64decode(
            raw["public_key"] + "=" * (-len(raw["public_key"]) % 4)
        )
        return VapidKeys.from_private_bytes(private, public)
    keys = generate_vapid_keys()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "private_key": base64.urlsafe_b64encode(keys.private_key_bytes())
            .rstrip(b"=")
            .decode("ascii"),
            "public_key": base64.urlsafe_b64encode(keys.public_key)
            .rstrip(b"=")
            .decode("ascii"),
        }
    )
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        pass
    finally:
        if fd >= 0:
            os.close(fd)
    return ensure_vapid_keys(path)


def ensure_key_ring(path: Path, active_version: int) -> ChatCipher:
    """Read an existing AEAD key ring or create one atomically with 0o600 permissions."""
    if path.is_file():
        return ChatCipher.read(path, active_version)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {str(active_version): b64encode(secrets.token_bytes(32)).decode("ascii")}
    )
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        pass
    finally:
        if fd >= 0:
            os.close(fd)
    return ChatCipher.read(path, active_version)
