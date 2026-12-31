"""Seam 1 tests: REST/WS/SSE shared event envelope, cursor replay, scoping, revoked reconnect, and history."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.chat import (
    CHAT_EVENT,
    ChatEvent,
    ChatMissing,
    Conversation,
    Message,
    Turn,
)
from pda_persistence.server_timezone import (
    InMemoryServerTimezoneStore,
    ServerTimezoneResolver,
    ServerTimezoneSnapshot,
)
from test_auth import ORIGIN, Authenticator, post, setup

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


class _InMemoryHistoryChat:
    """Minimal multi-conversation, owner-scoped test double implementing ChatRepository."""

    def __init__(self, owner_id: UUID) -> None:
        self.owner_id = owner_id
        self.other_owner_id = uuid4()
        self.persona_id = uuid4()
        now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

        self.archived_conv = Conversation(
            id=uuid4(),
            persona_id=self.persona_id,
            persona_name="Main",
            created_at=now - timedelta(days=2),
            version=2,
            active=False,
            last_activity=now - timedelta(days=2, hours=-1),
            message_count=2,
            preview="어제 서버 점검 일정 알려줘",
        )
        self.active_conv = Conversation(
            id=uuid4(),
            persona_id=self.persona_id,
            persona_name="Main",
            created_at=now - timedelta(hours=3),
            version=3,
            active=True,
            last_activity=now,
            message_count=2,
            preview="오늘 배포 체크리스트 정리해 줘",
        )
        self.other_conv = Conversation(
            id=uuid4(),
            persona_id=uuid4(),
            persona_name="Other",
            created_at=now - timedelta(hours=1),
            version=1,
            active=True,
            last_activity=now,
            message_count=1,
            preview="타 사용자 비밀 대화",
        )

        archived_turn = uuid4()
        active_turn = uuid4()
        other_turn = uuid4()
        self._conversations = {
            self.archived_conv.id: (self.owner_id, self.archived_conv),
            self.active_conv.id: (self.owner_id, self.active_conv),
            self.other_conv.id: (self.other_owner_id, self.other_conv),
        }
        self._messages: dict[UUID, list[Message]] = {
            self.archived_conv.id: [
                Message(
                    id=uuid4(),
                    conversation_id=self.archived_conv.id,
                    turn_id=archived_turn,
                    sequence=1,
                    role="user",
                    text="어제 서버 점검 일정 알려줘",
                    state="succeeded",
                    error_code=None,
                    created_at=now - timedelta(days=2),
                    version=1,
                ),
                Message(
                    id=uuid4(),
                    conversation_id=self.archived_conv.id,
                    turn_id=archived_turn,
                    sequence=2,
                    role="assistant",
                    text="서버 점검은 02:00 UTC에 예정되어 있습니다.",
                    state="succeeded",
                    error_code=None,
                    created_at=now - timedelta(days=2, minutes=-1),
                    version=1,
                ),
            ],
            self.active_conv.id: [
                Message(
                    id=uuid4(),
                    conversation_id=self.active_conv.id,
                    turn_id=active_turn,
                    sequence=1,
                    role="user",
                    text="오늘 배포 체크리스트 정리해 줘",
                    state="succeeded",
                    error_code=None,
                    created_at=now - timedelta(minutes=10),
                    version=1,
                ),
                Message(
                    id=uuid4(),
                    conversation_id=self.active_conv.id,
                    turn_id=active_turn,
                    sequence=2,
                    role="assistant",
                    text="배포 전 백업과 마이그레이션 확인이 필요합니다.",
                    state="succeeded",
                    error_code=None,
                    created_at=now - timedelta(minutes=9),
                    version=1,
                ),
            ],
            self.other_conv.id: [
                Message(
                    id=uuid4(),
                    conversation_id=self.other_conv.id,
                    turn_id=other_turn,
                    sequence=1,
                    role="user",
                    text="타 사용자 비밀 대화",
                    state="succeeded",
                    error_code=None,
                    created_at=now,
                    version=1,
                )
            ],
        }
        trace_id = uuid4()
        self._events: dict[UUID, list[ChatEvent]] = {
            self.owner_id: [
                CHAT_EVENT.validate_python(
                    {
                        "event_id": uuid4(),
                        "schema_version": 1,
                        "type": "chat.started",
                        "occurred_at": now - timedelta(minutes=10),
                        "trace_id": trace_id,
                        "stream_id": active_turn,
                        "seq": 1,
                        "payload": {},
                    }
                ),
                CHAT_EVENT.validate_python(
                    {
                        "event_id": uuid4(),
                        "schema_version": 1,
                        "type": "chat.delta",
                        "occurred_at": now - timedelta(minutes=9, seconds=30),
                        "trace_id": trace_id,
                        "stream_id": active_turn,
                        "seq": 2,
                        "payload": {"text": "배포 전 백업과 "},
                    }
                ),
                CHAT_EVENT.validate_python(
                    {
                        "event_id": uuid4(),
                        "schema_version": 1,
                        "type": "chat.completed",
                        "occurred_at": now - timedelta(minutes=9),
                        "trace_id": trace_id,
                        "stream_id": active_turn,
                        "seq": 3,
                        "payload": {},
                    }
                ),
            ],
            self.other_owner_id: [
                CHAT_EVENT.validate_python(
                    {
                        "event_id": uuid4(),
                        "schema_version": 1,
                        "type": "chat.delta",
                        "occurred_at": now,
                        "trace_id": uuid4(),
                        "stream_id": other_turn,
                        "seq": 1,
                        "payload": {"text": "타인 이벤트"},
                    }
                )
            ],
        }

    async def active(self, owner_id: UUID) -> Conversation:
        if owner_id != self.owner_id:
            raise ChatMissing
        return self.active_conv

    async def conversations(
        self, owner_id: UUID, limit: int, *, after: int = 0
    ) -> list[Conversation]:
        owned = [
            conv for owner, conv in self._conversations.values() if owner == owner_id
        ]
        owned.sort(
            key=lambda c: (c.active, c.last_activity or c.created_at), reverse=True
        )
        return owned[after : after + limit]

    async def conversation(self, owner_id: UUID, conversation_id: UUID) -> Conversation:
        entry = self._conversations.get(conversation_id)
        if entry is None or entry[0] != owner_id:
            raise ChatMissing
        return entry[1]

    async def messages(
        self,
        owner_id: UUID,
        after: int,
        limit: int,
        *,
        conversation_id: UUID | None = None,
        all_conversations: bool = False,
        query: str | None = None,
        from_at: datetime | None = None,
        to_at: datetime | None = None,
        to_before: datetime | None = None,
    ) -> list[Message]:
        if all_conversations:
            items = [
                msg
                for cid, (owner, _conv) in self._conversations.items()
                if owner == owner_id
                for msg in self._messages.get(cid, [])
            ]
            items.sort(key=lambda m: (m.created_at, m.sequence), reverse=True)
        else:
            target = (
                await self.conversation(owner_id, conversation_id)
                if conversation_id is not None
                else await self.active(owner_id)
            )
            items = [
                msg for msg in self._messages.get(target.id, []) if msg.sequence > after
            ]
        if query:
            needle = query.lower()
            items = [msg for msg in items if needle in msg.text.lower()]
        if from_at is not None:
            items = [msg for msg in items if msg.created_at >= from_at]
        if to_at is not None:
            items = [msg for msg in items if msg.created_at <= to_at]
        if to_before is not None:
            items = [msg for msg in items if msg.created_at < to_before]
        if all_conversations:
            return items[after : after + limit]
        return items[:limit]

    async def submit(
        self,
        owner_id: UUID,
        key: UUID,
        text: str,
        trace_id: UUID,
        *,
        attachment_ids: tuple[UUID, ...] = (),
    ) -> Turn:
        del attachment_ids
        raise NotImplementedError

    async def cancel(self, owner_id: UUID, turn_id: UUID) -> Turn:
        raise NotImplementedError

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[ChatEvent]:
        if owner_id not in self._events:
            raise ChatMissing
        return [e for e in self._events[owner_id] if e.seq > after][:limit]


def _fixture():
    store = MemoryNormalizedAuthStore()
    app = create_app(origin=ORIGIN)
    service = install_auth(app, AuthSettings(origin=ORIGIN, attempt_limit=100), store)
    token = "synthetic-realtime-setup-token-with-sufficient-entropy-123456"
    import asyncio

    asyncio.run(service.bootstrap(token, 4102444800))
    owner_id = store.pending_owner_id
    chat = _InMemoryHistoryChat(owner_id)
    app.state.chat = chat
    return app, store, chat, token


def _timezone_resolver(timezone: str) -> ServerTimezoneResolver:
    resolver = ServerTimezoneResolver(
        InMemoryServerTimezoneStore(), Path("unused.yaml")
    )
    resolver.set_snapshot(ServerTimezoneSnapshot(timezone, 1, ZoneInfo(timezone)))
    return resolver


def _set_chat_messages(
    chat: _InMemoryHistoryChat, entries: list[tuple[datetime, str]]
) -> list[Message]:
    turn_id = uuid4()
    messages = [
        Message(
            id=uuid4(),
            conversation_id=chat.active_conv.id,
            turn_id=turn_id,
            sequence=index + 1,
            role="user",
            text=text,
            state="succeeded",
            error_code=None,
            created_at=created_at,
            version=1,
        )
        for index, (created_at, text) in enumerate(entries)
    ]
    chat._conversations = {chat.active_conv.id: (chat.owner_id, chat.active_conv)}
    chat._messages = {chat.active_conv.id: messages}
    return messages


def test_rest_ws_and_sse_share_event_envelope_and_honor_cursor_replay() -> None:
    app, _store, _chat, token = _fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200

        rest_all = client.get("/api/v1/events", params={"after": 0})
        assert rest_all.status_code == 200
        assert rest_all.headers["Cache-Control"] == "no-store"
        rest_items = rest_all.json()["items"]
        assert [item["seq"] for item in rest_items] == [1, 2, 3]
        for item in rest_items:
            assert set(item) == ENVELOPE_KEYS
            assert item["schema_version"] == 1

        # WS cursor replay starting after seq=1 must only yield seq 2 and 3, with identical envelope.
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws?after=1",
            headers={"Origin": ORIGIN},
        ) as socket:
            ws_first = socket.receive_json()
            ws_second = socket.receive_json()
            assert ws_first == rest_items[1]
            assert ws_second == rest_items[2]
            assert socket.receive_json() == {"type": "keepalive"}

        # SSE cursor replay via query/Last-Event-ID yields identical envelope after seq=2.
        with client.stream(
            "GET",
            "/api/v1/events/stream?after=2",
            headers={"Last-Event-ID": "2"},
        ) as sse:
            assert sse.status_code == 200
            assert sse.headers["Cache-Control"] == "no-store"
            data_line = ""
            for line in sse.iter_lines():
                if line.startswith("data: "):
                    data_line = line.removeprefix("data: ")
                    break
            import json

            assert json.loads(data_line) == rest_items[2]


def test_revoked_session_cannot_reconnect_ws_sse_or_rest() -> None:
    app, _store, _chat, token = _fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        saved_session = client.cookies.get("__Host-pda-session")
        assert saved_session is not None
        assert post(client, "revoke-all").status_code == 200

        # Restore revoked cookie to simulate a stale/cancelled client attempting reconnect.
        client.cookies.set("__Host-pda-session", saved_session)

        assert client.get("/api/v1/events").status_code == 401
        assert client.get("/api/v1/events/stream?after=0").status_code == 401
        assert client.get("/api/v1/conversations").status_code == 401
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                "wss://testserver/api/v1/events/ws?after=0",
                headers={"Origin": ORIGIN},
            ),
        ):
            pass


def test_history_list_reopen_search_date_filter_and_owner_isolation() -> None:
    app, _store, chat, token = _fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200

        # List persistent conversations with cursor paging (owner-scoped only; other_conv must not appear).
        conv_page_1 = client.get("/api/v1/conversations", params={"limit": 1})
        assert conv_page_1.status_code == 200
        assert conv_page_1.headers["Cache-Control"] == "no-store"
        assert conv_page_1.json()["next_cursor"] == 1
        conv_page_2 = client.get(
            "/api/v1/conversations",
            params={"limit": 1, "after": conv_page_1.json()["next_cursor"]},
        )
        assert conv_page_2.status_code == 200
        assert conv_page_2.json()["next_cursor"] is None
        ids = [
            item["id"]
            for item in [*conv_page_1.json()["items"], *conv_page_2.json()["items"]]
        ]
        assert str(chat.active_conv.id) in ids
        assert str(chat.archived_conv.id) in ids
        assert str(chat.other_conv.id) not in ids

        # Cursor paging on global history messages (scope=all).
        hist_p1 = client.get("/api/v1/messages", params={"scope": "all", "limit": 2})
        assert hist_p1.status_code == 200
        assert hist_p1.json()["next_cursor"] == 2
        hist_p2 = client.get(
            "/api/v1/messages",
            params={"scope": "all", "limit": 2, "after": hist_p1.json()["next_cursor"]},
        )
        assert hist_p2.status_code == 200
        assert hist_p2.json()["next_cursor"] is None
        assert len(hist_p1.json()["items"]) + len(hist_p2.json()["items"]) == 4

        # Reopen archived persistent conversation and read its messages.
        reopen = client.get(f"/api/v1/conversations/{chat.archived_conv.id}")
        assert reopen.status_code == 200
        assert reopen.json()["active"] is False

        reopen_messages = client.get(
            f"/api/v1/conversations/{chat.archived_conv.id}/messages"
        )
        assert reopen_messages.status_code == 200
        assert len(reopen_messages.json()["items"]) == 2
        assert (
            reopen_messages.json()["items"][0]["text"] == "어제 서버 점검 일정 알려줘"
        )

        # Another owner's conversation is isolated (404).
        assert (
            client.get(f"/api/v1/conversations/{chat.other_conv.id}").status_code == 404
        )
        assert (
            client.get(
                f"/api/v1/conversations/{chat.other_conv.id}/messages"
            ).status_code
            == 404
        )

        # Global history search across persistent conversations with keyword & date range.
        keyword_search = client.get(
            "/api/v1/messages", params={"scope": "all", "q": "점검"}
        )
        assert keyword_search.status_code == 200
        assert keyword_search.headers["Cache-Control"] == "no-store"
        texts = [item["text"] for item in keyword_search.json()["items"]]
        assert any("서버 점검" in text for text in texts)
        assert all("배포" not in text for text in texts)
        assert all("타 사용자" not in text for text in texts)

        # Date range filter (only recent messages from 2026-12-20).
        date_filtered = client.get(
            "/api/v1/messages",
            params={
                "scope": "all",
                "from": "2026-12-20T00:00:00Z",
                "to": "2026-12-20T23:59:59Z",
            },
        )
        assert date_filtered.status_code == 200
        assert len(date_filtered.json()["items"]) == 2
        assert all(
            item["conversation_id"] == str(chat.active_conv.id)
            for item in date_filtered.json()["items"]
        )

        # Invalid date range (from > to) rejected with 422.
        invalid_range = client.get(
            "/api/v1/messages",
            params={
                "scope": "all",
                "from": "2026-12-21T00:00:00Z",
                "to": "2026-12-20T00:00:00Z",
            },
        )
        assert invalid_range.status_code == 422


_BOUNDARY_ENTRIES = [
    (datetime(2026, 6, 14, 14, 59, 59, 999999, tzinfo=UTC), "before start keep"),
    (datetime(2026, 6, 14, 15, 0, 0, tzinfo=UTC), "start keep"),
    (datetime(2026, 6, 15, 14, 59, 59, 999999, tzinfo=UTC), "before end drop"),
    (datetime(2026, 6, 15, 15, 0, 0, tzinfo=UTC), "next midnight keep"),
]


def _message_endpoints(chat: _InMemoryHistoryChat) -> list[tuple[str, dict[str, str]]]:
    return [
        (f"/api/v1/conversations/{chat.active_conv.id}/messages", {}),
        ("/api/v1/messages", {"scope": "all"}),
    ]


def _get_page(
    client: TestClient,
    path: str,
    base_params: dict[str, str],
    params: dict[str, str],
):
    return client.get(path, params={**base_params, **params})


def test_message_date_filter_uses_server_timezone_boundaries_and_combines_with_query() -> (
    None
):
    app, _store, chat, token = _fixture()
    messages = _set_chat_messages(chat, _BOUNDARY_ENTRIES)
    ids_by_text = {message.text: str(message.id) for message in messages}
    all_ids = {str(message.id) for message in messages}
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        for path, base_params in _message_endpoints(chat):
            day = _get_page(
                client,
                path,
                base_params,
                {"from_date": "2026-06-15", "to_date": "2026-06-15"},
            )
            assert day.status_code == 200
            assert {item["id"] for item in day.json()["items"]} == {
                ids_by_text["start keep"],
                ids_by_text["before end drop"],
            }

            from_only = _get_page(
                client, path, base_params, {"from_date": "2026-06-15"}
            )
            assert from_only.status_code == 200
            assert {item["id"] for item in from_only.json()["items"]} == {
                ids_by_text["start keep"],
                ids_by_text["before end drop"],
                ids_by_text["next midnight keep"],
            }

            to_only = _get_page(client, path, base_params, {"to_date": "2026-06-15"})
            assert to_only.status_code == 200
            assert {item["id"] for item in to_only.json()["items"]} == {
                ids_by_text["before start keep"],
                ids_by_text["start keep"],
                ids_by_text["before end drop"],
            }

            multi_day = _get_page(
                client,
                path,
                base_params,
                {"from_date": "2026-06-14", "to_date": "2026-06-16"},
            )
            assert multi_day.status_code == 200
            assert {item["id"] for item in multi_day.json()["items"]} == all_ids

            with_query = _get_page(
                client,
                path,
                base_params,
                {"from_date": "2026-06-15", "to_date": "2026-06-15", "q": "keep"},
            )
            assert with_query.status_code == 200
            assert [item["id"] for item in with_query.json()["items"]] == [
                ids_by_text["start keep"]
            ]

            instant_range = _get_page(
                client,
                path,
                base_params,
                {"from": "2026-06-14T15:00:00Z", "to": "2026-06-15T15:00:00Z"},
            )
            assert instant_range.status_code == 200
            assert {item["id"] for item in instant_range.json()["items"]} == {
                ids_by_text["start keep"],
                ids_by_text["before end drop"],
                ids_by_text["next midnight keep"],
            }


def test_message_date_filter_validation_matrix() -> None:
    app, _store, chat, token = _fixture()
    _set_chat_messages(chat, _BOUNDARY_ENTRIES)
    invalid_cases = [
        {"from": "2026-06-15T00:00:00Z", "from_date": "2026-06-15"},
        {"to": "2026-06-15T00:00:00Z", "to_date": "2026-06-15"},
        {"from": "2026-06-15T00:00:00Z", "to_date": "2026-06-15"},
        {"from_date": "2026-06-15", "to": "2026-06-15T00:00:00Z"},
        {"from_date": "2026-1-1"},
        {"from_date": "2026-13-01"},
        {"from_date": "2026-02-30"},
        {"from_date": "not-a-date"},
        {"to_date": "2026-1-1"},
        {"to_date": "2026-13-01"},
        {"to_date": "2026-02-30"},
        {"to_date": "not-a-date"},
        {"from_date": "2026-06-16", "to_date": "2026-06-15"},
        {"to_date": "9999-12-31"},
    ]
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        for path, base_params in _message_endpoints(chat):
            for case in invalid_cases:
                response = client.get(path, params={**base_params, **case})
                assert response.status_code == 422, (path, case, response.text)

            same_day = client.get(
                path,
                params={
                    **base_params,
                    "from_date": "2026-06-15",
                    "to_date": "2026-06-15",
                },
            )
            assert same_day.status_code == 200

            instant = client.get(
                path,
                params={
                    **base_params,
                    "from": "2026-06-15T00:00:00Z",
                    "to": "2026-06-15T01:00:00Z",
                },
            )
            assert instant.status_code == 200


@pytest.mark.parametrize(
    ("day", "entries", "expected_texts"),
    [
        (
            "2026-03-08",
            [
                (datetime(2026, 3, 8, 4, 59, 59, 999999, tzinfo=UTC), "before start"),
                (datetime(2026, 3, 8, 5, 0, 0, tzinfo=UTC), "start"),
                (datetime(2026, 3, 8, 12, 0, 0, tzinfo=UTC), "midday"),
                (datetime(2026, 3, 9, 3, 59, 59, 999999, tzinfo=UTC), "before end"),
                (datetime(2026, 3, 9, 4, 0, 0, tzinfo=UTC), "next midnight"),
            ],
            {"start", "midday", "before end"},
        ),
        (
            "2026-11-01",
            [
                (datetime(2026, 11, 1, 3, 59, 59, 999999, tzinfo=UTC), "before start"),
                (datetime(2026, 11, 1, 4, 0, 0, tzinfo=UTC), "start"),
                (datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC), "midday"),
                (datetime(2026, 11, 2, 4, 59, 59, 999999, tzinfo=UTC), "before end"),
                (datetime(2026, 11, 2, 5, 0, 0, tzinfo=UTC), "next midnight"),
            ],
            {"start", "midday", "before end"},
        ),
    ],
)
def test_message_date_filter_handles_dst_transitions(
    day: str,
    entries: list[tuple[datetime, str]],
    expected_texts: set[str],
) -> None:
    app, _store, chat, token = _fixture()
    app.state.server_timezone_resolver = _timezone_resolver("America/New_York")
    _set_chat_messages(chat, entries)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        for path, base_params in _message_endpoints(chat):
            response = client.get(
                path,
                params={**base_params, "from_date": day, "to_date": day},
            )
            assert response.status_code == 200
            assert {item["text"] for item in response.json()["items"]} == expected_texts


def test_message_date_filter_follows_live_timezone_change() -> None:
    app, _store, chat, token = _fixture()
    resolver = _timezone_resolver("Asia/Seoul")
    app.state.server_timezone_resolver = resolver
    _set_chat_messages(
        chat,
        [
            (datetime(2026, 6, 14, 16, 0, 0, tzinfo=UTC), "seoul-only"),
            (datetime(2026, 6, 15, 5, 0, 0, tzinfo=UTC), "both"),
            (datetime(2026, 6, 15, 16, 0, 0, tzinfo=UTC), "new-york-only"),
        ],
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        for path, base_params in _message_endpoints(chat):
            seoul = client.get(
                path,
                params={
                    **base_params,
                    "from_date": "2026-06-15",
                    "to_date": "2026-06-15",
                },
            )
            assert seoul.status_code == 200
            assert {item["text"] for item in seoul.json()["items"]} == {
                "seoul-only",
                "both",
            }

            resolver.set_snapshot(
                ServerTimezoneSnapshot(
                    "America/New_York", 2, ZoneInfo("America/New_York")
                )
            )

            new_york = client.get(
                path,
                params={
                    **base_params,
                    "from_date": "2026-06-15",
                    "to_date": "2026-06-15",
                },
            )
            assert new_york.status_code == 200
            assert {item["text"] for item in new_york.json()["items"]} == {
                "both",
                "new-york-only",
            }

            resolver.set_snapshot(
                ServerTimezoneSnapshot("Asia/Seoul", 3, ZoneInfo("Asia/Seoul"))
            )


def test_event_streams_are_strictly_scoped_per_owner() -> None:
    app, _store, chat, token = _fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        rest_events = client.get("/api/v1/events", params={"after": 0}).json()["items"]
        assert all(
            "타인 이벤트" not in str(event.get("payload", {})) for event in rest_events
        )
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws?after=0",
            headers={"Origin": ORIGIN},
        ) as socket:
            received = [socket.receive_json() for _ in range(3)]
            assert all(
                "타인 이벤트" not in str(event.get("payload", {})) for event in received
            )
            assert socket.receive_json() == {"type": "keepalive"}
    assert chat.other_owner_id != chat.owner_id


def test_postgres_chat_decrypts_for_search_and_enforces_owner_scope(
    postgres_dsn: str,
) -> None:
    import asyncio
    import secrets

    from sqlalchemy import insert

    from pda_persistence.alembic_runner import apply_migrations
    from pda_persistence.db import create_engine, create_sessionmaker
    from pda_persistence.postgres import PostgresChat
    from pda_persistence.schema import chat_job, conversation, message, owner, persona
    from pda_persistence.settings import ChatCipher

    cipher = ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    owner_id = uuid4()
    persona_id = uuid4()
    conv_a = uuid4()
    conv_b = uuid4()
    turn_a = uuid4()
    turn_b = uuid4()
    msg_a_id = uuid4()
    msg_b_id = uuid4()
    now = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    cipher_a, kv_a = cipher.encrypt("홈랩 Prometheus 알림 점검", msg_a_id.bytes)
    cipher_b, kv_b = cipher.encrypt("오늘 점심 메뉴 추천", msg_b_id.bytes)

    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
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
                for index, (conv_id, turn_id) in enumerate(
                    ((conv_a, turn_a), (conv_b, turn_b))
                ):
                    await session.execute(
                        insert(conversation).values(
                            id=conv_id,
                            owner_id=owner_id,
                            persona_id=persona_id,
                            active=index == 0,
                        )
                    )
                    await session.execute(
                        insert(chat_job).values(
                            id=turn_id,
                            conversation_id=conv_id,
                            input_sequence=1,
                            idempotency_key=uuid4(),
                            trace_id=uuid4(),
                            state="succeeded",
                        )
                    )
                await session.execute(
                    insert(message).values(
                        id=msg_a_id,
                        conversation_id=conv_a,
                        turn_id=turn_a,
                        sequence=1,
                        role="user",
                        content_cipher=cipher_a,
                        key_version=kv_a,
                        created_at=now,
                    )
                )
                await session.execute(
                    insert(message).values(
                        id=msg_b_id,
                        conversation_id=conv_b,
                        turn_id=turn_b,
                        sequence=1,
                        role="user",
                        content_cipher=cipher_b,
                        key_version=kv_b,
                        created_at=now - timedelta(days=1),
                    )
                )
            store = PostgresChat(sessions, cipher)
            matched = await store.messages(
                owner_id,
                0,
                10,
                all_conversations=True,
                query="prometheus",
                from_at=now - timedelta(hours=1),
                to_at=now + timedelta(hours=1),
            )
            assert len(matched) == 1
            assert matched[0].id == msg_a_id
            assert matched[0].conversation_id == conv_a
            assert matched[0].text == "홈랩 Prometheus 알림 점검"
            exclusive = await store.messages(
                owner_id, 0, 10, all_conversations=True, to_before=now
            )
            assert [item.id for item in exclusive] == [msg_b_id]
            inclusive = await store.messages(
                owner_id, 0, 10, all_conversations=True, to_at=now
            )
            assert {item.id for item in inclusive} == {msg_a_id, msg_b_id}
            with pytest.raises(ChatMissing):
                await store.messages(owner_id, 0, 10, conversation_id=uuid4())
        finally:
            await engine.dispose()

    asyncio.run(exercise())
