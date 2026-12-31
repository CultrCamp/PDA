import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import create_app
from pda_persistence.chat import (
    ActiveSnapshot,
    ChatConflict,
    ChatMissing,
    Conversation,
)
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.retention import InMemoryRetentionStore
from pda_persistence.routing import RoutingChat

ORIGIN = "http://testserver"


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _start(store: EphemeralConversationStore, owner_id: UUID, **overrides):
    recall = overrides.pop("recall_existing_memories", True)
    snapshot = ActiveSnapshot(
        persona_id=overrides.pop("persona_id", uuid4()),
        persona_name=overrides.pop("persona_name", "Main"),
        **overrides,
    )
    return store.start(owner_id, snapshot, recall_existing_memories=recall)


def test_ephemeral_temporary_turns_stay_in_memory_and_are_not_recoverable() -> None:
    owner_id = uuid4()
    clock = _Clock(datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(clock=clock)

    async def run() -> None:
        status = await _start(store, owner_id)
        assert status.active is True
        assert status.recall_existing_memories is True
        assert status.conversation_id is not None

        key = uuid4()
        turn = await store.submit(owner_id, key, "synthetic temporary input", uuid4())
        assert turn.state == "queued"
        # Idempotent resubmission returns the same turn; conflicting text raises.
        assert (
            await store.submit(owner_id, key, "synthetic temporary input", uuid4())
        ).id == turn.id
        messages = await store.messages(owner_id, 0, 50)
        assert [(m.role, m.text) for m in messages] == [
            ("user", "synthetic temporary input")
        ]

        claim = await store.claim(owner_id, uuid4())
        assert claim is not None
        assert claim.ephemeral is True
        assert claim.temporary is True
        assert claim.recall_existing_memories is True
        assert claim.turn.id == turn.id
        assert await store.context(claim) == [("user", "synthetic temporary input")]
        assert await store.delta(claim, "hello ") is True
        await store.finish(claim, "chat.completed", reply="hello")

        messages = await store.messages(owner_id, 0, 50)
        assert [(m.role, m.text, m.state) for m in messages] == [
            ("user", "synthetic temporary input", "succeeded"),
            ("assistant", "hello", "succeeded"),
        ]
        events = await store.events(owner_id, 0, 50)
        assert [event.type for event in events] == [
            "chat.queued",
            "chat.started",
            "chat.delta",
            "chat.completed",
        ]
        conversation = await store.active(owner_id)
        assert conversation.ephemeral is True
        assert conversation.message_count == 2
        await store.set_expression(owner_id, {"expression": "happy"})
        assert (await store.status(owner_id)).expression == {"expression": "happy"}

        # A fresh process store has no session: temporary state is not recovered.
        restarted = EphemeralConversationStore(clock=clock)
        assert (await restarted.status(owner_id)).active is False
        try:
            await restarted.active(owner_id)
        except ChatMissing:
            pass
        else:  # pragma: no cover - expected ChatMissing
            raise AssertionError("temporary conversation survived restart")

    asyncio.run(run())


def test_ephemeral_recall_toggle_stop_and_ttl_cleanup() -> None:
    owner_id = uuid4()
    other_owner = uuid4()
    clock = _Clock(datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(ttl_seconds=60, clock=clock)

    async def run() -> None:
        status = await _start(store, owner_id)
        assert status.ttl_seconds == 60
        toggled = await store.set_recall(owner_id, False)
        assert toggled.recall_existing_memories is False

        await store.submit(owner_id, uuid4(), "pending", uuid4())
        stopped = await store.stop(owner_id)
        assert stopped.active is False
        try:
            await store.active(owner_id)
        except ChatMissing:
            pass
        else:  # pragma: no cover - expected ChatMissing
            raise AssertionError("stopped temporary conversation is still active")

        # TTL cleanup removes expired sessions only.
        await _start(store, owner_id)
        await _start(store, other_owner)
        clock.now += timedelta(seconds=61)
        assert await store.cleanup_expired() == 2
        assert (await store.status(owner_id)).active is False

    asyncio.run(run())


def test_ephemeral_cancel_and_lease_expiry() -> None:
    owner_id = uuid4()
    clock = _Clock(datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(clock=clock)

    async def run() -> None:
        await _start(store, owner_id)
        queued = await store.submit(owner_id, uuid4(), "first", uuid4())
        cancelled = await store.cancel(owner_id, queued.id)
        assert cancelled.state == "cancelled"

        turn = await store.submit(owner_id, uuid4(), "second", uuid4())
        claim = await store.claim(owner_id, uuid4())
        assert claim is not None and claim.turn.id == turn.id
        # A running turn keeps the temporary conversation busy.
        with pytest.raises(ChatConflict):
            await store.stop(owner_id)
        with pytest.raises(ChatConflict):
            await _start(store, owner_id)
        running = await store.cancel(owner_id, turn.id)
        assert running.state == "running"
        assert await store.delta(claim, "late") is False
        await store.finish(claim, "chat.completed", reply="ignored")
        messages = await store.messages(owner_id, 0, 50)
        assert [m.text for m in messages if m.turn_id == turn.id] == ["second"]
        assert (await store.events(owner_id, 0, 50))[-1].type == "chat.cancelled"

        # An expired lease fails the interrupted turn without recovering it.
        await store.submit(owner_id, uuid4(), "third", uuid4())
        expired_claim = await store.claim(owner_id, uuid4())
        assert expired_claim is not None
        clock.now += timedelta(seconds=9)
        assert await store.claim(owner_id, uuid4()) is None
        events = await store.events(owner_id, 0, 50)
        assert events[-1].type == "chat.failed"
        assert events[-1].payload.code == "worker_interrupted"

    asyncio.run(run())


def test_ephemeral_messages_to_before_is_exclusive() -> None:
    owner_id = uuid4()
    clock = _Clock(datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(clock=clock)
    routing = RoutingChat(cast(Any, None), cast(Any, None), store)

    async def run() -> None:
        await _start(store, owner_id)
        await store.submit(owner_id, uuid4(), "first", uuid4())
        clock.now += timedelta(minutes=1)
        await store.submit(owner_id, uuid4(), "second", uuid4())
        boundary = datetime(2026, 12, 22, 12, 1, tzinfo=UTC)

        exclusive = await store.messages(owner_id, 0, 50, to_before=boundary)
        assert [m.text for m in exclusive] == ["first"]
        inclusive = await store.messages(owner_id, 0, 50, to_at=boundary)
        assert [m.text for m in inclusive] == ["first", "second"]

        via_routing = await routing.messages(owner_id, 0, 50, to_before=boundary)
        assert [m.text for m in via_routing] == ["first"]
        status = await store.status(owner_id)
        assert status.conversation_id is not None
        via_routing_conversation = await routing.messages(
            owner_id,
            0,
            50,
            conversation_id=status.conversation_id,
            to_before=boundary,
        )
        assert [m.text for m in via_routing_conversation] == ["first"]

    asyncio.run(run())


def test_routing_chat_routes_active_and_turns_to_ephemeral_store() -> None:
    owner_id = uuid4()
    store = EphemeralConversationStore()

    async def run() -> None:
        routing = RoutingChat(cast(Any, None), cast(Any, None), store)
        assert (await routing.ephemeral_status(owner_id)).active is False
        await _start(store, owner_id, recall_existing_memories=False)

        conversation = await routing.active(owner_id)
        assert conversation.ephemeral is True
        turn = await routing.submit(owner_id, uuid4(), "temporary", uuid4())
        assert turn.conversation_id == conversation.id
        messages = await routing.messages(owner_id, 0, 50)
        assert [m.text for m in messages] == ["temporary"]
        events = await routing.events(owner_id, 0, 50)
        assert [event.type for event in events] == ["chat.queued"]

        claim = await routing.claim(owner_id, uuid4())
        assert claim is not None and claim.ephemeral is True
        assert claim.recall_existing_memories is False
        assert await routing.context(claim) == [("user", "temporary")]
        assert await routing.delta(claim, "answer") is True
        await routing.finish(claim, "chat.completed", reply="answer")
        assert (await routing.job_counts(owner_id)) == {"succeeded": 1}

    asyncio.run(run())


class _FakeRoutingChat(RoutingChat):
    def __init__(self, ephemeral: EphemeralConversationStore) -> None:
        super().__init__(cast(Any, None), cast(Any, None), ephemeral)
        self.durable = Conversation(
            id=uuid4(),
            persona_id=uuid4(),
            persona_name="Main",
            created_at=datetime(2026, 12, 22, tzinfo=UTC),
            version=1,
            active=True,
        )
        self.pending = 0

    async def active_pending_jobs(self, owner_id: UUID) -> int:
        del owner_id
        return self.pending

    async def active_snapshot(self, owner_id: UUID) -> ActiveSnapshot:
        del owner_id
        return ActiveSnapshot(
            persona_id=self.durable.persona_id,
            persona_name="Main",
        )

    async def active(self, owner_id: UUID) -> Conversation:
        if await self.ephemeral.has_active(owner_id):
            return await super().active(owner_id)
        return self.durable


def _client():
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    store = EphemeralConversationStore()
    chat = _FakeRoutingChat(store)
    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.chat = chat
    app.state.retention = InMemoryRetentionStore()
    return TestClient(app, base_url=ORIGIN), owner_id, chat, store


def test_ephemeral_api_flow_keeps_temporary_flag_across_context() -> None:
    client, _owner, chat, _store = _client()
    headers = {"Origin": ORIGIN}
    with client:
        assert client.get("/api/v1/ephemeral").json()["active"] is False
        assert (
            client.post("/api/v1/ephemeral/start", headers=headers, json={}).status_code
            == 200
        )
        status = client.get("/api/v1/ephemeral").json()
        assert status["active"] is True
        assert status["recall_existing_memories"] is True

        active = client.get("/api/v1/conversations/active").json()
        assert active["ephemeral"] is True
        assert active["id"] == status["conversation_id"]

        submitted = client.post(
            "/api/v1/turns",
            headers={**headers, "Idempotency-Key": str(uuid4())},
            json={"text": "temporary turn", "speech": False},
        )
        assert submitted.status_code == 202, submitted.text
        turn_id = submitted.json()["id"]
        messages = client.get("/api/v1/messages").json()["items"]
        assert [m["text"] for m in messages] == ["temporary turn"]
        events = client.get("/api/v1/events").json()["items"]
        assert [e["type"] for e in events] == ["chat.queued"]

        cancelled = client.put(f"/api/v1/turns/{turn_id}/cancellation", headers=headers)
        assert cancelled.json()["state"] == "cancelled"

        recall = client.put(
            "/api/v1/ephemeral/recall",
            headers=headers,
            json={"recall_existing_memories": False},
        )
        assert recall.json()["recall_existing_memories"] is False

        stopped = client.post("/api/v1/ephemeral/stop", headers=headers)
        assert stopped.json()["active"] is False
        assert client.get("/api/v1/conversations/active").json()["id"] == str(
            chat.durable.id
        )

    # Busy durable conversation blocks switching into temporary mode.
    chat.pending = 1
    with client:
        busy = client.post("/api/v1/ephemeral/start", headers=headers, json={})
        assert busy.status_code == 409
        assert busy.json()["code"] == "conversation_busy"


def test_ephemeral_event_list_is_capped_and_sequence_stays_monotonic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pda_persistence import ephemeral as ephemeral_module

    assert ephemeral_module.MAX_EPHEMERAL_EVENTS == 2000
    owner_id = uuid4()
    clock = _Clock(datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
    store = EphemeralConversationStore(clock=clock)
    monkeypatch.setattr(ephemeral_module, "MAX_EPHEMERAL_EVENTS", 5)

    async def run() -> None:
        await _start(store, owner_id)
        await store.submit(owner_id, uuid4(), "cap", uuid4())  # seq 1
        claim = await store.claim(owner_id, uuid4())  # seq 2
        assert claim is not None
        for _ in range(10):
            assert await store.delta(claim, "x") is True  # seq 3..12
        events = await store.events(owner_id, 0, 100)
        assert [event.seq for event in events] == [8, 9, 10, 11, 12]
        assert len(events) == 5
        session = await store.session(owner_id)
        assert session is not None
        assert session.next_event_seq == 12

    asyncio.run(run())


def test_ephemeral_turn_start_cursor_returns_exclusive_min_seq_cursor() -> None:
    owner_id = uuid4()
    store = EphemeralConversationStore()

    async def run() -> None:
        assert await store.turn_start_cursor(owner_id, uuid4()) == 0
        await _start(store, owner_id)
        first = await store.submit(owner_id, uuid4(), "first", uuid4())
        second = await store.submit(owner_id, uuid4(), "second", uuid4())
        claim = await store.claim(owner_id, uuid4())
        assert claim is not None and claim.turn.id == first.id
        assert await store.turn_start_cursor(owner_id, first.id) == 0
        assert await store.turn_start_cursor(owner_id, second.id) == 1
        assert await store.turn_start_cursor(owner_id, uuid4()) == 0
        routing = RoutingChat(cast(Any, None), cast(Any, None), store)
        assert await routing.turn_start_cursor(owner_id, first.id) == 0

    asyncio.run(run())


def test_ephemeral_turn_start_cursor_keeps_first_event_after_trim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pda_persistence import ephemeral as ephemeral_module

    monkeypatch.setattr(ephemeral_module, "MAX_EPHEMERAL_EVENTS", 2)
    owner_id = uuid4()
    store = EphemeralConversationStore()

    async def run() -> None:
        await _start(store, owner_id)
        turn = await store.submit(owner_id, uuid4(), "trimmed", uuid4())
        claim = await store.claim(owner_id, uuid4())
        assert claim is not None
        assert await store.voice(claim, "first") is True
        assert await store.voice(claim, "second") is True

        events = await store.events(owner_id, 0, 100)
        assert [event.type for event in events] == ["chat.voice", "chat.voice"]
        assert [event.seq for event in events] == [3, 4]
        first_event_seq = events[0].seq
        assert first_event_seq == 3

        cursor = await store.turn_start_cursor(owner_id, turn.id)
        assert cursor == first_event_seq - 1
        assert cursor == 2
        replay = await store.events(owner_id, cursor, 100)
        assert [event.seq for event in replay] == [3, 4]
        assert replay[0].type == "chat.voice"
        assert replay[0].stream_id == turn.id

    asyncio.run(run())
