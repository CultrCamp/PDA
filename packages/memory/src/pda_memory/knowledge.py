"""Encrypted knowledge records and scope-aware indexing."""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal, Protocol, Self, get_args
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from pda_logging.timing import MonotonicTimer
from pda_memory.model import (
    ConflictResolutionState,
    DependencyKind,
    EmbeddingSpacePendingChunks,
    EmbeddingSpaceState,
    EmbeddingSpaceSwitchError,
    FactKind,
    KnowledgeAccessDenied,
    KnowledgeConflict,
    KnowledgeConflictKind,
    KnowledgeMissing,
    KnowledgeUnavailable,
    KnowledgeValidationError,
    MemoryArea,
    MemoryScope,
    MemoryStatus,
    SourceKind,
    TargetKind,
    TemporaryConversationForbidden,
    _Model,
)
from pda_memory.observability import (
    emit_index_updated,
    emit_reindex_finished,
    emit_state_updated,
)
from pda_memory.tokenizer import KoreanAwareTokenizer, TokenizedDocument, TokenizedQuery
from pda_providers.embedding import (
    EmbeddingDimensionMismatchError,
    EmbeddingMetric,
    EmbeddingProvider,
    EmbeddingProviderError,
    EmbeddingRequest,
)


class CipherProtocol(Protocol):
    def encrypt(self, text: str, binding: bytes) -> tuple[bytes, int]: ...
    def decrypt(self, content: bytes, version: int, binding: bytes) -> str: ...


def knowledge_aad(
    table: str,
    owner_id: UUID,
    entity_id: UUID,
    area: str,
    scope_kind: str,
    character_id: UUID | None,
) -> bytes:
    return json.dumps(
        [
            "pda.knowledge.v1",
            table,
            str(owner_id),
            str(entity_id),
            area,
            scope_kind,
            str(character_id) if character_id is not None else None,
        ],
        separators=(",", ":"),
    ).encode()


def _now() -> datetime:
    return datetime.now(UTC)


class TargetInput(_Model):
    kind: TargetKind
    name: str = Field(min_length=1)
    description: str = ""


class TargetRecord(TargetInput):
    id: UUID
    owner_id: UUID
    created_at: AwareDatetime


class TargetDependencyInput(_Model):
    from_target_id: UUID
    to_target_id: UUID
    kind: DependencyKind = "depends_on"

    @model_validator(mode="after")
    def distinct_targets(self) -> Self:
        if self.from_target_id == self.to_target_id:
            raise ValueError("A target cannot depend on itself")
        return self


class TargetDependency(TargetDependencyInput):
    id: UUID
    owner_id: UUID
    created_at: AwareDatetime


class EmbeddingSpace(_Model):
    id: UUID
    owner_id: UUID
    provider_id: str
    model: str
    dimensions: int = Field(gt=0)
    metric: EmbeddingMetric = "cosine"
    space_version: int = Field(default=1, ge=1)
    index_version: int = Field(default=1, ge=1)
    state: EmbeddingSpaceState = "building"
    indexed_chunks: int = Field(default=0, ge=0)
    total_chunks: int = Field(default=0, ge=0)
    last_error: str | None = None
    created_at: AwareDatetime
    activated_at: AwareDatetime | None = None
    updated_at: AwareDatetime


class KnowledgeConflictLink(_Model):
    id: UUID = Field(default_factory=uuid4)
    owner_id: UUID
    from_document_id: UUID
    to_document_id: UUID
    kind: KnowledgeConflictKind
    resolution_state: ConflictResolutionState = "open"
    note: str = ""
    created_at: AwareDatetime = Field(default_factory=_now)


class _DocumentMetadata(_Model):
    area: MemoryArea = "knowledge"
    scope_kind: MemoryScope = "owner_shared"
    character_id: UUID | None = None
    target_ids: tuple[UUID, ...] = ()
    origin_ref: tuple[UUID, ...] = ()
    source_kind: SourceKind = "document"
    source_time: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None
    fact_kind: FactKind = "explicit"
    confidence: float = Field(default=0.8, ge=0, le=1)
    pinned: bool = False
    status: MemoryStatus = "active"


class KnowledgeDocumentInput(_DocumentMetadata):
    title: str = Field(min_length=1)
    body: str = Field(min_length=1)
    citation: str = ""


class KnowledgeDocumentUpdate(_Model):
    expected_version: int | None = Field(default=None, ge=1)
    title: str | None = Field(default=None, min_length=1)
    body: str | None = Field(default=None, min_length=1)
    citation: str | None = None
    target_ids: tuple[UUID, ...] | None = None
    origin_ref: tuple[UUID, ...] | None = None
    source_kind: SourceKind | None = None
    source_time: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None
    fact_kind: FactKind | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    pinned: bool | None = None
    status: MemoryStatus | None = None


class KnowledgeDocumentSummary(_DocumentMetadata):
    id: UUID
    owner_id: UUID
    content_hash: str
    version: int = Field(ge=1)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    deleted_at: AwareDatetime | None = None


class KnowledgeDocument(KnowledgeDocumentSummary):
    title: str
    body: str
    citation: str


class StoredKnowledgeDocument(KnowledgeDocumentSummary):
    title_ciphertext: bytes
    body_ciphertext: bytes
    citation_ciphertext: bytes
    key_version: int


class _ChunkMetadata(_Model):
    id: UUID
    document_id: UUID
    ordinal: int = Field(ge=0)
    chunk_hash: str
    token_estimate: int = Field(ge=1)
    index_version: int = Field(ge=1)


class KnowledgeChunk(_ChunkMetadata):
    text: str


class StoredKnowledgeChunk(_ChunkMetadata):
    chunk_ciphertext: bytes
    key_version: int


type KnowledgeEntity = Literal["knowledge_document", "knowledge_chunk", "target"]


class KnowledgeTombstone(_Model):
    entity_type: KnowledgeEntity
    entity_id: UUID
    owner_id: UUID
    deleted_at: AwareDatetime
    scope: MemoryScope
    version: int
    propagation_state: Literal["pending", "propagated"] = "pending"


class KnowledgeDeletionEvent(_Model):
    event_id: UUID = Field(default_factory=uuid4)
    owner_id: UUID
    topic: Literal["knowledge.deleted"] = "knowledge.deleted"
    entity_type: KnowledgeEntity
    entity_id: UUID
    version: int
    scope_kind: MemoryScope
    character_id: UUID | None = None
    created_at: AwareDatetime


class IndexLagStatus(_Model):
    space_id: UUID | None
    indexed_chunks: int
    total_chunks: int
    pending_chunks: int


type ScopeMode = Literal["active_context", "shared_only", "character_only"]
type Vector = tuple[float, ...]
type _IndexRows = tuple[
    tuple[StoredKnowledgeChunk, TokenizedDocument, Vector | None], ...
]
type _ScopedChunk = tuple[StoredKnowledgeDocument, StoredKnowledgeChunk]


@dataclass(frozen=True)
class ScopedSearchGrant:
    """Server-authorized scope; document IDs narrow access, never grant it.

    None permits all documents within the remaining gates; an empty set permits none.
    """

    owner_id: UUID
    allowed_areas: frozenset[MemoryArea]
    scope_mode: ScopeMode
    active_character_id: UUID | None
    as_of: datetime
    allowed_document_ids: frozenset[UUID] | None = None

    def __post_init__(self) -> None:
        if self.scope_mode not in ("active_context", "shared_only", "character_only"):
            raise KnowledgeAccessDenied("Invalid search scope")
        if self.as_of.utcoffset() is None:
            raise KnowledgeValidationError("Search requires a timezone-aware timestamp")
        areas = frozenset(self.allowed_areas)
        if not areas.issubset(get_args(MemoryArea)):
            raise KnowledgeAccessDenied("Invalid knowledge area")
        if self.active_character_id is None and self.scope_mode == "character_only":
            raise KnowledgeAccessDenied("Character search requires an active character")
        if self.active_character_id is None or self.scope_mode == "shared_only":
            areas = areas.difference(("self",))
        object.__setattr__(self, "allowed_areas", areas)
        if self.allowed_document_ids is not None:
            object.__setattr__(
                self, "allowed_document_ids", frozenset(self.allowed_document_ids)
            )

    @classmethod
    def for_context(
        cls,
        owner_id: UUID,
        active_character_id: UUID | None = None,
        areas: Iterable[MemoryArea] | None = None,
        scope_mode: ScopeMode = "active_context",
        as_of: datetime | None = None,
        allowed_document_ids: Iterable[UUID] | None = None,
    ) -> Self:
        allowed = frozenset(get_args(MemoryArea) if areas is None else areas)
        return cls(
            owner_id,
            allowed,
            scope_mode,
            active_character_id,
            as_of or _now(),
            None if allowed_document_ids is None else frozenset(allowed_document_ids),
        )


@dataclass(frozen=True, kw_only=True)
class _Candidate:
    chunk_id: UUID
    document_id: UUID
    area: MemoryArea
    scope_kind: MemoryScope
    character_id: UUID | None
    chunk_hash: str
    token_estimate: int
    updated_at: datetime
    expires_at: datetime | None
    confidence: float
    pinned: bool


@dataclass(frozen=True)
class FtsCandidate(_Candidate):
    fts_score: float
    fts_rank: int
    lexemes: tuple[str, ...]


@dataclass(frozen=True)
class VectorCandidate(_Candidate):
    space_id: UUID
    distance: float
    vector_rank: int


def _active(doc: KnowledgeDocumentSummary, as_of: datetime) -> bool:
    return (
        doc.status == "active"
        and doc.deleted_at is None
        and (doc.expires_at is None or doc.expires_at > as_of)
    )


def _visible(
    doc: KnowledgeDocumentSummary,
    grant: ScopedSearchGrant,
    *,
    include_expired: bool = False,
) -> bool:
    if doc.owner_id != grant.owner_id or doc.area not in grant.allowed_areas:
        return False
    if (
        grant.allowed_document_ids is not None
        and doc.id not in grant.allowed_document_ids
    ):
        return False
    if doc.scope_kind == "owner_shared":
        permitted = doc.character_id is None and grant.scope_mode != "character_only"
    else:
        permitted = (
            grant.scope_mode != "shared_only"
            and grant.active_character_id is not None
            and doc.character_id == grant.active_character_id
        )
    return (
        permitted
        and doc.status == "active"
        and doc.deleted_at is None
        and (include_expired or doc.expires_at is None or doc.expires_at > grant.as_of)
    )


class KnowledgeStore(Protocol):
    async def get_document(
        self, owner_id: UUID, document_id: UUID
    ) -> StoredKnowledgeDocument: ...
    async def get_scoped_chunk(
        self, grant: ScopedSearchGrant, chunk_id: UUID
    ) -> _ScopedChunk | None: ...
    async def get_scoped_terms(
        self, grant: ScopedSearchGrant, chunk_id: UUID
    ) -> TokenizedDocument | None: ...
    async def list_chunks(
        self, owner_id: UUID, document_id: UUID
    ) -> tuple[StoredKnowledgeChunk, ...]: ...
    async def list_active_chunks(
        self, owner_id: UUID, as_of: datetime
    ) -> tuple[_ScopedChunk, ...]: ...
    async def save_document(
        self,
        document: StoredKnowledgeDocument,
        expected_version: int | None,
        active_space_id: UUID | None,
        index: _IndexRows | None,
    ) -> None: ...
    async def delete_document(
        self,
        owner_id: UUID,
        document_id: UUID,
        expected_version: int | None = None,
    ) -> KnowledgeTombstone: ...
    async def search_fts(
        self,
        grant: ScopedSearchGrant,
        tokenized_query: TokenizedQuery,
        limit: int,
    ) -> tuple[FtsCandidate, ...]: ...
    async def search_vectors(
        self,
        grant: ScopedSearchGrant,
        space_id: UUID,
        query_vector: Vector,
        dimensions: int,
        limit: int,
    ) -> tuple[VectorCandidate, ...]: ...
    async def get_vector(
        self, area: MemoryArea, space_id: UUID, chunk_id: UUID
    ) -> Vector | None: ...
    async def upsert_vectors(
        self, owner_id: UUID, space_id: UUID, vectors: dict[UUID, Vector]
    ) -> None: ...
    async def get_active_space(self, owner_id: UUID) -> EmbeddingSpace | None: ...
    async def get_active_chunk(
        self, owner_id: UUID, chunk_id: UUID, as_of: datetime
    ) -> _ScopedChunk | None: ...
    async def list_documents(
        self, grant: ScopedSearchGrant, *, include_expired: bool = False
    ) -> tuple[StoredKnowledgeDocument, ...]: ...
    async def create_embedding_space(self, space: EmbeddingSpace) -> EmbeddingSpace: ...
    async def update_embedding_space(self, space: EmbeddingSpace) -> EmbeddingSpace: ...
    async def switch_active_space_atomic(
        self,
        owner_id: UUID,
        space_id: UUID,
        as_of: datetime,
    ) -> EmbeddingSpace: ...
    async def get_index_lag(
        self, grant: ScopedSearchGrant, space_id: UUID | None
    ) -> IndexLagStatus: ...
    async def upsert_conflict_link(
        self, link: KnowledgeConflictLink
    ) -> KnowledgeConflictLink: ...
    async def list_conflicts_for_documents(
        self,
        grant: ScopedSearchGrant,
        document_ids: Iterable[UUID],
    ) -> tuple[KnowledgeConflictLink, ...]: ...
    async def create_target(
        self, owner_id: UUID, data: TargetInput
    ) -> TargetRecord: ...
    async def list_targets(self, owner_id: UUID) -> tuple[TargetRecord, ...]: ...
    async def delete_target(
        self, owner_id: UUID, target_id: UUID
    ) -> KnowledgeTombstone: ...
    async def create_target_dependency(
        self, owner_id: UUID, data: TargetDependencyInput
    ) -> TargetDependency: ...
    async def list_dependencies_for_targets(
        self,
        owner_id: UUID,
        target_ids: Iterable[UUID],
    ) -> tuple[TargetDependency, ...]: ...
    async def get_targets_for_documents(
        self,
        grant: ScopedSearchGrant,
        document_ids: Iterable[UUID],
    ) -> dict[UUID, tuple[TargetRecord, ...]]: ...


def _valid_vector(vector: Vector, dimensions: int) -> bool:
    return len(vector) == dimensions and all(math.isfinite(value) for value in vector)


def _distance(metric: EmbeddingMetric, left: Vector, right: Vector) -> float:
    if metric == "l2":
        return math.dist(left, right)
    if metric == "ip":
        return -sum(a * b for a, b in zip(left, right, strict=True))
    left_norm, right_norm = math.hypot(*left), math.hypot(*right)
    if not left_norm or not right_norm:
        return 1.0
    return 1.0 - sum(
        (a / left_norm) * (b / right_norm) for a, b in zip(left, right, strict=True)
    )


def _candidate(doc: StoredKnowledgeDocument, chunk: StoredKnowledgeChunk) -> _Candidate:
    return _Candidate(
        chunk_id=chunk.id,
        document_id=doc.id,
        area=doc.area,
        scope_kind=doc.scope_kind,
        character_id=doc.character_id,
        chunk_hash=chunk.chunk_hash,
        token_estimate=chunk.token_estimate,
        updated_at=doc.updated_at,
        expires_at=doc.expires_at,
        confidence=doc.confidence,
        pinned=doc.pinned,
    )


class InMemoryKnowledgeStore:
    """Commit mutations synchronously within a single server event loop."""

    def __init__(self) -> None:
        self.documents: dict[UUID, StoredKnowledgeDocument] = {}
        self.chunks: dict[UUID, StoredKnowledgeChunk] = {}
        self.fts_index: dict[MemoryArea, dict[UUID, TokenizedDocument]] = {}
        self.search_vector: dict[tuple[MemoryArea, UUID], dict[UUID, Vector]] = {}
        self.embedding_spaces: dict[UUID, EmbeddingSpace] = {}
        self.targets: dict[UUID, TargetRecord] = {}
        self.dependencies: dict[UUID, TargetDependency] = {}
        self.conflicts: dict[UUID, KnowledgeConflictLink] = {}
        self.tombstones: dict[UUID, KnowledgeTombstone] = {}
        self.outbox: list[KnowledgeDeletionEvent] = []
        self._tokenizer = KoreanAwareTokenizer()

    async def get_document(
        self, owner_id: UUID, document_id: UUID
    ) -> StoredKnowledgeDocument:
        document = self.documents.get(document_id)
        if document is None or document.owner_id != owner_id:
            raise KnowledgeMissing("Knowledge document not found")
        return document

    async def get_scoped_terms(
        self, grant: ScopedSearchGrant, chunk_id: UUID
    ) -> TokenizedDocument | None:
        scoped = await self.get_scoped_chunk(grant, chunk_id)
        if scoped is None:
            return None
        return self.fts_index.get(scoped[0].area, {}).get(chunk_id)

    async def get_scoped_chunk(
        self, grant: ScopedSearchGrant, chunk_id: UUID
    ) -> _ScopedChunk | None:
        chunk = self.chunks.get(chunk_id)
        if chunk is None:
            return None
        document = self.documents[chunk.document_id]
        return (document, chunk) if _visible(document, grant) else None

    async def list_chunks(
        self, owner_id: UUID, document_id: UUID
    ) -> tuple[StoredKnowledgeChunk, ...]:
        await self.get_document(owner_id, document_id)
        return tuple(
            sorted(
                (
                    chunk
                    for chunk in self.chunks.values()
                    if chunk.document_id == document_id
                ),
                key=lambda chunk: chunk.ordinal,
            )
        )

    async def list_active_chunks(
        self, owner_id: UUID, as_of: datetime
    ) -> tuple[_ScopedChunk, ...]:
        return tuple(
            (doc, chunk)
            for chunk in self.chunks.values()
            if (doc := self.documents[chunk.document_id]).owner_id == owner_id
            and _active(doc, as_of)
        )

    async def _remove_chunks(
        self, document: StoredKnowledgeDocument, keep: set[UUID]
    ) -> None:
        for chunk in await self.list_chunks(document.owner_id, document.id):
            if chunk.id in keep:
                continue
            del self.chunks[chunk.id]
            self.fts_index.get(document.area, {}).pop(chunk.id, None)
            for (area, _), vectors in self.search_vector.items():
                if area == document.area:
                    vectors.pop(chunk.id, None)

    async def save_document(
        self,
        document: StoredKnowledgeDocument,
        expected_version: int | None,
        active_space_id: UUID | None,
        index: _IndexRows | None,
    ) -> None:
        old = self.documents.get(document.id)
        if old is not None and (
            old.owner_id != document.owner_id
            or old.version != expected_version
            or old.deleted_at is not None
        ):
            raise KnowledgeConflict("Document changed while indexing")
        if old is None and (
            expected_version is not None or document.id in self.tombstones
        ):
            raise KnowledgeConflict("Document is no longer available")
        space = await self.get_active_space(document.owner_id)
        if index is not None and (space.id if space else None) != active_space_id:
            raise KnowledgeConflict("Active embedding space changed while indexing")
        _validate_document(
            document,
            {target.id for target in await self.list_targets(document.owner_id)},
        )
        if old is not None and index is not None:
            await self._remove_chunks(old, {chunk.id for chunk, _, _ in index})
        self.documents[document.id] = document
        for chunk, fts, vector in index or ():
            self.chunks[chunk.id] = chunk
            self.fts_index.setdefault(document.area, {})[chunk.id] = fts
            if space is not None and vector is not None:
                self.search_vector.setdefault((document.area, space.id), {})[
                    chunk.id
                ] = vector

    def _record_deletion(
        self,
        owner_id: UUID,
        entity_id: UUID,
        entity_type: KnowledgeEntity,
        scope: MemoryScope,
        character_id: UUID | None,
        version: int,
        now: datetime,
    ) -> KnowledgeTombstone:
        tombstone = KnowledgeTombstone(
            entity_type=entity_type,
            entity_id=entity_id,
            owner_id=owner_id,
            deleted_at=now,
            scope=scope,
            version=version,
        )
        self.tombstones[entity_id] = tombstone
        self.outbox.append(
            KnowledgeDeletionEvent(
                owner_id=owner_id,
                entity_type=entity_type,
                entity_id=entity_id,
                version=version,
                scope_kind=scope,
                character_id=character_id,
                created_at=now,
            )
        )
        return tombstone

    async def delete_document(
        self,
        owner_id: UUID,
        document_id: UUID,
        expected_version: int | None = None,
    ) -> KnowledgeTombstone:
        existing = self.tombstones.get(document_id)
        if (
            existing is not None
            and existing.owner_id == owner_id
            and existing.entity_type == "knowledge_document"
        ):
            if (
                expected_version is not None
                and expected_version != existing.version - 1
            ):
                raise KnowledgeConflict("Document version changed")
            return existing
        doc = await self.get_document(owner_id, document_id)
        if expected_version is not None and doc.version != expected_version:
            raise KnowledgeConflict("Document version changed")
        now = _now()
        for chunk in await self.list_chunks(owner_id, document_id):
            self._record_deletion(
                owner_id,
                chunk.id,
                "knowledge_chunk",
                doc.scope_kind,
                doc.character_id,
                doc.version + 1,
                now,
            )
        await self._remove_chunks(doc, set())
        del self.documents[document_id]
        for link_id, link in tuple(self.conflicts.items()):
            if document_id in (link.from_document_id, link.to_document_id):
                del self.conflicts[link_id]
        return self._record_deletion(
            owner_id,
            document_id,
            "knowledge_document",
            doc.scope_kind,
            doc.character_id,
            doc.version + 1,
            now,
        )

    async def search_fts(
        self,
        grant: ScopedSearchGrant,
        tokenized_query: TokenizedQuery,
        limit: int,
    ) -> tuple[FtsCandidate, ...]:
        scored = []
        for area in grant.allowed_areas:
            for chunk_id, terms in self.fts_index.get(area, {}).items():
                scoped = await self.get_scoped_chunk(grant, chunk_id)
                if scoped is None:
                    continue
                doc, chunk = scoped
                score = self._tokenizer.score_in_memory(tokenized_query, terms)
                if score > 0:
                    scored.append((score, doc, chunk, terms))
        scored.sort(
            key=lambda item: (-item[0], item[1].id, item[2].ordinal, item[2].id)
        )
        return tuple(
            FtsCandidate(
                fts_score=score,
                fts_rank=rank,
                lexemes=tuple(
                    dict.fromkeys(
                        (*terms.title_lexemes, *terms.tag_lexemes, *terms.body_lexemes)
                    )
                ),
                **vars(_candidate(doc, chunk)),
            )
            for rank, (score, doc, chunk, terms) in enumerate(
                scored[: max(0, limit)], 1
            )
        )

    async def search_vectors(
        self,
        grant: ScopedSearchGrant,
        space_id: UUID,
        query_vector: Vector,
        dimensions: int,
        limit: int,
    ) -> tuple[VectorCandidate, ...]:
        space = await self.get_active_space(grant.owner_id)
        if space is None or space.id != space_id:
            return ()
        if dimensions != space.dimensions or not _valid_vector(
            query_vector, dimensions
        ):
            raise KnowledgeValidationError(
                "Query vector has invalid dimensions or values"
            )
        scored = []
        for area in grant.allowed_areas:
            for chunk_id, vector in self.search_vector.get(
                (area, space_id), {}
            ).items():
                scoped = await self.get_scoped_chunk(grant, chunk_id)
                if scoped is None:
                    continue
                doc, chunk = scoped
                scored.append(
                    (_distance(space.metric, query_vector, vector), doc, chunk)
                )
        scored.sort(key=lambda item: (item[0], item[1].id, item[2].ordinal, item[2].id))
        return tuple(
            VectorCandidate(
                space_id=space_id,
                distance=distance,
                vector_rank=rank,
                **vars(_candidate(doc, chunk)),
            )
            for rank, (distance, doc, chunk) in enumerate(scored[: max(0, limit)], 1)
        )

    async def get_vector(
        self, area: MemoryArea, space_id: UUID, chunk_id: UUID
    ) -> Vector | None:
        return self.search_vector.get((area, space_id), {}).get(chunk_id)

    async def upsert_vectors(
        self, owner_id: UUID, space_id: UUID, vectors: dict[UUID, Vector]
    ) -> None:
        space = self.embedding_spaces.get(space_id)
        if space is None or space.owner_id != owner_id or space.state != "building":
            raise EmbeddingSpaceSwitchError("Embedding space is not building")
        if not all(
            _valid_vector(vector, space.dimensions) for vector in vectors.values()
        ):
            raise EmbeddingProviderError("Embedding batch shape is invalid")
        for chunk_id, vector in vectors.items():
            chunk = self.chunks.get(chunk_id)
            if (
                chunk is not None
                and (doc := self.documents[chunk.document_id]).owner_id == owner_id
            ):
                self.search_vector.setdefault((doc.area, space_id), {})[chunk_id] = (
                    vector
                )

    async def list_documents(
        self, grant: ScopedSearchGrant, *, include_expired: bool = False
    ) -> tuple[StoredKnowledgeDocument, ...]:
        return tuple(
            doc
            for doc in self.documents.values()
            if _visible(doc, grant, include_expired=include_expired)
        )

    async def get_active_chunk(
        self, owner_id: UUID, chunk_id: UUID, as_of: datetime
    ) -> _ScopedChunk | None:
        chunk = self.chunks.get(chunk_id)
        if chunk is None:
            return None
        doc = self.documents[chunk.document_id]
        return (
            (doc, chunk) if doc.owner_id == owner_id and _active(doc, as_of) else None
        )

    async def get_active_space(self, owner_id: UUID) -> EmbeddingSpace | None:
        return next(
            (
                space
                for space in self.embedding_spaces.values()
                if space.owner_id == owner_id and space.state == "active"
            ),
            None,
        )

    async def create_embedding_space(self, space: EmbeddingSpace) -> EmbeddingSpace:
        owned = [
            item
            for item in self.embedding_spaces.values()
            if item.owner_id == space.owner_id
        ]
        if (
            space.state != "building"
            or space.id in self.embedding_spaces
            or any(item.state == "building" for item in owned)
        ):
            raise KnowledgeConflict(
                "An embedding build is already in progress or invalid"
            )
        version = max((item.space_version for item in owned), default=0) + 1
        space = space.model_copy(
            update={"space_version": version, "index_version": version}
        )
        self.embedding_spaces[space.id] = space
        return space

    async def update_embedding_space(self, space: EmbeddingSpace) -> EmbeddingSpace:
        current = self.embedding_spaces.get(space.id)
        if (
            current is None
            or current.owner_id != space.owner_id
            or current.state != "building"
            or space.state not in ("building", "failed")
        ):
            raise EmbeddingSpaceSwitchError("Embedding space transition is invalid")
        updated = current.model_copy(
            update=space.model_dump(
                include={
                    "state",
                    "indexed_chunks",
                    "total_chunks",
                    "last_error",
                    "updated_at",
                }
            )
        )
        self.embedding_spaces[space.id] = updated
        if updated.state == "failed":
            for key in tuple(self.search_vector):
                if key[1] == space.id:
                    del self.search_vector[key]
        return updated

    async def switch_active_space_atomic(
        self,
        owner_id: UUID,
        space_id: UUID,
        as_of: datetime,
    ) -> EmbeddingSpace:
        space = self.embedding_spaces.get(space_id)
        if space is None or space.owner_id != owner_id or space.state != "building":
            raise EmbeddingSpaceSwitchError(
                "Embedding space is not eligible for activation"
            )
        active = await self.list_active_chunks(owner_id, as_of)
        if any(
            chunk.id not in self.search_vector.get((doc.area, space_id), {})
            for doc, chunk in active
        ):
            raise EmbeddingSpacePendingChunks("Embedding space has pending chunks")
        previous = await self.get_active_space(owner_id)
        if previous is not None:
            self.embedding_spaces[previous.id] = previous.model_copy(
                update={"state": "retired", "updated_at": as_of}
            )
        new = space.model_copy(
            update={
                "state": "active",
                "activated_at": as_of,
                "updated_at": as_of,
                "indexed_chunks": len(active),
                "total_chunks": len(active),
            }
        )
        self.embedding_spaces[new.id] = new
        return new

    async def get_index_lag(
        self, grant: ScopedSearchGrant, space_id: UUID | None
    ) -> IndexLagStatus:
        chunks = [
            (doc, chunk)
            for doc, chunk in await self.list_active_chunks(grant.owner_id, grant.as_of)
            if _visible(doc, grant)
        ]
        indexed = (
            sum(
                chunk.id in self.search_vector.get((doc.area, space_id), {})
                for doc, chunk in chunks
            )
            if space_id is not None
            else 0
        )
        return IndexLagStatus(
            space_id=space_id,
            indexed_chunks=indexed,
            total_chunks=len(chunks),
            pending_chunks=len(chunks) - indexed,
        )

    async def upsert_conflict_link(
        self, link: KnowledgeConflictLink
    ) -> KnowledgeConflictLink:
        if link.from_document_id == link.to_document_id:
            raise KnowledgeValidationError("A conflict requires distinct documents")
        await self.get_document(link.owner_id, link.from_document_id)
        await self.get_document(link.owner_id, link.to_document_id)
        previous = self.conflicts.get(link.id)
        if previous is not None and previous.owner_id != link.owner_id:
            raise KnowledgeMissing("Knowledge conflict not found")
        self.conflicts[link.id] = link
        return link

    async def list_conflicts_for_documents(
        self,
        grant: ScopedSearchGrant,
        document_ids: Iterable[UUID],
    ) -> tuple[KnowledgeConflictLink, ...]:
        requested = set(document_ids)
        return tuple(
            sorted(
                (
                    link
                    for link in self.conflicts.values()
                    if link.owner_id == grant.owner_id
                    and requested.intersection(
                        (link.from_document_id, link.to_document_id)
                    )
                    and _visible(self.documents[link.from_document_id], grant)
                    and _visible(self.documents[link.to_document_id], grant)
                ),
                key=lambda link: (link.created_at, link.id),
            )
        )

    async def create_target(self, owner_id: UUID, data: TargetInput) -> TargetRecord:
        target = TargetRecord(
            id=uuid4(), owner_id=owner_id, created_at=_now(), **data.model_dump()
        )
        self.targets[target.id] = target
        return target

    async def list_targets(self, owner_id: UUID) -> tuple[TargetRecord, ...]:
        return tuple(
            target for target in self.targets.values() if target.owner_id == owner_id
        )

    async def delete_target(
        self, owner_id: UUID, target_id: UUID
    ) -> KnowledgeTombstone:
        previous = self.tombstones.get(target_id)
        if (
            previous is not None
            and previous.owner_id == owner_id
            and previous.entity_type == "target"
        ):
            return previous
        if target_id not in {target.id for target in await self.list_targets(owner_id)}:
            raise KnowledgeMissing("Infrastructure target not found")
        del self.targets[target_id]
        for dependency in await self.list_dependencies_for_targets(
            owner_id, (target_id,)
        ):
            del self.dependencies[dependency.id]
        now = _now()
        for doc in tuple(self.documents.values()):
            if doc.owner_id == owner_id and target_id in doc.target_ids:
                self.documents[doc.id] = doc.model_copy(
                    update={
                        "target_ids": tuple(
                            item for item in doc.target_ids if item != target_id
                        ),
                        "version": doc.version + 1,
                        "updated_at": now,
                    }
                )
        return self._record_deletion(
            owner_id, target_id, "target", "owner_shared", None, 1, now
        )

    async def create_target_dependency(
        self, owner_id: UUID, data: TargetDependencyInput
    ) -> TargetDependency:
        targets = {target.id for target in await self.list_targets(owner_id)}
        if data.from_target_id == data.to_target_id:
            raise KnowledgeValidationError("A target cannot depend on itself")
        if not {data.from_target_id, data.to_target_id}.issubset(targets):
            raise KnowledgeMissing("Infrastructure target not found")
        for existing in await self.list_dependencies_for_targets(
            owner_id, (data.from_target_id,)
        ):
            if (
                existing.from_target_id == data.from_target_id
                and existing.to_target_id == data.to_target_id
                and existing.kind == data.kind
            ):
                return existing
        dependency = TargetDependency(
            id=uuid4(),
            owner_id=owner_id,
            created_at=_now(),
            **data.model_dump(),
        )
        self.dependencies[dependency.id] = dependency
        return dependency

    async def list_dependencies_for_targets(
        self,
        owner_id: UUID,
        target_ids: Iterable[UUID],
    ) -> tuple[TargetDependency, ...]:
        requested = set(target_ids)
        return tuple(
            item
            for item in self.dependencies.values()
            if item.owner_id == owner_id
            and requested.intersection((item.from_target_id, item.to_target_id))
        )

    async def get_targets_for_documents(
        self,
        grant: ScopedSearchGrant,
        document_ids: Iterable[UUID],
    ) -> dict[UUID, tuple[TargetRecord, ...]]:
        owned = {
            target.id: target for target in await self.list_targets(grant.owner_id)
        }
        return {
            doc.id: tuple(
                owned[target_id] for target_id in doc.target_ids if target_id in owned
            )
            for doc_id in document_ids
            if (doc := self.documents.get(doc_id)) is not None
            and doc.area == "infrastructure"
            and _visible(doc, grant)
        }


def _validate_document(document: _DocumentMetadata, targets: set[UUID]) -> None:
    shared = document.scope_kind == "owner_shared"
    if shared != (document.character_id is None):
        raise KnowledgeValidationError("Knowledge scope and character do not match")
    if (document.area == "self" and shared) or (
        document.area == "infrastructure" and not shared
    ):
        raise KnowledgeValidationError("Knowledge area does not permit this scope")
    if document.target_ids and document.area != "infrastructure":
        raise KnowledgeValidationError("Targets require the infrastructure area")
    if not set(document.target_ids).issubset(targets):
        raise KnowledgeValidationError(
            "Knowledge target is outside the owner's inventory"
        )
    if document.status == "deleted":
        raise KnowledgeValidationError("Use document deletion to remove knowledge")


def _field_aad(doc: KnowledgeDocumentSummary, field: str, entity_id: UUID) -> bytes:
    return knowledge_aad(
        field, doc.owner_id, entity_id, doc.area, doc.scope_kind, doc.character_id
    )


def _open_field(
    cipher: CipherProtocol, doc: StoredKnowledgeDocument, field: str
) -> str:
    content = getattr(doc, f"{field}_ciphertext")
    return cipher.decrypt(
        content, doc.key_version, _field_aad(doc, f"knowledge_document.{field}", doc.id)
    )


def _open_document(
    cipher: CipherProtocol, doc: StoredKnowledgeDocument
) -> KnowledgeDocument:
    return KnowledgeDocument(
        **doc.model_dump(
            exclude={
                "title_ciphertext",
                "body_ciphertext",
                "citation_ciphertext",
                "key_version",
            }
        ),
        title=_open_field(cipher, doc, "title"),
        body=_open_field(cipher, doc, "body"),
        citation=_open_field(cipher, doc, "citation"),
    )


def _open_chunk(
    cipher: CipherProtocol, doc: KnowledgeDocumentSummary, chunk: StoredKnowledgeChunk
) -> str:
    return cipher.decrypt(
        chunk.chunk_ciphertext,
        chunk.key_version,
        _field_aad(doc, "knowledge_chunk", chunk.id),
    )


def _chunk_text(body: str, max_chars: int = 600, overlap: int = 80) -> Iterable[str]:
    for paragraph in re.split(r"\n[ \t]*\n", body):
        remaining = paragraph.strip()
        while len(remaining) > max_chars:
            window = remaining[:max_chars]
            boundaries = list(re.finditer(r"[.!?。！？]\s+", window))
            end = max_chars
            if boundaries and boundaries[-1].end() > max_chars // 2:
                end = boundaries[-1].end()
            yield remaining[:end].strip()
            remaining = remaining[end - overlap :].strip()
        if remaining:
            yield remaining


async def _embed(
    provider: EmbeddingProvider,
    space: EmbeddingSpace,
    texts: tuple[str, ...],
) -> tuple[Vector, ...]:
    capabilities = provider.capabilities()
    if (
        capabilities.provider_id != space.provider_id
        or capabilities.model != space.model
    ):
        raise EmbeddingProviderError("Embedding provider does not match the space")
    if capabilities.max_batch_size < 1:
        raise EmbeddingProviderError("Embedding provider has an invalid batch size")
    vectors: list[Vector] = []
    for offset in range(0, len(texts), capabilities.max_batch_size):
        batch = texts[offset : offset + capabilities.max_batch_size]
        result = await provider.embed(
            EmbeddingRequest(batch, space.model, space.dimensions)
        )
        if result.dimensions != space.dimensions or any(
            len(vector) != space.dimensions for vector in result.vectors
        ):
            raise EmbeddingDimensionMismatchError(
                "Embedding batch dimensions do not match"
            )
        if (
            result.model != space.model
            or len(result.vectors) != len(batch)
            or not all(
                _valid_vector(vector, space.dimensions) for vector in result.vectors
            )
        ):
            raise EmbeddingProviderError("Embedding batch shape is invalid")
        vectors.extend(result.vectors)
    return tuple(vectors)


def _reindex_failure_reason(error: BaseException) -> str:
    if isinstance(error, EmbeddingDimensionMismatchError):
        return "dimension_mismatch"
    if isinstance(error, EmbeddingProviderError):
        return "embedding_provider_error"
    if isinstance(error, EmbeddingSpacePendingChunks):
        return "pending_chunks"
    if isinstance(error, EmbeddingSpaceSwitchError):
        return "space_switch_error"
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    return "index_build_failed"


class KnowledgeIndexingService:
    def __init__(
        self,
        store: KnowledgeStore,
        cipher: CipherProtocol,
        embedding_provider: EmbeddingProvider | None = None,
        tokenizer: KoreanAwareTokenizer | None = None,
        *,
        clock: Callable[[], datetime] = _now,
        resolve_provider: Callable[
            [EmbeddingSpace], Awaitable[EmbeddingProvider | None]
        ]
        | None = None,
    ) -> None:
        self.store = store
        self.cipher = cipher
        self.embedding_provider = embedding_provider
        self.resolve_provider = resolve_provider
        self._switched_providers: dict[UUID, tuple[UUID, EmbeddingProvider]] = {}
        self.tokenizer = tokenizer or KoreanAwareTokenizer()
        self.clock = clock

    def provider_for_space(self, space: EmbeddingSpace) -> EmbeddingProvider | None:
        binding = self._switched_providers.get(space.owner_id)
        if binding is not None and binding[0] == space.id:
            return binding[1]
        return self.embedding_provider

    async def create_document(
        self,
        owner_id: UUID,
        data: KnowledgeDocumentInput,
        *,
        temporary: bool = False,
    ) -> KnowledgeDocument:
        if temporary:
            raise TemporaryConversationForbidden("Temporary knowledge cannot be saved")
        return await self._save(owner_id, data, None)

    async def get_document(
        self, owner_id: UUID, document_id: UUID
    ) -> KnowledgeDocument:
        return _open_document(
            self.cipher, await self.store.get_document(owner_id, document_id)
        )

    async def update_document(
        self,
        owner_id: UUID,
        document_id: UUID,
        data: KnowledgeDocumentUpdate,
        *,
        temporary: bool = False,
    ) -> KnowledgeDocument:
        if temporary:
            raise TemporaryConversationForbidden("Temporary knowledge cannot be saved")
        old = await self.get_document(owner_id, document_id)
        if data.expected_version is not None and data.expected_version != old.version:
            raise KnowledgeConflict("Document version changed")
        payload = old.model_dump(include=set(KnowledgeDocumentInput.model_fields))
        updates = data.model_dump(exclude_unset=True, exclude={"expected_version"})
        payload.update(
            {
                key: value
                for key, value in updates.items()
                if value is not None or key in {"expires_at", "source_time"}
            }
        )
        return await self._save(
            owner_id, KnowledgeDocumentInput.model_validate(payload), old
        )

    async def _save(
        self,
        owner_id: UUID,
        data: KnowledgeDocumentInput,
        old: KnowledgeDocument | None,
    ) -> KnowledgeDocument:
        _validate_document(
            data, {target.id for target in await self.store.list_targets(owner_id)}
        )
        if not data.body.strip() or not data.title.strip():
            raise KnowledgeValidationError("Knowledge title and body must contain text")
        now = self.clock()
        content_hash = sha256(
            json.dumps(
                (data.title, data.body),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        doc = KnowledgeDocument(
            **data.model_dump(),
            id=old.id if old else uuid4(),
            owner_id=owner_id,
            content_hash=content_hash,
            version=old.version + 1 if old else 1,
            created_at=old.created_at if old else now,
            updated_at=now,
        )
        encrypted = {
            field: self.cipher.encrypt(
                getattr(doc, field),
                _field_aad(doc, f"knowledge_document.{field}", doc.id),
            )
            for field in ("title", "body", "citation")
        }
        if len({version for _, version in encrypted.values()}) != 1:
            raise KnowledgeUnavailable(
                "Encryption key changed during document encryption"
            )
        stored = StoredKnowledgeDocument(
            **doc.model_dump(exclude={"title", "body", "citation"}),
            title_ciphertext=encrypted["title"][0],
            body_ciphertext=encrypted["body"][0],
            citation_ciphertext=encrypted["citation"][0],
            key_version=encrypted["title"][1],
        )
        space = await self.store.get_active_space(owner_id)
        index = None
        if (
            old is None
            or old.content_hash != content_hash
            or (
                _active(doc, now)
                and (
                    not _active(old, now)
                    or (
                        old.expires_at is not None
                        and (doc.expires_at is None or doc.expires_at > old.expires_at)
                    )
                )
            )
        ):
            index = await self._build_index(doc, space, old is not None)
        await self.store.save_document(
            stored, old.version if old else None, space.id if space else None, index
        )
        return doc

    async def _build_index(
        self,
        doc: KnowledgeDocument,
        space: EmbeddingSpace | None,
        existing: bool,
    ) -> _IndexRows:
        previous = (
            await self.store.list_chunks(doc.owner_id, doc.id) if existing else ()
        )
        reusable: dict[str, list[StoredKnowledgeChunk]] = {}
        vectors: dict[str, Vector] = {}
        for chunk in previous:
            reusable.setdefault(chunk.chunk_hash, []).append(chunk)
            if (
                space
                and (
                    vector := await self.store.get_vector(doc.area, space.id, chunk.id)
                )
                is not None
            ):
                vectors[chunk.chunk_hash] = vector

        rows = []
        missing: dict[str, str] = {}
        for ordinal, text in enumerate(_chunk_text(doc.body)):
            chunk_hash = sha256(text.encode()).hexdigest()
            matches = reusable.get(chunk_hash)
            if matches:
                chunk = matches.pop().model_copy(update={"ordinal": ordinal})
            else:
                chunk_id = uuid4()
                ciphertext, version = self.cipher.encrypt(
                    text, _field_aad(doc, "knowledge_chunk", chunk_id)
                )
                chunk = StoredKnowledgeChunk(
                    id=chunk_id,
                    document_id=doc.id,
                    ordinal=ordinal,
                    chunk_hash=chunk_hash,
                    token_estimate=max(1, (len(text.encode()) + 3) // 4),
                    index_version=space.index_version if space else 1,
                    chunk_ciphertext=ciphertext,
                    key_version=version,
                )
            terms = self.tokenizer.tokenize_document(doc.title, text)
            rows.append(
                (
                    chunk,
                    TokenizedDocument(
                        "",
                        terms.title_lexemes,
                        terms.body_lexemes,
                        terms.tag_lexemes,
                        terms.weighted_fts_input,
                    ),
                )
            )
            if chunk_hash not in vectors:
                missing[chunk_hash] = text

        if space and missing and _active(doc, self.clock()):
            provider = (
                await self.resolve_provider(space)
                if self.resolve_provider is not None
                else self.provider_for_space(space)
            )
            if provider is not None:
                try:
                    embedded = await _embed(provider, space, tuple(missing.values()))
                except EmbeddingProviderError:
                    if self.resolve_provider is None:
                        raise
                else:
                    vectors.update(zip(missing, embedded, strict=True))
        return tuple(
            (chunk, terms, vectors.get(chunk.chunk_hash)) for chunk, terms in rows
        )

    async def reindex_and_switch_space(
        self,
        owner_id: UUID,
        provider_id: str,
        model: str,
        dimensions: int,
        embedding_provider: EmbeddingProvider,
        metric: EmbeddingMetric = "cosine",
        *,
        raise_dimension_mismatch: bool = False,
    ) -> EmbeddingSpace:
        timer = MonotonicTimer()
        now = self.clock()
        chunks = list(await self.store.list_active_chunks(owner_id, now))
        space = await self.store.create_embedding_space(
            EmbeddingSpace(
                id=uuid4(),
                owner_id=owner_id,
                provider_id=provider_id,
                model=model,
                dimensions=dimensions,
                metric=metric,
                total_chunks=len(chunks),
                created_at=now,
                updated_at=now,
            )
        )
        emit_state_updated(
            stage="create_space",
            item_count=len(chunks),
            outcome="ok",
            reason="space_created",
            duration_ms=timer.elapsed_ms(),
            index_version=space.index_version,
        )
        try:
            batch_size = embedding_provider.capabilities().max_batch_size
            if batch_size < 1:
                raise EmbeddingProviderError(
                    "Embedding provider has an invalid batch size"
                )
            total = len(chunks)
            indexed = 0
            catch_up_passes = 0
            while True:
                if catch_up_passes:
                    current = await self.store.list_active_chunks(
                        owner_id, self.clock()
                    )
                    chunks = [
                        (doc, chunk)
                        for doc, chunk in current
                        if await self.store.get_vector(doc.area, space.id, chunk.id)
                        is None
                    ]
                    total = len(current)
                    indexed = total - len(chunks)
                for offset in range(0, len(chunks), batch_size):
                    as_of = self.clock()
                    batch = []
                    for _, chunk in chunks[offset : offset + batch_size]:
                        row = await self.store.get_active_chunk(
                            owner_id, chunk.id, as_of
                        )
                        if row is not None:
                            batch.append(row)
                    if not batch:
                        continue
                    vectors = await _embed(
                        embedding_provider,
                        space,
                        tuple(
                            _open_chunk(self.cipher, doc, chunk) for doc, chunk in batch
                        ),
                    )
                    await self.store.upsert_vectors(
                        owner_id,
                        space.id,
                        {
                            chunk.id: vector
                            for (_, chunk), vector in zip(batch, vectors, strict=True)
                        },
                    )
                    indexed += len(batch)
                    space = await self.store.update_embedding_space(
                        space.model_copy(
                            update={
                                "indexed_chunks": indexed,
                                "total_chunks": total,
                                "updated_at": self.clock(),
                            }
                        )
                    )
                try:
                    active = await self.store.switch_active_space_atomic(
                        owner_id, space.id, self.clock()
                    )
                except EmbeddingSpacePendingChunks:
                    if catch_up_passes == 2:
                        raise
                    catch_up_passes += 1
                    emit_index_updated(
                        stage="catch_up",
                        item_count=space.indexed_chunks,
                        outcome="ok",
                        reason="pending_chunks",
                        duration_ms=timer.elapsed_ms(),
                        index_version=space.index_version,
                        catch_up_passes=catch_up_passes,
                    )
                    continue
                self._switched_providers[owner_id] = (active.id, embedding_provider)
                emit_index_updated(
                    stage="switch",
                    item_count=active.indexed_chunks,
                    outcome="ok",
                    reason="space_switched",
                    duration_ms=timer.elapsed_ms(),
                    index_version=active.index_version,
                )
                emit_reindex_finished(
                    stage="reindex",
                    item_count=active.indexed_chunks,
                    outcome="ok",
                    reason="reindexed",
                    duration_ms=timer.stop(),
                    index_version=active.index_version,
                )
                return active
        except (Exception, asyncio.CancelledError) as error:
            failed = await self.store.update_embedding_space(
                space.model_copy(
                    update={
                        "state": "failed",
                        "last_error": "Embedding index build failed",
                        "updated_at": self.clock(),
                    }
                )
            )
            failure_reason = _reindex_failure_reason(error)
            emit_state_updated(
                stage="mark_failed",
                item_count=failed.indexed_chunks,
                outcome="failed",
                reason=failure_reason,
                duration_ms=timer.elapsed_ms(),
                index_version=failed.index_version,
            )
            emit_reindex_finished(
                stage="reindex",
                item_count=failed.indexed_chunks,
                outcome="failed",
                reason=failure_reason,
                duration_ms=timer.stop(),
                index_version=failed.index_version,
            )
            if raise_dimension_mismatch and isinstance(
                error, EmbeddingDimensionMismatchError
            ):
                raise
            if isinstance(error, (EmbeddingProviderError, EmbeddingSpaceSwitchError)):
                return failed
            raise

    async def delete_document(
        self,
        owner_id: UUID,
        document_id: UUID,
        expected_version: int | None = None,
    ) -> KnowledgeTombstone:
        return await self.store.delete_document(owner_id, document_id, expected_version)
