"""PostgreSQL repository for encrypted knowledge and derived search indexes."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Float,
    String,
    Text,
    and_,
    any_,
    bindparam,
    case,
    cast,
    delete,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import (
    ARRAY,
    insert,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import UserDefinedType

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
from pda_persistence.db import (
    affected_rows,
    is_unique_violation,
    session_scope,
)
from pda_persistence.postgres import emit_deletion_propagation
from pda_persistence.schema import (
    deletion_tombstone,
    embedding_space,
    knowledge_chunk,
    knowledge_conflict_link,
    knowledge_document,
    knowledge_document_target,
    knowledge_fts_index,
    outbox,
    owner,
    search_vector,
    target,
    target_dependency,
)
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


class _PgInternalChar(UserDefinedType):
    """PostgreSQL internal single-byte ``"char"`` used by ts_filter weights."""

    cache_ok = True

    def get_col_spec(self, **_kwargs: object) -> str:
        return '"char"'


def _ts_filter_weight(weight: str):
    return cast(
        literal([weight], type_=ARRAY(Text)),
        ARRAY(_PgInternalChar()),
    )


def _resource_predicate(document_id, grant: ScopedSearchGrant):
    if grant.allowed_document_ids is None:
        return literal(True)
    return document_id.in_(sorted(grant.allowed_document_ids))


def _scope_predicate(table, grant: ScopedSearchGrant):
    """Owner/area/scope/active predicate matching the previous _SCOPE string."""
    return and_(
        _resource_predicate(
            table.c.id if "id" in table.c else table.c.document_id, grant
        ),
        table.c.owner_id == grant.owner_id,
        table.c.area
        == any_(
            bindparam(
                "allowed_areas", value=sorted(grant.allowed_areas), type_=ARRAY(Text)
            )
        ),
        or_(
            and_(
                table.c.scope_kind == "owner_shared",
                table.c.character_id.is_(None),
                bindparam("scope_mode", value=grant.scope_mode) != "character_only",
            ),
            and_(
                table.c.scope_kind == "character",
                table.c.character_id
                == cast(
                    bindparam("character_id", value=grant.active_character_id),
                    PG_UUID(as_uuid=True),
                ),
                bindparam("scope_mode", value=grant.scope_mode) != "shared_only",
            ),
        ),
        table.c.status == "active",
        table.c.deleted_at.is_(None),
        or_(
            table.c.expires_at.is_(None),
            table.c.expires_at > bindparam("as_of", value=grant.as_of),
        ),
    )


def _target_ids_expr(alias=None):
    doc = alias if alias is not None else knowledge_document
    return func.array(
        select(knowledge_document_target.c.target_id)
        .where(
            knowledge_document_target.c.document_id == doc.c.id,
            knowledge_document_target.c.owner_id == doc.c.owner_id,
        )
        .order_by(knowledge_document_target.c.target_id)
        .scalar_subquery()
    ).label("target_ids")


def _document(row) -> StoredKnowledgeDocument:
    return StoredKnowledgeDocument.model_validate(
        {key: row[key] for key in StoredKnowledgeDocument.model_fields}
    )


def _chunk_pair(row) -> _ScopedChunk:
    metadata = row["chunk_metadata"]
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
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


def _document_columns(alias=None):
    table = alias if alias is not None else knowledge_document
    return [table.c[name] for name in _DOCUMENT_COLUMNS]


def _chunk_metadata_expr(alias=None):
    c = alias if alias is not None else knowledge_chunk.c
    return func.jsonb_build_object(
        "id",
        c.id,
        "document_id",
        c.document_id,
        "ordinal",
        c.ordinal,
        "chunk_hash",
        c.chunk_hash,
        "token_estimate",
        c.token_estimate,
        "index_version",
        c.index_version,
        "key_version",
        c.key_version,
    ).label("chunk_metadata")


class PostgresKnowledgeStore:
    """Use the application PostgreSQL session factory for knowledge operations."""

    def __init__(self, session_factory, cipher: CipherProtocol) -> None:
        self._sessions = session_factory
        self._cipher = cipher

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        async with session_scope(self._sessions) as session:
            yield session

    async def _scoped_search_rows(
        self,
        session: AsyncSession,
        statement,
        params: dict[str, object],
    ):
        result = await session.execute(statement, params)
        return result.mappings().all()

    async def search_fts(
        self,
        grant: ScopedSearchGrant,
        tokenized_query: TokenizedQuery,
        limit: int,
    ) -> tuple[FtsCandidate, ...]:
        async with self._connection() as session:
            if (
                limit <= 0
                or not grant.allowed_areas
                or not tokenized_query.tsquery_expr
            ):
                return ()
            from pda_persistence.schema import metadata as _metadata

            view = _metadata.tables["v_active_fts_candidates"]
            tsquery = func.to_tsquery("simple", tokenized_query.tsquery_expr)
            scoped = (
                select(
                    view.c.chunk_id,
                    view.c.document_id,
                    view.c.area,
                    view.c.scope_kind,
                    view.c.character_id,
                    view.c.chunk_hash,
                    view.c.token_estimate,
                    view.c.updated_at,
                    view.c.expires_at,
                    view.c.confidence,
                    view.c.pinned,
                    view.c.tsv,
                )
                .where(
                    _resource_predicate(view.c.document_id, grant),
                    view.c.owner_id == bindparam("owner_id", value=grant.owner_id),
                    view.c.area
                    == any_(
                        bindparam(
                            "allowed_areas",
                            value=sorted(grant.allowed_areas),
                            type_=ARRAY(Text),
                        )
                    ),
                    or_(
                        and_(
                            view.c.scope_kind == "owner_shared",
                            view.c.character_id.is_(None),
                            bindparam("scope_mode_shared", value=grant.scope_mode)
                            != "character_only",
                        ),
                        and_(
                            view.c.scope_kind == "character",
                            view.c.character_id
                            == cast(
                                bindparam(
                                    "character_id",
                                    value=grant.active_character_id,
                                ),
                                PG_UUID(as_uuid=True),
                            ),
                            bindparam("scope_mode_character", value=grant.scope_mode)
                            != "shared_only",
                        ),
                    ),
                    or_(
                        view.c.expires_at.is_(None),
                        view.c.expires_at > bindparam("as_of", value=grant.as_of),
                    ),
                )
                .cte("scoped")
                .prefix_with("MATERIALIZED")
            )
            fts_score = func.ts_rank_cd(scoped.c.tsv, tsquery).label("fts_score")
            statement = (
                select(
                    scoped.c.chunk_id,
                    scoped.c.document_id,
                    scoped.c.area,
                    scoped.c.scope_kind,
                    scoped.c.character_id,
                    scoped.c.chunk_hash,
                    scoped.c.token_estimate,
                    scoped.c.updated_at,
                    scoped.c.expires_at,
                    scoped.c.confidence,
                    scoped.c.pinned,
                    func.tsvector_to_array(scoped.c.tsv).label("lexemes"),
                    fts_score,
                )
                .where(scoped.c.tsv.op("@@")(tsquery))
                .order_by(
                    fts_score.desc(),
                    scoped.c.document_id,
                    scoped.c.chunk_id,
                )
                .limit(limit)
            )
            rows = (await session.execute(statement)).mappings().all()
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
        async with self._connection() as session:
            if limit <= 0 or not grant.allowed_areas:
                return ()
            if not _valid_vector(query_vector, dimensions) or dimensions <= 0:
                raise KnowledgeValidationError(
                    "Query vector has invalid dimensions or values"
                )
            from pda_persistence.schema import metadata as _metadata

            view = _metadata.tables["v_active_vector_candidates"]
            scoped = (
                select(
                    view.c.chunk_id,
                    view.c.document_id,
                    view.c.area,
                    view.c.scope_kind,
                    view.c.character_id,
                    view.c.chunk_hash,
                    view.c.token_estimate,
                    view.c.updated_at,
                    view.c.expires_at,
                    view.c.confidence,
                    view.c.pinned,
                    view.c.metric,
                    view.c.embedding,
                    view.c.space_id,
                )
                .where(
                    _resource_predicate(view.c.document_id, grant),
                    view.c.owner_id == bindparam("owner_id", value=grant.owner_id),
                    view.c.area
                    == any_(
                        bindparam(
                            "allowed_areas",
                            value=sorted(grant.allowed_areas),
                            type_=ARRAY(Text),
                        )
                    ),
                    or_(
                        and_(
                            view.c.scope_kind == "owner_shared",
                            view.c.character_id.is_(None),
                            bindparam("scope_mode_shared", value=grant.scope_mode)
                            != "character_only",
                        ),
                        and_(
                            view.c.scope_kind == "character",
                            view.c.character_id
                            == cast(
                                bindparam(
                                    "character_id",
                                    value=grant.active_character_id,
                                ),
                                PG_UUID(as_uuid=True),
                            ),
                            bindparam("scope_mode_character", value=grant.scope_mode)
                            != "shared_only",
                        ),
                    ),
                    or_(
                        view.c.expires_at.is_(None),
                        view.c.expires_at > bindparam("as_of", value=grant.as_of),
                    ),
                    view.c.space_id == bindparam("space_id", value=space_id),
                    view.c.dimension == bindparam("dimensions", value=dimensions),
                )
                .cte("scoped")
                .prefix_with("MATERIALIZED")
            )
            query_vec = cast(
                bindparam("query_vector", value=json.dumps(query_vector)),
                search_vector.c.embedding.type,
            )
            cosine = case(
                (
                    (func.vector_norm(scoped.c.embedding) == 0)
                    | (func.vector_norm(query_vec) == 0),
                    1.0,
                ),
                else_=scoped.c.embedding.op("<=>", return_type=Float)(query_vec),
            )
            l2 = scoped.c.embedding.op("<->", return_type=Float)(query_vec)
            ip = scoped.c.embedding.op("<#>", return_type=Float)(query_vec)
            distance = case(
                (scoped.c.metric == "cosine", cosine),
                (scoped.c.metric == "l2", l2),
                (scoped.c.metric == "ip", ip),
            ).label("distance")
            statement = (
                select(
                    scoped.c.chunk_id,
                    scoped.c.document_id,
                    scoped.c.area,
                    scoped.c.scope_kind,
                    scoped.c.character_id,
                    scoped.c.chunk_hash,
                    scoped.c.token_estimate,
                    scoped.c.updated_at,
                    scoped.c.expires_at,
                    scoped.c.confidence,
                    scoped.c.pinned,
                    scoped.c.space_id,
                    distance,
                )
                .order_by(
                    distance,
                    scoped.c.document_id,
                    scoped.c.chunk_id,
                )
                .limit(limit)
            )
            rows = (await session.execute(statement)).mappings().all()
            return tuple(
                VectorCandidate(**dict(row), vector_rank=rank)
                for rank, row in enumerate(rows, 1)
            )

    async def get_document(
        self,
        owner_id: UUID,
        document_id: UUID,
    ) -> StoredKnowledgeDocument:
        async with self._connection() as session:
            return await _get_document(session, owner_id, document_id)

    async def list_documents(
        self,
        grant: ScopedSearchGrant,
        *,
        include_expired: bool = False,
    ) -> tuple[StoredKnowledgeDocument, ...]:
        async with self._connection() as session:
            conditions = [_scope_predicate(knowledge_document, grant)]
            if include_expired:
                conditions = [
                    _resource_predicate(knowledge_document.c.id, grant),
                    knowledge_document.c.owner_id
                    == bindparam("owner_id", value=grant.owner_id),
                    knowledge_document.c.area
                    == any_(
                        bindparam(
                            "allowed_areas",
                            value=sorted(grant.allowed_areas),
                            type_=ARRAY(Text),
                        )
                    ),
                    or_(
                        and_(
                            knowledge_document.c.scope_kind == "owner_shared",
                            knowledge_document.c.character_id.is_(None),
                            bindparam("scope_mode_shared", value=grant.scope_mode)
                            != "character_only",
                        ),
                        and_(
                            knowledge_document.c.scope_kind == "character",
                            knowledge_document.c.character_id
                            == cast(
                                bindparam(
                                    "character_id",
                                    value=grant.active_character_id,
                                ),
                                PG_UUID(as_uuid=True),
                            ),
                            bindparam("scope_mode_character", value=grant.scope_mode)
                            != "shared_only",
                        ),
                    ),
                    knowledge_document.c.status == "active",
                    knowledge_document.c.deleted_at.is_(None),
                ]
            statement = (
                select(knowledge_document, _target_ids_expr())
                .where(*conditions)
                .order_by(knowledge_document.c.id)
            )
            rows = (await session.execute(statement)).mappings().all()
            return tuple(_document(row) for row in rows)

    async def list_chunks(
        self,
        owner_id: UUID,
        document_id: UUID,
    ) -> tuple[StoredKnowledgeChunk, ...]:
        async with self._connection() as session:
            await _get_document(session, owner_id, document_id)
            rows = (
                (
                    await session.execute(
                        select(
                            knowledge_chunk.c.id,
                            knowledge_chunk.c.document_id,
                            knowledge_chunk.c.ordinal,
                            knowledge_chunk.c.chunk_hash,
                            knowledge_chunk.c.token_estimate,
                            knowledge_chunk.c.index_version,
                            knowledge_chunk.c.chunk_ciphertext,
                            knowledge_chunk.c.key_version,
                        )
                        .where(
                            knowledge_chunk.c.owner_id == owner_id,
                            knowledge_chunk.c.document_id == document_id,
                        )
                        .order_by(knowledge_chunk.c.ordinal)
                    )
                )
                .mappings()
                .all()
            )
            return tuple(StoredKnowledgeChunk.model_validate(dict(row)) for row in rows)

    async def get_scoped_chunk(
        self,
        grant: ScopedSearchGrant,
        chunk_id: UUID,
    ) -> _ScopedChunk | None:
        async with self._connection() as session:
            scoped = (
                select(knowledge_document)
                .where(_scope_predicate(knowledge_document, grant))
                .cte("d")
            )
            target_ids = func.array(
                select(knowledge_document_target.c.target_id)
                .where(
                    knowledge_document_target.c.document_id == scoped.c.id,
                    knowledge_document_target.c.owner_id == scoped.c.owner_id,
                )
                .order_by(knowledge_document_target.c.target_id)
                .scalar_subquery()
            ).label("target_ids")
            statement = (
                select(
                    scoped,
                    target_ids,
                    _chunk_metadata_expr(),
                    knowledge_chunk.c.chunk_ciphertext.label("stored_chunk_ciphertext"),
                )
                .join(
                    knowledge_chunk,
                    knowledge_chunk.c.document_id == scoped.c.id,
                )
                .where(knowledge_chunk.c.id == chunk_id)
            )
            row = (await session.execute(statement)).mappings().first()
            return _chunk_pair(row) if row else None

    async def get_scoped_terms(
        self,
        grant: ScopedSearchGrant,
        chunk_id: UUID,
    ) -> TokenizedDocument | None:
        async with self._connection() as session:
            from pda_persistence.schema import metadata as _metadata

            view = _metadata.tables["v_active_fts_candidates"]
            statement = select(
                func.tsvector_to_array(
                    func.ts_filter(view.c.tsv, _ts_filter_weight("A"))
                ).label("title"),
                func.tsvector_to_array(
                    func.ts_filter(view.c.tsv, _ts_filter_weight("B"))
                ).label("tags"),
                func.tsvector_to_array(
                    func.ts_filter(view.c.tsv, _ts_filter_weight("C"))
                ).label("body"),
            ).where(
                _scope_predicate(view, grant),
                view.c.chunk_id == chunk_id,
            )
            row = (await session.execute(statement)).mappings().first()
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
        async with self._connection() as session:
            target_ids = func.array(
                select(knowledge_document_target.c.target_id)
                .where(
                    knowledge_document_target.c.document_id == knowledge_document.c.id,
                    knowledge_document_target.c.owner_id
                    == knowledge_document.c.owner_id,
                )
                .order_by(knowledge_document_target.c.target_id)
                .scalar_subquery()
            ).label("target_ids")
            statement = (
                select(
                    knowledge_document,
                    target_ids,
                    _chunk_metadata_expr(),
                    knowledge_chunk.c.chunk_ciphertext.label("stored_chunk_ciphertext"),
                )
                .join(
                    knowledge_chunk,
                    knowledge_chunk.c.document_id == knowledge_document.c.id,
                )
                .where(
                    knowledge_document.c.owner_id == owner_id,
                    knowledge_document.c.status == "active",
                    knowledge_document.c.deleted_at.is_(None),
                    or_(
                        knowledge_document.c.expires_at.is_(None),
                        knowledge_document.c.expires_at > as_of,
                    ),
                )
                .order_by(
                    knowledge_document.c.id,
                    knowledge_chunk.c.ordinal,
                )
            )
            rows = (await session.execute(statement)).mappings().all()
            return tuple(_chunk_pair(row) for row in rows)

    async def get_active_chunk(
        self,
        owner_id: UUID,
        chunk_id: UUID,
        as_of: datetime,
    ) -> _ScopedChunk | None:
        async with self._connection() as session:
            target_ids = func.array(
                select(knowledge_document_target.c.target_id)
                .where(
                    knowledge_document_target.c.document_id == knowledge_document.c.id,
                    knowledge_document_target.c.owner_id
                    == knowledge_document.c.owner_id,
                )
                .order_by(knowledge_document_target.c.target_id)
                .scalar_subquery()
            ).label("target_ids")
            statement = (
                select(
                    knowledge_document,
                    target_ids,
                    _chunk_metadata_expr(),
                    knowledge_chunk.c.chunk_ciphertext.label("stored_chunk_ciphertext"),
                )
                .join(
                    knowledge_chunk,
                    knowledge_chunk.c.document_id == knowledge_document.c.id,
                )
                .where(
                    knowledge_document.c.owner_id == owner_id,
                    knowledge_chunk.c.id == chunk_id,
                    knowledge_document.c.status == "active",
                    knowledge_document.c.deleted_at.is_(None),
                    or_(
                        knowledge_document.c.expires_at.is_(None),
                        knowledge_document.c.expires_at > as_of,
                    ),
                )
            )
            row = (await session.execute(statement)).mappings().first()
            return _chunk_pair(row) if row else None

    async def save_document(
        self,
        document: StoredKnowledgeDocument,
        expected_version: int | None,
        active_space_id: UUID | None,
        index: _IndexRows | None,
    ) -> None:
        async with self._connection() as session, session.begin():
            await _lock_owner(session, document.owner_id)
            old = (
                (
                    await session.execute(
                        select(
                            knowledge_document.c.owner_id,
                            knowledge_document.c.version,
                            knowledge_document.c.deleted_at,
                            knowledge_document.c.area,
                            knowledge_document.c.scope_kind,
                            knowledge_document.c.character_id,
                            knowledge_document.c.content_hash,
                        )
                        .where(knowledge_document.c.id == document.id)
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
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
            if document.target_ids:
                targets = (
                    (
                        await session.execute(
                            select(target.c.id).where(
                                target.c.owner_id == document.owner_id,
                                target.c.id.in_(list(document.target_ids)),
                                target.c.status == "active",
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            else:
                targets = []
            _validate_document(document, set(targets))
            space = await _active_space(session, document.owner_id)
            if index is not None and (space.id if space else None) != active_space_id:
                raise KnowledgeConflict("Active embedding space changed while indexing")

            values = document.model_dump()
            statement = insert(knowledge_document).values(
                **{column: values[column] for column in _DOCUMENT_COLUMNS}
            )
            excluded = statement.excluded
            update_set = {column: excluded[column] for column in _DOCUMENT_COLUMNS[2:]}
            statement = statement.on_conflict_do_update(
                index_elements=["id"],
                set_=update_set,
                where=and_(
                    knowledge_document.c.owner_id == excluded.owner_id,
                    knowledge_document.c.version == expected_version,
                    knowledge_document.c.deleted_at.is_(None),
                ),
            ).returning(knowledge_document.c.id)
            result = await session.execute(statement)
            if result.first() is None:
                raise KnowledgeConflict("Document changed while indexing")
            await session.execute(
                delete(knowledge_document_target).where(
                    knowledge_document_target.c.document_id == document.id,
                    knowledge_document_target.c.owner_id == document.owner_id,
                )
            )
            target_ids = set(document.target_ids)
            if target_ids:
                await session.execute(
                    knowledge_document_target.insert(),
                    [
                        {
                            "document_id": document.id,
                            "owner_id": document.owner_id,
                            "target_id": target_id,
                        }
                        for target_id in target_ids
                    ],
                )
            if index is not None:
                await _replace_index(session, document, space, index)

    async def get_active_space(
        self,
        owner_id: UUID,
    ) -> EmbeddingSpace | None:
        async with self._connection() as session:
            return await _active_space(session, owner_id)

    async def create_embedding_space(
        self,
        space: EmbeddingSpace,
    ) -> EmbeddingSpace:
        async with self._connection() as session, session.begin():
            if space.state != "building":
                raise KnowledgeConflict(
                    "An embedding space must start in the building state"
                )
            await _lock_owner(session, space.owner_id)
            versions = (
                select(
                    (
                        func.coalesce(func.max(embedding_space.c.space_version), 0) + 1
                    ).label("next_version")
                )
                .where(embedding_space.c.owner_id == space.owner_id)
                .cte("versions")
            )
            statement = (
                insert(embedding_space)
                .from_select(
                    [
                        "id",
                        "owner_id",
                        "provider_id",
                        "model",
                        "dimension",
                        "metric",
                        "space_version",
                        "index_version",
                        "state",
                        "indexed_chunks",
                        "total_chunks",
                        "created_at",
                        "updated_at",
                    ],
                    select(
                        literal(space.id, type_=PG_UUID(as_uuid=True)),
                        literal(space.owner_id, type_=PG_UUID(as_uuid=True)),
                        literal(space.provider_id),
                        literal(space.model),
                        literal(space.dimensions),
                        literal(space.metric),
                        versions.c.next_version,
                        versions.c.next_version,
                        literal("building"),
                        literal(space.indexed_chunks),
                        literal(space.total_chunks),
                        literal(space.created_at),
                        literal(space.updated_at),
                    ).select_from(versions),
                )
                .returning(embedding_space)
            )
            try:
                row = (await session.execute(statement)).mappings().first()
            except SQLAlchemyError as exc:
                if is_unique_violation(exc):
                    raise KnowledgeConflict(
                        "An embedding build is already in progress or invalid"
                    ) from exc
                raise
            return _space_from_row(row)

    async def update_embedding_space(
        self,
        space: EmbeddingSpace,
    ) -> EmbeddingSpace:
        async with self._connection() as session, session.begin():
            if space.state not in ("building", "failed"):
                raise EmbeddingSpaceSwitchError("Embedding space transition is invalid")
            await _lock_owner(session, space.owner_id)
            row = (
                (
                    await session.execute(
                        update(embedding_space)
                        .where(
                            embedding_space.c.owner_id == space.owner_id,
                            embedding_space.c.id == space.id,
                            embedding_space.c.state == "building",
                        )
                        .values(
                            state=space.state,
                            indexed_chunks=space.indexed_chunks,
                            total_chunks=space.total_chunks,
                            last_error=space.last_error,
                            updated_at=space.updated_at,
                        )
                        .returning(embedding_space)
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise EmbeddingSpaceSwitchError("Embedding space transition is invalid")
            if space.state == "failed":
                await session.execute(
                    delete(search_vector).where(
                        search_vector.c.owner_id == space.owner_id,
                        search_vector.c.space_id == space.id,
                    )
                )
            return _space_from_row(row)

    async def switch_active_space_atomic(
        self,
        owner_id: UUID,
        space_id: UUID,
        as_of: datetime,
    ) -> EmbeddingSpace:
        async with self._connection() as session, session.begin():
            await _lock_owner(session, owner_id)
            spaces = (
                (
                    await session.execute(
                        select(embedding_space.c.id, embedding_space.c.state)
                        .where(
                            embedding_space.c.owner_id == owner_id,
                            or_(
                                embedding_space.c.id == space_id,
                                embedding_space.c.state == "active",
                            ),
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .all()
            )
            if not any(
                row["id"] == space_id and row["state"] == "building" for row in spaces
            ):
                raise EmbeddingSpaceSwitchError(
                    "Embedding space is not eligible for activation"
                )
            counts = (
                (
                    await session.execute(
                        select(
                            func.count().label("total"),
                            func.count(search_vector.c.chunk_id).label("indexed"),
                        )
                        .select_from(knowledge_document)
                        .join(
                            knowledge_chunk,
                            knowledge_chunk.c.document_id == knowledge_document.c.id,
                        )
                        .outerjoin(
                            search_vector,
                            and_(
                                search_vector.c.area == knowledge_chunk.c.area,
                                search_vector.c.chunk_id == knowledge_chunk.c.id,
                                search_vector.c.space_id == space_id,
                            ),
                        )
                        .where(
                            knowledge_document.c.owner_id == owner_id,
                            knowledge_document.c.status == "active",
                            knowledge_document.c.deleted_at.is_(None),
                            or_(
                                knowledge_document.c.expires_at.is_(None),
                                knowledge_document.c.expires_at > as_of,
                            ),
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert counts is not None
            if counts["total"] != counts["indexed"]:
                raise EmbeddingSpacePendingChunks("Embedding space has pending chunks")
            await session.execute(
                update(embedding_space)
                .where(
                    embedding_space.c.owner_id == owner_id,
                    embedding_space.c.state == "active",
                )
                .values(state="retired", updated_at=as_of)
            )
            row = (
                (
                    await session.execute(
                        update(embedding_space)
                        .where(
                            embedding_space.c.owner_id == owner_id,
                            embedding_space.c.id == space_id,
                        )
                        .values(
                            state="active",
                            activated_at=as_of,
                            updated_at=as_of,
                            total_chunks=counts["total"],
                            indexed_chunks=counts["total"],
                        )
                        .returning(embedding_space)
                    )
                )
                .mappings()
                .first()
            )
            return _space_from_row(row)

    async def get_vector(
        self,
        area: MemoryArea,
        space_id: UUID,
        chunk_id: UUID,
    ) -> Vector | None:
        async with self._connection() as session:
            raw = await session.execute(
                select(cast(search_vector.c.embedding, Text)).where(
                    search_vector.c.area == area,
                    search_vector.c.space_id == space_id,
                    search_vector.c.chunk_id == chunk_id,
                )
            )
            vector = raw.scalar_one_or_none()
            return tuple(json.loads(str(vector))) if vector is not None else None

    async def upsert_vectors(
        self,
        owner_id: UUID,
        space_id: UUID,
        vectors: dict[UUID, Vector],
    ) -> None:
        async with self._connection() as session, session.begin():
            await _lock_owner(session, owner_id)
            row = (
                (
                    await session.execute(
                        select(embedding_space)
                        .where(
                            embedding_space.c.owner_id == owner_id,
                            embedding_space.c.id == space_id,
                            embedding_space.c.state == "building",
                        )
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise EmbeddingSpaceSwitchError("Embedding space is not building")
            space = _space_from_row(row)
            await _write_vectors(session, space, vectors)

    async def get_index_lag(
        self,
        grant: ScopedSearchGrant,
        space_id: UUID | None,
    ) -> IndexLagStatus:
        async with self._connection() as session:
            scoped = (
                select(knowledge_document)
                .where(_scope_predicate(knowledge_document, grant))
                .cte("d")
            )
            row = (
                (
                    await session.execute(
                        select(
                            func.count().label("total"),
                            func.count(search_vector.c.chunk_id).label("indexed"),
                        )
                        .select_from(scoped)
                        .join(
                            knowledge_chunk,
                            knowledge_chunk.c.document_id == scoped.c.id,
                        )
                        .outerjoin(
                            search_vector,
                            and_(
                                search_vector.c.area == knowledge_chunk.c.area,
                                search_vector.c.chunk_id == knowledge_chunk.c.id,
                                search_vector.c.space_id == space_id,
                            ),
                        )
                    )
                )
                .mappings()
                .first()
            )
            assert row is not None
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
        *,
        trace_id: UUID | None = None,
    ) -> KnowledgeTombstone:
        progress = _DeletionProgress()
        try:
            async with self._connection() as session, session.begin():
                progress.stage = "tombstone"
                await _lock_owner(session, owner_id)
                row = (
                    (
                        await session.execute(
                            select(
                                knowledge_document.c.version,
                                knowledge_document.c.scope_kind,
                                knowledge_document.c.character_id,
                                knowledge_document.c.deleted_at,
                            )
                            .where(
                                knowledge_document.c.owner_id == owner_id,
                                knowledge_document.c.id == document_id,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    raise KnowledgeMissing("Knowledge document not found")
                previous_version = row["version"] - (row["deleted_at"] is not None)
                if (
                    expected_version is not None
                    and previous_version != expected_version
                ):
                    raise KnowledgeConflict("Document version changed")
                if row["deleted_at"] is not None:
                    return await _get_tombstone(
                        session, owner_id, "knowledge_document", document_id
                    )
                deleted_at = await session.scalar(select(func.now()))
                assert deleted_at is not None
                version = row["version"] + 1
                progress.stage = "index_vector"
                chunks = (
                    (
                        await session.execute(
                            delete(knowledge_chunk)
                            .where(
                                knowledge_chunk.c.owner_id == owner_id,
                                knowledge_chunk.c.document_id == document_id,
                            )
                            .returning(knowledge_chunk.c.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                for chunk_id in chunks:
                    await _record_deletion(
                        session,
                        owner_id,
                        "knowledge_chunk",
                        chunk_id,
                        row["scope_kind"],
                        row["character_id"],
                        version,
                        deleted_at,
                        progress,
                        trace_id=trace_id,
                    )
                progress.stage = "tombstone"
                await session.execute(
                    delete(knowledge_conflict_link).where(
                        knowledge_conflict_link.c.owner_id == owner_id,
                        or_(
                            knowledge_conflict_link.c.from_document_id == document_id,
                            knowledge_conflict_link.c.to_document_id == document_id,
                        ),
                    )
                )
                await session.execute(
                    delete(knowledge_document_target).where(
                        knowledge_document_target.c.owner_id == owner_id,
                        knowledge_document_target.c.document_id == document_id,
                    )
                )
                await session.execute(
                    update(knowledge_document)
                    .where(
                        knowledge_document.c.owner_id == owner_id,
                        knowledge_document.c.id == document_id,
                    )
                    .values(
                        title_ciphertext=b"",
                        body_ciphertext=b"",
                        citation_ciphertext=b"",
                        content_hash="",
                        fts_indexed_hash=None,
                        origin_ref=[],
                        status="deleted",
                        deleted_at=func.now(),
                        updated_at=func.now(),
                        version=version,
                    )
                )
                tombstone = await _record_deletion(
                    session,
                    owner_id,
                    "knowledge_document",
                    document_id,
                    row["scope_kind"],
                    row["character_id"],
                    version,
                    deleted_at,
                    progress,
                    trace_id=trace_id,
                )
                progress.record("index_vector", len(chunks))
        except Exception:
            emit_deletion_propagation(stage=progress.stage, outcome="failed", count=0)
            raise
        for stage, count in progress.stages:
            emit_deletion_propagation(stage=stage, outcome="completed", count=count)
        emit_deletion_propagation(stage="cache", outcome="unsupported", count=0)
        return tombstone

    async def create_target(
        self,
        owner_id: UUID,
        data: TargetInput,
    ) -> TargetRecord:
        async with self._connection() as session, session.begin():
            target_id = uuid4()
            ciphertext, key_version = self._cipher.encrypt(
                data.description,
                _infrastructure_aad("target.notes", owner_id, target_id),
            )
            try:
                row = (
                    (
                        await session.execute(
                            target.insert()
                            .values(
                                id=target_id,
                                owner_id=owner_id,
                                slug=data.name,
                                kind=data.kind,
                                notes_ciphertext=ciphertext,
                                key_version=key_version,
                            )
                            .returning(target)
                        )
                    )
                    .mappings()
                    .first()
                )
            except SQLAlchemyError as exc:
                if is_unique_violation(exc):
                    raise KnowledgeConflict(
                        "An active target already has this name"
                    ) from exc
                raise
            return self._target(row)

    def _target(self, row) -> TargetRecord:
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
        async with self._connection() as session:
            rows = (
                (
                    await session.execute(
                        select(target)
                        .where(
                            target.c.owner_id == owner_id,
                            target.c.status == "active",
                        )
                        .order_by(target.c.created_at, target.c.id)
                    )
                )
                .mappings()
                .all()
            )
            return tuple(self._target(row) for row in rows)

    async def delete_target(
        self,
        owner_id: UUID,
        target_id: UUID,
        *,
        trace_id: UUID | None = None,
    ) -> KnowledgeTombstone:
        progress = _DeletionProgress()
        try:
            async with self._connection() as session, session.begin():
                progress.stage = "tombstone"
                await _lock_owner(session, owner_id)
                row = (
                    (
                        await session.execute(
                            select(target.c.version, target.c.deleted_at)
                            .where(
                                target.c.owner_id == owner_id,
                                target.c.id == target_id,
                            )
                            .with_for_update()
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    raise KnowledgeMissing("Infrastructure target not found")
                if row["deleted_at"] is not None:
                    return await _get_tombstone(
                        session, owner_id, "target", target_id
                    )
                deleted_at = await session.scalar(
                    update(target)
                    .where(
                        target.c.owner_id == owner_id,
                        target.c.id == target_id,
                    )
                    .values(
                        status="deleted",
                        deleted_at=func.now(),
                        notes_ciphertext=None,
                        key_version=None,
                        slug=cast(target.c.id, String),
                    )
                    .returning(target.c.deleted_at)
                )
                assert deleted_at is not None
                await session.execute(
                    delete(target_dependency).where(
                        target_dependency.c.owner_id == owner_id,
                        or_(
                            target_dependency.c.from_target_id == target_id,
                            target_dependency.c.to_target_id == target_id,
                        ),
                    )
                )
                removed = (
                    delete(knowledge_document_target)
                    .where(
                        knowledge_document_target.c.owner_id == owner_id,
                        knowledge_document_target.c.target_id == target_id,
                    )
                    .returning(knowledge_document_target.c.document_id)
                    .cte("removed")
                )
                await session.execute(
                    update(knowledge_document)
                    .where(
                        knowledge_document.c.owner_id == owner_id,
                        knowledge_document.c.id.in_(select(removed.c.document_id)),
                    )
                    .values(
                        version=knowledge_document.c.version + 1,
                        updated_at=func.now(),
                    )
                )
                tombstone = await _record_deletion(
                    session,
                    owner_id,
                    "target",
                    target_id,
                    "owner_shared",
                    None,
                    row["version"],
                    deleted_at,
                    progress,
                    trace_id=trace_id,
                )
        except Exception:
            emit_deletion_propagation(stage=progress.stage, outcome="failed", count=0)
            raise
        for stage, count in progress.stages:
            emit_deletion_propagation(stage=stage, outcome="completed", count=count)
        emit_deletion_propagation(stage="index_vector", outcome="unsupported", count=0)
        emit_deletion_propagation(stage="cache", outcome="unsupported", count=0)
        return tombstone

    async def create_target_dependency(
        self,
        owner_id: UUID,
        data: TargetDependencyInput,
    ) -> TargetDependency:
        async with self._connection() as session, session.begin():
            await _lock_owner(session, owner_id)
            active_count = (
                select(func.count())
                .select_from(target)
                .where(
                    target.c.owner_id == owner_id,
                    target.c.id.in_([data.from_target_id, data.to_target_id]),
                    target.c.status == "active",
                )
                .scalar_subquery()
            )
            guard = (
                select(
                    literal(uuid4(), type_=PG_UUID(as_uuid=True)),
                    literal(owner_id, type_=PG_UUID(as_uuid=True)),
                    literal(data.from_target_id, type_=PG_UUID(as_uuid=True)),
                    literal(data.to_target_id, type_=PG_UUID(as_uuid=True)),
                    literal(data.kind),
                )
                .where(active_count == 2)
                .cte("guard")
            )
            statement = (
                insert(target_dependency)
                .from_select(
                    [
                        "id",
                        "owner_id",
                        "from_target_id",
                        "to_target_id",
                        "dependency_kind",
                    ],
                    select(guard),
                )
                .on_conflict_do_update(
                    index_elements=[
                        "owner_id",
                        "from_target_id",
                        "to_target_id",
                        "dependency_kind",
                    ],
                    set_={"dependency_kind": target_dependency.c.dependency_kind},
                )
                .returning(
                    target_dependency.c.id,
                    target_dependency.c.owner_id,
                    target_dependency.c.from_target_id,
                    target_dependency.c.to_target_id,
                    target_dependency.c.dependency_kind.label("kind"),
                    target_dependency.c.created_at,
                )
            )
            row = (await session.execute(statement)).mappings().first()
            if row is None:
                raise KnowledgeMissing("Infrastructure target not found")
            return TargetDependency.model_validate(dict(row))

    async def list_dependencies_for_targets(
        self,
        owner_id: UUID,
        target_ids: Iterable[UUID],
    ) -> tuple[TargetDependency, ...]:
        async with self._connection() as session:
            ids = list(target_ids)
            rows = (
                (
                    await session.execute(
                        select(
                            target_dependency.c.id,
                            target_dependency.c.owner_id,
                            target_dependency.c.from_target_id,
                            target_dependency.c.to_target_id,
                            target_dependency.c.dependency_kind.label("kind"),
                            target_dependency.c.created_at,
                        )
                        .where(
                            target_dependency.c.owner_id == owner_id,
                            or_(
                                target_dependency.c.from_target_id.in_(ids),
                                target_dependency.c.to_target_id.in_(ids),
                            ),
                        )
                        .order_by(
                            target_dependency.c.created_at,
                            target_dependency.c.id,
                        )
                    )
                )
                .mappings()
                .all()
            )
            return tuple(TargetDependency.model_validate(dict(row)) for row in rows)

    async def get_targets_for_documents(
        self,
        grant: ScopedSearchGrant,
        document_ids: Iterable[UUID],
    ) -> dict[UUID, tuple[TargetRecord, ...]]:
        async with self._connection() as session:
            ids = list(document_ids)
            scoped = (
                select(knowledge_document.c.id)
                .where(
                    _scope_predicate(knowledge_document, grant),
                    knowledge_document.c.area == "infrastructure",
                    knowledge_document.c.id.in_(ids),
                )
                .cte("d")
            )
            rows = (
                (
                    await session.execute(
                        select(
                            scoped.c.id.label("document_id"),
                            target,
                        )
                        .select_from(scoped)
                        .outerjoin(
                            knowledge_document_target,
                            knowledge_document_target.c.document_id == scoped.c.id,
                        )
                        .outerjoin(
                            target,
                            and_(
                                target.c.id == knowledge_document_target.c.target_id,
                                target.c.owner_id
                                == knowledge_document_target.c.owner_id,
                                target.c.status == "active",
                            ),
                        )
                        .order_by(scoped.c.id, target.c.id)
                    )
                )
                .mappings()
                .all()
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
        async with self._connection() as session, session.begin():
            if link.from_document_id == link.to_document_id:
                raise KnowledgeValidationError("A conflict requires distinct documents")
            ciphertext, key_version = self._cipher.encrypt(
                link.note, _conflict_aad(link.owner_id, link.id)
            )
            await _lock_owner(session, link.owner_id)
            await _get_document(session, link.owner_id, link.from_document_id)
            await _get_document(session, link.owner_id, link.to_document_id)
            statement = insert(knowledge_conflict_link).values(
                id=link.id,
                owner_id=link.owner_id,
                from_document_id=link.from_document_id,
                to_document_id=link.to_document_id,
                kind=link.kind,
                resolution_state=link.resolution_state,
                note_ciphertext=ciphertext,
                key_version=key_version,
                created_at=link.created_at,
            )
            excluded = statement.excluded
            statement = statement.on_conflict_do_update(
                index_elements=["id"],
                set_={
                    "from_document_id": excluded.from_document_id,
                    "to_document_id": excluded.to_document_id,
                    "kind": excluded.kind,
                    "resolution_state": excluded.resolution_state,
                    "note_ciphertext": excluded.note_ciphertext,
                    "key_version": excluded.key_version,
                    "created_at": excluded.created_at,
                },
                where=knowledge_conflict_link.c.owner_id == excluded.owner_id,
            ).returning(knowledge_conflict_link.c.id)
            if (await session.execute(statement)).first() is None:
                raise KnowledgeMissing("Knowledge conflict not found")
            return link

    async def list_conflicts_for_documents(
        self,
        grant: ScopedSearchGrant,
        document_ids: Iterable[UUID],
    ) -> tuple[KnowledgeConflictLink, ...]:
        async with self._connection() as session:
            ids = list(document_ids)
            scoped = (
                select(knowledge_document.c.id)
                .where(_scope_predicate(knowledge_document, grant))
                .cte("scoped")
            )
            scoped_a = scoped.alias("a")
            scoped_b = scoped.alias("b")
            link = knowledge_conflict_link
            rows = (
                (
                    await session.execute(
                        select(
                            link.c.id,
                            link.c.owner_id,
                            link.c.from_document_id,
                            link.c.to_document_id,
                            link.c.kind,
                            link.c.resolution_state,
                            link.c.note_ciphertext,
                            link.c.key_version,
                            link.c.created_at,
                        )
                        .select_from(link)
                        .join(scoped_a, scoped_a.c.id == link.c.from_document_id)
                        .join(scoped_b, scoped_b.c.id == link.c.to_document_id)
                        .where(
                            link.c.owner_id
                            == bindparam("link_owner_id", value=grant.owner_id),
                            or_(
                                link.c.from_document_id.in_(ids),
                                link.c.to_document_id.in_(ids),
                            ),
                        )
                        .order_by(link.c.created_at, link.c.id)
                    )
                )
                .mappings()
                .all()
            )
            links = []
            for row in rows:
                values = dict(row)
                ciphertext = values.pop("note_ciphertext")
                key_version = values.pop("key_version")
                values["note"] = self._cipher.decrypt(
                    ciphertext,
                    key_version,
                    _conflict_aad(row["owner_id"], row["id"]),
                )
                links.append(KnowledgeConflictLink.model_validate(values))
            return tuple(links)


async def _lock_owner(session: AsyncSession, owner_id: UUID) -> None:
    # Serialize same-owner corpus mutations and activation coverage checks across processes.
    found = await session.scalar(
        select(owner.c.id).where(owner.c.id == owner_id).with_for_update()
    )
    if found is None:
        raise KnowledgeMissing("Knowledge owner not found")


async def _get_document(
    session: AsyncSession,
    owner_id: UUID,
    document_id: UUID,
) -> StoredKnowledgeDocument:
    row = (
        (
            await session.execute(
                select(knowledge_document, _target_ids_expr()).where(
                    knowledge_document.c.owner_id == owner_id,
                    knowledge_document.c.id == document_id,
                    knowledge_document.c.deleted_at.is_(None),
                )
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise KnowledgeMissing("Knowledge document not found")
    return _document(row)


def _space_from_row(row) -> EmbeddingSpace:
    data = dict(row)
    data["dimensions"] = data.pop("dimension")
    return EmbeddingSpace.model_validate(data)


async def _active_space(session: AsyncSession, owner_id: UUID) -> EmbeddingSpace | None:
    row = (
        (
            await session.execute(
                select(embedding_space).where(
                    embedding_space.c.owner_id == owner_id,
                    embedding_space.c.state == "active",
                )
            )
        )
        .mappings()
        .first()
    )
    return _space_from_row(row) if row else None


async def _replace_index(
    session: AsyncSession,
    document: StoredKnowledgeDocument,
    space: EmbeddingSpace | None,
    index: _IndexRows,
) -> None:
    keep_ids = [chunk.id for chunk, _, _ in index]
    delete_stmt = delete(knowledge_chunk).where(
        knowledge_chunk.c.owner_id == document.owner_id,
        knowledge_chunk.c.document_id == document.id,
    )
    if keep_ids:
        delete_stmt = delete_stmt.where(~knowledge_chunk.c.id.in_(keep_ids))
    await session.execute(delete_stmt)
    for chunk, terms, _ in index:
        if chunk.document_id != document.id:
            raise KnowledgeValidationError("Chunk does not belong to the document")
        statement = insert(knowledge_chunk).values(
            id=chunk.id,
            owner_id=document.owner_id,
            area=document.area,
            document_id=document.id,
            ordinal=chunk.ordinal,
            chunk_ciphertext=chunk.chunk_ciphertext,
            key_version=chunk.key_version,
            chunk_hash=chunk.chunk_hash,
            token_estimate=chunk.token_estimate,
            index_version=chunk.index_version,
        )
        statement = statement.on_conflict_do_update(
            index_elements=["id"],
            set_={"ordinal": statement.excluded.ordinal},
            where=and_(
                knowledge_chunk.c.document_id == statement.excluded.document_id,
                knowledge_chunk.c.chunk_hash == statement.excluded.chunk_hash,
            ),
        ).returning(knowledge_chunk.c.id)
        if (await session.execute(statement)).first() is None:
            raise KnowledgeConflict("Chunk identity changed while indexing")
        fts = insert(knowledge_fts_index).values(
            area=document.area,
            chunk_id=chunk.id,
            owner_id=document.owner_id,
            document_id=document.id,
            scope_kind=document.scope_kind,
            character_id=document.character_id,
            tsv=cast(
                bindparam("tsv", value=_tsvector(terms)),
                knowledge_fts_index.c.tsv.type,
            ),
        )
        fts = fts.on_conflict_do_update(
            index_elements=["area", "chunk_id"],
            set_={"tsv": fts.excluded.tsv},
        )
        await session.execute(fts)
    if space is not None:
        await _write_vectors(
            session,
            space,
            {chunk.id: vector for chunk, _, vector in index if vector is not None},
        )
    await session.execute(
        update(knowledge_document)
        .where(
            knowledge_document.c.owner_id == document.owner_id,
            knowledge_document.c.id == document.id,
        )
        .values(
            fts_indexed_hash=knowledge_document.c.content_hash,
            index_version=space.index_version if space else 1,
        )
    )


async def _write_vectors(
    session: AsyncSession,
    space: EmbeddingSpace,
    vectors: dict[UUID, Vector],
) -> None:
    if any(not _valid_vector(vector, space.dimensions) for vector in vectors.values()):
        raise EmbeddingProviderError("Embedding batch shape is invalid")
    for chunk_id, vector in vectors.items():
        statement = (
            insert(search_vector)
            .from_select(
                [
                    "area",
                    "chunk_id",
                    "owner_id",
                    "document_id",
                    "space_id",
                    "dimension",
                    "metric",
                    "embedding",
                ],
                select(
                    knowledge_chunk.c.area,
                    knowledge_chunk.c.id,
                    knowledge_chunk.c.owner_id,
                    knowledge_chunk.c.document_id,
                    literal(space.id, type_=PG_UUID(as_uuid=True)),
                    literal(space.dimensions),
                    literal(space.metric),
                    cast(
                        bindparam("vector", value=json.dumps(vector)),
                        search_vector.c.embedding.type,
                    ),
                ).where(
                    knowledge_chunk.c.owner_id == space.owner_id,
                    knowledge_chunk.c.id == chunk_id,
                ),
            )
            .on_conflict_do_update(
                index_elements=["area", "space_id", "chunk_id"],
                set_={"embedding": search_vector.c.embedding},
            )
        )
        await session.execute(statement)


def _infrastructure_aad(field: str, owner_id: UUID, entity_id: UUID) -> bytes:
    return knowledge_aad(
        field, owner_id, entity_id, "infrastructure", "owner_shared", None
    )


def _conflict_aad(owner_id: UUID, conflict_id: UUID) -> bytes:
    return knowledge_aad(
        "knowledge_conflict_link.note", owner_id, conflict_id, "link", "owner", None
    )


async def _get_tombstone(
    session: AsyncSession,
    owner_id: UUID,
    entity_type: KnowledgeEntity,
    entity_id: UUID,
) -> KnowledgeTombstone:
    row = (
        (
            await session.execute(
                select(
                    deletion_tombstone.c.entity_type,
                    deletion_tombstone.c.entity_id,
                    deletion_tombstone.c.deleted_at,
                    deletion_tombstone.c.scope_kind.label("scope"),
                    deletion_tombstone.c.version,
                    deletion_tombstone.c.propagation_state,
                ).where(
                    deletion_tombstone.c.entity_type == entity_type,
                    deletion_tombstone.c.entity_id == entity_id,
                )
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise KnowledgeMissing("Knowledge tombstone not found")
    return KnowledgeTombstone.model_validate({**dict(row), "owner_id": owner_id})


@dataclass(slots=True)
class _DeletionProgress:
    """Collect deletion propagation stages for emission after transaction commit."""

    stage: str = "tombstone"
    stages: list[tuple[str, int]] = field(default_factory=list)

    def record(self, stage: str, count: int) -> None:
        self.stages.append((stage, count))


async def _record_deletion(
    session: AsyncSession,
    owner_id: UUID,
    entity_type: KnowledgeEntity,
    entity_id: UUID,
    scope: MemoryScope,
    character_id: UUID | None,
    version: int,
    deleted_at: datetime,
    progress: _DeletionProgress,
    *,
    trace_id: UUID | None = None,
) -> KnowledgeTombstone:
    tombstone = insert(deletion_tombstone).values(
        entity_type=entity_type,
        entity_id=entity_id,
        deleted_at=deleted_at,
        scope_kind=scope,
        version=version,
    )
    tombstone = tombstone.on_conflict_do_update(
        index_elements=["entity_type", "entity_id"],
        set_={
            "deleted_at": tombstone.excluded.deleted_at,
            "scope_kind": tombstone.excluded.scope_kind,
            "version": tombstone.excluded.version,
            "propagation_state": "pending",
        },
    )
    progress.stage = "tombstone"
    tombstone_result = await session.execute(tombstone)
    progress.record("tombstone", affected_rows(tombstone_result))
    progress.stage = "outbox"
    outbox_result = await session.execute(
        outbox.insert().values(
            event_id=uuid4(),
            owner_id=owner_id,
            topic=(
                "target.deleted" if entity_type == "target" else "knowledge.deleted"
            ),
            entity_type=entity_type,
            entity_id=entity_id,
            payload={
                "version": version,
                "scope_kind": scope,
                "character_id": str(character_id) if character_id else None,
            },
            created_at=deleted_at,
            trace_id=trace_id or uuid4(),
        )
    )
    progress.record("outbox", affected_rows(outbox_result))
    return KnowledgeTombstone(
        entity_type=entity_type,
        entity_id=entity_id,
        owner_id=owner_id,
        deleted_at=deleted_at,
        scope=scope,
        version=version,
    )
