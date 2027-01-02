"""Memory, knowledge, and retention server message localization (issue #234)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_memory import InMemoryMemoryStore, MemoryEngine
from pda_memory.hybrid import HybridSearchEngine
from pda_memory.knowledge import (
    EmbeddingSpace,
    InMemoryKnowledgeStore,
    KnowledgeIndexingService,
)
from pda_persistence.chat import ChatMissing
from pda_persistence.i18n import SERVER_MESSAGES, translate_server_message
from pda_persistence.retention import (
    BACKUP_DELAY_NOTE,
    EXTERNAL_RETENTION_NOTE,
    InMemoryRetentionStore,
    RetentionUnavailable,
)
from pda_persistence.settings import ChatCipher
from pda_providers.embedding import (
    EmbeddingCapabilities,
    EmbeddingProviderError,
)
from pda_providers.mock_embedding import MockEmbeddingProvider

ORIGIN = "http://testserver"
LOCALES = ("ko", "ja", "zh-CN", "zh-TW", "en")

MEMORY_MESSAGES: dict[str, str] = {
    "memory.not_found": "기억을 찾을 수 없습니다.",
    "memory.conflict": "기억 버전 또는 상태를 확인해 주세요.",
    "memory.storage_unavailable": "기억 저장소를 사용할 수 없습니다.",
}

KNOWLEDGE_MESSAGES: dict[str, str] = {
    "knowledge.not_found": "지식 항목을 찾을 수 없습니다.",
    "knowledge.conflict": "지식 버전 또는 상태를 확인해 주세요.",
    "knowledge.forbidden": "지식 접근 권한이 없습니다.",
    "knowledge.invalid_input": "지식 입력값을 확인해 주세요.",
    "knowledge.ephemeral_disallowed": "임시 대화의 지식은 저장할 수 없습니다.",
    "knowledge.index_switch_failed": "임베딩 색인을 전환할 수 없습니다.",
    "knowledge.invalid_dimension": "임베딩 차원을 확인해 주세요.",
    "knowledge.embedding_unavailable": "임베딩 제공자를 사용할 수 없습니다.",
    "knowledge.service_unavailable": "지식 서비스를 사용할 수 없습니다.",
}

RETENTION_MESSAGES: dict[str, str] = {
    "retention.version_conflict": "보존 설정 버전을 확인해 주세요.",
    "retention.storage_unavailable": ("보존 설정 저장소에 연결할 수 없습니다."),
    "retention.external_provider_note": EXTERNAL_RETENTION_NOTE,
    "retention.backup_delay_note": BACKUP_DELAY_NOTE,
}


def _assert_messages(messages: dict[str, str]) -> None:
    for key, korean in messages.items():
        assert SERVER_MESSAGES["ko"][key] == korean
        assert translate_server_message(key) == korean
        assert translate_server_message(key, "ko") == korean
        for locale in LOCALES:
            assert key in SERVER_MESSAGES[locale]
            expected = translate_server_message(key, locale)
            assert expected != key
            assert expected.strip()
            if locale != "ko":
                assert expected != korean


def test_memory_knowledge_retention_messages_translate_all_locales() -> None:
    _assert_messages(MEMORY_MESSAGES)
    _assert_messages(KNOWLEDGE_MESSAGES)
    _assert_messages(RETENTION_MESSAGES)
    assert SERVER_MESSAGES["ko"]["retention.external_provider_note"] == (
        EXTERNAL_RETENTION_NOTE
    )
    assert SERVER_MESSAGES["ko"]["retention.backup_delay_note"] == (BACKUP_DELAY_NOTE)


def _memory_app():
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.memory = MemoryEngine(InMemoryMemoryStore())
    return app


def test_memory_api_errors_follow_server_locale() -> None:
    app = _memory_app()
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value

            missing = client.get(f"/api/v1/memories/{uuid4()}")
            assert missing.status_code == 404
            assert missing.json()["code"] == "memory_missing"
            assert missing.json()["message"] == translate_server_message(
                "memory.not_found", locale
            )

            created = client.post(
                "/api/v1/memories",
                headers=headers,
                json={
                    "type": "semantic",
                    "area": "personal",
                    "scope_kind": "owner_shared",
                    "content": "Synthetic memory.",
                },
            )
            assert created.status_code == 201, created.text
            memory_id = created.json()["id"]
            conflict = client.post(
                f"/api/v1/memories/{memory_id}/pin",
                headers=headers,
                json={"expected_version": 2, "pinned": True},
            )
            assert conflict.status_code == 409
            assert conflict.json()["code"] == "memory_version_conflict"
            assert conflict.json()["message"] == translate_server_message(
                "memory.conflict", locale
            )

            app.state.memory = None
            unavailable = client.get("/api/v1/memories")
            assert unavailable.status_code == 503
            assert unavailable.json()["code"] == "memory_storage_unavailable"
            assert unavailable.json()["message"] == translate_server_message(
                "memory.storage_unavailable", locale
            )
            app.state.memory = MemoryEngine(InMemoryMemoryStore())


class _Characters:
    def __init__(self, owner_id: UUID) -> None:
        self.ids = {owner_id: (uuid4(),)}

    async def active(self, owner_id: UUID):
        return SimpleNamespace(id=self.ids[owner_id][0])

    async def get(self, owner_id: UUID, character_id: UUID):
        if character_id not in self.ids.get(owner_id, ()):
            raise ChatMissing
        return SimpleNamespace(id=character_id)


class _InvalidBatchProvider(MockEmbeddingProvider):
    def capabilities(self) -> EmbeddingCapabilities:
        return EmbeddingCapabilities("mock", "mock", 16, max_batch_size=0)


class _BrokenCapabilitiesProvider(MockEmbeddingProvider):
    def capabilities(self) -> EmbeddingCapabilities:
        raise EmbeddingProviderError("Synthetic capability failure")


def _knowledge_app():
    owner_id = uuid4()
    characters = _Characters(owner_id)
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
    return app, service, characters


def test_knowledge_api_errors_follow_server_locale() -> None:
    app, service, characters = _knowledge_app()
    default_resolver = app.state.embedding_provider_resolver
    headers = {"Origin": ORIGIN}
    base = "/api/v1/knowledge"
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value

            missing = client.get(f"{base}/documents/{uuid4()}")
            assert missing.status_code == 404
            assert missing.json()["code"] == "knowledge_missing"
            assert missing.json()["message"] == translate_server_message(
                "knowledge.not_found", locale
            )

            created = client.post(
                f"{base}/documents",
                headers=headers,
                json={"title": "Notes", "body": "Synthetic note body."},
            )
            assert created.status_code == 201, created.text
            document_id = created.json()["document"]["id"]
            conflict = client.patch(
                f"{base}/documents/{document_id}",
                headers=headers,
                json={"expected_version": 2, "title": "Stale"},
            )
            assert conflict.status_code == 409
            assert conflict.json()["code"] == "knowledge_conflict"
            assert conflict.json()["message"] == translate_server_message(
                "knowledge.conflict", locale
            )

            app.state.characters = None
            forbidden = client.post(
                f"{base}/documents",
                headers=headers,
                json={
                    "title": "Private",
                    "body": "Private note.",
                    "scope_kind": "character",
                },
            )
            assert forbidden.status_code == 403
            assert forbidden.json()["code"] == "knowledge_access_denied"
            assert forbidden.json()["message"] == translate_server_message(
                "knowledge.forbidden", locale
            )
            app.state.characters = characters

            target_id = uuid4()
            invalid = client.post(
                f"{base}/targets/{target_id}/dependencies",
                headers=headers,
                json={"to_target_id": str(target_id)},
            )
            assert invalid.status_code == 422
            assert invalid.json()["code"] == "knowledge_invalid"
            assert invalid.json()["message"] == translate_server_message(
                "knowledge.invalid_input", locale
            )

            ephemeral = client.post(
                f"{base}/documents",
                headers=headers,
                json={
                    "title": "Ephemeral",
                    "body": "Ephemeral note.",
                    "temporary": True,
                },
            )
            assert ephemeral.status_code == 422
            assert ephemeral.json()["code"] == "temporary_conversation_forbidden"
            assert ephemeral.json()["message"] == translate_server_message(
                "knowledge.ephemeral_disallowed", locale
            )

            async def invalid_batch(
                _owner: UUID, _dimensions: int, _space: EmbeddingSpace | None
            ):
                return _InvalidBatchProvider(16)

            app.state.embedding_provider_resolver = invalid_batch
            switch_failed = client.post(
                f"{base}/embedding-spaces/reindex",
                headers=headers,
                json={"dimensions": 16},
            )
            assert switch_failed.status_code == 409
            assert switch_failed.json()["code"] == "embedding_space_switch_failed"
            assert switch_failed.json()["message"] == translate_server_message(
                "knowledge.index_switch_failed", locale
            )
            app.state.embedding_provider_resolver = default_resolver

            dimension = client.post(
                f"{base}/embedding-spaces/reindex",
                headers=headers,
                json={"dimensions": 8},
            )
            assert dimension.status_code == 422
            assert dimension.json()["code"] == "embedding_dimension_mismatch"
            assert dimension.json()["message"] == translate_server_message(
                "knowledge.invalid_dimension", locale
            )

            async def broken_provider(
                _owner: UUID, _dimensions: int, _space: EmbeddingSpace | None
            ):
                return _BrokenCapabilitiesProvider(16)

            app.state.embedding_provider_resolver = broken_provider
            embedding = client.post(
                f"{base}/embedding-spaces/reindex",
                headers=headers,
                json={"dimensions": 16},
            )
            assert embedding.status_code == 503
            assert embedding.json()["code"] == "embedding_unavailable"
            assert embedding.json()["message"] == translate_server_message(
                "knowledge.embedding_unavailable", locale
            )
            app.state.embedding_provider_resolver = default_resolver

            app.state.knowledge_service = None
            service_unavailable = client.get(f"{base}/documents")
            assert service_unavailable.status_code == 503
            assert service_unavailable.json()["code"] == "knowledge_unavailable"
            assert service_unavailable.json()["message"] == (
                translate_server_message("knowledge.service_unavailable", locale)
            )
            app.state.knowledge_service = service


class _UnavailableRetentionStore:
    async def get(self, owner_id: UUID):
        del owner_id
        raise RetentionUnavailable

    async def set(self, owner_id: UUID, **kwargs: object):
        del owner_id, kwargs
        raise RetentionUnavailable


def test_retention_api_messages_follow_server_locale() -> None:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.retention = InMemoryRetentionStore()
    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            expected_note = translate_server_message(
                "retention.external_provider_note", locale
            )
            expected_backup_note = translate_server_message(
                "retention.backup_delay_note", locale
            )

            initial = client.get("/api/v1/settings/retention")
            assert initial.status_code == 200
            assert initial.json()["external_retention_note"] == expected_note
            assert initial.json()["backup_delay_note"] == expected_backup_note

            stale = client.put(
                "/api/v1/settings/retention",
                headers=headers,
                json={
                    "expected_version": 1,
                    "retention_days": 7,
                    "archive_days": None,
                },
            )
            assert stale.status_code == 409
            assert stale.json()["code"] == "retention_version_conflict"
            assert stale.json()["message"] == translate_server_message(
                "retention.version_conflict", locale
            )

            updated = client.put(
                "/api/v1/settings/retention",
                headers=headers,
                json={
                    "expected_version": 0,
                    "retention_days": 14,
                    "archive_days": None,
                },
            )
            assert updated.status_code == 200, updated.text
            assert updated.json()["external_retention_note"] == expected_note
            assert updated.json()["backup_delay_note"] == expected_backup_note

            app.state.retention = _UnavailableRetentionStore()
            unavailable = client.get("/api/v1/settings/retention")
            assert unavailable.status_code == 503
            assert unavailable.json()["code"] == "storage_unavailable"
            assert unavailable.json()["message"] == translate_server_message(
                "retention.storage_unavailable", locale
            )
            app.state.retention = InMemoryRetentionStore()
