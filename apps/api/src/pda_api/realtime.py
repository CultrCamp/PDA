"""Realtime stream helpers: owner event reads, merge, and SSE cursor encoding."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from pda_persistence.chat import ChatEvent
from pda_persistence.realtime import OwnerEvent, merge_realtime_events


async def owner_events_from(
    store: Any, owner_id: UUID, after: int, limit: int
) -> list[OwnerEvent]:
    """Read durable owner events, tolerating stores without an owner reader."""
    reader = getattr(store, "owner_events", None)
    if not callable(reader):
        return []
    events: list[OwnerEvent] = await reader(owner_id, after, limit)
    return events


def merge_stream_batch(
    chat_events: Sequence[ChatEvent], owner_events: Sequence[OwnerEvent]
) -> list[dict[str, Any]]:
    return [
        event.model_dump(mode="json")
        for event in merge_realtime_events(chat_events, owner_events)
    ]


def _parse_cursor(value: str) -> int:
    if not value.isascii() or not value.isdigit():
        raise ValueError("invalid_last_event_id")
    return int(value)


def parse_last_event_id(raw: str | None) -> tuple[int | None, int | None]:
    if raw is None or raw == "":
        return (None, None)
    parts = raw.split(":")
    if len(parts) == 1:
        return (_parse_cursor(parts[0]), None)
    if len(parts) == 2:
        return (_parse_cursor(parts[0]), _parse_cursor(parts[1]))
    raise ValueError("invalid_last_event_id")


def sse_event_id(chat_seq: int, owner_seq: int) -> str:
    return f"{chat_seq}:{owner_seq}"
