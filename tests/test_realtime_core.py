"""Seam: persistence realtime core - owner stream sequence, dedup, cursor, merge, transient hub."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.chat import ChatEvent, ChatLifecycle, LifecyclePayload
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.realtime import (
    OwnerEvent,
    TransientOwnerEventHub,
    allocate_owner_seq,
    append_owner_event,
    merge_realtime_events,
    read_owner_events,
    transient_conversation_changed,
)
from pda_persistence.schema import owner, realtime_event

ENVELOPE_KEYS = {
    "event_id",
    "schema_version",
    "type",
    "occurred_at",
    "trace_id",
    "stream_id",
    "seq",
    "payload",
}


@asynccontextmanager
async def _database(
    dsn: str,
    owner_id: UUID,
    *,
    pool_size: int = 4,
    command_timeout: float = 3.0,
) -> AsyncGenerator[async_sessionmaker[AsyncSession]]:
    assert await apply_migrations(dsn) != []
    engine = create_engine(
        dsn, pool_size=pool_size, pool_timeout=3.0, command_timeout=command_timeout
    )
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        yield sessions
    finally:
        await engine.dispose()


def test_allocate_owner_seq_is_monotonic_and_owner_scoped(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_allocate(postgres_dsn))


async def _exercise_allocate(dsn: str) -> None:
    owner_id = uuid4()
    async with _database(dsn, owner_id) as sessions:
        async with sessions() as session, session.begin():
            first = await allocate_owner_seq(session, owner_id)
            second = await allocate_owner_seq(session, owner_id)
        assert (first, second) == (1, 2)

        async with sessions() as session, session.begin():
            with pytest.raises(LookupError, match="owner_missing"):
                await allocate_owner_seq(session, uuid4())

        async with sessions() as session:
            stored = await session.scalar(
                select(owner.c.event_sequence).where(owner.c.id == owner_id)
            )
        assert stored == 2


def test_append_owner_event_dedup_is_idempotent_and_returns_existing(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_dedup(postgres_dsn))


async def _exercise_dedup(dsn: str) -> None:
    owner_id = uuid4()
    stream_id = uuid4()
    trace_id = uuid4()
    occurred_at = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    async with _database(dsn, owner_id) as sessions:
        async with sessions() as session, session.begin():
            first = await append_owner_event(
                session,
                owner_id,
                "notification.created",
                stream_id=stream_id,
                payload={"notification_id": "n-1"},
                trace_id=trace_id,
                occurred_at=occurred_at,
                dedup_key="notif:n-1",
            )
            again = await append_owner_event(
                session,
                owner_id,
                "notification.created",
                stream_id=stream_id,
                payload={"notification_id": "n-1"},
                dedup_key="notif:n-1",
            )
            other_type = await append_owner_event(
                session,
                owner_id,
                "notification.read",
                stream_id=stream_id,
                payload={"notification_id": "n-1"},
                dedup_key="notif:n-1",
            )
        assert first.seq == 1
        assert first.trace_id == trace_id
        assert first.occurred_at == occurred_at
        assert first.payload == {"notification_id": "n-1"}
        assert again == first
        assert other_type.seq == 2
        async with sessions() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(realtime_event)
                .where(realtime_event.c.owner_id == owner_id)
            )
        assert count == 2


def test_append_owner_event_concurrent_sessions_monotonic_seq(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_concurrent_seq(postgres_dsn))


async def _exercise_concurrent_seq(dsn: str) -> None:
    owner_id = uuid4()
    stream_id = uuid4()
    workers = 6
    async with _database(
        dsn, owner_id, pool_size=workers + 2, command_timeout=10.0
    ) as sessions:

        async def append(index: int) -> OwnerEvent:
            async with sessions() as session, session.begin():
                return await append_owner_event(
                    session,
                    owner_id,
                    "emotion.updated",
                    stream_id=stream_id,
                    payload={"index": index},
                )

        events = await asyncio.gather(*(append(index) for index in range(workers)))
        assert sorted(event.seq for event in events) == list(range(1, workers + 1))
        assert len({event.event_id for event in events}) == workers
        assert len({event.seq for event in events}) == workers

        async with sessions() as session:
            stored = await read_owner_events(session, owner_id, 0, 100)
            stored_seq = await session.scalar(
                select(owner.c.event_sequence).where(owner.c.id == owner_id)
            )
        assert [event.seq for event in stored] == list(range(1, workers + 1))
        assert sorted(event.event_id for event in stored) == sorted(
            event.event_id for event in events
        )
        assert stored_seq == workers


def test_append_owner_event_concurrent_dedup_key_returns_single_event(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_concurrent_dedup(postgres_dsn))


async def _exercise_concurrent_dedup(dsn: str) -> None:
    owner_id = uuid4()
    stream_id = uuid4()
    workers = 6
    async with _database(
        dsn, owner_id, pool_size=workers + 2, command_timeout=10.0
    ) as sessions:

        async def append(_index: int) -> OwnerEvent:
            async with sessions() as session, session.begin():
                return await append_owner_event(
                    session,
                    owner_id,
                    "notification.created",
                    stream_id=stream_id,
                    payload={"notification_id": "n-concurrent"},
                    dedup_key="notif:n-concurrent",
                )

        events = await asyncio.gather(*(append(index) for index in range(workers)))
        assert len({event.event_id for event in events}) == 1
        assert len({event.seq for event in events}) == 1
        assert events[0].seq == 1

        async with sessions() as session:
            stored = await read_owner_events(session, owner_id, 0, 10)
            stored_seq = await session.scalar(
                select(owner.c.event_sequence).where(owner.c.id == owner_id)
            )
        assert [event.event_id for event in stored] == [events[0].event_id]
        assert stored_seq == 1


def test_append_owner_event_rejects_unknown_type_and_non_object_payload(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_reject(postgres_dsn))


async def _exercise_reject(dsn: str) -> None:
    owner_id = uuid4()
    stream_id = uuid4()
    async with _database(dsn, owner_id) as sessions:
        async with sessions() as session, session.begin():
            with pytest.raises(ValueError):
                await append_owner_event(
                    session,
                    owner_id,
                    cast(Any, "unknown.event"),
                    stream_id=stream_id,
                    payload={},
                )
            with pytest.raises(ValueError):
                await append_owner_event(
                    session,
                    owner_id,
                    "emotion.updated",
                    stream_id=stream_id,
                    payload=cast(Any, ["not", "an", "object"]),
                )
        async with sessions() as session:
            count = await session.scalar(
                select(func.count()).select_from(realtime_event)
            )
        assert count == 0


def test_append_owner_event_accepts_character_changed(postgres_dsn: str) -> None:
    asyncio.run(_exercise_character_changed(postgres_dsn))


async def _exercise_character_changed(dsn: str) -> None:
    owner_id = uuid4()
    stream_id = uuid4()
    async with _database(dsn, owner_id) as sessions:
        async with sessions() as session, session.begin():
            event = await append_owner_event(
                session,
                owner_id,
                "character.changed",
                stream_id=stream_id,
                payload={
                    "character_id": str(uuid4()),
                    "bundle_version": 2,
                    "generation_id": str(uuid4()),
                    "epoch": 2,
                    "active_version": 2,
                    "event_seq": 0,
                },
            )
        assert event.type == "character.changed"
        assert event.seq == 1


def test_read_owner_events_after_cursor_and_limit(postgres_dsn: str) -> None:
    asyncio.run(_exercise_read(postgres_dsn))


async def _exercise_read(dsn: str) -> None:
    owner_id = uuid4()
    stream_id = uuid4()
    base = datetime(2026, 12, 26, 11, 0, tzinfo=UTC)
    async with _database(dsn, owner_id) as sessions:
        async with sessions() as session, session.begin():
            for index in range(5):
                await append_owner_event(
                    session,
                    owner_id,
                    "emotion.updated",
                    stream_id=stream_id,
                    payload={"index": index},
                    occurred_at=base + timedelta(seconds=index),
                )
        async with sessions() as session:
            page = await read_owner_events(session, owner_id, 0, 2)
            rest = await read_owner_events(session, owner_id, 2, 10)
            empty = await read_owner_events(session, owner_id, 5, 10)
            foreign = await read_owner_events(session, uuid4(), 0, 10)
        assert [event.seq for event in page] == [1, 2]
        assert [event.seq for event in rest] == [3, 4, 5]
        assert [event.payload["index"] for event in rest] == [2, 3, 4]
        assert rest[0].occurred_at == base + timedelta(seconds=2)
        assert rest[0].stream_id == stream_id
        assert rest[0].type == "emotion.updated"
        assert empty == []
        assert foreign == []


def test_merge_realtime_events_orders_by_time_with_owner_first_on_tie() -> None:
    base = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    stream_id = uuid4()
    trace_id = uuid4()

    def chat_event(seq: int, occurred_at: datetime) -> ChatEvent:
        return ChatLifecycle(
            event_id=uuid4(),
            schema_version=1,
            occurred_at=occurred_at,
            trace_id=trace_id,
            stream_id=stream_id,
            seq=seq,
            type="chat.completed",
            payload=LifecyclePayload(),
        )

    def owner_event(seq: int, occurred_at: datetime) -> OwnerEvent:
        return OwnerEvent(
            event_id=uuid4(),
            occurred_at=occurred_at,
            trace_id=trace_id,
            stream_id=stream_id,
            seq=seq,
            type="notification.created",
            payload={"notification_id": str(uuid4())},
        )

    tie = base + timedelta(seconds=1)
    chat_early = chat_event(3, base)
    owner_tie_first = owner_event(1, tie)
    owner_tie_second = owner_event(2, tie)
    chat_tie_first = chat_event(0, tie)
    chat_tie_second = chat_event(1, tie)
    owner_late = owner_event(4, base + timedelta(seconds=2))

    merged = merge_realtime_events(
        [chat_tie_second, chat_early, chat_tie_first],
        [owner_late, owner_tie_second, owner_tie_first],
    )
    assert merged == [
        chat_early,
        owner_tie_first,
        owner_tie_second,
        chat_tie_first,
        chat_tie_second,
        owner_late,
    ]


def test_transient_conversation_changed_envelope_is_seq_zero_and_not_persisted(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_transient(postgres_dsn))


async def _exercise_transient(dsn: str) -> None:
    owner_id = uuid4()
    conversation_id = uuid4()
    trace_id = uuid4()
    async with _database(dsn, owner_id) as sessions:
        hub = TransientOwnerEventHub()
        subscription = hub.subscribe(owner_id)
        event = transient_conversation_changed(
            owner_id,
            conversation_id=conversation_id,
            active=True,
            ephemeral=True,
            event_seq=7,
            trace_id=trace_id,
        )
        assert set(event) == ENVELOPE_KEYS
        assert event["seq"] == 0
        assert event["schema_version"] == 1
        assert event["type"] == "conversation.changed"
        assert event["stream_id"] == str(owner_id)
        assert event["trace_id"] == str(trace_id)
        assert event["payload"] == {
            "conversation_id": str(conversation_id),
            "active": True,
            "ephemeral": True,
            "event_seq": 7,
        }

        no_conversation = transient_conversation_changed(
            owner_id,
            conversation_id=None,
            active=False,
            ephemeral=False,
        )
        assert no_conversation["payload"] == {
            "conversation_id": None,
            "active": False,
            "ephemeral": False,
            "event_seq": 0,
        }

        hub.publish(owner_id, event)
        assert await subscription.wait(0.1) is True
        assert subscription.drain() == [event]
        assert subscription.drain() == []
        assert await subscription.wait(0.01) is False
        hub.unsubscribe(owner_id, subscription)
        hub.publish(owner_id, event)
        assert subscription.drain() == []

        async with sessions() as session:
            count = await session.scalar(
                select(func.count()).select_from(realtime_event)
            )
        assert count == 0
