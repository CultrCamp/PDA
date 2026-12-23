from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import asyncpg

from pda_memory.model import (
    MemoryConflict,
    MemoryExport,
    MemoryLink,
    MemoryMissing,
    MemoryQuery,
    MemoryRecord,
    MemoryRevision,
    MemorySource,
    MemoryTombstone,
    MemoryUnavailable,
)
from pda_memory.store import normalize_content


class PostgresMemoryStore:
    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        clock=None,
    ) -> None:
        self._pool = pool
        self._clock = clock or (lambda: datetime.now(UTC))

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=3) as connection:
                yield connection
        except asyncpg.PostgresError, OSError, TimeoutError, ValueError:
            raise MemoryUnavailable from None

    def _source_from_row(self, row: asyncpg.Record) -> MemorySource:
        return MemorySource(
            source_kind=row["source_kind"],
            source_character_id=row["source_character_id"],
            conversation_id=row["conversation_id"],
            turn_id=row["turn_id"],
            message_id=row["message_id"],
            ref_id=row["ref_id"],
            source_time=row["source_time"],
            citation_label=row["citation_label"],
            source_deleted=row["source_deleted"],
        )

    async def _sources(
        self, connection: asyncpg.Connection, revision_ids: list[UUID]
    ) -> dict[UUID, tuple[MemorySource, ...]]:
        if not revision_ids:
            return {}
        rows = await connection.fetch(
            """SELECT * FROM memory_source
               WHERE memory_revision_id = ANY($1::uuid[])
               ORDER BY memory_revision_id, source_time NULLS LAST, id""",
            revision_ids,
        )
        grouped: dict[UUID, list[MemorySource]] = {}
        for row in rows:
            grouped.setdefault(row["memory_revision_id"], []).append(
                self._source_from_row(row)
            )
        return {key: tuple(value) for key, value in grouped.items()}

    def _record_from_row(
        self, row: asyncpg.Record, sources: tuple[MemorySource, ...]
    ) -> MemoryRecord:
        return MemoryRecord(
            id=row["id"],
            owner_id=row["owner_id"],
            scope_kind=row["scope_kind"],
            character_id=row["character_id"],
            area=row["area"],
            type=row["type"],
            layer=row["layer"],
            content=row["content"],
            fact_kind=row["fact_kind"],
            confidence=float(row["confidence"]),
            importance=float(row["importance"]),
            valid_from=row["valid_from"],
            valid_to=row["valid_to"],
            pinned=row["pinned"],
            status=row["status"],
            version=int(row["version"]),
            current_revision_id=row["current_revision_id"],
            sources=sources,
            last_accessed=row["last_accessed"],
            expires_at=row["expires_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def _insert_sources(
        self,
        connection: asyncpg.Connection,
        revision_id: UUID,
        sources: tuple[MemorySource, ...],
    ) -> None:
        for source in sources:
            await connection.execute(
                """INSERT INTO memory_source
                       (id, memory_revision_id, source_kind, source_character_id,
                        conversation_id, turn_id, message_id, ref_id, source_time,
                        citation_label, source_deleted)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
                uuid4(),
                revision_id,
                source.source_kind,
                source.source_character_id,
                source.conversation_id,
                source.turn_id,
                source.message_id,
                source.ref_id,
                source.source_time,
                source.citation_label,
                source.source_deleted,
            )

    async def get(self, owner_id: UUID, memory_id: UUID) -> MemoryRecord | None:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                "SELECT * FROM memory WHERE id=$1 AND owner_id=$2",
                memory_id,
                owner_id,
            )
            if row is None:
                return None
            sources = await self._sources(connection, [row["current_revision_id"]])
            return self._record_from_row(
                row, sources.get(row["current_revision_id"], ())
            )

    async def find_duplicate(
        self,
        owner_id: UUID,
        *,
        scope_kind: str,
        character_id: UUID | None,
        area: str,
        type: str,
        content: str,
    ) -> MemoryRecord | None:
        normalized = normalize_content(content)
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """SELECT * FROM memory
                   WHERE owner_id=$1 AND status='active' AND scope_kind=$2
                     AND character_id IS NOT DISTINCT FROM $3
                     AND area=$4 AND type=$5 AND normalized_content=$6
                   ORDER BY created_at, id LIMIT 1""",
                owner_id,
                scope_kind,
                character_id,
                area,
                type,
                normalized,
            )
            if row is None:
                return None
            sources = await self._sources(connection, [row["current_revision_id"]])
            return self._record_from_row(
                row, sources.get(row["current_revision_id"], ())
            )

    async def create(
        self,
        owner_id: UUID,
        record: MemoryRecord,
        revision: MemoryRevision,
        *,
        now: datetime,
    ) -> MemoryRecord:
        if record.owner_id != owner_id:
            raise MemoryConflict("memory_owner_mismatch")
        async with self._connection() as connection, connection.transaction():
            await connection.execute(
                """INSERT INTO memory
                       (id, owner_id, scope_kind, character_id, area, type, layer,
                        content, normalized_content, fact_kind, confidence, importance,
                        valid_from, valid_to, pinned, status, current_revision_id,
                        last_accessed, expires_at, version, created_at, updated_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,
                           $17,$18,$19,$20,$21,$22)""",
                record.id,
                owner_id,
                record.scope_kind,
                record.character_id,
                record.area,
                record.type,
                record.layer,
                record.content,
                normalize_content(record.content),
                record.fact_kind,
                record.confidence,
                record.importance,
                record.valid_from,
                record.valid_to,
                record.pinned,
                record.status,
                record.current_revision_id,
                record.last_accessed,
                record.expires_at,
                record.version,
                now,
                now,
            )
            await connection.execute(
                """INSERT INTO memory_revision
                       (id, memory_id, parent_id, content, fact_kind, confidence,
                        valid_from, valid_to, reason, actor, created_at)
                   VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
                revision.id,
                record.id,
                revision.parent_id,
                revision.content,
                revision.fact_kind,
                revision.confidence,
                revision.valid_from,
                revision.valid_to,
                revision.reason,
                revision.actor,
                now,
            )
            await self._insert_sources(connection, revision.id, revision.sources)
            return record.model_copy(update={"created_at": now, "updated_at": now})

    async def update(
        self,
        owner_id: UUID,
        memory_id: UUID,
        expected_version: int,
        *,
        fields: Mapping[str, Any],
        revision: MemoryRevision | None,
        now: datetime,
    ) -> MemoryRecord:
        columns: dict[str, Any] = {}
        if "content" in fields:
            content = str(fields["content"])
            columns["content"] = content
            columns["normalized_content"] = normalize_content(content)
        for name in (
            "fact_kind",
            "confidence",
            "importance",
            "valid_from",
            "valid_to",
            "pinned",
            "layer",
            "status",
            "current_revision_id",
        ):
            if name in fields:
                columns[name] = fields[name]
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """SELECT * FROM memory WHERE id=$1 AND owner_id=$2 FOR UPDATE""",
                memory_id,
                owner_id,
            )
            if row is None:
                raise MemoryMissing
            if int(row["version"]) != expected_version:
                raise MemoryConflict("memory_version_conflict")
            assignments = ["version = version + 1", "updated_at = $3"]
            values: list[Any] = [memory_id, owner_id, now]
            for name, value in columns.items():
                values.append(value)
                assignments.append(f"{name} = ${len(values)}")
            await connection.execute(
                f"UPDATE memory SET {', '.join(assignments)} WHERE id=$1 AND owner_id=$2",
                *values,
            )
            if revision is not None:
                await connection.execute(
                    """INSERT INTO memory_revision
                           (id, memory_id, parent_id, content, fact_kind, confidence,
                            valid_from, valid_to, reason, actor, created_at)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",
                    revision.id,
                    memory_id,
                    revision.parent_id,
                    revision.content,
                    revision.fact_kind,
                    revision.confidence,
                    revision.valid_from,
                    revision.valid_to,
                    revision.reason,
                    revision.actor,
                    now,
                )
                await self._insert_sources(connection, revision.id, revision.sources)
            updated = await connection.fetchrow(
                "SELECT * FROM memory WHERE id=$1 AND owner_id=$2",
                memory_id,
                owner_id,
            )
            assert updated is not None
            sources = await self._sources(connection, [updated["current_revision_id"]])
            return self._record_from_row(
                updated, sources.get(updated["current_revision_id"], ())
            )

    async def delete(
        self,
        owner_id: UUID,
        memory_id: UUID,
        expected_version: int,
        *,
        now: datetime,
    ) -> MemoryRecord:
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """SELECT * FROM memory WHERE id=$1 AND owner_id=$2 FOR UPDATE""",
                memory_id,
                owner_id,
            )
            if row is None:
                raise MemoryMissing
            if int(row["version"]) != expected_version:
                raise MemoryConflict("memory_version_conflict")
            updated = await connection.fetchrow(
                """UPDATE memory
                   SET status='deleted', version=version+1, updated_at=$3
                   WHERE id=$1 AND owner_id=$2 RETURNING *""",
                memory_id,
                owner_id,
                now,
            )
            assert updated is not None
            # Propagate deletion to revisions (cascading provenance), links and
            # the durable outbox before recording the tombstone as propagated.
            await connection.execute(
                "DELETE FROM memory_revision WHERE memory_id=$1", memory_id
            )
            await connection.execute(
                """DELETE FROM memory_link
                   WHERE from_memory_id=$1 OR to_memory_id=$1""",
                memory_id,
            )
            await connection.execute(
                """INSERT INTO outbox
                       (event_id, owner_id, topic, entity_type, entity_id, payload,
                        schema_version, created_at)
                   VALUES ($1, $2, 'memory.deleted', 'memory', $3, $4::jsonb, 1, $5)""",
                uuid4(),
                owner_id,
                memory_id,
                json.dumps(
                    {
                        "version": int(updated["version"]),
                        "scope_kind": updated["scope_kind"],
                        "character_id": (
                            str(updated["character_id"])
                            if updated["character_id"] is not None
                            else None
                        ),
                    }
                ),
                now,
            )
            await connection.execute(
                """INSERT INTO deletion_tombstone
                       (entity_type, entity_id, deleted_at, scope_kind, version,
                        propagation_state)
                   VALUES ('memory', $1, $2, $3, $4, 'propagated')
                   ON CONFLICT (entity_type, entity_id) DO UPDATE
                   SET deleted_at = EXCLUDED.deleted_at,
                       version = EXCLUDED.version,
                       propagation_state = 'propagated'""",
                memory_id,
                now,
                updated["scope_kind"],
                int(updated["version"]),
            )
            sources = await self._sources(connection, [updated["current_revision_id"]])
            return self._record_from_row(
                updated, sources.get(updated["current_revision_id"], ())
            )

    async def add_link(self, owner_id: UUID, link: MemoryLink) -> MemoryLink:
        async with self._connection() as connection, connection.transaction():
            await connection.execute(
                """INSERT INTO memory_link
                       (id, owner_id, from_memory_id, to_memory_id, kind, created_at)
                   VALUES ($1,$2,$3,$4,$5,$6)
                   ON CONFLICT (from_memory_id, to_memory_id, kind) DO NOTHING""",
                link.id,
                owner_id,
                link.from_memory_id,
                link.to_memory_id,
                link.kind,
                link.created_at,
            )
            row = await connection.fetchrow(
                """SELECT * FROM memory_link
                   WHERE from_memory_id=$1 AND to_memory_id=$2 AND kind=$3""",
                link.from_memory_id,
                link.to_memory_id,
                link.kind,
            )
            assert row is not None
            return MemoryLink(
                id=row["id"],
                from_memory_id=row["from_memory_id"],
                to_memory_id=row["to_memory_id"],
                kind=row["kind"],
                created_at=row["created_at"],
            )

    async def links(self, owner_id: UUID, memory_id: UUID) -> list[MemoryLink]:
        async with self._connection() as connection:
            exists = await connection.fetchval(
                "SELECT 1 FROM memory WHERE id=$1 AND owner_id=$2",
                memory_id,
                owner_id,
            )
            if exists is None:
                raise MemoryMissing
            rows = await connection.fetch(
                """SELECT * FROM memory_link
                   WHERE owner_id=$1 AND (from_memory_id=$2 OR to_memory_id=$2)
                   ORDER BY created_at, id""",
                owner_id,
                memory_id,
            )
        return [
            MemoryLink(
                id=row["id"],
                from_memory_id=row["from_memory_id"],
                to_memory_id=row["to_memory_id"],
                kind=row["kind"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def revisions(self, owner_id: UUID, memory_id: UUID) -> list[MemoryRevision]:
        async with self._connection() as connection:
            exists = await connection.fetchval(
                "SELECT 1 FROM memory WHERE id=$1 AND owner_id=$2",
                memory_id,
                owner_id,
            )
            if exists is None:
                raise MemoryMissing
            rows = await connection.fetch(
                """SELECT * FROM memory_revision WHERE memory_id=$1
                   ORDER BY created_at, id""",
                memory_id,
            )
            sources = await self._sources(connection, [row["id"] for row in rows])
        return [
            MemoryRevision(
                id=row["id"],
                memory_id=row["memory_id"],
                parent_id=row["parent_id"],
                content=row["content"],
                fact_kind=row["fact_kind"],
                confidence=float(row["confidence"]),
                valid_from=row["valid_from"],
                valid_to=row["valid_to"],
                reason=row["reason"],
                actor=row["actor"],
                sources=sources.get(row["id"], ()),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def list_records(
        self,
        owner_id: UUID,
        query: MemoryQuery,
        *,
        allowed_character_id: UUID | None,
        now: datetime,
        character_id: UUID | None = None,
    ) -> list[MemoryRecord]:
        conditions = ["owner_id = $1", "status = ANY($2::text[])"]
        values: list[Any] = [owner_id, list(query.statuses)]
        if query.layers:
            values.append(list(query.layers))
            conditions.append(f"layer = ANY(${len(values)}::text[])")
        if query.types:
            values.append(list(query.types))
            conditions.append(f"type = ANY(${len(values)}::text[])")
        if query.areas:
            values.append(list(query.areas))
            conditions.append(f"area = ANY(${len(values)}::text[])")
        if query.scope_kind is not None:
            values.append(query.scope_kind)
            conditions.append(f"scope_kind = ${len(values)}")
        if query.pinned is not None:
            values.append(query.pinned)
            conditions.append(f"pinned = ${len(values)}")
        if character_id is not None:
            # Character memory view: only memories owned by the selected character.
            values.append(character_id)
            conditions.append(
                f"(scope_kind = 'character' AND character_id = ${len(values)})"
            )
        else:
            values.append(query.include_shared)
            shared_param = len(values)
            values.append(allowed_character_id)
            character_param = len(values)
            conditions.append(
                f"((scope_kind = 'owner_shared' AND ${shared_param}) "
                f"OR (scope_kind = 'character' AND character_id = ${character_param}))"
            )
        if not query.include_expired:
            values.append(now)
            conditions.append(f"(expires_at IS NULL OR expires_at > ${len(values)})")
        if query.valid_at is not None:
            values.append(query.valid_at)
            at_param = len(values)
            conditions.append(f"(valid_from IS NULL OR valid_from <= ${at_param})")
            conditions.append(f"(valid_to IS NULL OR valid_to >= ${at_param})")
        if query.query:
            values.append(f"%{query.query}%")
            conditions.append(f"content ILIKE ${len(values)}")
        values.append(query.limit)
        limit_param = len(values)
        sql = (
            "SELECT * FROM memory WHERE "
            + " AND ".join(conditions)
            + f" ORDER BY pinned DESC, importance DESC, updated_at DESC, id LIMIT ${limit_param}"
        )
        async with self._connection() as connection:
            rows = await connection.fetch(sql, *values)
            sources = await self._sources(
                connection, [row["current_revision_id"] for row in rows]
            )
        return [
            self._record_from_row(row, sources.get(row["current_revision_id"], ()))
            for row in rows
        ]

    async def touch(
        self, owner_id: UUID, memory_ids: list[UUID], now: datetime
    ) -> None:
        if not memory_ids:
            return
        async with self._connection() as connection:
            await connection.execute(
                """UPDATE memory SET last_accessed=$3
                   WHERE owner_id=$1 AND id = ANY($2::uuid[])""",
                owner_id,
                memory_ids,
                now,
            )

    async def export(self, owner_id: UUID, now: datetime) -> MemoryExport:
        async with self._connection() as connection:
            rows = await connection.fetch(
                "SELECT * FROM memory WHERE owner_id=$1 ORDER BY created_at, id",
                owner_id,
            )
            memory_ids = [row["id"] for row in rows]
            revision_rows = (
                await connection.fetch(
                    """SELECT * FROM memory_revision
                       WHERE memory_id = ANY($1::uuid[])
                       ORDER BY created_at, id""",
                    memory_ids,
                )
                if memory_ids
                else []
            )
            revision_sources = await self._sources(
                connection, [row["id"] for row in revision_rows]
            )
            current_sources = await self._sources(
                connection, [row["current_revision_id"] for row in rows]
            )
            link_rows = (
                await connection.fetch(
                    """SELECT * FROM memory_link WHERE owner_id=$1
                       ORDER BY created_at, id""",
                    owner_id,
                )
                if memory_ids
                else []
            )
            tombstone_rows = (
                await connection.fetch(
                    """SELECT * FROM deletion_tombstone
                       WHERE entity_type='memory' AND entity_id = ANY($1::uuid[])
                       ORDER BY deleted_at, entity_id""",
                    memory_ids,
                )
                if memory_ids
                else []
            )
        return MemoryExport(
            exported_at=now,
            memories=tuple(
                self._record_from_row(
                    row, current_sources.get(row["current_revision_id"], ())
                )
                for row in rows
            ),
            revisions=tuple(
                MemoryRevision(
                    id=row["id"],
                    memory_id=row["memory_id"],
                    parent_id=row["parent_id"],
                    content=row["content"],
                    fact_kind=row["fact_kind"],
                    confidence=float(row["confidence"]),
                    valid_from=row["valid_from"],
                    valid_to=row["valid_to"],
                    reason=row["reason"],
                    actor=row["actor"],
                    sources=revision_sources.get(row["id"], ()),
                    created_at=row["created_at"],
                )
                for row in revision_rows
            ),
            links=tuple(
                MemoryLink(
                    id=row["id"],
                    from_memory_id=row["from_memory_id"],
                    to_memory_id=row["to_memory_id"],
                    kind=row["kind"],
                    created_at=row["created_at"],
                )
                for row in link_rows
            ),
            tombstones=tuple(
                MemoryTombstone(
                    entity_id=row["entity_id"],
                    deleted_at=row["deleted_at"],
                    scope=row["scope_kind"],
                    version=int(row["version"]),
                    propagation_state=row["propagation_state"],
                )
                for row in tombstone_rows
            ),
        )
