"""Storage contract and in-memory test double for notifications."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable
from uuid import UUID, uuid4, uuid7

from pda_notifications.channels.config import (
    ChannelAuditEntry,
    ChannelConfig,
    ChannelKind,
    DeliveryTask,
    DeliveryTaskSpec,
    MqttChannelConfig,
    NotificationChannelConflict,
    NotificationChannelNotConfigured,
    NotificationChannelRecord,
    NotificationRouting,
    SmtpChannelConfig,
    WebhookChannelConfig,
    channel_is_configured,
    normalize_email_address,
)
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


class NotificationLeaseLost(Exception):
    """A delivery task lease was lost or superseded before completion."""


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


@runtime_checkable
class QuietDeferralStore(Protocol):
    async def list_quiet_deferred_tasks(self, now: datetime) -> list[DeliveryTask]: ...

    async def wake_quiet_deferred_tasks(
        self,
        now: datetime,
        *,
        task_ids: set[UUID] | None = None,
    ) -> list[DeliveryTask]: ...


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
        self._channels: dict[tuple[UUID, ChannelKind], NotificationChannelRecord] = {}
        self._channel_secrets: dict[tuple[UUID, ChannelKind], str] = {}
        self._routing: dict[UUID, NotificationRouting] = {}
        self._routing_versions: dict[UUID, int] = {}
        self._smtp_allowlist: dict[UUID, list[str]] = {}
        self._tasks: dict[UUID, DeliveryTask] = {}
        self._task_keys: dict[tuple[UUID, str, str], UUID] = {}
        self._audit: list[ChannelAuditEntry] = []
        self._owner_id: UUID | None = None
        self._heartbeats: dict[str, tuple[datetime, str]] = {}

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

    # --- Notification channels, routing, allowlist, tasks, audit (#21) ---

    async def save_channel(
        self,
        owner_id: UUID,
        kind: ChannelKind,
        config: ChannelConfig,
        now: datetime,
        *,
        secret: str | None = None,
        expected_version: int | None = None,
        clear_secret: bool = False,
    ) -> NotificationChannelRecord:
        expected_config = {
            "smtp": SmtpChannelConfig,
            "webhook": WebhookChannelConfig,
            "mqtt": MqttChannelConfig,
        }[kind]
        if not isinstance(config, expected_config):
            raise ValueError("channel config does not match kind")  # noqa: TRY004
        async with self._lock:
            key = (owner_id, kind)
            existing = self._channels.get(key)
            current_version = existing.version if existing is not None else 0
            if expected_version is not None and current_version != expected_version:
                raise NotificationChannelConflict("notification_channel_conflict")
            if clear_secret:
                stored_secret: str | None = None
            elif secret is not None:
                stored_secret = secret or None
            else:
                stored_secret = self._channel_secrets.get(key)
            record = NotificationChannelRecord(
                id=existing.id if existing is not None else uuid4(),
                owner_id=owner_id,
                kind=kind,
                enabled=config.enabled,
                configured=channel_is_configured(config),
                config=config,
                has_secret=bool(stored_secret),
                version=current_version + 1,
                created_at=existing.created_at if existing is not None else now,
                updated_at=now,
            )
            self._channels[key] = record
            if stored_secret:
                self._channel_secrets[key] = stored_secret
            else:
                self._channel_secrets.pop(key, None)
            self._append_audit_locked(
                owner_id,
                "channel.updated",
                channel=kind,
                now=now,
            )
            return record

    async def get_channel(
        self, owner_id: UUID, kind: ChannelKind
    ) -> NotificationChannelRecord:
        record = self._channels.get((owner_id, kind))
        if record is None:
            raise NotificationChannelNotConfigured(kind)
        return record

    async def get_channel_secret(self, owner_id: UUID, kind: ChannelKind) -> str | None:
        return self._channel_secrets.get((owner_id, kind))

    async def list_channels(self, owner_id: UUID) -> list[NotificationChannelRecord]:
        order = {"smtp": 0, "webhook": 1, "mqtt": 2}
        records = [
            record
            for (owner, _kind), record in self._channels.items()
            if owner == owner_id
        ]
        return sorted(records, key=lambda record: order.get(record.kind, 99))

    async def delete_channel(self, owner_id: UUID, kind: ChannelKind) -> None:
        async with self._lock:
            key = (owner_id, kind)
            if key not in self._channels:
                raise NotificationChannelNotConfigured(kind)
            self._channels.pop(key, None)
            self._channel_secrets.pop(key, None)

    async def get_routing(self, owner_id: UUID) -> NotificationRouting:
        return self._routing.get(owner_id, NotificationRouting())

    async def set_routing(
        self, owner_id: UUID, routing: NotificationRouting, now: datetime
    ) -> NotificationRouting:
        del now
        async with self._lock:
            existing = self._routing.get(owner_id)
            if owner_id not in self._routing or existing != routing:
                self._routing[owner_id] = routing
                self._routing_versions[owner_id] = (
                    self._routing_versions.get(owner_id, 0) + 1
                )
            return routing

    async def get_routing_with_version(
        self, owner_id: UUID
    ) -> tuple[NotificationRouting, int]:
        return (
            self._routing.get(owner_id, NotificationRouting()),
            self._routing_versions.get(owner_id, 0),
        )

    async def set_routing_with_version(
        self,
        owner_id: UUID,
        routing: NotificationRouting,
        *,
        expected_version: int,
        now: datetime,
    ) -> tuple[NotificationRouting, int]:
        async with self._lock:
            current = self._routing_versions.get(owner_id, 0)
            if current != expected_version:
                raise NotificationChannelConflict("notification_channel_conflict")
            next_version = current + 1
            self._routing[owner_id] = routing
            self._routing_versions[owner_id] = next_version
            self._append_audit_locked(
                owner_id,
                "routing.updated",
                now=now,
            )
            return routing, next_version

    async def add_smtp_allowlist(
        self, owner_id: UUID, address: str, now: datetime
    ) -> str:
        del now
        normalized = normalize_email_address(address)
        async with self._lock:
            items = self._smtp_allowlist.setdefault(owner_id, [])
            if normalized not in items:
                items.append(normalized)
            return normalized

    async def remove_smtp_allowlist(self, owner_id: UUID, address: str) -> None:
        normalized = normalize_email_address(address)
        async with self._lock:
            items = self._smtp_allowlist.get(owner_id)
            if items and normalized in items:
                items.remove(normalized)

    async def list_allowlist(self, owner_id: UUID) -> list[str]:
        return sorted(self._smtp_allowlist.get(owner_id, []))

    async def list_smtp_allowlist(self, owner_id: UUID) -> list[str]:
        return await self.list_allowlist(owner_id)

    async def is_smtp_allowlisted(self, owner_id: UUID, address: str) -> bool:
        try:
            normalized = normalize_email_address(address)
        except ValueError:
            return False
        return normalized in self._smtp_allowlist.get(owner_id, [])

    def _enqueue_locked(
        self, spec: DeliveryTaskSpec, now: datetime
    ) -> tuple[DeliveryTask, bool]:
        key = (spec.notification_id, spec.channel, spec.destination_ref)
        existing_id = self._task_keys.get(key)
        if existing_id is not None:
            existing = self._tasks.get(existing_id)
            if existing is not None:
                return existing, False
        task = DeliveryTask(
            id=uuid7(),
            notification_id=spec.notification_id,
            owner_id=spec.owner_id,
            channel=spec.channel,
            destination_ref=spec.destination_ref,
            state="pending",
            attempt_count=0,
            max_attempts=spec.max_attempts,
            next_attempt_at=spec.next_attempt_at,
            expires_at=spec.expires_at,
            created_at=now,
            updated_at=now,
        )
        self._tasks[task.id] = task
        self._task_keys[key] = task.id
        return task, True

    async def enqueue_task(
        self, spec: DeliveryTaskSpec, now: datetime
    ) -> tuple[DeliveryTask, bool]:
        async with self._lock:
            return self._enqueue_locked(spec, now)

    async def enqueue_tasks(
        self, specs: Sequence[DeliveryTaskSpec], now: datetime
    ) -> list[tuple[DeliveryTask, bool]]:
        async with self._lock:
            return [self._enqueue_locked(spec, now) for spec in specs]

    async def get_task(self, task_id: UUID) -> DeliveryTask:
        task = self._tasks.get(task_id)
        if task is None:
            raise NotificationMissing
        return task

    async def list_tasks(
        self, owner_id: UUID, *, notification_id: UUID | None = None
    ) -> list[DeliveryTask]:
        tasks = [task for task in self._tasks.values() if task.owner_id == owner_id]
        if notification_id is not None:
            tasks = [task for task in tasks if task.notification_id == notification_id]
        return tasks

    async def list_due_task_ids(
        self, now: datetime, *, limit: int | None = None
    ) -> list[UUID]:
        async with self._lock:
            candidates = [
                task
                for task in self._tasks.values()
                if task.state in ("pending", "retry_wait")
                and task.next_attempt_at <= now
                and task.expires_at > now
                and task.attempt_count < task.max_attempts
            ]
            candidates.sort(
                key=lambda task: (
                    task.next_attempt_at,
                    task.created_at,
                    task.id,
                )
            )
            if limit is not None:
                candidates = candidates[: max(0, limit)]
            return [task.id for task in candidates]

    async def list_quiet_deferred_tasks(self, now: datetime) -> list[DeliveryTask]:
        """List pending tasks waiting on a future quiet-hours wake time."""
        async with self._lock:
            return [
                task
                for task in self._tasks.values()
                if task.state == "pending"
                and task.next_attempt_at > now
                and task.expires_at > now
                and task.attempt_count < task.max_attempts
                and task.last_error_code in (None, "quiet_hours_deferred")
            ]

    async def wake_quiet_deferred_tasks(
        self,
        now: datetime,
        *,
        task_ids: set[UUID] | None = None,
    ) -> list[DeliveryTask]:
        """Make waiting quiet-hours tasks due now for early policy re-evaluation."""
        async with self._lock:
            updated_tasks: list[DeliveryTask] = []
            for task in list(self._tasks.values()):
                if (
                    task.state == "pending"
                    and task.next_attempt_at > now
                    and task.expires_at > now
                    and task.attempt_count < task.max_attempts
                    and task.last_error_code in (None, "quiet_hours_deferred")
                    and (task_ids is None or task.id in task_ids)
                ):
                    updated = task.model_copy(
                        update={"next_attempt_at": now, "updated_at": now}
                    )
                    self._tasks[task.id] = updated
                    updated_tasks.append(updated)
            return updated_tasks

    async def claim_due_task_by_id(
        self,
        task_id: UUID,
        now: datetime,
        *,
        lease_owner: str,
        lease_seconds: float,
    ) -> DeliveryTask | None:
        async with self._lock:
            task = self._tasks.get(task_id)
            if (
                task is None
                or task.state not in ("pending", "retry_wait")
                or task.next_attempt_at > now
                or task.expires_at <= now
                or task.attempt_count >= task.max_attempts
            ):
                return None
            updated = task.model_copy(
                update={
                    "state": "leased",
                    "lease_owner": lease_owner,
                    "lease_until": now + timedelta(seconds=lease_seconds),
                    "lease_epoch": task.lease_epoch + 1,
                    "attempt_count": task.attempt_count + 1,
                    "updated_at": now,
                }
            )
            self._tasks[task_id] = updated
            return updated

    async def renew_task_lease(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        lease_seconds: float,
        now: datetime,
    ) -> DeliveryTask:
        async with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise NotificationMissing
            if (
                task.state != "leased"
                or task.lease_owner != lease_owner
                or task.lease_epoch != lease_epoch
            ):
                raise NotificationLeaseLost("notification_delivery_lease_lost")
            updated = task.model_copy(
                update={
                    "lease_until": now + timedelta(seconds=lease_seconds),
                    "updated_at": now,
                }
            )
            self._tasks[task_id] = updated
            return updated

    async def defer_task(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        next_attempt_at: datetime,
        expires_at: datetime,
        now: datetime,
        error_code: str | None = None,
    ) -> DeliveryTask:
        async with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise NotificationMissing
            if (
                task.state != "leased"
                or task.lease_owner != lease_owner
                or task.lease_epoch != lease_epoch
            ):
                raise NotificationLeaseLost("notification_delivery_lease_lost")
            updated = task.model_copy(
                update={
                    "state": "pending",
                    "lease_owner": None,
                    "lease_until": None,
                    "next_attempt_at": next_attempt_at,
                    "expires_at": expires_at,
                    "last_error_code": error_code,
                    "updated_at": now,
                    "attempt_count": max(0, task.attempt_count - 1),
                }
            )
            self._tasks[task_id] = updated
            return updated

    def _complete_task_locked(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        state: str,
        now: datetime,
        error_code: str | None = None,
        sent_at: datetime | None = None,
        next_attempt_at: datetime | None = None,
        delivery: DeliveryRecord | None = None,
    ) -> DeliveryTask:
        task = self._tasks.get(task_id)
        if task is None:
            raise NotificationMissing
        if (
            task.state != "leased"
            or task.lease_owner != lease_owner
            or task.lease_epoch != lease_epoch
        ):
            raise NotificationLeaseLost("notification_delivery_lease_lost")
        if state not in {"pending", "retry_wait", "sent", "failed", "unknown"}:
            raise ValueError(f"invalid delivery task state: {state}")
        if state == "retry_wait" and next_attempt_at is None:
            raise ValueError("next_attempt_at is required for retry_wait")
        if delivery is not None:
            target = self._notifications.get(delivery.notification_id)
            if target is None or target.owner_id != delivery.owner_id:
                raise NotificationMissing
        resolved_sent_at = task.sent_at
        if state == "sent":
            resolved_sent_at = sent_at if sent_at is not None else now
        updated = task.model_copy(
            update={
                "state": state,
                "lease_owner": None,
                "lease_until": None,
                "last_error_code": error_code,
                "sent_at": resolved_sent_at,
                "next_attempt_at": (
                    next_attempt_at if state == "retry_wait" else task.next_attempt_at
                ),
                "updated_at": now,
            }
        )
        self._tasks[task_id] = updated
        if state == "sent":
            notification = self._notifications.get(task.notification_id)
            if notification is not None and notification.owner_id == task.owner_id:
                self._notifications[notification.id] = notification.model_copy(
                    update={"delivered_at": now}
                )
        if delivery is not None:
            self._deliveries.append(delivery)
        return updated

    async def complete_task(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        state: str,
        now: datetime,
        error_code: str | None = None,
        sent_at: datetime | None = None,
        next_attempt_at: datetime | None = None,
        delivery: DeliveryRecord | None = None,
    ) -> DeliveryTask:
        async with self._lock:
            return self._complete_task_locked(
                task_id,
                lease_owner=lease_owner,
                lease_epoch=lease_epoch,
                state=state,
                now=now,
                error_code=error_code,
                sent_at=sent_at,
                next_attempt_at=next_attempt_at,
                delivery=delivery,
            )

    async def complete_task_and_enqueue(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        state: str,
        now: datetime,
        error_code: str | None = None,
        sent_at: datetime | None = None,
        next_attempt_at: datetime | None = None,
        enqueue_specs: Sequence[DeliveryTaskSpec] = (),
        delivery: DeliveryRecord | None = None,
    ) -> tuple[DeliveryTask, list[DeliveryTask]]:
        async with self._lock:
            updated = self._complete_task_locked(
                task_id,
                lease_owner=lease_owner,
                lease_epoch=lease_epoch,
                state=state,
                now=now,
                error_code=error_code,
                sent_at=sent_at,
                next_attempt_at=next_attempt_at,
                delivery=delivery,
            )
            created = [self._enqueue_locked(spec, now)[0] for spec in enqueue_specs]
            return updated, created

    async def recover_expired_leases(self, now: datetime) -> list[DeliveryTask]:
        async with self._lock:
            recovered: list[DeliveryTask] = []
            for task in list(self._tasks.values()):
                if (
                    task.state == "leased"
                    and task.lease_until is not None
                    and task.lease_until <= now
                ):
                    updated = task.model_copy(
                        update={
                            "state": "unknown",
                            "lease_owner": None,
                            "lease_until": None,
                            "last_error_code": "lease_expired",
                            "updated_at": now,
                        }
                    )
                    self._tasks[task.id] = updated
                    recovered.append(updated)
            return recovered

    async def expire_tasks(self, now: datetime) -> list[DeliveryTask]:
        async with self._lock:
            expired: list[DeliveryTask] = []
            for task in list(self._tasks.values()):
                if task.state in ("pending", "retry_wait") and task.expires_at <= now:
                    updated = task.model_copy(
                        update={
                            "state": "failed",
                            "last_error_code": "delivery_expired",
                            "updated_at": now,
                        }
                    )
                    self._tasks[task.id] = updated
                    expired.append(updated)
            return expired

    def _append_audit_locked(
        self,
        owner_id: UUID,
        event: str,
        *,
        channel: ChannelKind | None = None,
        notification_id: UUID | None = None,
        detail: str | None = None,
        now: datetime,
    ) -> ChannelAuditEntry:
        entry = ChannelAuditEntry(
            id=uuid4(),
            owner_id=owner_id,
            event=event,
            channel=channel,
            notification_id=notification_id,
            detail=detail,
            created_at=now,
        )
        self._audit.append(entry)
        return entry

    async def append_audit(
        self,
        owner_id: UUID,
        event: str,
        *,
        channel: ChannelKind | None = None,
        notification_id: UUID | None = None,
        detail: str | None = None,
        now: datetime,
    ) -> ChannelAuditEntry:
        async with self._lock:
            return self._append_audit_locked(
                owner_id,
                event,
                channel=channel,
                notification_id=notification_id,
                detail=detail,
                now=now,
            )

    async def list_audit(self, owner_id: UUID) -> list[ChannelAuditEntry]:
        return [entry for entry in self._audit if entry.owner_id == owner_id]

    async def set_owner(self, owner_id: UUID, now: datetime) -> None:
        del now
        async with self._lock:
            self._owner_id = owner_id

    async def get_owner(self) -> UUID | None:
        return self._owner_id

    async def record_heartbeat(
        self, name: str, now: datetime, *, status: str = "ready"
    ) -> None:
        async with self._lock:
            self._heartbeats[name] = (now, status)

    async def get_heartbeat(self, name: str) -> tuple[datetime, str] | None:
        return self._heartbeats.get(name)
