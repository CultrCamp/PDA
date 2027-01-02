"""Durable PostgreSQL outbox poller tests (Issue #36)."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.outbox import OutboxEvent, OutboxPoller, PostgresOutboxRepository
from pda_persistence.schema import outbox, owner

MIGRATIONS_DIR = Path("migrations")
T0 = datetime(2026, 12, 26, 0, 0, tzinfo=UTC)


async def _prepare(dsn: str):
    await apply_migrations(dsn, MIGRATIONS_DIR)
    owner_id = uuid4()
    engine = create_engine(dsn, pool_size=4, pool_timeout=5.0, command_timeout=5.0)
    sessions = create_sessionmaker(engine)
    async with sessions() as session, session.begin():
        await session.execute(insert(owner).values(id=owner_id))
    return owner_id, sessions, engine


def _row(
    owner_id: UUID,
    *,
    topic: str,
    created_at: datetime,
    payload: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "event_id": uuid4(),
        "owner_id": owner_id,
        "topic": topic,
        "entity_type": "test",
        "entity_id": uuid4(),
        "payload": payload or {},
        "schema_version": 1,
        "created_at": created_at,
        "trace_id": uuid4(),
    }


def test_outbox_poller_dispatches_in_order_and_is_idempotent(
    postgres_dsn: str,
) -> None:
    asyncio.run(_ordered_dispatch(postgres_dsn))


async def _ordered_dispatch(dsn: str) -> None:
    owner_id, sessions, engine = await _prepare(dsn)
    try:
        async with sessions() as session, session.begin():
            rows = [
                _row(owner_id, topic="job.enqueued", created_at=T0),
                _row(
                    owner_id,
                    topic="job.started",
                    created_at=T0 + timedelta(seconds=1),
                ),
                _row(
                    owner_id,
                    topic="job.enqueued",
                    created_at=T0 + timedelta(seconds=2),
                ),
            ]
            await session.execute(insert(outbox), rows)
        seen: list[OutboxEvent] = []

        async def record(event: OutboxEvent) -> None:
            seen.append(event)

        repo = PostgresOutboxRepository(sessions)
        poller = OutboxPoller(
            repo,
            owner_id,
            {"job.enqueued": record, "job.started": record},
        )
        assert await poller.tick() == 3
        assert [event.event_id for event in seen] == [row["event_id"] for row in rows]
        assert [event.topic for event in seen] == [
            "job.enqueued",
            "job.started",
            "job.enqueued",
        ]
        assert await poller.tick() == 0
        assert len(seen) == 3

        async with sessions() as session:
            published = (
                (
                    await session.execute(
                        select(outbox).where(outbox.c.owner_id == owner_id)
                    )
                )
                .mappings()
                .all()
            )
        assert len(published) == 3
        assert all(row["published_at"] is not None for row in published)
        assert {row["retry_state"] for row in published} == {"published"}
    finally:
        await engine.dispose()


def test_outbox_poller_marks_retry_on_handler_error_and_skips_unknown_topics(
    postgres_dsn: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    asyncio.run(_handler_error(postgres_dsn, caplog))


async def _handler_error(dsn: str, caplog: pytest.LogCaptureFixture) -> None:
    owner_id, sessions, engine = await _prepare(dsn)
    try:
        async with sessions() as session, session.begin():
            bad = _row(
                owner_id,
                topic="bad.topic",
                created_at=T0,
                payload={"secret": "TOP_SECRET"},
            )
            unknown = _row(
                owner_id,
                topic="unknown.topic",
                created_at=T0 + timedelta(seconds=1),
            )
            good = _row(
                owner_id,
                topic="good.topic",
                created_at=T0 + timedelta(seconds=2),
            )
            await session.execute(insert(outbox), [bad, unknown, good])

        bad_attempts = 0
        good_seen: list[UUID] = []

        async def fail_once(event: OutboxEvent) -> None:
            nonlocal bad_attempts
            bad_attempts += 1
            if bad_attempts == 1:
                raise RuntimeError("handler failed")

        async def record_good(event: OutboxEvent) -> None:
            good_seen.append(event.event_id)

        repo = PostgresOutboxRepository(sessions)
        poller = OutboxPoller(
            repo,
            owner_id,
            {"bad.topic": fail_once, "good.topic": record_good},
        )
        with caplog.at_level(logging.WARNING, logger="pda_persistence.outbox"):
            assert await poller.tick() == 1
        assert good_seen == [good["event_id"]]
        assert bad_attempts == 1
        assert "code=handler_error" in caplog.text
        assert "TOP_SECRET" not in caplog.text

        async with sessions() as session:
            rows = {
                row["topic"]: row
                for row in (
                    (
                        await session.execute(
                            select(outbox).where(outbox.c.owner_id == owner_id)
                        )
                    )
                    .mappings()
                    .all()
                )
            }
        assert rows["bad.topic"]["published_at"] is None
        assert rows["bad.topic"]["retry_state"] == "retry"
        assert rows["good.topic"]["published_at"] is not None
        assert rows["good.topic"]["retry_state"] == "published"
        assert rows["unknown.topic"]["published_at"] is None
        assert rows["unknown.topic"]["retry_state"] == "pending"

        assert await poller.tick() == 1
        assert bad_attempts == 2
        async with sessions() as session:
            bad_state = (
                (
                    await session.execute(
                        select(outbox.c.published_at, outbox.c.retry_state).where(
                            outbox.c.event_id == bad["event_id"]
                        )
                    )
                )
                .mappings()
                .one()
            )
            unknown_state = (
                (
                    await session.execute(
                        select(outbox.c.published_at, outbox.c.retry_state).where(
                            outbox.c.event_id == unknown["event_id"]
                        )
                    )
                )
                .mappings()
                .one()
            )
        assert bad_state["published_at"] is not None
        assert bad_state["retry_state"] == "published"
        assert unknown_state["published_at"] is None
        assert unknown_state["retry_state"] == "pending"
    finally:
        await engine.dispose()
