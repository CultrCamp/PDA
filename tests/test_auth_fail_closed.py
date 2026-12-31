"""Fail-closed auth storage, rate limit, data loss and clock tests (#486)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID

import httpx2
import pytest
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from pda_api import auth as auth_module
from pda_api.auth import AuthService, AuthSettings, install_auth
from pda_api.main import create_app
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_store import (
    MemoryNormalizedAuthStore,
    NormalizedAuthStoreProtocol,
    NormalizedAuthTx,
    PostgresNormalizedAuthStore,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ServerEnvConfig, build_redis_client
from pda_persistence.schema import (
    auth_challenge,
    auth_meta,
    auth_session,
    session_token,
)
from test_auth import ORIGIN, Authenticator
from test_auth_device_binding import DeviceKey, _register_body

SETUP_TOKEN = "synthetic-fail-closed-setup-token-12345678901234567890"
PROTECTED_PATH = "/api/v1/settings/expression"


@dataclass
class _Backend:
    kind: str
    store: NormalizedAuthStoreProtocol
    memory: MemoryNormalizedAuthStore | None = None
    engine: AsyncEngine | None = None
    sessions: async_sessionmaker[AsyncSession] | None = None


class _FakeClock:
    def __init__(self) -> None:
        self.current = datetime.now(UTC)

    def __call__(self, now: float | None = None) -> datetime:
        if now is None:
            return self.current
        return datetime.fromtimestamp(now, tz=UTC)


class _FailingRateCredentials:
    def __init__(self, inner: object) -> None:
        self._inner = inner

    async def count_attempts(self, *args: Any, **kwargs: Any) -> int:
        raise AuthUnavailable

    async def try_record_attempt(self, *args: Any, **kwargs: Any) -> bool:
        raise AuthUnavailable

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _RateLimitOutageStore:
    def __init__(self, inner: NormalizedAuthStoreProtocol) -> None:
        self._inner = inner

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[NormalizedAuthTx]:
        async with self._inner.transaction() as tx:
            yield replace(
                tx,
                credentials=cast(Any, _FailingRateCredentials(tx.credentials)),
            )


@asynccontextmanager
async def _open_backend(kind: str, dsn: str | None) -> AsyncGenerator[_Backend]:
    if kind == "memory":
        memory = MemoryNormalizedAuthStore()
        yield _Backend(kind=kind, store=memory, memory=memory)
        return
    assert dsn is not None
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=4, pool_timeout=5.0, command_timeout=5.0)
    try:
        sessions = create_sessionmaker(engine)
        yield _Backend(
            kind=kind,
            store=PostgresNormalizedAuthStore(sessions),
            engine=engine,
            sessions=sessions,
        )
    finally:
        await engine.dispose()


@asynccontextmanager
async def _unreachable_store() -> AsyncGenerator[PostgresNormalizedAuthStore]:
    engine = create_engine(
        "postgresql://postgres@127.0.0.1:1/postgres?sslmode=disable",
        pool_size=1,
        pool_timeout=0.2,
        command_timeout=0.2,
    )
    try:
        yield PostgresNormalizedAuthStore(create_sessionmaker(engine))
    finally:
        await engine.dispose()


@pytest.fixture(params=["memory", "postgres"])
def backend_kind(request: pytest.FixtureRequest) -> tuple[str, str | None]:
    if request.param == "memory":
        return "memory", None
    return "postgres", request.getfixturevalue("postgres_dsn")


def _app(
    store: NormalizedAuthStoreProtocol,
    *,
    mode: Literal["enforce", "disabled"] = "enforce",
    **settings: Any,
) -> tuple[Any, AuthService]:
    app = create_app(origin=ORIGIN)
    service = install_auth(
        app,
        AuthSettings(origin=ORIGIN, mode=mode, attempt_limit=200, **settings),
        store,
    )
    return app, service


def _client(app: Any, cookies: Any = None) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=ORIGIN,
        cookies=cookies,
    )


async def _post(
    client: httpx2.AsyncClient,
    action: str,
    body: dict[str, Any] | None = None,
) -> httpx2.Response:
    return await client.post(
        f"/api/v1/auth/{action}",
        json=body or {},
        headers={
            "Origin": ORIGIN,
            "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", "") or "",
        },
    )


async def _bootstrap(service: AuthService) -> None:
    await service.bootstrap(SETUP_TOKEN, time.time() + 600)


async def _setup(client: httpx2.AsyncClient, device: Authenticator) -> httpx2.Response:
    options = await _post(client, "setup-options", {"token": SETUP_TOKEN})
    assert options.status_code == 200, options.text
    response = await _post(
        client,
        "complete",
        {"credential": device.respond(options.json(), register=True)},
    )
    assert response.status_code == 200, response.text
    return response


async def _register_device(
    client: httpx2.AsyncClient,
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any], DeviceKey]:
    key = DeviceKey()
    options = await _post(client, "device-register-options")
    assert options.status_code == 200, options.text
    data = options.json()
    iat = int((now or datetime.now(UTC)).timestamp())
    proof = key.proof(
        htm="POST",
        htu=f"{ORIGIN}/api/v1/auth/device-register",
        did=data["device_id"],
        sid=data["session_id"],
        challenge=data["challenge"],
        iat=iat,
    )
    response = await _post(
        client, "device-register", _register_body(key, data, proof=proof)
    )
    assert response.status_code == 200, response.text
    return response.json(), key


async def _device_request(
    client: httpx2.AsyncClient,
    method: str,
    path: str,
    key: DeviceKey,
    *,
    device_id: str,
    session_id: str,
    iat: int,
    body: dict[str, Any] | None = None,
) -> httpx2.Response:
    headers = {
        "X-PDA-Device-Proof": key.proof(
            htm=method,
            htu=f"{ORIGIN}{path}",
            did=device_id,
            sid=session_id,
            iat=iat,
        )
    }
    if method == "GET":
        return await client.get(path, headers=headers)
    headers["Origin"] = ORIGIN
    headers["X-CSRF-Token"] = client.cookies.get("__Host-pda-csrf", "") or ""
    return await client.put(path, json=body or {}, headers=headers)


async def _session_times(
    backend: _Backend, session_id: str
) -> tuple[datetime, datetime]:
    if backend.memory is not None:
        record = next(
            item
            for item in backend.memory.list_raw_sessions()
            if item.id == UUID(session_id)
        )
        return record.absolute_expires_at, record.last_activity_at
    assert backend.sessions is not None
    async with backend.sessions() as session:
        row = (
            await session.execute(
                select(
                    auth_session.c.absolute_expires_at,
                    auth_session.c.last_activity_at,
                ).where(auth_session.c.id == UUID(session_id))
            )
        ).one()
        return row.absolute_expires_at, row.last_activity_at


async def _wipe_sessions(backend: _Backend) -> None:
    if backend.memory is not None:
        backend.memory._state.sessions.clear()
        backend.memory._state.tokens.clear()
        backend.memory._state.credentials.challenges.clear()
        return
    assert backend.sessions is not None
    async with backend.sessions() as session, session.begin():
        await session.execute(delete(auth_challenge))
        await session.execute(delete(session_token))
        await session.execute(delete(auth_session))


async def _delete_auth_meta(backend: _Backend) -> None:
    if backend.memory is not None:
        backend.memory._state.devices.meta = None
        return
    assert backend.sessions is not None
    async with backend.sessions() as session, session.begin():
        await session.execute(delete(auth_meta))


async def _assert_store_outage(
    client: httpx2.AsyncClient,
    service: AuthService,
    csrf: str,
) -> None:
    status = await client.get("/api/v1/auth/status")
    assert status.status_code == 503
    assert status.json()["code"] == "auth_unavailable"

    for action, body in (
        ("login-options", {}),
        ("recover", {"code": "synthetic-recovery-code"}),
        ("reauth-options", {}),
        ("device-register-options", {}),
        ("complete", {"credential": {}}),
    ):
        response = await _post(client, action, body)
        assert response.status_code == 503, action
        assert response.json()["code"] == "auth_unavailable"

    protected = await client.get(PROTECTED_PATH)
    assert protected.status_code == 503
    assert protected.json()["code"] == "auth_unavailable"

    revoke = await client.post(
        "/api/v1/auth/revoke-all",
        json={},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
    )
    assert revoke.status_code == 503
    assert revoke.json()["code"] == "auth_unavailable"

    assert service.store is not None
    disabled_app, _ = _app(service.store, mode="disabled")
    async with _client(disabled_app) as disabled:
        response = await disabled.get(PROTECTED_PATH)
        assert response.status_code == 503
        assert response.json()["code"] == "auth_unavailable"
        response = await disabled.get("/api/v1/auth/status")
        assert response.status_code == 503
        assert response.json()["code"] == "auth_unavailable"
        response = await _post(disabled, "login-options")
        assert response.status_code == 503
        assert response.json()["code"] == "auth_unavailable"


def test_auth_store_outage_fails_closed_including_disabled(
    backend_kind: tuple[str, str | None],
) -> None:
    asyncio.run(_exercise_store_outage(*backend_kind))


async def _exercise_store_outage(kind: str, dsn: str | None) -> None:
    async with _open_backend(kind, dsn) as backend:
        app, service = _app(backend.store)
        await _bootstrap(service)
        device = Authenticator()
        async with _client(app) as client:
            await _setup(client, device)
            assert (await client.get(PROTECTED_PATH)).status_code == 200
            csrf = client.cookies.get("__Host-pda-csrf", "") or ""
            if backend.memory is not None:
                backend.memory.available = False
                try:
                    await _assert_store_outage(client, service, csrf)
                finally:
                    backend.memory.available = True
            else:
                async with _unreachable_store() as unreachable:
                    service.store = unreachable
                    try:
                        await _assert_store_outage(client, service, csrf)
                    finally:
                        service.store = backend.store
            assert (await client.get(PROTECTED_PATH)).status_code == 200


def test_redis_outage_does_not_affect_auth(
    backend_kind: tuple[str, str | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_exercise_redis_outage(*backend_kind, monkeypatch=monkeypatch))


async def _exercise_redis_outage(
    kind: str,
    dsn: str | None,
    *,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = ServerEnvConfig(
        postgres_host="127.0.0.1",
        postgres_database="postgres",
        postgres_username="postgres",
        redis_host="127.0.0.1",
        redis_port=1,
    )
    broken = build_redis_client(config)
    assert broken is not None
    try:
        with pytest.raises((RedisError, OSError, TimeoutError)):
            await broken.ping()
    finally:
        await broken.aclose()

    async def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("authentication must not depend on Redis")

    monkeypatch.setattr(Redis, "execute_command", forbidden)

    async with _open_backend(kind, dsn) as backend:
        app, service = _app(backend.store)
        await _bootstrap(service)
        device = Authenticator()
        async with _client(app) as first:
            await _setup(first, device)
            status = await first.get("/api/v1/auth/status")
            assert status.status_code == 200
            assert status.json()["authenticated"] is True
            registered, key = await _register_device(first)
            status = await first.get("/api/v1/auth/status")
            assert status.status_code == 200
            payload = status.json()
            assert payload["authenticated"] is True
            assert payload["assurance_level"] == 1
            assert payload["device_trusted"] is True
            assert payload["device_key_state"] == "active"
            verified = await _device_request(
                first,
                "GET",
                PROTECTED_PATH,
                key,
                device_id=registered["device_id"],
                session_id=registered["session_id"],
                iat=int(datetime.now(UTC).timestamp()),
            )
            assert verified.status_code == 200
            missing = await first.get(PROTECTED_PATH)
            assert missing.status_code == 401
            assert missing.json()["code"] == "device_proof_required"

            async with _client(app) as second:
                options = await _post(second, "login-options")
                assert options.status_code == 200
                complete = await _post(
                    second,
                    "complete",
                    {"credential": device.respond(options.json())},
                )
                assert complete.status_code == 200, complete.text
                status = await second.get("/api/v1/auth/status")
                assert status.status_code == 200
                assert status.json()["authenticated"] is True
                assert status.json()["assurance_level"] == 0


def test_rate_limit_store_outage_rejects_auth_commands(
    backend_kind: tuple[str, str | None],
) -> None:
    asyncio.run(_exercise_rate_limit_outage(*backend_kind))


async def _exercise_rate_limit_outage(kind: str, dsn: str | None) -> None:
    async with _open_backend(kind, dsn) as backend:
        app, service = _app(backend.store)
        await _bootstrap(service)
        device = Authenticator()
        async with _client(app) as client:
            await _setup(client, device)
            outage = _RateLimitOutageStore(backend.store)
            service.store = outage
            for action, body in (
                ("login-options", {}),
                ("recover", {"code": "synthetic-recovery-code"}),
                ("reauth-options", {}),
                ("device-register-options", {}),
                ("complete", {"credential": {}}),
            ):
                response = await _post(client, action, body)
                assert response.status_code == 503, action
                assert response.json()["code"] == "auth_unavailable"

            disabled_app, _ = _app(outage, mode="disabled")
            async with _client(disabled_app) as disabled:
                response = await disabled.get(PROTECTED_PATH)
                assert response.status_code == 503
                assert response.json()["code"] == "auth_unavailable"


def test_session_store_data_loss_rejects_cookies_and_missing_meta_fails_closed(
    backend_kind: tuple[str, str | None],
) -> None:
    asyncio.run(_exercise_data_loss(*backend_kind))


async def _exercise_data_loss(kind: str, dsn: str | None) -> None:
    async with _open_backend(kind, dsn) as backend:
        app, service = _app(backend.store)
        await _bootstrap(service)
        device = Authenticator()
        async with _client(app) as client:
            await _setup(client, device)
            assert (await client.get(PROTECTED_PATH)).status_code == 200

            await _wipe_sessions(backend)
            status = await client.get("/api/v1/auth/status")
            assert status.status_code == 200
            assert status.json()["authenticated"] is False
            protected = await client.get(PROTECTED_PATH)
            assert protected.status_code == 401
            assert protected.json()["code"] == "session_missing"

            options = await _post(client, "login-options")
            assert options.status_code == 200
            complete = await _post(
                client,
                "complete",
                {"credential": device.respond(options.json())},
            )
            assert complete.status_code == 200, complete.text
            assert (await client.get(PROTECTED_PATH)).status_code == 200

            await _delete_auth_meta(backend)
            csrf = client.cookies.get("__Host-pda-csrf", "") or ""
            response = await client.post(
                "/api/v1/auth/revoke-all",
                json={},
                headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            )
            assert response.status_code == 503
            assert response.json()["code"] == "auth_unavailable"


def test_clock_rollback_and_proof_iat_window(
    backend_kind: tuple[str, str | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(auth_module, "utc_now", clock)
    asyncio.run(_exercise_clock(*backend_kind, clock=clock))


async def _exercise_clock(
    kind: str,
    dsn: str | None,
    *,
    clock: _FakeClock,
) -> None:
    async with _open_backend(kind, dsn) as backend:
        app, service = _app(backend.store, activity_write_interval_seconds=0)
        await _bootstrap(service)
        device = Authenticator()
        async with _client(app) as client:
            await _setup(client, device)
            registered, key = await _register_device(client, now=clock.current)
            session_id = registered["session_id"]
            device_id = registered["device_id"]
            absolute, activity = await _session_times(backend, session_id)
            assert activity == clock.current

            clock.current = clock.current + timedelta(minutes=5)
            response = await _device_request(
                client,
                "PUT",
                PROTECTED_PATH,
                key,
                device_id=device_id,
                session_id=session_id,
                iat=int(clock.current.timestamp()),
                body={"expression_intensity": 0.5},
            )
            assert response.status_code == 200, response.text
            after_activity = clock.current
            absolute_after, activity_after = await _session_times(backend, session_id)
            assert absolute_after == absolute
            assert activity_after == after_activity

            clock.current = clock.current - timedelta(minutes=3)
            response = await _device_request(
                client,
                "PUT",
                PROTECTED_PATH,
                key,
                device_id=device_id,
                session_id=session_id,
                iat=int(clock.current.timestamp()),
                body={"expression_intensity": 0.4},
            )
            assert response.status_code == 200, response.text
            absolute_rolled, activity_rolled = await _session_times(backend, session_id)
            assert absolute_rolled == absolute
            assert activity_rolled == after_activity

            now = int(clock.current.timestamp())
            for iat in (now - 61, now + 61):
                response = await _device_request(
                    client,
                    "GET",
                    PROTECTED_PATH,
                    key,
                    device_id=device_id,
                    session_id=session_id,
                    iat=iat,
                )
                assert response.status_code == 401
                assert response.json()["code"] == "device_proof_invalid"
            valid = await _device_request(
                client,
                "GET",
                PROTECTED_PATH,
                key,
                device_id=device_id,
                session_id=session_id,
                iat=now,
            )
            assert valid.status_code == 200

            clock.current = absolute + timedelta(seconds=1)
            expired = await _device_request(
                client,
                "PUT",
                PROTECTED_PATH,
                key,
                device_id=device_id,
                session_id=session_id,
                iat=int(clock.current.timestamp()),
                body={"expression_intensity": 0.3},
            )
            assert expired.status_code == 401
            assert expired.json()["code"] == "session_expired"
            absolute_expired, activity_expired = await _session_times(
                backend, session_id
            )
            assert absolute_expired == absolute
            assert activity_expired == after_activity

            clock.current = after_activity
            absolute_restored, activity_restored = await _session_times(
                backend, session_id
            )
            assert absolute_restored == absolute
            assert activity_restored == after_activity


def test_postgres_restart_preserves_device_bound_session_and_challenge_atomicity(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_restart(postgres_dsn))


async def _exercise_restart(dsn: str) -> None:
    device = Authenticator()
    async with _open_backend("postgres", dsn) as first_backend:
        app, service = _app(first_backend.store)
        await _bootstrap(service)
        async with _client(app) as client:
            await _setup(client, device)
            registered, key = await _register_device(client)
            cookies = dict(client.cookies.items())
        async with _client(app) as login_client:
            options_response = await _post(login_client, "login-options")
            assert options_response.status_code == 200
            options = options_response.json()
            ceremony_cookies = dict(login_client.cookies.items())

    async with _open_backend("postgres", dsn) as second_backend:
        app, service = _app(second_backend.store)
        async with _client(app, cookies=cookies) as client:
            status = await client.get("/api/v1/auth/status")
            assert status.status_code == 200
            assert status.json()["authenticated"] is True
            assert status.json()["assurance_level"] == 1
            verified = await _device_request(
                client,
                "GET",
                PROTECTED_PATH,
                key,
                device_id=registered["device_id"],
                session_id=registered["session_id"],
                iat=int(datetime.now(UTC).timestamp()),
            )
            assert verified.status_code == 200

        credential = device.respond(options)
        async with (
            _client(app, cookies=ceremony_cookies) as first,
            _client(app, cookies=ceremony_cookies) as second,
        ):
            completed = await _post(first, "complete", {"credential": credential})
            assert completed.status_code == 200, completed.text
            replayed = await _post(second, "complete", {"credential": credential})
            assert replayed.status_code == 401
