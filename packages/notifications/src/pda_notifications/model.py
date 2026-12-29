"""Notification and push subscription models (DATA_MODEL §2.6)."""

from __future__ import annotations

import ipaddress
from datetime import datetime
from typing import Literal
from urllib.parse import unquote, urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pda_notifications.policy import Severity

type NotificationStatus = Literal["unread", "read", "acked"]
type DeliveryStatus = Literal[
    "pending", "sent", "failed", "timeout", "rejected", "deferred", "unknown"
]
type DeliveryChannel = Literal["inbox", "push", "smtp", "webhook", "mqtt"]


_MAX_DEEP_LINK_LENGTH = 2048

_BLOCKED_PUSH_HOSTNAMES = frozenset(
    {"localhost", "metadata.google.internal", "metadata", "instance-data"}
)
_BLOCKED_PUSH_HOSTNAME_SUFFIXES = (
    ".localhost",
    ".metadata.google.internal",
    ".instance-data",
)
_BLOCKED_PUSH_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
)


def _push_ip_literal_is_blocked(host: str) -> bool:
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.teredo is not None:
            return True
        if parsed.ipv4_mapped is not None:
            parsed = parsed.ipv4_mapped
        elif parsed.sixtofour is not None:
            parsed = parsed.sixtofour
    if (
        parsed.is_private
        or parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_multicast
        or parsed.is_reserved
        or parsed.is_unspecified
    ):
        return True
    return any(
        parsed.version == network.version and parsed in network
        for network in _BLOCKED_PUSH_NETWORKS
    )


def _is_numeric_host_label(label: str) -> bool:
    if not label:
        return False
    if label.startswith("0x"):
        digits = label[2:]
        return bool(digits) and all(ch in "0123456789abcdef" for ch in digits)
    return all(ch in "0123456789" for ch in label)


def _is_numeric_ipv4_host(host: str) -> bool:
    labels = host.split(".")
    return bool(labels) and all(_is_numeric_host_label(label) for label in labels)


def validate_push_endpoint(value: str) -> str:
    """Structurally validate a Web Push endpoint before it is stored or used.

    Query strings and fragments are rejected so the stored capability URL has a
    single unambiguous HTTPS origin/path for destination validation and VAPID
    ``aud`` derivation.
    """
    if any(
        ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F or ord(ch) > 0x7E
        for ch in value
    ):
        raise ValueError("push endpoint contains invalid characters")
    if "\\" in value:
        raise ValueError("push endpoint must be a valid HTTPS URL")
    try:
        parts = urlsplit(value)
    except ValueError:
        raise ValueError("push endpoint must be a valid HTTPS URL") from None
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise ValueError("push endpoint must be an HTTPS URL")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("push endpoint must not contain credentials")
    if parts.query or "?" in value:
        raise ValueError("push endpoint must not contain a query")
    if parts.fragment or "#" in value:
        raise ValueError("push endpoint must not contain a fragment")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("push endpoint port is invalid") from None
    if port not in (None, 443):
        raise ValueError("push endpoint must use port 443")
    host = parts.hostname.lower().rstrip(".")
    if not host:
        raise ValueError("push endpoint needs a hostname")
    if host in _BLOCKED_PUSH_HOSTNAMES or host.endswith(
        _BLOCKED_PUSH_HOSTNAME_SUFFIXES
    ):
        raise ValueError("push endpoint host is blocked")
    if _push_ip_literal_is_blocked(host):
        raise ValueError("push endpoint IP address is blocked")
    if _is_numeric_ipv4_host(host):
        raise ValueError("push endpoint host must not be a numeric IP literal")
    return value


def validate_deep_link(value: str | None) -> str | None:
    """Allow only same-origin `/app` paths (IA §1 deep-link allowlist)."""
    if value is None:
        return None
    if len(value) > _MAX_DEEP_LINK_LENGTH:
        raise ValueError("deep_link is too long")
    if not value.startswith("/") or value.startswith("//"):
        raise ValueError("deep_link must be an allowlisted same-origin path")
    if "\\" in value or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("deep_link contains invalid characters")

    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        raise ValueError("deep_link must be same-origin")
    path = parts.path
    if path != "/app" and not path.startswith("/app/"):
        raise ValueError("deep_link must target an /app path")
    for candidate in (path, unquote(path)):
        if any(segment in {".", ".."} for segment in candidate.split("/")):
            raise ValueError("deep_link must not contain dot segments")
    return value


class NotificationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Severity
    type: str = Field(min_length=1, max_length=120)
    source_ref: str = Field(min_length=1, max_length=500)
    summary: str = Field(min_length=1, max_length=2000)
    dedup_key: str = Field(min_length=1, max_length=500)
    deep_link: str | None = None

    def model_post_init(self, __context: object, /) -> None:
        validate_deep_link(self.deep_link)


class Notification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    owner_id: UUID
    severity: Severity
    type: str
    source_ref: str
    summary: str
    dedup_key: str
    deep_link: str | None = None
    status: NotificationStatus = "unread"
    created_at: datetime
    read_at: datetime | None = None
    ack_at: datetime | None = None
    delivered_at: datetime | None = None
    renotify_count: int = 0


class DeliveryRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    notification_id: UUID
    owner_id: UUID
    channel: DeliveryChannel
    destination_ref: str | None = None
    attempt: int = 1
    status: DeliveryStatus
    provider_id: str | None = None
    sent_at: datetime | None = None
    retry_at: datetime | None = None
    error_redacted: str | None = None


class PushSubscriptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(min_length=1, max_length=200)
    endpoint: str = Field(min_length=1, max_length=2048)
    p256dh: str = Field(min_length=1, max_length=512)
    auth: str = Field(min_length=1, max_length=256)

    def model_post_init(self, __context: object, /) -> None:
        validate_push_endpoint(self.endpoint)


class PushSubscription(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    owner_id: UUID
    device_id: str
    endpoint: str
    p256dh: str
    auth: str
    active: bool = True
    last_error: str | None = None
    failure_count: int = 0
    created_at: datetime
    updated_at: datetime


class NotificationPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[Notification]
    next_cursor: int | None = None
