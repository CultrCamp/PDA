"""Seam S4: PostgreSQL notification channels, routing, tasks, audit, and seeds."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_notifications.channels.config import (
    DeliveryTask,
    DeliveryTaskChannel,
    DeliveryTaskSpec,
    MqttChannelConfig,
    MqttSeedConfig,
    NotificationChannelConflict,
    NotificationChannelNotConfigured,
    NotificationRouting,
    NotificationsConfig,
    SmtpChannelConfig,
    SmtpSeedConfig,
    WebhookChannelConfig,
    WebhookSeedConfig,
)
from pda_notifications.model import DeliveryRecord, NotificationCreate
from pda_notifications.store import NotificationLeaseLost, NotificationMissing
from pda_persistence.alembic_runner import apply_migrations, migration_config
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.notifications import (
    NotificationUnavailable,
    PostgresNotificationStore,
)
from pda_persistence.schema import (
    mail_recipient_allowlist,
    notification_audit,
    notification_channel,
    notification_delivery,
    worker_heartbeat,
)
from pda_persistence.settings import ChatCipher

_NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


@asynccontextmanager
async def _env(
    dsn: str, *, seed_owner: bool = True, revision: str = "head"
) -> AsyncGenerator[
    tuple[
        PostgresNotificationStore,
        async_sessionmaker[AsyncSession],
        UUID,
        datetime,
    ]
]:
    if revision == "head":
        assert await apply_migrations(dsn, Path("migrations")) != []
    else:
        await _upgrade_to(dsn, revision)
    owner_id = uuid4()
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=10.0)
    sessions = create_sessionmaker(engine)
    try:
        store = PostgresNotificationStore(sessions, cipher)
        if seed_owner:
            await store.set_owner(owner_id, _NOW)
        yield store, sessions, owner_id, _NOW
    finally:
        await engine.dispose()


def _notification(key: str = "incident:1") -> NotificationCreate:
    return NotificationCreate(
        severity="HIGH",
        type="incident.opened",
        source_ref=f"incident:{key}",
        summary="서버 상태 이상",
        dedup_key=key,
        deep_link="/app/inbox",
    )


def _webhook_config(enabled: bool = True) -> WebhookChannelConfig:
    return WebhookChannelConfig(
        enabled=enabled,
        url="https://hooks.example.test/notify",
        auth_type="bearer",
    )


def _smtp_config(enabled: bool = True) -> SmtpChannelConfig:
    return SmtpChannelConfig(
        enabled=enabled,
        host="smtp.example.test",
        from_address="owner@example.test",
        username="smtp-user",
    )


def _mqtt_config(enabled: bool = True) -> MqttChannelConfig:
    return MqttChannelConfig(
        enabled=enabled,
        host="mqtt.example.test",
        topic="pda/notifications",
        username="mqtt-user",
    )


def test_channel_crud_secret_encryption_and_versioning(postgres_dsn: str) -> None:
    asyncio.run(_exercise_channel_crud(postgres_dsn))


async def _exercise_channel_crud(dsn: str) -> None:
    async with _env(dsn) as (store, sessions, owner_id, now):
        first = await store.save_channel(
            owner_id,
            "smtp",
            _smtp_config(),
            now,
            secret="channel-s3cr3t",
        )
        assert first.has_secret is True
        assert first.configured is True
        assert first.enabled is True
        assert first.version == 1
        assert first.id == first.id
        assert "channel-s3cr3t" not in first.model_dump_json()
        assert "password" not in first.config.model_dump()
        assert await store.get_channel_secret(owner_id, "smtp") == "channel-s3cr3t"

        async with sessions() as session:
            raw = (
                (
                    await session.execute(
                        select(
                            notification_channel.c.secret_cipher,
                            notification_channel.c.secret_key_version,
                        ).where(notification_channel.c.id == first.id)
                    )
                )
                .mappings()
                .one()
            )
        assert raw["secret_cipher"] is not None
        assert b"channel-s3cr3t" not in bytes(raw["secret_cipher"])
        assert int(raw["secret_key_version"]) == 1

        updated = await store.save_channel(
            owner_id, "smtp", _smtp_config(), now, expected_version=1
        )
        assert updated.version == 2
        assert updated.id == first.id
        assert updated.has_secret is True
        assert await store.get_channel_secret(owner_id, "smtp") == "channel-s3cr3t"

        with pytest.raises(NotificationChannelConflict):
            await store.save_channel(
                owner_id, "smtp", _smtp_config(), now, expected_version=1
            )
        with pytest.raises(NotificationChannelConflict):
            await store.save_channel(
                owner_id, "webhook", _webhook_config(), now, expected_version=1
            )

        cleared = await store.save_channel(
            owner_id, "smtp", _smtp_config(), now, clear_secret=True
        )
        assert cleared.version == 3
        assert cleared.has_secret is False
        assert await store.get_channel_secret(owner_id, "smtp") is None

        with pytest.raises(ValueError):
            await store.save_channel(owner_id, "smtp", _webhook_config(), now)
        with pytest.raises(NotificationChannelNotConfigured):
            await store.get_channel(owner_id, "webhook")

        webhook = await store.save_channel(
            owner_id,
            "webhook",
            _webhook_config(),
            now,
            secret="webhook-s3cr3t",
        )
        mqtt = await store.save_channel(
            owner_id,
            "mqtt",
            _mqtt_config(),
            now,
            secret="mqtt-s3cr3t",
        )
        channels = await store.list_channels(owner_id)
        assert [record.kind for record in channels] == ["smtp", "webhook", "mqtt"]
        assert channels[1].id == webhook.id
        assert channels[2].id == mqtt.id
        assert await store.get_channel_secret(owner_id, "webhook") == "webhook-s3cr3t"
        assert await store.get_channel_secret(owner_id, "mqtt") == "mqtt-s3cr3t"
        assert await store.list_channels(uuid4()) == []

        # Public reads never decrypt; tampering only breaks secret access.
        async with sessions() as session, session.begin():
            cipher_bytes = (
                await session.execute(
                    select(notification_channel.c.secret_cipher).where(
                        notification_channel.c.id == webhook.id
                    )
                )
            ).scalar_one()
            assert cipher_bytes is not None
            tampered = bytes(cipher_bytes[:-1] + bytes([cipher_bytes[-1] ^ 0xFF]))
            await session.execute(
                update(notification_channel)
                .where(notification_channel.c.id == webhook.id)
                .values(secret_cipher=tampered)
            )
        still_public = await store.get_channel(owner_id, "webhook")
        assert still_public.has_secret is True
        with pytest.raises(NotificationUnavailable):
            await store.get_channel_secret(owner_id, "webhook")

        await store.delete_channel(owner_id, "mqtt")
        with pytest.raises(NotificationChannelNotConfigured):
            await store.get_channel(owner_id, "mqtt")
        with pytest.raises(NotificationChannelNotConfigured):
            await store.delete_channel(owner_id, "mqtt")
        assert [record.kind for record in await store.list_channels(owner_id)] == [
            "smtp",
            "webhook",
        ]


def test_routing_and_smtp_allowlist_persistence(postgres_dsn: str) -> None:
    asyncio.run(_exercise_routing_and_allowlist(postgres_dsn))


async def _exercise_routing_and_allowlist(dsn: str) -> None:
    async with _env(dsn) as (store, sessions, owner_id, now):
        assert await store.get_routing(owner_id) == NotificationRouting()
        assert await store.get_routing_with_version(owner_id) == (
            NotificationRouting(),
            0,
        )
        routing = NotificationRouting(
            direct={"HIGH": ("webhook",)},
            fallback={"HIGH": ("mqtt",)},
            timeout_seconds=5,
            max_attempts=4,
            base_delay_seconds=10,
            max_delay_seconds=120,
            expires_after_seconds=600,
            jitter_ratio=0.0,
        )
        saved, version = await store.set_routing_with_version(
            owner_id, routing, expected_version=0, now=now
        )
        assert saved == routing
        assert version == 1
        assert await store.get_routing_with_version(owner_id) == (routing, 1)
        assert await store.get_routing(owner_id) == routing

        updated = NotificationRouting(
            direct={"CRITICAL": ("smtp", "webhook")}, fallback={}
        )
        with pytest.raises(NotificationChannelConflict):
            await store.set_routing_with_version(
                owner_id, updated, expected_version=0, now=now
            )
        saved, version = await store.set_routing_with_version(
            owner_id, updated, expected_version=1, now=now
        )
        assert saved == updated
        assert version == 2
        assert await store.get_routing_with_version(owner_id) == (updated, 2)

        # Legacy set_routing stays compatible and increments the stored version.
        legacy = NotificationRouting(direct={"LOW": ("webhook",)}, fallback={})
        assert await store.set_routing(owner_id, legacy, now) == legacy
        assert await store.get_routing_with_version(owner_id) == (legacy, 3)

        # The SMTP allowlist is read from mail_recipient_allowlist and fails closed.
        assert await store.list_allowlist(owner_id) == []
        assert await store.list_smtp_allowlist(owner_id) == []
        assert await store.is_smtp_allowlisted(owner_id, "a@example.test") is False
        async with sessions() as session:
            assert (
                await session.execute(select(mail_recipient_allowlist.c.address))
            ).scalars().all() == []

        async with sessions() as session, session.begin():
            await session.execute(
                insert(mail_recipient_allowlist).values(
                    owner_id=owner_id,
                    address="b@example.test",
                    created_at=now,
                )
            )
        assert await store.list_allowlist(owner_id) == ["b@example.test"]
        assert await store.list_smtp_allowlist(owner_id) == ["b@example.test"]
        assert await store.is_smtp_allowlisted(owner_id, "B@Example.Test") is True
        assert await store.is_smtp_allowlisted(owner_id, "a@example.test") is False
        assert await store.is_smtp_allowlisted(owner_id, "not-an-address") is False

        assert await store.add_smtp_allowlist(owner_id, " A@Example.Test ", now) == (
            "a@example.test"
        )
        assert await store.add_smtp_allowlist(owner_id, "a@example.test", now) == (
            "a@example.test"
        )
        assert await store.list_allowlist(owner_id) == [
            "a@example.test",
            "b@example.test",
        ]
        assert await store.list_smtp_allowlist(owner_id) == [
            "a@example.test",
            "b@example.test",
        ]
        assert await store.is_smtp_allowlisted(owner_id, "A@Example.Test") is True

        await store.remove_smtp_allowlist(owner_id, "B@EXAMPLE.TEST")
        await store.remove_smtp_allowlist(owner_id, "missing@example.test")
        assert await store.list_allowlist(owner_id) == ["a@example.test"]
        assert await store.list_smtp_allowlist(owner_id) == ["a@example.test"]
        assert await store.is_smtp_allowlisted(owner_id, "b@example.test") is False

        with pytest.raises(ValueError):
            await store.add_smtp_allowlist(owner_id, "not-an-address", now)
        with pytest.raises(ValueError):
            await store.remove_smtp_allowlist(owner_id, "not-an-address")

        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        text(
                            "SELECT key FROM settings WHERE scope = 'notification' "
                            "ORDER BY key"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert rows == ["channel_routing"]


def test_delivery_task_enqueue_claim_complete_and_leases(postgres_dsn: str) -> None:
    asyncio.run(_exercise_tasks(postgres_dsn))


def test_delivery_task_due_ordering_matches_in_memory_criteria(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_due_ordering(postgres_dsn))


async def _exercise_due_ordering(dsn: str) -> None:
    async with _env(dsn) as (store, _sessions, owner_id, now):
        notification, _ = await store.create(owner_id, _notification(), now)
        tied = []
        for index in range(4):
            task, _ = await store.enqueue_task(
                _spec(
                    notification.id,
                    owner_id,
                    "webhook",
                    f"webhook:tied-{index}",
                    now,
                ),
                now,
            )
            tied.append(task)
        later, _ = await store.enqueue_task(
            _spec(
                notification.id,
                owner_id,
                "webhook",
                "webhook:later-created",
                now,
            ),
            now + timedelta(seconds=1),
        )
        due_ids = await store.list_due_task_ids(now, limit=3)
        assert due_ids == [task.id for task in tied[:3]]
        assert later.id not in due_ids
        assert await store.list_due_task_ids(now) == [
            *[task.id for task in tied],
            later.id,
        ]


async def _exercise_tasks(dsn: str) -> None:
    async with _env(dsn) as (store, _sessions, owner_id, now):
        notification, _ = await store.create(owner_id, _notification(), now)
        base = now
        specs = [
            _spec(notification.id, owner_id, "push", "push", base),
            _spec(notification.id, owner_id, "webhook", "webhook:1", base),
            _spec(notification.id, owner_id, "mqtt", "mqtt:1", base),
        ]
        first, created = await store.enqueue_task(specs[0], now)
        assert created is True
        duplicate, created_again = await store.enqueue_task(specs[0], now)
        assert created_again is False
        assert duplicate.id == first.id

        batch = await store.enqueue_tasks(specs[1:] + [specs[0]], now)
        assert [flag for _task, flag in batch] == [True, True, False]
        assert batch[2][0].id == first.id
        tasks = await store.list_tasks(owner_id, notification_id=notification.id)
        assert [task.channel for task in tasks] == ["push", "webhook", "mqtt"]
        assert await store.list_tasks(uuid4()) == []
        with pytest.raises(NotificationMissing):
            await store.get_task(uuid4())

        due_ids = await store.list_due_task_ids(now, limit=2)
        assert due_ids == [tasks[0].id, tasks[1].id]
        assert await store.list_due_task_ids(now, limit=0) == []
        claimed: list[DeliveryTask] = []
        for due_id in due_ids:
            claimed_task = await store.claim_due_task_by_id(
                due_id, now, lease_owner="w1", lease_seconds=10
            )
            assert claimed_task is not None
            claimed.append(claimed_task)
        assert [task.channel for task in claimed] == ["push", "webhook"]
        assert all(task.state == "leased" for task in claimed)
        assert all(task.lease_epoch == 1 for task in claimed)
        assert all(task.attempt_count == 1 for task in claimed)
        assert all(task.lease_until == now + timedelta(seconds=10) for task in claimed)

        rest_ids = await store.list_due_task_ids(now)
        assert rest_ids == [tasks[2].id]
        rest_task = await store.claim_due_task_by_id(
            rest_ids[0], now, lease_owner="w2", lease_seconds=10
        )
        assert rest_task is not None
        rest = [rest_task]
        assert [task.channel for task in rest] == ["mqtt"]
        assert await store.list_due_task_ids(now) == []
        assert (
            await store.claim_due_task_by_id(
                rest_ids[0], now, lease_owner="w3", lease_seconds=10
            )
            is None
        )
        assert (
            await store.claim_due_task_by_id(
                uuid4(), now, lease_owner="w3", lease_seconds=10
            )
            is None
        )

        push_task = claimed[0]
        with pytest.raises(NotificationLeaseLost):
            await store.complete_task(
                push_task.id,
                lease_owner="w2",
                lease_epoch=1,
                state="sent",
                now=now,
            )
        with pytest.raises(NotificationLeaseLost):
            await store.complete_task(
                push_task.id,
                lease_owner="w1",
                lease_epoch=2,
                state="sent",
                now=now,
            )
        with pytest.raises(NotificationMissing):
            await store.complete_task(
                uuid4(),
                lease_owner="w1",
                lease_epoch=1,
                state="sent",
                now=now,
            )
        with pytest.raises(ValueError, match="invalid delivery task state"):
            await store.complete_task(
                push_task.id,
                lease_owner="w1",
                lease_epoch=1,
                state="bogus",
                now=now,
            )
        with pytest.raises(ValueError, match="next_attempt_at is required"):
            await store.complete_task(
                push_task.id,
                lease_owner="w1",
                lease_epoch=1,
                state="retry_wait",
                now=now,
            )

        retry_at = now + timedelta(seconds=5)
        retried = await store.complete_task(
            push_task.id,
            lease_owner="w1",
            lease_epoch=1,
            state="retry_wait",
            now=now,
            error_code="push_not_sent",
            next_attempt_at=retry_at,
        )
        assert retried.state == "retry_wait"
        assert retried.lease_owner is None and retried.lease_until is None
        assert retried.last_error_code == "push_not_sent"
        assert retried.next_attempt_at == retry_at
        assert await store.list_due_task_ids(now) == []
        assert await store.list_due_task_ids(retry_at) == [push_task.id]
        reclaimed_task = await store.claim_due_task_by_id(
            push_task.id, retry_at, lease_owner="w3", lease_seconds=10
        )
        assert reclaimed_task is not None
        assert reclaimed_task.id == push_task.id
        assert reclaimed_task.lease_epoch == 2
        assert reclaimed_task.attempt_count == 2

        sent_at = now + timedelta(seconds=7)
        delivery = DeliveryRecord(
            id=uuid4(),
            notification_id=notification.id,
            owner_id=owner_id,
            channel="push",
            destination_ref="push",
            attempt=2,
            status="sent",
            provider_id="push",
            sent_at=sent_at,
        )
        sent = await store.complete_task(
            push_task.id,
            lease_owner="w3",
            lease_epoch=2,
            state="sent",
            now=now + timedelta(seconds=8),
            sent_at=sent_at,
            delivery=delivery,
        )
        assert sent.state == "sent"
        assert sent.sent_at == sent_at
        refreshed = await store.get(owner_id, notification.id)
        assert refreshed.delivered_at == now + timedelta(seconds=8)
        deliveries = await store.list_deliveries(owner_id, notification.id)
        assert [record.id for record in deliveries] == [delivery.id]

        unknown = await store.complete_task(
            claimed[1].id,
            lease_owner="w1",
            lease_epoch=1,
            state="unknown",
            now=now,
            error_code="webhook_outcome_unknown",
        )
        assert unknown.state == "unknown"
        assert unknown.sent_at is None

        # complete_task_and_enqueue creates fallback tasks atomically and
        # returns existing rows for duplicate specs.
        mqtt_task = rest[0]
        fallback_new = _spec(
            notification.id,
            owner_id,
            "smtp",
            "smtp:allowlist",
            now + timedelta(seconds=1),
        )
        completed, created_tasks = await store.complete_task_and_enqueue(
            mqtt_task.id,
            lease_owner="w2",
            lease_epoch=1,
            state="failed",
            now=now + timedelta(seconds=1),
            error_code="mqtt_failed",
            enqueue_specs=[fallback_new, specs[0]],
        )
        assert completed.state == "failed"
        assert [task.channel for task in created_tasks] == ["smtp", "push"]
        assert created_tasks[0].state == "pending"
        assert created_tasks[1].id == first.id
        stored_fallback = await store.get_task(created_tasks[0].id)
        assert stored_fallback.state == "pending"

        # Exhausted attempt counts are not claimable.
        exhausted, _ = await store.enqueue_task(
            _spec(
                notification.id,
                owner_id,
                "webhook",
                "webhook:exhausted",
                now,
                max_attempts=1,
            ),
            now,
        )
        exhausted_ids = await store.list_due_task_ids(now)
        assert exhausted_ids == [exhausted.id]
        claimed_exhausted = await store.claim_due_task_by_id(
            exhausted_ids[0], now, lease_owner="w4", lease_seconds=10
        )
        assert claimed_exhausted is not None
        assert claimed_exhausted.id == exhausted.id
        await store.complete_task(
            exhausted.id,
            lease_owner="w4",
            lease_epoch=1,
            state="pending",
            now=now,
        )
        assert await store.list_due_task_ids(now) == []

        # Expired leases become unknown without resending.
        lease_task, _ = await store.enqueue_task(
            _spec(
                notification.id,
                owner_id,
                "webhook",
                "webhook:lease",
                now,
                expires_at=now + timedelta(seconds=60),
            ),
            now,
        )
        lease_ids = await store.list_due_task_ids(now)
        assert lease_ids == [lease_task.id]
        claimed_lease = await store.claim_due_task_by_id(
            lease_ids[0], now, lease_owner="dead", lease_seconds=10
        )
        assert claimed_lease is not None
        assert claimed_lease.id == lease_task.id
        recovered = await store.recover_expired_leases(now + timedelta(seconds=11))
        assert [task.id for task in recovered] == [lease_task.id]
        assert recovered[0].state == "unknown"
        assert recovered[0].last_error_code == "lease_expired"
        assert recovered[0].lease_owner is None and recovered[0].lease_until is None
        assert recovered[0].lease_epoch == 1
        due_after_recovery = await store.list_due_task_ids(now + timedelta(seconds=11))
        assert due_after_recovery == [created_tasks[0].id]
        claimed_after_recovery = await store.claim_due_task_by_id(
            due_after_recovery[0],
            now + timedelta(seconds=11),
            lease_owner="w6",
            lease_seconds=10,
        )
        assert claimed_after_recovery is not None
        assert claimed_after_recovery.id == created_tasks[0].id

        # Overdue pending/retry tasks expire to failed.
        overdue, _ = await store.enqueue_task(
            _spec(
                notification.id,
                owner_id,
                "mqtt",
                "mqtt:overdue",
                now + timedelta(seconds=100),
                expires_at=now + timedelta(seconds=5),
            ),
            now,
        )
        expired = await store.expire_tasks(now + timedelta(seconds=6))
        assert [task.id for task in expired] == [overdue.id]
        assert expired[0].state == "failed"
        assert expired[0].last_error_code == "delivery_expired"


def test_delivery_task_renew_lease_fencing(postgres_dsn: str) -> None:
    asyncio.run(_exercise_renew_lease(postgres_dsn))


async def _exercise_renew_lease(dsn: str) -> None:
    async with _env(dsn) as (store, _sessions, owner_id, now):
        notification, _ = await store.create(owner_id, _notification(), now)
        task, _ = await store.enqueue_task(
            _spec(notification.id, owner_id, "webhook", "webhook:renew", now), now
        )

        assert (
            await store.claim_due_task_by_id(
                uuid4(), now, lease_owner="w1", lease_seconds=10
            )
            is None
        )
        claimed = await store.claim_due_task_by_id(
            task.id, now, lease_owner="w1", lease_seconds=10
        )
        assert claimed is not None
        assert claimed.lease_epoch == 1
        assert (
            await store.claim_due_task_by_id(
                task.id, now, lease_owner="w2", lease_seconds=10
            )
            is None
        )

        renew_at = now + timedelta(seconds=5)
        renewed = await store.renew_task_lease(
            task.id,
            lease_owner="w1",
            lease_epoch=claimed.lease_epoch,
            lease_seconds=30,
            now=renew_at,
        )
        assert renewed.lease_owner == "w1"
        assert renewed.lease_epoch == claimed.lease_epoch
        assert renewed.lease_until == renew_at + timedelta(seconds=30)
        assert renewed.updated_at == renew_at

        with pytest.raises(NotificationLeaseLost):
            await store.renew_task_lease(
                task.id,
                lease_owner="w2",
                lease_epoch=claimed.lease_epoch,
                lease_seconds=30,
                now=renew_at,
            )
        with pytest.raises(NotificationLeaseLost):
            await store.renew_task_lease(
                task.id,
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch + 1,
                lease_seconds=30,
                now=renew_at,
            )
        with pytest.raises(NotificationMissing):
            await store.renew_task_lease(
                uuid4(),
                lease_owner="w1",
                lease_epoch=1,
                lease_seconds=30,
                now=renew_at,
            )

        await store.complete_task(
            task.id,
            lease_owner="w1",
            lease_epoch=claimed.lease_epoch,
            state="sent",
            now=renew_at,
            sent_at=renew_at,
        )
        with pytest.raises(NotificationLeaseLost):
            await store.renew_task_lease(
                task.id,
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch,
                lease_seconds=30,
                now=renew_at,
            )


def test_delivery_task_defer_restores_attempts_and_extends_expiry(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_defer_task(postgres_dsn))


async def _exercise_defer_task(dsn: str) -> None:
    async with _env(dsn) as (store, _sessions, owner_id, now):
        notification, _ = await store.create(owner_id, _notification(), now)
        task, _ = await store.enqueue_task(
            _spec(
                notification.id,
                owner_id,
                "webhook",
                "webhook:defer",
                now,
                expires_at=now + timedelta(seconds=60),
            ),
            now,
        )
        claimed = await store.claim_due_task_by_id(
            task.id, now, lease_owner="w1", lease_seconds=10
        )
        assert claimed is not None
        assert claimed.attempt_count == 1

        deferred_at = now + timedelta(seconds=5)
        new_due = now + timedelta(minutes=10)
        new_expiry = new_due + timedelta(seconds=60)

        with pytest.raises(NotificationMissing):
            await store.defer_task(
                uuid4(),
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch,
                next_attempt_at=new_due,
                expires_at=new_expiry,
                now=deferred_at,
            )
        with pytest.raises(NotificationLeaseLost):
            await store.defer_task(
                task.id,
                lease_owner="w2",
                lease_epoch=claimed.lease_epoch,
                next_attempt_at=new_due,
                expires_at=new_expiry,
                now=deferred_at,
            )
        with pytest.raises(NotificationLeaseLost):
            await store.defer_task(
                task.id,
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch + 1,
                next_attempt_at=new_due,
                expires_at=new_expiry,
                now=deferred_at,
            )

        deferred = await store.defer_task(
            task.id,
            lease_owner="w1",
            lease_epoch=claimed.lease_epoch,
            next_attempt_at=new_due,
            expires_at=new_expiry,
            now=deferred_at,
            error_code="quiet_hours_deferred",
        )
        assert deferred.state == "pending"
        assert deferred.lease_owner is None
        assert deferred.lease_until is None
        assert deferred.attempt_count == 0
        assert deferred.next_attempt_at == new_due
        assert deferred.expires_at == new_expiry
        assert deferred.last_error_code == "quiet_hours_deferred"
        assert deferred.updated_at == deferred_at

        # A pending task can no longer be deferred with the old lease.
        with pytest.raises(NotificationLeaseLost):
            await store.defer_task(
                task.id,
                lease_owner="w1",
                lease_epoch=claimed.lease_epoch,
                next_attempt_at=new_due,
                expires_at=new_expiry,
                now=deferred_at,
            )

        # The original expiry would have passed, but the extended expiry keeps
        # the deferred task alive for its new delivery window.
        assert await store.list_due_task_ids(now + timedelta(seconds=61)) == []
        assert await store.expire_tasks(now + timedelta(seconds=61)) == []
        assert await store.list_due_task_ids(new_due) == [task.id]
        reclaimed = await store.claim_due_task_by_id(
            task.id, new_due, lease_owner="w2", lease_seconds=10
        )
        assert reclaimed is not None
        assert reclaimed.attempt_count == 1


def _spec(
    notification_id: UUID,
    owner_id: UUID,
    channel: DeliveryTaskChannel,
    destination_ref: str,
    next_attempt_at: datetime,
    *,
    max_attempts: int = 3,
    expires_at: datetime | None = None,
) -> DeliveryTaskSpec:
    return DeliveryTaskSpec(
        notification_id=notification_id,
        owner_id=owner_id,
        channel=channel,
        destination_ref=destination_ref,
        max_attempts=max_attempts,
        next_attempt_at=next_attempt_at,
        expires_at=expires_at or (next_attempt_at + timedelta(seconds=3600)),
    )


def test_audit_owner_heartbeat_and_seed_from_config(postgres_dsn: str) -> None:
    asyncio.run(_exercise_audit_owner_seed(postgres_dsn))


async def _exercise_audit_owner_seed(dsn: str) -> None:
    async with _env(dsn) as (store, sessions, owner_id, now):
        assert await store.get_owner() == owner_id
        other = uuid4()
        await store.set_owner(other, now)
        assert await store.get_owner() == other
        await store.set_owner(owner_id, now)
        assert await store.get_owner() == owner_id

        notification, _ = await store.create(owner_id, _notification(), now)
        first = await store.append_audit(
            owner_id,
            "channel.test_sent",
            channel="webhook",
            notification_id=notification.id,
            detail="sent",
            now=now,
        )
        second = await store.append_audit(
            owner_id,
            "channel.updated",
            channel="smtp",
            detail="cleared",
            now=now + timedelta(seconds=1),
        )
        entries = await store.list_audit(owner_id)
        assert [entry.id for entry in entries] == [first.id, second.id]
        assert entries[0].channel == "webhook"
        assert entries[0].notification_id == notification.id
        assert entries[0].detail == "sent"
        assert entries[1].notification_id is None
        assert await store.list_audit(other) == []
        async with sessions() as session:
            raw_record = (
                await session.execute(
                    select(notification_audit.c.record).where(
                        notification_audit.c.event_id == first.id
                    )
                )
            ).scalar_one()
        assert raw_record["schema_version"] == "1"
        assert raw_record["channel"] == "webhook"

        await store.record_heartbeat("worker-1", now, status="ready")
        assert await store.get_heartbeat("worker-1") == (now, "ready")
        await store.record_heartbeat(
            "worker-1", now + timedelta(seconds=5), status="blocked"
        )
        assert await store.get_heartbeat("worker-1") == (
            now + timedelta(seconds=5),
            "blocked",
        )
        assert await store.get_heartbeat("worker-2") is None
        async with sessions() as session:
            roles = (
                (
                    await session.execute(
                        select(worker_heartbeat.c.role).where(
                            worker_heartbeat.c.role == "notify"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert roles == ["notify"]

        config = NotificationsConfig(
            routing=NotificationRouting(
                direct={"HIGH": ("webhook",)}, fallback={"HIGH": ("mqtt",)}
            ),
            smtp=SmtpSeedConfig(
                enabled=True,
                host="smtp.example.test",
                from_address="owner@example.test",
                password="smtp-s3cr3t",
            ),
            webhook=WebhookSeedConfig(
                enabled=True,
                url="https://hooks.example.test/notify",
                auth_type="bearer",
                secret="webhook-s3cr3t",
            ),
            mqtt=MqttSeedConfig(
                enabled=True,
                host="mqtt.example.test",
                topic="pda/notifications",
                password="mqtt-s3cr3t",
            ),
        )
        await store.seed_channels(owner_id, None, now)
        await store.seed_from_config(owner_id, config, now)
        channels = {
            record.kind: record for record in await store.list_channels(owner_id)
        }
        assert set(channels) == {"smtp", "webhook", "mqtt"}
        assert all(record.version == 1 for record in channels.values())
        assert all(record.has_secret for record in channels.values())
        assert await store.get_channel_secret(owner_id, "smtp") == "smtp-s3cr3t"
        assert await store.get_channel_secret(owner_id, "webhook") == "webhook-s3cr3t"
        assert await store.get_channel_secret(owner_id, "mqtt") == "mqtt-s3cr3t"
        assert await store.get_routing(owner_id) == config.routing

        edited = await store.save_channel(
            owner_id,
            "webhook",
            _webhook_config(enabled=False),
            now + timedelta(seconds=1),
            expected_version=1,
        )
        assert edited.version == 2 and edited.enabled is False
        custom_routing = NotificationRouting(direct={"LOW": ("smtp",)}, fallback={})
        await store.set_routing(owner_id, custom_routing, now + timedelta(seconds=1))

        await store.seed_from_config(owner_id, config, now + timedelta(seconds=2))
        reloaded = await store.get_channel(owner_id, "webhook")
        assert reloaded.version == 2
        assert reloaded.enabled is False
        assert await store.get_channel_secret(owner_id, "webhook") == "webhook-s3cr3t"
        assert await store.get_routing(owner_id) == custom_routing


def test_channel_and_routing_writes_append_redacted_audit(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_channel_routing_audit(postgres_dsn))


async def _exercise_channel_routing_audit(dsn: str) -> None:
    async with _env(dsn) as (store, sessions, owner_id, now):
        secret = "webhook-audit-s3cr3t"
        await store.save_channel(
            owner_id,
            "webhook",
            _webhook_config(),
            now,
            secret=secret,
        )
        await store.save_channel(
            owner_id,
            "webhook",
            _webhook_config(),
            now + timedelta(seconds=1),
            expected_version=1,
            clear_secret=True,
        )
        routing = NotificationRouting(direct={"HIGH": ("webhook",)}, fallback={})
        await store.set_routing_with_version(
            owner_id,
            routing,
            expected_version=0,
            now=now + timedelta(seconds=2),
        )

        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(
                            notification_audit.c.action,
                            notification_audit.c.record,
                        )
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
        assert [row["action"] for row in rows] == [
            "channel.updated",
            "channel.updated",
            "routing.updated",
        ]
        first, second, third = (row["record"] for row in rows)
        assert first == {
            "schema_version": "1",
            "kind": "webhook",
            "enabled": True,
            "has_secret": True,
            "allow_private_network": False,
            "version": 1,
        }
        assert second == {
            "schema_version": "1",
            "kind": "webhook",
            "enabled": True,
            "has_secret": False,
            "allow_private_network": False,
            "version": 2,
        }
        assert third == {"schema_version": "1", "version": 1}
        serialized = json.dumps([dict(row) for row in rows], default=str)
        assert secret not in serialized
        assert "hooks.example.test" not in serialized


def test_migration_updates_delivery_status_and_heartbeat_role(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_migration_constraints(postgres_dsn))


async def _exercise_migration_constraints(dsn: str) -> None:
    async with _env(dsn, revision="9f3b7c2e5a81") as (store, sessions, owner_id, now):
        notification, _ = await store.create(owner_id, _notification(), now)
        await store.record_delivery(
            owner_id,
            DeliveryRecord(
                id=uuid4(),
                notification_id=notification.id,
                owner_id=owner_id,
                channel="webhook",
                destination_ref="webhook:1",
                attempt=1,
                status="unknown",
                error_redacted="outcome_unknown",
            ),
        )
        await store.record_heartbeat("worker-1", now, status="ready")

        engine = create_engine(dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "e7c4a9b2d1f6")
                )
                await connection.commit()
        finally:
            await engine.dispose()

        engine = create_engine(dsn)
        sessions = create_sessionmaker(engine)
        try:
            async with sessions() as session, session.begin():
                tables = set(
                    (
                        await session.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = 'public'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert "notification_channel" not in tables
                assert "notification_delivery_task" not in tables
                assert "notification_audit" not in tables
                status = await session.scalar(
                    select(notification_delivery.c.status).where(
                        notification_delivery.c.notification_id == notification.id
                    )
                )
                assert status == "failed"
                assert (await session.scalar(select(worker_heartbeat.c.role))) is None
                savepoint = await session.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await session.execute(
                            insert(worker_heartbeat).values(
                                role="notify",
                                instance_id=uuid4(),
                                observed_at=now,
                                status="ready",
                            )
                        )
                finally:
                    await savepoint.rollback()
                savepoint = await session.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await session.execute(
                            update(notification_delivery)
                            .where(
                                notification_delivery.c.notification_id
                                == notification.id
                            )
                            .values(status="unknown")
                        )
                finally:
                    await savepoint.rollback()
        finally:
            await engine.dispose()


async def _upgrade_to(dsn: str, revision: str) -> None:
    engine = create_engine(dsn)
    try:
        async with engine.connect() as connection:

            def upgrade(sync_connection) -> None:
                cfg = migration_config()
                cfg.attributes["connection"] = sync_connection
                command.upgrade(cfg, revision)

            await connection.run_sync(upgrade)
            await connection.commit()
    finally:
        await engine.dispose()


def _downgrade_to(sync_connection, revision: str) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    command.downgrade(cfg, revision)


def test_server_env_config_accepts_notifications_section() -> None:
    default = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
        }
    )
    assert default.notifications is None
    configured = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
            "notifications": {
                "smtp": {
                    "enabled": True,
                    "host": "smtp.example.test",
                    "from_address": "owner@example.test",
                    "password": "smtp-s3cr3t",
                },
                "routing": {
                    "direct": {"HIGH": ["webhook"]},
                    "fallback": {"HIGH": ["mqtt"]},
                },
            },
        }
    )
    assert configured.notifications is not None
    assert configured.notifications.smtp is not None
    assert configured.notifications.smtp.password == "smtp-s3cr3t"
    assert configured.notifications.routing is not None
    assert configured.notifications.routing.direct["HIGH"] == ("webhook",)
    rendered = json.dumps(configured.model_dump(mode="json"))
    assert "smtp-s3cr3t" not in rendered


def test_channel_table_rejects_invalid_kind_and_secret_pair(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_channel_constraints(postgres_dsn))


async def _exercise_channel_constraints(dsn: str) -> None:
    async with (
        _env(dsn) as (_store, sessions, owner_id, now),
        sessions() as session,
        session.begin(),
    ):
        savepoint = await session.begin_nested()
        try:
            with pytest.raises(IntegrityError):
                await session.execute(
                    insert(notification_channel).values(
                        id=uuid4(),
                        owner_id=owner_id,
                        kind="sms",
                        enabled=False,
                        config={},
                        version=1,
                        created_at=now,
                        updated_at=now,
                    )
                )
        finally:
            await savepoint.rollback()
        savepoint = await session.begin_nested()
        try:
            with pytest.raises(IntegrityError):
                await session.execute(
                    insert(notification_channel).values(
                        id=uuid4(),
                        owner_id=owner_id,
                        kind="smtp",
                        enabled=False,
                        config={},
                        secret_cipher=b"cipher",
                        secret_key_version=None,
                        version=1,
                        created_at=now,
                        updated_at=now,
                    )
                )
        finally:
            await savepoint.rollback()
        await session.execute(
            insert(notification_channel).values(
                id=uuid4(),
                owner_id=owner_id,
                kind="smtp",
                enabled=False,
                config={},
                version=1,
                created_at=now,
                updated_at=now,
            )
        )
