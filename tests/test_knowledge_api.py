from types import SimpleNamespace
from uuid import UUID, uuid4

import anyio
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_memory.hybrid import HybridSearchEngine
from pda_memory.knowledge import (
    EmbeddingSpace,
    InMemoryKnowledgeStore,
    KnowledgeDocumentInput,
    KnowledgeIndexingService,
)
from pda_persistence.chat import ChatMissing
from pda_persistence.settings import ChatCipher
from pda_providers.embedding import EmbeddingRequest, EmbeddingResult
from pda_providers.mock_embedding import MockEmbeddingProvider

BASE = "/api/v1/knowledge"
ORIGIN = "http://testserver"
DOCUMENT = {"title": "Notes", "body": "Nimbus is the backyard weather station."}


class Characters:
    def __init__(self, owner_id: UUID) -> None:
        self.ids = {owner_id: (uuid4(), uuid4()), uuid4(): (uuid4(),)}

    async def active(self, owner_id: UUID):
        return SimpleNamespace(id=self.ids[owner_id][0])

    async def get(self, owner_id: UUID, character_id: UUID):
        if character_id not in self.ids.get(owner_id, ()):
            raise ChatMissing
        return SimpleNamespace(id=character_id)


@pytest.fixture
def knowledge():
    owner_id = uuid4()
    characters = Characters(owner_id)
    cipher = ChatCipher({1: b"k" * 32}, 1)
    store = InMemoryKnowledgeStore()
    provider = MockEmbeddingProvider(16)
    service = KnowledgeIndexingService(store, cipher, provider)

    async def authorize(_request: Request) -> UUID:
        return owner_id

    async def resolve(_owner: UUID, _dimensions: int, _space: EmbeddingSpace | None):
        return provider

    app = create_app(
        authorize=authorize,
        origin=ORIGIN,
        knowledge_service=service,
        hybrid_search=HybridSearchEngine(
            store, cipher, provider_for_space=service.provider_for_space
        ),
        embedding_provider_resolver=resolve,
    )
    app.state.characters = characters
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        yield client, characters, owner_id, provider


def api(client, method, path, status=200, **kwargs):
    response = client.request(method, BASE + path, **kwargs)
    assert response.status_code == status, response.text
    assert response.headers["Cache-Control"] == "no-store"
    payload = response.json()
    if status >= 400:
        assert set(payload) == {"code", "message", "trace_id"}
        assert payload["trace_id"] == response.headers["X-Trace-Id"]
    return payload


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/documents"),
        ("GET", "/documents"),
        ("GET", "/documents/{id}"),
        ("PATCH", "/documents/{id}"),
        ("DELETE", "/documents/{id}"),
        ("POST", "/documents/{id}/conflicts"),
        ("GET", "/documents/{id}/conflicts"),
        ("POST", "/search"),
        ("GET", "/index-status"),
        ("POST", "/embedding-spaces/reindex"),
        ("GET", "/targets"),
        ("POST", "/targets"),
        ("DELETE", "/targets/{id}"),
        ("POST", "/targets/{id}/dependencies"),
        ("GET", "/targets/{id}/dependencies"),
    ],
)
def test_knowledge_endpoints_require_session(method, path):
    with TestClient(create_app()) as client:
        api(client, method, path.format(id=uuid4()), 401)


def test_knowledge_mutations_require_origin(knowledge):
    client, *_ = knowledge
    api(
        client,
        "POST",
        "/documents",
        403,
        json=DOCUMENT,
        headers={"Origin": "https://invalid"},
    )


def test_document_crud_index_and_version_conflict(knowledge):
    client, *_ = knowledge
    api(client, "POST", "/documents", 422, json={**DOCUMENT, "temporary": True})
    api(client, "POST", "/documents", 422, json={**DOCUMENT, "owner_id": str(uuid4())})
    created = api(client, "POST", "/documents", 201, json=DOCUMENT)
    doc = created["document"]
    assert doc["version"] == 1
    assert created["index_lag"]["total_chunks"] == 1
    path = f"/documents/{doc['id']}"
    assert api(client, "GET", path)["document"]["body"] == DOCUMENT["body"]
    assert api(client, "GET", "/documents")["items"][0]["id"] == doc["id"]
    before = api(client, "POST", "/search", json={"query": "Nimbus"})
    assert before["degraded"]
    assert before["hits"][0]["document_id"] == doc["id"]

    updated = api(
        client, "PATCH", path, json={"expected_version": 1, "citation": "Field notes"}
    )
    assert updated["version"] == 2 and updated["body"] == DOCUMENT["body"]
    assert api(client, "GET", path)["provenance"]["citation"] == "Field notes"
    after = api(client, "POST", "/search", json={"query": "Nimbus"})
    assert after["hits"][0]["chunk_id"] == before["hits"][0]["chunk_id"]
    api(client, "PATCH", path, 409, json={"expected_version": 1, "title": "Stale"})
    api(client, "DELETE", path, 409, params={"expected_version": 1})
    tombstone = api(client, "DELETE", path, params={"expected_version": 2})
    assert tombstone["entity_id"] == doc["id"]
    assert not api(client, "POST", "/search", json={"query": "Nimbus"})["hits"]
    api(client, "GET", path, 404)


def test_search_document_ids_narrow_candidates_without_expanding_scope(knowledge):
    client, characters, owner_id, _ = knowledge
    active, other = characters.ids[owner_id]
    allowed = api(client, "POST", "/documents", 201, json=DOCUMENT)["document"]
    stronger = api(
        client,
        "POST",
        "/documents",
        201,
        json={"title": "Nimbus", "body": "Nimbus"},
    )["document"]
    private = api(
        client,
        "POST",
        "/documents",
        201,
        json={**DOCUMENT, "scope_kind": "character", "character_id": str(other)},
    )["document"]
    foreign_owner = next(owner for owner in characters.ids if owner != owner_id)
    foreign = anyio.run(
        client.app.state.knowledge_service.create_document,
        foreign_owner,
        KnowledgeDocumentInput.model_validate(DOCUMENT),
    )
    external = api(
        client,
        "POST",
        "/documents",
        201,
        json={**DOCUMENT, "area": "external"},
    )["document"]
    search = {"query": "Nimbus", "max_results": 1, "document_ids": [allowed["id"]]}
    result = api(client, "POST", "/search", json=search)
    assert [hit["document_id"] for hit in result["hits"]] == [allowed["id"]]
    assert result["hits"][0]["fts_rank"] == 1
    assert not api(client, "POST", "/search", json={**search, "document_ids": []})[
        "hits"
    ]
    assert not api(
        client,
        "POST",
        "/search",
        json={
            **search,
            "character_id": str(active),
            "document_ids": [private["id"], str(foreign.id)],
        },
    )["hits"]
    assert not api(
        client,
        "POST",
        "/search",
        json={
            **search,
            "areas": ["knowledge"],
            "document_ids": [external["id"]],
        },
    )["hits"]
    assert [
        hit["document_id"]
        for hit in api(
            client,
            "POST",
            "/search",
            json={
                **search,
                "document_ids": [stronger["id"]],
            },
        )["hits"]
    ] == [stronger["id"]]


@pytest.mark.parametrize("document_ids", [["invalid-uuid"], [str(uuid4())] * 201])
def test_search_rejects_invalid_or_oversized_document_id_filters(
    knowledge, document_ids
):
    client, *_ = knowledge
    api(
        client,
        "POST",
        "/search",
        422,
        json={"query": "Nimbus", "document_ids": document_ids},
    )


@pytest.mark.parametrize("source_kind", ["conversation", "manual"])
def test_document_responses_withhold_unverified_conversation_sources(
    knowledge, source_kind
):
    client, _, owner_id, _ = knowledge
    origin = str(uuid4())
    citation = "Private conversation excerpt"
    data = {
        **DOCUMENT,
        "source_kind": source_kind,
        "origin_ref": [origin],
        "citation": citation,
        "source_time": "2026-01-01T00:00:00Z",
        "fact_kind": "inferred",
        "confidence": 0.6,
    }
    created = api(client, "POST", "/documents", 201, json=data)["document"]
    expected_origins = [] if source_kind == "conversation" else [origin]
    expected_citation = "" if source_kind == "conversation" else citation
    assert created["origin_ref"] == expected_origins
    assert created["citation"] == expected_citation
    document_id = created["id"]
    detail = api(client, "GET", f"/documents/{document_id}")
    assert detail["document"]["origin_ref"] == expected_origins
    assert (
        detail["document"]["citation"]
        == detail["provenance"]["citation"]
        == expected_citation
    )
    assert detail["provenance"]["source_ids"] == [document_id, *expected_origins]
    listed = api(client, "GET", "/documents")["items"][0]
    assert listed["origin_ref"] == expected_origins
    assert listed["source_kind"] == source_kind
    assert listed["source_time"] == "2026-01-01T00:00:00Z"
    assert listed["fact_kind"] == "inferred" and listed["confidence"] == 0.6
    updated = api(
        client,
        "PATCH",
        f"/documents/{document_id}",
        json={"expected_version": 1, "pinned": True},
    )
    assert updated["origin_ref"] == expected_origins
    assert updated["citation"] == expected_citation
    hit = api(client, "POST", "/search", json={"query": "Nimbus"})["hits"][0]
    assert hit["document_id"] == document_id
    assert hit["provenance"]["citation"] == expected_citation
    assert hit["source_ids"] == [document_id, hit["chunk_id"], *expected_origins]
    original = anyio.run(
        client.app.state.knowledge_service.get_document, owner_id, UUID(document_id)
    )
    assert original.origin_ref == (UUID(origin),)
    assert original.citation == citation


def test_list_can_include_expired_documents(knowledge):
    client, *_ = knowledge
    expired = api(
        client,
        "POST",
        "/documents",
        201,
        json={**DOCUMENT, "expires_at": "2000-01-01T00:00:00Z"},
    )["document"]
    assert not api(client, "GET", "/documents")["items"]
    result = api(client, "GET", "/documents", params={"include_expired": True})
    assert [item["id"] for item in result["items"]] == [expired["id"]]


def test_character_scope_is_verified_before_search_and_detail(knowledge):
    client, characters, owner_id, _ = knowledge
    active, other = characters.ids[owner_id]
    (foreign,) = next(ids for owner, ids in characters.ids.items() if owner != owner_id)
    document = api(
        client,
        "POST",
        "/documents",
        201,
        json={**DOCUMENT, "scope_kind": "character", "area": "self"},
    )["document"]
    assert document["character_id"] == str(active)
    search = {"query": "Nimbus", "areas": ["self"], "scope_mode": "character_only"}
    assert len(api(client, "POST", "/search", json=search)["hits"]) == 1
    assert not api(
        client, "POST", "/search", json={**search, "character_id": str(other)}
    )["hits"]
    for bad in (foreign, uuid4()):
        api(client, "POST", "/search", 404, json={**search, "character_id": str(bad)})
        api(
            client,
            "POST",
            "/documents",
            404,
            json={**DOCUMENT, "scope_kind": "character", "character_id": str(bad)},
        )
    api(
        client,
        "GET",
        f"/documents/{document['id']}",
        404,
        params={"character_id": str(other)},
    )


def test_search_returns_infrastructure_dependencies_and_conflict_provenance(knowledge):
    client, *_ = knowledge
    host = api(client, "POST", "/targets", 201, json={"kind": "host", "name": "Nimbus"})
    db = api(
        client, "POST", "/targets", 201, json={"kind": "database", "name": "Weather DB"}
    )
    dependency_path = f"/targets/{host['id']}/dependencies"
    edge = api(client, "POST", dependency_path, 201, json={"to_target_id": db["id"]})
    assert api(client, "GET", dependency_path)["items"] == [edge]
    assert len(api(client, "GET", "/targets")["items"]) == 2

    doc = api(
        client,
        "POST",
        "/documents",
        201,
        json={**DOCUMENT, "area": "infrastructure", "target_ids": [host["id"]]},
    )["document"]
    other = api(
        client,
        "POST",
        "/documents",
        201,
        json={"title": "Different notes", "body": "Nimbus reports river levels."},
    )["document"]
    path = f"/documents/{doc['id']}/conflicts"
    link = api(
        client,
        "POST",
        path,
        201,
        json={
            "kind": "contradicts",
            "to_document_id": other["id"],
            "note": "Different readings",
        },
    )
    assert api(client, "GET", path)["items"] == [link]
    result = api(client, "POST", "/search", json={"query": "Nimbus"})
    hit = next(hit for hit in result["hits"] if hit["document_id"] == doc["id"])
    assert hit["source_ids"] == [doc["id"], hit["chunk_id"], host["id"]]
    assert hit["targets"][0]["target"]["id"] == host["id"]
    assert hit["targets"][0]["depends_on"] == [edge]
    assert hit["conflicts"][0]["other_document_id"] == other["id"]
    filtered = api(
        client,
        "GET",
        "/documents",
        params={"target_id": host["id"], "area": "infrastructure"},
    )
    assert [item["id"] for item in filtered["items"]] == [doc["id"]]
    assert api(client, "DELETE", f"/targets/{host['id']}")["entity_id"] == host["id"]
    api(client, "GET", dependency_path, 404)


def test_reindex_status_and_failed_dimension_preserve_active_space(knowledge):
    client, _, _, provider = knowledge
    api(client, "POST", "/documents", 201, json=DOCUMENT)
    assert api(client, "GET", "/index-status")["space_id"] is None
    path = "/embedding-spaces/reindex"
    space = api(client, "POST", path, json={"dimensions": 16})
    assert space["state"] == "active"
    assert api(client, "GET", "/index-status") == {
        "space_id": space["id"],
        "indexed_chunks": 1,
        "total_chunks": 1,
        "pending_chunks": 0,
    }
    indexed = api(client, "POST", "/search", json={"query": "Nimbus"})
    assert not indexed["degraded"] and indexed["hits"][0]["vector_rank"] == 1
    api(client, "POST", path, 422, json={"dimensions": 8})
    provider.override_dimensions = 8
    api(client, "POST", path, 422, json={"dimensions": 16})
    assert api(client, "GET", "/index-status")["space_id"] == space["id"]


def test_reindex_requires_embedding_provider(knowledge):
    client, *_ = knowledge

    async def unavailable(
        _owner: UUID, _dimensions: int, _space: EmbeddingSpace | None
    ):
        return None

    client.app.state.embedding_provider_resolver = unavailable
    api(client, "POST", "/embedding-spaces/reindex", 503, json={"dimensions": 16})


def test_reindex_conflicts_with_build_in_progress(knowledge):
    client, *_ = knowledge
    api(client, "POST", "/documents", 201, json=DOCUMENT)
    path = "/embedding-spaces/reindex"

    class ConcurrentBuildProvider(MockEmbeddingProvider):
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResult:
            await anyio.to_thread.run_sync(
                lambda: api(client, "POST", path, 409, json={"dimensions": 16})
            )
            return await super().embed(request)

    async def resolve(_owner: UUID, _dimensions: int, _space: EmbeddingSpace | None):
        return ConcurrentBuildProvider(16)

    client.app.state.embedding_provider_resolver = resolve
    assert api(client, "POST", path, json={"dimensions": 16})["state"] == "active"
