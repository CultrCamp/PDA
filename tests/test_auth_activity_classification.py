"""Server-side user activity classification and throttled idle extension (#478 / V15)."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.websockets import WebSocket

from pda_api import auth as auth_module
from pda_api.auth import AuthSettings, install_auth, is_user_activity_request
from pda_api.main import create_app
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth_sessions import (
    MemorySessionTokenOps,
    PostgresSessionTokenOps,
)
from pda_persistence.auth_store import PostgresNormalizedAuthStore
from pda_persistence.db import create_engine, create_sessionmaker
from test_auth import ORIGIN, Authenticator, fixture, post, raw_sessions, setup


class FakeClock:
    def __init__(self) -> None:
        self.current = datetime.now(UTC)

    def __call__(self, now: float | None = None) -> datetime:
        if now is None:
            return self.current
        return datetime.fromtimestamp(now, tz=UTC)

    def advance(self, **kwargs: float) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(auth_module, "utc_now", fake)
    return fake


def _request(
    method: str,
    path: str,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers or [],
            "scheme": "https",
            "server": ("testserver", 443),
            "client": ("127.0.0.1", 12345),
            "root_path": "",
            "http_version": "1.1",
        }
    )


def _websocket(path: str) -> WebSocket:
    async def receive() -> dict[str, Any]:
        return {"type": "websocket.disconnect"}

    async def send(_message: Any) -> None:
        return None

    return WebSocket(
        {
            "type": "websocket",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [],
            "scheme": "wss",
            "server": ("testserver", 443),
            "client": ("127.0.0.1", 12345),
            "root_path": "",
            "subprotocols": [],
        },
        receive,
        send,
    )


def _csrf(client: Any) -> str:
    return client.cookies.get("__Host-pda-csrf") or ""


def _authorize(
    client: TestClient,
    app: Any,
    method: str,
    path: str,
    *,
    revalidate: bool = False,
) -> UUID:
    cookie = client.cookies.get("__Host-pda-session") or ""
    csrf = _csrf(client)
    request = _request(
        method,
        path,
        headers=[
            (b"host", b"testserver"),
            (b"origin", ORIGIN.encode()),
            (b"cookie", f"__Host-pda-session={cookie}".encode()),
            (b"x-csrf-token", csrf.encode()),
        ],
    )
    return asyncio.run(app.state.auth.authorize(request, revalidate=revalidate))


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/v1/turns"),
        ("POST", "/api/v1/chat/messages"),
        ("PUT", "/api/v1/turns/1/cancellation"),
        ("POST", "/api/v1/voice/input"),
        ("POST", "/api/v1/voice/commit"),
        ("PUT", "/api/v1/settings/expression"),
        ("PATCH", "/api/v1/characters/1/voice"),
        ("POST", "/api/v1/characters/1/activate"),
        ("POST", "/api/v1/providers"),
        ("PATCH", "/api/v1/providers/1"),
        ("POST", "/api/v1/integrations"),
        ("POST", "/api/v1/memories"),
        ("PATCH", "/api/v1/memories/1"),
        ("POST", "/api/v1/notifications/1/ack"),
        ("POST", "/api/v1/jobs/1/pause"),
        ("POST", "/api/v1/setup/complete"),
        ("PUT", "/api/v1/settings/timezone"),
        ("PUT", "/api/v1/diagnostics/context/settings"),
        ("DELETE", "/api/v1/diagnostics/context/captures"),
        ("POST", "/api/v1/vision/frames"),
        ("DELETE", "/api/v1/attachments/1"),
    ],
)
def test_mutating_user_routes_are_user_activity(method: str, path: str) -> None:
    assert is_user_activity_request(_request(method, path)) is True


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/messages"),
        ("GET", "/api/v1/conversations"),
        ("GET", "/api/v1/jobs"),
        ("GET", "/api/v1/diagnostics/context/summary"),
        ("GET", "/api/v1/voice/capabilities"),
        ("GET", "/api/v1/runtime"),
        ("GET", "/api/v1/events"),
        ("GET", "/api/v1/events/stream"),
        ("GET", "/api/v1/auth/status"),
        ("HEAD", "/api/v1/settings/expression"),
        ("OPTIONS", "/api/v1/settings/expression"),
        ("POST", "/api/v1/auth/rotate"),
        ("POST", "/api/v1/auth/sessions"),
        ("POST", "/api/v1/auth/credentials"),
        ("POST", "/api/v1/auth/device-proof-options"),
        ("POST", "/api/v1/auth/device-proof-complete"),
        ("POST", "/api/v1/auth/device-proof/complete"),
        ("POST", "/api/v1/auth/connection-ticket"),
        ("POST", "/api/v1/auth/logout"),
        ("POST", "/api/v1/tools/calls"),
        ("POST", "/api/v1/internal/tasks"),
    ],
)
def test_reads_polling_auth_and_internal_routes_are_not_activity(
    method: str, path: str
) -> None:
    assert is_user_activity_request(_request(method, path)) is False


def test_websocket_handshake_is_not_activity() -> None:
    assert is_user_activity_request(_websocket("/api/v1/events/ws")) is False
    assert is_user_activity_request(_websocket("/api/v1/voice/ws")) is False


def test_client_supplied_activity_headers_and_timestamps_are_ignored() -> None:
    request = _request(
        "GET",
        "/api/v1/messages",
        headers=[
            (b"x-user-activity", b"true"),
            (b"x-client-timestamp", str(int(time.time())).encode()),
            (b"x-last-activity-at", b"2099-01-01T00:00:00Z"),
        ],
    )
    assert is_user_activity_request(request) is False


def test_non_activity_traffic_does_not_extend_idle_and_session_expires(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(
        attempt_limit=100,
        idle_seconds=120,
        activity_write_interval_seconds=60,
    )

    class Events:
        async def events(self, *_args: Any) -> list[Any]:
            return []

        async def messages(self, *_args: Any, **_kwargs: Any) -> list[Any]:
            return []

    app.state.chat = Events()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        initial = raw_sessions(store)[0].last_activity_at
        assert initial == clock.current

        clock.advance(seconds=30)
        assert client.get("/api/v1/auth/status").json()["authenticated"] is True
        for path in (
            "/api/v1/messages",
            "/api/v1/jobs",
            "/api/v1/diagnostics/context/summary",
            "/api/v1/voice/capabilities",
            "/api/v1/runtime",
        ):
            response = client.get(
                path,
                headers={
                    "X-User-Activity": "true",
                    "X-Client-Timestamp": str(int(clock.current.timestamp())),
                },
            )
            assert response.status_code != 401, path
        # Reconnect/revalidation on the SSE path and WebSocket connect/keepalive
        # are explicitly non-activity.
        assert _authorize(client, app, "GET", "/api/v1/events/stream") is not None
        assert (
            _authorize(
                client, app, "GET", "/api/v1/events/stream", revalidate=True
            )
            is not None
        )
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws", headers={"Origin": ORIGIN}
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}
        # Auth proof/rotation/list commands never extend idle.
        assert post(client, "sessions").status_code == 200
        assert post(client, "credentials").status_code == 200
        assert post(client, "rotate").status_code == 200
        assert post(client, "device-proof-options").status_code in (401, 422)
        assert raw_sessions(store)[0].last_activity_at == initial

        clock.advance(seconds=91)
        assert client.get("/api/v1/auth/status").json()["authenticated"] is False
        expired = client.get("/api/v1/messages")
        assert expired.status_code == 401
        assert expired.json()["code"] == "session_idle_expired"
        assert raw_sessions(store)[0].last_activity_at == initial


def test_user_activity_mutations_extend_idle_on_server_clock(clock: FakeClock) -> None:
    app, store, token = fixture(
        attempt_limit=100,
        idle_seconds=120,
        activity_write_interval_seconds=60,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        initial = raw_sessions(store)[0].last_activity_at
        assert initial == clock.current

        clock.advance(seconds=90)
        response = client.put(
            "/api/v1/settings/expression",
            json={"expression_intensity": 0.5},
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": _csrf(client),
            },
        )
        assert response.status_code == 200
        first_activity = clock.current
        assert raw_sessions(store)[0].last_activity_at == first_activity
        assert client.get("/api/v1/messages").status_code != 401
        assert raw_sessions(store)[0].last_activity_at == first_activity

        clock.advance(seconds=90)
        turn = client.post(
            "/api/v1/turns",
            json={"text": "안녕"},
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": str(uuid4()),
            },
        )
        assert turn.status_code != 401
        second_activity = clock.current
        assert raw_sessions(store)[0].last_activity_at == second_activity

        clock.advance(seconds=90)
        assert _authorize(client, app, "POST", "/api/v1/voice/input") is not None
        third_activity = clock.current
        assert raw_sessions(store)[0].last_activity_at == third_activity

        clock.advance(seconds=90)
        assert (
            _authorize(
                client, app, "PATCH", f"/api/v1/characters/{uuid4()}/voice"
            )
            is not None
        )
        fourth_activity = clock.current
        assert raw_sessions(store)[0].last_activity_at == fourth_activity

        # Idle expiry is measured from the latest real activity, not from
        # polling or reconnect traffic.
        clock.advance(seconds=90)
        assert client.get("/api/v1/auth/status").json()["authenticated"] is True
        clock.advance(seconds=31)
        expired = client.get("/api/v1/messages")
        assert expired.status_code == 401
        assert expired.json()["code"] == "session_idle_expired"


def test_voice_session_marks_only_user_frames_as_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pda_api.voice import VoiceSession

    owner = uuid4()

    class Socket:
        def __init__(self, app: Any) -> None:
            self.app = app
            self.sent: list[dict[str, object]] = []

        async def send_json(self, data: dict[str, object]) -> None:
            self.sent.append(data)

    class Auth:
        def __init__(self) -> None:
            self.calls: list[bool | None] = []

        async def authorize(
            self,
            request: Any,
            *,
            revalidate: bool = False,
            record_user_activity: bool | None = None,
        ) -> UUID:
            del request, revalidate
            self.calls.append(record_user_activity)
            return owner

    auth = Auth()
    app = SimpleNamespace(
        state=SimpleNamespace(
            auth=auth,
            chat=SimpleNamespace(cancel=None),
            characters=None,
            providers_store=None,
        )
    )
    socket = Socket(app)
    session = VoiceSession(cast(Any, socket), owner)

    async def preferences(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"language": None}

    async def character_context(*_args: Any, **_kwargs: Any) -> tuple[None, None, None]:
        return None, None, None

    monkeypatch.setattr(
        "pda_api.voice_providers.speech_preferences", preferences, raising=False
    )
    monkeypatch.setattr(
        "pda_api.voice.active_character_context", character_context, raising=False
    )

    generation = str(uuid4())

    async def exercise() -> None:
        await session.handle(
            json.dumps(
                {
                    "schema_version": 1,
                    "type": "voice.start",
                    "generation_id": generation,
                    "seq": 0,
                    "payload": {"sample_rate": 24000},
                }
            )
        )
        assert auth.calls[-1] is True
        await session.handle(
            json.dumps(
                {
                    "schema_version": 1,
                    "type": "voice.output",
                    "generation_id": generation,
                    "seq": 1,
                    "payload": {"speech": True},
                }
            )
        )
        assert auth.calls[-1] is None

    asyncio.run(exercise())


def test_burst_activity_requests_are_throttled_on_memory(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    updates: list[datetime] = []
    original = MemorySessionTokenOps.record_activity

    async def counting(
        self: MemorySessionTokenOps,
        session_id: UUID,
        *,
        now: datetime,
        min_interval_seconds: int,
    ) -> bool:
        result = await original(
            self,
            session_id,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )
        if result:
            updates.append(now)
        return result

    monkeypatch.setattr(MemorySessionTokenOps, "record_activity", counting)
    app, store, token = fixture(
        attempt_limit=100,
        activity_write_interval_seconds=60,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        clock.advance(seconds=120)
        updates.clear()
        for _ in range(20):
            response = client.put(
                "/api/v1/settings/expression",
                json={"expression_intensity": 0.5},
                headers={
                    "Origin": ORIGIN,
                    "X-CSRF-Token": _csrf(client),
                },
            )
            assert response.status_code == 200
        assert len(updates) == 1
        assert updates[0] == clock.current
        assert raw_sessions(store)[0].last_activity_at == clock.current


def test_burst_activity_requests_are_throttled_on_postgres(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    monkeypatch.setattr(auth_module, "utc_now", clock)
    updates: list[datetime] = []
    original = PostgresSessionTokenOps.record_activity

    async def counting(
        self: PostgresSessionTokenOps,
        session_id: UUID,
        *,
        now: datetime,
        min_interval_seconds: int,
    ) -> bool:
        result = await original(
            self,
            session_id,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )
        if result:
            updates.append(now)
        return result

    monkeypatch.setattr(PostgresSessionTokenOps, "record_activity", counting)
    asyncio.run(_postgres_burst(postgres_dsn, clock, updates))


async def _postgres_burst(
    dsn: str, clock: FakeClock, updates: list[datetime]
) -> None:
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=4, pool_timeout=5.0, command_timeout=5.0)
    sessions = create_sessionmaker(engine)
    try:
        store = PostgresNormalizedAuthStore(sessions)
        app = create_app(origin=ORIGIN)
        install_auth(
            app,
            AuthSettings(
                origin=ORIGIN,
                attempt_limit=100,
                activity_write_interval_seconds=60,
            ),
            store,
        )
        token = "synthetic-activity-burst-setup-token-1234567890"
        await app.state.auth.bootstrap(token, time.time() + 600)
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url=ORIGIN
        ) as client:
            csrf = _csrf(client)
            options = await client.post(
                "/api/v1/auth/setup-options",
                json={"token": token},
                headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            )
            assert options.status_code == 200
            complete = await client.post(
                "/api/v1/auth/complete",
                json={
                    "credential": Authenticator().respond(
                        options.json(), register=True
                    )
                },
                headers={
                    "Origin": ORIGIN,
                    "X-CSRF-Token": _csrf(client),
                },
            )
            assert complete.status_code == 200
            clock.advance(seconds=120)
            updates.clear()
            for _ in range(20):
                response = await client.put(
                    "/api/v1/settings/expression",
                    json={"expression_intensity": 0.5},
                    headers={
                        "Origin": ORIGIN,
                        "X-CSRF-Token": _csrf(client),
                    },
                )
                assert response.status_code == 200
            assert len(updates) == 1
            assert updates[0] == clock.current
            async with store.transaction() as tx:
                owner = await tx.devices.get_owner()
                assert owner is not None
                records = await tx.sessions.list_sessions(owner.id)
                assert len(records) == 1
                assert records[0].last_activity_at == clock.current
    finally:
        await engine.dispose()
