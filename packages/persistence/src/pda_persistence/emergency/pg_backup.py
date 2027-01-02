"""PostgreSQL production adapters for the Issue #40 backup/restore layer.

Every database interaction uses SQLAlchemy Core expressions only: no raw SQL
strings, no ``text()`` and no new schema. The adapters follow the one-shot
``asyncio.run`` + ``NullPool`` pattern used by :mod:`pda_persistence.emergency.pg_target`
so synchronous backup/restore callers never share a connection or event loop
across threads.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Table, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from pda_persistence.db import affected_rows, create_null_pool_engine
from pda_persistence.emergency.backup import (
    AssetEntry,
    TombstoneApplyResult,
    TombstoneRecord,
)
from pda_persistence.emergency.mode import parse_iso
from pda_persistence.schema import (
    character_bundle,
    chat_job,
    context_capture,
    conversation,
    deletion_tombstone,
    job,
    knowledge_chunk,
    knowledge_document,
    memory,
    message,
    outbox,
    owner,
    persona,
    target,
)

_EXCLUDED_COLUMN_MARKERS: tuple[str, ...] = (
    "secret",
    "password",
    "private_key",
    "token_hash",
    "csrf_hash",
    "digest",
    "salt",
)
_TERMINAL_JOB_STATES: tuple[str, ...] = (
    "succeeded",
    "failed",
    "cancelled",
    "dead_letter",
)
_CORE_TABLES: tuple[Table, ...] = (
    owner,
    persona,
    character_bundle,
    conversation,
    chat_job,
    deletion_tombstone,
    outbox,
    job,
)
_TOMBSTONE_ENTITY_TABLES: dict[str, Table] = {
    "memory": memory,
    "conversation": conversation,
    "message": message,
    "character": character_bundle,
    "knowledge_document": knowledge_document,
    "knowledge_chunk": knowledge_chunk,
    "target": target,
    "context_capture": context_capture,
}


def _json_value(value: object) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_value(item) for item in value]
    return str(value)


def _serialize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    serialized: dict[str, Any] = {}
    for key, value in row.items():
        lowered = key.lower()
        if any(marker in lowered for marker in _EXCLUDED_COLUMN_MARKERS):
            continue
        serialized[key] = _json_value(value)
    return serialized


def _int_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


class _PostgresRunner:
    def __init__(self, dsn: str = "", *, engine: AsyncEngine | None = None) -> None:
        if not dsn and engine is None:
            raise ValueError("dsn or engine is required")
        self._dsn = dsn
        self._engine = engine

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


class SqlAlchemyPostgresExporter(_PostgresRunner):
    """Export a logical JSON snapshot of the core PostgreSQL tables."""

    def export_logical(self) -> bytes:
        async def export(connection: AsyncConnection) -> bytes:
            tables: dict[str, list[dict[str, Any]]] = {}
            for table in _CORE_TABLES:
                result = await connection.execute(
                    select(table).order_by(*table.primary_key.columns)
                )
                tables[table.name] = [
                    _serialize_row(row) for row in result.mappings().all()
                ]
            payload = {"schema_version": 1, "tables": tables}
            return json.dumps(
                payload,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
                allow_nan=False,
            ).encode("utf-8")

        return self._run(export)


class SqlAlchemyTombstoneSink(_PostgresRunner):
    """Apply and inspect deletion tombstones in PostgreSQL."""

    def __init__(
        self,
        dsn: str = "",
        *,
        owner_id: UUID | None = None,
        engine: AsyncEngine | None = None,
    ) -> None:
        super().__init__(dsn, engine=engine)
        self._owner_id = owner_id

    def existing_tombstones(self) -> frozenset[tuple[str, str]]:
        async def read(connection: AsyncConnection) -> frozenset[tuple[str, str]]:
            result = await connection.execute(
                select(
                    deletion_tombstone.c.entity_type,
                    deletion_tombstone.c.entity_id,
                )
            )
            pairs: set[tuple[str, str]] = set()
            for entity_type, entity_id in result.all():
                if not isinstance(entity_type, str):
                    continue
                if isinstance(entity_id, UUID):
                    pairs.add((entity_type, str(entity_id)))
                elif isinstance(entity_id, str):
                    pairs.add((entity_type, entity_id))
            return frozenset(pairs)

        return self._run(read)

    def entity_present(self, entity_type: str, entity_id: str) -> bool:
        table = _TOMBSTONE_ENTITY_TABLES.get(entity_type)
        if table is None:
            return False
        try:
            entity_uuid = UUID(entity_id)
        except TypeError, ValueError:
            return False
        conditions: list[Any] = [table.c.id == entity_uuid]
        if self._owner_id is not None and "owner_id" in table.c:
            conditions.append(table.c.owner_id == self._owner_id)

        async def read(connection: AsyncConnection) -> bool:
            result = await connection.execute(
                select(table.c.id).where(*conditions).limit(1)
            )
            return result.scalar_one_or_none() is not None

        return self._run(read)

    def apply_tombstone(self, record: TombstoneRecord) -> TombstoneApplyResult:
        if record.entity_type not in _TOMBSTONE_ENTITY_TABLES:
            return "skipped_unsupported"
        try:
            entity_uuid = UUID(record.entity_id)
            deleted_at = parse_iso(record.deleted_at)
        except TypeError, ValueError:
            return "conflict"
        if deleted_at is None:
            return "conflict"
        version = record.version if record.version > 0 else 1
        statement = (
            pg_insert(deletion_tombstone)
            .values(
                entity_type=record.entity_type,
                entity_id=entity_uuid,
                deleted_at=deleted_at,
                scope_kind="owner_shared",
                version=version,
                propagation_state="pending",
            )
            .on_conflict_do_nothing(index_elements=["entity_type", "entity_id"])
        )

        async def write(connection: AsyncConnection) -> int:
            result = await connection.execute(statement)
            return affected_rows(result)

        return "applied" if self._run(write) > 0 else "present"


class SqlAlchemyJobStateProvider(_PostgresRunner):
    """Summarize durable job/outbox state and count blocked terminal effects."""

    def summarize(self) -> Mapping[str, int]:
        async def read(connection: AsyncConnection) -> dict[str, int]:
            counts: dict[str, int] = {}
            job_result = await connection.execute(
                select(job.c.state, func.count()).select_from(job).group_by(job.c.state)
            )
            for state, count in job_result.all():
                if isinstance(state, str):
                    counts[f"job_{state}"] = _int_count(count)
            outbox_result = await connection.execute(
                select(outbox.c.retry_state, func.count())
                .select_from(outbox)
                .group_by(outbox.c.retry_state)
            )
            for state, count in outbox_result.all():
                if isinstance(state, str):
                    counts[f"outbox_{state}"] = _int_count(count)
            return counts

        return self._run(read)

    def block_completed(self) -> int:
        async def read(connection: AsyncConnection) -> int:
            job_result = await connection.execute(
                select(func.count())
                .select_from(job)
                .where(job.c.state.in_(_TERMINAL_JOB_STATES))
            )
            outbox_result = await connection.execute(
                select(func.count())
                .select_from(outbox)
                .where(outbox.c.retry_state == "published")
            )
            return _int_count(job_result.scalar_one()) + _int_count(
                outbox_result.scalar_one()
            )

        return self._run(read)


class SqlAlchemyIndexVerifier(_PostgresRunner):
    """Verify core tables are queryable through SQLAlchemy Core."""

    def verify(self) -> bool:
        async def check(connection: AsyncConnection) -> bool:
            for table in _CORE_TABLES:
                await connection.execute(select(func.count()).select_from(table))
            return True

        try:
            return self._run(check)
        except Exception:  # noqa: BLE001 - verification failures are reported as False
            return False


class DictConfigExportProvider:
    """Static encrypted-config payload provider for the backup service."""

    def __init__(self, config_mapping: Mapping[str, Any]) -> None:
        if not isinstance(config_mapping, Mapping):
            raise TypeError("config_mapping must be a mapping")
        self._config = dict(config_mapping)

    def export_config(self) -> Mapping[str, Any]:
        return dict(self._config)


def _to_asset_entry(entry: AssetEntry | Mapping[str, Any]) -> AssetEntry:
    if isinstance(entry, AssetEntry):
        return entry
    if isinstance(entry, Mapping):
        return AssetEntry(
            asset_id=str(entry["asset_id"]),
            kind=str(entry["kind"]),
            sha256=str(entry["sha256"]),
            size_bytes=int(entry["size_bytes"]),
        )
    raise TypeError("asset entry must be an AssetEntry or mapping")


class StaticAssetManifestProvider:
    """Static asset manifest provider for the backup service."""

    def __init__(self, entries: Iterable[AssetEntry | Mapping[str, Any]]) -> None:
        self._entries = tuple(_to_asset_entry(entry) for entry in entries)

    def list_assets(self) -> Sequence[AssetEntry]:
        return self._entries


class CallableRedisRebuilder:
    """Wrap a callable as the Redis rebuild provider contract."""

    def __init__(self, rebuild_fn: Callable[[], object]) -> None:
        if not callable(rebuild_fn):
            raise TypeError("rebuild_fn must be callable")
        self._rebuild_fn = rebuild_fn

    def rebuild(self) -> bool:
        return bool(self._rebuild_fn())
