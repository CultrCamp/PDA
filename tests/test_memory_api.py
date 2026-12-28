from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_memory import InMemoryMemoryStore, MemoryEngine
from pda_persistence.chat import ChatMissing

ORIGIN = "http://testserver"


class _Characters:
    def __init__(self, character_id: UUID, *other_ids: UUID) -> None:
        self.character_id = character_id
        self.allowed_ids = {character_id, *other_ids}

    async def active(self, owner_id: UUID):
        return SimpleNamespace(id=self.character_id)

    async def get(self, owner_id: UUID, character_id: UUID):
        if character_id not in self.allowed_ids:
            raise ChatMissing()
        return SimpleNamespace(id=character_id)


def _client():
    owner_id = uuid4()
    character_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.memory = MemoryEngine(InMemoryMemoryStore())
    app.state.characters = _Characters(character_id)
    return TestClient(app, base_url=ORIGIN), owner_id, character_id


def test_memory_endpoints_require_authentication() -> None:
    with TestClient(create_app()) as client:
        assert client.get("/api/v1/memories").status_code == 401
        assert client.get("/api/v1/memories/export").status_code == 401


def test_memory_crud_search_pin_delete_history_and_export() -> None:
    client, _owner, character_id = _client()
    headers = {"Origin": ORIGIN}
    with client:
        created = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "type": "semantic",
                "area": "personal",
                "scope_kind": "owner_shared",
                "content": "User prefers synthetic tea.",
                "fact_kind": "explicit",
                "confidence": 0.9,
                "importance": 0.7,
            },
        )
        assert created.status_code == 201, created.text
        memory = created.json()
        assert memory["version"] == 1
        assert memory["scope_kind"] == "owner_shared"
        assert memory["sources"][0]["source_kind"] == "manual"

        character = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "type": "relational",
                "area": "self",
                "scope_kind": "character",
                "content": "Character likes quiet evenings.",
                "fact_kind": "explicit",
                "confidence": 0.8,
                "importance": 0.5,
            },
        )
        assert character.status_code == 201, character.text
        assert character.json()["character_id"] == str(character_id)

        listing = client.get("/api/v1/memories")
        assert listing.status_code == 200
        contents = {item["content"] for item in listing.json()["items"]}
        assert contents == {
            "User prefers synthetic tea.",
            "Character likes quiet evenings.",
        }
        filtered = client.get("/api/v1/memories?type=relational&scope=character")
        assert [item["content"] for item in filtered.json()["items"]] == [
            "Character likes quiet evenings."
        ]

        updated = client.patch(
            f"/api/v1/memories/{memory['id']}",
            headers=headers,
            json={
                "expected_version": 1,
                "content": "User prefers synthetic green tea.",
                "fact_kind": "explicit",
                "confidence": 0.95,
                "importance": 0.8,
                "layer": "long_term",
                "reason": "refined",
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["version"] == 2
        assert updated.json()["pinned"] is False

        pinned = client.post(
            f"/api/v1/memories/{memory['id']}/pin",
            headers=headers,
            json={"expected_version": 2, "pinned": True},
        )
        assert pinned.status_code == 200
        assert pinned.json()["pinned"] is True
        assert pinned.json()["version"] == 3

        conflict = client.post(
            f"/api/v1/memories/{memory['id']}/pin",
            headers=headers,
            json={"expected_version": 2, "pinned": False},
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "memory_version_conflict"

        history = client.get(f"/api/v1/memories/{memory['id']}/history")
        assert history.status_code == 200
        assert [item["reason"] for item in history.json()["items"]] == [
            "synthetic",
            "refined",
        ] or len(history.json()["items"]) == 2

        deleted = client.delete(
            f"/api/v1/memories/{memory['id']}?expected_version=3",
            headers=headers,
        )
        assert deleted.status_code == 200
        assert deleted.json()["status"] == "deleted"
        after = client.get("/api/v1/memories")
        assert [item["content"] for item in after.json()["items"]] == [
            "Character likes quiet evenings."
        ]
        exported = client.get("/api/v1/memories/export")
        assert exported.status_code == 200
        assert len(exported.json()["tombstones"]) == 1
        assert len(exported.json()["memories"]) == 1
        assert all(item["id"] != memory["id"] for item in exported.json()["memories"])
        assert all(
            item["memory_id"] != memory["id"] for item in exported.json()["revisions"]
        )

        missing = client.get(f"/api/v1/memories/{uuid4()}")
        assert missing.status_code == 404


def test_memory_list_filters_by_character_id_and_rejects_unknown_character() -> None:
    client, _owner, character_id = _client()
    headers = {"Origin": ORIGIN}
    with client:
        client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "type": "semantic",
                "area": "personal",
                "scope_kind": "owner_shared",
                "content": "Shared note.",
            },
        )
        client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "type": "relational",
                "area": "self",
                "scope_kind": "character",
                "content": "Character note.",
            },
        )
        character_only = client.get(f"/api/v1/memories?character_id={character_id}")
        assert character_only.status_code == 200
        assert [item["content"] for item in character_only.json()["items"]] == [
            "Character note."
        ]
        shared_only = client.get("/api/v1/memories?scope=owner_shared")
        assert [item["content"] for item in shared_only.json()["items"]] == [
            "Shared note."
        ]
        unknown = client.get(f"/api/v1/memories?character_id={uuid4()}")
        assert unknown.status_code == 404
        assert unknown.json()["code"] == "memory_missing"


def test_memory_create_rejects_invalid_scope_and_type() -> None:
    client, _owner, _character = _client()
    with client:
        invalid = client.post(
            "/api/v1/memories",
            headers={"Origin": ORIGIN},
            json={
                "type": "episodic",
                "area": "personal",
                "scope_kind": "owner_shared",
                "content": "invalid shared episodic",
            },
        )
        assert invalid.status_code == 409
        assert invalid.json()["code"] == "character_memory_required"
        bad_enum = client.post(
            "/api/v1/memories",
            headers={"Origin": ORIGIN},
            json={"type": "unknown", "area": "personal", "content": "x"},
        )
        assert bad_enum.status_code == 422


def test_memory_create_rejects_unknown_character_without_writing() -> None:
    client, _owner, _character = _client()
    with client:
        response = client.post(
            "/api/v1/memories",
            headers={"Origin": ORIGIN},
            json={
                "type": "episodic",
                "area": "personal",
                "scope_kind": "character",
                "character_id": str(uuid4()),
                "content": "Synthetic experience in an unowned character.",
            },
        )
        assert response.status_code == 404
        assert client.get("/api/v1/memories").json()["items"] == []


def test_other_character_memory_ids_require_explicit_owned_context() -> None:
    client, _owner, active = _client()
    other = uuid4()
    client.app.state.characters = _Characters(active, other)
    headers = {"Origin": ORIGIN}
    with client:
        created = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "type": "episodic",
                "area": "personal",
                "scope_kind": "character",
                "character_id": str(other),
                "content": "Synthetic character B experience.",
            },
        )
        assert created.status_code == 201, created.text
        memory = created.json()
        path = f"/api/v1/memories/{memory['id']}"
        for suffix in ("", "/history", "/links"):
            assert client.get(path + suffix).status_code == 404
        assert (
            client.post(
                path + "/pin",
                headers=headers,
                json={"expected_version": 1, "pinned": True},
            ).status_code
            == 404
        )
        assert (
            client.patch(
                path,
                headers=headers,
                json={
                    "expected_version": 1,
                    "content": "Forged edit.",
                    "fact_kind": "explicit",
                    "confidence": 0.8,
                    "importance": 0.5,
                    "layer": "long_term",
                },
            ).status_code
            == 404
        )
        assert (
            client.delete(path + "?expected_version=1", headers=headers).status_code
            == 404
        )
        assert client.get(path + "?scope=owner_shared").status_code == 404
        assert client.get(path + f"?character_id={uuid4()}").status_code == 404
        explicit = client.get(path + f"?character_id={other}")
        assert explicit.status_code == 200
        assert explicit.json()["content"] == "Synthetic character B experience."
        assert client.get(path + f"/history?character_id={other}").status_code == 200
        assert (
            client.post(
                path + f"/pin?character_id={other}",
                headers=headers,
                json={"expected_version": 1, "pinned": True},
            ).json()["version"]
            == 2
        )


def test_shared_fact_provenance_does_not_expose_other_character_conversation() -> None:
    import asyncio
    from datetime import UTC, datetime

    from pda_memory import MemoryProposal, MemorySource

    client, owner, active = _client()
    other = uuid4()
    client.app.state.characters = _Characters(active, other)
    source = MemorySource(
        source_kind="conversation",
        source_character_id=other,
        conversation_id=uuid4(),
        turn_id=uuid4(),
        message_id=uuid4(),
        citation_label="Synthetic private conversation excerpt",
        source_time=datetime(2026, 12, 25, tzinfo=UTC),
    )
    outcome = asyncio.run(
        client.app.state.memory.apply(
            owner,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content="Synthetic shared preference",
                sources=(source,),
                fact_kind="inferred",
            ),
            actor="user",
        )
    )
    memory_id = str(outcome.memory.id)

    class SourceChat:
        async def conversation(self, owner_id, conversation_id):
            assert owner_id == owner
            assert conversation_id == source.conversation_id
            return SimpleNamespace(character_id=other, ephemeral=False, status="open")

    client.app.state.chat = SourceChat()
    with client:
        responses = (
            client.get("/api/v1/memories").json()["items"],
            [client.get(f"/api/v1/memories/{memory_id}").json()],
            client.get(f"/api/v1/memories/{memory_id}/history").json()["items"],
        )
        for records in responses:
            assert len(records) == 1
            record = records[0]
            assert record["fact_kind"] == "inferred"
            provenance = record["sources"][0]
            assert provenance["source_character_id"] == str(other)
            assert provenance["source_time"] == "2026-12-25T00:00:00Z"
            assert provenance["conversation_id"] is None
            assert provenance["turn_id"] is None
            assert provenance["message_id"] is None
            assert provenance["citation_label"] == ""
        client.app.state.characters = _Characters(other, active)
        original = client.get(f"/api/v1/memories/{memory_id}").json()["sources"][0]
        assert original["conversation_id"] == str(source.conversation_id)
        assert original["citation_label"] == source.citation_label


def test_memory_export_respects_selected_scope_and_deletion_boundary() -> None:
    client, _owner, active = _client()
    other = uuid4()
    client.app.state.characters = _Characters(active, other)
    headers = {"Origin": ORIGIN}
    with client:
        shared = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "type": "semantic",
                "area": "personal",
                "content": "Shared synthetic fact",
            },
        ).json()
        private = client.post(
            "/api/v1/memories",
            headers=headers,
            json={
                "type": "episodic",
                "area": "personal",
                "scope_kind": "character",
                "character_id": str(other),
                "content": "Other synthetic experience",
            },
        ).json()
        exported = client.get("/api/v1/memories/export").json()
        assert [item["id"] for item in exported["memories"]] == [shared["id"]]
        assert all(item["memory_id"] == shared["id"] for item in exported["revisions"])
        selected = client.get(f"/api/v1/memories/export?character_id={other}").json()
        assert [item["id"] for item in selected["memories"]] == [private["id"]]
        deleted = client.delete(
            f"/api/v1/memories/{private['id']}?character_id={other}&expected_version=1",
            headers=headers,
        )
        assert deleted.status_code == 200
        assert client.get("/api/v1/memories/export").json()["tombstones"] == []
        selected = client.get(f"/api/v1/memories/export?character_id={other}").json()
        assert [item["entity_id"] for item in selected["tombstones"]] == [private["id"]]
        assert selected["revisions"] == []
        assert (
            client.get(f"/api/v1/memories/export?character_id={uuid4()}").status_code
            == 404
        )


def test_source_character_label_cannot_authorize_another_conversation() -> None:
    import asyncio

    from pda_memory import MemoryProposal, MemorySource

    client, owner, active = _client()
    other = uuid4()

    class SourceChat:
        async def conversation(self, owner_id, conversation_id):
            assert owner_id == owner
            return SimpleNamespace(character_id=other, ephemeral=False, status="open")

    client.app.state.chat = SourceChat()
    outcome = asyncio.run(
        client.app.state.memory.apply(
            owner,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content="Synthetic shared fact",
                sources=(
                    MemorySource(
                        source_kind="conversation",
                        source_character_id=active,
                        conversation_id=uuid4(),
                        turn_id=uuid4(),
                        citation_label="Private excerpt",
                    ),
                ),
            ),
            actor="user",
        )
    )
    with client:
        record = client.get(f"/api/v1/memories/{outcome.memory.id}").json()
        assert record["sources"][0]["conversation_id"] is None
        assert record["sources"][0]["citation_label"] == ""
