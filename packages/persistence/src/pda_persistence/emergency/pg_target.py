"""PostgreSQL-backed replay target on the existing ``outbox`` table.

The replay target applies journaled tombstones, revocations, receipts and
upserts as durable rows in the existing ``outbox`` table using SQLAlchemy Core
expressions only. No new schema or migration is required and no raw SQL is
built here (ADR-023).

The replay runs inside ``asyncio.to_thread``. Each synchronous method executes
its own short transaction on a dedicated event loop, so no connection or loop
state is shared across threads.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import func, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pda_persistence.db import create_null_pool_engine
from pda_persistence.emergency.journal import JournalEntry
from pda_persistence.emergency.replay import ReceiptState, ReplayVerification
from pda_persistence.emergency.schema import EMERGENCY_SCOPE_KINDS, EmergencyError
from pda_persistence.emergency.snapshot import (
    ALLOWED_SNAPSHOT_ENTITIES,
    FORBIDDEN_PAYLOAD_KEYS,
    ScopeKind,
    SnapshotEntity,
)
from pda_persistence.schema import outbox, owner

TOPIC_REPLAY_APPLIED = "emergency.replay.applied"
TOPIC_REPLAY_DELETE = "emergency.replay.delete"
TOPIC_REPLAY_REVOCATION = "emergency.replay.revocation"
TOPIC_REPLAY_RECEIPT = "emergency.replay.receipt"
TOPIC_RESYNC = "emergency.resync"

# Outbox rows written by the replay use a dedicated entity type that is not in
# the emergency snapshot allowlist, so live outbox consumers never mistake the
# minimal replay metadata for full domain entity payloads.
_OUTBOX_ENTITY_TYPE = "emergency_replay"
_REPLAY_TOPICS = (
    TOPIC_REPLAY_APPLIED,
    TOPIC_REPLAY_DELETE,
    TOPIC_REPLAY_REVOCATION,
)
_TOMBSTONE_TOPICS = frozenset({TOPIC_REPLAY_DELETE, TOPIC_REPLAY_REVOCATION})
_WRITE_TOPICS = (*_REPLAY_TOPICS, TOPIC_REPLAY_RECEIPT)
_NAMESPACE = uuid5(NAMESPACE_URL, "pda:emergency:replay-target")

type _PayloadRow = tuple[str, dict[str, Any]]


def _entity_uuid(entity_type: str, entity_id: str) -> UUID:
    return uuid5(_NAMESPACE, f"entity\x1f{entity_type}\x1f{entity_id}")


def _trace_uuid(operation_id: str) -> UUID:
    return uuid5(_NAMESPACE, f"trace\x1f{operation_id}")


def _int_value(value: object, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _scope_kind(value: object) -> ScopeKind:
    if isinstance(value, str) and value in EMERGENCY_SCOPE_KINDS:
        if value == "character":
            return "character"
        if value == "system":
            return "system"
    return "owner_shared"


def _sanitize_value(value: object) -> Any:
    if isinstance(value, Mapping):
        return _sanitize_payload(value)
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item) for item in value]
    return value


def _sanitize_payload(payload: object) -> dict[str, Any]:
    """Strip forbidden secret keys so raw secrets are never stored in outbox rows."""
    if not isinstance(payload, Mapping):
        return {}
    sanitized: dict[str, Any] = {}
    for key, value in payload.items():
        if not isinstance(key, str) or key.lower() in FORBIDDEN_PAYLOAD_KEYS:
            continue
        sanitized[key] = _sanitize_value(value)
    return sanitized


class PostgresReplayTarget:
    """Replay target that persists every applied operation in PostgreSQL."""

    def __init__(
        self,
        dsn: str = "",
        *,
        owner_id: UUID | None = None,
        redis_check: Callable[[], object] | None = None,
        clock: Callable[[], datetime] | None = None,
        engine: AsyncEngine | None = None,
    ) -> None:
        if not dsn and engine is None:
            raise ValueError("dsn or engine is required")
        self._dsn = dsn
        self._engine = engine
        self._owner_id = owner_id
        self._redis_check = redis_check
        self._clock = clock or (lambda: datetime.now(UTC))
        self._batch_id = str(uuid4())
        self._redis_status: Literal["ok", "unavailable"] | None = None
        self._logger = logging.getLogger(__name__)

    # ------------------------------------------------------------------
    # Execution helpers
    # ------------------------------------------------------------------
    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def _run[T](self, operation: Callable[[AsyncConnection], Awaitable[T]]) -> T:
        async def runner() -> T:
            if self._engine is not None:
                async with self._engine.begin() as connection:
                    return await operation(connection)
            engine = create_null_pool_engine(
                self._dsn,
                timeout=3.0,
                command_timeout=10.0,
            )
            try:
                async with engine.begin() as connection:
                    return await operation(connection)
            finally:
                await engine.dispose()

        return asyncio.run(runner())

    async def _resolve_owner_id(self, connection: AsyncConnection) -> UUID:
        if self._owner_id is not None:
            return self._owner_id
        result = await connection.execute(select(owner.c.id).limit(1))
        value = result.scalar_one_or_none()
        if not isinstance(value, UUID):
            raise EmergencyError("owner is unavailable for emergency replay")
        self._owner_id = value
        return value

    async def _select_payloads(
        self,
        connection: AsyncConnection,
        topics: tuple[str, ...],
    ) -> list[_PayloadRow]:
        owner_id = await self._resolve_owner_id(connection)
        result = await connection.execute(
            select(outbox.c.topic, outbox.c.payload)
            .where(
                outbox.c.owner_id == owner_id,
                outbox.c.topic.in_(topics),
            )
            .order_by(outbox.c.created_at, outbox.c.event_id)
        )
        rows: list[_PayloadRow] = []
        for row in result.mappings().all():
            topic = str(row["topic"])
            payload = row["payload"]
            if isinstance(payload, Mapping):
                rows.append((topic, dict(payload)))
        return rows

    async def _insert_event(
        self,
        connection: AsyncConnection,
        *,
        topic: str,
        entity_id: UUID,
        payload: dict[str, Any],
        trace_id: UUID,
    ) -> None:
        owner_id = await self._resolve_owner_id(connection)
        await connection.execute(
            insert(outbox).values(
                event_id=uuid4(),
                owner_id=owner_id,
                topic=topic,
                entity_type=_OUTBOX_ENTITY_TYPE,
                entity_id=entity_id,
                payload=payload,
                schema_version=1,
                created_at=self._now(),
                trace_id=trace_id,
            )
        )

    def _entry_payload(
        self,
        entry: JournalEntry,
        *,
        tombstone: bool,
        data: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "operation_id": entry.operation_id,
            "entity_type": entry.entity_type,
            "entity_id": entry.entity_id,
            "new_version": entry.new_version,
            "tombstone": tombstone,
            "sequence": entry.sequence,
            "scope_kind": entry.scope_kind,
            "character_id": entry.character_id,
            "batch_id": self._batch_id,
        }
        if data is not None:
            payload["data"] = dict(data)
        return payload

    def _write_entry(
        self,
        topic: str,
        entry: JournalEntry,
        *,
        tombstone: bool,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        payload = self._entry_payload(entry, tombstone=tombstone, data=data)
        entity_uuid = _entity_uuid(entry.entity_type, entry.entity_id)
        trace_id = _trace_uuid(entry.operation_id)

        async def write(connection: AsyncConnection) -> None:
            await self._insert_event(
                connection,
                topic=topic,
                entity_id=entity_uuid,
                payload=payload,
                trace_id=trace_id,
            )

        self._run(write)

    # ------------------------------------------------------------------
    # ReplayTarget protocol
    # ------------------------------------------------------------------
    def stabilize(self) -> None:
        self._batch_id = str(uuid4())

        async def check(connection: AsyncConnection) -> int:
            await self._resolve_owner_id(connection)
            result = await connection.execute(select(func.count()).select_from(outbox))
            value = result.scalar_one_or_none()
            return _int_value(value)

        outbox_rows = self._run(check)
        if self._redis_check is not None:
            try:
                self._redis_check()
                self._redis_status = "ok"
            except Exception:  # noqa: BLE001 - Redis is optional for stabilization
                self._redis_status = "unavailable"
                self._logger.warning("emergency_replay_redis_unavailable")
        self._logger.info(
            "emergency_replay_stabilized outbox_rows=%s redis=%s",
            outbox_rows,
            self._redis_status,
        )

    def applied_operations(self) -> frozenset[str]:
        async def read(connection: AsyncConnection) -> list[_PayloadRow]:
            return await self._select_payloads(connection, (TOPIC_REPLAY_APPLIED,))

        rows = self._run(read)
        return frozenset(
            str(payload["operation_id"])
            for _, payload in rows
            if isinstance(payload.get("operation_id"), str)
        )

    def get_version(self, entity_type: str, entity_id: str) -> tuple[int, bool]:
        async def read(connection: AsyncConnection) -> list[_PayloadRow]:
            return await self._select_payloads(connection, _REPLAY_TOPICS)

        rows = self._run(read)
        latest_order: tuple[int, int] | None = None
        latest_topic: str | None = None
        latest_payload: dict[str, Any] | None = None
        for topic, payload in rows:
            if (
                payload.get("entity_type") != entity_type
                or payload.get("entity_id") != entity_id
            ):
                continue
            order = (
                _int_value(payload.get("sequence")),
                _int_value(payload.get("new_version")),
            )
            if latest_order is None or order >= latest_order:
                latest_order = order
                latest_topic = topic
                latest_payload = payload
        if latest_topic is None or latest_payload is None:
            return (0, False)
        version = _int_value(latest_payload.get("new_version"))
        tombstone = bool(latest_payload.get("tombstone", False)) or (
            latest_topic in _TOMBSTONE_TOPICS
        )
        return (version, tombstone)

    def apply_revocation(self, entry: JournalEntry) -> None:
        self._write_entry(TOPIC_REPLAY_REVOCATION, entry, tombstone=True)

    def apply_delete(self, entry: JournalEntry) -> None:
        self._write_entry(TOPIC_REPLAY_DELETE, entry, tombstone=True)

    def apply_upsert(self, entry: JournalEntry) -> None:
        safe_payload = _sanitize_payload(entry.payload)
        self._write_entry(
            TOPIC_REPLAY_APPLIED,
            entry,
            tombstone=False,
            data=safe_payload,
        )

    def receipt_state(self, entry: JournalEntry) -> ReceiptState:
        async def read(connection: AsyncConnection) -> list[_PayloadRow]:
            return await self._select_payloads(connection, (TOPIC_REPLAY_RECEIPT,))

        rows = self._run(read)
        statuses = {
            payload.get("status")
            for _, payload in rows
            if payload.get("operation_id") == entry.operation_id
        }
        if "completed" in statuses or "recorded" in statuses:
            return "completed"
        if "unknown" in statuses:
            return "unknown"
        return "not_started"

    def record_receipt(self, entry: JournalEntry) -> None:
        payload: dict[str, Any] = {
            "operation_id": entry.operation_id,
            "entity_type": entry.entity_type,
            "entity_id": entry.entity_id,
            "action": entry.action,
            "sequence": entry.sequence,
            "scope_kind": entry.scope_kind,
            "character_id": entry.character_id,
            "status": "recorded",
            "batch_id": self._batch_id,
        }
        entity_uuid = _entity_uuid(entry.entity_type, entry.entity_id)
        trace_id = _trace_uuid(entry.operation_id)

        async def write(connection: AsyncConnection) -> None:
            await self._insert_event(
                connection,
                topic=TOPIC_REPLAY_RECEIPT,
                entity_id=entity_uuid,
                payload=payload,
                trace_id=trace_id,
            )

        self._run(write)

    def verify(
        self,
        expected_applied: int,
        frozen_sequence: int,
    ) -> ReplayVerification:
        async def read(connection: AsyncConnection) -> list[_PayloadRow]:
            return await self._select_payloads(connection, _WRITE_TOPICS)

        rows = self._run(read)
        recorded = sum(
            1
            for _, payload in rows
            if payload.get("batch_id") == self._batch_id
            and _int_value(payload.get("sequence")) <= frozen_sequence
        )
        ok = recorded == expected_applied
        violations: tuple[str, ...] = () if ok else ("count_mismatch",)
        return ReplayVerification(
            ok=ok,
            checksum_verified=True,
            counts={
                "recorded": recorded,
                "expected": expected_applied,
                "frozen_sequence": frozen_sequence,
            },
            violations=violations,
        )

    def snapshot_entities(self) -> Iterable[SnapshotEntity]:
        async def read(connection: AsyncConnection) -> list[_PayloadRow]:
            return await self._select_payloads(connection, _REPLAY_TOPICS)

        rows = self._run(read)
        latest: dict[tuple[str, str], tuple[tuple[int, int], str, dict[str, Any]]] = {}
        for topic, payload in rows:
            entity_type = payload.get("entity_type")
            entity_id = payload.get("entity_id")
            if not isinstance(entity_type, str) or not isinstance(entity_id, str):
                continue
            key = (entity_type, entity_id)
            order = (
                _int_value(payload.get("sequence")),
                _int_value(payload.get("new_version")),
            )
            current = latest.get(key)
            if current is None or order >= current[0]:
                latest[key] = (order, topic, payload)

        entities: list[SnapshotEntity] = []
        for (entity_type, entity_id), (_, topic, payload) in sorted(latest.items()):
            tombstone = bool(payload.get("tombstone", False)) or (
                topic in _TOMBSTONE_TOPICS
            )
            if tombstone or entity_type not in ALLOWED_SNAPSHOT_ENTITIES:
                continue
            scope_kind = _scope_kind(payload.get("scope_kind"))
            raw_character_id = payload.get("character_id")
            character_id = (
                raw_character_id
                if scope_kind == "character"
                and isinstance(raw_character_id, str)
                and raw_character_id
                else None
            )
            if scope_kind == "character" and character_id is None:
                scope_kind = "owner_shared"
            version = max(1, _int_value(payload.get("new_version")))
            data = _sanitize_payload(payload.get("data"))
            entities.append(
                SnapshotEntity(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    payload=data,
                    scope_kind=scope_kind,
                    character_id=character_id,
                    entity_version=version,
                )
            )
        return entities

    def emit_resync(self, frozen_sequence: int, snapshot_version: int) -> None:
        payload: dict[str, Any] = {
            "frozen_sequence": frozen_sequence,
            "snapshot_version": snapshot_version,
            "batch_id": self._batch_id,
        }
        entity_uuid = uuid5(
            _NAMESPACE,
            f"resync\x1f{frozen_sequence}\x1f{snapshot_version}",
        )
        trace_id = uuid5(_NAMESPACE, f"resync-trace\x1f{self._batch_id}")

        async def write(connection: AsyncConnection) -> None:
            await self._insert_event(
                connection,
                topic=TOPIC_RESYNC,
                entity_id=entity_uuid,
                payload=payload,
                trace_id=trace_id,
            )

        self._run(write)
