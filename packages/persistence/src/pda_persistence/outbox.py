"""Durable PostgreSQL outbox polling independent of Redis.

The ``outbox`` table already records domain events for the scheduler and other
producers. This module adds a minimal repository contract and poller that
deliver unpublished rows to registered topic handlers without relying on any
external broker.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.db import session_scope
from pda_persistence.schema import outbox

__all__ = [
    "OutboxEvent",
    "OutboxPoller",
    "OutboxRepository",
    "PostgresOutboxRepository",
]

type OutboxHandler = Callable[["OutboxEvent"], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class OutboxEvent:
    event_id: UUID
    owner_id: UUID
    topic: str
    entity_type: str
    entity_id: UUID
    payload: dict[str, Any]
    schema_version: int
    created_at: datetime
    trace_id: UUID


class OutboxRepository(Protocol):
    async def poll_unpublished(
        self, owner_id: UUID, limit: int = 100
    ) -> list[OutboxEvent]: ...

    async def mark_published(self, event_id: UUID, now: datetime) -> None: ...

    async def mark_retry(self, event_id: UUID, now: datetime) -> None: ...


class PostgresOutboxRepository:
    """PostgreSQL-backed outbox repository using the existing ``outbox`` table."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def poll_unpublished(
        self, owner_id: UUID, limit: int = 100
    ) -> list[OutboxEvent]:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        async with session_scope(self._sessions) as session:
            rows = (
                (
                    await session.execute(
                        select(outbox)
                        .where(
                            outbox.c.owner_id == owner_id,
                            outbox.c.published_at.is_(None),
                            outbox.c.retry_state.in_(("pending", "retry")),
                        )
                        .order_by(outbox.c.created_at, outbox.c.event_id)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                )
                .mappings()
                .all()
            )
            return [
                OutboxEvent(
                    event_id=row["event_id"],
                    owner_id=row["owner_id"],
                    topic=row["topic"],
                    entity_type=row["entity_type"],
                    entity_id=row["entity_id"],
                    payload=dict(row["payload"] or {}),
                    schema_version=int(row["schema_version"]),
                    created_at=row["created_at"],
                    trace_id=row["trace_id"],
                )
                for row in rows
            ]

    async def mark_published(self, event_id: UUID, now: datetime) -> None:
        async with session_scope(self._sessions) as session, session.begin():
            await session.execute(
                update(outbox)
                .where(
                    outbox.c.event_id == event_id,
                    outbox.c.published_at.is_(None),
                )
                .values(published_at=now, retry_state="published")
            )

    async def mark_retry(self, event_id: UUID, now: datetime) -> None:
        del now
        async with session_scope(self._sessions) as session, session.begin():
            await session.execute(
                update(outbox)
                .where(
                    outbox.c.event_id == event_id,
                    outbox.c.published_at.is_(None),
                )
                .values(retry_state="retry")
            )


class OutboxPoller:
    """Deliver unpublished outbox rows to topic handlers."""

    def __init__(
        self,
        repo: OutboxRepository,
        owner_id: UUID,
        handlers: Mapping[str, OutboxHandler],
    ) -> None:
        self._repo = repo
        self._owner_id = owner_id
        self._handlers = handlers
        self._logger = logging.getLogger(__name__)

    async def tick(self, limit: int = 100) -> int:
        events = await self._repo.poll_unpublished(self._owner_id, limit)
        delivered = 0
        for event in events:
            handler = self._handlers.get(event.topic)
            if handler is None:
                handler = self._handlers.get("*")
            if handler is None:
                continue
            try:
                await handler(event)
            except Exception:  # noqa: BLE001 - one handler failure must not block others.
                self._logger.warning(
                    "outbox_delivery_failed code=handler_error event_id=%s topic=%s",
                    event.event_id,
                    event.topic,
                )
                await self._repo.mark_retry(event.event_id, datetime.now(UTC))
                continue
            await self._repo.mark_published(event.event_id, datetime.now(UTC))
            delivered += 1
        return delivered
