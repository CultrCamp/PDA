import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_persistence.chat import Conversation
from pda_persistence.retention import (
    DEFAULT_RETENTION_DAYS,
    InMemoryRetentionStore,
    RetentionConflict,
    RetentionService,
)

ORIGIN = "http://testserver"


def test_in_memory_retention_defaults_versioning_and_conflict() -> None:
    owner_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryRetentionStore()

    async def run() -> None:
        policy = await store.get(owner_id)
        assert policy.retention_days == DEFAULT_RETENTION_DAYS
        assert policy.version == 0
        assert policy.archive_days is None

        created = await store.set(
            owner_id,
            retention_days=7,
            archive_days=14,
            expected_version=0,
            now=now,
        )
        assert created.version == 1
        assert created.retention_days == 7
        assert created.archive_days == 14
        assert (await store.get(owner_id)).retention_days == 7

        with pytest.raises(RetentionConflict):
            await store.set(
                owner_id,
                retention_days=9,
                archive_days=None,
                expected_version=0,
                now=now,
            )
        updated = await store.set(
            owner_id,
            retention_days=9,
            archive_days=None,
            expected_version=1,
            now=now,
        )
        assert updated.version == 2
        assert updated.archive_days is None

    asyncio.run(run())


class _RetentionChat:
    def __init__(self) -> None:
        self.recalculated: list[int] = []
        self.deleted: list[UUID] = []
        self.archived: list[UUID] = []

    async def recalculate_expiry(
        self, owner_id: UUID, retention_days: int, now: datetime
    ) -> int:
        del owner_id, now
        self.recalculated.append(retention_days)
        return 2

    async def archive_conversation(
        self, owner_id: UUID, conversation_id: UUID, now: datetime
    ) -> Conversation:
        del owner_id
        self.archived.append(conversation_id)
        return Conversation(
            id=conversation_id,
            persona_id=uuid4(),
            persona_name="Main",
            created_at=now,
            version=2,
            active=False,
            status="archived",
            archived_at=now,
        )

    async def delete_conversation(
        self, owner_id: UUID, conversation_id: UUID, now: datetime
    ) -> None:
        del owner_id, now
        self.deleted.append(conversation_id)


def _client():
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    chat = _RetentionChat()
    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.chat = chat
    app.state.retention = InMemoryRetentionStore()
    return TestClient(app, base_url=ORIGIN), owner_id, chat


def test_retention_service_updates_and_delegates_recalculation() -> None:
    owner_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)

    async def run() -> None:
        chat = _RetentionChat()
        service = RetentionService(InMemoryRetentionStore(), chat)
        assert (await service.get_policy(owner_id)).version == 0
        updated = await service.update_policy(
            owner_id,
            retention_days=14,
            archive_days=30,
            expected_version=0,
            now=now,
        )
        assert updated.version == 1
        assert updated.retention_days == 14
        assert chat.recalculated == [14]

        class _AtomicStore(InMemoryRetentionStore):
            recalculates_expiry = True

        atomic_chat = _RetentionChat()
        atomic = RetentionService(_AtomicStore(), atomic_chat)
        await atomic.update_policy(
            owner_id,
            retention_days=9,
            archive_days=None,
            expected_version=0,
            now=now,
        )
        assert atomic_chat.recalculated == []

    asyncio.run(run())


def test_retention_service_rolls_back_in_memory_policy_when_recalculation_fails() -> (
    None
):
    owner_id = uuid4()
    other_owner = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)

    class _FailingRetentionChat(_RetentionChat):
        async def recalculate_expiry(
            self, owner_id: UUID, retention_days: int, now: datetime
        ) -> int:
            del owner_id, retention_days, now
            raise RuntimeError("recalculation failed")

    async def run() -> None:
        store = InMemoryRetentionStore()
        service = RetentionService(store, _FailingRetentionChat())
        initial = await store.set(
            owner_id,
            retention_days=7,
            archive_days=14,
            expected_version=0,
            now=now,
        )
        assert initial.version == 1

        with pytest.raises(RuntimeError, match="recalculation failed"):
            await service.update_policy(
                owner_id,
                retention_days=21,
                archive_days=None,
                expected_version=1,
                now=now,
            )

        policy = await service.get_policy(owner_id)
        assert policy.version == 1
        assert policy.retention_days == 7
        assert policy.archive_days == 14
        assert policy.updated_at == now

        with pytest.raises(RuntimeError, match="recalculation failed"):
            await service.update_policy(
                other_owner,
                retention_days=21,
                archive_days=None,
                expected_version=0,
                now=now,
            )
        default = await service.get_policy(other_owner)
        assert default.version == 0
        assert default.retention_days == DEFAULT_RETENTION_DAYS
        assert default.archive_days is None
        assert default.updated_at is None

    asyncio.run(run())


def test_retention_setting_endpoint_reports_scope_notes_and_recalculates_expiry() -> (
    None
):
    client, _owner, chat = _client()
    headers = {"Origin": ORIGIN}
    with client:
        initial = client.get("/api/v1/settings/retention")
        assert initial.status_code == 200
        body = initial.json()
        assert body["retention_days"] == DEFAULT_RETENTION_DAYS
        assert body["version"] == 0
        assert "conversation_messages" in body["controllable_deletion_scope"]
        assert "Provider" in body["external_retention_note"]
        assert "백업" in body["backup_delay_note"]

        updated = client.put(
            "/api/v1/settings/retention",
            headers=headers,
            json={
                "expected_version": 0,
                "retention_days": 14,
                "archive_days": 30,
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["retention_days"] == 14
        assert updated.json()["version"] == 1
        assert chat.recalculated == [14]

        stale = client.put(
            "/api/v1/settings/retention",
            headers=headers,
            json={
                "expected_version": 0,
                "retention_days": 5,
                "archive_days": None,
            },
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "retention_version_conflict"
        assert chat.recalculated == [14]


def test_conversation_archive_and_delete_endpoints_require_auth_and_call_store() -> (
    None
):
    client, _owner, chat = _client()
    headers = {"Origin": ORIGIN}
    conversation_id = uuid4()
    with TestClient(create_app()) as anonymous:
        assert anonymous.get("/api/v1/settings/retention").status_code == 401
        assert anonymous.get("/api/v1/ephemeral").status_code == 401
    with client:
        archived = client.post(
            f"/api/v1/conversations/{conversation_id}/archive", headers=headers
        )
        assert archived.status_code == 200, archived.text
        assert archived.json()["status"] == "archived"
        assert chat.archived == [conversation_id]

        deleted = client.delete(
            f"/api/v1/conversations/{conversation_id}", headers=headers
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json() == {"deleted": True}
        assert chat.deleted == [conversation_id]
