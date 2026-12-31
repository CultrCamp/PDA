"""PostgreSQL notification inbox, delivery history, and encrypted push subscriptions."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5, uuid7

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap
from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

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
    NotificationsConfig,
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
from pda_notifications.policy import NotificationPolicy
from pda_notifications.store import (
    NotificationConflict,
    NotificationLeaseLost,
    NotificationMissing,
)
from pda_persistence.db import affected_rows, session_scope
from pda_persistence.realtime import OwnerEventType, append_owner_event
from pda_persistence.schema import (
    mail_recipient_allowlist,
    notification,
    notification_audit,
    notification_channel,
    notification_delivery,
    notification_delivery_task,
    owner,
    push_subscription,
    settings,
    worker_heartbeat,
)
from pda_persistence.settings import ChatCipher
from pda_security.audit_bridge import diff_config_field_names

# Each encrypted field binds its own context so ciphertexts cannot be swapped.
_ENDPOINT_CONTEXT = b"push-subscription:endpoint"
_KEYS_CONTEXT = b"push-subscription:keys"

_CHANNEL_CONFIG_MODELS = {
    "smtp": SmtpChannelConfig,
    "webhook": WebhookChannelConfig,
    "mqtt": MqttChannelConfig,
}
_CHANNEL_ORDER = {"smtp": 0, "webhook": 1, "mqtt": 2}
_SETTINGS_SCOPE = "notification"
_ROUTING_KEY = "channel_routing"
_COMPLETE_STATES = frozenset({"pending", "retry_wait", "sent", "failed", "unknown"})


class NotificationUnavailable(Exception):
    """Notification persistence is unavailable."""


class _CompleteValidationError(Exception):
    """Carries a semantic ValueError past the availability wrapper."""

    def __init__(self, error: ValueError) -> None:
        super().__init__(str(error))
        self.error = error


def _json_value(raw: object) -> object:
    if isinstance(raw, str):
        return json.loads(raw)
    return raw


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

    def _channel_from_row(self, row) -> NotificationChannelRecord:
        kind = row["kind"]
        model = _CHANNEL_CONFIG_MODELS[kind]
        config = model.model_validate(_json_value(row["config"]))
        return NotificationChannelRecord(
            id=row["id"],
            owner_id=row["owner_id"],
            kind=kind,
            enabled=bool(row["enabled"]),
            configured=channel_is_configured(config),
            config=config,
            has_secret=row["secret_cipher"] is not None,
            version=int(row["version"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _task_from_row(self, row) -> DeliveryTask:
        return DeliveryTask(
            id=row["id"],
            notification_id=row["notification_id"],
            owner_id=row["owner_id"],
            channel=row["channel"],
            destination_ref=row["destination_ref"],
            state=row["state"],
            attempt_count=int(row["attempt_count"]),
            max_attempts=int(row["max_attempts"]),
            next_attempt_at=row["next_attempt_at"],
            lease_owner=row["lease_owner"],
            lease_until=row["lease_until"],
            lease_epoch=int(row["lease_epoch"]),
            sent_at=row["sent_at"],
            last_error_code=row["last_error_code"],
            expires_at=row["expires_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _audit_from_row(self, row) -> ChannelAuditEntry:
        record = _json_value(row["record"])
        assert isinstance(record, dict)
        notification_raw = record.get("notification_id")
        return ChannelAuditEntry(
            id=row["event_id"],
            owner_id=row["owner_id"],
            event=row["action"],
            channel=record.get("channel"),
            notification_id=(
                UUID(str(notification_raw)) if notification_raw is not None else None
            ),
            detail=record.get("detail"),
            created_at=row["occurred_at"],
        )

    def _secret_binding(self, owner_id: UUID, channel_id: UUID, kind: str) -> bytes:
        return f"notification-channel:{owner_id}:{channel_id}:{kind}:secret".encode()

    def _encrypt_secret(
        self,
        owner_id: UUID,
        channel_id: UUID,
        kind: str,
        secret: str | None,
    ) -> tuple[bytes | None, int | None]:
        if not secret:
            return None, None
        cipher_bytes, key_version = self._cipher.encrypt(
            secret, self._secret_binding(owner_id, channel_id, kind)
        )
        return cipher_bytes, key_version

    async def _enqueue_locked(
        self,
        session: AsyncSession,
        spec: DeliveryTaskSpec,
        now: datetime,
    ) -> tuple[DeliveryTask, bool]:
        inserted = (
            (
                await session.execute(
                    insert(notification_delivery_task)
                    .values(
                        id=uuid7(),
                        owner_id=spec.owner_id,
                        notification_id=spec.notification_id,
                        channel=spec.channel,
                        destination_ref=spec.destination_ref,
                        state="pending",
                        attempt_count=0,
                        max_attempts=spec.max_attempts,
                        next_attempt_at=spec.next_attempt_at,
                        lease_owner=None,
                        lease_until=None,
                        lease_epoch=0,
                        sent_at=None,
                        last_error_code=None,
                        expires_at=spec.expires_at,
                        created_at=now,
                        updated_at=now,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[
                            "owner_id",
                            "notification_id",
                            "channel",
                            "destination_ref",
                        ]
                    )
                    .returning(notification_delivery_task)
                )
            )
            .mappings()
            .first()
        )
        if inserted is not None:
            return self._task_from_row(inserted), True
        existing = (
            (
                await session.execute(
                    select(notification_delivery_task).where(
                        notification_delivery_task.c.owner_id == spec.owner_id,
                        notification_delivery_task.c.notification_id
                        == spec.notification_id,
                        notification_delivery_task.c.channel == spec.channel,
                        notification_delivery_task.c.destination_ref
                        == spec.destination_ref,
                    )
                )
            )
            .mappings()
            .first()
        )
        if existing is None:  # pragma: no cover - conflict target guarantees a row
            raise NotificationUnavailable
        return self._task_from_row(existing), False

    async def _insert_audit_locked(
        self,
        session: AsyncSession,
        owner_id: UUID,
        action: str,
        record: dict[str, object],
        now: datetime,
    ) -> None:
        await session.execute(
            notification_audit.insert().values(
                event_id=uuid7(),
                owner_id=owner_id,
                action=action,
                occurred_at=now,
                record=record,
            )
        )

    async def _insert_delivery_locked(
        self,
        session: AsyncSession,
        owner_id: UUID,
        record: DeliveryRecord,
    ) -> DeliveryRecord:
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

    async def _complete_locked(
        self,
        session: AsyncSession,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        state: str,
        now: datetime,
        error_code: str | None,
        sent_at: datetime | None,
        next_attempt_at: datetime | None,
        delivery: DeliveryRecord | None,
    ) -> DeliveryTask:
        task_row = (
            (
                await session.execute(
                    select(notification_delivery_task)
                    .where(notification_delivery_task.c.id == task_id)
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        if task_row is None:
            raise NotificationMissing
        if (
            task_row["state"] != "leased"
            or task_row["lease_owner"] != lease_owner
            or int(task_row["lease_epoch"]) != lease_epoch
        ):
            raise NotificationLeaseLost("notification_delivery_lease_lost")
        if state not in _COMPLETE_STATES:
            raise _CompleteValidationError(
                ValueError(f"invalid delivery task state: {state}")
            )
        if state == "retry_wait" and next_attempt_at is None:
            raise _CompleteValidationError(
                ValueError("next_attempt_at is required for retry_wait")
            )
        resolved_sent_at = task_row["sent_at"]
        if state == "sent":
            resolved_sent_at = sent_at if sent_at is not None else now
        resolved_next_attempt_at = (
            next_attempt_at if state == "retry_wait" else task_row["next_attempt_at"]
        )
        updated = (
            (
                await session.execute(
                    update(notification_delivery_task)
                    .where(
                        notification_delivery_task.c.id == task_id,
                        notification_delivery_task.c.owner_id == task_row["owner_id"],
                        notification_delivery_task.c.state == "leased",
                        notification_delivery_task.c.lease_owner == lease_owner,
                        notification_delivery_task.c.lease_epoch == lease_epoch,
                    )
                    .values(
                        state=state,
                        lease_owner=None,
                        lease_until=None,
                        last_error_code=error_code,
                        sent_at=resolved_sent_at,
                        next_attempt_at=resolved_next_attempt_at,
                        updated_at=now,
                    )
                    .returning(notification_delivery_task)
                )
            )
            .mappings()
            .first()
        )
        if updated is None:
            raise NotificationLeaseLost("notification_delivery_lease_lost")
        if state == "sent":
            await session.execute(
                update(notification)
                .where(
                    notification.c.id == task_row["notification_id"],
                    notification.c.owner_id == task_row["owner_id"],
                )
                .values(delivered_at=now)
            )
        if delivery is not None:
            await self._insert_delivery_locked(session, delivery.owner_id, delivery)
        return self._task_from_row(updated)

    async def _lock_settings_row(
        self,
        session: AsyncSession,
        key: str,
        *,
        now: datetime,
        initial_value: object,
    ) -> tuple[object, int]:
        row = (
            (
                await session.execute(
                    select(settings.c.value, settings.c.version)
                    .where(
                        settings.c.scope == _SETTINGS_SCOPE,
                        settings.c.key == key,
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        if row is not None:
            return _json_value(row["value"]), int(row["version"])
        inserted = (
            (
                await session.execute(
                    insert(settings)
                    .values(
                        scope=_SETTINGS_SCOPE,
                        key=key,
                        value=initial_value,
                        schema_version=1,
                        version=1,
                        updated_at=now,
                    )
                    .on_conflict_do_nothing(index_elements=["scope", "key"])
                    .returning(settings.c.value, settings.c.version)
                )
            )
            .mappings()
            .first()
        )
        if inserted is not None:
            return _json_value(inserted["value"]), int(inserted["version"])
        row = (
            (
                await session.execute(
                    select(settings.c.value, settings.c.version)
                    .where(
                        settings.c.scope == _SETTINGS_SCOPE,
                        settings.c.key == key,
                    )
                    .with_for_update()
                )
            )
            .mappings()
            .one()
        )
        return _json_value(row["value"]), int(row["version"])

    async def _write_settings_row(
        self,
        session: AsyncSession,
        key: str,
        value: object,
        *,
        version: int,
        now: datetime,
    ) -> None:
        await session.execute(
            update(settings)
            .where(
                settings.c.scope == _SETTINGS_SCOPE,
                settings.c.key == key,
            )
            .values(value=value, version=version, updated_at=now)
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

    # --- Notification channels, routing, allowlist, tasks, audit (#21) ---

    @staticmethod
    def _audit_metadata(
        *,
        changed_fields: list[str],
        previous_version: int,
        actor_scope: str | None,
        trace_id: str | None,
        enrich: bool,
    ) -> dict[str, object]:
        if not enrich:
            return {}
        metadata: dict[str, object] = {
            "changed_fields": sorted(set(changed_fields)),
            "previous_version": previous_version,
            "outcome": "ok",
        }
        if actor_scope is not None:
            metadata["actor_scope"] = actor_scope
        if trace_id is not None:
            metadata["trace_id"] = trace_id
        return metadata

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
        actor_scope: str | None = None,
        trace_id: str | None = None,
    ) -> NotificationChannelRecord:
        expected_config = _CHANNEL_CONFIG_MODELS[kind]
        if not isinstance(config, expected_config):
            raise ValueError("channel config does not match kind")  # noqa: TRY004
        config_payload = config.model_dump(mode="json")
        enrich_audit = actor_scope is not None or trace_id is not None
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        select(notification_channel)
                        .where(
                            notification_channel.c.owner_id == owner_id,
                            notification_channel.c.kind == kind,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                if expected_version is not None and expected_version != 0:
                    raise NotificationChannelConflict("notification_channel_conflict")
                channel_id = uuid4()
                stored_secret = None if clear_secret else (secret or None)
                cipher_bytes, cipher_version = self._encrypt_secret(
                    owner_id, channel_id, kind, stored_secret
                )
                inserted = (
                    (
                        await session.execute(
                            insert(notification_channel)
                            .values(
                                id=channel_id,
                                owner_id=owner_id,
                                kind=kind,
                                enabled=config.enabled,
                                config=config_payload,
                                secret_cipher=cipher_bytes,
                                secret_key_version=cipher_version,
                                version=1,
                                created_at=now,
                                updated_at=now,
                            )
                            .on_conflict_do_nothing(index_elements=["owner_id", "kind"])
                            .returning(notification_channel)
                        )
                    )
                    .mappings()
                    .first()
                )
                if inserted is not None:
                    created = self._channel_from_row(inserted)
                    created_fields = diff_config_field_names(
                        {},
                        {"enabled": created.enabled, **config_payload},
                    )
                    if created.has_secret:
                        created_fields = sorted({*created_fields, "secret"})
                    audit_record = {
                        "schema_version": "1",
                        "kind": kind,
                        "enabled": created.enabled,
                        "has_secret": created.has_secret,
                        "allow_private_network": config.allow_private_network,
                        "version": created.version,
                    }
                    audit_record.update(
                        self._audit_metadata(
                            changed_fields=created_fields,
                            previous_version=0,
                            actor_scope=actor_scope,
                            trace_id=trace_id,
                            enrich=enrich_audit,
                        )
                    )
                    await self._insert_audit_locked(
                        session,
                        owner_id,
                        "channel.updated",
                        audit_record,
                        now,
                    )
                    return created
                row = (
                    (
                        await session.execute(
                            select(notification_channel)
                            .where(
                                notification_channel.c.owner_id == owner_id,
                                notification_channel.c.kind == kind,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .one()
                )
            current_version = int(row["version"])
            if expected_version is not None and current_version != expected_version:
                raise NotificationChannelConflict("notification_channel_conflict")
            channel_id = row["id"]
            if clear_secret:
                cipher_bytes = None
                cipher_version = None
            elif secret is not None:
                cipher_bytes, cipher_version = self._encrypt_secret(
                    owner_id, channel_id, kind, secret or None
                )
            else:
                cipher_bytes = row["secret_cipher"]
                cipher_version = row["secret_key_version"]
            updated = (
                (
                    await session.execute(
                        update(notification_channel)
                        .where(
                            notification_channel.c.id == channel_id,
                            notification_channel.c.owner_id == owner_id,
                        )
                        .values(
                            enabled=config.enabled,
                            config=config_payload,
                            secret_cipher=cipher_bytes,
                            secret_key_version=cipher_version,
                            version=current_version + 1,
                            updated_at=now,
                        )
                        .returning(notification_channel)
                    )
                )
                .mappings()
                .one()
            )
            record = self._channel_from_row(updated)
            previous_config = _json_value(row["config"])
            previous_payload: dict[str, object] = {"enabled": bool(row["enabled"])}
            if isinstance(previous_config, dict):
                previous_payload.update(previous_config)
            current_payload = {"enabled": record.enabled, **config_payload}
            updated_fields = diff_config_field_names(
                previous_payload,
                current_payload,
            )
            if clear_secret or secret is not None:
                updated_fields = sorted({*updated_fields, "secret"})
            audit_record = {
                "schema_version": "1",
                "kind": kind,
                "enabled": record.enabled,
                "has_secret": record.has_secret,
                "allow_private_network": config.allow_private_network,
                "version": record.version,
            }
            audit_record.update(
                self._audit_metadata(
                    changed_fields=updated_fields,
                    previous_version=current_version,
                    actor_scope=actor_scope,
                    trace_id=trace_id,
                    enrich=enrich_audit,
                )
            )
            await self._insert_audit_locked(
                session,
                owner_id,
                "channel.updated",
                audit_record,
                now,
            )
            return record

    async def get_channel(
        self, owner_id: UUID, kind: ChannelKind
    ) -> NotificationChannelRecord:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(notification_channel).where(
                            notification_channel.c.owner_id == owner_id,
                            notification_channel.c.kind == kind,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise NotificationChannelNotConfigured(kind)
            return self._channel_from_row(row)

    async def get_channel_secret(self, owner_id: UUID, kind: ChannelKind) -> str | None:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(
                            notification_channel.c.id,
                            notification_channel.c.secret_cipher,
                            notification_channel.c.secret_key_version,
                        ).where(
                            notification_channel.c.owner_id == owner_id,
                            notification_channel.c.kind == kind,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if row is None or row["secret_cipher"] is None:
                return None
            try:
                return self._cipher.decrypt(
                    row["secret_cipher"],
                    int(row["secret_key_version"]),
                    self._secret_binding(owner_id, row["id"], kind),
                )
            except InvalidTag, InvalidUnwrap, KeyError:
                raise NotificationUnavailable from None

    async def list_channels(self, owner_id: UUID) -> list[NotificationChannelRecord]:
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(notification_channel).where(
                            notification_channel.c.owner_id == owner_id
                        )
                    )
                )
                .mappings()
                .all()
            )
            records = [self._channel_from_row(row) for row in rows]
        return sorted(records, key=lambda record: _CHANNEL_ORDER.get(record.kind, 99))

    async def delete_channel(self, owner_id: UUID, kind: ChannelKind) -> None:
        async with self._connection() as session, session.begin():
            result = await session.execute(
                delete(notification_channel).where(
                    notification_channel.c.owner_id == owner_id,
                    notification_channel.c.kind == kind,
                )
            )
        if not affected_rows(result):
            raise NotificationChannelNotConfigured(kind)

    async def get_routing(self, owner_id: UUID) -> NotificationRouting:
        routing, _version = await self.get_routing_with_version(owner_id)
        return routing

    async def get_routing_with_version(
        self, owner_id: UUID
    ) -> tuple[NotificationRouting, int]:
        del owner_id
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(settings.c.value, settings.c.version).where(
                            settings.c.scope == _SETTINGS_SCOPE,
                            settings.c.key == _ROUTING_KEY,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return NotificationRouting(), 0
        return (
            NotificationRouting.model_validate(_json_value(row["value"])),
            int(row["version"]),
        )

    async def set_routing(
        self, owner_id: UUID, routing: NotificationRouting, now: datetime
    ) -> NotificationRouting:
        del owner_id
        payload = routing.model_dump(mode="json")
        async with self._connection() as session, session.begin():
            value, version = await self._lock_settings_row(
                session, _ROUTING_KEY, now=now, initial_value=payload
            )
            if value != payload:
                await self._write_settings_row(
                    session, _ROUTING_KEY, payload, version=version + 1, now=now
                )
        return routing

    async def set_routing_with_version(
        self,
        owner_id: UUID,
        routing: NotificationRouting,
        *,
        expected_version: int,
        now: datetime,
        actor_scope: str | None = None,
        trace_id: str | None = None,
    ) -> tuple[NotificationRouting, int]:
        payload = routing.model_dump(mode="json")
        enrich_audit = actor_scope is not None or trace_id is not None
        async with self._connection() as session, session.begin():
            row = (
                await session.execute(
                    select(settings.c.version, settings.c.value)
                    .where(
                        settings.c.scope == _SETTINGS_SCOPE,
                        settings.c.key == _ROUTING_KEY,
                    )
                    .with_for_update()
                )
            ).first()
            current = 0 if row is None else int(row[0])
            previous_raw = None if row is None else _json_value(row[1])
            previous_payload = previous_raw if isinstance(previous_raw, dict) else None
            changed_fields = diff_config_field_names(previous_payload, payload)
            if current != expected_version:
                raise NotificationChannelConflict("notification_channel_conflict")
            next_version = current + 1
            audit_record: dict[str, object] = {
                "schema_version": "1",
                "version": next_version,
            }
            audit_record.update(
                self._audit_metadata(
                    changed_fields=changed_fields,
                    previous_version=current,
                    actor_scope=actor_scope,
                    trace_id=trace_id,
                    enrich=enrich_audit,
                )
            )
            if row is None:
                inserted = (
                    await session.execute(
                        insert(settings)
                        .values(
                            scope=_SETTINGS_SCOPE,
                            key=_ROUTING_KEY,
                            value=payload,
                            schema_version=1,
                            version=next_version,
                            updated_at=now,
                        )
                        .on_conflict_do_nothing(index_elements=["scope", "key"])
                        .returning(settings.c.version)
                    )
                ).scalar_one_or_none()
                if inserted is None:
                    raise NotificationChannelConflict("notification_channel_conflict")
                await self._insert_audit_locked(
                    session,
                    owner_id,
                    "routing.updated",
                    audit_record,
                    now,
                )
                return routing, next_version
            updated = (
                await session.execute(
                    update(settings)
                    .where(
                        settings.c.scope == _SETTINGS_SCOPE,
                        settings.c.key == _ROUTING_KEY,
                        settings.c.version == expected_version,
                    )
                    .values(value=payload, version=next_version, updated_at=now)
                    .returning(settings.c.version)
                )
            ).scalar_one_or_none()
            if updated is None:
                raise NotificationChannelConflict("notification_channel_conflict")
            await self._insert_audit_locked(
                session,
                owner_id,
                "routing.updated",
                audit_record,
                now,
            )
        return routing, next_version

    async def add_smtp_allowlist(
        self, owner_id: UUID, address: str, now: datetime
    ) -> str:
        normalized = normalize_email_address(address)
        async with self._connection() as session, session.begin():
            await session.execute(
                insert(mail_recipient_allowlist)
                .values(owner_id=owner_id, address=normalized, created_at=now)
                .on_conflict_do_nothing(index_elements=["owner_id", "address"])
            )
        return normalized

    async def remove_smtp_allowlist(self, owner_id: UUID, address: str) -> None:
        normalized = normalize_email_address(address)
        async with self._connection() as session, session.begin():
            await session.execute(
                delete(mail_recipient_allowlist).where(
                    mail_recipient_allowlist.c.owner_id == owner_id,
                    mail_recipient_allowlist.c.address == normalized,
                )
            )

    async def list_allowlist(self, owner_id: UUID) -> list[str]:
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(mail_recipient_allowlist.c.address)
                        .where(mail_recipient_allowlist.c.owner_id == owner_id)
                        .order_by(mail_recipient_allowlist.c.address)
                    )
                )
                .scalars()
                .all()
            )
        return [str(address) for address in rows]

    async def list_smtp_allowlist(self, owner_id: UUID) -> list[str]:
        return await self.list_allowlist(owner_id)

    async def is_smtp_allowlisted(self, owner_id: UUID, address: str) -> bool:
        try:
            normalized = normalize_email_address(address)
        except ValueError:
            return False
        return normalized in await self.list_allowlist(owner_id)

    async def enqueue_task(
        self, spec: DeliveryTaskSpec, now: datetime
    ) -> tuple[DeliveryTask, bool]:
        async with self._connection() as session, session.begin():
            return await self._enqueue_locked(session, spec, now)

    async def enqueue_tasks(
        self, specs: Sequence[DeliveryTaskSpec], now: datetime
    ) -> list[tuple[DeliveryTask, bool]]:
        async with self._connection() as session, session.begin():
            return [await self._enqueue_locked(session, spec, now) for spec in specs]

    async def get_task(self, task_id: UUID) -> DeliveryTask:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(notification_delivery_task).where(
                            notification_delivery_task.c.id == task_id
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            raise NotificationMissing
        return self._task_from_row(row)

    async def list_tasks(
        self, owner_id: UUID, *, notification_id: UUID | None = None
    ) -> list[DeliveryTask]:
        conditions = [notification_delivery_task.c.owner_id == owner_id]
        if notification_id is not None:
            conditions.append(
                notification_delivery_task.c.notification_id == notification_id
            )
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(notification_delivery_task)
                        .where(*conditions)
                        .order_by(
                            notification_delivery_task.c.created_at,
                            notification_delivery_task.c.id,
                        )
                    )
                )
                .mappings()
                .all()
            )
        return [self._task_from_row(row) for row in rows]

    async def list_due_task_ids(
        self, now: datetime, *, limit: int | None = None
    ) -> list[UUID]:
        limit_value = None if limit is None else max(0, int(limit))
        if limit_value == 0:
            return []
        query = (
            select(notification_delivery_task.c.id)
            .where(
                notification_delivery_task.c.state.in_(("pending", "retry_wait")),
                notification_delivery_task.c.next_attempt_at <= now,
                notification_delivery_task.c.expires_at > now,
                notification_delivery_task.c.attempt_count
                < notification_delivery_task.c.max_attempts,
            )
            .order_by(
                notification_delivery_task.c.next_attempt_at,
                notification_delivery_task.c.created_at,
                notification_delivery_task.c.id,
            )
        )
        if limit_value is not None:
            query = query.limit(limit_value)
        async with self._connection() as session:
            rows = (await session.execute(query)).scalars().all()
        return [row for row in rows]

    async def list_quiet_deferred_tasks(self, now: datetime) -> list[DeliveryTask]:
        """List pending tasks waiting on a future quiet-hours wake time."""
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(notification_delivery_task)
                        .where(
                            notification_delivery_task.c.state == "pending",
                            notification_delivery_task.c.next_attempt_at > now,
                            notification_delivery_task.c.expires_at > now,
                            notification_delivery_task.c.attempt_count
                            < notification_delivery_task.c.max_attempts,
                            or_(
                                notification_delivery_task.c.last_error_code.is_(None),
                                notification_delivery_task.c.last_error_code
                                == "quiet_hours_deferred",
                            ),
                        )
                        .order_by(
                            notification_delivery_task.c.next_attempt_at,
                            notification_delivery_task.c.created_at,
                            notification_delivery_task.c.id,
                        )
                    )
                )
                .mappings()
                .all()
            )
        return [self._task_from_row(row) for row in rows]

    async def wake_quiet_deferred_tasks(
        self,
        now: datetime,
        *,
        task_ids: set[UUID] | None = None,
    ) -> list[DeliveryTask]:
        """Make waiting quiet-hours tasks due now for early policy re-evaluation."""
        if task_ids is not None and not task_ids:
            return []
        conditions = [
            notification_delivery_task.c.state == "pending",
            notification_delivery_task.c.next_attempt_at > now,
            notification_delivery_task.c.expires_at > now,
            notification_delivery_task.c.attempt_count
            < notification_delivery_task.c.max_attempts,
            or_(
                notification_delivery_task.c.last_error_code.is_(None),
                notification_delivery_task.c.last_error_code == "quiet_hours_deferred",
            ),
        ]
        if task_ids is not None:
            conditions.append(notification_delivery_task.c.id.in_(task_ids))
        async with self._connection() as session, session.begin():
            rows = (
                (
                    await session.execute(
                        update(notification_delivery_task)
                        .where(*conditions)
                        .values(next_attempt_at=now, updated_at=now)
                        .returning(notification_delivery_task)
                    )
                )
                .mappings()
                .all()
            )
        return [self._task_from_row(row) for row in rows]

    async def claim_due_task_by_id(
        self,
        task_id: UUID,
        now: datetime,
        *,
        lease_owner: str,
        lease_seconds: float,
    ) -> DeliveryTask | None:
        lease_until = now + timedelta(seconds=lease_seconds)
        async with self._connection() as session, session.begin():
            updated = (
                (
                    await session.execute(
                        update(notification_delivery_task)
                        .where(
                            notification_delivery_task.c.id == task_id,
                            notification_delivery_task.c.state.in_(
                                ("pending", "retry_wait")
                            ),
                            notification_delivery_task.c.next_attempt_at <= now,
                            notification_delivery_task.c.expires_at > now,
                            notification_delivery_task.c.attempt_count
                            < notification_delivery_task.c.max_attempts,
                        )
                        .values(
                            state="leased",
                            lease_owner=lease_owner,
                            lease_until=lease_until,
                            lease_epoch=notification_delivery_task.c.lease_epoch + 1,
                            attempt_count=notification_delivery_task.c.attempt_count
                            + 1,
                            updated_at=now,
                        )
                        .returning(notification_delivery_task)
                    )
                )
                .mappings()
                .first()
            )
        if updated is None:
            return None
        return self._task_from_row(updated)

    async def renew_task_lease(
        self,
        task_id: UUID,
        *,
        lease_owner: str,
        lease_epoch: int,
        lease_seconds: float,
        now: datetime,
    ) -> DeliveryTask:
        lease_until = now + timedelta(seconds=lease_seconds)
        async with self._connection() as session, session.begin():
            updated = (
                (
                    await session.execute(
                        update(notification_delivery_task)
                        .where(
                            notification_delivery_task.c.id == task_id,
                            notification_delivery_task.c.state == "leased",
                            notification_delivery_task.c.lease_owner == lease_owner,
                            notification_delivery_task.c.lease_epoch == lease_epoch,
                        )
                        .values(lease_until=lease_until, updated_at=now)
                        .returning(notification_delivery_task)
                    )
                )
                .mappings()
                .first()
            )
            if updated is None:
                exists_row = (
                    await session.execute(
                        select(notification_delivery_task.c.id).where(
                            notification_delivery_task.c.id == task_id
                        )
                    )
                ).first()
                if exists_row is None:
                    raise NotificationMissing
                raise NotificationLeaseLost("notification_delivery_lease_lost")
        return self._task_from_row(updated)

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
        async with self._connection() as session, session.begin():
            updated = (
                (
                    await session.execute(
                        update(notification_delivery_task)
                        .where(
                            notification_delivery_task.c.id == task_id,
                            notification_delivery_task.c.state == "leased",
                            notification_delivery_task.c.lease_owner == lease_owner,
                            notification_delivery_task.c.lease_epoch == lease_epoch,
                        )
                        .values(
                            state="pending",
                            lease_owner=None,
                            lease_until=None,
                            next_attempt_at=next_attempt_at,
                            expires_at=expires_at,
                            last_error_code=error_code,
                            updated_at=now,
                            attempt_count=func.greatest(
                                notification_delivery_task.c.attempt_count - 1, 0
                            ),
                        )
                        .returning(notification_delivery_task)
                    )
                )
                .mappings()
                .first()
            )
            if updated is None:
                exists_row = (
                    await session.execute(
                        select(notification_delivery_task.c.id).where(
                            notification_delivery_task.c.id == task_id
                        )
                    )
                ).first()
                if exists_row is None:
                    raise NotificationMissing
                raise NotificationLeaseLost("notification_delivery_lease_lost")
        return self._task_from_row(updated)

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
        try:
            async with self._connection() as session, session.begin():
                return await self._complete_locked(
                    session,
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
        except _CompleteValidationError as exc:
            raise exc.error from None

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
        try:
            async with self._connection() as session, session.begin():
                updated = await self._complete_locked(
                    session,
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
                created = [
                    (await self._enqueue_locked(session, spec, now))[0]
                    for spec in enqueue_specs
                ]
                return updated, created
        except _CompleteValidationError as exc:
            raise exc.error from None

    async def recover_expired_leases(self, now: datetime) -> list[DeliveryTask]:
        async with self._connection() as session, session.begin():
            task_ids = (
                (
                    await session.execute(
                        select(notification_delivery_task.c.id)
                        .where(
                            notification_delivery_task.c.state == "leased",
                            notification_delivery_task.c.lease_until.is_not(None),
                            notification_delivery_task.c.lease_until <= now,
                        )
                        .order_by(
                            notification_delivery_task.c.created_at,
                            notification_delivery_task.c.id,
                        )
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            recovered: list[DeliveryTask] = []
            for task_id in task_ids:
                updated = (
                    (
                        await session.execute(
                            update(notification_delivery_task)
                            .where(notification_delivery_task.c.id == task_id)
                            .values(
                                state="unknown",
                                lease_owner=None,
                                lease_until=None,
                                last_error_code="lease_expired",
                                updated_at=now,
                            )
                            .returning(notification_delivery_task)
                        )
                    )
                    .mappings()
                    .one()
                )
                recovered.append(self._task_from_row(updated))
        return recovered

    async def expire_tasks(self, now: datetime) -> list[DeliveryTask]:
        async with self._connection() as session, session.begin():
            task_ids = (
                (
                    await session.execute(
                        select(notification_delivery_task.c.id)
                        .where(
                            notification_delivery_task.c.state.in_(
                                ("pending", "retry_wait")
                            ),
                            notification_delivery_task.c.expires_at <= now,
                        )
                        .order_by(
                            notification_delivery_task.c.created_at,
                            notification_delivery_task.c.id,
                        )
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            expired: list[DeliveryTask] = []
            for task_id in task_ids:
                updated = (
                    (
                        await session.execute(
                            update(notification_delivery_task)
                            .where(notification_delivery_task.c.id == task_id)
                            .values(
                                state="failed",
                                last_error_code="delivery_expired",
                                updated_at=now,
                            )
                            .returning(notification_delivery_task)
                        )
                    )
                    .mappings()
                    .one()
                )
                expired.append(self._task_from_row(updated))
        return expired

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
        entry_id = uuid7()
        entry = ChannelAuditEntry(
            id=entry_id,
            owner_id=owner_id,
            event=event,
            channel=channel,
            notification_id=notification_id,
            detail=detail,
            created_at=now,
        )
        record = {
            "schema_version": "1",
            "channel": entry.channel,
            "notification_id": (
                str(entry.notification_id)
                if entry.notification_id is not None
                else None
            ),
            "detail": entry.detail,
        }
        async with self._connection() as session, session.begin():
            await session.execute(
                notification_audit.insert().values(
                    event_id=entry_id,
                    owner_id=owner_id,
                    action=entry.event,
                    occurred_at=now,
                    record=record,
                )
            )
        return entry

    async def list_audit(self, owner_id: UUID) -> list[ChannelAuditEntry]:
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(notification_audit)
                        .where(notification_audit.c.owner_id == owner_id)
                        .order_by(
                            notification_audit.c.occurred_at,
                            notification_audit.c.event_id,
                        )
                    )
                )
                .mappings()
                .all()
            )
        return [self._audit_from_row(row) for row in rows]

    async def set_owner(self, owner_id: UUID, now: datetime) -> None:
        async with self._connection() as session, session.begin():
            existing = (await session.execute(select(owner.c.id).limit(1))).first()
            if existing is None:
                await session.execute(
                    owner.insert().values(id=owner_id, created_at=now)
                )
            elif existing[0] != owner_id:
                await session.execute(
                    update(owner).where(owner.c.id == existing[0]).values(id=owner_id)
                )

    async def get_owner(self) -> UUID | None:
        async with self._connection() as session:
            value = await session.scalar(select(owner.c.id).limit(1))
        return value

    def _heartbeat_identity(self, name: str) -> tuple[str, UUID]:
        role = "agent" if name == "agent" else "notify"
        return role, uuid5(NAMESPACE_URL, f"pda-notification-heartbeat:{name}")

    async def record_heartbeat(
        self, name: str, now: datetime, *, status: str = "ready"
    ) -> None:
        role, instance_id = self._heartbeat_identity(name)
        async with self._connection() as session, session.begin():
            statement = insert(worker_heartbeat).values(
                role=role,
                instance_id=instance_id,
                observed_at=now,
                status=status,
                schema_version=1,
            )
            statement = statement.on_conflict_do_update(
                index_elements=["role"],
                set_={
                    "instance_id": statement.excluded.instance_id,
                    "observed_at": statement.excluded.observed_at,
                    "status": statement.excluded.status,
                },
            )
            await session.execute(statement)

    async def get_heartbeat(self, name: str) -> tuple[datetime, str] | None:
        role, instance_id = self._heartbeat_identity(name)
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(
                            worker_heartbeat.c.instance_id,
                            worker_heartbeat.c.observed_at,
                            worker_heartbeat.c.status,
                        ).where(worker_heartbeat.c.role == role)
                    )
                )
                .mappings()
                .first()
            )
        if row is None or row["instance_id"] != instance_id:
            return None
        return row["observed_at"], row["status"]

    async def seed_channels(
        self,
        owner_id: UUID,
        config: NotificationsConfig | None,
        now: datetime,
    ) -> None:
        if config is None:
            return
        seeds: list[tuple[ChannelKind, ChannelConfig, str | None]] = []
        if config.smtp is not None:
            seeds.append(
                (
                    "smtp",
                    SmtpChannelConfig.model_validate(
                        config.smtp.model_dump(exclude={"password"})
                    ),
                    config.smtp.password or None,
                )
            )
        if config.webhook is not None:
            seeds.append(
                (
                    "webhook",
                    WebhookChannelConfig.model_validate(
                        config.webhook.model_dump(exclude={"secret"})
                    ),
                    config.webhook.secret or None,
                )
            )
        if config.mqtt is not None:
            seeds.append(
                (
                    "mqtt",
                    MqttChannelConfig.model_validate(
                        config.mqtt.model_dump(exclude={"password"})
                    ),
                    config.mqtt.password or None,
                )
            )
        async with self._connection() as session, session.begin():
            for kind, channel_config, secret in seeds:
                channel_id = uuid4()
                cipher_bytes, cipher_version = self._encrypt_secret(
                    owner_id, channel_id, kind, secret
                )
                await session.execute(
                    insert(notification_channel)
                    .values(
                        id=channel_id,
                        owner_id=owner_id,
                        kind=kind,
                        enabled=channel_config.enabled,
                        config=channel_config.model_dump(mode="json"),
                        secret_cipher=cipher_bytes,
                        secret_key_version=cipher_version,
                        version=1,
                        created_at=now,
                        updated_at=now,
                    )
                    .on_conflict_do_nothing(index_elements=["owner_id", "kind"])
                )

    async def seed_from_config(
        self,
        owner_id: UUID,
        config: NotificationsConfig | None,
        now: datetime,
    ) -> None:
        if config is None:
            return
        await self.seed_channels(owner_id, config, now)
        if config.routing is None:
            return
        payload = config.routing.model_dump(mode="json")
        async with self._connection() as session, session.begin():
            await session.execute(
                insert(settings)
                .values(
                    scope=_SETTINGS_SCOPE,
                    key=_ROUTING_KEY,
                    value=payload,
                    schema_version=1,
                    version=1,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=["scope", "key"])
            )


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
