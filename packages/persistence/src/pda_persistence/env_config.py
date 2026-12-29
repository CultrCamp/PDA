"""Server configuration model loaded from the install YAML (ADR-026)."""

from __future__ import annotations

import json
import os
import secrets
from base64 import b64encode
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    StringConstraints,
    field_validator,
    model_validator,
)
from redis.asyncio import Redis

from pda_notifications.channels.config import NotificationsConfig
from pda_persistence.capture_limits import (
    DEFAULT_CAPTURE_STEP_MAX_BYTES,
    DEFAULT_CAPTURE_TOTAL_MAX_BYTES,
    MAX_CAPTURE_MAX_BYTES,
    MIN_CAPTURE_MAX_BYTES,
)
from pda_persistence.settings import ChatCipher

DEFAULT_ORIGIN = "https://localhost:9444"
DEFAULT_TIMEZONE = "Asia/Seoul"
MAX_TIMEZONE_LENGTH = 64
DEFAULT_LOG_MAX_BYTES = 10 * 1024 * 1024
MIN_LOG_MAX_BYTES = 1024
MAX_LOG_MAX_BYTES = 1024 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 5
MAX_LOG_BACKUP_COUNT = 100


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


def validate_connection_host(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("host is required")
    if any(char.isspace() for char in cleaned) or any(
        char in cleaned for char in "/@?#"
    ):
        raise ValueError("host is invalid")
    return cleaned


def validate_timezone(value: str) -> str:
    cleaned = value.strip()
    if (
        not cleaned
        or len(cleaned) > MAX_TIMEZONE_LENGTH
        or cleaned[0] in {"+", "-"}
        or ".." in cleaned
        or "\\" in cleaned
        or cleaned.startswith("/")
        or cleaned.endswith("/")
        or any(
            char.isspace() or ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F
            for char in cleaned
        )
    ):
        raise ValueError("timezone must be a valid IANA timezone")
    try:
        ZoneInfo(cleaned)
    except ZoneInfoNotFoundError, ValueError:
        raise ValueError("timezone must be a valid IANA timezone") from None
    return cleaned


class ServerEnvConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    postgres_host: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
    ]
    postgres_port: Annotated[int, Field(ge=1, le=65535)] = 5432
    postgres_database: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
    ]
    postgres_username: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
    ]
    postgres_password: Annotated[str, Field(max_length=1024)] | None = None
    postgres_sslmode: (
        Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]
        | None
    ) = None

    redis_host: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
        ]
        | None
    ) = None
    redis_port: Annotated[int, Field(ge=1, le=65535)] = 6379
    redis_username: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] | None
    ) = None
    redis_password: Annotated[str, Field(max_length=1024)] | None = None
    redis_db: Annotated[int, Field(ge=0, le=65535)] = 0
    redis_tls: bool = False
    redis_key_prefix: str = ""
    redis_channel_prefix: str = ""

    origin: str = DEFAULT_ORIGIN
    auth_mode: Literal["enforce", "disabled"] = "enforce"
    timezone: str = DEFAULT_TIMEZONE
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
    # Explicit opt-in for private/LAN decision provider and MCP HTTP endpoints.
    # Default remains fail-closed (private-network destinations are blocked).
    allow_private_network: bool = False

    tool_call_ttl: PositiveInt = 300
    tool_timeout_seconds: PositiveFloat = 10.0
    ephemeral_ttl_seconds: PositiveInt = 1800

    # ADR-016/ADR-030/ADR-039: fail-closed sandbox allowlists for STDIO MCP.
    # MCP HTTP endpoints use HTTPS + SSRF destination validation instead.
    mcp_command_allowlist: tuple[str, ...] = ()
    mcp_cwd_allowlist: tuple[str, ...] = ()
    mcp_timeout_seconds: PositiveFloat = 10.0
    mcp_max_concurrency: PositiveInt = 4
    mcp_schedules_ref: Path | None = None
    mcp_schedule_data_dir: Path = Path("./deploy/.smoke-secrets/schedule")

    vapid_keys_ref: Path = Path("./deploy/.smoke-secrets/vapid-keys.json")
    vapid_subject: str = "mailto:owner@example.invalid"

    notifications: NotificationsConfig | None = None

    capture_retention_default_days: PositiveInt = 7
    capture_retention_min_days: PositiveInt = 1
    capture_retention_max_days: PositiveInt = 30

    chat_logging: bool = False
    debug: bool = False
    log_file: Path | None = None
    log_max_bytes: Annotated[int, Field(ge=MIN_LOG_MAX_BYTES, le=MAX_LOG_MAX_BYTES)] = (
        DEFAULT_LOG_MAX_BYTES
    )
    log_backup_count: Annotated[int, Field(ge=0, le=MAX_LOG_BACKUP_COUNT)] = (
        DEFAULT_LOG_BACKUP_COUNT
    )

    context_capture_step_max_bytes: Annotated[
        int, Field(ge=MIN_CAPTURE_MAX_BYTES, le=MAX_CAPTURE_MAX_BYTES)
    ] = DEFAULT_CAPTURE_STEP_MAX_BYTES
    context_capture_total_max_bytes: Annotated[
        int, Field(ge=MIN_CAPTURE_MAX_BYTES, le=MAX_CAPTURE_MAX_BYTES)
    ] = DEFAULT_CAPTURE_TOTAL_MAX_BYTES

    @property
    def postgres_dsn(self) -> str:
        """Build the internal PostgreSQL URL from the individual connection fields."""
        auth = quote(self.postgres_username, safe="")
        if self.postgres_password:
            auth = f"{auth}:{quote(self.postgres_password, safe='')}"
        host = self.postgres_host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        dsn = (
            f"postgresql://{auth}@{host}:{self.postgres_port}/"
            f"{quote(self.postgres_database, safe='')}"
        )
        if self.postgres_sslmode:
            dsn = f"{dsn}?sslmode={self.postgres_sslmode}"
        return dsn

    @field_validator("origin")
    @classmethod
    def _validate_origin(cls, value: str) -> str:
        return validate_canonical_origin(value)

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        return validate_timezone(value)

    @field_validator("postgres_host", "redis_host")
    @classmethod
    def _validate_host(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_connection_host(value)

    @field_validator("postgres_password", "redis_password", "redis_username")
    @classmethod
    def _empty_to_none(cls, value: str | None) -> str | None:
        return value or None

    @field_validator("log_file", mode="before")
    @classmethod
    def _blank_log_file_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate(self) -> ServerEnvConfig:
        if self.redis_host is None and (
            self.redis_username is not None
            or self.redis_password is not None
            or self.redis_tls
        ):
            raise ValueError(
                "redis_username, redis_password and redis_tls require redis_host"
            )
        if self.context_capture_step_max_bytes > self.context_capture_total_max_bytes:
            raise ValueError(
                "context_capture_step_max_bytes must not exceed "
                "context_capture_total_max_bytes"
            )
        if not (
            self.capture_retention_min_days
            <= self.capture_retention_default_days
            <= self.capture_retention_max_days
        ):
            raise ValueError(
                "capture_retention_min_days must be <= "
                "capture_retention_default_days <= capture_retention_max_days"
            )
        return self


def build_redis_client(config: ServerEnvConfig) -> Redis | None:
    if config.redis_host:
        return Redis(
            host=config.redis_host,
            port=config.redis_port,
            username=config.redis_username,
            password=config.redis_password,
            db=config.redis_db,
            ssl=config.redis_tls,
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
