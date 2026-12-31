"""Notification service: inbox state, dedup, delivery records, push deactivation."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta, tzinfo
from typing import Any
from uuid import UUID, uuid4

from pda_notifications.model import (
    DeliveryChannel,
    DeliveryRecord,
    DeliveryStatus,
    Notification,
    NotificationCreate,
    PushSubscription,
    PushSubscriptionInput,
)
from pda_notifications.observability import (
    emit_ack_recorded,
    emit_dedup_evaluated,
    emit_dedup_suppressed,
    emit_subscription_disabled,
)
from pda_notifications.policy import (
    NotificationPolicy,
    RoutingDecision,
    Severity,
    TimezoneSource,
    _resolve_tz,
    decide_routing,
)
from pda_notifications.store import NotificationMissing, NotificationStore

# Push service status codes that mean the subscription is permanently gone.
PERMANENT_PUSH_STATUSES = frozenset({404, 410})

_STATUS_TEXT = {
    404: "not_found",
    410: "gone",
}


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def build_push_payload(notification: Notification) -> dict[str, Any]:
    """Generic Web Push payload: identifier + deep link only, never summary text."""
    return {
        "type": "pda.notification",
        "notification_id": str(notification.id),
        "severity": notification.severity,
        "deep_link": notification.deep_link,
        "created_at": notification.created_at.isoformat(),
    }


def _utc(now: datetime | None) -> datetime:
    from datetime import UTC

    return now if now is not None else datetime.now(UTC)


class NotificationService:
    def __init__(
        self,
        store: NotificationStore,
        *,
        now: Callable[[], datetime] | None = None,
        policy: NotificationPolicy | None = None,
        renotify_seconds: int | None = None,
        renotify_limit: int | None = None,
        timezone: TimezoneSource = None,
    ) -> None:
        self._store = store
        self._now = now or (lambda: _utc(None))
        self._policy = policy or NotificationPolicy()
        self._timezone = timezone
        self._renotify_seconds = (
            renotify_seconds
            if renotify_seconds is not None
            else self._policy.renotify_seconds
        )
        self._renotify_limit = (
            renotify_limit
            if renotify_limit is not None
            else self._policy.renotify_limit
        )

    @property
    def policy(self) -> NotificationPolicy:
        return self._policy

    @property
    def timezone(self) -> tzinfo | None:
        return _resolve_tz(self._timezone)

    def set_policy(self, policy: NotificationPolicy) -> None:
        self._policy = policy

    def routing(
        self, severity: Severity, now: datetime | None = None
    ) -> RoutingDecision:
        return decide_routing(
            severity,
            self._policy,
            now=now or self._now(),
            timezone=self._timezone,
        )

    async def create(
        self,
        owner_id: UUID,
        data: NotificationCreate,
        *,
        trace_id: UUID | None = None,
    ) -> Notification:
        notification, created = await self._store.create(
            owner_id, data, self._now(), trace_id=trace_id
        )
        emit_dedup_evaluated(
            notification_id=notification.id,
            severity=notification.severity,
            created=created,
        )
        if not created:
            emit_dedup_suppressed(
                notification_id=notification.id,
                severity=notification.severity,
            )
        return notification

    async def get(self, owner_id: UUID, notification_id: UUID) -> Notification:
        return await self._store.get(owner_id, notification_id)

    async def list_notifications(
        self,
        owner_id: UUID,
        *,
        status: str | None = None,
        severity: str | None = None,
        after: int = 0,
        limit: int = 50,
    ) -> list[Notification]:
        return await self._store.list_notifications(
            owner_id, status=status, severity=severity, after=after, limit=limit
        )

    async def mark_read(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        trace_id: UUID | None = None,
    ) -> Notification:
        notification = await self._store.mark_read(
            owner_id, notification_id, self._now(), trace_id=trace_id
        )
        emit_ack_recorded(
            notification_id=notification.id,
            action="read",
            status=notification.status,
        )
        return notification

    async def ack(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        trace_id: UUID | None = None,
    ) -> Notification:
        notification = await self._store.ack(
            owner_id, notification_id, self._now(), trace_id=trace_id
        )
        emit_ack_recorded(
            notification_id=notification.id,
            action="ack",
            status=notification.status,
        )
        return notification

    async def due_renotifications(
        self, owner_id: UUID, *, now: datetime | None = None
    ) -> list[Notification]:
        moment = now or self._now()
        items = await self._store.list_notifications(owner_id, limit=1000)
        due: list[Notification] = []
        for item in items:
            if item.severity != "CRITICAL" or item.status == "acked":
                continue
            if item.ack_at is not None:
                continue
            if item.renotify_count >= self._renotify_limit:
                continue
            reference = item.delivered_at or item.created_at
            if moment >= reference + timedelta(seconds=self._renotify_seconds):
                due.append(item)
        return due

    async def record_delivery(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        channel: DeliveryChannel,
        destination_ref: str | None = None,
        status: DeliveryStatus,
        attempt: int = 1,
        provider_id: str | None = None,
        error: str | None = None,
        retry_at: datetime | None = None,
    ) -> DeliveryRecord:
        sent_at = self._now() if status == "sent" else None
        record = DeliveryRecord(
            id=uuid4(),
            notification_id=notification_id,
            owner_id=owner_id,
            channel=channel,
            destination_ref=destination_ref,
            attempt=attempt,
            status=status,
            provider_id=provider_id,
            sent_at=sent_at,
            retry_at=retry_at,
            error_redacted=error,
        )
        stored = await self._store.record_delivery(owner_id, record)
        if status == "sent":
            await self._store.set_delivered(owner_id, notification_id, self._now())
        return stored

    async def list_deliveries(
        self, owner_id: UUID, notification_id: UUID
    ) -> list[DeliveryRecord]:
        return await self._store.list_deliveries(owner_id, notification_id)

    async def subscribe(
        self, owner_id: UUID, data: PushSubscriptionInput
    ) -> PushSubscription:
        return await self._store.upsert_subscription(
            owner_id, data, endpoint_hash(data.endpoint), self._now()
        )

    async def get_subscription(
        self, owner_id: UUID, subscription_id: UUID
    ) -> PushSubscription:
        return await self._store.get_subscription(owner_id, subscription_id)

    async def list_subscriptions(self, owner_id: UUID) -> list[PushSubscription]:
        return await self._store.list_subscriptions(owner_id)

    async def delete_subscription(self, owner_id: UUID, subscription_id: UUID) -> None:
        await self._store.delete_subscription(owner_id, subscription_id)

    async def record_subscription_failure(
        self,
        owner_id: UUID,
        subscription_id: UUID,
        *,
        status_code: int | None,
        error: str | None = None,
    ) -> PushSubscription:
        deactivate = status_code in PERMANENT_PUSH_STATUSES
        reason = _STATUS_TEXT.get(status_code or 0) if deactivate else error
        if deactivate and reason is None:
            reason = "gone"
        updated = await self._store.update_subscription_failure(
            owner_id,
            subscription_id,
            status_code=status_code,
            error=reason,
            deactivate=deactivate,
            now=self._now(),
        )
        if deactivate:
            emit_subscription_disabled(
                subscription_id=updated.id,
                reason=reason,
                status_code=status_code,
            )
        return updated

    async def record_subscription_success(
        self, owner_id: UUID, subscription_id: UUID
    ) -> PushSubscription:
        return await self._store.update_subscription_failure(
            owner_id,
            subscription_id,
            status_code=None,
            error=None,
            deactivate=False,
            now=self._now(),
        )

    async def active_subscriptions(self, owner_id: UUID) -> list[PushSubscription]:
        return [s for s in await self._store.list_subscriptions(owner_id) if s.active]

    async def bump_renotify(
        self, owner_id: UUID, notification_id: UUID
    ) -> Notification:
        return await self._store.bump_renotify(owner_id, notification_id, self._now())


__all__ = [
    "PERMANENT_PUSH_STATUSES",
    "NotificationMissing",
    "NotificationService",
    "build_push_payload",
    "endpoint_hash",
]
