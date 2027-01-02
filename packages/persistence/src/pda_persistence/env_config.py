"""Server configuration model loaded from the install YAML (ADR-026)."""

from __future__ import annotations

import json
import os
import re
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
DEFAULT_LOCALE = "ko"
SUPPORTED_LOCALES = ("ko", "ja", "zh-CN", "zh-TW", "en")
DEFAULT_LOG_MAX_BYTES = 10 * 1024 * 1024
MIN_LOG_MAX_BYTES = 1024
MAX_LOG_MAX_BYTES = 1024 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 5
MAX_LOG_BACKUP_COUNT = 100
DEFAULT_LOG_MAX_FIELD_LENGTH = 2048
MIN_LOG_MAX_FIELD_LENGTH = 64
MAX_LOG_MAX_FIELD_LENGTH = 65536
DEFAULT_LOG_MAX_LINE_BYTES = 16384
MIN_LOG_MAX_LINE_BYTES = 256
MAX_LOG_MAX_LINE_BYTES = 1024 * 1024
MIN_LOG_RETENTION_DAYS = 1
MAX_LOG_RETENTION_DAYS = 3650
MAX_LOG_PATH_LENGTH = 4096
MAX_LOGGER_NAME_LENGTH = 128

LogLevelLiteral = Literal["trace", "debug", "info", "warning", "error"]

KNOWN_COMPONENT_LOGGERS = frozenset(
    {
        "api",
        "worker",
        "gateway",
        "tool",
        "provider",
        "speech",
        "memory",
        "emotion",
        "personality",
        "notification",
        "audit",
        "config",
        "pda_api",
        "pda_worker",
        "pda_agent_runtime",
        "pda_providers",
        "pda_persistence",
        "pda_security",
        "pda_memory",
        "pda_emotion",
        "pda_notifications",
        "pda_speech",
        "pda_scheduler",
        "pda_request_queue",
        "pda_logging",
        "uvicorn",
        "uvicorn.error",
        "uvicorn.access",
    }
)

KNOWN_THIRD_PARTY_LOGGERS = frozenset(
    {
        "aiosqlite",
        "httpx",
        "httpcore",
        "uvicorn",
        "uvicorn.error",
        "uvicorn.access",
        "asyncio",
        "sqlalchemy",
        "psycopg",
        "redis",
        "mcp",
        "watchfiles",
        "websockets",
    }
)

_PDA_SUB_LOGGER_PATTERN = re.compile(r"^pda_[a-z0-9_]+(?:\.[a-z0-9_]+)*$")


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


def validate_locale(value: str) -> str:
    cleaned = value.strip()
    if cleaned not in SUPPORTED_LOCALES:
        raise ValueError("locale must be one of the supported locales")
    return cleaned


def validate_log_path(value: str) -> str:
    if not value.strip():
        raise ValueError("log path must not be empty")
    if len(value) > MAX_LOG_PATH_LENGTH:
        raise ValueError("log path is too long")
    if any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in value):
        raise ValueError("log path must not contain control characters")
    return value


def _is_valid_component_logger(name: str) -> bool:
    if name in KNOWN_COMPONENT_LOGGERS:
        return True
    return (
        len(name) <= MAX_LOGGER_NAME_LENGTH
        and _PDA_SUB_LOGGER_PATTERN.fullmatch(name) is not None
    )


class ServerLoggingConfig(BaseModel):
    """Nested ``server.logging`` configuration (ADR-046, LOG-11)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    level: LogLevelLiteral = "info"
    component_levels: dict[str, LogLevelLiteral] = Field(default_factory=dict)
    third_party_levels: dict[str, LogLevelLiteral] = Field(default_factory=dict)
    format: Literal["console", "json"] = "console"
    timestamp_format: Literal["iso8601"] = "iso8601"
    timezone: str | None = None
    file: str | None = None
    max_bytes: Annotated[int, Field(ge=MIN_LOG_MAX_BYTES, le=MAX_LOG_MAX_BYTES)] = (
        DEFAULT_LOG_MAX_BYTES
    )
    backup_count: Annotated[int, Field(ge=0, le=MAX_LOG_BACKUP_COUNT)] = (
        DEFAULT_LOG_BACKUP_COUNT
    )
    retention_days: (
        Annotated[int, Field(ge=MIN_LOG_RETENTION_DAYS, le=MAX_LOG_RETENTION_DAYS)]
        | None
    ) = None
    max_field_length: Annotated[
        int, Field(ge=MIN_LOG_MAX_FIELD_LENGTH, le=MAX_LOG_MAX_FIELD_LENGTH)
    ] = DEFAULT_LOG_MAX_FIELD_LENGTH
    max_line_bytes: Annotated[
        int, Field(ge=MIN_LOG_MAX_LINE_BYTES, le=MAX_LOG_MAX_LINE_BYTES)
    ] = DEFAULT_LOG_MAX_LINE_BYTES
    sampling: Literal["off"] | Annotated[float, Field(ge=0.0, le=1.0)] = "off"

    chat_logging: bool = False
    log_user_messages: bool = False
    log_assistant_responses: bool = False
    log_tool_io: bool = False
    tool_io_scope: Literal["off", "args", "result", "both"] = "off"
    log_raw_model_jsonc: bool = False
    log_stream_frames: bool = False
    log_network_metadata: bool = False
    content_file: str | None = None

    @field_validator("level", mode="before")
    @classmethod
    def _normalize_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("component_levels", "third_party_levels", mode="before")
    @classmethod
    def _normalize_level_map(cls, value: object) -> object:
        if isinstance(value, dict):
            return {
                key: item.strip().lower() if isinstance(item, str) else item
                for key, item in value.items()
            }
        return value

    @field_validator("component_levels")
    @classmethod
    def _validate_component_levels(
        cls, value: dict[str, LogLevelLiteral]
    ) -> dict[str, LogLevelLiteral]:
        for name in value:
            if not _is_valid_component_logger(name):
                raise ValueError(f"unknown component logger: {name}")
        return value

    @field_validator("third_party_levels")
    @classmethod
    def _validate_third_party_levels(
        cls, value: dict[str, LogLevelLiteral]
    ) -> dict[str, LogLevelLiteral]:
        for name in value:
            if name not in KNOWN_THIRD_PARTY_LOGGERS:
                raise ValueError(f"unknown third-party logger: {name}")
        return value

    @field_validator("sampling", mode="before")
    @classmethod
    def _reject_boolean_sampling(cls, value: object) -> object:
        if isinstance(value, bool):
            # Pydantic converts ValueError into ValidationError; TypeError is not caught.
            raise ValueError(  # noqa: TRY004
                "sampling must be 'off' or a number between 0.0 and 1.0"
            )
        return value

    @field_validator("timezone")
    @classmethod
    def _validate_logging_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_timezone(value)

    @field_validator("file", "content_file")
    @classmethod
    def _validate_logging_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_log_path(value)


def validate_watchdog_heartbeat_url(value: str) -> str:
    """Return ``value`` when it is an https URL without embedded credentials."""
    if any(character.isspace() for character in value):
        raise ValueError("watchdog.heartbeat_url must use https://")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.hostname is None:
        raise ValueError("watchdog.heartbeat_url must use https://")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("watchdog.heartbeat_url must not include credentials")
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("watchdog.heartbeat_url has an invalid port") from None
    return value


class WatchdogConfig(BaseModel):
    """Nested ``server.watchdog`` configuration for the external heartbeat emitter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    heartbeat_url: str | None = None
    instance_id: str = Field(default="pda-assistant", pattern=r"^[a-zA-Z0-9._-]{1,64}$")
    heartbeat_interval_seconds: PositiveInt = 60
    heartbeat_secret_ref: Path | None = None
    sequence_file: Path = Path("./deploy/.smoke-secrets/watchdog-sequence.json")

    @field_validator("heartbeat_url")
    @classmethod
    def _validate_heartbeat_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_watchdog_heartbeat_url(value)

    @model_validator(mode="after")
    def _validate_enabled(self) -> WatchdogConfig:
        if not self.enabled:
            return self
        if self.heartbeat_url is None:
            raise ValueError("watchdog.heartbeat_url is required when enabled")
        if self.heartbeat_secret_ref is None:
            raise ValueError("watchdog.heartbeat_secret_ref is required when enabled")
        return self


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
    locale: str = DEFAULT_LOCALE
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

    # Issue #39: external watchdog heartbeat emitter settings. Absent by
    # default so existing install YAML parses and renders unchanged.
    watchdog: WatchdogConfig | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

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
    # Nested logging configuration (ADR-046, LOG-11). Legacy top-level logging
    # keys remain accepted until the LOG-12 boot migration moves them here.
    # ``None`` distinguishes an absent ``server.logging`` section from an
    # explicit one so serialization never emits contradictory defaults next to
    # legacy keys (§6/§7 precedence).
    logging: ServerLoggingConfig | None = None

    context_capture_step_max_bytes: Annotated[
        int, Field(ge=MIN_CAPTURE_MAX_BYTES, le=MAX_CAPTURE_MAX_BYTES)
    ] = DEFAULT_CAPTURE_STEP_MAX_BYTES
    context_capture_total_max_bytes: Annotated[
        int, Field(ge=MIN_CAPTURE_MAX_BYTES, le=MAX_CAPTURE_MAX_BYTES)
    ] = DEFAULT_CAPTURE_TOTAL_MAX_BYTES

    @property
    def resolved_logging(self) -> ServerLoggingConfig:
        """Return the nested logging config or §6 defaults when absent."""
        return self.logging or ServerLoggingConfig()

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

    @field_validator("locale")
    @classmethod
    def _validate_locale(cls, value: str) -> str:
        return validate_locale(value)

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
