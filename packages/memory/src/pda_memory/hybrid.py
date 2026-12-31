"""Scope-first hybrid retrieval and provenance for knowledge chunks."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from pda_logging.timing import MonotonicTimer
from pda_memory.knowledge import (
    CipherProtocol,
    EmbeddingSpace,
    FtsCandidate,
    IndexLagStatus,
    KnowledgeStore,
    ScopedSearchGrant,
    TargetDependency,
    TargetRecord,
    VectorCandidate,
    _embed,
    _now,
    _open_chunk,
    _open_field,
)
from pda_memory.model import (
    ConflictResolutionState,
    KnowledgeAccessDenied,
    KnowledgeConflictKind,
    KnowledgeUnavailable,
    KnowledgeValidationError,
    MemoryArea,
    MemoryScope,
    SourceKind,
    _Model,
)
from pda_memory.observability import (
    emit_search_denied,
    emit_search_failed,
    emit_search_finished,
)
from pda_memory.tokenizer import KoreanAwareTokenizer, TokenizedQuery
from pda_providers.embedding import EmbeddingProvider, EmbeddingProviderError


@dataclass(frozen=True, slots=True)
class HybridSearchConfig:
    fts_candidate_k: int = 50
    vector_candidate_k: int = 50
    rrf_k: int = 60
    fts_weight: float = 1.0
    vector_weight: float = 1.0
    rerank_lexical_weight: float = 0.006
    rerank_confidence_weight: float = 0.003
    rerank_pinned_weight: float = 0.002
    rerank_freshness_weight: float = 0.0015
    rerank_conflict_penalty: float = 0.0025
    freshness_half_life_days: float = 90.0
    dedup_jaccard_threshold: float = 0.85
    max_chunks_per_document: int = 2
    default_max_results: int = 8
    default_token_budget: int = 2400
    allow_fts_degraded_fallback: bool = True

    def __post_init__(self) -> None:
        if (
            min(
                self.fts_candidate_k,
                self.vector_candidate_k,
                self.rrf_k,
                self.max_chunks_per_document,
                self.default_max_results,
                self.default_token_budget,
                self.freshness_half_life_days,
            )
            <= 0
        ):
            raise ValueError(
                "Hybrid search limits and freshness half-life must be positive"
            )
        if not 0 <= self.dedup_jaccard_threshold <= 1:
            raise ValueError("Jaccard threshold must be between zero and one")


class HybridSearchQuery(_Model):
    text: str = Field(min_length=1, max_length=4000)
    max_results: int | None = Field(default=None, ge=1)
    max_token_budget: int | None = Field(default=None, ge=1)


class ConflictSummary(_Model):
    id: UUID
    other_document_id: UUID
    kind: KnowledgeConflictKind
    resolution_state: ConflictResolutionState
    note: str


class TargetProvenance(_Model):
    target: TargetRecord
    depends_on: tuple[TargetDependency, ...] = ()
    depended_by: tuple[TargetDependency, ...] = ()


class ProvenanceRecord(_Model):
    source_kind: SourceKind
    citation: str
    source_time: datetime | None
    updated_at: datetime
    expires_at: datetime | None
    confidence: float
    source_ids: tuple[UUID, ...]


class HybridSearchHit(_Model):
    document_id: UUID
    chunk_id: UUID
    title: str
    text: str
    area: MemoryArea
    scope_kind: MemoryScope
    character_id: UUID | None
    token_estimate: int
    source_ids: tuple[UUID, ...]
    provenance: ProvenanceRecord
    conflicts: tuple[ConflictSummary, ...] = ()
    targets: tuple[TargetProvenance, ...] = ()
    index_lag: IndexLagStatus | None = None
    fts_rank: int | None
    vector_rank: int | None
    rrf_score: float
    score: float


type _DegradedReason = Literal["no_active_space", "embedding_unavailable"]


class HybridSearchResult(_Model):
    hits: tuple[HybridSearchHit, ...] = ()
    degraded: bool = False
    degraded_reason: _DegradedReason | None = None
    index_lag: IndexLagStatus | None = None
    embedding_space_id: UUID | None = None
    total_tokens: int = 0


@dataclass(frozen=True, slots=True)
class _Ranked:
    candidate: FtsCandidate | VectorCandidate
    body_lexemes: frozenset[str]
    rrf_score: float
    score: float
    fts_rank: int | None
    vector_rank: int | None


class HybridSearchEngine:
    def __init__(
        self,
        store: KnowledgeStore,
        cipher: CipherProtocol,
        embedding_provider: EmbeddingProvider | None = None,
        config: HybridSearchConfig = HybridSearchConfig(),
        tokenizer: KoreanAwareTokenizer | None = None,
        *,
        clock: Callable[[], datetime] = _now,
        provider_for_space: Callable[[EmbeddingSpace], EmbeddingProvider | None]
        | None = None,
        resolve_provider: Callable[
            [EmbeddingSpace], Awaitable[EmbeddingProvider | None]
        ]
        | None = None,
    ) -> None:
        self.store = store
        self.cipher = cipher
        self.embedding_provider = embedding_provider
        self.provider_for_space = provider_for_space
        self.resolve_provider = resolve_provider
        self.config = config
        self.tokenizer = tokenizer or KoreanAwareTokenizer()
        self.clock = clock

    async def _vectors(
        self,
        grant: ScopedSearchGrant,
        text: str,
        space: EmbeddingSpace | None,
    ) -> tuple[tuple[VectorCandidate, ...], _DegradedReason | None]:
        reason: _DegradedReason = "embedding_unavailable"
        if space is None:
            reason = "no_active_space"
        else:
            try:
                if self.resolve_provider is not None:
                    provider = await self.resolve_provider(space)
                elif self.provider_for_space is not None:
                    provider = self.provider_for_space(space)
                else:
                    provider = self.embedding_provider
                if provider is None:
                    raise EmbeddingProviderError("Embedding provider is unavailable")
                (vector,) = await _embed(provider, space, (text,))
            except EmbeddingProviderError:
                pass
            else:
                current = await self.store.get_active_space(grant.owner_id)
                if current is not None and current.id == space.id:
                    return await self.store.search_vectors(
                        grant,
                        space.id,
                        vector,
                        space.dimensions,
                        self.config.vector_candidate_k,
                    ), None
        if not self.config.allow_fts_degraded_fallback:
            raise KnowledgeUnavailable(reason)
        return (), reason

    async def _rank(
        self,
        grant: ScopedSearchGrant,
        query: TokenizedQuery,
        fts: tuple[FtsCandidate, ...],
        vectors: tuple[VectorCandidate, ...],
        conflicts: dict[UUID, list[ConflictSummary]],
    ) -> list[_Ranked]:
        by_fts = {item.chunk_id: item for item in fts}
        by_vector = {item.chunk_id: item for item in vectors}
        ranked = []
        config = self.config
        for chunk_id in by_fts.keys() | by_vector.keys():
            fts_item, vector_item = by_fts.get(chunk_id), by_vector.get(chunk_id)
            candidate = fts_item or by_vector[chunk_id]
            terms = await self.store.get_scoped_terms(grant, chunk_id)
            if terms is None:
                continue
            fts_rank = fts_item.fts_rank if fts_item else None
            vector_rank = vector_item.vector_rank if vector_item else None
            rrf = 0.0
            if fts_rank is not None:
                rrf += config.fts_weight / (config.rrf_k + fts_rank)
            if vector_rank is not None:
                rrf += config.vector_weight / (config.rrf_k + vector_rank)
            lexemes = {*terms.title_lexemes, *terms.tag_lexemes, *terms.body_lexemes}
            coverage = sum(
                stem in lexemes
                or (
                    bool(bigrams := query.compound_bigrams.get(stem))
                    and lexemes.issuperset(bigrams)
                )
                for stem in query.primary_stems
            ) / max(1, len(query.primary_stems))
            age_days = max(
                0.0, (grant.as_of - candidate.updated_at).total_seconds() / 86400
            )
            freshness = 0.5 ** (age_days / config.freshness_half_life_days)
            contradiction = any(
                link.kind == "contradicts" and link.resolution_state == "open"
                for link in conflicts.get(candidate.document_id, ())
            )
            score = (
                rrf
                + config.rerank_lexical_weight * coverage
                + config.rerank_confidence_weight * candidate.confidence
                + config.rerank_pinned_weight * candidate.pinned
                + config.rerank_freshness_weight * freshness
                - config.rerank_conflict_penalty * contradiction
            )
            ranked.append(
                _Ranked(
                    candidate,
                    frozenset(terms.body_lexemes),
                    rrf,
                    score,
                    fts_rank,
                    vector_rank,
                )
            )
        return sorted(
            ranked,
            key=lambda item: (
                -item.score,
                -item.rrf_score,
                item.candidate.document_id,
                item.candidate.chunk_id,
            ),
        )

    async def _conflicts(
        self,
        grant: ScopedSearchGrant,
        requested: set[UUID],
    ) -> dict[UUID, list[ConflictSummary]]:
        result: dict[UUID, list[ConflictSummary]] = defaultdict(list)
        for link in await self.store.list_conflicts_for_documents(grant, requested):
            for document_id, other_id in (
                (link.from_document_id, link.to_document_id),
                (link.to_document_id, link.from_document_id),
            ):
                result[document_id].append(
                    ConflictSummary(
                        id=link.id,
                        other_document_id=other_id,
                        kind=link.kind,
                        resolution_state=link.resolution_state,
                        note=link.note,
                    )
                )
        return result

    async def _targets(
        self,
        grant: ScopedSearchGrant,
        document_id: UUID,
    ) -> tuple[TargetProvenance, ...]:
        targets = (
            await self.store.get_targets_for_documents(grant, (document_id,))
        ).get(document_id, ())
        dependencies = await self.store.list_dependencies_for_targets(
            grant.owner_id,
            (target.id for target in targets),
        )
        return tuple(
            TargetProvenance(
                target=target,
                depends_on=tuple(
                    dep for dep in dependencies if dep.from_target_id == target.id
                ),
                depended_by=tuple(
                    dep for dep in dependencies if dep.to_target_id == target.id
                ),
            )
            for target in targets
        )

    async def search(
        self, grant: ScopedSearchGrant, query: HybridSearchQuery
    ) -> HybridSearchResult:
        timer = MonotonicTimer()
        if not grant.allowed_areas:
            emit_search_denied(
                candidate_count=0,
                result_count=0,
                index_version=0,
                reason="no_allowed_areas",
                duration_ms=timer.stop(),
            )
            return HybridSearchResult()
        index_version: int | str = 0
        try:
            parsed = self.tokenizer.parse_query(query.text)
            fts = await self.store.search_fts(grant, parsed, self.config.fts_candidate_k)
            space = await self.store.get_active_space(grant.owner_id)
            if space is not None:
                index_version = space.index_version
            vectors, degraded_reason = await self._vectors(grant, query.text, space)
            current = replace(grant, as_of=max(grant.as_of, self.clock()))
            active_space = await self.store.get_active_space(grant.owner_id)
            if active_space is not None:
                index_version = active_space.index_version
            space_id = active_space.id if active_space else None
            document_ids = {candidate.document_id for candidate in (*fts, *vectors)}
            conflicts = await self._conflicts(current, document_ids)
            ranked = await self._rank(current, parsed, fts, vectors, conflicts)
            lag = await self.store.get_index_lag(current, space_id)
            hits, tokens = await self._select(current, query, ranked, conflicts, lag)
        except KnowledgeAccessDenied:
            emit_search_denied(
                candidate_count=0,
                result_count=0,
                index_version=index_version,
                reason="scope_denied",
                duration_ms=timer.stop(),
            )
            raise
        except KnowledgeValidationError:
            emit_search_failed(
                scope_valid=False,
                scope_result="invalid",
                candidate_count=0,
                result_count=0,
                index_version=index_version,
                reason="validation_failed",
                duration_ms=timer.stop(),
            )
            raise
        except KnowledgeUnavailable:
            emit_search_failed(
                scope_valid=True,
                scope_result="allowed",
                candidate_count=0,
                result_count=0,
                index_version=index_version,
                reason="knowledge_unavailable",
                duration_ms=timer.stop(),
            )
            raise
        except Exception:
            emit_search_failed(
                scope_valid=True,
                scope_result="allowed",
                candidate_count=0,
                result_count=0,
                index_version=index_version,
                reason="search_failed",
                duration_ms=timer.stop(),
            )
            raise
        emit_search_finished(
            scope_valid=True,
            scope_result="allowed",
            candidate_count=len(ranked),
            result_count=len(hits),
            index_version=index_version,
            reason=degraded_reason or "ok",
            duration_ms=timer.stop(),
        )
        return HybridSearchResult(
            hits=tuple(hits),
            degraded=degraded_reason is not None,
            degraded_reason=degraded_reason,
            index_lag=lag,
            embedding_space_id=space_id,
            total_tokens=tokens,
        )

    async def _select(
        self,
        grant: ScopedSearchGrant,
        query: HybridSearchQuery,
        ranked: list[_Ranked],
        conflicts: dict[UUID, list[ConflictSummary]],
        lag: IndexLagStatus,
    ) -> tuple[list[HybridSearchHit], int]:
        max_results = query.max_results or self.config.default_max_results
        max_tokens = query.max_token_budget or self.config.default_token_budget
        hits: list[HybridSearchHit] = []
        hashes: set[str] = set()
        lexeme_sets: list[frozenset[str]] = []
        counts: Counter[UUID] = Counter()
        tokens = 0
        for item in ranked:
            if len(hits) >= max_results:
                break
            candidate = item.candidate
            current = replace(grant, as_of=max(grant.as_of, self.clock()))
            scoped = await self.store.get_scoped_chunk(current, candidate.chunk_id)
            if scoped is None:
                continue
            doc, chunk = scoped
            if (
                chunk.chunk_hash != candidate.chunk_hash
                or doc.updated_at != candidate.updated_at
                or tokens + chunk.token_estimate > max_tokens
                or counts[doc.id] >= self.config.max_chunks_per_document
                or chunk.chunk_hash in hashes
                or any(
                    (union := item.body_lexemes | previous)
                    and len(item.body_lexemes & previous) / len(union)
                    >= self.config.dedup_jaccard_threshold
                    for previous in lexeme_sets
                )
            ):
                continue
            # Conversation origins require independent source authorization; the
            # derived fact's scope alone cannot authorize its original dialogue.
            origins = () if doc.source_kind == "conversation" else doc.origin_ref
            source_ids = (doc.id, chunk.id, *origins, *doc.target_ids)
            targets = (
                await self._targets(current, doc.id)
                if doc.area == "infrastructure"
                else ()
            )
            visible_conflicts = tuple(conflicts.get(doc.id, ()))
            if visible_conflicts and current.as_of > grant.as_of:
                visible_conflicts = tuple(
                    (await self._conflicts(current, {doc.id})).get(doc.id, ())
                )
            hits.append(
                HybridSearchHit(
                    document_id=doc.id,
                    chunk_id=chunk.id,
                    area=doc.area,
                    scope_kind=doc.scope_kind,
                    character_id=doc.character_id,
                    title=_open_field(self.cipher, doc, "title"),
                    text=_open_chunk(self.cipher, doc, chunk),
                    token_estimate=chunk.token_estimate,
                    source_ids=source_ids,
                    provenance=ProvenanceRecord(
                        source_kind=doc.source_kind,
                        citation=(
                            ""
                            if doc.source_kind == "conversation"
                            else _open_field(self.cipher, doc, "citation")
                        ),
                        source_time=doc.source_time,
                        updated_at=doc.updated_at,
                        expires_at=doc.expires_at,
                        confidence=doc.confidence,
                        source_ids=source_ids,
                    ),
                    targets=targets,
                    conflicts=visible_conflicts,
                    index_lag=lag,
                    fts_rank=item.fts_rank,
                    vector_rank=item.vector_rank,
                    rrf_score=item.rrf_score,
                    score=item.score,
                )
            )
            hashes.add(chunk.chunk_hash)
            lexeme_sets.append(item.body_lexemes)
            counts[doc.id] += 1
            tokens += chunk.token_estimate
        return hits, tokens
