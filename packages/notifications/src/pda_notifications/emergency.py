"""Independent emergency alert delivery (FR-05, FR-18).

Emergency alerts follow their own immediate CRITICAL path and never consult
proactive opt-out, stop, cap, cooldown or quiet-hours settings.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from pda_notifications.model import (
    Notification,
    NotificationCreate,
    validate_deep_link,
)
from pda_notifications.policy import RoutingDecision
from pda_notifications.push import PushDispatcher, PushOutcome
from pda_notifications.service import NotificationService

EMERGENCY_ROUTING = RoutingDecision(
    severity="CRITICAL",
    channels=("inbox", "push"),
    require_ack=True,
    push_silent=False,
    push_allowed=True,
    deferred_by_quiet_hours=False,
    generic_payload=True,
    renotify_seconds=300,
)


class EmergencyAlert(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str = Field(min_length=1, max_length=120)
    source_ref: str = Field(min_length=1, max_length=500)
    summary: str = Field(min_length=1, max_length=2000)
    dedup_key: str = Field(min_length=1, max_length=500)
    deep_link: str | None = None

    def model_post_init(self, __context: object, /) -> None:
        validate_deep_link(self.deep_link)

    def to_notification_create(self) -> NotificationCreate:
        return NotificationCreate(
            severity="CRITICAL",
            type=self.type,
            source_ref=self.source_ref,
            summary=self.summary,
            dedup_key=self.dedup_key,
            deep_link=self.deep_link,
        )


@dataclass(frozen=True, slots=True)
class EmergencyDispatchResult:
    notification: Notification
    dispatched: bool
    duplicate: bool
    outcome: PushOutcome | None = None


class EmergencyAlertDispatcher:
    """Deliver CRITICAL emergency alerts independently of proactive policy."""

    def __init__(
        self,
        notifications: NotificationService,
        dispatcher: PushDispatcher | None = None,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._notifications = notifications
        self._dispatcher = dispatcher
        self._now = now or (lambda: datetime.now(UTC))

    async def dispatch(
        self,
        owner_id: UUID,
        alert: EmergencyAlert,
        *,
        now: datetime | None = None,
    ) -> EmergencyDispatchResult:
        del now
        notification = await self._notifications.create(
            owner_id, alert.to_notification_create()
        )
        if notification.delivered_at is not None:
            return EmergencyDispatchResult(
                notification=notification,
                dispatched=False,
                duplicate=True,
                outcome=None,
            )
        outcome: PushOutcome | None = None
        if self._dispatcher is not None:
            outcome = await self._dispatcher.deliver(
                owner_id, notification.id, routing=EMERGENCY_ROUTING
            )
        else:
            await self._notifications.record_delivery(
                owner_id,
                notification.id,
                channel="inbox",
                status="sent",
                provider_id="inbox",
            )
        refreshed = await self._notifications.get(owner_id, notification.id)
        return EmergencyDispatchResult(
            notification=refreshed,
            dispatched=True,
            duplicate=False,
            outcome=outcome,
        )


__all__ = [
    "EMERGENCY_ROUTING",
    "EmergencyAlert",
    "EmergencyAlertDispatcher",
    "EmergencyDispatchResult",
]
