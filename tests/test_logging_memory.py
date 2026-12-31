"""Memory and knowledge search/index diagnostics (LOG-37, spec §16)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.middleware import Middleware

from pda_api.logging_middleware import RequestLoggingMiddleware
from pda_api.main import create_app
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace, trace_scope
from pda_logging.testing import MemoryCaptureSink, make_trace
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
    MemoryConflict,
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
from pda_memory.model import EmbeddingSpacePendingChunks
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
        "catch_up_passes",
        "action",
        "version",
        "revision",
        "conflict_count",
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


class _PendingOnceStore(InMemoryKnowledgeStore):
    def __init__(self) -> None:
        super().__init__()
        self.pending = True

    async def switch_active_space_atomic(self, owner_id, space_id, as_of):
        if self.pending:
            self.pending = False
            raise EmbeddingSpacePendingChunks("synthetic pending chunks")
        return await super().switch_active_space_atomic(owner_id, space_id, as_of)


def test_catch_up_pass_emits_stage_count_and_trace_correlation(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    trace = make_trace(trace_id="trace-catch-up-276", span_id="span-catch-up-276")

    async def exercise():
        owner = uuid4()
        cipher = _cipher()
        store = _PendingOnceStore()
        provider = MockEmbeddingProvider()
        service = KnowledgeIndexingService(store, cipher, provider)
        await service.create_document(
            owner,
            KnowledgeDocumentInput(
                title="Runbook",
                body="First paragraph.\n\nSecond paragraph.",
            ),
        )
        with trace_scope(trace):
            active = await service.reindex_and_switch_space(
                owner, "mock", "mock", 64, provider
            )
        assert active.state == "active"
        return active

    active = asyncio.run(exercise())
    catch_up = [
        event
        for event in sink.find(event="memory.index.updated")
        if event.fields["stage"] == "catch_up"
    ]
    assert len(catch_up) == 1
    event = catch_up[0]
    assert event.component == "memory"
    assert event.outcome == "ok"
    assert event.fields["reason"] == "pending_chunks"
    assert event.fields["catch_up_passes"] == 1
    assert event.fields["item_count"] == active.indexed_chunks
    assert event.fields["index_version"] == active.index_version
    assert event.trace is not None
    assert event.trace["trace_id"] == trace.trace_id
    for emitted in sink.find(component="memory"):
        assert emitted.trace is not None
        assert emitted.trace["trace_id"] == trace.trace_id


def test_memory_apply_emits_bounded_actions_conflicts_versions_and_privacy(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    trace = make_trace(trace_id="trace-memory-apply-276", span_id="span-memory-apply-276")
    owner = uuid4()
    content_secret = "SYNTHETIC_MEMORY_CONTENT_276"
    reason_secret = "SYNTHETIC_PROPOSAL_REASON_276"
    temp_content = "SYNTHETIC_TEMP_CONTENT_276"
    temp_reason = "SYNTHETIC_TEMP_REASON_276"

    async def exercise():
        engine = MemoryEngine(InMemoryMemoryStore())
        with trace_scope(trace):
            created = await engine.apply(
                owner,
                _memory_proposal(content_secret).model_copy(
                    update={"reason": reason_secret}
                ),
                actor="user",
            )
            assert created.applied is True
            assert created.kind == "created"
            assert created.memory is not None
            merged = await engine.apply(
                owner,
                _memory_proposal(content_secret).model_copy(
                    update={"reason": reason_secret}
                ),
                actor="user",
            )
            assert merged.applied is True
            assert merged.kind == "merged"
            assert merged.memory is not None
            contradicted = await engine.apply(
                owner,
                _memory_proposal(f"{content_secret} contradicted").model_copy(
                    update={
                        "op": "contradict",
                        "existing_id": merged.memory.id,
                        "expected_version": merged.memory.version,
                        "reason": reason_secret,
                    }
                ),
                actor="user",
            )
            assert contradicted.applied is True
            assert contradicted.kind == "contradicts"
            assert contradicted.memory is not None
            skipped = await engine.apply(
                owner,
                _memory_proposal(temp_content).model_copy(
                    update={"reason": temp_reason}
                ),
                actor="user",
                temporary=True,
            )
            assert skipped.applied is False
            assert skipped.reason == "temporary_conversation"
            return created, merged, contradicted

    created, merged, contradicted = asyncio.run(exercise())
    events = sink.find(event="memory.apply.finished")
    assert len(events) == 4
    first, second, third, fourth = events
    assert first.component == "memory"
    assert first.outcome == "ok"
    assert first.fields == {
        "action": "created",
        "outcome": "created",
        "reason": "ok",
        "version": created.memory.version,
        "revision": created.memory.version,
        "conflict_count": 0,
    }
    assert first.trace is not None
    assert first.trace["trace_id"] == trace.trace_id
    assert second.fields["action"] == "merged"
    assert second.fields["outcome"] == "merged"
    assert second.fields["version"] == merged.memory.version
    assert second.fields["conflict_count"] == 0
    assert third.fields["action"] == "contradicts"
    assert third.fields["outcome"] == "contradicts"
    assert third.fields["conflict_count"] == 1
    assert third.fields["version"] == contradicted.memory.version
    assert fourth.fields["action"] == "skipped"
    assert fourth.fields["outcome"] == "skipped"
    assert fourth.fields["reason"] == "temporary_conversation"
    assert fourth.fields["conflict_count"] == 0
    assert fourth.trace == {}
    serialized = json.dumps(sink.dicts, ensure_ascii=False)
    output = stream.getvalue()
    for secret in (
        content_secret,
        reason_secret,
        temp_content,
        temp_reason,
        str(owner),
        str(created.memory.id),
        str(merged.memory.id),
        str(contradicted.memory.id),
    ):
        assert secret not in serialized
        assert secret not in output


def test_memory_apply_emits_denied_and_version_conflict_outcomes(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner = uuid4()
    character = uuid4()

    async def exercise() -> None:
        engine = MemoryEngine(InMemoryMemoryStore())
        created = await engine.apply(
            owner,
            _memory_proposal("Inferred synthetic memory.").model_copy(
                update={"fact_kind": "inferred"}
            ),
            actor="user",
        )
        assert created.applied is True
        assert created.memory is not None
        sink.clear()

        denied = await engine.apply(
            owner,
            _memory_proposal("Promoted synthetic memory.").model_copy(
                update={
                    "op": "update",
                    "existing_id": created.memory.id,
                    "expected_version": created.memory.version,
                    "fact_kind": "explicit",
                    "origin_character_id": character,
                }
            ),
            actor="memory_role",
            origin_character_id=character,
        )
        assert denied.applied is False
        assert denied.reason == "inferred_promotion_requires_user"

        with pytest.raises(MemoryConflict):
            await engine.apply(
                owner,
                _memory_proposal("Conflicting synthetic update.").model_copy(
                    update={
                        "op": "update",
                        "existing_id": created.memory.id,
                        "expected_version": 99,
                    }
                ),
                actor="user",
            )

    asyncio.run(exercise())
    denied_events = [
        event
        for event in sink.find(event="memory.apply.finished")
        if event.reason == "inferred_promotion_requires_user"
    ]
    assert len(denied_events) == 1
    denied_event = denied_events[0]
    assert denied_event.component == "memory"
    assert denied_event.outcome == "denied"
    assert denied_event.level.value == "warning"
    assert denied_event.fields["action"] == "skipped"
    assert denied_event.fields["outcome"] == "skipped"
    assert denied_event.fields["reason"] == "inferred_promotion_requires_user"
    assert denied_event.fields["conflict_count"] == 0

    conflict_events = [
        event
        for event in sink.find(event="memory.apply.finished")
        if event.reason == "version_conflict"
    ]
    assert len(conflict_events) == 1
    conflict_event = conflict_events[0]
    assert conflict_event.component == "memory"
    assert conflict_event.outcome == "skipped"
    assert conflict_event.fields["action"] == "skipped"
    assert conflict_event.fields["outcome"] == "skipped"
    assert conflict_event.fields["reason"] == "version_conflict"
    assert conflict_event.fields["conflict_count"] == 1
    assert conflict_event.fields["version"] == 0
    assert conflict_event.fields["revision"] == 0


def test_knowledge_search_api_boundary_emits_scope_trace_and_no_raw_query(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    owner = uuid4()
    query_secret = "SYNTHETIC_QUERY_SECRET_276"
    document_secret = "SYNTHETIC_DOCUMENT_SECRET_276"
    cipher = _cipher()
    store = InMemoryKnowledgeStore()
    provider = MockEmbeddingProvider(16)
    service = KnowledgeIndexingService(store, cipher, provider)
    engine = HybridSearchEngine(
        store, cipher, provider_for_space=service.provider_for_space
    )

    async def seed():
        await service.create_document(
            owner,
            KnowledgeDocumentInput(
                title="Notes",
                body=f"{document_secret} synthetic tea.",
            ),
        )
        return await service.reindex_and_switch_space(
            owner, "mock", "mock", 16, provider
        )

    active = asyncio.run(seed())
    sink.clear()
    stream.seek(0)
    stream.truncate(0)

    async def authorize(_request):
        return owner

    app = create_app(
        authorize=authorize,
        origin="http://testserver",
        knowledge_service=service,
        hybrid_search=engine,
    )
    app.user_middleware.append(Middleware(RequestLoggingMiddleware))
    with TestClient(
        app, base_url="http://testserver", headers={"Origin": "http://testserver"}
    ) as client:
        response = client.post(
            "/api/v1/knowledge/search", json={"query": query_secret}
        )
        assert response.status_code == 200, response.text
        trace_id = response.headers["X-Trace-Id"]
        result = response.json()
        assert isinstance(result["hits"], list)
        denied = client.post(
            "/api/v1/knowledge/search",
            json={"query": query_secret, "areas": []},
        )
        assert denied.status_code == 200, denied.text
        denied_trace_id = denied.headers["X-Trace-Id"]

    finished = sink.find(event="memory.search.finished")
    assert len(finished) == 1
    event = finished[0]
    assert event.component == "memory"
    assert event.outcome == "ok"
    assert event.fields["scope_valid"] is True
    assert event.fields["scope_result"] == "allowed"
    assert event.fields["index_version"] == active.index_version
    assert event.trace is not None
    assert event.trace["trace_id"] == trace_id

    denied_events = sink.find(event="memory.search.denied")
    assert len(denied_events) == 1
    denied_event = denied_events[0]
    assert denied_event.outcome == "denied"
    assert denied_event.fields["scope_valid"] is False
    assert denied_event.fields["scope_result"] == "denied"
    assert denied_event.reason == "no_allowed_areas"
    assert denied_event.trace is not None
    assert denied_event.trace["trace_id"] == denied_trace_id

    serialized = json.dumps(sink.dicts, ensure_ascii=False)
    output = stream.getvalue()
    for secret in (query_secret, document_secret):
        assert secret not in serialized
        assert secret not in output
