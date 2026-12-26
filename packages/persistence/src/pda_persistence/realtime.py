"""Owner-scoped realtime event stream persistence and transient conversation hub."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pda_persistence.chat import ChatEvent
from pda_persistence.schema import owner, realtime_event

type OwnerEventType = Literal[
    "emotion.updated",
    "notification.created",
    "notification.read",
    "notification.ack",
    "conversation.changed",
    "character.changed",
]

OWNER_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "emotion.updated",
        "notification.created",
        "notification.read",
        "notification.ack",
        "conversation.changed",
        "character.changed",
    }
)


class OwnerEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    schema_version: Literal[1] = 1
    type: OwnerEventType
    occurred_at: datetime
    trace_id: UUID
    stream_id: UUID
    seq: int
    payload: dict[str, Any] = Field(default_factory=dict)


def _event_from_row(row: Mapping[str, Any]) -> OwnerEvent:
    return OwnerEvent(
        event_id=row["event_id"],
        schema_version=row["schema_version"],
        type=row["type"],
        occurred_at=row["occurred_at"],
        trace_id=row["trace_id"],
        stream_id=row["stream_id"],
        seq=int(row["seq"]),
        payload=row["payload"],
    )


async def allocate_owner_seq(session: AsyncSession, owner_id: UUID) -> int:
    """Allocate the next per-owner sequence under the owner row lock."""
    result = await session.execute(
        update(owner)
        .where(owner.c.id == owner_id)
        .values(event_sequence=owner.c.event_sequence + 1)
        .returning(owner.c.event_sequence)
    )
    seq = result.scalar_one_or_none()
    if seq is None:
        raise LookupError("owner_missing")
    return int(seq)


async def _existing_by_dedup(
    session: AsyncSession,
    owner_id: UUID,
    event_type: OwnerEventType,
    dedup_key: str,
) -> OwnerEvent | None:
    row = (
        (
            await session.execute(
                select(realtime_event)
                .where(
                    realtime_event.c.owner_id == owner_id,
                    realtime_event.c.type == event_type,
                    realtime_event.c.dedup_key == dedup_key,
                )
                .limit(1)
            )
        )
        .mappings()
        .first()
    )
    return None if row is None else _event_from_row(row)


async def append_owner_event(
    session: AsyncSession,
    owner_id: UUID,
    event_type: OwnerEventType,
    *,
    stream_id: UUID,
    payload: dict[str, Any],
    trace_id: UUID | None = None,
    occurred_at: datetime | None = None,
    dedup_key: str | None = None,
) -> OwnerEvent:
    """Append one owner event inside the caller's transaction (never commits)."""
    if event_type not in OWNER_EVENT_TYPES:
        raise ValueError(f"unknown_owner_event_type:{event_type}")
    if not isinstance(payload, dict):
        raise ValueError("owner_event_payload_not_object")  # noqa: TRY004
    if dedup_key is not None:
        existing = await _existing_by_dedup(session, owner_id, event_type, dedup_key)
        if existing is not None:
            return existing
        # Serialize deduplicated appends on the owner row before re-checking so a
        # concurrent writer cannot insert the same dedup key or burn a sequence.
        locked_owner = await session.scalar(
            select(owner.c.id).where(owner.c.id == owner_id).with_for_update()
        )
        if locked_owner is None:
            raise LookupError("owner_missing")
        existing = await _existing_by_dedup(session, owner_id, event_type, dedup_key)
        if existing is not None:
            return existing
        seq = await allocate_owner_seq(session, owner_id)
    else:
        seq = await allocate_owner_seq(session, owner_id)

    row = (
        (
            await session.execute(
                insert(realtime_event)
                .values(
                    event_id=uuid4(),
                    owner_id=owner_id,
                    seq=seq,
                    schema_version=1,
                    type=event_type,
                    stream_id=stream_id,
                    trace_id=trace_id if trace_id is not None else uuid4(),
                    occurred_at=(
                        occurred_at if occurred_at is not None else datetime.now(UTC)
                    ),
                    payload=payload,
                    dedup_key=dedup_key,
                )
                .returning(realtime_event)
            )
        )
        .mappings()
        .one()
    )
    return _event_from_row(row)


async def read_owner_events(
    session: AsyncSession, owner_id: UUID, after: int, limit: int
) -> list[OwnerEvent]:
    rows = (
        (
            await session.execute(
                select(realtime_event)
                .where(
                    realtime_event.c.owner_id == owner_id,
                    realtime_event.c.seq > after,
                )
                .order_by(realtime_event.c.seq)
                .limit(limit)
            )
        )
        .mappings()
        .all()
    )
    return [_event_from_row(row) for row in rows]


def merge_realtime_events(
    chat_events: Sequence[ChatEvent], owner_events: Sequence[OwnerEvent]
) -> list[ChatEvent | OwnerEvent]:
    merged: list[ChatEvent | OwnerEvent] = [*chat_events, *owner_events]
    merged.sort(
        key=lambda event: (
            event.occurred_at,
            0 if isinstance(event, OwnerEvent) else 1,
            event.seq,
        )
    )
    return merged


class OwnerEventSource(Protocol):
    async def owner_events(
        self, owner_id: UUID, after: int, limit: int
    ) -> list[OwnerEvent]: ...

    async def append_owner_event(
        self,
        owner_id: UUID,
        event_type: OwnerEventType,
        *,
        stream_id: UUID,
        payload: dict[str, Any],
        trace_id: UUID | None = None,
        occurred_at: datetime | None = None,
        dedup_key: str | None = None,
    ) -> OwnerEvent: ...


class TransientOwnerSubscription:
    """One owner's transient (non-persistent) realtime buffer and wakeup signal."""

    def __init__(self) -> None:
        self._events: deque[dict[str, Any]] = deque(maxlen=256)
        self._wakeup = asyncio.Event()

    def push(self, event: dict[str, Any]) -> None:
        self._events.append(event)
        self._wakeup.set()

    def drain(self) -> list[dict[str, Any]]:
        self._wakeup.clear()
        items = list(self._events)
        self._events.clear()
        return items

    async def wait(self, timeout: float) -> bool:
        if self._events:
            return True
        try:
            await asyncio.wait_for(self._wakeup.wait(), timeout=timeout)
        except TimeoutError:
            return False
        return True


class TransientOwnerEventHub:
    """In-memory fan-out of transient owner events (never persisted)."""

    def __init__(self) -> None:
        self._subscriptions: dict[UUID, list[TransientOwnerSubscription]] = {}

    def subscribe(self, owner_id: UUID) -> TransientOwnerSubscription:
        subscription = TransientOwnerSubscription()
        self._subscriptions.setdefault(owner_id, []).append(subscription)
        return subscription

    def unsubscribe(
        self, owner_id: UUID, subscription: TransientOwnerSubscription
    ) -> None:
        subscriptions = self._subscriptions.get(owner_id)
        if not subscriptions:
            return
        with suppress(ValueError):
            subscriptions.remove(subscription)
        if not subscriptions:
            self._subscriptions.pop(owner_id, None)

    def publish(self, owner_id: UUID, event: dict[str, Any]) -> None:
        for subscription in list(self._subscriptions.get(owner_id, ())):
            subscription.push(event)


def transient_conversation_changed(
    owner_id: UUID,
    *,
    conversation_id: UUID | None,
    active: bool,
    ephemeral: bool,
    event_seq: int = 0,
    trace_id: UUID | None = None,
) -> dict[str, Any]:
    """Build a non-persistent conversation.changed envelope for temporary chats."""
    return {
        "event_id": str(uuid4()),
        "schema_version": 1,
        "type": "conversation.changed",
        "occurred_at": datetime.now(UTC).isoformat(),
        "trace_id": str(trace_id if trace_id is not None else uuid4()),
        "stream_id": str(owner_id),
        "seq": 0,
        "payload": {
            "conversation_id": str(conversation_id) if conversation_id else None,
            "active": active,
            "ephemeral": ephemeral,
            "event_seq": event_seq,
        },
    }
