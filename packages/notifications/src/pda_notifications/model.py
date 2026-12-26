"""Notification and push subscription models (DATA_MODEL §2.6)."""

from __future__ import annotations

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
        from urllib.parse import urlsplit

        parts = urlsplit(self.endpoint)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("push endpoint must be an HTTPS URL")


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
