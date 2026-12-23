from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag
from pydantic import ValidationError

from pda_memory.hybrid import HybridSearchEngine, HybridSearchQuery
from pda_memory.knowledge import (
    InMemoryKnowledgeStore,
    KnowledgeDocumentInput,
    KnowledgeDocumentUpdate,
    KnowledgeIndexingService,
    ScopedSearchGrant,
    TargetDependencyInput,
    TargetInput,
    knowledge_aad,
)
from pda_memory.model import (
    KnowledgeConflict,
    KnowledgeMissing,
    KnowledgeValidationError,
    TemporaryConversationForbidden,
)
from pda_memory.tokenizer import KoreanAwareTokenizer
from pda_persistence.settings import ChatCipher
from pda_providers.embedding import EmbeddingProviderError, EmbeddingRequest
from pda_providers.mock_embedding import MockEmbeddingProvider


@pytest.fixture
def cipher():
    return ChatCipher({1: b"k" * 32}, 1)


@pytest.mark.anyio
async def test_scope_and_temporary_validation_leave_store_empty(cipher):
    store = InMemoryKnowledgeStore()
    service = KnowledgeIndexingService(store, cipher)
    owner = uuid4()
    for fields in (
        {"area": "self"},
        {"area": "infrastructure", "scope_kind": "character", "character_id": uuid4()},
        {"target_ids": (uuid4(),)},
        {"area": "infrastructure", "target_ids": (uuid4(),)},
        {"character_id": uuid4()},
        {"scope_kind": "character"},
    ):
        with pytest.raises(KnowledgeValidationError):
            await service.create_document(
                owner,
                KnowledgeDocumentInput.model_validate(
                    {"title": "Title", "body": "Body", **fields}
                ),
            )
    with pytest.raises(TemporaryConversationForbidden):
        await service.create_document(
            owner, KnowledgeDocumentInput(title="Title", body="Body"), temporary=True
        )
    assert not store.documents
    assert not store.chunks
    assert not store.fts_index
    assert not store.search_vector
    assert not store.outbox


@pytest.mark.anyio
async def test_chat_cipher_preserves_encrypted_aad_boundary(cipher):
    store = InMemoryKnowledgeStore()
    service = KnowledgeIndexingService(store, cipher)
    doc = await service.create_document(
        uuid4(),
        KnowledgeDocumentInput(
            title="개인 제목",
            body="Unique document body",
            citation="Private citation",
        ),
    )
    stored = await store.get_document(doc.owner_id, doc.id)
    (chunk,) = await store.list_chunks(doc.owner_id, doc.id)
    for ciphertext, plaintext in (
        (stored.title_ciphertext, doc.title),
        (stored.body_ciphertext, doc.body),
        (stored.citation_ciphertext, doc.citation),
        (chunk.chunk_ciphertext, doc.body),
    ):
        assert plaintext.encode() not in ciphertext
    args = ("knowledge_chunk", doc.owner_id, chunk.id, doc.area, doc.scope_kind, None)
    binding = knowledge_aad(*args)
    assert (
        cipher.decrypt(chunk.chunk_ciphertext, chunk.key_version, binding) == doc.body
    )
    with pytest.raises(InvalidTag):
        cipher.decrypt(
            chunk.chunk_ciphertext,
            chunk.key_version,
            knowledge_aad(
                "knowledge_chunk",
                doc.owner_id,
                chunk.id,
                "external",
                doc.scope_kind,
                None,
            ),
        )
    tampered = chunk.chunk_ciphertext[:-1] + bytes((chunk.chunk_ciphertext[-1] ^ 1,))
    with pytest.raises(InvalidTag):
        cipher.decrypt(tampered, chunk.key_version, binding)


@pytest.mark.anyio
async def test_metadata_and_partial_edit_reuse_existing_index(cipher):
    store = InMemoryKnowledgeStore()
    provider = MockEmbeddingProvider()
    service = KnowledgeIndexingService(store, cipher, provider)
    owner = uuid4()
    space = await service.reindex_and_switch_space(owner, "mock", "mock", 64, provider)
    doc = await service.create_document(
        owner,
        KnowledgeDocumentInput(
            title="Runbook",
            body="First paragraph\n\nSecond paragraph\n\nThird paragraph",
        ),
    )
    assert provider.call_count == 1
    first, middle, last = await store.list_chunks(owner, doc.id)
    original_fts = store.fts_index["knowledge"][first.id]
    saved = await service.update_document(
        owner,
        doc.id,
        KnowledgeDocumentUpdate(
            citation="Updated reference",
            confidence=0.9,
            expected_version=doc.version,
        ),
    )
    assert provider.call_count == 1
    assert store.fts_index["knowledge"][first.id] is original_fts
    await service.update_document(
        owner,
        doc.id,
        KnowledgeDocumentUpdate(
            body="First paragraph\n\nRevised paragraph\n\nThird paragraph",
            expected_version=saved.version,
        ),
    )
    assert provider.call_count == 2
    assert provider.recorded_texts[-1] == ("Revised paragraph",)
    new_first, new_middle, new_last = await store.list_chunks(owner, doc.id)
    assert (new_first, new_last) == (first, last)
    assert middle.id != new_middle.id
    assert await store.get_vector(doc.area, space.id, middle.id) is None


@pytest.mark.anyio
@pytest.mark.parametrize("expired", [False, True])
async def test_unchanged_document_becomes_vector_searchable_when_activated(
    cipher, expired
):
    store = InMemoryKnowledgeStore()
    now = datetime.now(UTC)
    service = KnowledgeIndexingService(store, cipher, clock=lambda: now)
    owner = uuid4()
    doc = await service.create_document(
        owner,
        KnowledgeDocumentInput(
            title="Runbook",
            body="Recovery procedure",
            status="active" if expired else "pending_review",
            expires_at=now + timedelta(days=1) if expired else None,
        ),
    )
    now += timedelta(days=2)
    space = await service.reindex_and_switch_space(
        owner, "mock", "mock", 64, MockEmbeddingProvider()
    )
    grant = ScopedSearchGrant.for_context(owner, as_of=now)
    query = (1.0,) * 64
    assert not await store.search_vectors(grant, space.id, query, 64, 10)

    updated = await service.update_document(
        owner,
        doc.id,
        KnowledgeDocumentUpdate(status="active", expires_at=now + timedelta(days=1)),
    )

    assert updated.content_hash == doc.content_hash
    (hit,) = await store.search_vectors(grant, space.id, query, 64, 10)
    assert hit.document_id == doc.id


class SingleItemMock(MockEmbeddingProvider):
    def capabilities(self):
        return replace(super().capabilities(), max_batch_size=1)


@pytest.mark.anyio
async def test_reindex_failure_preserves_active_space_and_success_retires_it(cipher):
    store = InMemoryKnowledgeStore()
    service = KnowledgeIndexingService(store, cipher)
    owner = uuid4()
    await service.create_document(
        owner, KnowledgeDocumentInput(title="Doc", body="First\n\nSecond")
    )
    previous = await service.reindex_and_switch_space(
        owner, "mock", "mock", 64, MockEmbeddingProvider()
    )
    provider = SingleItemMock(
        16, fail_with=EmbeddingProviderError("private text"), fail_on_call=2
    )
    failed = await service.reindex_and_switch_space(owner, "mock", "mock", 16, provider)
    assert failed.state == "failed" and failed.indexed_chunks == 1
    assert failed.last_error == "Embedding index build failed"
    assert await store.get_active_space(owner) == previous
    assert not any(space_id == failed.id for _, space_id in store.search_vector)
    mismatch = await service.reindex_and_switch_space(
        owner,
        "mock",
        "mock",
        16,
        MockEmbeddingProvider(16, override_dimensions=8),
    )
    assert mismatch.state == "failed"
    assert await store.get_active_space(owner) == previous

    active = await service.reindex_and_switch_space(
        owner, "mock", "mock", 16, MockEmbeddingProvider(16)
    )
    assert active.state == "active"
    assert active.total_chunks == active.indexed_chunks == 2
    assert store.embedding_spaces[previous.id].state == "retired"
    grant = ScopedSearchGrant.for_context(owner)
    assert not await store.search_vectors(grant, previous.id, (1.0,) * 64, 64, 10)
    hits = await store.search_vectors(grant, active.id, (1.0,) * 16, 16, 10)
    assert len(hits) == 2 and {hit.space_id for hit in hits} == {active.id}


@pytest.mark.anyio
async def test_reindex_catches_up_document_written_during_embedding(cipher):
    store = InMemoryKnowledgeStore()
    service = KnowledgeIndexingService(store, cipher)
    owner = uuid4()
    original = await service.create_document(
        owner, KnowledgeDocumentInput(title="Runbook", body="Original procedure")
    )
    previous = await service.reindex_and_switch_space(
        owner, "mock", "mock", 64, MockEmbeddingProvider()
    )
    document_ids = {original.id}

    class ConcurrentWriteProvider(MockEmbeddingProvider):
        async def embed(self, request: EmbeddingRequest):
            result = await super().embed(request)
            if self.call_count <= 2:
                assert await store.get_active_space(owner) == previous
                added = await service.create_document(
                    owner,
                    KnowledgeDocumentInput(
                        title="Update", body=f"Procedure {self.call_count}"
                    ),
                )
                document_ids.add(added.id)
            return result

    active = await service.reindex_and_switch_space(
        owner, "mock", "mock", 16, ConcurrentWriteProvider(16)
    )

    assert active.state == "active"
    assert await store.get_active_space(owner) == active
    assert active.indexed_chunks == active.total_chunks == 3
    grant = ScopedSearchGrant.for_context(owner)
    hits = await store.search_vectors(grant, active.id, (1.0,) * 16, 16, 10)
    assert {hit.document_id for hit in hits} == document_ids


@pytest.mark.anyio
async def test_delete_clears_originals_and_derived_rows_and_emits_once(cipher):
    store = InMemoryKnowledgeStore()
    provider = MockEmbeddingProvider()
    index = KnowledgeIndexingService(store, cipher, provider)
    owner = uuid4()
    space = await index.reindex_and_switch_space(owner, "mock", "mock", 64, provider)
    doc = await index.create_document(
        owner, KnowledgeDocumentInput(title="PostgreSQL", body="backup")
    )
    (chunk,) = await store.list_chunks(owner, doc.id)
    deleted = await index.delete_document(owner, doc.id, doc.version)
    assert await index.delete_document(owner, doc.id, doc.version) == deleted
    assert store.tombstones[doc.id] == deleted
    assert store.tombstones[chunk.id].entity_type == "knowledge_chunk"
    assert {event.entity_id for event in store.outbox} == {doc.id, chunk.id}
    assert len(store.outbox) == 2
    assert not store.documents and not store.chunks
    assert not any(store.fts_index.values()) and not any(store.search_vector.values())
    grant = ScopedSearchGrant.for_context(owner)
    assert not await store.search_fts(
        grant, KoreanAwareTokenizer().parse_query("backup"), 10
    )
    assert not await store.search_vectors(grant, space.id, (1.0,) * 64, 64, 10)


@pytest.mark.anyio
async def test_target_inventory_and_dependencies_are_owner_scoped():
    store = InMemoryKnowledgeStore()
    owner = uuid4()
    host = await store.create_target(owner, TargetInput(kind="host", name="build-host"))
    service = await store.create_target(
        owner, TargetInput(kind="service", name="PostgreSQL")
    )
    with pytest.raises(ValidationError):
        TargetDependencyInput(from_target_id=host.id, to_target_id=host.id)
    data = TargetDependencyInput(
        from_target_id=service.id, to_target_id=host.id, kind="hosted_on"
    )
    dependency = await store.create_target_dependency(owner, data)
    assert await store.create_target_dependency(owner, data) == dependency
    assert await store.list_dependencies_for_targets(owner, (host.id,)) == (dependency,)
    assert await store.list_targets(owner) == (host, service)
    with pytest.raises(KnowledgeMissing):
        await store.create_target_dependency(uuid4(), data)
    assert not await store.list_dependencies_for_targets(uuid4(), (host.id,))
    await store.delete_target(owner, host.id)
    assert await store.list_targets(owner) == (service,)
    assert not await store.list_dependencies_for_targets(owner, (service.id,))


@pytest.mark.anyio
async def test_reindex_skips_deleted_chunks_and_rejects_concurrent_build(cipher):
    store = InMemoryKnowledgeStore()
    service = KnowledgeIndexingService(store, cipher)
    owner = uuid4()
    first = await service.create_document(
        owner, KnowledgeDocumentInput(title="First", body="Keep this")
    )
    second = await service.create_document(
        owner, KnowledgeDocumentInput(title="Second", body="Delete this")
    )

    class EditingProvider(SingleItemMock):
        async def embed(self, request):
            if self.call_count == 0:
                with pytest.raises(KnowledgeConflict):
                    await service.reindex_and_switch_space(
                        owner, "mock", "mock", 64, self
                    )
                await service.delete_document(owner, second.id)
            return await super().embed(request)

    provider = EditingProvider()
    active = await service.reindex_and_switch_space(owner, "mock", "mock", 64, provider)
    assert provider.recorded_texts == [(first.body,)]
    assert (
        active.state == "active" and active.indexed_chunks == active.total_chunks == 1
    )


@pytest.mark.anyio
async def test_incremental_writes_use_the_successfully_switched_provider(cipher):
    store = InMemoryKnowledgeStore()
    previous = MockEmbeddingProvider()
    service = KnowledgeIndexingService(store, cipher, previous)
    owner = uuid4()
    await service.reindex_and_switch_space(owner, "mock", "mock", 64, previous)
    doc = await service.create_document(
        owner, KnowledgeDocumentInput(title="Runbook", body="Original paragraph")
    )

    class NewModelMock(MockEmbeddingProvider):
        def capabilities(self):
            return replace(super().capabilities(), model="new-model")

        async def embed(self, request):
            assert request.model == "new-model"
            result = await super().embed(replace(request, model="mock"))
            return replace(result, model="new-model")

    replacement = NewModelMock(16)
    space = await service.reindex_and_switch_space(
        owner, "mock", "new-model", 16, replacement
    )
    await service.update_document(
        owner, doc.id, KnowledgeDocumentUpdate(body="Replacement paragraph")
    )
    assert replacement.recorded_texts == [
        ("Original paragraph",),
        ("Replacement paragraph",),
    ]
    (chunk,) = await store.list_chunks(owner, doc.id)
    vector = await store.get_vector(doc.area, space.id, chunk.id)
    assert vector is not None and len(vector) == 16

    engine = HybridSearchEngine(
        store, cipher, provider_for_space=service.provider_for_space
    )
    result = await engine.search(
        ScopedSearchGrant.for_context(owner), HybridSearchQuery(text="replacement")
    )
    assert not result.degraded and result.embedding_space_id == space.id
    assert result.hits[0].vector_rank == 1
