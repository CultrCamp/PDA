from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from pda_memory.hybrid import HybridSearchConfig, HybridSearchEngine, HybridSearchQuery
from pda_memory.knowledge import (
    InMemoryKnowledgeStore,
    KnowledgeConflictLink,
    KnowledgeDocumentInput,
    KnowledgeIndexingService,
    ScopedSearchGrant,
    TargetDependencyInput,
    TargetInput,
)
from pda_memory.model import KnowledgeUnavailable, MemoryArea
from pda_persistence.settings import ChatCipher
from pda_providers.embedding import EmbeddingProviderError, EmbeddingResult
from pda_providers.mock_embedding import MockEmbeddingProvider


@pytest.mark.anyio
async def test_shared_conversation_fact_search_withholds_unverified_origin_pointers():
    owner, origin = uuid4(), uuid4()
    cipher = ChatCipher({1: b"k" * 32}, 1)
    store = InMemoryKnowledgeStore()
    index = KnowledgeIndexingService(store, cipher)
    document = await index.create_document(
        owner,
        KnowledgeDocumentInput(
            title="Preference",
            body="User prefers tea",
            source_kind="conversation",
            origin_ref=(origin,),
            citation="Private conversation excerpt",
            fact_kind="inferred",
        ),
    )
    result = await HybridSearchEngine(store, cipher).search(
        ScopedSearchGrant.for_context(owner, uuid4()), HybridSearchQuery(text="tea")
    )
    hit = result.hits[0]
    assert hit.document_id == document.id
    assert hit.text == "User prefers tea"
    assert hit.source_ids == hit.provenance.source_ids == (document.id, hit.chunk_id)
    assert hit.provenance.citation == ""
    assert hit.provenance.source_kind == "conversation"
    original = await index.get_document(owner, document.id)
    assert original.origin_ref == (origin,)
    assert original.citation == "Private conversation excerpt"
    assert original.fact_kind == "inferred"


@pytest.mark.anyio
async def test_resource_grant_filters_candidates_before_limits_and_provenance():
    owner = uuid4()
    cipher = ChatCipher({1: b"k" * 32}, 1)
    store = InMemoryKnowledgeStore()
    index = KnowledgeIndexingService(store, cipher)
    allowed = await index.create_document(
        owner, KnowledgeDocumentInput(title="Notes", body="reference with context")
    )
    forbidden = await index.create_document(
        owner, KnowledgeDocumentInput(title="reference", body="reference")
    )
    requested = {allowed.id}
    grant = ScopedSearchGrant.for_context(owner, allowed_document_ids=requested)
    requested.add(forbidden.id)
    engine = HybridSearchEngine(store, cipher)
    result = await engine.search(grant, HybridSearchQuery(text="reference"))
    assert [hit.document_id for hit in result.hits] == [allowed.id]
    assert result.hits[0].fts_rank == 1
    forbidden_chunk = (await store.list_chunks(owner, forbidden.id))[0]
    assert await store.get_scoped_chunk(grant, forbidden_chunk.id) is None
    assert await store.get_scoped_terms(grant, forbidden_chunk.id) is None
    empty = ScopedSearchGrant.for_context(owner, allowed_document_ids=())
    assert (await engine.search(empty, HybridSearchQuery(text="reference"))).hits == ()


@pytest.mark.anyio
async def test_document_grants_never_expand_character_owner_area_or_provenance_access():
    owner, active, other = uuid4(), uuid4(), uuid4()
    cipher = ChatCipher({1: b"k" * 32}, 1)
    store = InMemoryKnowledgeStore()
    index = KnowledgeIndexingService(store, cipher)
    target = await store.create_target(
        owner, TargetInput(kind="host", name="Synthetic")
    )
    shared = await index.create_document(
        owner,
        KnowledgeDocumentInput(
            title="reference",
            body="shared fact",
            area="infrastructure",
            target_ids=(target.id,),
        ),
    )
    private = await index.create_document(
        owner,
        KnowledgeDocumentInput(
            title="reference",
            body="private episode",
            scope_kind="character",
            character_id=other,
        ),
    )
    own = await index.create_document(
        owner,
        KnowledgeDocumentInput(
            title="reference",
            body="active episode",
            scope_kind="character",
            character_id=active,
        ),
    )
    await store.upsert_conflict_link(
        KnowledgeConflictLink(
            owner_id=owner,
            from_document_id=own.id,
            to_document_id=private.id,
            kind="contradicts",
            note="Private note",
        )
    )
    grant = ScopedSearchGrant.for_context(
        owner,
        active,
        ("knowledge",),
        allowed_document_ids=(own.id, private.id, shared.id),
    )
    assert [doc.id for doc in await store.list_documents(grant)] == [own.id]
    assert await store.list_conflicts_for_documents(grant, (own.id,)) == ()
    assert await store.get_targets_for_documents(grant, (shared.id,)) == {}
    empty = ScopedSearchGrant.for_context(owner, active, allowed_document_ids=())
    assert await store.get_targets_for_documents(empty, (shared.id,)) == {}
    foreign = ScopedSearchGrant.for_context(
        uuid4(), active, allowed_document_ids=(own.id,)
    )
    assert await store.list_documents(foreign) == ()


@pytest.mark.anyio
async def test_forbidden_documents_do_not_shift_fts_or_vector_ranks():
    owner, active, other = uuid4(), uuid4(), uuid4()
    cipher = ChatCipher({1: b"k" * 32}, 1)
    store = InMemoryKnowledgeStore()
    provider = MockEmbeddingProvider()
    index = KnowledgeIndexingService(store, cipher, provider)
    engine = HybridSearchEngine(store, cipher, provider)
    await index.reindex_and_switch_space(owner, "mock", "mock", 64, provider)
    allowed = await index.create_document(
        owner, KnowledgeDocumentInput(title="Runbook", body="PostgreSQL 복구 절차")
    )
    grant = ScopedSearchGrant.for_context(owner, active, ("knowledge", "self"))
    query = HybridSearchQuery(text="PostgreSQL 복구")
    before = await engine.search(grant, query)
    for area, scope, character, document_owner in (
        ("self", "character", other, owner),
        ("knowledge", "character", other, owner),
        ("external", "owner_shared", None, owner),
        ("knowledge", "owner_shared", None, uuid4()),
    ):
        await index.create_document(
            document_owner,
            KnowledgeDocumentInput(
                title=query.text,
                body=query.text,
                area=area,
                scope_kind=scope,
                character_id=character,
            ),
        )
    after = await engine.search(grant, query)
    assert [hit.document_id for hit in after.hits] == [allowed.id]
    assert after.hits[0].fts_rank == before.hits[0].fts_rank == 1
    assert after.hits[0].vector_rank == before.hits[0].vector_rank == 1
    assert after.hits[0].rrf_score == before.hits[0].rrf_score


@pytest.mark.anyio
async def test_korean_gold_set_and_infrastructure_provenance():
    owner, character, origin = uuid4(), uuid4(), uuid4()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    cipher = ChatCipher({1: b"k" * 32}, 1)
    store = InMemoryKnowledgeStore()
    provider = MockEmbeddingProvider()
    index = KnowledgeIndexingService(store, cipher, provider, clock=lambda: now)
    engine = HybridSearchEngine(store, cipher, provider, clock=lambda: now)
    host = await store.create_target(
        owner, TargetInput(kind="host", name="backup-host")
    )
    db = await store.create_target(
        owner, TargetInput(kind="database", name="PostgreSQL")
    )
    dependency = await store.create_target_dependency(
        owner,
        TargetDependencyInput(
            from_target_id=db.id, to_target_id=host.id, kind="hosted_on"
        ),
    )
    gold: tuple[tuple[MemoryArea, str, str], ...] = (
        ("personal", "생일 일정", "생일 일정은 금요일입니다"),
        ("knowledge", "React 상태", "React 상태는 컴포넌트에 저장합니다"),
        ("infrastructure", "PostgreSQL 백업", "PostgreSQL 백업은 매일 실행합니다"),
        ("external", "KTX 노선", "KTX 노선은 부산까지 운행합니다"),
        ("self", "말투 선호", "말투 선호는 친근한 어조입니다"),
    )
    documents = {}
    for area, label, body in gold:
        documents[area] = await index.create_document(
            owner,
            KnowledgeDocumentInput(
                area=area,
                title=label,
                body=body,
                citation=f"{label} reference",
                scope_kind="character" if area == "self" else "owner_shared",
                character_id=character if area == "self" else None,
                target_ids=(db.id,) if area == "infrastructure" else (),
                origin_ref=(origin,),
                source_kind="external" if area == "external" else "manual",
                source_time=now - timedelta(days=1),
                confidence=0.9,
                expires_at=now + timedelta(days=7),
            ),
        )
    contradicting = await index.create_document(
        owner,
        KnowledgeDocumentInput(
            area="infrastructure",
            title="PostgreSQL 백업",
            body="오래된 백업 문서",
        ),
    )
    await index.reindex_and_switch_space(owner, "mock", "mock", 64, provider)
    grant = ScopedSearchGrant.for_context(owner, character, as_of=now)
    baseline = await engine.search(grant, HybridSearchQuery(text="PostgreSQL 백업"))
    link = await store.upsert_conflict_link(
        KnowledgeConflictLink(
            owner_id=owner,
            from_document_id=documents["infrastructure"].id,
            to_document_id=contradicting.id,
            kind="contradicts",
        )
    )

    reciprocal_ranks = []
    for area, label, _ in gold:
        doc = documents[area]
        result = await engine.search(
            grant, HybridSearchQuery(text=label, max_results=5)
        )
        ranks = {hit.document_id: rank for rank, hit in enumerate(result.hits, 1)}
        reciprocal_ranks.append(1 / ranks[doc.id] if doc.id in ranks else 0)
        hit = next(hit for hit in result.hits if hit.document_id == doc.id)
        assert hit.provenance.source_kind == doc.source_kind
        assert hit.provenance.citation == doc.citation
        assert hit.provenance.source_time == doc.source_time
        assert hit.provenance.updated_at == doc.updated_at
        assert hit.provenance.expires_at == doc.expires_at
        assert hit.provenance.confidence == 0.9
        assert hit.source_ids == (doc.id, hit.chunk_id, origin, *doc.target_ids)
        if area == "infrastructure":
            before = next(item for item in baseline.hits if item.document_id == doc.id)
            assert before.score - hit.score == pytest.approx(0.0025)
            assert hit.conflicts[0].id == link.id
            assert hit.targets[0].target == db
            assert hit.targets[0].depends_on == (dependency,)
            assert hit.index_lag is not None and hit.index_lag.pending_chunks == 0
    assert sum(rank > 0 for rank in reciprocal_ranks) / len(gold) == 1.0
    assert sum(reciprocal_ranks) / len(gold) >= 0.9


class ControlledEmbedding(MockEmbeddingProvider):
    async def embed(self, request):
        vectors = tuple(
            (1.0, 0.0) if text in ("query", "semantic match") else (0.0, 1.0)
            for text in request.texts
        )
        return EmbeddingResult(vectors, request.model, 2)


@pytest.mark.anyio
async def test_rrf_combines_fts_only_and_vector_only_candidates():
    owner = uuid4()
    cipher = ChatCipher({1: b"k" * 32}, 1)
    store = InMemoryKnowledgeStore()
    provider = ControlledEmbedding(2)
    index = KnowledgeIndexingService(store, cipher, provider)
    first = await index.create_document(
        owner, KnowledgeDocumentInput(title="query", body="lexical")
    )
    second = await index.create_document(
        owner, KnowledgeDocumentInput(title="Related", body="semantic match")
    )
    await index.reindex_and_switch_space(owner, "mock", "mock", 2, provider)
    engine = HybridSearchEngine(
        store, cipher, provider, HybridSearchConfig(vector_candidate_k=1)
    )
    result = await engine.search(
        ScopedSearchGrant.for_context(owner), HybridSearchQuery(text="query")
    )
    hits = {hit.document_id: hit for hit in result.hits}
    assert (hits[first.id].fts_rank, hits[first.id].vector_rank) == (1, None)
    assert (hits[second.id].fts_rank, hits[second.id].vector_rank) == (None, 1)
    assert {hit.rrf_score for hit in hits.values()} == {1 / 61}


@pytest.mark.anyio
async def test_dedup_document_limit_and_budget_preserve_source_ids():
    owner, origin = uuid4(), uuid4()
    cipher = ChatCipher({1: b"k" * 32}, 1)
    store = InMemoryKnowledgeStore()
    index = KnowledgeIndexingService(store, cipher)
    main = await index.create_document(
        owner,
        KnowledgeDocumentInput(
            title="query",
            pinned=True,
            origin_ref=(origin,),
            body="alpha beta gamma\n\ndelta epsilon zeta\n\neta theta iota",
        ),
    )
    for body in ("alpha beta gamma", "gamma beta alpha"):
        await index.create_document(
            owner, KnowledgeDocumentInput(title="query", body=body)
        )
    engine = HybridSearchEngine(store, cipher)
    grant = ScopedSearchGrant.for_context(owner)
    result = await engine.search(grant, HybridSearchQuery(text="query"))
    assert len(result.hits) == 2 and {hit.document_id for hit in result.hits} == {
        main.id
    }
    budget = result.hits[0].token_estimate
    clipped = await engine.search(
        grant, HybridSearchQuery(text="query", max_token_budget=budget)
    )
    first = clipped.hits[0]
    assert len(clipped.hits) == 1
    assert clipped.total_tokens == budget
    assert first.source_ids == (main.id, first.chunk_id, origin)
    assert clipped.degraded and clipped.degraded_reason == "no_active_space"
    assert clipped.index_lag is not None and clipped.index_lag.pending_chunks == 5


@pytest.mark.anyio
async def test_expiration_during_query_embedding_and_disabled_fallback():
    owner = uuid4()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    later = now + timedelta(seconds=3)
    cipher = ChatCipher({1: b"k" * 32}, 1)
    store = InMemoryKnowledgeStore()
    index = KnowledgeIndexingService(store, cipher, clock=lambda: now)
    await index.create_document(
        owner,
        KnowledgeDocumentInput(
            title="expires",
            body="expires soon",
            expires_at=now + timedelta(seconds=1),
        ),
    )
    await index.reindex_and_switch_space(
        owner, "mock", "mock", 64, MockEmbeddingProvider()
    )
    grant = ScopedSearchGrant.for_context(owner, as_of=now)
    query = HybridSearchQuery(text="expires")
    provider = MockEmbeddingProvider(fail_with=EmbeddingProviderError("private text"))
    degraded = await HybridSearchEngine(
        store, cipher, provider, clock=lambda: later
    ).search(grant, query)
    assert degraded.degraded_reason == "embedding_unavailable"
    assert not degraded.hits
    assert degraded.index_lag is not None and degraded.index_lag.total_chunks == 0
    strict = HybridSearchEngine(
        store,
        cipher,
        provider,
        HybridSearchConfig(allow_fts_degraded_fallback=False),
    )
    with pytest.raises(KnowledgeUnavailable, match="embedding_unavailable"):
        await strict.search(grant, query)


@pytest.mark.anyio
async def test_empty_grant_returns_without_using_store():
    class UnusedStore(InMemoryKnowledgeStore):
        async def get_active_space(self, owner_id):
            pytest.fail("Empty grant accessed the store")

        def search_fts(self, grant, tokenized_query, limit):
            pytest.fail("Empty grant accessed FTS")

    result = await HybridSearchEngine(
        UnusedStore(), ChatCipher({1: b"k" * 32}, 1)
    ).search(
        ScopedSearchGrant.for_context(uuid4(), areas=("self",)),
        HybridSearchQuery(text="private"),
    )
    assert not result.hits and not result.degraded
