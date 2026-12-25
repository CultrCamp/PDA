"""Seam: Postgres notification store - encrypted subscriptions, dedup, rotation, policy version."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import insert, select

from pda_notifications.model import (
    DeliveryRecord,
    NotificationCreate,
    PushSubscriptionInput,
)
from pda_notifications.policy import NotificationPolicy, QuietHours
from pda_notifications.store import NotificationConflict, NotificationMissing
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.notifications import (
    PostgresNotificationPolicyStore,
    PostgresNotificationStore,
)
from pda_persistence.schema import owner, push_subscription
from pda_persistence.settings import ChatCipher


def test_postgres_notification_store_roundtrip_encryption_and_policy(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise(postgres_dsn))


async def exercise(dsn: str) -> None:
    assert await apply_migrations(dsn, Path("migrations")) != []
    owner_id = uuid4()
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresNotificationStore(sessions, cipher)

        first, created = await store.create(
            owner_id,
            NotificationCreate(
                severity="CRITICAL",
                type="incident.opened",
                source_ref="incident:1",
                summary="synthetic critical incident",
                dedup_key="incident:1:opened",
                deep_link="/app/inbox/notifications/x",
            ),
            now,
        )
        assert created is True
        duplicate, created_again = await store.create(
            owner_id,
            NotificationCreate(
                severity="CRITICAL",
                type="incident.opened",
                source_ref="incident:1",
                summary="duplicate summary",
                dedup_key="incident:1:opened",
            ),
            now + timedelta(seconds=1),
        )
        assert created_again is False
        assert duplicate.id == first.id
        assert duplicate.summary == "synthetic critical incident"

        read = await store.mark_read(owner_id, first.id, now + timedelta(seconds=5))
        assert read.status == "read" and read.read_at is not None
        again = await store.mark_read(owner_id, first.id, now + timedelta(seconds=9))
        assert again.read_at == read.read_at

        acked = await store.ack(owner_id, first.id, now + timedelta(seconds=10))
        assert acked.status == "acked" and acked.ack_at is not None
        acked_again = await store.ack(owner_id, first.id, now + timedelta(seconds=20))
        assert acked_again.ack_at == acked.ack_at

        assert await store.list_deliveries(owner_id, first.id) == []
        await store.record_delivery(
            owner_id,
            DeliveryRecord(
                id=uuid4(),
                notification_id=first.id,
                owner_id=owner_id,
                channel="push",
                destination_ref="sub-1",
                attempt=1,
                status="timeout",
                error_redacted="timeout",
            ),
        )
        await store.record_delivery(
            owner_id,
            DeliveryRecord(
                id=uuid4(),
                notification_id=first.id,
                owner_id=owner_id,
                channel="push",
                destination_ref="sub-1",
                attempt=2,
                status="sent",
                sent_at=now + timedelta(seconds=30),
            ),
        )
        records = await store.list_deliveries(owner_id, first.id)
        assert [r.status for r in records] == ["timeout", "sent"]
        assert records[0].sent_at is None
        delivered = await store.set_delivered(
            owner_id, first.id, now + timedelta(seconds=30)
        )
        assert delivered.delivered_at == now + timedelta(seconds=30)

        # Owner isolation: another owner id cannot see this notification.
        other = uuid4()
        try:
            await store.get(other, first.id)
            raise AssertionError("expected NotificationMissing")
        except NotificationMissing:
            pass

        # Subscriptions encrypt endpoint and keys at rest; rotation replaces per device.
        endpoint_one = "https://push.example.test/send/one"
        sub = await store.upsert_subscription(
            owner_id,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint=endpoint_one,
                p256dh="p256dh-value",
                auth="auth-value",
            ),
            "hash-one",
            now,
        )
        async with sessions() as session:
            raw = (
                (
                    await session.execute(
                        select(
                            push_subscription.c.endpoint_cipher,
                            push_subscription.c.key_cipher,
                        ).where(push_subscription.c.id == sub.id)
                    )
                )
                .mappings()
                .first()
            )
        assert raw is not None
        assert endpoint_one.encode() not in bytes(raw["endpoint_cipher"])
        assert b"p256dh-value" not in bytes(raw["key_cipher"])
        assert sub.endpoint == endpoint_one and sub.p256dh == "p256dh-value"

        rotated = await store.upsert_subscription(
            owner_id,
            PushSubscriptionInput(
                device_id="device-1",
                endpoint="https://push.example.test/send/two",
                p256dh="p256dh-2",
                auth="auth-2",
            ),
            "hash-two",
            now + timedelta(minutes=1),
        )
        assert rotated.id == sub.id
        assert rotated.endpoint.endswith("/two")
        assert await store.list_subscriptions(owner_id) == [rotated]

        failed = await store.update_subscription_failure(
            owner_id,
            sub.id,
            status_code=410,
            error="gone",
            deactivate=True,
            now=now + timedelta(minutes=2),
        )
        assert failed.active is False and failed.failure_count == 1
        await store.delete_subscription(owner_id, sub.id)
        assert await store.list_subscriptions(owner_id) == []

        # Versioned notification policy in the settings table.
        policies = PostgresNotificationPolicyStore(sessions)
        default_policy, version = await policies.get(owner_id)
        assert default_policy == NotificationPolicy() and version == 0
        updated = NotificationPolicy(
            quiet_hours=QuietHours(enabled=True),
            renotify_seconds=120,
            renotify_limit=2,
        )
        saved, next_version = await policies.set(
            owner_id, updated, expected_version=0, now=now
        )
        assert saved == updated and next_version == 1
        try:
            await policies.set(owner_id, updated, expected_version=0, now=now)
            raise AssertionError("expected NotificationConflict")
        except NotificationConflict:
            pass
        loaded, version = await policies.get(owner_id)
        assert loaded == updated and version == 1
    finally:
        await engine.dispose()
