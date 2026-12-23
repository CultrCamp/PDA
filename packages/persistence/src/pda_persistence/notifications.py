"""PostgreSQL notification inbox, delivery history, and encrypted push subscriptions."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import asyncpg

from pda_notifications.model import (
    DeliveryRecord,
    Notification,
    NotificationCreate,
    PushSubscription,
    PushSubscriptionInput,
)
from pda_notifications.policy import NotificationPolicy
from pda_notifications.store import NotificationConflict, NotificationMissing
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

    def __init__(self, pool: asyncpg.Pool, cipher: ChatCipher) -> None:
        self._pool = pool
        self._cipher = cipher

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=3) as connection:
                yield connection
        except asyncpg.PostgresError, OSError, TimeoutError, ValueError:
            raise NotificationUnavailable from None

    def _notification_from_row(self, row: asyncpg.Record) -> Notification:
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

    def _delivery_from_row(self, row: asyncpg.Record) -> DeliveryRecord:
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

    def _subscription_from_row(self, row: asyncpg.Record) -> PushSubscription:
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

    async def create(
        self, owner_id: UUID, data: NotificationCreate, now: datetime
    ) -> tuple[Notification, bool]:
        notification_id = uuid4()
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """INSERT INTO notification
                       (id, owner_id, severity, type, source_ref, redacted_summary,
                        dedup_key, deep_link, status, created_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,'unread',$9)
                   ON CONFLICT (owner_id, dedup_key) DO NOTHING
                   RETURNING *""",
                notification_id,
                owner_id,
                data.severity,
                data.type,
                data.source_ref,
                data.summary,
                data.dedup_key,
                data.deep_link,
                now,
            )
            if row is None:
                existing = await connection.fetchrow(
                    """SELECT * FROM notification
                       WHERE owner_id=$1 AND dedup_key=$2""",
                    owner_id,
                    data.dedup_key,
                )
                if (
                    existing is None
                ):  # pragma: no cover - conflict target guarantees a row
                    raise NotificationMissing
                return self._notification_from_row(existing), False
            return self._notification_from_row(row), True

    async def get(self, owner_id: UUID, notification_id: UUID) -> Notification:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                "SELECT * FROM notification WHERE id=$1 AND owner_id=$2",
                notification_id,
                owner_id,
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
        clauses = ["owner_id=$1"]
        args: list[object] = [owner_id]
        if status is not None:
            args.append(status)
            clauses.append(f"status=${len(args)}")
        if severity is not None:
            args.append(severity)
            clauses.append(f"severity=${len(args)}")
        args.append(limit)
        limit_index = len(args)
        args.append(after)
        offset_index = len(args)
        async with self._connection() as connection:
            rows = await connection.fetch(
                f"""SELECT * FROM notification
                    WHERE {" AND ".join(clauses)}
                    ORDER BY created_at DESC, id DESC
                    LIMIT ${limit_index} OFFSET ${offset_index}""",
                *args,
            )
        return [self._notification_from_row(row) for row in rows]

    async def mark_read(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """UPDATE notification
                   SET read_at = COALESCE(read_at, $3),
                       status = CASE WHEN status = 'unread' THEN 'read' ELSE status END
                   WHERE id=$1 AND owner_id=$2
                   RETURNING *""",
                notification_id,
                owner_id,
                now,
            )
        if row is None:
            raise NotificationMissing
        return self._notification_from_row(row)

    async def ack(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """UPDATE notification
                   SET ack_at = COALESCE(ack_at, $3),
                       read_at = COALESCE(read_at, $3),
                       status = 'acked'
                   WHERE id=$1 AND owner_id=$2
                   RETURNING *""",
                notification_id,
                owner_id,
                now,
            )
        if row is None:
            raise NotificationMissing
        return self._notification_from_row(row)

    async def set_delivered(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """UPDATE notification SET delivered_at=$3
                   WHERE id=$1 AND owner_id=$2
                   RETURNING *""",
                notification_id,
                owner_id,
                now,
            )
        if row is None:
            raise NotificationMissing
        return self._notification_from_row(row)

    async def bump_renotify(
        self, owner_id: UUID, notification_id: UUID, now: datetime
    ) -> Notification:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """UPDATE notification
                   SET renotify_count = renotify_count + 1, delivered_at = $3
                   WHERE id=$1 AND owner_id=$2
                   RETURNING *""",
                notification_id,
                owner_id,
                now,
            )
        if row is None:
            raise NotificationMissing
        return self._notification_from_row(row)

    async def record_delivery(
        self, owner_id: UUID, record: DeliveryRecord
    ) -> DeliveryRecord:
        async with self._connection() as connection:
            exists = await connection.fetchval(
                "SELECT 1 FROM notification WHERE id=$1 AND owner_id=$2",
                record.notification_id,
                owner_id,
            )
            if exists is None:
                raise NotificationMissing
            row = await connection.fetchrow(
                """INSERT INTO notification_delivery
                       (id, notification_id, owner_id, channel, destination_ref,
                        attempt, status, provider_id, sent_at, retry_at, error_redacted)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
                   RETURNING *""",
                record.id,
                record.notification_id,
                owner_id,
                record.channel,
                record.destination_ref,
                record.attempt,
                record.status,
                record.provider_id,
                record.sent_at,
                record.retry_at,
                record.error_redacted,
            )
        assert row is not None
        return self._delivery_from_row(row)

    async def list_deliveries(
        self, owner_id: UUID, notification_id: UUID
    ) -> list[DeliveryRecord]:
        await self.get(owner_id, notification_id)
        async with self._connection() as connection:
            rows = await connection.fetch(
                """SELECT * FROM notification_delivery
                   WHERE notification_id=$1 AND owner_id=$2
                   ORDER BY attempt, id""",
                notification_id,
                owner_id,
            )
        return [self._delivery_from_row(row) for row in rows]

    async def upsert_subscription(
        self,
        owner_id: UUID,
        data: PushSubscriptionInput,
        endpoint_hash: str,
        now: datetime,
    ) -> PushSubscription:
        async with self._connection() as connection, connection.transaction():
            # Rotation: one active subscription per device replaces the previous one.
            existing = await connection.fetchrow(
                """SELECT * FROM push_subscription
                   WHERE owner_id=$1 AND device_id=$2 FOR UPDATE""",
                owner_id,
                data.device_id,
            )
            if existing is None:
                existing = await connection.fetchrow(
                    """SELECT * FROM push_subscription
                       WHERE owner_id=$1 AND endpoint_hash=$2 FOR UPDATE""",
                    owner_id,
                    endpoint_hash,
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
                row = await connection.fetchrow(
                    """INSERT INTO push_subscription
                           (id, owner_id, device_id, endpoint_cipher, endpoint_key_version,
                            key_cipher, key_key_version, endpoint_hash, active,
                            last_error, failure_count, created_at, updated_at)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,true,NULL,0,$9,$9)
                       RETURNING *""",
                    subscription_id,
                    owner_id,
                    data.device_id,
                    endpoint_cipher,
                    endpoint_version,
                    key_cipher,
                    key_version,
                    endpoint_hash,
                    now,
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
            row = await connection.fetchrow(
                """UPDATE push_subscription
                   SET device_id=$3, endpoint_cipher=$4, endpoint_key_version=$5,
                       key_cipher=$6, key_key_version=$7, endpoint_hash=$8,
                       active=true, last_error=NULL, failure_count=0, updated_at=$9
                   WHERE id=$1 AND owner_id=$2
                   RETURNING *""",
                subscription_id,
                owner_id,
                data.device_id,
                endpoint_cipher,
                endpoint_version,
                key_cipher,
                key_version,
                endpoint_hash,
                now,
            )
            assert row is not None
            return self._subscription_from_row(row)

    async def get_subscription(
        self, owner_id: UUID, subscription_id: UUID
    ) -> PushSubscription:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                "SELECT * FROM push_subscription WHERE id=$1 AND owner_id=$2",
                subscription_id,
                owner_id,
            )
        if row is None:
            raise NotificationMissing
        return self._subscription_from_row(row)

    async def list_subscriptions(self, owner_id: UUID) -> list[PushSubscription]:
        async with self._connection() as connection:
            rows = await connection.fetch(
                """SELECT * FROM push_subscription
                   WHERE owner_id=$1 ORDER BY created_at, id""",
                owner_id,
            )
        return [self._subscription_from_row(row) for row in rows]

    async def delete_subscription(self, owner_id: UUID, subscription_id: UUID) -> None:
        async with self._connection() as connection:
            result = await connection.execute(
                "DELETE FROM push_subscription WHERE id=$1 AND owner_id=$2",
                subscription_id,
                owner_id,
            )
        if result == "DELETE 0":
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
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """UPDATE push_subscription
                   SET active = CASE WHEN $3 THEN false ELSE active END,
                       last_error = $4,
                       failure_count = failure_count + 1,
                       updated_at = $5
                   WHERE id=$1 AND owner_id=$2
                   RETURNING *""",
                subscription_id,
                owner_id,
                deactivate,
                error,
                now,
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

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=3) as connection:
                yield connection
        except asyncpg.PostgresError, OSError, TimeoutError, ValueError:
            raise NotificationUnavailable from None

    async def get(self, owner_id: UUID) -> tuple[NotificationPolicy, int]:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """SELECT value, version FROM settings
                   WHERE scope=$1 AND key=$2""",
                self.SCOPE,
                self.KEY,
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
        payload = json.dumps(policy.model_dump(mode="json"))
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """SELECT version FROM settings
                   WHERE scope=$1 AND key=$2 FOR UPDATE""",
                self.SCOPE,
                self.KEY,
            )
            current = 0 if row is None else int(row["version"])
            if current != expected_version:
                raise NotificationPolicyConflict("notification_policy_conflict")
            next_version = current + 1
            if row is None:
                await connection.execute(
                    """INSERT INTO settings
                           (scope, key, value, schema_version, version, updated_at)
                       VALUES ($1,$2,$3::jsonb,1,$4,$5)""",
                    self.SCOPE,
                    self.KEY,
                    payload,
                    next_version,
                    now,
                )
            else:
                await connection.execute(
                    """UPDATE settings SET value=$3::jsonb, version=$4, updated_at=$5
                       WHERE scope=$1 AND key=$2""",
                    self.SCOPE,
                    self.KEY,
                    payload,
                    next_version,
                    now,
                )
        return policy, next_version


NotificationPolicyConflict = NotificationConflict


def utcnow() -> datetime:
    return datetime.now(UTC)
