"""Storage contract and in-memory test double for notifications."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Protocol
from uuid import UUID, uuid4

from pda_notifications.model import (
    DeliveryRecord,
    Notification,
    NotificationCreate,
    PushSubscription,
    PushSubscriptionInput,
)


class NotificationMissing(Exception):
    """The notification or subscription does not exist for this owner."""


class NotificationConflict(Exception):
    """A versioned notification setting conflicted with stored state."""


class NotificationStore(Protocol):
    async def create(
        self,
        owner_id: UUID,
        data: NotificationCreate,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> tuple[Notification, bool]: ...

    async def get(self, owner_id: UUID, notification_id: UUID) -> Notification: ...

    async def list_notifications(
        self,
        owner_id: UUID,
        *,
        status: str | None = None,
        severity: str | None = None,
        after: int = 0,
        limit: int = 50,
    ) -> list[Notification]: ...

    async def mark_read(
        self,
        owner_id: UUID,
        notification_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> Notification: ...

    async def ack(
        self,
        owner_id: UUID,
        notification_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> Notification: ...

    async def set_delivered(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification: ...

    async def bump_renotify(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification: ...

    async def record_delivery(
        self, owner_id: UUID, record: DeliveryRecord
    ) -> DeliveryRecord: ...

    async def list_deliveries(
        self, owner_id: UUID, notification_id: UUID
    ) -> list[DeliveryRecord]: ...

    async def upsert_subscription(
        self,
        owner_id: UUID,
        data: PushSubscriptionInput,
        endpoint_hash: str,
        now: datetime,
    ) -> PushSubscription: ...

    async def get_subscription(
        self, owner_id: UUID, subscription_id: UUID
    ) -> PushSubscription: ...

    async def list_subscriptions(self, owner_id: UUID) -> list[PushSubscription]: ...

    async def delete_subscription(
        self, owner_id: UUID, subscription_id: UUID
    ) -> None: ...

    async def update_subscription_failure(
        self,
        owner_id: UUID,
        subscription_id: UUID,
        *,
        status_code: int | None,
        error: str | None,
        deactivate: bool,
        now: datetime,
    ) -> PushSubscription: ...


class InMemoryNotificationStore:
    """Process-local store for unit tests and isolated API fixtures."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._notifications: dict[UUID, Notification] = {}
        self._dedup: dict[tuple[UUID, str], UUID] = {}
        self._deliveries: list[DeliveryRecord] = []
        self._subscriptions: dict[UUID, PushSubscription] = {}
        self._endpoint_index: dict[tuple[UUID, str], UUID] = {}
        self._seq: dict[UUID, int] = {}
        self._order: dict[UUID, list[UUID]] = {}

    async def create(
        self,
        owner_id: UUID,
        data: NotificationCreate,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> tuple[Notification, bool]:
        del trace_id
        async with self._lock:
            key = (owner_id, data.dedup_key)
            existing_id = self._dedup.get(key)
            if existing_id is not None:
                return self._notifications[existing_id], False
            notification = Notification(
                id=uuid4(),
                owner_id=owner_id,
                severity=data.severity,
                type=data.type,
                source_ref=data.source_ref,
                summary=data.summary,
                dedup_key=data.dedup_key,
                deep_link=data.deep_link,
                status="unread",
                created_at=now,
            )
            self._notifications[notification.id] = notification
            self._dedup[key] = notification.id
            self._order.setdefault(owner_id, []).append(notification.id)
            self._seq[owner_id] = self._seq.get(owner_id, 0) + 1
            return notification, True

    async def get(self, owner_id: UUID, notification_id: UUID) -> Notification:
        notification = self._notifications.get(notification_id)
        if notification is None or notification.owner_id != owner_id:
            raise NotificationMissing
        return notification

    async def list_notifications(
        self,
        owner_id: UUID,
        *,
        status: str | None = None,
        severity: str | None = None,
        after: int = 0,
        limit: int = 50,
    ) -> list[Notification]:
        ids = self._order.get(owner_id, [])
        items = [self._notifications[i] for i in reversed(ids)]
        if status is not None:
            items = [n for n in items if n.status == status]
        if severity is not None:
            items = [n for n in items if n.severity == severity]
        return items[after : after + limit]

    async def mark_read(
        self,
        owner_id: UUID,
        notification_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> Notification:
        del trace_id
        async with self._lock:
            notification = await self.get(owner_id, notification_id)
            if notification.read_at is None:
                notification = notification.model_copy(
                    update={"read_at": now, "status": "read"}
                )
                self._notifications[notification_id] = notification
            return notification

    async def ack(
        self,
        owner_id: UUID,
        notification_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> Notification:
        del trace_id
        async with self._lock:
            notification = await self.get(owner_id, notification_id)
            if notification.ack_at is None:
                notification = notification.model_copy(
                    update={
                        "ack_at": now,
                        "read_at": notification.read_at or now,
                        "status": "acked",
                    }
                )
                self._notifications[notification_id] = notification
            return notification

    async def set_delivered(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification:
        async with self._lock:
            notification = await self.get(owner_id, notification_id)
            notification = notification.model_copy(update={"delivered_at": now})
            self._notifications[notification_id] = notification
            return notification

    async def bump_renotify(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification:
        async with self._lock:
            notification = await self.get(owner_id, notification_id)
            notification = notification.model_copy(
                update={
                    "renotify_count": notification.renotify_count + 1,
                    "delivered_at": now,
                }
            )
            self._notifications[notification_id] = notification
            return notification

    async def record_delivery(
        self, owner_id: UUID, record: DeliveryRecord
    ) -> DeliveryRecord:
        async with self._lock:
            await self.get(owner_id, record.notification_id)
            self._deliveries.append(record)
            return record

    async def list_deliveries(
        self, owner_id: UUID, notification_id: UUID
    ) -> list[DeliveryRecord]:
        await self.get(owner_id, notification_id)
        return [
            d
            for d in self._deliveries
            if d.notification_id == notification_id and d.owner_id == owner_id
        ]

    async def upsert_subscription(
        self,
        owner_id: UUID,
        data: PushSubscriptionInput,
        endpoint_hash: str,
        now: datetime,
    ) -> PushSubscription:
        async with self._lock:
            existing_id = self._endpoint_index.get((owner_id, endpoint_hash))
            existing = (
                self._subscriptions.get(existing_id)
                if existing_id is not None
                else None
            )
            if existing is None:
                # Rotation: one active subscription per device replaces the old one.
                for sub in self._subscriptions.values():
                    if sub.owner_id == owner_id and sub.device_id == data.device_id:
                        existing = sub
                        break
            if existing is not None:
                subscription = existing.model_copy(
                    update={
                        "device_id": data.device_id,
                        "endpoint": data.endpoint,
                        "p256dh": data.p256dh,
                        "auth": data.auth,
                        "active": True,
                        "last_error": None,
                        "failure_count": 0,
                        "updated_at": now,
                    }
                )
            else:
                subscription = PushSubscription(
                    id=uuid4(),
                    owner_id=owner_id,
                    device_id=data.device_id,
                    endpoint=data.endpoint,
                    p256dh=data.p256dh,
                    auth=data.auth,
                    created_at=now,
                    updated_at=now,
                )
            self._subscriptions[subscription.id] = subscription
            self._endpoint_index[(owner_id, endpoint_hash)] = subscription.id
            return subscription

    async def get_subscription(
        self, owner_id: UUID, subscription_id: UUID
    ) -> PushSubscription:
        subscription = self._subscriptions.get(subscription_id)
        if subscription is None or subscription.owner_id != owner_id:
            raise NotificationMissing
        return subscription

    async def list_subscriptions(self, owner_id: UUID) -> list[PushSubscription]:
        return [s for s in self._subscriptions.values() if s.owner_id == owner_id]

    async def delete_subscription(self, owner_id: UUID, subscription_id: UUID) -> None:
        async with self._lock:
            await self.get_subscription(owner_id, subscription_id)
            self._subscriptions.pop(subscription_id, None)

    async def update_subscription_failure(
        self,
        owner_id: UUID,
        subscription_id: UUID,
        *,
        status_code: int | None,
        error: str | None,
        deactivate: bool,
        now: datetime,
    ) -> PushSubscription:
        async with self._lock:
            subscription = await self.get_subscription(owner_id, subscription_id)
            updated = subscription.model_copy(
                update={
                    "active": False if deactivate else subscription.active,
                    "last_error": error,
                    "failure_count": subscription.failure_count + 1,
                    "updated_at": now,
                }
            )
            self._subscriptions[subscription_id] = updated
            return updated
