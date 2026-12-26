"""Seam: Postgres notification store - encrypted subscriptions, dedup, rotation, policy version."""

from __future__ import annotations

import asyncio
import json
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
from pda_persistence.realtime import read_owner_events
from pda_persistence.schema import owner, push_subscription
from pda_persistence.settings import ChatCipher


def test_postgres_notification_store_roundtrip_encryption_and_policy(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise(postgres_dsn))


def test_postgres_notification_store_emits_owner_events_once_per_transition(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise_events(postgres_dsn))


async def exercise_events(dsn: str) -> None:
    assert await apply_migrations(dsn, Path("migrations")) != []
    owner_id = uuid4()
    other_owner = uuid4()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresNotificationStore(sessions, cipher)
        data = NotificationCreate(
            severity="CRITICAL",
            type="incident.opened",
            source_ref="incident:events",
            summary="secret summary must not leak",
            dedup_key="incident:events:opened",
            deep_link="/app/inbox/notifications/x",
        )
        create_trace = uuid4()
        created, is_new = await store.create(owner_id, data, now, trace_id=create_trace)
        assert is_new is True
        duplicate, again_new = await store.create(
            owner_id, data, now + timedelta(seconds=1), trace_id=uuid4()
        )
        assert again_new is False and duplicate.id == created.id

        read_trace = uuid4()
        await store.mark_read(
            owner_id,
            created.id,
            now + timedelta(seconds=2),
            trace_id=read_trace,
        )
        await store.mark_read(
            owner_id,
            created.id,
            now + timedelta(seconds=3),
            trace_id=uuid4(),
        )
        ack_trace = uuid4()
        await store.ack(
            owner_id,
            created.id,
            now + timedelta(seconds=4),
            trace_id=ack_trace,
        )
        await store.ack(
            owner_id,
            created.id,
            now + timedelta(seconds=5),
            trace_id=uuid4(),
        )

        # Another owner cannot transition or observe events for this notification.
        try:
            await store.mark_read(other_owner, created.id, now, trace_id=uuid4())
            raise AssertionError("expected NotificationMissing")
        except NotificationMissing:
            pass

        async with sessions() as session:
            events = await read_owner_events(session, owner_id, 0, 50)
            foreign = await read_owner_events(session, other_owner, 0, 50)
        assert [e.type for e in events] == [
            "notification.created",
            "notification.read",
            "notification.ack",
        ]
        assert [e.seq for e in events] == [1, 2, 3]
        assert all(e.stream_id == owner_id for e in events)
        assert [e.trace_id for e in events] == [create_trace, read_trace, ack_trace]
        assert [e.occurred_at for e in events] == [
            now,
            now + timedelta(seconds=2),
            now + timedelta(seconds=4),
        ]
        assert events[0].payload == {
            "notification_id": str(created.id),
            "severity": "CRITICAL",
            "status": "unread",
            "deep_link": "/app/inbox/notifications/x",
        }
        assert "summary" not in events[0].payload
        assert "secret summary must not leak" not in json.dumps(events[0].payload)
        assert events[1].payload["notification_id"] == str(created.id)
        assert events[1].payload["status"] == "read"
        assert events[2].payload["notification_id"] == str(created.id)
        assert events[2].payload["status"] == "acked"
        assert foreign == []
    finally:
        await engine.dispose()


def test_concurrent_mark_read_and_ack_emit_single_owner_event(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise_concurrent_events(postgres_dsn))


async def exercise_concurrent_events(dsn: str) -> None:
    assert await apply_migrations(dsn, Path("migrations")) != []
    owner_id = uuid4()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    workers = 6
    engine = create_engine(
        dsn, pool_size=workers + 2, pool_timeout=3.0, command_timeout=10.0
    )
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresNotificationStore(sessions, cipher)
        created, is_new = await store.create(
            owner_id,
            NotificationCreate(
                severity="CRITICAL",
                type="incident.opened",
                source_ref="incident:concurrent",
                summary="synthetic concurrent incident",
                dedup_key="incident:concurrent:opened",
            ),
            now,
        )
        assert is_new is True

        async def mark_read(_index: int) -> None:
            await store.mark_read(owner_id, created.id, now + timedelta(seconds=1))

        await asyncio.gather(*(mark_read(index) for index in range(workers)))

        async def ack(_index: int) -> None:
            await store.ack(owner_id, created.id, now + timedelta(seconds=2))

        await asyncio.gather(*(ack(index) for index in range(workers)))

        async with sessions() as session:
            events = await read_owner_events(session, owner_id, 0, 50)
        assert [event.type for event in events] == [
            "notification.created",
            "notification.read",
            "notification.ack",
        ]
        assert [event.seq for event in events] == [1, 2, 3]
        assert sum(event.type == "notification.read" for event in events) == 1
        assert sum(event.type == "notification.ack" for event in events) == 1
    finally:
        await engine.dispose()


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
