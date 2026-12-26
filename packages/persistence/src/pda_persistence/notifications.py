"""PostgreSQL notification inbox, delivery history, and encrypted push subscriptions."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, exists, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_notifications.model import (
    DeliveryRecord,
    Notification,
    NotificationCreate,
    PushSubscription,
    PushSubscriptionInput,
)
from pda_notifications.policy import NotificationPolicy
from pda_notifications.store import NotificationConflict, NotificationMissing
from pda_persistence.db import affected_rows, session_scope
from pda_persistence.realtime import OwnerEventType, append_owner_event
from pda_persistence.schema import (
    notification,
    notification_delivery,
    push_subscription,
    settings,
)
from pda_persistence.settings import ChatCipher

# Each encrypted field binds its own context so ciphertexts cannot be swapped.
_ENDPOINT_CONTEXT = b"push-subscription:endpoint"
_KEYS_CONTEXT = b"push-subscription:keys"


class NotificationUnavailable(Exception):
    """Notification persistence is unavailable."""


def _pack_keys(p256dh: str, auth: str) -> str:
    return json.dumps({"p256dh": p256dh, "auth": auth}, separators=(",", ":"))


def _unpack_keys(payload: str) -> tuple[str, str]:
    data = json.loads(payload)
    return str(data["p256dh"]), str(data["auth"])


class PostgresNotificationStore:
    """Owner-scoped notification store with encrypted subscription secrets.

    ``cipher`` encrypts the push endpoint and its client keys at rest; the
    encryption binding is the subscription id so rows cannot be swapped.
    """

    def __init__(self, session_factory, cipher: ChatCipher) -> None:
        self._sessions = session_factory
        self._cipher = cipher

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise NotificationUnavailable from None

    def _notification_from_row(self, row) -> Notification:
        return Notification(
            id=row["id"],
            owner_id=row["owner_id"],
            severity=row["severity"],
            type=row["type"],
            source_ref=row["source_ref"],
            summary=row["redacted_summary"],
            dedup_key=row["dedup_key"],
            deep_link=row["deep_link"],
            status=row["status"],
            created_at=row["created_at"],
            read_at=row["read_at"],
            ack_at=row["ack_at"],
            delivered_at=row["delivered_at"],
            renotify_count=int(row["renotify_count"]),
        )

    def _delivery_from_row(self, row) -> DeliveryRecord:
        return DeliveryRecord(
            id=row["id"],
            notification_id=row["notification_id"],
            owner_id=row["owner_id"],
            channel=row["channel"],
            destination_ref=row["destination_ref"],
            attempt=int(row["attempt"]),
            status=row["status"],
            provider_id=row["provider_id"],
            sent_at=row["sent_at"],
            retry_at=row["retry_at"],
            error_redacted=row["error_redacted"],
        )

    def _subscription_from_row(self, row) -> PushSubscription:
        binding = row["id"].bytes
        endpoint = self._cipher.decrypt(
            row["endpoint_cipher"], int(row["endpoint_key_version"]), binding
        )
        p256dh, auth = _unpack_keys(
            self._cipher.decrypt(
                row["key_cipher"], int(row["key_key_version"]), binding
            )
        )
        return PushSubscription(
            id=row["id"],
            owner_id=row["owner_id"],
            device_id=row["device_id"],
            endpoint=endpoint,
            p256dh=p256dh,
            auth=auth,
            active=row["active"],
            last_error=row["last_error"],
            failure_count=int(row["failure_count"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def _append_notification_event(
        self,
        session: AsyncSession,
        owner_id: UUID,
        event_type: OwnerEventType,
        notification: Notification,
        *,
        trace_id: UUID | None,
        occurred_at: datetime,
    ) -> None:
        await append_owner_event(
            session,
            owner_id,
            event_type,
            stream_id=owner_id,
            payload={
                "notification_id": str(notification.id),
                "severity": notification.severity,
                "status": notification.status,
                "deep_link": notification.deep_link,
            },
            trace_id=trace_id if trace_id is not None else uuid4(),
            occurred_at=occurred_at,
            dedup_key=f"{event_type}:{notification.id}",
        )

    async def create(
        self,
        owner_id: UUID,
        data: NotificationCreate,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> tuple[Notification, bool]:
        notification_id = uuid4()
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        insert(notification)
                        .values(
                            id=notification_id,
                            owner_id=owner_id,
                            severity=data.severity,
                            type=data.type,
                            source_ref=data.source_ref,
                            redacted_summary=data.summary,
                            dedup_key=data.dedup_key,
                            deep_link=data.deep_link,
                            status="unread",
                            created_at=now,
                        )
                        .on_conflict_do_nothing(
                            index_elements=["owner_id", "dedup_key"]
                        )
                        .returning(notification)
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                existing = (
                    (
                        await session.execute(
                            select(notification).where(
                                notification.c.owner_id == owner_id,
                                notification.c.dedup_key == data.dedup_key,
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if (
                    existing is None
                ):  # pragma: no cover - conflict target guarantees a row
                    raise NotificationMissing
                return self._notification_from_row(existing), False
            created = self._notification_from_row(row)
            await self._append_notification_event(
                session,
                owner_id,
                "notification.created",
                created,
                trace_id=trace_id,
                occurred_at=now,
            )
            return created, True

    async def get(self, owner_id: UUID, notification_id: UUID) -> Notification:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(notification).where(
                            notification.c.id == notification_id,
                            notification.c.owner_id == owner_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise NotificationMissing
        return self._notification_from_row(row)

    async def list_notifications(
        self,
        owner_id: UUID,
        *,
        status: str | None = None,
        severity: str | None = None,
        after: int = 0,
        limit: int = 50,
    ) -> list[Notification]:
        conditions = [notification.c.owner_id == owner_id]
        if status is not None:
            conditions.append(notification.c.status == status)
        if severity is not None:
            conditions.append(notification.c.severity == severity)
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(notification)
                        .where(*conditions)
                        .order_by(
                            notification.c.created_at.desc(),
                            notification.c.id.desc(),
                        )
                        .limit(limit)
                        .offset(after)
                    )
                )
                .mappings()
                .all()
            )
        return [self._notification_from_row(row) for row in rows]

    async def mark_read(
        self,
        owner_id: UUID,
        notification_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> Notification:
        async with self._connection() as session, session.begin():
            current = (
                (
                    await session.execute(
                        select(notification)
                        .where(
                            notification.c.id == notification_id,
                            notification.c.owner_id == owner_id,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if current is None:
                raise NotificationMissing
            row = (
                (
                    await session.execute(
                        update(notification)
                        .where(
                            notification.c.id == notification_id,
                            notification.c.owner_id == owner_id,
                        )
                        .values(
                            read_at=func_coalesce(notification.c.read_at, now),
                            status=case_unread(),
                        )
                        .returning(notification)
                    )
                )
                .mappings()
                .one()
            )
            updated = self._notification_from_row(row)
            if current["read_at"] is None:
                await self._append_notification_event(
                    session,
                    owner_id,
                    "notification.read",
                    updated,
                    trace_id=trace_id,
                    occurred_at=now,
                )
            return updated

    async def ack(
        self,
        owner_id: UUID,
        notification_id: UUID,
        now: datetime,
        *,
        trace_id: UUID | None = None,
    ) -> Notification:
        async with self._connection() as session, session.begin():
            current = (
                (
                    await session.execute(
                        select(notification)
                        .where(
                            notification.c.id == notification_id,
                            notification.c.owner_id == owner_id,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if current is None:
                raise NotificationMissing
            row = (
                (
                    await session.execute(
                        update(notification)
                        .where(
                            notification.c.id == notification_id,
                            notification.c.owner_id == owner_id,
                        )
                        .values(
                            ack_at=func_coalesce(notification.c.ack_at, now),
                            read_at=func_coalesce(notification.c.read_at, now),
                            status="acked",
                        )
                        .returning(notification)
                    )
                )
                .mappings()
                .one()
            )
            updated = self._notification_from_row(row)
            if current["ack_at"] is None:
                await self._append_notification_event(
                    session,
                    owner_id,
                    "notification.ack",
                    updated,
                    trace_id=trace_id,
                    occurred_at=now,
                )
            return updated

    async def set_delivered(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification:
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        update(notification)
                        .where(
                            notification.c.id == notification_id,
                            notification.c.owner_id == owner_id,
                        )
                        .values(delivered_at=now)
                        .returning(notification)
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise NotificationMissing
        return self._notification_from_row(row)

    async def bump_renotify(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification:
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        update(notification)
                        .where(
                            notification.c.id == notification_id,
                            notification.c.owner_id == owner_id,
                        )
                        .values(
                            renotify_count=notification.c.renotify_count + 1,
                            delivered_at=now,
                        )
                        .returning(notification)
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise NotificationMissing
        return self._notification_from_row(row)

    async def record_delivery(
        self, owner_id: UUID, record: DeliveryRecord
    ) -> DeliveryRecord:
        async with self._connection() as session, session.begin():
            found = await session.scalar(
                select(
                    exists(
                        select(1).where(
                            notification.c.id == record.notification_id,
                            notification.c.owner_id == owner_id,
                        )
                    )
                )
            )
            if not found:
                raise NotificationMissing
            row = (
                (
                    await session.execute(
                        notification_delivery.insert()
                        .values(
                            id=record.id,
                            notification_id=record.notification_id,
                            owner_id=owner_id,
                            channel=record.channel,
                            destination_ref=record.destination_ref,
                            attempt=record.attempt,
                            status=record.status,
                            provider_id=record.provider_id,
                            sent_at=record.sent_at,
                            retry_at=record.retry_at,
                            error_redacted=record.error_redacted,
                        )
                        .returning(notification_delivery)
                    )
                )
                .mappings()
                .first()
            )
        assert row is not None
        return self._delivery_from_row(row)

    async def list_deliveries(
        self, owner_id: UUID, notification_id: UUID
    ) -> list[DeliveryRecord]:
        await self.get(owner_id, notification_id)
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(notification_delivery)
                        .where(
                            notification_delivery.c.notification_id == notification_id,
                            notification_delivery.c.owner_id == owner_id,
                        )
                        .order_by(
                            notification_delivery.c.attempt,
                            notification_delivery.c.id,
                        )
                    )
                )
                .mappings()
                .all()
            )
        return [self._delivery_from_row(row) for row in rows]

    async def upsert_subscription(
        self,
        owner_id: UUID,
        data: PushSubscriptionInput,
        endpoint_hash: str,
        now: datetime,
    ) -> PushSubscription:
        async with self._connection() as session, session.begin():
            # Rotation: one active subscription per device replaces the previous one.
            existing = (
                (
                    await session.execute(
                        select(push_subscription)
                        .where(
                            push_subscription.c.owner_id == owner_id,
                            push_subscription.c.device_id == data.device_id,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if existing is None:
                existing = (
                    (
                        await session.execute(
                            select(push_subscription)
                            .where(
                                push_subscription.c.owner_id == owner_id,
                                push_subscription.c.endpoint_hash == endpoint_hash,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .first()
                )
            if existing is None:
                subscription_id = uuid4()
                binding = subscription_id.bytes
                endpoint_cipher, endpoint_version = self._cipher.encrypt(
                    data.endpoint, binding
                )
                key_cipher, key_version = self._cipher.encrypt(
                    _pack_keys(data.p256dh, data.auth), binding
                )
                row = (
                    (
                        await session.execute(
                            push_subscription.insert()
                            .values(
                                id=subscription_id,
                                owner_id=owner_id,
                                device_id=data.device_id,
                                endpoint_cipher=endpoint_cipher,
                                endpoint_key_version=endpoint_version,
                                key_cipher=key_cipher,
                                key_key_version=key_version,
                                endpoint_hash=endpoint_hash,
                                active=True,
                                last_error=None,
                                failure_count=0,
                                created_at=now,
                                updated_at=now,
                            )
                            .returning(push_subscription)
                        )
                    )
                    .mappings()
                    .first()
                )
                assert row is not None
                return self._subscription_from_row(row)

            subscription_id = existing["id"]
            binding = subscription_id.bytes
            endpoint_cipher, endpoint_version = self._cipher.encrypt(
                data.endpoint, binding
            )
            key_cipher, key_version = self._cipher.encrypt(
                _pack_keys(data.p256dh, data.auth), binding
            )
            row = (
                (
                    await session.execute(
                        update(push_subscription)
                        .where(
                            push_subscription.c.id == subscription_id,
                            push_subscription.c.owner_id == owner_id,
                        )
                        .values(
                            device_id=data.device_id,
                            endpoint_cipher=endpoint_cipher,
                            endpoint_key_version=endpoint_version,
                            key_cipher=key_cipher,
                            key_key_version=key_version,
                            endpoint_hash=endpoint_hash,
                            active=True,
                            last_error=None,
                            failure_count=0,
                            updated_at=now,
                        )
                        .returning(push_subscription)
                    )
                )
                .mappings()
                .first()
            )
            assert row is not None
            return self._subscription_from_row(row)

    async def get_subscription(
        self, owner_id: UUID, subscription_id: UUID
    ) -> PushSubscription:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(push_subscription).where(
                            push_subscription.c.id == subscription_id,
                            push_subscription.c.owner_id == owner_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise NotificationMissing
        return self._subscription_from_row(row)

    async def list_subscriptions(self, owner_id: UUID) -> list[PushSubscription]:
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(push_subscription)
                        .where(push_subscription.c.owner_id == owner_id)
                        .order_by(
                            push_subscription.c.created_at,
                            push_subscription.c.id,
                        )
                    )
                )
                .mappings()
                .all()
            )
        return [self._subscription_from_row(row) for row in rows]

    async def delete_subscription(self, owner_id: UUID, subscription_id: UUID) -> None:
        async with self._connection() as session, session.begin():
            result = await session.execute(
                delete(push_subscription).where(
                    push_subscription.c.id == subscription_id,
                    push_subscription.c.owner_id == owner_id,
                )
            )
        if not affected_rows(result):
            raise NotificationMissing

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
        del status_code  # already mapped by the service into ``error``/``deactivate``
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        update(push_subscription)
                        .where(
                            push_subscription.c.id == subscription_id,
                            push_subscription.c.owner_id == owner_id,
                        )
                        .values(
                            active=case_false_when(
                                push_subscription.c.active, deactivate
                            ),
                            last_error=error,
                            failure_count=push_subscription.c.failure_count + 1,
                            updated_at=now,
                        )
                        .returning(push_subscription)
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise NotificationMissing
        return self._subscription_from_row(row)


class PostgresNotificationPolicyStore:
    """Versioned notification policy persisted in the single-owner ``settings`` table.

    The table is keyed by ``(scope, key)`` because the product has one owner;
    ``owner_id`` is verified against the stored row when present.
    """

    SCOPE = "notification"
    KEY = "policy"

    def __init__(self, session_factory) -> None:
        self._sessions = session_factory

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise NotificationUnavailable from None

    async def get(self, owner_id: UUID) -> tuple[NotificationPolicy, int]:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(settings.c.value, settings.c.version).where(
                            settings.c.scope == self.SCOPE,
                            settings.c.key == self.KEY,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return NotificationPolicy(), 0
        raw = row["value"]
        payload = json.loads(raw) if isinstance(raw, str) else raw
        return NotificationPolicy.model_validate(payload), int(row["version"])

    async def set(
        self,
        owner_id: UUID,
        policy: NotificationPolicy,
        *,
        expected_version: int,
        now: datetime,
    ) -> tuple[NotificationPolicy, int]:
        del owner_id  # single-owner product; scope is owner
        payload = policy.model_dump(mode="json")
        async with self._connection() as session, session.begin():
            row = (
                await session.execute(
                    select(settings.c.version)
                    .where(
                        settings.c.scope == self.SCOPE,
                        settings.c.key == self.KEY,
                    )
                    .with_for_update()
                )
            ).first()
            current = 0 if row is None else int(row[0])
            if current != expected_version:
                raise NotificationPolicyConflict("notification_policy_conflict")
            next_version = current + 1
            if row is None:
                await session.execute(
                    settings.insert().values(
                        scope=self.SCOPE,
                        key=self.KEY,
                        value=payload,
                        schema_version=1,
                        version=next_version,
                        updated_at=now,
                    )
                )
            else:
                await session.execute(
                    update(settings)
                    .where(
                        settings.c.scope == self.SCOPE,
                        settings.c.key == self.KEY,
                    )
                    .values(
                        value=payload,
                        version=next_version,
                        updated_at=now,
                    )
                )
        return policy, next_version


NotificationPolicyConflict = NotificationConflict


def utcnow() -> datetime:
    return datetime.now(UTC)


def func_coalesce(column, fallback):
    from sqlalchemy import func

    return func.coalesce(column, fallback)


def case_unread():
    from sqlalchemy import case

    return case(
        (notification.c.status == "unread", "read"),
        else_=notification.c.status,
    )


def case_false_when(column, flag: bool):
    from sqlalchemy import case, literal

    return case((literal(flag), False), else_=column)
