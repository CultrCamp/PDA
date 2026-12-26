"""Seam: PostgreSQL proactive policy, recent activity and delivery stores."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select

from pda_notifications.proactive import (
    ProactiveCategoryPolicy,
    ProactivePolicy,
    ProactiveProposalPayload,
    ProactiveResolutionCode,
    ProactiveSettingCategory,
)
from pda_notifications.proactive_store import ProactivePolicyConflict
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.proactive import (
    PostgresProactiveDeliveryStore,
    PostgresProactivePolicyStore,
    PostgresRecentActivityReader,
    ProactiveConflict,
    ProactiveUnavailable,
)
from pda_persistence.schema import (
    chat_job,
    conversation,
    job,
    message,
    owner,
    persona,
)
from pda_scheduler.proactive import PROACTIVE_DELIVERY_KIND

T0 = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _make_proposal(
    *,
    dedup_key: str = "greeting:2026-12-26",
    category: str = "greeting",
    due_at: datetime = T0,
) -> ProactiveProposalPayload:
    return ProactiveProposalPayload.model_validate(
        {
            "rule_id": "greeting-rule",
            "trigger": "greeting",
            "category": category,
            "due_at": due_at,
            "decision": "send",
            "reason_code": "due",
            "severity": "NORMAL",
            "channel": "push",
            "content": "좋은 아침입니다.",
            "dedup_key": dedup_key,
            "created_at": due_at,
        }
    )


async def _setup(dsn: str):
    assert await apply_migrations(dsn, Path("migrations")) != []
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    return engine, sessions


async def _insert_owner(sessions, owner_id: UUID) -> None:
    async with sessions() as session, session.begin():
        await session.execute(insert(owner).values(id=owner_id))


def test_proactive_policy_store_version_roundtrip_and_conflict(
    postgres_dsn: str,
) -> None:
    asyncio.run(_policy_exercise(postgres_dsn))


async def _policy_exercise(dsn: str) -> None:
    engine, sessions = await _setup(dsn)
    try:
        owner_id = uuid4()
        await _insert_owner(sessions, owner_id)
        store = PostgresProactivePolicyStore(sessions)

        assert issubclass(ProactiveConflict, ProactivePolicyConflict)

        default_policy, version = await store.get(owner_id)
        assert default_policy == ProactivePolicy()
        assert version == 0

        categories: dict[ProactiveSettingCategory, ProactiveCategoryPolicy] = {
            "greeting": ProactiveCategoryPolicy(enabled=True, consent=True)
        }
        updated = ProactivePolicy(enabled=True, categories=categories)
        saved, next_version = await store.set(
            owner_id, updated, expected_version=0, now=T0
        )
        assert saved == updated
        assert next_version == 1

        loaded, loaded_version = await store.get(owner_id)
        assert loaded == updated
        assert loaded_version == 1

        with pytest.raises(ProactiveConflict):
            await store.set(owner_id, updated, expected_version=0, now=T0)

        loaded_after, loaded_after_version = await store.get(owner_id)
        assert loaded_after == updated
        assert loaded_after_version == 1

        with pytest.raises(ProactiveUnavailable):
            await store.set(uuid4(), updated, expected_version=0, now=T0)
    finally:
        await engine.dispose()


def test_recent_activity_reads_owner_user_messages_only(postgres_dsn: str) -> None:
    asyncio.run(_activity_exercise(postgres_dsn))


async def _seed_message(
    session,
    *,
    conversation_id: UUID,
    sequence: int,
    role: str,
    created_at: datetime,
    expired: bool = False,
) -> None:
    turn_id = uuid4()
    await session.execute(
        insert(chat_job).values(
            id=turn_id,
            conversation_id=conversation_id,
            input_sequence=sequence,
            idempotency_key=uuid4(),
            trace_id=uuid4(),
            state="queued",
        )
    )
    await session.execute(
        insert(message).values(
            id=uuid4(),
            conversation_id=conversation_id,
            turn_id=turn_id,
            sequence=sequence,
            role=role,
            content_cipher=None if expired else b"cipher",
            key_version=None if expired else 1,
            created_at=created_at,
            expired_at=created_at if expired else None,
        )
    )


async def _activity_exercise(dsn: str) -> None:
    engine, sessions = await _setup(dsn)
    try:
        owner_one = uuid4()
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_one))
            persona_one = uuid4()
            await session.execute(
                insert(persona).values(
                    id=persona_one,
                    owner_id=owner_one,
                    name="one",
                    core_version=1,
                )
            )
            conversation_one = uuid4()
            await session.execute(
                insert(conversation).values(
                    id=conversation_one,
                    owner_id=owner_one,
                    persona_id=persona_one,
                    active=False,
                )
            )

            await _seed_message(
                session,
                conversation_id=conversation_one,
                sequence=1,
                role="user",
                created_at=T0 - timedelta(minutes=10),
            )
            await _seed_message(
                session,
                conversation_id=conversation_one,
                sequence=2,
                role="user",
                created_at=T0 + timedelta(minutes=1),
            )
            await _seed_message(
                session,
                conversation_id=conversation_one,
                sequence=3,
                role="assistant",
                created_at=T0 + timedelta(minutes=1),
            )
            await _seed_message(
                session,
                conversation_id=conversation_one,
                sequence=4,
                role="user",
                created_at=T0 + timedelta(minutes=2),
                expired=True,
            )
            await _seed_message(
                session,
                conversation_id=conversation_one,
                sequence=5,
                role="user",
                created_at=T0 + timedelta(minutes=2),
            )
            await _seed_message(
                session,
                conversation_id=conversation_one,
                sequence=6,
                role="user",
                created_at=T0 + timedelta(minutes=10),
            )

        reader = PostgresRecentActivityReader(sessions)
        window = await reader.read(owner_one, since=T0, until=T0 + timedelta(minutes=5))
        assert window.interactions == 2
        assert window.last_at == T0 + timedelta(minutes=2)

        since_only = await reader.read(owner_one, since=T0)
        assert since_only.interactions == 3
        assert since_only.last_at == T0 + timedelta(minutes=10)

        missing = await reader.read(uuid4(), since=T0, until=T0 + timedelta(minutes=5))
        assert missing.interactions == 0
        assert missing.last_at is None
    finally:
        await engine.dispose()


def test_delivery_enqueue_dedup_claim_defer_finish_count_and_cooldown(
    postgres_dsn: str,
) -> None:
    asyncio.run(_delivery_exercise(postgres_dsn))


async def _delivery_exercise(dsn: str) -> None:
    engine, sessions = await _setup(dsn)
    try:
        owner_id = uuid4()
        await _insert_owner(sessions, owner_id)
        store = PostgresProactiveDeliveryStore(sessions)
        proposal = _make_proposal(
            dedup_key="greeting:2026-12-26",
            category="greeting",
            due_at=T0 + timedelta(minutes=5),
        )

        first = await store.enqueue(owner_id, proposal, now=T0)
        second = await store.enqueue(owner_id, proposal, now=T0)
        assert second.id == first.id
        assert first.owner_id == owner_id
        assert first.proposal == proposal

        async with sessions() as session:
            row = (
                (await session.execute(select(job).where(job.c.id == UUID(first.id))))
                .mappings()
                .one()
            )
        assert row["kind"] == PROACTIVE_DELIVERY_KIND
        assert row["state"] == "queued"
        assert int(row["priority_base"]) == 3
        assert int(row["priority_effective"]) == 3
        assert row["due_at"] == proposal.due_at
        assert row["payload"] == proposal.model_dump(mode="json")
        assert (
            row["request_hash"]
            == hashlib.sha256(proposal.model_dump_json().encode("utf-8")).hexdigest()
        )
        assert int(row["max_attempts"]) == 3
        assert int(row["attempts"]) == 0

        assert await store.claim_due(owner_id, "worker-1", now=T0) is None
        claim = await store.claim_due(
            owner_id, "worker-1", now=T0 + timedelta(minutes=5)
        )
        assert claim is not None
        assert claim.id == first.id
        assert claim.worker_id == "worker-1"
        assert claim.proposal == proposal
        assert claim.lease_epoch == 1
        assert claim.attempts == 1
        assert claim.due_at == proposal.due_at
        assert (
            await store.claim_due(owner_id, "worker-2", now=T0 + timedelta(minutes=5))
            is None
        )

        deferred_until = T0 + timedelta(minutes=30)
        await store.defer(claim, due_at=deferred_until, now=T0 + timedelta(minutes=5))
        assert (
            await store.claim_due(owner_id, "worker-2", now=T0 + timedelta(minutes=29))
            is None
        )
        reclaimed = await store.claim_due(owner_id, "worker-2", now=deferred_until)
        assert reclaimed is not None
        assert reclaimed.id == first.id
        assert reclaimed.worker_id == "worker-2"
        # Deferral refunds the claim attempt, matching scheduler yield semantics.
        assert reclaimed.attempts == 1
        assert reclaimed.lease_epoch == 2

        with pytest.raises(ValueError):
            await store.finish(
                claim,
                resolution=ProactiveResolutionCode.DELIVER,
                now=deferred_until,
            )

        notification_id = uuid4()
        await store.finish(
            reclaimed,
            resolution=ProactiveResolutionCode.DELIVER,
            notification_id=notification_id,
            now=deferred_until,
        )
        async with sessions() as session:
            done = (
                (await session.execute(select(job).where(job.c.id == UUID(first.id))))
                .mappings()
                .one()
            )
        assert done["state"] == "succeeded"
        assert (
            done["result_ref"]
            == f"proactive-resolution:deliver:notification:{notification_id}"
        )
        assert done["lease_owner"] is None
        assert done["lease_until"] is None

        window_end = T0 + timedelta(hours=1)
        assert await store.count_delivered(owner_id, since=T0, until=window_end) == 1
        assert (
            await store.count_delivered(
                owner_id, since=T0, until=window_end, category="greeting"
            )
            == 1
        )
        assert (
            await store.count_delivered(
                owner_id, since=T0, until=window_end, category="schedule"
            )
            == 0
        )
        assert (
            await store.count_delivered(owner_id, since=T0, until=deferred_until) == 0
        )
        assert await store.last_delivered_at(owner_id) == deferred_until
        assert (
            await store.last_delivered_at(owner_id, category="greeting")
            == deferred_until
        )
        assert await store.last_delivered_at(owner_id, category="schedule") is None
        assert await store.has_delivered_dedup(owner_id, proposal.dedup_key) is True
        assert await store.has_delivered_dedup(owner_id, "greeting:other") is False

        skipped = _make_proposal(
            dedup_key="greeting:skipped",
            category="greeting",
            due_at=deferred_until,
        )
        await store.enqueue(owner_id, skipped, now=deferred_until)
        skip_claim = await store.claim_due(owner_id, "worker-3", now=deferred_until)
        assert skip_claim is not None
        await store.finish(
            skip_claim,
            resolution=ProactiveResolutionCode.SKIP_CAP,
            now=deferred_until,
        )
        assert await store.count_delivered(owner_id, since=T0, until=window_end) == 1
        assert await store.has_delivered_dedup(owner_id, "greeting:skipped") is False
        assert await store.last_delivered_at(owner_id) == deferred_until
        assert (
            await store.claim_due(owner_id, "worker-3", now=T0 + timedelta(hours=2))
            is None
        )
    finally:
        await engine.dispose()


def test_delivery_cancel_pending_cancels_queued_and_marks_running_cancel_pending(
    postgres_dsn: str,
) -> None:
    asyncio.run(_cancel_exercise(postgres_dsn))


async def _cancel_exercise(dsn: str) -> None:
    engine, sessions = await _setup(dsn)
    try:
        owner_id = uuid4()
        await _insert_owner(sessions, owner_id)
        store = PostgresProactiveDeliveryStore(sessions)

        queued = _make_proposal(
            dedup_key="greeting:queued",
            category="greeting",
            due_at=T0 + timedelta(hours=1),
        )
        running = _make_proposal(
            dedup_key="greeting:running",
            category="greeting",
            due_at=T0,
        )
        queued_claim = await store.enqueue(owner_id, queued, now=T0)
        running_claim = await store.enqueue(owner_id, running, now=T0)
        claim = await store.claim_due(owner_id, "worker-1", now=T0)
        assert claim is not None
        assert claim.id == running_claim.id

        assert await store.cancel_pending(owner_id, now=T0 + timedelta(seconds=5)) == 2
        assert await store.cancel_pending(owner_id, now=T0 + timedelta(seconds=10)) == 0

        async with sessions() as session:
            rows = {
                row["id"]: row
                for row in (
                    (
                        await session.execute(
                            select(job).where(job.c.owner_id == owner_id)
                        )
                    )
                    .mappings()
                    .all()
                )
            }
        queued_row = rows[UUID(queued_claim.id)]
        assert queued_row["state"] == "cancelled"
        assert queued_row["cancel_reason"] == "user_stop"
        assert queued_row["lease_owner"] is None
        assert queued_row["lease_until"] is None
        running_row = rows[UUID(running_claim.id)]
        assert running_row["state"] == "cancel_pending"
        assert running_row["cancel_reason"] == "user_stop"
        assert running_row["lease_owner"] == "worker-1"
        assert running_row["lease_until"] is not None

        assert (
            await store.claim_due(owner_id, "worker-2", now=T0 + timedelta(hours=2))
            is None
        )
    finally:
        await engine.dispose()


def test_delivery_fail_dead_letters_at_max_attempts(postgres_dsn: str) -> None:
    asyncio.run(_fail_exercise(postgres_dsn))


async def _fail_exercise(dsn: str) -> None:
    engine, sessions = await _setup(dsn)
    try:
        owner_id = uuid4()
        await _insert_owner(sessions, owner_id)
        store = PostgresProactiveDeliveryStore(sessions)
        proposal = _make_proposal(
            dedup_key="greeting:retry",
            category="greeting",
            due_at=T0,
        )
        await store.enqueue(owner_id, proposal, now=T0)

        first = await store.claim_due(owner_id, "worker-1", now=T0)
        assert first is not None
        assert first.attempts == 1

        # An expired running lease is recovered and re-claimed.
        recovered = await store.claim_due(
            owner_id, "worker-2", now=T0 + timedelta(seconds=30)
        )
        assert recovered is not None
        assert recovered.id == first.id
        assert recovered.attempts == 2
        assert recovered.lease_epoch == 2
        assert recovered.worker_id == "worker-2"

        retry_at = T0 + timedelta(seconds=90)
        await store.fail(
            recovered,
            error_code="E_TEMP",
            retry_at=retry_at,
            now=T0 + timedelta(seconds=31),
        )
        async with sessions() as session:
            row = (
                (await session.execute(select(job).where(job.c.id == UUID(first.id))))
                .mappings()
                .one()
            )
        assert row["state"] == "retry_wait"
        assert row["next_attempt_at"] == retry_at
        assert row["last_error_code"] == "E_TEMP"
        assert row["lease_owner"] is None
        assert row["lease_until"] is None

        assert (
            await store.claim_due(
                owner_id, "worker-3", now=retry_at - timedelta(seconds=1)
            )
            is None
        )
        third = await store.claim_due(owner_id, "worker-3", now=retry_at)
        assert third is not None
        assert third.attempts == 3
        assert third.lease_epoch == 3

        await store.fail(
            third,
            error_code="E_FINAL",
            retry_at=retry_at + timedelta(minutes=1),
            now=retry_at,
        )
        async with sessions() as session:
            row = (
                (await session.execute(select(job).where(job.c.id == UUID(first.id))))
                .mappings()
                .one()
            )
        assert row["state"] == "dead_letter"
        assert row["last_error_code"] == "E_FINAL"
        assert row["lease_owner"] is None
        assert row["lease_until"] is None
        assert (
            await store.claim_due(
                owner_id, "worker-4", now=retry_at + timedelta(hours=1)
            )
            is None
        )
    finally:
        await engine.dispose()
