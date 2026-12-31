from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap
from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_memory.model import (
    MemoryAccessScope,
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
from pda_persistence.context_capture import soft_delete_captures_for_memory
from pda_persistence.db import affected_rows, session_scope
from pda_persistence.postgres import emit_deletion_propagation
from pda_persistence.schema import (
    deletion_tombstone,
    memory,
    memory_link,
    memory_revision,
    memory_source,
    outbox,
)
from pda_persistence.settings import ChatCipher

logger = logging.getLogger(__name__)


def memory_aad(
    table: str,
    owner_id: UUID,
    entity_id: UUID,
    *,
    memory_id: UUID | None = None,
) -> bytes:
    return json.dumps(
        [
            "pda.memory.v1",
            table,
            str(owner_id),
            str(entity_id),
            str(memory_id) if memory_id is not None else None,
        ],
        separators=(",", ":"),
    ).encode()


def normalized_content_hash(content: str) -> str:
    return hashlib.sha256(normalize_content(content).encode("utf-8")).hexdigest()


class PostgresMemoryStore:
    def __init__(
        self,
        session_factory,
        cipher: ChatCipher,
        *,
        clock=None,
    ) -> None:
        if cipher is None:
            raise ValueError("memory encryption cipher is required")
        self._sessions = session_factory
        self._cipher = cipher
        self._clock = clock or (lambda: datetime.now(UTC))

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise MemoryUnavailable from None

    def _source_from_row(self, row) -> MemorySource:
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
        self, session: AsyncSession, revision_ids: list[UUID]
    ) -> dict[UUID, tuple[MemorySource, ...]]:
        if not revision_ids:
            return {}
        rows = (
            (
                await session.execute(
                    select(memory_source)
                    .where(memory_source.c.memory_revision_id.in_(revision_ids))
                    .order_by(
                        memory_source.c.memory_revision_id,
                        memory_source.c.source_time.nulls_last(),
                        memory_source.c.id,
                    )
                )
            )
            .mappings()
            .all()
        )
        grouped: dict[UUID, list[MemorySource]] = {}
        for row in rows:
            grouped.setdefault(row["memory_revision_id"], []).append(
                self._source_from_row(row)
            )
        return {key: tuple(value) for key, value in grouped.items()}

    def _decrypt_text(
        self, content: bytes, key_version: int | None, binding: bytes
    ) -> str:
        if key_version is None:
            raise MemoryUnavailable
        try:
            return self._cipher.decrypt(content, key_version, binding)
        except InvalidTag, InvalidUnwrap, KeyError, ValueError:
            raise MemoryUnavailable from None

    def _content_from_row(self, row) -> str:
        cipher_bytes = row["content_cipher"]
        if cipher_bytes is None:
            return ""
        return self._decrypt_text(
            bytes(cipher_bytes),
            row["key_version"],
            memory_aad("memory", row["owner_id"], row["id"]),
        )

    def _list_content_from_row(self, row) -> str | None:
        cipher_bytes = row["content_cipher"]
        reason: str | None = None
        if cipher_bytes is None:
            if row["status"] == "deleted":
                return ""
            reason = "missing_content_cipher"
        elif row["key_version"] is None:
            reason = "missing_key_version"
        else:
            try:
                return self._content_from_row(row)
            except MemoryUnavailable:
                reason = "decryption_failed"
        logger.warning(
            "memory_record_undecryptable memory_id=%s owner_id=%s reason=%s",
            row["id"],
            row["owner_id"],
            reason,
        )
        return None

    def _revision_from_row(
        self,
        row,
        sources: tuple[MemorySource, ...],
        owner_id: UUID,
    ) -> MemoryRevision:
        cipher_bytes = row["content_cipher"]
        if cipher_bytes is None:
            raise MemoryUnavailable
        content = self._decrypt_text(
            bytes(cipher_bytes),
            row["key_version"],
            memory_aad(
                "memory_revision",
                owner_id,
                row["id"],
                memory_id=row["memory_id"],
            ),
        )
        return MemoryRevision(
            id=row["id"],
            memory_id=row["memory_id"],
            parent_id=row["parent_id"],
            content=content,
            fact_kind=row["fact_kind"],
            confidence=float(row["confidence"]),
            valid_from=row["valid_from"],
            valid_to=row["valid_to"],
            reason=row["reason"],
            actor=row["actor"],
            sources=sources,
            created_at=row["created_at"],
        )

    def _record_from_row(
        self,
        row,
        sources: tuple[MemorySource, ...],
        *,
        content: str | None = None,
    ) -> MemoryRecord:
        if content is None:
            content = self._content_from_row(row)
        return MemoryRecord(
            id=row["id"],
            owner_id=row["owner_id"],
            scope_kind=row["scope_kind"],
            character_id=row["character_id"],
            area=row["area"],
            type=row["type"],
            layer=row["layer"],
            content=content,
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
        session: AsyncSession,
        revision_id: UUID,
        sources: tuple[MemorySource, ...],
    ) -> None:
        for source in sources:
            await session.execute(
                memory_source.insert().values(
                    id=uuid4(),
                    memory_revision_id=revision_id,
                    source_kind=source.source_kind,
                    source_character_id=source.source_character_id,
                    conversation_id=source.conversation_id,
                    turn_id=source.turn_id,
                    message_id=source.message_id,
                    ref_id=source.ref_id,
                    source_time=source.source_time,
                    citation_label=source.citation_label,
                    source_deleted=source.source_deleted,
                )
            )

    async def get(self, owner_id: UUID, memory_id: UUID) -> MemoryRecord | None:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(memory).where(
                            memory.c.id == memory_id,
                            memory.c.owner_id == owner_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            sources = await self._sources(session, [row["current_revision_id"]])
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
        content_hash = normalized_content_hash(content)
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(memory)
                        .where(
                            memory.c.owner_id == owner_id,
                            memory.c.status == "active",
                            memory.c.scope_kind == scope_kind,
                            memory.c.character_id.is_not_distinct_from(character_id),
                            memory.c.area == area,
                            memory.c.type == type,
                            memory.c.normalized_content_hash == content_hash,
                        )
                        .order_by(memory.c.created_at, memory.c.id)
                        .limit(1)
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            sources = await self._sources(session, [row["current_revision_id"]])
            return self._record_from_row(
                row, sources.get(row["current_revision_id"], ())
            )

    async def find_deleted_duplicate(
        self,
        owner_id: UUID,
        *,
        scope_kind: str,
        character_id: UUID | None,
        area: str,
        type: str,
        content: str,
    ) -> MemoryRecord | None:
        content_hash = normalized_content_hash(content)
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(memory)
                        .where(
                            memory.c.owner_id == owner_id,
                            memory.c.status == "deleted",
                            memory.c.scope_kind == scope_kind,
                            memory.c.character_id.is_not_distinct_from(character_id),
                            memory.c.area == area,
                            memory.c.type == type,
                            memory.c.normalized_content_hash == content_hash,
                        )
                        .order_by(memory.c.created_at, memory.c.id)
                        .limit(1)
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            sources = await self._sources(session, [row["current_revision_id"]])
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
        content_cipher, key_version = self._cipher.encrypt(
            record.content, memory_aad("memory", owner_id, record.id)
        )
        revision_cipher, revision_key_version = self._cipher.encrypt(
            revision.content,
            memory_aad("memory_revision", owner_id, revision.id, memory_id=record.id),
        )
        async with self._connection() as session, session.begin():
            await session.execute(
                memory.insert().values(
                    id=record.id,
                    owner_id=owner_id,
                    scope_kind=record.scope_kind,
                    character_id=record.character_id,
                    area=record.area,
                    type=record.type,
                    layer=record.layer,
                    content_cipher=content_cipher,
                    key_version=key_version,
                    normalized_content_hash=normalized_content_hash(record.content),
                    fact_kind=record.fact_kind,
                    confidence=record.confidence,
                    importance=record.importance,
                    valid_from=record.valid_from,
                    valid_to=record.valid_to,
                    pinned=record.pinned,
                    status=record.status,
                    current_revision_id=record.current_revision_id,
                    last_accessed=record.last_accessed,
                    expires_at=record.expires_at,
                    version=record.version,
                    created_at=now,
                    updated_at=now,
                )
            )
            await session.execute(
                memory_revision.insert().values(
                    id=revision.id,
                    memory_id=record.id,
                    parent_id=revision.parent_id,
                    content_cipher=revision_cipher,
                    key_version=revision_key_version,
                    fact_kind=revision.fact_kind,
                    confidence=revision.confidence,
                    valid_from=revision.valid_from,
                    valid_to=revision.valid_to,
                    reason=revision.reason,
                    actor=revision.actor,
                    created_at=now,
                )
            )
            await self._insert_sources(session, revision.id, revision.sources)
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
            content_cipher, key_version = self._cipher.encrypt(
                content, memory_aad("memory", owner_id, memory_id)
            )
            columns["content_cipher"] = content_cipher
            columns["key_version"] = key_version
            columns["normalized_content_hash"] = normalized_content_hash(content)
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
        async with self._connection() as session, session.begin():
            row = (
                (
                    await session.execute(
                        select(memory)
                        .where(
                            memory.c.id == memory_id,
                            memory.c.owner_id == owner_id,
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise MemoryMissing
            if int(row["version"]) != expected_version:
                raise MemoryConflict("memory_version_conflict")
            await session.execute(
                update(memory)
                .where(memory.c.id == memory_id, memory.c.owner_id == owner_id)
                .values(
                    **columns,
                    version=memory.c.version + 1,
                    updated_at=now,
                )
            )
            if revision is not None:
                revision_cipher, revision_key_version = self._cipher.encrypt(
                    revision.content,
                    memory_aad(
                        "memory_revision",
                        owner_id,
                        revision.id,
                        memory_id=memory_id,
                    ),
                )
                await session.execute(
                    memory_revision.insert().values(
                        id=revision.id,
                        memory_id=memory_id,
                        parent_id=revision.parent_id,
                        content_cipher=revision_cipher,
                        key_version=revision_key_version,
                        fact_kind=revision.fact_kind,
                        confidence=revision.confidence,
                        valid_from=revision.valid_from,
                        valid_to=revision.valid_to,
                        reason=revision.reason,
                        actor=revision.actor,
                        created_at=now,
                    )
                )
                await self._insert_sources(session, revision.id, revision.sources)
            updated = (
                (
                    await session.execute(
                        select(memory).where(
                            memory.c.id == memory_id,
                            memory.c.owner_id == owner_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert updated is not None
            sources = await self._sources(session, [updated["current_revision_id"]])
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
        trace_id: UUID | None = None,
    ) -> MemoryRecord:
        stages: list[tuple[str, int]] = []
        current_stage: str | None = None
        try:
            async with self._connection() as session, session.begin():
                row = (
                    (
                        await session.execute(
                            select(memory)
                            .where(
                                memory.c.id == memory_id,
                                memory.c.owner_id == owner_id,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    raise MemoryMissing
                if int(row["version"]) != expected_version:
                    raise MemoryConflict("memory_version_conflict")
                updated = (
                    (
                        await session.execute(
                            update(memory)
                            .where(
                                memory.c.id == memory_id,
                                memory.c.owner_id == owner_id,
                            )
                            .values(
                                status="deleted",
                                content_cipher=None,
                                key_version=None,
                                version=memory.c.version + 1,
                                updated_at=now,
                            )
                            .returning(memory)
                        )
                    )
                    .mappings()
                    .first()
                )
                assert updated is not None
                # Propagate deletion to revisions (cascading provenance), links and
                # the durable outbox before recording the tombstone as propagated.
                current_stage = "provenance"
                provenance_count = int(
                    await session.scalar(
                        select(func.count())
                        .select_from(memory_source)
                        .where(
                            memory_source.c.memory_revision_id.in_(
                                select(memory_revision.c.id).where(
                                    memory_revision.c.memory_id == memory_id
                                )
                            )
                        )
                    )
                    or 0
                )
                current_stage = "revisions"
                revision_result = await session.execute(
                    delete(memory_revision).where(
                        memory_revision.c.memory_id == memory_id
                    )
                )
                revision_count = affected_rows(revision_result)
                current_stage = "provenance"
                link_result = await session.execute(
                    delete(memory_link).where(
                        (memory_link.c.from_memory_id == memory_id)
                        | (memory_link.c.to_memory_id == memory_id)
                    )
                )
                provenance_count += affected_rows(link_result)
                current_stage = "outbox"
                outbox_result = await session.execute(
                    outbox.insert().values(
                        event_id=uuid4(),
                        owner_id=owner_id,
                        topic="memory.deleted",
                        entity_type="memory",
                        entity_id=memory_id,
                        payload={
                            "version": int(updated["version"]),
                            "scope_kind": updated["scope_kind"],
                            "character_id": (
                                str(updated["character_id"])
                                if updated["character_id"] is not None
                                else None
                            ),
                        },
                        schema_version=1,
                        created_at=now,
                        trace_id=trace_id or uuid4(),
                    )
                )
                outbox_count = affected_rows(outbox_result)
                current_stage = "tombstone"
                tombstone = insert(deletion_tombstone).values(
                    entity_type="memory",
                    entity_id=memory_id,
                    deleted_at=now,
                    scope_kind=updated["scope_kind"],
                    version=int(updated["version"]),
                    propagation_state="propagated",
                )
                tombstone = tombstone.on_conflict_do_update(
                    index_elements=["entity_type", "entity_id"],
                    set_={
                        "deleted_at": tombstone.excluded.deleted_at,
                        "version": tombstone.excluded.version,
                        "propagation_state": "propagated",
                    },
                )
                tombstone_result = await session.execute(tombstone)
                tombstone_count = affected_rows(tombstone_result)
                current_stage = "captures"
                capture_count = await soft_delete_captures_for_memory(
                    session,
                    owner_id=owner_id,
                    memory_id=memory_id,
                    scope_kind=updated["scope_kind"],
                    character_id=updated["character_id"],
                    now=now,
                )
                sources = await self._sources(
                    session, [updated["current_revision_id"]]
                )
                record = self._record_from_row(
                    updated, sources.get(updated["current_revision_id"], ())
                )
                stages.extend(
                    [
                        ("revisions", revision_count),
                        ("provenance", provenance_count),
                        ("outbox", outbox_count),
                        ("tombstone", tombstone_count),
                        ("captures", capture_count),
                    ]
                )
        except Exception:
            if current_stage is not None:
                emit_deletion_propagation(
                    stage=current_stage, outcome="failed", count=0
                )
            raise
        for stage, count in stages:
            emit_deletion_propagation(stage=stage, outcome="completed", count=count)
        return record

    async def add_link(self, owner_id: UUID, link: MemoryLink) -> MemoryLink:
        async with self._connection() as session, session.begin():
            statement = (
                insert(memory_link)
                .values(
                    id=link.id,
                    owner_id=owner_id,
                    from_memory_id=link.from_memory_id,
                    to_memory_id=link.to_memory_id,
                    kind=link.kind,
                    created_at=link.created_at,
                )
                .on_conflict_do_nothing(
                    index_elements=["from_memory_id", "to_memory_id", "kind"]
                )
            )
            await session.execute(statement)
            row = (
                (
                    await session.execute(
                        select(memory_link).where(
                            memory_link.c.from_memory_id == link.from_memory_id,
                            memory_link.c.to_memory_id == link.to_memory_id,
                            memory_link.c.kind == link.kind,
                        )
                    )
                )
                .mappings()
                .first()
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
        async with self._connection() as session:
            found = await session.scalar(
                select(
                    exists(
                        select(1).where(
                            memory.c.id == memory_id,
                            memory.c.owner_id == owner_id,
                        )
                    )
                )
            )
            if not found:
                raise MemoryMissing
            rows = (
                (
                    await session.execute(
                        select(memory_link)
                        .where(
                            memory_link.c.owner_id == owner_id,
                            (memory_link.c.from_memory_id == memory_id)
                            | (memory_link.c.to_memory_id == memory_id),
                        )
                        .order_by(memory_link.c.created_at, memory_link.c.id)
                    )
                )
                .mappings()
                .all()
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
        async with self._connection() as session:
            found = await session.scalar(
                select(
                    exists(
                        select(1).where(
                            memory.c.id == memory_id,
                            memory.c.owner_id == owner_id,
                        )
                    )
                )
            )
            if not found:
                raise MemoryMissing
            rows = (
                (
                    await session.execute(
                        select(memory_revision)
                        .where(memory_revision.c.memory_id == memory_id)
                        .order_by(memory_revision.c.created_at, memory_revision.c.id)
                    )
                )
                .mappings()
                .all()
            )
            sources = await self._sources(session, [row["id"] for row in rows])
        return [
            self._revision_from_row(row, sources.get(row["id"], ()), owner_id)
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
        conditions = [
            memory.c.owner_id == owner_id,
            memory.c.status.in_(list(query.statuses)),
        ]
        if query.layers:
            conditions.append(memory.c.layer.in_(list(query.layers)))
        if query.types:
            conditions.append(memory.c.type.in_(list(query.types)))
        if query.areas:
            conditions.append(memory.c.area.in_(list(query.areas)))
        if query.scope_kind is not None:
            conditions.append(memory.c.scope_kind == query.scope_kind)
        if query.pinned is not None:
            conditions.append(memory.c.pinned == query.pinned)
        if character_id is not None:
            # Character memory view: only memories owned by the selected character.
            conditions.append(
                (memory.c.scope_kind == "character")
                & (memory.c.character_id == character_id)
            )
        else:
            conditions.append(
                ((memory.c.scope_kind == "owner_shared") & bool(query.include_shared))
                | (
                    (memory.c.scope_kind == "character")
                    & (memory.c.character_id == allowed_character_id)
                )
            )
        if not query.include_expired:
            conditions.append(
                memory.c.expires_at.is_(None) | (memory.c.expires_at > now)
            )
        if query.valid_at is not None:
            conditions.append(
                memory.c.valid_from.is_(None) | (memory.c.valid_from <= query.valid_at)
            )
            conditions.append(
                memory.c.valid_to.is_(None) | (memory.c.valid_to >= query.valid_at)
            )
        needle = query.query.casefold() if query.query else None
        batch_size = query.limit
        selected: list[tuple[Any, str]] = []
        async with self._connection() as session:
            offset = 0
            while len(selected) < query.limit:
                rows = (
                    (
                        await session.execute(
                            select(memory)
                            .where(*conditions)
                            .order_by(
                                memory.c.pinned.desc(),
                                memory.c.importance.desc(),
                                memory.c.updated_at.desc(),
                                memory.c.id.asc(),
                            )
                            .offset(offset)
                            .limit(batch_size)
                        )
                    )
                    .mappings()
                    .all()
                )
                if not rows:
                    break
                offset += len(rows)
                for row in rows:
                    content = self._list_content_from_row(row)
                    if content is None:
                        continue
                    if needle is not None and needle not in content.casefold():
                        continue
                    selected.append((row, content))
                    if len(selected) >= query.limit:
                        break
                if len(rows) < batch_size:
                    break
            selected_rows = [row for row, _ in selected]
            sources = await self._sources(
                session, [row["current_revision_id"] for row in selected_rows]
            )
        return [
            self._record_from_row(
                row,
                sources.get(row["current_revision_id"], ()),
                content=content,
            )
            for row, content in selected
        ]

    async def touch(
        self, owner_id: UUID, memory_ids: list[UUID], now: datetime
    ) -> None:
        if not memory_ids:
            return
        async with self._connection() as session, session.begin():
            await session.execute(
                update(memory)
                .where(
                    memory.c.owner_id == owner_id,
                    memory.c.id.in_(memory_ids),
                )
                .values(last_accessed=now)
            )

    async def export(
        self, owner_id: UUID, now: datetime, *, scope: MemoryAccessScope | None = None
    ) -> MemoryExport:
        filters = [memory.c.owner_id == owner_id]
        if scope is not None:
            shared = memory.c.scope_kind == "owner_shared"
            character = (memory.c.scope_kind == "character") & (
                memory.c.character_id == scope.character_id
            )
            if scope.scope_kind == "owner_shared":
                filters.append(shared)
            elif scope.scope_kind == "character":
                filters.append(character)
            else:
                filters.append(shared | character)
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(memory)
                        .where(*filters)
                        .order_by(memory.c.created_at, memory.c.id)
                    )
                )
                .mappings()
                .all()
            )
            all_ids = [row["id"] for row in rows]
            active_rows = [row for row in rows if row["status"] != "deleted"]
            memory_ids = [row["id"] for row in active_rows]
            revision_rows = (
                (
                    await session.execute(
                        select(memory_revision)
                        .where(memory_revision.c.memory_id.in_(memory_ids))
                        .order_by(memory_revision.c.created_at, memory_revision.c.id)
                    )
                )
                .mappings()
                .all()
                if memory_ids
                else []
            )
            revision_sources = await self._sources(
                session, [row["id"] for row in revision_rows]
            )
            current_sources = await self._sources(
                session, [row["current_revision_id"] for row in active_rows]
            )
            link_rows = (
                (
                    await session.execute(
                        select(memory_link)
                        .where(
                            memory_link.c.owner_id == owner_id,
                            memory_link.c.from_memory_id.in_(memory_ids),
                            memory_link.c.to_memory_id.in_(memory_ids),
                        )
                        .order_by(memory_link.c.created_at, memory_link.c.id)
                    )
                )
                .mappings()
                .all()
                if memory_ids
                else []
            )
            tombstone_rows = (
                (
                    await session.execute(
                        select(deletion_tombstone)
                        .where(
                            deletion_tombstone.c.entity_type == "memory",
                            deletion_tombstone.c.entity_id.in_(all_ids),
                        )
                        .order_by(
                            deletion_tombstone.c.deleted_at,
                            deletion_tombstone.c.entity_id,
                        )
                    )
                )
                .mappings()
                .all()
                if all_ids
                else []
            )
        return MemoryExport(
            exported_at=now,
            memories=tuple(
                self._record_from_row(
                    row, current_sources.get(row["current_revision_id"], ())
                )
                for row in active_rows
            ),
            revisions=tuple(
                self._revision_from_row(
                    row, revision_sources.get(row["id"], ()), owner_id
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
