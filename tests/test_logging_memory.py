"""Memory and knowledge search/index diagnostics (LOG-37, spec §16)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator
from uuid import uuid4

import pytest

from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import MemoryCaptureSink
from pda_memory import (
    FtsCandidate,
    HybridSearchEngine,
    HybridSearchQuery,
    InMemoryKnowledgeStore,
    InMemoryMemoryStore,
    InMemoryPersonalityStore,
    KnowledgeAccessDenied,
    KnowledgeDocumentInput,
    KnowledgeIndexingService,
    KnowledgeValidationError,
    MemoryEngine,
    MemoryProposal,
    MemoryQuery,
    MemorySource,
    PersonalityEngine,
    PersonalityExperienceContext,
    PersonalityProposal,
    RelationshipDelta,
    ScopedSearchGrant,
    TokenizedQuery,
)
from pda_persistence.settings import ChatCipher
from pda_providers.embedding import (
    EmbeddingProviderError,
    EmbeddingRequest,
    EmbeddingResult,
)
from pda_providers.mock_embedding import MockEmbeddingProvider


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    clear_trace()


@pytest.fixture
def capture() -> Iterator[tuple[MemoryCaptureSink, io.StringIO]]:
    sink = MemoryCaptureSink()
    stream = io.StringIO()
    configure_logging(LoggingRuntimeConfig(stream=stream, extra_sinks=[sink]))
    yield sink, stream


def _cipher() -> ChatCipher:
    return ChatCipher({1: b"k" * 32}, 1)


def _memory_proposal(content: str) -> MemoryProposal:
    return MemoryProposal(
        op="create",
        type="semantic",
        area="personal",
        scope_kind="owner_shared",
        content=content,
        sources=(MemorySource(source_kind="manual"),),
        fact_kind="explicit",
        confidence=0.9,
        importance=0.6,
    )


def test_memory_engine_search_emits_scope_counts_duration_and_index_version(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture

    async def exercise() -> None:
        owner = uuid4()
        engine = MemoryEngine(InMemoryMemoryStore())
        outcome = await engine.apply(
            owner, _memory_proposal("User prefers synthetic tea."), actor="user"
        )
        assert outcome.applied is True
        records = await engine.search(
            owner, MemoryQuery(query="synthetic"), allowed_character_id=None
        )
        assert len(records) == 1

    asyncio.run(exercise())
    events = sink.find(event="memory.search.finished")
    assert len(events) == 1
    event = events[0]
    assert event.component == "memory"
    assert event.outcome == "ok"
    assert event.reason == "ok"
    assert event.fields["scope_valid"] is True
    assert event.fields["scope_result"] == "allowed"
    assert event.fields["candidate_count"] == 1
    assert event.fields["result_count"] == 1
    assert event.fields["index_version"] == 0
    assert event.fields["reason"] == "ok"
    assert isinstance(event.duration_ms, int)
    assert event.duration_ms >= 0
    assert event.fields["duration_ms"] == event.duration_ms


def test_hybrid_search_emits_scope_candidate_result_counts_duration_and_version(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture

    async def exercise() -> None:
        owner = uuid4()
        cipher = _cipher()
        store = InMemoryKnowledgeStore()
        provider = MockEmbeddingProvider()
        service = KnowledgeIndexingService(store, cipher, provider)
        await service.create_document(
            owner,
            KnowledgeDocumentInput(
                title="Synthetic tea",
                body="User prefers synthetic tea.",
            ),
        )
        await service.create_document(
            owner,
            KnowledgeDocumentInput(title="Other", body="Unrelated synthetic note."),
        )
        space = await service.reindex_and_switch_space(
            owner, "mock", "mock", 64, provider
        )
        sink.clear()
        engine = HybridSearchEngine(store, cipher, provider)
        result = await engine.search(
            ScopedSearchGrant.for_context(owner),
            HybridSearchQuery(text="synthetic tea"),
        )
        assert result.hits
        event = sink.find(event="memory.search.finished")[-1]
        assert event.component == "memory"
        assert event.outcome == "ok"
        assert event.reason == "ok"
        assert event.fields["scope_valid"] is True
        assert event.fields["scope_result"] == "allowed"
        assert isinstance(event.fields["candidate_count"], int)
        assert isinstance(event.fields["result_count"], int)
        assert event.fields["candidate_count"] >= event.fields["result_count"]
        assert event.fields["result_count"] == len(result.hits)
        assert event.fields["index_version"] == space.index_version
        assert isinstance(event.duration_ms, int)
        assert event.duration_ms >= 0
        assert event.fields["duration_ms"] == event.duration_ms

    asyncio.run(exercise())


def test_scope_denial_and_validation_failure_are_never_logged_as_ok(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture

    class _DenyingStore(InMemoryKnowledgeStore):
        async def search_fts(
            self,
            grant: ScopedSearchGrant,
            tokenized_query: TokenizedQuery,
            limit: int,
        ) -> tuple[FtsCandidate, ...]:
            del grant, tokenized_query, limit
            raise KnowledgeAccessDenied("SECRET_DENIAL_TEXT_524")

    class _InvalidStore(InMemoryKnowledgeStore):
        async def search_fts(
            self,
            grant: ScopedSearchGrant,
            tokenized_query: TokenizedQuery,
            limit: int,
        ) -> tuple[FtsCandidate, ...]:
            del grant, tokenized_query, limit
            raise KnowledgeValidationError("SECRET_VALIDATION_TEXT_524")

    async def exercise() -> None:
        owner = uuid4()
        cipher = _cipher()
        engine = HybridSearchEngine(InMemoryKnowledgeStore(), cipher)
        empty_grant = ScopedSearchGrant.for_context(owner, areas=())
        result = await engine.search(empty_grant, HybridSearchQuery(text="synthetic"))
        assert result.hits == ()
        denied = sink.find(event="memory.search.denied")[-1]
        assert denied.outcome == "denied"
        assert denied.fields["scope_valid"] is False
        assert denied.fields["scope_result"] == "denied"
        assert denied.fields["candidate_count"] == 0
        assert denied.fields["result_count"] == 0
        assert denied.reason == "no_allowed_areas"
        assert isinstance(denied.duration_ms, int)
        assert denied.duration_ms >= 0

        sink.clear()
        grant = ScopedSearchGrant.for_context(owner)
        denying = HybridSearchEngine(_DenyingStore(), cipher)
        with pytest.raises(KnowledgeAccessDenied):
            await denying.search(grant, HybridSearchQuery(text="synthetic"))
        denied = sink.find(event="memory.search.denied")[-1]
        assert denied.outcome == "denied"
        assert denied.fields["scope_valid"] is False
        assert denied.fields["scope_result"] == "denied"
        assert denied.reason == "scope_denied"

        sink.clear()
        invalid = HybridSearchEngine(_InvalidStore(), cipher)
        with pytest.raises(KnowledgeValidationError):
            await invalid.search(grant, HybridSearchQuery(text="synthetic"))
        failed = sink.find(event="memory.search.failed")[-1]
        assert failed.outcome == "failed"
        assert failed.fields["scope_valid"] is False
        assert failed.fields["scope_result"] == "invalid"
        assert failed.reason == "validation_failed"
        assert all(event.outcome != "ok" for event in sink.events)

    asyncio.run(exercise())


def test_index_switch_reindex_and_state_update_log_stage_count_outcome_reason(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture

    async def exercise() -> None:
        owner = uuid4()
        cipher = _cipher()
        store = InMemoryKnowledgeStore()
        provider = MockEmbeddingProvider()
        service = KnowledgeIndexingService(store, cipher, provider)
        await service.create_document(
            owner,
            KnowledgeDocumentInput(
                title="Runbook",
                body="First paragraph.\n\nSecond paragraph.",
            ),
        )
        active = await service.reindex_and_switch_space(
            owner, "mock", "mock", 64, provider
        )
        assert active.state == "active"
        assert active.indexed_chunks == active.total_chunks == 2

        state_event = next(
            event
            for event in sink.find(event="memory.state.updated")
            if event.fields["stage"] == "create_space"
        )
        assert state_event.component == "memory"
        assert state_event.outcome == "ok"
        assert state_event.fields["stage"] == "create_space"
        assert state_event.fields["item_count"] == 2
        assert state_event.fields["count"] == 2
        assert state_event.fields["outcome"] == "ok"
        assert state_event.fields["reason"] == "space_created"
        assert state_event.fields["index_version"] == active.index_version
        assert isinstance(state_event.fields["duration_ms"], int)
        assert state_event.fields["duration_ms"] == state_event.duration_ms

        index_event = sink.find(event="memory.index.updated")[-1]
        assert index_event.outcome == "ok"
        assert index_event.fields["stage"] == "switch"
        assert index_event.fields["item_count"] == active.indexed_chunks
        assert index_event.fields["count"] == active.indexed_chunks
        assert index_event.fields["outcome"] == "ok"
        assert index_event.fields["reason"] == "space_switched"
        assert index_event.fields["index_version"] == active.index_version
        assert isinstance(index_event.duration_ms, int)
        assert index_event.duration_ms >= 0

        reindex_event = sink.find(event="memory.reindex.finished")[-1]
        assert reindex_event.outcome == "ok"
        assert reindex_event.fields["stage"] == "reindex"
        assert reindex_event.fields["item_count"] == active.indexed_chunks
        assert reindex_event.fields["count"] == active.indexed_chunks
        assert reindex_event.fields["outcome"] == "ok"
        assert reindex_event.fields["reason"] == "reindexed"
        assert reindex_event.fields["index_version"] == active.index_version
        assert isinstance(reindex_event.duration_ms, int)
        assert reindex_event.duration_ms >= 0

        sink.clear()
        failing_provider = MockEmbeddingProvider(
            64,
            fail_with=EmbeddingProviderError("SECRET_PROVIDER_ERROR_524"),
            fail_on_call=1,
        )
        failed = await service.reindex_and_switch_space(
            owner, "mock", "mock", 64, failing_provider
        )
        assert failed.state == "failed"
        failed_state = sink.find(event="memory.state.updated")[-1]
        assert failed_state.outcome == "failed"
        assert failed_state.fields["stage"] == "mark_failed"
        assert failed_state.fields["outcome"] == "failed"
        assert failed_state.fields["reason"] == "embedding_provider_error"
        assert failed_state.fields["item_count"] == failed.indexed_chunks
        assert failed_state.fields["count"] == failed.indexed_chunks
        assert failed_state.fields["index_version"] == failed.index_version

        failed_reindex = sink.find(event="memory.reindex.finished")[-1]
        assert failed_reindex.outcome == "failed"
        assert failed_reindex.fields["stage"] == "reindex"
        assert failed_reindex.fields["outcome"] == "failed"
        assert failed_reindex.fields["reason"] == "embedding_provider_error"
        assert failed_reindex.fields["item_count"] == failed.indexed_chunks
        assert failed_reindex.fields["count"] == failed.indexed_chunks
        assert failed_reindex.fields["index_version"] == failed.index_version

    asyncio.run(exercise())
    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False) for event in sink.events
    )
    assert "SECRET_PROVIDER_ERROR_524" not in serialized


class _DistinctVectorProvider(MockEmbeddingProvider):
    def __init__(self, value: float = 0.314159265) -> None:
        super().__init__(8)
        self._value = value

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
        self.call_count += 1
        self.recorded_texts.append(request.texts)
        vector = (self._value,) + (0.0,) * 7
        return EmbeddingResult(
            tuple(vector for _ in request.texts),
            request.model,
            request.dimensions or 8,
        )


def test_events_never_log_query_result_vectors_or_suggestion_text(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    query_secret = "QUERY_SECRET_524"
    result_secret = "RESULT_SECRET_524"
    title_secret = "TITLE_SECRET_524"
    citation_secret = "CITATION_SECRET_524"
    suggestion_secret = "SUGGESTION_SECRET_524"
    vector_float = "0.314159265"

    async def exercise() -> None:
        owner = uuid4()
        cipher = _cipher()
        store = InMemoryKnowledgeStore()
        provider = _DistinctVectorProvider()
        service = KnowledgeIndexingService(store, cipher, provider)
        await service.create_document(
            owner,
            KnowledgeDocumentInput(
                title=title_secret,
                body=f"{result_secret}\n\n{suggestion_secret}",
                citation=citation_secret,
            ),
        )
        await service.reindex_and_switch_space(owner, "mock", "mock", 8, provider)
        engine = HybridSearchEngine(store, cipher, provider)
        result = await engine.search(
            ScopedSearchGrant.for_context(owner),
            HybridSearchQuery(text=query_secret),
        )
        assert result.hits
        assert any(result_secret in hit.text for hit in result.hits)

        memory_engine = MemoryEngine(InMemoryMemoryStore())
        await memory_engine.apply(
            owner, _memory_proposal(result_secret), actor="user"
        )
        await memory_engine.search(
            owner, MemoryQuery(query=query_secret), allowed_character_id=None
        )

        personality = PersonalityEngine(InMemoryPersonalityStore())
        await personality.experience(
            owner,
            uuid4(),
            uuid4(),
            PersonalityProposal(
                tone_tags_add=("calm",),
                relationship_delta=RelationshipDelta(warmth=0.05),
                reason=suggestion_secret,
            ),
            context=PersonalityExperienceContext(
                turn_id=uuid4(),
                conversation_id=uuid4(),
                user_text=suggestion_secret,
                assistant_text=suggestion_secret,
            ),
        )

    asyncio.run(exercise())
    assert sink.find(event="memory.search.finished")
    assert sink.find(event="memory.index.updated")
    assert sink.find(event="memory.reindex.finished")
    assert sink.find(event="memory.state.updated")

    allowed_field_keys = {
        "scope_valid",
        "scope_result",
        "candidate_count",
        "result_count",
        "index_version",
        "reason",
        "duration_ms",
        "stage",
        "item_count",
        "count",
        "outcome",
    }
    for event in sink.events:
        assert event.component == "memory"
        assert set(event.fields) <= allowed_field_keys

    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False) for event in sink.events
    )
    output = stream.getvalue()
    assert "memory.search.finished" in output
    for secret in (
        query_secret,
        result_secret,
        title_secret,
        citation_secret,
        suggestion_secret,
        vector_float,
    ):
        assert secret not in serialized
        assert secret not in output
