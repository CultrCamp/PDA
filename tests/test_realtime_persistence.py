"""Seam: persistence realtime WU-3 - conversation.changed persistence and transient temporary events."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence import postgres as postgres_module
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.postgres import PostgresChat
from pda_persistence.realtime import append_owner_event
from pda_persistence.retention import PostgresRetentionStore
from pda_persistence.routing import RoutingChat
from pda_persistence.schema import (
    conversation,
    owner,
    persona,
    persona_traits,
    realtime_event,
)
from pda_persistence.settings import ChatCipher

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


def _cipher() -> ChatCipher:
    return ChatCipher({1: bytes(range(32))}, 1)


@asynccontextmanager
async def _database(
    dsn: str,
) -> AsyncGenerator[async_sessionmaker[AsyncSession]]:
    assert await apply_migrations(dsn, Path("migrations")) != []
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        yield sessions
    finally:
        await engine.dispose()


async def _seed_owner(
    sessions: async_sessionmaker[AsyncSession],
    owner_id: UUID,
    *,
    conversation_created_at: datetime | None = None,
) -> tuple[UUID, UUID]:
    persona_id = uuid4()
    conversation_id = uuid4()
    async with sessions() as session, session.begin():
        await session.execute(insert(owner).values(id=owner_id))
        await session.execute(
            insert(persona).values(
                id=persona_id, owner_id=owner_id, name="Main", core_version=1
            )
        )
        await session.execute(
            insert(persona_traits).values(persona_id=persona_id, tone="concise")
        )
        values: dict[str, Any] = {
            "id": conversation_id,
            "owner_id": owner_id,
            "persona_id": persona_id,
        }
        if conversation_created_at is not None:
            values["created_at"] = conversation_created_at
        await session.execute(insert(conversation).values(**values))
    return persona_id, conversation_id


def test_archive_active_conversation_appends_conversation_changed_with_new_event_seq_zero(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_archive(postgres_dsn))


async def _exercise_archive(dsn: str) -> None:
    owner_id = uuid4()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    trace_id = uuid4()
    async with _database(dsn) as sessions:
        _, old_id = await _seed_owner(sessions, owner_id)
        chat = PostgresChat(sessions, _cipher())

        archived = await chat.archive_conversation(
            owner_id, old_id, now, trace_id=trace_id
        )
        assert archived.id == old_id
        assert archived.active is False
        assert archived.status == "archived"

        new_active = await chat.active(owner_id)
        assert new_active.id != old_id
        assert new_active.active is True

        events = await chat.owner_events(owner_id, 0, 10)
        assert len(events) == 1
        event = events[0]
        assert event.type == "conversation.changed"
        assert event.seq == 1
        assert event.stream_id == owner_id
        assert event.trace_id == trace_id
        assert event.occurred_at == now
        assert event.payload == {
            "conversation_id": str(new_active.id),
            "active": True,
            "ephemeral": False,
            "event_seq": 0,
        }

        # Archiving an already archived conversation does not switch the active one.
        await chat.archive_conversation(owner_id, old_id, now, trace_id=uuid4())
        assert [item.event_id for item in await chat.owner_events(owner_id, 0, 10)] == [
            event.event_id
        ]


def test_delete_active_conversation_appends_conversation_changed_same_tx(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(_exercise_delete(postgres_dsn, monkeypatch))


async def _exercise_delete(dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    owner_id = uuid4()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    trace_id = uuid4()
    async with _database(dsn) as sessions:
        _, old_id = await _seed_owner(sessions, owner_id)
        chat = PostgresChat(sessions, _cipher())

        async def _boom(*args: Any, **kwargs: Any) -> None:
            del args, kwargs
            raise RuntimeError("append_failed")

        # The event append shares the delete transaction: a failure rolls back all.
        with monkeypatch.context() as patch:
            patch.setattr(postgres_module, "append_realtime_event", _boom)
            with pytest.raises(RuntimeError, match="append_failed"):
                await chat.delete_conversation(owner_id, old_id, now, trace_id=trace_id)

        still_active = await chat.active(owner_id)
        assert still_active.id == old_id
        assert await chat.owner_events(owner_id, 0, 10) == []
        async with sessions() as session:
            assert (
                await session.scalar(select(func.count()).select_from(conversation))
                == 1
            )

        await chat.delete_conversation(owner_id, old_id, now, trace_id=trace_id)
        replacement = await chat.active(owner_id)
        assert replacement.id != old_id
        assert replacement.active is True

        events = await chat.owner_events(owner_id, 0, 10)
        assert len(events) == 1
        event = events[0]
        assert event.type == "conversation.changed"
        assert event.seq == 1
        assert event.stream_id == owner_id
        assert event.trace_id == trace_id
        assert event.occurred_at == now
        assert event.payload == {
            "conversation_id": str(replacement.id),
            "active": True,
            "ephemeral": False,
            "event_seq": 0,
        }


def test_cleanup_expired_archives_stale_active_and_appends_conversation_changed(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_cleanup_archive(postgres_dsn))


async def _exercise_cleanup_archive(dsn: str) -> None:
    owner_id = uuid4()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    async with _database(dsn) as sessions:
        _, old_id = await _seed_owner(
            sessions, owner_id, conversation_created_at=now - timedelta(days=10)
        )
        retention = PostgresRetentionStore(sessions)
        await retention.set(
            owner_id,
            retention_days=7,
            archive_days=1,
            expected_version=0,
            now=now - timedelta(days=10),
        )
        chat = PostgresChat(sessions, _cipher())

        result = await chat.cleanup_expired(owner_id, now)
        assert result.messages_expired == 0
        assert result.conversations_archived == 1

        archived = await chat.conversation(owner_id, old_id)
        assert archived.status == "archived"
        assert archived.active is False
        new_active = await chat.active(owner_id)
        assert new_active.id != old_id

        events = await chat.owner_events(owner_id, 0, 10)
        assert len(events) == 1
        event = events[0]
        assert event.type == "conversation.changed"
        assert event.stream_id == owner_id
        assert event.occurred_at == now
        assert event.payload == {
            "conversation_id": str(new_active.id),
            "active": True,
            "ephemeral": False,
            "event_seq": 0,
        }


def test_cleanup_expired_prunes_only_old_realtime_events(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_prune(postgres_dsn))


async def _exercise_prune(dsn: str) -> None:
    owner_id = uuid4()
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    cutoff = now - timedelta(days=30)
    stream_id = uuid4()
    async with _database(dsn) as sessions:
        await _seed_owner(sessions, owner_id)
        async with sessions() as session, session.begin():
            old = await append_owner_event(
                session,
                owner_id,
                "emotion.updated",
                stream_id=stream_id,
                payload={"age": "old"},
                occurred_at=cutoff - timedelta(seconds=1),
            )
            boundary = await append_owner_event(
                session,
                owner_id,
                "emotion.updated",
                stream_id=stream_id,
                payload={"age": "boundary"},
                occurred_at=cutoff,
            )
            recent = await append_owner_event(
                session,
                owner_id,
                "emotion.updated",
                stream_id=stream_id,
                payload={"age": "recent"},
                occurred_at=now - timedelta(days=1),
            )
        assert boundary.seq == 2
        chat = PostgresChat(sessions, _cipher())

        await chat.cleanup_expired(owner_id, now)

        remaining = await chat.owner_events(owner_id, 0, 10)
        assert [event.event_id for event in remaining] == [recent.event_id]
        assert old.event_id not in {event.event_id for event in remaining}


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def test_ephemeral_start_stop_and_expiry_publish_transient_only(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_ephemeral_transient(postgres_dsn))


async def _exercise_ephemeral_transient(dsn: str) -> None:
    owner_id = uuid4()
    clock = _Clock(datetime(2026, 12, 26, 12, 0, tzinfo=UTC))
    async with _database(dsn) as sessions:
        await _seed_owner(sessions, owner_id)
        store = EphemeralConversationStore(ttl_seconds=60, clock=clock)
        routing = RoutingChat(sessions, _cipher(), store)
        subscription = routing.transient_events.subscribe(owner_id)

        start_trace = uuid4()
        started = await routing.ephemeral_start(owner_id, trace_id=start_trace)
        assert started.active is True
        started_events = subscription.drain()
        assert len(started_events) == 1
        start_event = started_events[0]
        assert set(start_event) == ENVELOPE_KEYS
        assert start_event["type"] == "conversation.changed"
        assert start_event["seq"] == 0
        assert start_event["schema_version"] == 1
        assert start_event["stream_id"] == str(owner_id)
        assert start_event["trace_id"] == str(start_trace)
        assert start_event["payload"] == {
            "conversation_id": str(started.conversation_id),
            "active": True,
            "ephemeral": True,
            "event_seq": 0,
        }

        stop_trace = uuid4()
        stopped = await routing.ephemeral_stop(owner_id, trace_id=stop_trace)
        assert stopped.active is False
        stop_events = subscription.drain()
        assert len(stop_events) == 1
        assert stop_events[0]["trace_id"] == str(stop_trace)
        assert stop_events[0]["payload"] == {
            "conversation_id": None,
            "active": False,
            "ephemeral": False,
            "event_seq": 0,
        }

        # Stopping an already inactive temporary conversation publishes nothing.
        await routing.ephemeral_stop(owner_id)
        assert subscription.drain() == []

        # Expiry detected on access publishes one transient conversation.changed.
        await routing.ephemeral_start(owner_id)
        assert len(subscription.drain()) == 1
        clock.now += timedelta(seconds=61)
        expired = await routing.ephemeral_status(owner_id)
        assert expired.active is False
        expired_events = subscription.drain()
        assert len(expired_events) == 1
        assert expired_events[0]["payload"] == {
            "conversation_id": None,
            "active": False,
            "ephemeral": False,
            "event_seq": 0,
        }

        # Expiry detected by the cleanup sweep also publishes transiently.
        await routing.ephemeral_start(owner_id)
        assert len(subscription.drain()) == 1
        clock.now += timedelta(seconds=61)
        assert await store.cleanup_expired() == 1
        cleanup_events = subscription.drain()
        assert len(cleanup_events) == 1
        assert cleanup_events[0]["payload"] == {
            "conversation_id": None,
            "active": False,
            "ephemeral": False,
            "event_seq": 0,
        }

        async with sessions() as session:
            assert (
                await session.scalar(select(func.count()).select_from(realtime_event))
                == 0
            )
            assert (
                await session.scalar(select(func.count()).select_from(conversation))
                == 1
            )
        assert await routing.owner_events(owner_id, 0, 10) == []


def test_postgres_chat_owner_event_wrappers_round_trip(postgres_dsn: str) -> None:
    asyncio.run(_exercise_wrappers(postgres_dsn))


async def _exercise_wrappers(dsn: str) -> None:
    owner_id = uuid4()
    stream_id = uuid4()
    trace_id = uuid4()
    occurred_at = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    async with _database(dsn) as sessions:
        await _seed_owner(sessions, owner_id)
        chat = PostgresChat(sessions, _cipher())

        event = await chat.append_owner_event(
            owner_id,
            "notification.created",
            stream_id=stream_id,
            payload={"notification_id": "n-1"},
            trace_id=trace_id,
            occurred_at=occurred_at,
            dedup_key="notif:n-1",
        )
        assert event.seq == 1
        assert event.trace_id == trace_id
        assert event.occurred_at == occurred_at
        assert event.payload == {"notification_id": "n-1"}

        again = await chat.append_owner_event(
            owner_id,
            "notification.created",
            stream_id=stream_id,
            payload={"notification_id": "n-1"},
            dedup_key="notif:n-1",
        )
        assert again == event
        assert await chat.owner_events(owner_id, 0, 10) == [event]
        assert await chat.owner_events(owner_id, 1, 10) == []


def test_routing_owner_events_returns_empty_without_session_factory() -> None:
    async def run() -> None:
        routing = RoutingChat(
            cast(Any, None), cast(Any, None), EphemeralConversationStore()
        )
        assert await routing.owner_events(uuid4(), 0, 10) == []

    asyncio.run(run())
