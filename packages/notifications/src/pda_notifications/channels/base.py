"""Provider contract, delivery result, and notification envelope (FR-18, #21)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from pda_notifications.channels.config import ChannelKind
from pda_notifications.model import Notification
from pda_notifications.policy import Severity

type DeliveryOutcome = Literal["sent", "failed", "timeout", "rejected", "unknown"]


class DeliveryResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: DeliveryOutcome
    error_code: str | None = None
    provider_id: str | None = None
    recipient_count: int = 0


class NotificationEnvelope(BaseModel):
    """Payload passed to a channel provider.

    ``summary`` is populated only when the channel opted into ``include_summary``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    notification_id: UUID
    owner_id: UUID
    severity: Severity
    type: str
    created_at: datetime
    deep_link: str | None = None
    dedup_key: str
    summary: str | None = None
    recipient: str | None = None


def build_envelope(
    notification: Notification,
    *,
    include_summary: bool,
    recipient: str | None = None,
) -> NotificationEnvelope:
    return NotificationEnvelope(
        notification_id=notification.id,
        owner_id=notification.owner_id,
        severity=notification.severity,
        type=notification.type,
        created_at=notification.created_at,
        deep_link=notification.deep_link,
        dedup_key=notification.dedup_key,
        summary=notification.summary if include_summary else None,
        recipient=recipient,
    )


class NotificationProvider(Protocol):
    kind: ChannelKind

    async def send(self, event: NotificationEnvelope) -> DeliveryResult: ...


__all__ = [
    "DeliveryOutcome",
    "DeliveryResult",
    "NotificationEnvelope",
    "NotificationProvider",
    "build_envelope",
]
