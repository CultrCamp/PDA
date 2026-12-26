"""Channel configuration, routing, allowlist, and task models (FR-18, #21)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Literal, cast
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from pda_notifications.policy import SEVERITIES, Severity

type ChannelKind = Literal["smtp", "webhook", "mqtt"]
type ChannelConfig = SmtpChannelConfig | WebhookChannelConfig | MqttChannelConfig
type DeliveryTaskChannel = Literal["push", "smtp", "webhook", "mqtt"]
type DeliveryTaskState = Literal[
    "pending", "retry_wait", "leased", "sent", "failed", "unknown"
]

CHANNEL_KINDS: tuple[ChannelKind, ...] = ("smtp", "webhook", "mqtt")

_EMAIL_LOCAL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
_EMAIL_DOMAIN_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
_FORBIDDEN_HEADER_NAMES = frozenset(
    {
        "host",
        "content-length",
        "content-type",
        "transfer-encoding",
        "connection",
        "idempotency-key",
        "user-agent",
        "authorization",
        "x-pda-notification-id",
    }
)
_MQTT_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class NotificationChannelConflict(Exception):
    """A versioned notification channel conflicted with stored state."""


class NotificationChannelNotConfigured(Exception):
    """The requested notification channel is not configured."""


def normalize_channel_host(value: str) -> str:
    """Normalize a channel hostname; an empty value means "not configured"."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    cleaned = cleaned.lower().rstrip(".")
    if not cleaned or len(cleaned) > 253:
        raise ValueError("invalid host")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("invalid host")
    if any(ch in cleaned for ch in "/@?#\\"):
        raise ValueError("invalid host")
    if "%" in cleaned:
        raise ValueError("invalid host")
    return cleaned


def normalize_email_address(value: str) -> str:
    """Normalize a single mailbox address (lowercase, no display name or list)."""
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 320:
        raise ValueError("invalid email address")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("invalid email address")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("invalid email address")
    if any(ch in cleaned for ch in ',;<>"\\()[]'):
        raise ValueError("invalid email address")
    if cleaned.count("@") != 1:
        raise ValueError("invalid email address")
    local, domain = cleaned.split("@", 1)
    if not local or len(local) > 64 or not _EMAIL_LOCAL_RE.match(local):
        raise ValueError("invalid email address")
    if local.startswith(".") or local.endswith(".") or ".." in local:
        raise ValueError("invalid email address")
    if (
        not domain
        or len(domain) > 253
        or domain.startswith(".")
        or domain.endswith(".")
    ):
        raise ValueError("invalid email address")
    if ".." in domain:
        raise ValueError("invalid email address")
    labels = domain.split(".")
    if any(not _EMAIL_DOMAIN_LABEL_RE.match(label) for label in labels):
        raise ValueError("invalid email address")
    return f"{local}@{domain}".lower()


def validate_mqtt_topic(value: str) -> str:
    """Validate an MQTT 3.1.1 publish topic filter-free topic name."""
    if value == "":
        return ""
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("invalid MQTT topic") from None
    if len(encoded) > 65535:
        raise ValueError("MQTT topic is too long")
    if value.startswith("$"):
        raise ValueError("MQTT topic must not start with '$'")
    if "+" in value or "#" in value:
        raise ValueError("MQTT topic must not contain wildcards")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("MQTT topic contains control characters")
    if "\ufeff" in value or "\ufffd" in value:
        raise ValueError("MQTT topic contains forbidden Unicode characters")
    return value


def validate_webhook_url_structure(
    url: str, *, allow_private_network: bool = False
) -> str:
    """Static (non-DNS) webhook URL validation; SSRF checks run at send time."""
    cleaned = url.strip()
    if not cleaned:
        return ""
    if len(cleaned) > 2048:
        raise ValueError("webhook url is too long")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("webhook url contains invalid characters")
    if "\\" in cleaned:
        raise ValueError("webhook url contains invalid characters")
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        raise ValueError("webhook url is invalid") from None
    scheme = parts.scheme.lower()
    if scheme not in {"https", "http"}:
        raise ValueError("webhook url must use https")
    if scheme == "http" and not allow_private_network:
        raise ValueError("webhook url must use https")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("webhook url must not contain credentials")
    if parts.query or "?" in cleaned:
        raise ValueError("webhook url must not contain a query")
    if parts.fragment or "#" in cleaned:
        raise ValueError("webhook url must not contain a fragment")
    hostname = parts.hostname
    if not hostname:
        raise ValueError("webhook url must include a hostname")
    if any(ord(ch) > 0x7E for ch in hostname):
        raise ValueError("webhook hostname must be ASCII")
    normalize_channel_host(hostname)
    try:
        _ = parts.port
    except ValueError:
        raise ValueError("webhook url contains an invalid port") from None
    return cleaned


def _normalize_optional_text(value: str | None, *, max_length: int = 320) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ValueError("value is too long")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("value contains control characters")
    return cleaned


class _ChannelBase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    allow_private_network: bool = False
    include_summary: bool = False


class SmtpChannelConfig(_ChannelBase):
    host: str = ""
    port: int = Field(default=587, ge=1, le=65535)
    tls: bool = True
    from_address: str | None = None
    username: str | None = None

    @field_validator("host")
    @classmethod
    def _validate_host(cls, value: str) -> str:
        return normalize_channel_host(value)

    @field_validator("from_address")
    @classmethod
    def _validate_from_address(cls, value: str | None) -> str | None:
        cleaned = _normalize_optional_text(value)
        if cleaned is None:
            return None
        return normalize_email_address(cleaned)

    @field_validator("username")
    @classmethod
    def _validate_username(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value)


class WebhookChannelConfig(_ChannelBase):
    url: str = ""
    auth_type: Literal["none", "bearer", "header"] = "none"
    header_name: str | None = None

    @model_validator(mode="after")
    def _validate_webhook(self) -> WebhookChannelConfig:
        if self.url:
            object.__setattr__(
                self,
                "url",
                validate_webhook_url_structure(
                    self.url, allow_private_network=self.allow_private_network
                ),
            )
        if self.auth_type == "header":
            if not self.header_name or not _HEADER_NAME_RE.match(self.header_name):
                raise ValueError("header auth requires a safe header_name")
            if self.header_name.lower() in _FORBIDDEN_HEADER_NAMES:
                raise ValueError("header_name is reserved")
        elif self.header_name is not None:
            raise ValueError("header_name is only allowed with header auth")
        return self


class MqttChannelConfig(_ChannelBase):
    host: str = ""
    port: int = Field(default=8883, ge=1, le=65535)
    tls: bool = True
    topic: str = ""
    qos: Literal[0, 1] = 1
    retain: bool = False
    client_id: str | None = None
    username: str | None = None

    @field_validator("host")
    @classmethod
    def _validate_host(cls, value: str) -> str:
        return normalize_channel_host(value)

    @field_validator("topic")
    @classmethod
    def _validate_topic(cls, value: str) -> str:
        return validate_mqtt_topic(value)

    @field_validator("client_id")
    @classmethod
    def _validate_client_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > 128 or not _MQTT_CLIENT_ID_RE.match(cleaned):
            raise ValueError("invalid MQTT client_id")
        return cleaned

    @field_validator("username")
    @classmethod
    def _validate_username(cls, value: str | None) -> str | None:
        return _normalize_optional_text(value, max_length=256)


def _validate_secret_value(value: str | None) -> str | None:
    if value is None:
        return None
    if value == "":
        return None
    if len(value) > 1024:
        raise ValueError("secret is too long")
    if "\x00" in value:
        raise ValueError("secret contains forbidden characters")
    return value


class SmtpSeedConfig(SmtpChannelConfig):
    """Install-YAML seed for SMTP; the password is write-only."""

    password: str | None = Field(default=None, repr=False, exclude=True)

    @field_validator("password")
    @classmethod
    def _validate_password(cls, value: str | None) -> str | None:
        return _validate_secret_value(value)


class WebhookSeedConfig(WebhookChannelConfig):
    """Install-YAML seed for webhook; the secret is write-only."""

    secret: str | None = Field(default=None, repr=False, exclude=True)

    @field_validator("secret")
    @classmethod
    def _validate_secret(cls, value: str | None) -> str | None:
        return _validate_secret_value(value)


class MqttSeedConfig(MqttChannelConfig):
    """Install-YAML seed for MQTT; the password is write-only."""

    password: str | None = Field(default=None, repr=False, exclude=True)

    @field_validator("password")
    @classmethod
    def _validate_password(cls, value: str | None) -> str | None:
        return _validate_secret_value(value)


def channel_is_configured(config: ChannelConfig) -> bool:
    if isinstance(config, SmtpChannelConfig):
        return bool(config.host and (config.from_address or config.username))
    if isinstance(config, WebhookChannelConfig):
        return bool(config.url)
    if isinstance(config, MqttChannelConfig):
        return bool(config.host and config.topic)
    return False


class NotificationChannelRecord(BaseModel):
    """Public channel view; never carries plaintext secret material."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    owner_id: UUID
    kind: ChannelKind
    enabled: bool
    configured: bool
    config: ChannelConfig
    has_secret: bool
    version: int
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def _validate_kind_matches_config(self) -> NotificationChannelRecord:
        expected = {
            "smtp": SmtpChannelConfig,
            "webhook": WebhookChannelConfig,
            "mqtt": MqttChannelConfig,
        }[self.kind]
        if not isinstance(self.config, expected):
            raise ValueError("channel config does not match kind")  # noqa: TRY004
        return self


def _empty_channel_map() -> dict[Severity, tuple[ChannelKind, ...]]:
    return {severity: () for severity in SEVERITIES}


def _default_fallback_map() -> dict[Severity, tuple[ChannelKind, ...]]:
    all_channels: tuple[ChannelKind, ...] = ("smtp", "webhook", "mqtt")
    return {
        "CRITICAL": all_channels,
        "HIGH": all_channels,
        "NORMAL": all_channels,
        "LOW": (),
        "SILENT": (),
    }


def _normalize_channel_map(value: object) -> dict[Severity, tuple[ChannelKind, ...]]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(  # noqa: TRY004
            "channel routing must be a mapping of severity to channels"
        )
    normalized: dict[Severity, tuple[ChannelKind, ...]] = {}
    for raw_severity, raw_channels in value.items():
        severity = str(raw_severity).upper()
        if severity not in SEVERITIES:
            raise ValueError(f"unknown severity: {severity}")
        if isinstance(raw_channels, str):
            channels: tuple[str, ...] = (raw_channels,)
        elif isinstance(raw_channels, (list, tuple, set, frozenset)):
            channels = tuple(str(item) for item in raw_channels)
        else:
            raise ValueError(  # noqa: TRY004
                "channel list must be a collection of channel kinds"
            )
        for channel in channels:
            if channel not in CHANNEL_KINDS:
                raise ValueError(f"unknown channel kind: {channel}")
        if len(set(channels)) != len(channels):
            raise ValueError("duplicate channel in routing")
        normalized[severity] = cast(tuple[ChannelKind, ...], tuple(channels))
    return normalized


class NotificationRouting(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    direct: dict[Severity, tuple[ChannelKind, ...]] = Field(
        default_factory=_empty_channel_map
    )
    fallback: dict[Severity, tuple[ChannelKind, ...]] = Field(
        default_factory=_default_fallback_map
    )
    timeout_seconds: int = Field(default=10, ge=1, le=120)
    max_attempts: int = Field(default=3, ge=1, le=10)
    base_delay_seconds: int = Field(default=30, ge=1, le=3600)
    max_delay_seconds: int = Field(default=900, ge=1, le=86400)
    expires_after_seconds: int = Field(default=3600, ge=60, le=604800)
    jitter_ratio: float = Field(default=0.2, ge=0.0, le=1.0, allow_inf_nan=False)

    @field_validator("direct", "fallback", mode="before")
    @classmethod
    def _validate_maps(cls, value: object) -> object:
        if isinstance(value, Mapping) or value is None:
            return _normalize_channel_map(value)
        raise ValueError("channel routing must be a mapping")

    @model_validator(mode="after")
    def _validate_routing(self) -> NotificationRouting:
        direct = {severity: self.direct.get(severity, ()) for severity in SEVERITIES}
        fallback = {
            severity: self.fallback.get(severity, ()) for severity in SEVERITIES
        }
        for severity in SEVERITIES:
            overlap = set(direct[severity]) & set(fallback[severity])
            if overlap:
                raise ValueError(
                    f"channel in both direct and fallback for {severity}: "
                    f"{sorted(overlap)}"
                )
        if self.max_delay_seconds < self.base_delay_seconds:
            raise ValueError("max_delay_seconds must be >= base_delay_seconds")
        object.__setattr__(self, "direct", direct)
        object.__setattr__(self, "fallback", fallback)
        return self


class NotificationNetworkConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    extra_allowed_ports: tuple[int, ...] = ()

    @field_validator("extra_allowed_ports", mode="before")
    @classmethod
    def _validate_ports(cls, value: object) -> tuple[int, ...]:
        if value is None:
            return ()
        if not isinstance(value, (list, tuple, set, frozenset)):
            raise ValueError(  # noqa: TRY004
                "extra_allowed_ports must be a collection of ports"
            )
        ports: list[int] = []
        for item in value:
            if isinstance(item, bool) or not isinstance(item, int):
                raise ValueError(  # noqa: TRY004
                    "extra_allowed_ports must contain integers"
                )
            if not 1 <= item <= 65535:
                raise ValueError("port out of range")
            if item in ports:
                raise ValueError("duplicate port in extra_allowed_ports")
            ports.append(item)
        return tuple(ports)


class NotificationsConfig(BaseModel):
    """Server YAML `notifications` section (seed channels + network policy)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    network: NotificationNetworkConfig = Field(
        default_factory=NotificationNetworkConfig
    )
    routing: NotificationRouting | None = None
    smtp: SmtpSeedConfig | None = None
    webhook: WebhookSeedConfig | None = None
    mqtt: MqttSeedConfig | None = None


class DeliveryTaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    notification_id: UUID
    owner_id: UUID
    channel: DeliveryTaskChannel
    destination_ref: str
    max_attempts: int = Field(default=3, ge=1, le=10)
    next_attempt_at: datetime
    expires_at: datetime


class DeliveryTask(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    notification_id: UUID
    owner_id: UUID
    channel: DeliveryTaskChannel
    destination_ref: str
    state: DeliveryTaskState = "pending"
    attempt_count: int = 0
    max_attempts: int = 3
    next_attempt_at: datetime
    lease_owner: str | None = None
    lease_until: datetime | None = None
    lease_epoch: int = 0
    sent_at: datetime | None = None
    last_error_code: str | None = None
    expires_at: datetime
    created_at: datetime
    updated_at: datetime


class ChannelAuditEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    owner_id: UUID
    event: str
    channel: ChannelKind | None = None
    notification_id: UUID | None = None
    detail: str | None = None
    created_at: datetime


__all__ = [
    "CHANNEL_KINDS",
    "ChannelAuditEntry",
    "ChannelConfig",
    "ChannelKind",
    "DeliveryTask",
    "DeliveryTaskChannel",
    "DeliveryTaskSpec",
    "DeliveryTaskState",
    "MqttChannelConfig",
    "MqttSeedConfig",
    "NotificationChannelConflict",
    "NotificationChannelNotConfigured",
    "NotificationChannelRecord",
    "NotificationNetworkConfig",
    "NotificationRouting",
    "NotificationsConfig",
    "SmtpChannelConfig",
    "SmtpSeedConfig",
    "WebhookChannelConfig",
    "WebhookSeedConfig",
    "channel_is_configured",
    "normalize_channel_host",
    "normalize_email_address",
    "validate_mqtt_topic",
    "validate_webhook_url_structure",
]
