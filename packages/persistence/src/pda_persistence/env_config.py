"""Environment and .env configuration loader for real PostgreSQL/Redis server runs."""

from __future__ import annotations

import json
import os
import secrets
from base64 import b64encode
from collections.abc import Mapping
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


def parse_dotenv(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines from a local .env file without mutating os.environ."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


def _split_list(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(item.strip() for item in value.split(",") if item.strip())


def validate_canonical_origin(value: str) -> str:
    parsed = urlsplit(value)
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("PDA_ORIGIN must be a canonical HTTPS origin") from None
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
        raise ValueError("PDA_ORIGIN must be a canonical HTTPS origin")
    return value


def validate_postgres_dsn(value: str) -> str:
    dsn = value.strip()
    if not dsn:
        raise ValueError("PDA_POSTGRES_DSN is required")
    if any(char.isspace() for char in dsn):
        raise ValueError("PDA_POSTGRES_DSN must not contain whitespace")
    parsed = urlsplit(dsn)
    if parsed.scheme not in ("postgresql", "postgres") or not parsed.hostname:
        raise ValueError("PDA_POSTGRES_DSN must be a PostgreSQL URL")
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("PDA_POSTGRES_DSN must be a PostgreSQL URL") from None
    return dsn


def validate_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError, ValueError:
        raise ValueError("PDA_TIMEZONE must be a valid IANA timezone") from None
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
        raise ValueError("PDA_REDIS_URL must be a redis:// URL") from None
    database = parsed.path.lstrip("/")
    if (
        parsed.scheme not in ("redis", "rediss")
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
        or (database and not database.isdigit())
    ):
        raise ValueError("PDA_REDIS_URL must be a redis:// URL")
    return cleaned


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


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
    mcp_timeout_seconds: PositiveFloat = 10.0
    mcp_max_concurrency: PositiveInt = 4
    mcp_schedules_ref: Path | None = None

    vapid_keys_ref: Path = Path("./deploy/.smoke-secrets/vapid-keys.json")
    vapid_subject: str = "mailto:owner@example.invalid"

    config_file: Path = Path("./deploy/config.yaml")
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

    @classmethod
    def from_mapping(cls, raw: Mapping[str, str]) -> ServerEnvConfig:
        def get(name: str, default: str | None = None) -> str | None:
            val = raw.get(name)
            if val is None or not val.strip():
                return default
            return val.strip()

        include_usage_raw = (get("PDA_LLM_INCLUDE_STREAM_USAGE", "1") or "1").lower()
        include_usage = include_usage_raw not in ("0", "false", "no")
        auth_mode_raw = get("PDA_AUTH_MODE", "enforce") or "enforce"
        auth_mode: Literal["enforce", "disabled"]
        if auth_mode_raw == "enforce":
            auth_mode = "enforce"
        elif auth_mode_raw == "disabled":
            auth_mode = "disabled"
        else:
            raise ValueError(f"Unsupported PDA_AUTH_MODE: {auth_mode_raw}")

        return cls(
            postgres_dsn=get("PDA_POSTGRES_DSN", "") or "",
            redis_url=get("PDA_REDIS_URL") or get("REDIS_URL"),
            redis_host=get("REDIS_HOST"),
            redis_port=int(get("REDIS_PORT", "6379") or "6379"),
            redis_username=get("REDIS_USERNAME"),
            redis_password=get("REDIS_PASSWORD"),
            redis_db=int(get("REDIS_DB", "0") or "0"),
            redis_key_prefix=get("REDIS_KEY_PREFIX", "") or "",
            redis_channel_prefix=get("REDIS_CHANNEL_PREFIX", "") or "",
            origin=get("PDA_ORIGIN", "https://localhost:9444")
            or "https://localhost:9444",
            auth_mode=auth_mode,
            timezone=get("PDA_TIMEZONE", "Asia/Seoul") or "Asia/Seoul",
            auth_idle_seconds=int(get("PDA_AUTH_IDLE_SECONDS", "1800") or "1800"),
            auth_absolute_seconds=int(
                get("PDA_AUTH_ABSOLUTE_SECONDS", "86400") or "86400"
            ),
            auth_challenge_seconds=int(
                get("PDA_AUTH_CHALLENGE_SECONDS", "120") or "120"
            ),
            auth_reauth_seconds=int(get("PDA_AUTH_REAUTH_SECONDS", "300") or "300"),
            auth_recovery_seconds=int(
                get("PDA_AUTH_RECOVERY_SECONDS", "2592000") or "2592000"
            ),
            chat_keys_ref=Path(
                get("PDA_CHAT_KEYS_REF", "./deploy/.smoke-secrets/chat-keys.json")
                or "./deploy/.smoke-secrets/chat-keys.json"
            ),
            active_key_version=int(get("PDA_ACTIVE_KEY_VERSION", "1") or "1"),
            provider_keys_ref=Path(
                get(
                    "PDA_PROVIDER_KEYS_REF",
                    "./deploy/.smoke-secrets/provider-keys.json",
                )
                or "./deploy/.smoke-secrets/provider-keys.json"
            ),
            provider_active_key_version=int(
                get("PDA_PROVIDER_ACTIVE_KEY_VERSION", "1") or "1"
            ),
            provider_slot_root=Path(
                get(
                    "PDA_PROVIDER_SLOT_ROOT",
                    "./deploy/.smoke-secrets/provider-slots",
                )
                or "./deploy/.smoke-secrets/provider-slots"
            ),
            llm_timeout_seconds=float(get("PDA_LLM_TIMEOUT_SECONDS", "60") or "60"),
            llm_connect_timeout_seconds=float(
                get("PDA_LLM_CONNECT_TIMEOUT_SECONDS", "10") or "10"
            ),
            llm_include_stream_usage=include_usage,
            tool_call_ttl=int(get("PDA_TOOL_CALL_TTL", "300") or "300"),
            tool_timeout_seconds=float(get("PDA_TOOL_TIMEOUT_SECONDS", "10") or "10"),
            ephemeral_ttl_seconds=int(
                get("PDA_EPHEMERAL_TTL_SECONDS", "1800") or "1800"
            ),
            mcp_http_allowlist=_split_list(get("PDA_MCP_HTTP_ALLOWLIST", "")),
            mcp_command_allowlist=_split_list(get("PDA_MCP_COMMAND_ALLOWLIST", "")),
            mcp_timeout_seconds=float(get("PDA_MCP_TIMEOUT_SECONDS", "10") or "10"),
            mcp_max_concurrency=int(get("PDA_MCP_MAX_CONCURRENCY", "4") or "4"),
            mcp_schedules_ref=Path(ref)
            if (ref := get("PDA_MCP_SCHEDULES_REF"))
            else None,
            vapid_keys_ref=Path(
                get("PDA_VAPID_KEYS_REF", "./deploy/.smoke-secrets/vapid-keys.json")
                or "./deploy/.smoke-secrets/vapid-keys.json"
            ),
            vapid_subject=get("PDA_VAPID_SUBJECT", "mailto:owner@example.invalid")
            or "mailto:owner@example.invalid",
            config_file=Path(
                get("PDA_CONFIG_FILE", "./deploy/config.yaml") or "./deploy/config.yaml"
            ),
            debug=_flag(get("PDA_DEBUG")),
        )

    @classmethod
    def load(cls, dotenv_path: Path = Path(".env")) -> ServerEnvConfig:
        merged = parse_dotenv(dotenv_path)
        for key, value in os.environ.items():
            merged[key] = value
        return cls.from_mapping(merged)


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
