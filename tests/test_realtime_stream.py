"""Seam: API realtime stream merge - REST/SSE/WS dual cursors, owner events, conversation reset."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, insert, select

from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_api.realtime import (
    merge_stream_batch,
    owner_events_from,
    parse_last_event_id,
    sse_event_id,
)
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.chat import CHAT_EVENT, ChatEvent
from pda_persistence.db import create_null_pool_engine, create_sessionmaker
from pda_persistence.ephemeral import EphemeralConversationStore
from pda_persistence.realtime import (
    OwnerEvent,
    OwnerEventType,
    TransientOwnerEventHub,
    transient_conversation_changed,
)
from pda_persistence.routing import RoutingChat
from pda_persistence.schema import (
    conversation,
    owner,
    persona,
    persona_traits,
    realtime_event,
)
from pda_persistence.settings import ChatCipher
from test_auth import ORIGIN, Authenticator, setup

ENVELOPE_KEYS = {
    "event_id",
    "schema_version",
    "type",
    "occurred_at",
    "trace_id",
    "stream_id",
    "seq",
    "payload",
}


class _StreamChat:
    """In-memory ChatRepository + durable owner stream + transient hub test double."""

    def __init__(self, owner_id: UUID, other_owner_id: UUID | None = None) -> None:
        self.owner_id = owner_id
        self.other_owner_id = other_owner_id or uuid4()
        self.transient_events = TransientOwnerEventHub()
        self._clock = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
        self._chat: dict[UUID, dict[UUID, list[ChatEvent]]] = {}
        self._active: dict[UUID, UUID] = {}
        self._owner: dict[UUID, list[OwnerEvent]] = {}
        self._owner_seq: dict[UUID, int] = {}

    def _tick(self) -> datetime:
        current = self._clock
        self._clock = current + timedelta(seconds=1)
        return current

    def switch_conversation(self, owner_id: UUID, conversation_id: UUID) -> None:
        self._active[owner_id] = conversation_id
        self._chat.setdefault(owner_id, {}).setdefault(conversation_id, [])

    def add_chat(
        self,
        owner_id: UUID,
        *,
        kind: str = "chat.delta",
        text: str | None = None,
        conversation_id: UUID | None = None,
        occurred_at: datetime | None = None,
    ) -> ChatEvent:
        conversation_id = conversation_id or self._active.get(owner_id) or uuid4()
        self._active.setdefault(owner_id, conversation_id)
        events = self._chat.setdefault(owner_id, {}).setdefault(conversation_id, [])
        seq = len(events) + 1
        if kind in {"chat.delta", "chat.voice"}:
            payload: dict[str, Any] = {
                "text": text if text is not None else f"{kind}-{seq}"
            }
        elif kind == "chat.failed":
            payload = {"code": text or "synthetic"}
        else:
            payload = {}
        event = CHAT_EVENT.validate_python(
            {
                "event_id": uuid4(),
                "schema_version": 1,
                "type": kind,
                "occurred_at": occurred_at or self._tick(),
                "trace_id": uuid4(),
                "stream_id": conversation_id,
                "seq": seq,
                "payload": payload,
            }
        )
        events.append(event)
        return event

    def add_owner(
        self,
        owner_id: UUID,
        event_type: OwnerEventType,
        payload: dict[str, Any] | None = None,
        *,
        occurred_at: datetime | None = None,
    ) -> OwnerEvent:
        seq = self._owner_seq.get(owner_id, 0) + 1
        self._owner_seq[owner_id] = seq
        event = OwnerEvent(
            event_id=uuid4(),
            type=event_type,
            occurred_at=occurred_at or self._tick(),
            trace_id=uuid4(),
            stream_id=owner_id,
            seq=seq,
            payload=payload or {},
        )
        self._owner.setdefault(owner_id, []).append(event)
        return event

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[ChatEvent]:
        active = self._active.get(owner_id)
        if active is None:
            return []
        items = [
            event
            for event in self._chat.get(owner_id, {}).get(active, [])
            if event.seq > after
        ]
        items.sort(key=lambda event: event.seq)
        return items[:limit]

    async def owner_events(
        self, owner_id: UUID, after: int, limit: int
    ) -> list[OwnerEvent]:
        items = [event for event in self._owner.get(owner_id, []) if event.seq > after]
        items.sort(key=lambda event: event.seq)
        return items[:limit]


def _fixture():
    store = MemoryNormalizedAuthStore()
    app = create_app(origin=ORIGIN)
    service = install_auth(app, AuthSettings(origin=ORIGIN, attempt_limit=100), store)
    token = "synthetic-realtime-stream-setup-token-with-sufficient-entropy-123"
    asyncio.run(service.bootstrap(token, 4102444800))
    owner_id = store.pending_owner_id
    chat = _StreamChat(owner_id)
    app.state.chat = chat
    return app, chat, token


def _read_sse(
    client: TestClient,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    until: Callable[[list[tuple[str | None, dict[str, Any]]]], bool],
    timeout: float = 5.0,
) -> tuple[int, list[tuple[str | None, dict[str, Any]]]]:
    received: list[tuple[str | None, dict[str, Any]]] = []
    errors: list[BaseException] = []
    statuses: list[int] = []
    done = threading.Event()

    def reader() -> None:
        try:
            with client.stream("GET", path, headers=headers or {}) as response:
                statuses.append(response.status_code)
                current_id: str | None = None
                for line in response.iter_lines():
                    if not line:
                        continue
                    if line.startswith("id: "):
                        current_id = line.removeprefix("id: ")
                    elif line.startswith("data: "):
                        payload = json.loads(line.removeprefix("data: "))
                        received.append((current_id, payload))
                        current_id = None
                        if until(received):
                            done.set()
                            return
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test
            errors.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    finished = done.wait(timeout)
    assert not errors, errors
    assert finished, f"SSE stream timed out with events: {received}"
    assert until(received), f"SSE stream ended early with events: {received}"
    return statuses[0], received


def _receive_until_type(socket: Any, kind: str) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    while True:
        event = socket.receive_json()
        if event == {"type": "keepalive"}:
            continue
        seen.append(event)
        if event.get("type") == kind:
            return seen


def _wait_for_ws_keepalive(socket: Any) -> None:
    while socket.receive_json() != {"type": "keepalive"}:
        pass


def test_parse_last_event_id_handles_none_legacy_pair_and_invalid() -> None:
    assert parse_last_event_id(None) == (None, None)
    assert parse_last_event_id("") == (None, None)
    assert parse_last_event_id("2") == (2, None)
    assert parse_last_event_id("0") == (0, None)
    assert parse_last_event_id("3:5") == (3, 5)
    assert parse_last_event_id("0:0") == (0, 0)
    for raw in ("abc", "-1", "1:-2", "1:2:3", "1:", ":1", " 1", "1 "):
        try:
            parse_last_event_id(raw)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {raw!r}")


def test_sse_event_id_formats_dual_cursor_pair() -> None:
    assert sse_event_id(3, 5) == "3:5"
    assert sse_event_id(0, 0) == "0:0"


def test_merge_stream_batch_dumps_ordered_json_envelopes() -> None:
    base = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    stream_id = uuid4()
    trace_id = uuid4()
    chat = CHAT_EVENT.validate_python(
        {
            "event_id": uuid4(),
            "schema_version": 1,
            "type": "chat.delta",
            "occurred_at": base,
            "trace_id": trace_id,
            "stream_id": stream_id,
            "seq": 2,
            "payload": {"text": "hello"},
        }
    )
    owner_event = OwnerEvent(
        event_id=uuid4(),
        type="emotion.updated",
        occurred_at=base + timedelta(seconds=1),
        trace_id=trace_id,
        stream_id=stream_id,
        seq=1,
        payload={"valence": 0.5},
    )
    merged = merge_stream_batch([chat], [owner_event])
    assert [item["type"] for item in merged] == ["chat.delta", "emotion.updated"]
    assert all(set(item) == ENVELOPE_KEYS for item in merged)
    assert merged[0]["event_id"] == str(chat.event_id)
    assert merged[0]["trace_id"] == str(trace_id)
    assert merged[0]["payload"] == {"text": "hello"}
    assert merged[1]["seq"] == 1
    assert json.loads(json.dumps(merged)) == merged


def test_owner_events_from_returns_empty_without_owner_events_reader() -> None:
    async def run() -> None:
        assert await owner_events_from(object(), uuid4(), 0, 10) == []
        calls: list[tuple[UUID, int, int]] = []

        class _Store:
            async def owner_events(
                self, owner_id: UUID, after: int, limit: int
            ) -> list[OwnerEvent]:
                calls.append((owner_id, after, limit))
                return []

        owner_id = uuid4()
        assert await owner_events_from(_Store(), owner_id, 3, 7) == []
        assert calls == [(owner_id, 3, 7)]

    asyncio.run(run())


def test_rest_events_merge_chat_and_owner_streams_with_independent_cursors_and_isolation() -> (
    None
):
    app, chat, token = _fixture()
    owner_id = chat.owner_id
    other_id = chat.other_owner_id
    chat.add_chat(owner_id, kind="chat.delta", text="c1")
    chat.add_owner(owner_id, "notification.created", {"notification_id": "n1"})
    chat.add_chat(owner_id, kind="chat.delta", text="c2")
    chat.add_owner(owner_id, "emotion.updated", {"valence": 0.2})
    chat.add_chat(owner_id, kind="chat.delta", text="c3")
    chat.add_owner(owner_id, "notification.read", {"notification_id": "n1"})
    chat.add_chat(owner_id, kind="chat.delta", text="c4")
    chat.add_chat(other_id, kind="chat.delta", text="other-chat")
    chat.add_owner(other_id, "notification.created", {"notification_id": "other"})

    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200

        full = client.get("/api/v1/events")
        assert full.status_code == 200
        assert full.headers["Cache-Control"] == "no-store"
        body = full.json()
        assert body["next_cursor"] is None
        assert body["next_owner_cursor"] is None
        assert [item["type"] for item in body["items"]] == [
            "chat.delta",
            "notification.created",
            "chat.delta",
            "emotion.updated",
            "chat.delta",
            "notification.read",
            "chat.delta",
        ]
        assert all(set(item) == ENVELOPE_KEYS for item in body["items"])
        assert "other" not in str(body["items"])

        page1 = client.get("/api/v1/events", params={"limit": 2}).json()
        assert [item["type"] for item in page1["items"]] == [
            "chat.delta",
            "notification.created",
        ]
        assert page1["next_cursor"] == 1
        assert page1["next_owner_cursor"] == 1

        page2 = client.get(
            "/api/v1/events",
            params={
                "after": page1["next_cursor"],
                "owner_after": page1["next_owner_cursor"],
                "limit": 2,
            },
        ).json()
        assert [item["type"] for item in page2["items"]] == [
            "chat.delta",
            "emotion.updated",
        ]
        assert page2["next_cursor"] == 2
        assert page2["next_owner_cursor"] == 2

        page3 = client.get(
            "/api/v1/events",
            params={
                "after": page2["next_cursor"],
                "owner_after": page2["next_owner_cursor"],
                "limit": 2,
            },
        ).json()
        assert [item["type"] for item in page3["items"]] == [
            "chat.delta",
            "notification.read",
        ]
        assert page3["next_cursor"] == 3
        assert page3["next_owner_cursor"] is None

        page4 = client.get(
            "/api/v1/events",
            params={"after": page3["next_cursor"], "owner_after": 3, "limit": 2},
        ).json()
        assert [item["type"] for item in page4["items"]] == ["chat.delta"]
        assert page4["items"][0]["payload"]["text"] == "c4"
        assert page4["next_cursor"] is None
        assert page4["next_owner_cursor"] is None


def test_rest_events_advances_only_the_cursor_that_made_progress() -> None:
    app, chat, token = _fixture()
    owner_id = chat.owner_id
    chat.add_owner(owner_id, "notification.created", {"n": 1})
    chat.add_owner(owner_id, "notification.ack", {"n": 2})
    chat.add_chat(owner_id, kind="chat.delta", text="late")

    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200

        first = client.get("/api/v1/events", params={"limit": 1}).json()
        assert [item["type"] for item in first["items"]] == ["notification.created"]
        assert first["next_cursor"] == 0
        assert first["next_owner_cursor"] == 1

        second = client.get(
            "/api/v1/events",
            params={"after": 0, "owner_after": 1, "limit": 1},
        ).json()
        assert [item["type"] for item in second["items"]] == ["notification.ack"]
        assert second["items"][0]["seq"] == 2
        assert second["next_cursor"] == 0
        assert second["next_owner_cursor"] is None

        third = client.get(
            "/api/v1/events",
            params={"after": 0, "owner_after": 2, "limit": 1},
        ).json()
        assert [item["type"] for item in third["items"]] == ["chat.delta"]
        assert third["next_cursor"] is None
        assert third["next_owner_cursor"] is None


def test_sse_replays_merged_stream_by_query_and_last_event_id_formats() -> None:
    app, chat, token = _fixture()
    owner_id = chat.owner_id
    chat.add_chat(owner_id, kind="chat.delta", text="c1")
    chat.add_chat(owner_id, kind="chat.delta", text="c2")
    chat.add_chat(owner_id, kind="chat.delta", text="c3")
    chat.add_owner(owner_id, "notification.created", {"n": 1})
    chat.add_owner(owner_id, "emotion.updated", {"v": 1})

    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200

        status, events = _read_sse(
            client,
            "/api/v1/events/stream?after=1&owner_after=1",
            until=lambda items: len(items) >= 3,
        )
        assert status == 200
        assert [payload["type"] for _, payload in events] == [
            "chat.delta",
            "chat.delta",
            "emotion.updated",
        ]
        assert [item_id for item_id, _ in events] == ["2:1", "3:1", "3:2"]
        assert [payload["payload"].get("text") for _, payload in events[:2]] == [
            "c2",
            "c3",
        ]

        status, events = _read_sse(
            client,
            "/api/v1/events/stream",
            headers={"Last-Event-ID": "2"},
            until=lambda items: len(items) >= 3,
        )
        assert status == 200
        assert [payload["type"] for _, payload in events] == [
            "chat.delta",
            "notification.created",
            "emotion.updated",
        ]
        assert [item_id for item_id, _ in events] == ["3:0", "3:1", "3:2"]

        status, events = _read_sse(
            client,
            "/api/v1/events/stream",
            headers={"Last-Event-ID": "1:1"},
            until=lambda items: len(items) >= 3,
        )
        assert [payload["type"] for _, payload in events] == [
            "chat.delta",
            "chat.delta",
            "emotion.updated",
        ]
        assert [item_id for item_id, _ in events] == ["2:1", "3:1", "3:2"]

        status, events = _read_sse(
            client,
            "/api/v1/events/stream?after=3&owner_after=1",
            headers={"Last-Event-ID": "0:0"},
            until=lambda items: len(items) >= 1,
        )
        assert [payload["type"] for _, payload in events] == ["emotion.updated"]
        assert events[0][0] == "3:2"


def test_sse_rejects_invalid_last_event_id() -> None:
    app, _chat, token = _fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        for raw in ("abc", "-1", "1:2:3", "1:", ":1", "1:-2"):
            response = client.get(
                "/api/v1/events/stream", headers={"Last-Event-ID": raw}
            )
            assert response.status_code == 422, raw


def test_ws_replays_merged_stream_with_dual_cursors_and_durable_owner_events() -> None:
    app, chat, token = _fixture()
    owner_id = chat.owner_id
    chat.add_chat(owner_id, kind="chat.delta", text="c1")
    chat.add_chat(owner_id, kind="chat.delta", text="c2")
    chat.add_chat(owner_id, kind="chat.delta", text="c3")
    chat.add_owner(owner_id, "notification.created", {"n": 1})
    chat.add_owner(owner_id, "emotion.updated", {"v": 1})
    chat.add_owner(owner_id, "notification.ack", {"n": 1})

    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws?after=1&owner_after=1",
            headers={"Origin": ORIGIN},
        ) as socket:
            received = [socket.receive_json() for _ in range(5)]
        assert [event["type"] for event in received[:4]] == [
            "chat.delta",
            "chat.delta",
            "emotion.updated",
            "notification.ack",
        ]
        assert [event["payload"].get("text") for event in received[:2]] == [
            "c2",
            "c3",
        ]
        assert received[4] == {"type": "keepalive"}

        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws?after=2",
            headers={"Origin": ORIGIN},
        ) as socket:
            received = [socket.receive_json() for _ in range(5)]
        assert [event["type"] for event in received[:4]] == [
            "chat.delta",
            "notification.created",
            "emotion.updated",
            "notification.ack",
        ]
        assert received[4] == {"type": "keepalive"}


def test_ws_resets_chat_cursor_on_conversation_changed_without_reconnecting() -> None:
    app, chat, token = _fixture()
    owner_id = chat.owner_id
    old_conversation = uuid4()
    new_conversation = uuid4()
    chat.switch_conversation(owner_id, old_conversation)
    chat.add_chat(owner_id, kind="chat.delta", text="old-1")
    chat.add_chat(owner_id, kind="chat.delta", text="old-2")
    chat.add_chat(owner_id, kind="chat.delta", text="old-3")
    chat.add_owner(
        owner_id,
        "conversation.changed",
        {
            "conversation_id": str(new_conversation),
            "active": True,
            "ephemeral": False,
            "event_seq": 0,
        },
    )
    chat.switch_conversation(owner_id, new_conversation)
    chat.add_chat(owner_id, kind="chat.delta", text="new-1")
    chat.add_chat(owner_id, kind="chat.delta", text="new-2")

    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws?after=3&owner_after=0",
            headers={"Origin": ORIGIN},
        ) as socket:
            received = [socket.receive_json() for _ in range(4)]
        assert [event["type"] for event in received[:3]] == [
            "conversation.changed",
            "chat.delta",
            "chat.delta",
        ]
        assert [event["payload"].get("text") for event in received[1:3]] == [
            "new-1",
            "new-2",
        ]
        assert [event["seq"] for event in received[1:3]] == [1, 2]
        assert all(
            event["stream_id"] == str(new_conversation) for event in received[1:3]
        )
        assert received[3] == {"type": "keepalive"}


def test_sse_resets_chat_cursor_on_conversation_changed_and_emits_pair_ids() -> None:
    app, chat, token = _fixture()
    owner_id = chat.owner_id
    old_conversation = uuid4()
    new_conversation = uuid4()
    chat.switch_conversation(owner_id, old_conversation)
    chat.add_chat(owner_id, kind="chat.delta", text="old-1")
    chat.add_chat(owner_id, kind="chat.delta", text="old-2")
    chat.add_chat(owner_id, kind="chat.delta", text="old-3")
    chat.add_owner(
        owner_id,
        "conversation.changed",
        {
            "conversation_id": str(new_conversation),
            "active": True,
            "ephemeral": False,
            "event_seq": 0,
        },
    )
    chat.switch_conversation(owner_id, new_conversation)
    chat.add_chat(owner_id, kind="chat.delta", text="new-1")
    chat.add_chat(owner_id, kind="chat.delta", text="new-2")

    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        status, events = _read_sse(
            client,
            "/api/v1/events/stream?after=3&owner_after=0",
            until=lambda items: len(items) >= 3,
        )
        assert status == 200
        assert [payload["type"] for _, payload in events] == [
            "conversation.changed",
            "chat.delta",
            "chat.delta",
        ]
        assert [payload["payload"].get("text") for _, payload in events[1:]] == [
            "new-1",
            "new-2",
        ]
        assert [item_id for item_id, _ in events] == ["0:1", "1:1", "2:1"]


def test_ws_and_sse_reset_chat_cursor_on_character_changed() -> None:
    app, chat, token = _fixture()
    owner_id = chat.owner_id
    old_conversation = uuid4()
    new_conversation = uuid4()
    chat.switch_conversation(owner_id, old_conversation)
    chat.add_chat(owner_id, kind="chat.delta", text="old-1")
    chat.add_chat(owner_id, kind="chat.delta", text="old-2")
    chat.add_chat(owner_id, kind="chat.delta", text="old-3")
    chat.switch_conversation(owner_id, new_conversation)
    chat.add_chat(owner_id, kind="chat.delta", text="skipped-1")
    chat.add_chat(owner_id, kind="chat.delta", text="new-2")
    chat.add_owner(
        owner_id,
        "character.changed",
        {
            "character_id": str(uuid4()),
            "bundle_version": 2,
            "persona_id": str(uuid4()),
            "generation_id": str(uuid4()),
            "epoch": 2,
            "active_version": 2,
            "conversation_id": str(new_conversation),
            "event_seq": 1,
            "previous": {
                "character_id": str(uuid4()),
                "bundle_version": 1,
                "generation_id": str(uuid4()),
                "epoch": 1,
            },
        },
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws?after=3&owner_after=0",
            headers={"Origin": ORIGIN},
        ) as socket:
            received = [socket.receive_json() for _ in range(3)]
        assert [event["type"] for event in received[:2]] == [
            "character.changed",
            "chat.delta",
        ]
        assert received[1]["payload"]["text"] == "new-2"
        assert received[1]["seq"] == 2
        status, events = _read_sse(
            client,
            "/api/v1/events/stream?after=3&owner_after=0",
            until=lambda items: len(items) >= 2,
        )
        assert status == 200
        assert [payload["type"] for _, payload in events] == [
            "character.changed",
            "chat.delta",
        ]
        assert events[1][1]["payload"]["text"] == "new-2"
        assert events[1][1]["seq"] == 2


def test_transient_conversation_changed_streams_over_sse_without_id_and_stays_out_of_rest() -> (
    None
):
    app, chat, token = _fixture()
    owner_id = chat.owner_id
    received: list[tuple[str | None, dict[str, Any]]] = []
    errors: list[BaseException] = []
    subscribed = threading.Event()
    completed = threading.Event()

    def reader(client: TestClient) -> None:
        try:
            with client.stream(
                "GET", "/api/v1/events/stream?after=0&owner_after=0"
            ) as response:
                assert response.status_code == 200
                current_id: str | None = None
                for line in response.iter_lines():
                    if line == ": keepalive":
                        subscribed.set()
                    elif line.startswith("id: "):
                        current_id = line.removeprefix("id: ")
                    elif line.startswith("data: "):
                        payload = json.loads(line.removeprefix("data: "))
                        received.append((current_id, payload))
                        current_id = None
                        if payload.get("type") == "conversation.changed":
                            completed.set()
                            return
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test
            errors.append(exc)
            subscribed.set()
            completed.set()

    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        thread = threading.Thread(target=reader, args=(client,), daemon=True)
        thread.start()
        assert subscribed.wait(timeout=5)
        event = transient_conversation_changed(
            owner_id,
            conversation_id=uuid4(),
            active=True,
            ephemeral=True,
            event_seq=0,
        )
        chat.transient_events.publish(owner_id, event)
        assert completed.wait(timeout=5)
        thread.join(timeout=5)
        assert not errors
        assert received == [(None, event)]
        rest = client.get("/api/v1/events?after=0&owner_after=0")
        assert rest.status_code == 200
        assert rest.json()["items"] == []
        assert chat._owner == {}


def test_transient_conversation_changed_streams_over_ws_without_id_and_stays_out_of_rest() -> (
    None
):
    app, chat, token = _fixture()
    owner_id = chat.owner_id
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws?after=0&owner_after=0",
            headers={"Origin": ORIGIN},
        ) as socket:
            _wait_for_ws_keepalive(socket)
            event = transient_conversation_changed(
                owner_id,
                conversation_id=None,
                active=False,
                ephemeral=False,
                event_seq=0,
            )
            chat.transient_events.publish(owner_id, event)
            received = _receive_until_type(socket, "conversation.changed")
        assert received[-1] == event
        assert client.get("/api/v1/events").json()["items"] == []


def test_ephemeral_transient_conversation_changed_reaches_sse_with_trace_id_and_no_durable_row(
    postgres_dsn: str,
) -> None:
    owner_id = uuid4()

    async def seed() -> None:
        assert await apply_migrations(postgres_dsn, Path("migrations")) != []
        engine = create_null_pool_engine(postgres_dsn)
        sessions = create_sessionmaker(engine)
        try:
            persona_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
                await session.execute(
                    insert(persona).values(
                        id=persona_id,
                        owner_id=owner_id,
                        name="Main",
                        core_version=1,
                    )
                )
                await session.execute(
                    insert(persona_traits).values(persona_id=persona_id, tone="concise")
                )
                await session.execute(
                    insert(conversation).values(
                        id=uuid4(), owner_id=owner_id, persona_id=persona_id
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(seed())

    engine = create_null_pool_engine(postgres_dsn)
    sessions = create_sessionmaker(engine)
    ephemeral = EphemeralConversationStore()
    chat = RoutingChat(sessions, ChatCipher({1: bytes(range(32))}, 1), ephemeral)

    async def authorize(_request: Any) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.chat = chat

    received: list[tuple[str | None, dict[str, Any]]] = []
    errors: list[BaseException] = []
    subscribed = threading.Event()
    first_event = threading.Event()
    second_event = threading.Event()

    def reader(client: TestClient) -> None:
        try:
            with client.stream(
                "GET", "/api/v1/events/stream?after=0&owner_after=0"
            ) as response:
                assert response.status_code == 200
                current_id: str | None = None
                for line in response.iter_lines():
                    if line == ": keepalive":
                        subscribed.set()
                    elif line.startswith("id: "):
                        current_id = line.removeprefix("id: ")
                    elif line.startswith("data: "):
                        payload = json.loads(line.removeprefix("data: "))
                        received.append((current_id, payload))
                        current_id = None
                        if len(received) >= 1:
                            first_event.set()
                        if len(received) >= 2:
                            second_event.set()
                            return
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test
            errors.append(exc)
            subscribed.set()
            first_event.set()
            second_event.set()

    with TestClient(app, base_url=ORIGIN) as client:
        thread = threading.Thread(target=reader, args=(client,), daemon=True)
        thread.start()
        assert subscribed.wait(timeout=5)

        started = client.post(
            "/api/v1/ephemeral/start", json={}, headers={"Origin": ORIGIN}
        )
        assert started.status_code == 200, started.text
        assert first_event.wait(timeout=5)

        stopped = client.post("/api/v1/ephemeral/stop", headers={"Origin": ORIGIN})
        assert stopped.status_code == 200, stopped.text
        assert second_event.wait(timeout=5)
        thread.join(timeout=5)
        assert not errors

        assert len(received) == 2
        start_id, start_payload = received[0]
        stop_id, stop_payload = received[1]
        assert start_id is None
        assert stop_id is None
        assert start_payload["type"] == "conversation.changed"
        assert start_payload["payload"] == {
            "conversation_id": started.json()["conversation_id"],
            "active": True,
            "ephemeral": True,
            "event_seq": 0,
        }
        assert start_payload["trace_id"] == started.headers["X-Trace-Id"]
        assert stop_payload["payload"] == {
            "conversation_id": None,
            "active": False,
            "ephemeral": False,
            "event_seq": 0,
        }
        assert stop_payload["trace_id"] == stopped.headers["X-Trace-Id"]

        rest = client.get("/api/v1/events?after=0&owner_after=0")
        assert rest.status_code == 200
        assert rest.json()["items"] == []

    async def verify() -> None:
        try:
            async with sessions() as session:
                assert (
                    await session.scalar(
                        select(func.count()).select_from(realtime_event)
                    )
                    == 0
                )
                assert (
                    await session.scalar(select(func.count()).select_from(conversation))
                    == 1
                )
        finally:
            await engine.dispose()

    asyncio.run(verify())


def test_reconnect_reads_active_conversation_after_missed_transient_changes(
    postgres_dsn: str,
) -> None:
    owner_id = uuid4()
    durable_id = uuid4()

    async def seed() -> None:
        assert await apply_migrations(postgres_dsn, Path("migrations")) != []
        engine = create_null_pool_engine(postgres_dsn)
        sessions = create_sessionmaker(engine)
        try:
            persona_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
                await session.execute(
                    insert(persona).values(
                        id=persona_id,
                        owner_id=owner_id,
                        name="Main",
                        core_version=1,
                    )
                )
                await session.execute(
                    insert(persona_traits).values(persona_id=persona_id, tone="concise")
                )
                await session.execute(
                    insert(conversation).values(
                        id=durable_id, owner_id=owner_id, persona_id=persona_id
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(seed())

    engine = create_null_pool_engine(postgres_dsn)
    sessions = create_sessionmaker(engine)
    chat = RoutingChat(
        sessions, ChatCipher({1: bytes(range(32))}, 1), EphemeralConversationStore()
    )

    async def authorize(_request: Any) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.chat = chat

    with TestClient(app, base_url=ORIGIN) as client:
        before = client.get("/api/v1/conversations/active")
        assert before.status_code == 200, before.text
        assert before.json()["id"] == str(durable_id)
        assert before.json()["ephemeral"] is False

        # No event stream is connected while temporary mode starts and stops.
        started = client.post(
            "/api/v1/ephemeral/start", json={}, headers={"Origin": ORIGIN}
        )
        assert started.status_code == 200, started.text
        ephemeral_id = started.json()["conversation_id"]
        assert ephemeral_id is not None
        assert ephemeral_id != str(durable_id)

        during = client.get("/api/v1/conversations/active")
        assert during.status_code == 200, during.text
        assert during.json()["id"] == ephemeral_id
        assert during.json()["ephemeral"] is True

        stopped = client.post("/api/v1/ephemeral/stop", headers={"Origin": ORIGIN})
        assert stopped.status_code == 200, stopped.text

        # Reconnecting after the missed transient events resolves the durable conversation.
        after = client.get("/api/v1/conversations/active")
        assert after.status_code == 200, after.text
        assert after.json()["id"] == str(durable_id)
        assert after.json()["ephemeral"] is False

        rest = client.get("/api/v1/events?after=0&owner_after=0")
        assert rest.status_code == 200
        assert rest.json()["items"] == []

    async def verify() -> None:
        try:
            async with sessions() as session:
                assert (
                    await session.scalar(
                        select(func.count()).select_from(realtime_event)
                    )
                    == 0
                )
                assert (
                    await session.scalar(select(func.count()).select_from(conversation))
                    == 1
                )
        finally:
            await engine.dispose()

    asyncio.run(verify())
