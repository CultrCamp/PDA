"""PostgreSQL repository for encrypted knowledge and derived search indexes."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from uuid import UUID, uuid4

import asyncpg

from pda_memory.knowledge import (
    CipherProtocol,
    EmbeddingSpace,
    FtsCandidate,
    IndexLagStatus,
    KnowledgeConflictLink,
    KnowledgeEntity,
    KnowledgeTombstone,
    ScopedSearchGrant,
    StoredKnowledgeChunk,
    StoredKnowledgeDocument,
    TargetDependency,
    TargetDependencyInput,
    TargetInput,
    TargetRecord,
    Vector,
    VectorCandidate,
    _IndexRows,
    _ScopedChunk,
    _valid_vector,
    _validate_document,
    knowledge_aad,
)
from pda_memory.model import (
    EmbeddingSpacePendingChunks,
    EmbeddingSpaceSwitchError,
    KnowledgeConflict,
    KnowledgeMissing,
    KnowledgeValidationError,
    MemoryArea,
    MemoryScope,
)
from pda_memory.tokenizer import TokenizedDocument, TokenizedQuery
from pda_providers.embedding import EmbeddingProviderError

_DOCUMENT_COLUMNS = (
    "id",
    "owner_id",
    "area",
    "scope_kind",
    "character_id",
    "title_ciphertext",
    "body_ciphertext",
    "citation_ciphertext",
    "key_version",
    "content_hash",
    "version",
    "origin_ref",
    "source_kind",
    "source_time",
    "expires_at",
    "fact_kind",
    "confidence",
    "pinned",
    "status",
    "created_at",
    "updated_at",
    "deleted_at",
)
_DOCUMENT = """d.*, ARRAY(
    SELECT t.target_id FROM knowledge_document_target t
    WHERE t.document_id = d.id AND t.owner_id = d.owner_id ORDER BY t.target_id
) AS target_ids"""
_CHUNK = """jsonb_build_object(
    'id', c.id, 'document_id', c.document_id, 'ordinal', c.ordinal,
    'chunk_hash', c.chunk_hash, 'token_estimate', c.token_estimate,
    'index_version', c.index_version, 'key_version', c.key_version
) AS chunk_metadata, c.chunk_ciphertext AS stored_chunk_ciphertext"""
_ACTIVE = """status = 'active' AND deleted_at IS NULL
    AND (expires_at IS NULL OR expires_at > $5)"""
_SCOPE = f"""owner_id = $1 AND area = ANY($2::text[])
    AND ((scope_kind = 'owner_shared' AND character_id IS NULL AND $3::text <> 'character_only')
         OR (scope_kind = 'character' AND character_id = $4::uuid AND $3 <> 'shared_only'))
    AND {_ACTIVE}"""
_LIST_SCOPE = _SCOPE.replace(
    "(expires_at IS NULL OR expires_at > $5)",
    "($6::boolean OR expires_at IS NULL OR expires_at > $5)",
)
_CANDIDATE = """chunk_id, document_id, area, scope_kind, character_id, chunk_hash,
    token_estimate, updated_at, expires_at, confidence, pinned"""
_SPACE = """id, owner_id, provider_id, model, dimension AS dimensions, metric,
    space_version, index_version, state, indexed_chunks, total_chunks, last_error,
    created_at, activated_at, updated_at"""


def _grant_args(
    grant: ScopedSearchGrant,
) -> tuple[UUID, list[MemoryArea], str, UUID | None, datetime]:
    return (
        grant.owner_id,
        sorted(grant.allowed_areas),
        grant.scope_mode,
        grant.active_character_id,
        grant.as_of,
    )


def _document(row: asyncpg.Record) -> StoredKnowledgeDocument:
    return StoredKnowledgeDocument.model_validate(
        {key: row[key] for key in StoredKnowledgeDocument.model_fields}
    )


def _chunk_pair(row: asyncpg.Record) -> _ScopedChunk:
    metadata = json.loads(row["chunk_metadata"])
    metadata["chunk_ciphertext"] = row["stored_chunk_ciphertext"]
    return _document(row), StoredKnowledgeChunk.model_validate(metadata)


def _tsvector(terms: TokenizedDocument) -> str:
    # Keep tokenizer lexemes and positions through PostgreSQL's tsvector input.
    entries: dict[str, list[str]] = {}
    position = 0
    for weight, words in (
        ("A", terms.title_lexemes),
        ("B", terms.tag_lexemes),
        ("C", terms.body_lexemes),
    ):
        for word in words:
            position += 1
            positions = entries.setdefault(word, [])
            positions.append(f"{position}{weight}")
    escaped = (
        (word.replace("\\", "\\\\").replace("'", "''"), positions)
        for word, positions in entries.items()
    )
    return " ".join(f"'{word}':{','.join(positions)}" for word, positions in escaped)


class PostgresKnowledgeStore:
    """Use the application PostgreSQL pool for knowledge operations."""

    def __init__(self, pool: asyncpg.Pool, cipher: CipherProtocol) -> None:
        self._pool = pool
        self._cipher = cipher

    async def search_fts(
        self,
        grant: ScopedSearchGrant,
        tokenized_query: TokenizedQuery,
        limit: int,
    ) -> tuple[FtsCandidate, ...]:
        async with self._pool.acquire() as connection:
            if (
                limit <= 0
                or not grant.allowed_areas
                or not tokenized_query.tsquery_expr
            ):
                return ()
            rows = await connection.fetch(
                f"""WITH scoped AS MATERIALIZED (
                        SELECT {_CANDIDATE}, tsv FROM v_active_fts_candidates WHERE {_SCOPE}
                    ) SELECT {_CANDIDATE}, tsvector_to_array(tsv) AS lexemes,
                             ts_rank_cd(tsv, to_tsquery('simple', $6)) AS fts_score
                      FROM scoped WHERE tsv @@ to_tsquery('simple', $6)
                      ORDER BY fts_score DESC, document_id, chunk_id LIMIT $7""",
                *_grant_args(grant),
                tokenized_query.tsquery_expr,
                limit,
            )
            candidates = []
            for rank, row in enumerate(rows, 1):
                fields = dict(row)
                lexemes = tuple(fields.pop("lexemes"))
                candidates.append(
                    FtsCandidate(**fields, lexemes=lexemes, fts_rank=rank)
                )
            return tuple(candidates)

    async def search_vectors(
        self,
        grant: ScopedSearchGrant,
        space_id: UUID,
        query_vector: Vector,
        dimensions: int,
        limit: int,
    ) -> tuple[VectorCandidate, ...]:
        async with self._pool.acquire() as connection:
            if limit <= 0 or not grant.allowed_areas:
                return ()
            if not _valid_vector(query_vector, dimensions) or dimensions <= 0:
                raise KnowledgeValidationError(
                    "Query vector has invalid dimensions or values"
                )
            rows = await connection.fetch(
                f"""WITH scoped AS MATERIALIZED (
                        SELECT {_CANDIDATE}, metric, embedding, space_id
                        FROM v_active_vector_candidates
                        WHERE {_SCOPE} AND space_id = $6 AND dimension = $7
                    ) SELECT {_CANDIDATE}, space_id,
                        CASE metric
                            WHEN 'cosine' THEN
                                CASE WHEN vector_norm(embedding) = 0 OR vector_norm($8::text::vector) = 0
                                     THEN 1.0 ELSE embedding <=> $8::text::vector END
                            WHEN 'l2' THEN embedding <-> $8::text::vector
                            WHEN 'ip' THEN embedding <#> $8::text::vector
                        END AS distance
                      FROM scoped ORDER BY distance, document_id, chunk_id LIMIT $9""",
                *_grant_args(grant),
                space_id,
                dimensions,
                json.dumps(query_vector),
                limit,
            )
            return tuple(
                VectorCandidate(**dict(row), vector_rank=rank)
                for rank, row in enumerate(rows, 1)
            )

    async def get_document(
        self,
        owner_id: UUID,
        document_id: UUID,
    ) -> StoredKnowledgeDocument:
        async with self._pool.acquire() as connection:
            return await _get_document(connection, owner_id, document_id)

    async def list_documents(
        self,
        grant: ScopedSearchGrant,
        *,
        include_expired: bool = False,
    ) -> tuple[StoredKnowledgeDocument, ...]:
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                f"SELECT {_DOCUMENT} FROM knowledge_document d WHERE {_LIST_SCOPE} ORDER BY d.id",
                *_grant_args(grant),
                include_expired,
            )
            return tuple(map(_document, rows))

    async def list_chunks(
        self,
        owner_id: UUID,
        document_id: UUID,
    ) -> tuple[StoredKnowledgeChunk, ...]:
        async with self._pool.acquire() as connection:
            await _get_document(connection, owner_id, document_id)
            rows = await connection.fetch(
                """SELECT id, document_id, ordinal, chunk_hash, token_estimate, index_version,
                          chunk_ciphertext, key_version
                   FROM knowledge_chunk WHERE owner_id = $1 AND document_id = $2 ORDER BY ordinal""",
                owner_id,
                document_id,
            )
            return tuple(StoredKnowledgeChunk.model_validate(dict(row)) for row in rows)

    async def get_scoped_chunk(
        self,
        grant: ScopedSearchGrant,
        chunk_id: UUID,
    ) -> _ScopedChunk | None:
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                f"""SELECT {_DOCUMENT}, {_CHUNK}
                    FROM (SELECT * FROM knowledge_document WHERE {_SCOPE}) d
                    JOIN knowledge_chunk c ON c.document_id = d.id
                    WHERE c.id = $6""",
                *_grant_args(grant),
                chunk_id,
            )
            return _chunk_pair(row) if row else None

    async def get_scoped_terms(
        self,
        grant: ScopedSearchGrant,
        chunk_id: UUID,
    ) -> TokenizedDocument | None:
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                f"""SELECT tsvector_to_array(ts_filter(tsv, '{{A}}')) AS title,
                           tsvector_to_array(ts_filter(tsv, '{{B}}')) AS tags,
                           tsvector_to_array(ts_filter(tsv, '{{C}}')) AS body
                    FROM v_active_fts_candidates WHERE {_SCOPE} AND chunk_id = $6""",
                *_grant_args(grant),
                chunk_id,
            )
            if row is None:
                return None
            return TokenizedDocument(
                "",
                tuple(row["title"]),
                tuple(row["body"]),
                tuple(row["tags"]),
                {
                    "A": " ".join(row["title"]),
                    "B": " ".join(row["tags"]),
                    "C": " ".join(row["body"]),
                },
            )

    async def list_active_chunks(
        self,
        owner_id: UUID,
        as_of: datetime,
    ) -> tuple[_ScopedChunk, ...]:
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                f"""SELECT {_DOCUMENT}, {_CHUNK}
                    FROM knowledge_document d JOIN knowledge_chunk c ON c.document_id = d.id
                    WHERE d.owner_id = $1 AND d.status = 'active' AND d.deleted_at IS NULL
                        AND (d.expires_at IS NULL OR d.expires_at > $2)
                    ORDER BY d.id, c.ordinal""",
                owner_id,
                as_of,
            )
            return tuple(map(_chunk_pair, rows))

    async def get_active_chunk(
        self,
        owner_id: UUID,
        chunk_id: UUID,
        as_of: datetime,
    ) -> _ScopedChunk | None:
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                f"""SELECT {_DOCUMENT}, {_CHUNK}
                    FROM knowledge_document d JOIN knowledge_chunk c ON c.document_id = d.id
                    WHERE d.owner_id = $1 AND c.id = $2 AND d.status = 'active'
                        AND d.deleted_at IS NULL AND (d.expires_at IS NULL OR d.expires_at > $3)""",
                owner_id,
                chunk_id,
                as_of,
            )
            return _chunk_pair(row) if row else None

    async def save_document(
        self,
        document: StoredKnowledgeDocument,
        expected_version: int | None,
        active_space_id: UUID | None,
        index: _IndexRows | None,
    ) -> None:
        async with (
            self._pool.acquire() as connection,
            connection.transaction(),
        ):
            await _lock_owner(connection, document.owner_id)
            old = await connection.fetchrow(
                """SELECT owner_id, version, deleted_at, area, scope_kind, character_id,
                          content_hash
                   FROM knowledge_document WHERE id = $1 FOR UPDATE""",
                document.id,
            )
            if (old is None and expected_version is not None) or (
                old is not None
                and (
                    old["owner_id"] != document.owner_id
                    or old["version"] != expected_version
                    or old["deleted_at"] is not None
                    or old["area"] != document.area
                    or old["scope_kind"] != document.scope_kind
                    or old["character_id"] != document.character_id
                    or (old["content_hash"] != document.content_hash and index is None)
                )
            ):
                raise KnowledgeConflict("Document changed while indexing")
            targets = await connection.fetch(
                """SELECT id FROM target WHERE owner_id = $1 AND id = ANY($2::uuid[])
                   AND status = 'active'""",
                document.owner_id,
                document.target_ids,
            )
            _validate_document(document, {row["id"] for row in targets})
            space = await _active_space(connection, document.owner_id)
            if index is not None and (space.id if space else None) != active_space_id:
                raise KnowledgeConflict("Active embedding space changed while indexing")

            placeholders = ", ".join(
                f"${n}" for n in range(1, len(_DOCUMENT_COLUMNS) + 1)
            )
            assignments = ", ".join(
                f"{column} = EXCLUDED.{column}" for column in _DOCUMENT_COLUMNS[2:]
            )
            values = document.model_dump()
            result = await connection.execute(
                f"""INSERT INTO knowledge_document ({", ".join(_DOCUMENT_COLUMNS)})
                    VALUES ({placeholders}) ON CONFLICT (id) DO UPDATE SET {assignments}
                    WHERE knowledge_document.owner_id = EXCLUDED.owner_id
                      AND knowledge_document.version = ${len(_DOCUMENT_COLUMNS) + 1}::bigint
                      AND knowledge_document.deleted_at IS NULL""",
                *(values[column] for column in _DOCUMENT_COLUMNS),
                expected_version,
            )
            if result != "INSERT 0 1":
                raise KnowledgeConflict("Document changed while indexing")
            await connection.execute(
                "DELETE FROM knowledge_document_target WHERE document_id = $1 AND owner_id = $2",
                document.id,
                document.owner_id,
            )
            await connection.executemany(
                """INSERT INTO knowledge_document_target (document_id, owner_id, target_id)
                   VALUES ($1, $2, $3)""",
                [
                    (document.id, document.owner_id, target_id)
                    for target_id in set(document.target_ids)
                ],
            )
            if index is not None:
                await _replace_index(connection, document, space, index)

    async def get_active_space(
        self,
        owner_id: UUID,
    ) -> EmbeddingSpace | None:
        async with self._pool.acquire() as connection:
            return await _active_space(connection, owner_id)

    async def create_embedding_space(
        self,
        space: EmbeddingSpace,
    ) -> EmbeddingSpace:
        async with self._pool.acquire() as connection:
            if space.state != "building":
                raise KnowledgeConflict(
                    "An embedding space must start in the building state"
                )
            async with connection.transaction():
                await _lock_owner(connection, space.owner_id)
                try:
                    row = await connection.fetchrow(
                        f"""INSERT INTO embedding_space
                            (id, owner_id, provider_id, model, dimension, metric, space_version,
                             index_version, state, indexed_chunks, total_chunks, created_at, updated_at)
                            SELECT $1, $2, $3, $4, $5, $6, next_version, next_version,
                                   'building', $7, $8, $9, $10
                            FROM (SELECT coalesce(max(space_version), 0) + 1 AS next_version
                                  FROM embedding_space WHERE owner_id = $2) versions
                            RETURNING {_SPACE}""",
                        space.id,
                        space.owner_id,
                        space.provider_id,
                        space.model,
                        space.dimensions,
                        space.metric,
                        space.indexed_chunks,
                        space.total_chunks,
                        space.created_at,
                        space.updated_at,
                    )
                except asyncpg.UniqueViolationError as error:
                    raise KnowledgeConflict(
                        "An embedding build is already in progress or invalid"
                    ) from error
                return EmbeddingSpace.model_validate(dict(row))

    async def update_embedding_space(
        self,
        space: EmbeddingSpace,
    ) -> EmbeddingSpace:
        async with self._pool.acquire() as connection:
            if space.state not in ("building", "failed"):
                raise EmbeddingSpaceSwitchError("Embedding space transition is invalid")
            async with connection.transaction():
                await _lock_owner(connection, space.owner_id)
                row = await connection.fetchrow(
                    f"""UPDATE embedding_space
                        SET state = $3, indexed_chunks = $4, total_chunks = $5,
                            last_error = $6, updated_at = $7
                        WHERE owner_id = $1 AND id = $2 AND state = 'building'
                        RETURNING {_SPACE}""",
                    space.owner_id,
                    space.id,
                    space.state,
                    space.indexed_chunks,
                    space.total_chunks,
                    space.last_error,
                    space.updated_at,
                )
                if row is None:
                    raise EmbeddingSpaceSwitchError(
                        "Embedding space transition is invalid"
                    )
                if space.state == "failed":
                    await connection.execute(
                        "DELETE FROM search_vector WHERE owner_id = $1 AND space_id = $2",
                        space.owner_id,
                        space.id,
                    )
                return EmbeddingSpace.model_validate(dict(row))

    async def switch_active_space_atomic(
        self,
        owner_id: UUID,
        space_id: UUID,
        as_of: datetime,
    ) -> EmbeddingSpace:
        async with (
            self._pool.acquire() as connection,
            connection.transaction(),
        ):
            await _lock_owner(connection, owner_id)
            spaces = await connection.fetch(
                """SELECT id, state FROM embedding_space
                   WHERE owner_id = $1 AND (id = $2 OR state = 'active') FOR UPDATE""",
                owner_id,
                space_id,
            )
            if not any(
                row["id"] == space_id and row["state"] == "building" for row in spaces
            ):
                raise EmbeddingSpaceSwitchError(
                    "Embedding space is not eligible for activation"
                )
            counts = await connection.fetchrow(
                """SELECT count(*) AS total, count(v.chunk_id) AS indexed
                   FROM knowledge_document d JOIN knowledge_chunk c ON c.document_id = d.id
                   LEFT JOIN search_vector v ON (v.area, v.chunk_id, v.space_id) = (c.area, c.id, $2)
                   WHERE d.owner_id = $1 AND d.status = 'active' AND d.deleted_at IS NULL
                     AND (d.expires_at IS NULL OR d.expires_at > $3)""",
                owner_id,
                space_id,
                as_of,
            )
            if counts["total"] != counts["indexed"]:
                raise EmbeddingSpacePendingChunks("Embedding space has pending chunks")
            await connection.execute(
                "UPDATE embedding_space SET state = 'retired', updated_at = $2 WHERE owner_id = $1 AND state = 'active'",
                owner_id,
                as_of,
            )
            row = await connection.fetchrow(
                f"""UPDATE embedding_space SET state = 'active', activated_at = $3, updated_at = $3,
                                              total_chunks = $4, indexed_chunks = $4
                    WHERE owner_id = $1 AND id = $2 RETURNING {_SPACE}""",
                owner_id,
                space_id,
                as_of,
                counts["total"],
            )
            return EmbeddingSpace.model_validate(dict(row))

    async def get_vector(
        self,
        area: MemoryArea,
        space_id: UUID,
        chunk_id: UUID,
    ) -> Vector | None:
        async with self._pool.acquire() as connection:
            vector = await connection.fetchval(
                "SELECT embedding::text FROM search_vector WHERE area = $1 AND space_id = $2 AND chunk_id = $3",
                area,
                space_id,
                chunk_id,
            )
            return tuple(json.loads(vector)) if vector is not None else None

    async def upsert_vectors(
        self,
        owner_id: UUID,
        space_id: UUID,
        vectors: dict[UUID, Vector],
    ) -> None:
        async with (
            self._pool.acquire() as connection,
            connection.transaction(),
        ):
            await _lock_owner(connection, owner_id)
            row = await connection.fetchrow(
                f"SELECT {_SPACE} FROM embedding_space WHERE owner_id = $1 AND id = $2 AND state = 'building' FOR UPDATE",
                owner_id,
                space_id,
            )
            if row is None:
                raise EmbeddingSpaceSwitchError("Embedding space is not building")
            space = EmbeddingSpace.model_validate(dict(row))
            await _write_vectors(connection, space, vectors)

    async def get_index_lag(
        self,
        grant: ScopedSearchGrant,
        space_id: UUID | None,
    ) -> IndexLagStatus:
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(
                f"""SELECT count(*) AS total, count(v.chunk_id) AS indexed
                    FROM (SELECT * FROM knowledge_document WHERE {_SCOPE}) d
                    JOIN knowledge_chunk c ON c.document_id = d.id
                    LEFT JOIN search_vector v ON (v.area, v.chunk_id, v.space_id) = (c.area, c.id, $6)""",
                *_grant_args(grant),
                space_id,
            )
            return IndexLagStatus(
                space_id=space_id,
                indexed_chunks=row["indexed"],
                total_chunks=row["total"],
                pending_chunks=row["total"] - row["indexed"],
            )

    async def delete_document(
        self,
        owner_id: UUID,
        document_id: UUID,
        expected_version: int | None = None,
    ) -> KnowledgeTombstone:
        async with (
            self._pool.acquire() as connection,
            connection.transaction(),
        ):
            await _lock_owner(connection, owner_id)
            row = await connection.fetchrow(
                "SELECT version, scope_kind, character_id, deleted_at FROM knowledge_document WHERE owner_id = $1 AND id = $2 FOR UPDATE",
                owner_id,
                document_id,
            )
            if row is None:
                raise KnowledgeMissing("Knowledge document not found")
            previous_version = row["version"] - (row["deleted_at"] is not None)
            if expected_version is not None and previous_version != expected_version:
                raise KnowledgeConflict("Document version changed")
            if row["deleted_at"] is not None:
                return await _get_tombstone(
                    connection, owner_id, "knowledge_document", document_id
                )
            deleted_at = await connection.fetchval("SELECT now()")
            version = row["version"] + 1
            chunks = await connection.fetch(
                "DELETE FROM knowledge_chunk WHERE owner_id = $1 AND document_id = $2 RETURNING id",
                owner_id,
                document_id,
            )
            for chunk in chunks:
                await _record_deletion(
                    connection,
                    owner_id,
                    "knowledge_chunk",
                    chunk["id"],
                    row["scope_kind"],
                    row["character_id"],
                    version,
                    deleted_at,
                )
            await connection.execute(
                "DELETE FROM knowledge_conflict_link WHERE owner_id = $1 AND $2 IN (from_document_id, to_document_id)",
                owner_id,
                document_id,
            )
            await connection.execute(
                "DELETE FROM knowledge_document_target WHERE owner_id = $1 AND document_id = $2",
                owner_id,
                document_id,
            )
            await connection.execute(
                """UPDATE knowledge_document
                   SET title_ciphertext = ''::bytea, body_ciphertext = ''::bytea,
                       citation_ciphertext = ''::bytea, content_hash = '', fts_indexed_hash = NULL,
                       origin_ref = '{}', status = 'deleted', deleted_at = now(),
                       updated_at = now(), version = $3
                   WHERE owner_id = $1 AND id = $2""",
                owner_id,
                document_id,
                version,
            )
            return await _record_deletion(
                connection,
                owner_id,
                "knowledge_document",
                document_id,
                row["scope_kind"],
                row["character_id"],
                version,
                deleted_at,
            )

    async def create_target(
        self,
        owner_id: UUID,
        data: TargetInput,
    ) -> TargetRecord:
        async with self._pool.acquire() as connection:
            target_id = uuid4()
            ciphertext, key_version = self._cipher.encrypt(
                data.description,
                _infrastructure_aad("target.notes", owner_id, target_id),
            )
            try:
                row = await connection.fetchrow(
                    """INSERT INTO target (id, owner_id, slug, kind, notes_ciphertext, key_version)
                       VALUES ($1, $2, $3, $4, $5, $6) RETURNING *""",
                    target_id,
                    owner_id,
                    data.name,
                    data.kind,
                    ciphertext,
                    key_version,
                )
            except asyncpg.UniqueViolationError as error:
                raise KnowledgeConflict(
                    "An active target already has this name"
                ) from error
            return self._target(row)

    def _target(self, row: asyncpg.Record) -> TargetRecord:
        return TargetRecord(
            id=row["id"],
            owner_id=row["owner_id"],
            name=row["slug"],
            kind=row["kind"],
            created_at=row["created_at"],
            description=self._cipher.decrypt(
                row["notes_ciphertext"],
                row["key_version"],
                _infrastructure_aad("target.notes", row["owner_id"], row["id"]),
            ),
        )

    async def list_targets(
        self,
        owner_id: UUID,
    ) -> tuple[TargetRecord, ...]:
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                "SELECT * FROM target WHERE owner_id = $1 AND status = 'active' ORDER BY created_at, id",
                owner_id,
            )
            return tuple(map(self._target, rows))

    async def delete_target(
        self,
        owner_id: UUID,
        target_id: UUID,
    ) -> KnowledgeTombstone:
        async with (
            self._pool.acquire() as connection,
            connection.transaction(),
        ):
            await _lock_owner(connection, owner_id)
            row = await connection.fetchrow(
                "SELECT version, deleted_at FROM target WHERE owner_id = $1 AND id = $2 FOR UPDATE",
                owner_id,
                target_id,
            )
            if row is None:
                raise KnowledgeMissing("Infrastructure target not found")
            if row["deleted_at"] is not None:
                return await _get_tombstone(connection, owner_id, "target", target_id)
            deleted_at = await connection.fetchval(
                """UPDATE target SET status = 'deleted', deleted_at = now(), notes_ciphertext = NULL,
                          key_version = NULL, slug = id::text
                   WHERE owner_id = $1 AND id = $2 RETURNING deleted_at""",
                owner_id,
                target_id,
            )
            await connection.execute(
                "DELETE FROM target_dependency WHERE owner_id = $1 AND $2 IN (from_target_id, to_target_id)",
                owner_id,
                target_id,
            )
            await connection.execute(
                """WITH removed AS (
                       DELETE FROM knowledge_document_target WHERE owner_id = $1 AND target_id = $2
                       RETURNING document_id
                   )
                   UPDATE knowledge_document SET version = version + 1, updated_at = now()
                   WHERE owner_id = $1 AND id IN (SELECT document_id FROM removed)""",
                owner_id,
                target_id,
            )
            return await _record_deletion(
                connection,
                owner_id,
                "target",
                target_id,
                "owner_shared",
                None,
                row["version"],
                deleted_at,
            )

    async def create_target_dependency(
        self,
        owner_id: UUID,
        data: TargetDependencyInput,
    ) -> TargetDependency:
        async with (
            self._pool.acquire() as connection,
            connection.transaction(),
        ):
            await _lock_owner(connection, owner_id)
            row = await connection.fetchrow(
                """INSERT INTO target_dependency
                       (id, owner_id, from_target_id, to_target_id, dependency_kind)
                   SELECT $1, $2, $3, $4, $5
                   WHERE (SELECT count(*) FROM target WHERE owner_id = $2
                          AND id IN ($3, $4) AND status = 'active') = 2
                   ON CONFLICT (owner_id, from_target_id, to_target_id, dependency_kind)
                   DO UPDATE SET dependency_kind = EXCLUDED.dependency_kind
                   RETURNING id, owner_id, from_target_id, to_target_id,
                             dependency_kind AS kind, created_at""",
                uuid4(),
                owner_id,
                data.from_target_id,
                data.to_target_id,
                data.kind,
            )
            if row is None:
                raise KnowledgeMissing("Infrastructure target not found")
            return TargetDependency.model_validate(dict(row))

    async def list_dependencies_for_targets(
        self,
        owner_id: UUID,
        target_ids: Iterable[UUID],
    ) -> tuple[TargetDependency, ...]:
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                """SELECT id, owner_id, from_target_id, to_target_id, dependency_kind AS kind, created_at
                   FROM target_dependency WHERE owner_id = $1
                     AND (from_target_id = ANY($2::uuid[]) OR to_target_id = ANY($2::uuid[]))
                   ORDER BY created_at, id""",
                owner_id,
                list(target_ids),
            )
            return tuple(TargetDependency.model_validate(dict(row)) for row in rows)

    async def get_targets_for_documents(
        self,
        grant: ScopedSearchGrant,
        document_ids: Iterable[UUID],
    ) -> dict[UUID, tuple[TargetRecord, ...]]:
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                f"""SELECT d.id AS document_id, t.*
                    FROM (SELECT id FROM knowledge_document WHERE {_SCOPE} AND area = 'infrastructure'
                          AND id = ANY($6::uuid[])) d
                    LEFT JOIN knowledge_document_target l ON l.document_id = d.id
                    LEFT JOIN target t ON t.id = l.target_id AND t.owner_id = l.owner_id AND t.status = 'active'
                    ORDER BY d.id, t.id""",
                *_grant_args(grant),
                list(document_ids),
            )
            targets: dict[UUID, list[TargetRecord]] = {}
            for row in rows:
                group = targets.setdefault(row["document_id"], [])
                if row["id"] is not None:
                    group.append(self._target(row))
            return {doc_id: tuple(group) for doc_id, group in targets.items()}

    async def upsert_conflict_link(
        self,
        link: KnowledgeConflictLink,
    ) -> KnowledgeConflictLink:
        async with self._pool.acquire() as connection:
            if link.from_document_id == link.to_document_id:
                raise KnowledgeValidationError("A conflict requires distinct documents")
            ciphertext, key_version = self._cipher.encrypt(
                link.note, _conflict_aad(link.owner_id, link.id)
            )
            async with connection.transaction():
                await _lock_owner(connection, link.owner_id)
                await _get_document(connection, link.owner_id, link.from_document_id)
                await _get_document(connection, link.owner_id, link.to_document_id)
                result = await connection.execute(
                    """INSERT INTO knowledge_conflict_link
                           (id, owner_id, from_document_id, to_document_id, kind, resolution_state,
                            note_ciphertext, key_version, created_at)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                       ON CONFLICT (id) DO UPDATE SET from_document_id = EXCLUDED.from_document_id,
                           to_document_id = EXCLUDED.to_document_id, kind = EXCLUDED.kind,
                           resolution_state = EXCLUDED.resolution_state, note_ciphertext = EXCLUDED.note_ciphertext,
                           key_version = EXCLUDED.key_version, created_at = EXCLUDED.created_at
                       WHERE knowledge_conflict_link.owner_id = EXCLUDED.owner_id""",
                    link.id,
                    link.owner_id,
                    link.from_document_id,
                    link.to_document_id,
                    link.kind,
                    link.resolution_state,
                    ciphertext,
                    key_version,
                    link.created_at,
                )
                if result != "INSERT 0 1":
                    raise KnowledgeMissing("Knowledge conflict not found")
            return link

    async def list_conflicts_for_documents(
        self,
        grant: ScopedSearchGrant,
        document_ids: Iterable[UUID],
    ) -> tuple[KnowledgeConflictLink, ...]:
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(
                f"""WITH scoped AS (SELECT id FROM knowledge_document WHERE {_SCOPE})
                    SELECT l.* FROM knowledge_conflict_link l
                    JOIN scoped a ON a.id = l.from_document_id
                    JOIN scoped b ON b.id = l.to_document_id
                    WHERE l.owner_id = $1 AND (l.from_document_id = ANY($6::uuid[])
                                               OR l.to_document_id = ANY($6::uuid[]))
                    ORDER BY l.created_at, l.id""",
                *_grant_args(grant),
                list(document_ids),
            )
            links = []
            for row in rows:
                values = dict(row)
                ciphertext = values.pop("note_ciphertext")
                key_version = values.pop("key_version")
                values["note"] = self._cipher.decrypt(
                    ciphertext, key_version, _conflict_aad(row["owner_id"], row["id"])
                )
                links.append(KnowledgeConflictLink.model_validate(values))
            return tuple(links)


async def _lock_owner(connection: asyncpg.Connection, owner_id: UUID) -> None:
    # Serialize same-owner corpus mutations and activation coverage checks across processes.
    if (
        await connection.fetchval(
            "SELECT id FROM owner WHERE id = $1 FOR UPDATE", owner_id
        )
        is None
    ):
        raise KnowledgeMissing("Knowledge owner not found")


async def _get_document(
    connection: asyncpg.Connection,
    owner_id: UUID,
    document_id: UUID,
) -> StoredKnowledgeDocument:
    row = await connection.fetchrow(
        f"""SELECT {_DOCUMENT} FROM knowledge_document d
            WHERE d.owner_id = $1 AND d.id = $2 AND d.deleted_at IS NULL""",
        owner_id,
        document_id,
    )
    if row is None:
        raise KnowledgeMissing("Knowledge document not found")
    return _document(row)


async def _active_space(
    connection: asyncpg.Connection, owner_id: UUID
) -> EmbeddingSpace | None:
    row = await connection.fetchrow(
        f"SELECT {_SPACE} FROM embedding_space WHERE owner_id = $1 AND state = 'active'",
        owner_id,
    )
    return EmbeddingSpace.model_validate(dict(row)) if row else None


async def _replace_index(
    connection: asyncpg.Connection,
    document: StoredKnowledgeDocument,
    space: EmbeddingSpace | None,
    index: _IndexRows,
) -> None:
    await connection.execute(
        """DELETE FROM knowledge_chunk WHERE owner_id = $1 AND document_id = $2
           AND NOT (id = ANY($3::uuid[]))""",
        document.owner_id,
        document.id,
        [chunk.id for chunk, _, _ in index],
    )
    for chunk, terms, _ in index:
        if chunk.document_id != document.id:
            raise KnowledgeValidationError("Chunk does not belong to the document")
        result = await connection.execute(
            """INSERT INTO knowledge_chunk
                   (id, owner_id, area, document_id, ordinal, chunk_ciphertext, key_version,
                    chunk_hash, token_estimate, index_version)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
               ON CONFLICT (id) DO UPDATE SET ordinal = EXCLUDED.ordinal
               WHERE knowledge_chunk.document_id = EXCLUDED.document_id
                 AND knowledge_chunk.chunk_hash = EXCLUDED.chunk_hash""",
            chunk.id,
            document.owner_id,
            document.area,
            document.id,
            chunk.ordinal,
            chunk.chunk_ciphertext,
            chunk.key_version,
            chunk.chunk_hash,
            chunk.token_estimate,
            chunk.index_version,
        )
        if result != "INSERT 0 1":
            raise KnowledgeConflict("Chunk identity changed while indexing")
        await connection.execute(
            """INSERT INTO knowledge_fts_index (area, chunk_id, owner_id, document_id, scope_kind, character_id, tsv)
               VALUES ($1, $2, $3, $4, $5, $6, $7::text::tsvector)
               ON CONFLICT (area, chunk_id) DO UPDATE SET tsv = EXCLUDED.tsv""",
            document.area,
            chunk.id,
            document.owner_id,
            document.id,
            document.scope_kind,
            document.character_id,
            _tsvector(terms),
        )
    if space is not None:
        await _write_vectors(
            connection,
            space,
            {chunk.id: vector for chunk, _, vector in index if vector is not None},
        )
    await connection.execute(
        """UPDATE knowledge_document SET fts_indexed_hash = content_hash, index_version = $3
           WHERE owner_id = $1 AND id = $2""",
        document.owner_id,
        document.id,
        space.index_version if space else 1,
    )


async def _write_vectors(
    connection: asyncpg.Connection,
    space: EmbeddingSpace,
    vectors: dict[UUID, Vector],
) -> None:
    if any(not _valid_vector(vector, space.dimensions) for vector in vectors.values()):
        raise EmbeddingProviderError("Embedding batch shape is invalid")
    await connection.executemany(
        """INSERT INTO search_vector (area, chunk_id, owner_id, document_id, space_id, dimension, metric, embedding)
           SELECT area, id, owner_id, document_id, $3, $4, $5, $6::text::vector
           FROM knowledge_chunk WHERE owner_id = $1 AND id = $2
           ON CONFLICT (area, space_id, chunk_id) DO UPDATE SET embedding = EXCLUDED.embedding""",
        [
            (
                space.owner_id,
                chunk_id,
                space.id,
                space.dimensions,
                space.metric,
                json.dumps(vector),
            )
            for chunk_id, vector in vectors.items()
        ],
    )


def _infrastructure_aad(field: str, owner_id: UUID, entity_id: UUID) -> bytes:
    return knowledge_aad(
        field, owner_id, entity_id, "infrastructure", "owner_shared", None
    )


def _conflict_aad(owner_id: UUID, conflict_id: UUID) -> bytes:
    return knowledge_aad(
        "knowledge_conflict_link.note", owner_id, conflict_id, "link", "owner", None
    )


async def _get_tombstone(
    connection: asyncpg.Connection,
    owner_id: UUID,
    entity_type: KnowledgeEntity,
    entity_id: UUID,
) -> KnowledgeTombstone:
    row = await connection.fetchrow(
        """SELECT entity_type, entity_id, deleted_at, scope_kind AS scope, version, propagation_state
           FROM deletion_tombstone WHERE entity_type = $1 AND entity_id = $2""",
        entity_type,
        entity_id,
    )
    return KnowledgeTombstone.model_validate({**dict(row), "owner_id": owner_id})


async def _record_deletion(
    connection: asyncpg.Connection,
    owner_id: UUID,
    entity_type: KnowledgeEntity,
    entity_id: UUID,
    scope: MemoryScope,
    character_id: UUID | None,
    version: int,
    deleted_at: datetime,
) -> KnowledgeTombstone:
    await connection.execute(
        """INSERT INTO deletion_tombstone (entity_type, entity_id, deleted_at, scope_kind, version)
           VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (entity_type, entity_id) DO UPDATE
           SET deleted_at = EXCLUDED.deleted_at, scope_kind = EXCLUDED.scope_kind,
               version = EXCLUDED.version, propagation_state = 'pending'""",
        entity_type,
        entity_id,
        deleted_at,
        scope,
        version,
    )
    await connection.execute(
        """INSERT INTO outbox (event_id, owner_id, topic, entity_type, entity_id, payload, created_at)
           VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7)""",
        uuid4(),
        owner_id,
        "target.deleted" if entity_type == "target" else "knowledge.deleted",
        entity_type,
        entity_id,
        json.dumps(
            {
                "version": version,
                "scope_kind": scope,
                "character_id": str(character_id) if character_id else None,
            }
        ),
        deleted_at,
    )
    return KnowledgeTombstone(
        entity_type=entity_type,
        entity_id=entity_id,
        owner_id=owner_id,
        deleted_at=deleted_at,
        scope=scope,
        version=version,
    )
