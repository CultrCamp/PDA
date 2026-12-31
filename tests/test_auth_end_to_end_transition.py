"""End-to-end persistent device-bound auth transition and lifecycle tests (#487).

Covers the legacy 0046 ``auth_state`` -> 0047 transition and the
transition/lifecycle integration flow on PostgreSQL (PGlite): immediate
legacy session invalidation, existing Passkey login, explicit UV step-up,
Device registration, old-client blocking, Device Proof API use, silent
Level 1 reissue after idle/absolute expiry and client restart, connection
tickets with live WS/SSE revocation, UV step-up on sensitive routes, atomic
recovery and backup restore guard with UV-gated clearance. Full V1~V30
scenario tracking is recorded in ``docs/ROADMAP.md``.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from fido2.cose import ES256
from fido2.utils import websafe_encode
from fido2.webauthn import AttestedCredentialData, AuthenticatorData
from sqlalchemy import inspect, text
from starlette.websockets import WebSocketDisconnect

from pda_api import auth as auth_module
from pda_api.auth import AuthSettings, digest, install_auth, recovery_digest
from pda_api.main import create_app
from pda_api.providers import install_providers
from pda_persistence.alembic_runner import (
    apply_migrations,
    head_revision,
    migration_config,
)
from pda_persistence.auth_devices import RevocationRecord
from pda_persistence.auth_restore import (
    capture_auth_backup_manifest,
    clear_restore_guard_after_uv,
    is_restore_guard_active,
    verify_and_apply_auth_restore,
)
from pda_persistence.auth_store import PostgresNormalizedAuthStore
from pda_persistence.db import create_null_pool_engine, create_sessionmaker
from test_auth import ORIGIN, Authenticator, post, setup
from test_auth_device_binding import DeviceKey

PRE_MIGRATION_REVISION = "9f3b7c2e5a81"
LEGACY_TOKEN = "legacy-session-token-" + "a" * 32
LEGACY_CSRF = "legacy-csrf-token-" + "b" * 32
LEGACY_RECOVERY_CODE_ONE = "legacy-recovery-code-one"
LEGACY_RECOVERY_CODE_TWO = "legacy-recovery-code-two"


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


class _Events:
    async def events(self, *_args: Any) -> list[Any]:
        return []

    async def messages(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []


def _upgrade_to(sync_connection: Any, revision: str) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    command.upgrade(cfg, revision)


def _downgrade_to(sync_connection: Any, revision: str) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    command.downgrade(cfg, revision)


def _csrf(client: TestClient) -> str:
    return client.cookies.get("__Host-pda-csrf") or ""


def _proof(
    key: DeviceKey,
    *,
    htm: str,
    path: str,
    did: str,
    sid: str,
    clock: FakeClock | None = None,
    challenge: str | None = None,
    aud: str = ORIGIN,
) -> str:
    return key.proof(
        htm=htm,
        htu=f"{ORIGIN}{path}",
        did=did,
        sid=sid,
        challenge=challenge,
        aud=aud,
        iat=int(clock.current.timestamp()) if clock is not None else None,
    )


def _auth_post(
    client: TestClient,
    action: str,
    body: dict[str, Any] | None = None,
    *,
    key: DeviceKey | None = None,
    device_id: str | None = None,
    session_id: str | None = None,
    clock: FakeClock | None = None,
    path: str | None = None,
):
    target = path or f"/api/v1/auth/{action}"
    headers: dict[str, str] = {
        "Origin": ORIGIN,
        "X-CSRF-Token": _csrf(client),
    }
    if key is not None:
        assert device_id is not None and session_id is not None
        headers["X-PDA-Device-Proof"] = _proof(
            key,
            htm="POST",
            path=target,
            did=device_id,
            sid=session_id,
            clock=clock,
        )
    return client.post(target, json=body or {}, headers=headers)


def _register_body(
    key: DeviceKey,
    options: dict[str, Any],
    *,
    clock: FakeClock | None = None,
) -> dict[str, Any]:
    return {
        "name": "Transition Browser",
        "client_type": "web_browser",
        "key_id": key.key_id,
        "public_key_jwk": key.jwk,
        "protection": "software_non_extractable",
        "proof": _proof(
            key,
            htm="POST",
            path="/api/v1/auth/device-register",
            did=options["device_id"],
            sid=options["session_id"],
            clock=clock,
            challenge=options["challenge"],
        ),
    }


def _register_device(
    client: TestClient,
    key: DeviceKey,
    *,
    clock: FakeClock | None = None,
) -> dict[str, Any]:
    options_response = _auth_post(client, "device-register-options")
    assert options_response.status_code == 200, options_response.text
    options = options_response.json()
    response = _auth_post(
        client, "device-register", _register_body(key, options, clock=clock)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _step_up(
    client: TestClient,
    passkey: Authenticator,
    key: DeviceKey,
    *,
    device_id: str,
    session_id: str,
    action: str,
    clock: FakeClock | None = None,
) -> None:
    issued = _auth_post(
        client,
        "reauth-options",
        {"action": action},
        key=key,
        device_id=device_id,
        session_id=session_id,
        clock=clock,
    )
    assert issued.status_code == 200, issued.text
    options = issued.json()
    completed = client.post(
        "/api/v1/auth/complete",
        json={"credential": passkey.respond(options), "action": action},
        headers={
            "Origin": ORIGIN,
            "X-CSRF-Token": _csrf(client),
            "X-PDA-Device-Proof": _proof(
                key,
                htm="POST",
                path="/api/v1/auth/complete",
                did=device_id,
                sid=session_id,
                clock=clock,
            ),
        },
    )
    assert completed.status_code == 200, completed.text


def _complete_reissue(
    client: TestClient,
    key: DeviceKey,
    *,
    device_id: str,
    session_id: str,
    challenge: str,
    clock: FakeClock,
    path: str = "/api/v1/auth/device-proof/complete",
):
    return client.post(
        path,
        json={
            "device_id": device_id,
            "session_id": session_id,
            "challenge": challenge,
            "proof": _proof(
                key,
                htm="POST",
                path=path,
                did=device_id,
                sid=session_id,
                clock=clock,
                challenge=challenge,
            ),
        },
        headers={"Origin": ORIGIN, "X-CSRF-Token": _csrf(client)},
    )


def _legacy_credential(passkey: Authenticator) -> tuple[str, dict[str, Any]]:
    attested = AttestedCredentialData.create(
        bytes(16),
        passkey.id,
        ES256.from_cryptography_key(passkey.key.public_key()),
    )
    raw = bytes(attested)
    key = websafe_encode(passkey.id)
    entry: dict[str, Any] = {
        "id": key,
        "data": websafe_encode(raw),
        "counter": passkey.counter,
        "flags": 0x1D,
        "label": "Legacy Laptop",
        "revoked": False,
    }
    return key, entry


def _legacy_recovery(expires: datetime) -> tuple[str, dict[str, Any]]:
    salt = secrets.token_hex(16)
    digest_value = recovery_digest(salt, LEGACY_RECOVERY_CODE_ONE, iterations=1000)
    return salt, {
        "salt": salt,
        "digest": digest_value,
        "expires": expires.timestamp(),
        "used": False,
    }


def _legacy_recovery_two(expires: datetime) -> tuple[str, dict[str, Any]]:
    salt = secrets.token_hex(16)
    digest_value = recovery_digest(salt, LEGACY_RECOVERY_CODE_TWO, iterations=1000)
    return salt, {
        "salt": salt,
        "digest": digest_value,
        "expires": expires.timestamp(),
        "used": False,
    }


async def _seed_legacy_and_upgrade(
    dsn: str,
    *,
    passkey: Authenticator,
    owner_id: UUID,
    clock: FakeClock,
) -> None:
    engine = create_null_pool_engine(dsn)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(
                lambda sync: _upgrade_to(sync, PRE_MIGRATION_REVISION)
            )
            await connection.commit()

        credential_key, credential_entry = _legacy_credential(passkey)
        expires = clock.current + timedelta(days=365)
        salt_one, recovery_one = _legacy_recovery(expires)
        salt_two, recovery_two = _legacy_recovery_two(expires)
        state: dict[str, Any] = {
            "schema_version": 1,
            "owner_id": str(owner_id),
            "pending_owner_id": str(uuid4()),
            "credentials": {credential_key: credential_entry},
            "sessions": {
                digest(LEGACY_TOKEN): {
                    "id": str(uuid4()),
                    "secret_hash": digest(LEGACY_TOKEN),
                    "csrf_hash": digest(LEGACY_CSRF),
                    "credential_id": credential_key,
                    "issued": clock.current.timestamp() - 100,
                    "seen": clock.current.timestamp() - 10,
                    "expires": clock.current.timestamp() + 3600,
                    "verified": clock.current.timestamp() - 100,
                    "revoked": False,
                    "recovery": False,
                }
            },
            "challenges": {
                "legacy-challenge-" + "c" * 32: {
                    "purpose": "login",
                    "state": {"challenge": "legacy"},
                    "expires": clock.current.timestamp() + 120,
                    "binding": digest(LEGACY_TOKEN),
                }
            },
            "recovery": [recovery_one, recovery_two],
            "attempts": {"auth": [clock.current.timestamp() - 5]},
        }
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE auth_state SET state = CAST(:state AS jsonb) "
                    "WHERE singleton = true"
                ),
                {"state": json.dumps(state)},
            )
            await connection.execute(
                text(
                    "INSERT INTO auth_audit "
                    "(event, outcome, trace_id, occurred_at, actor_id, target_id, "
                    "status_code, reason) "
                    "VALUES ('login', 'ok', :trace, :at, :actor, 'owner', 200, "
                    "'existing')"
                ),
                {
                    "trace": uuid4(),
                    "at": clock.current - timedelta(days=1),
                    "actor": owner_id,
                },
            )

        async with engine.connect() as connection:
            await connection.run_sync(lambda sync: _upgrade_to(sync, "head"))
            await connection.commit()

        # 0047 downgrade must refuse to recreate auth_state.
        async with engine.connect() as connection:
            with pytest.raises(RuntimeError, match="pre-migration PostgreSQL backup"):
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, PRE_MIGRATION_REVISION)
                )
            await connection.rollback()

        async with engine.connect() as connection:
            tables = await connection.run_sync(
                lambda sync: set(inspect(sync).get_table_names())
            )
            assert "auth_state" not in tables
            revision = (
                await connection.execute(
                    text("SELECT version_num FROM alembic_version")
                )
            ).scalar_one()
            assert revision == head_revision()

            owner_row = (
                await connection.execute(
                    text("SELECT id FROM owner WHERE singleton = true")
                )
            ).one()
            assert owner_row.id == owner_id

            credential = (
                (
                    await connection.execute(
                        text(
                            "SELECT credential_id, label, sign_count, flags, "
                            "revoked_at FROM passkey_credential"
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert credential["credential_id"] == credential_key
            assert credential["label"] == "Legacy Laptop"
            assert credential["sign_count"] == 0
            assert credential["flags"] == 0x1D
            assert credential["revoked_at"] is None

            recovery_rows = (
                (
                    await connection.execute(
                        text(
                            "SELECT salt, digest, used_at, revoked_at "
                            "FROM recovery_code ORDER BY id"
                        )
                    )
                )
                .mappings()
                .all()
            )
            assert len(recovery_rows) == 2
            assert {(row["salt"], row["digest"]) for row in recovery_rows} == {
                (salt_one, recovery_one["digest"]),
                (salt_two, recovery_two["digest"]),
            }
            assert all(
                row["used_at"] is None and row["revoked_at"] is None
                for row in recovery_rows
            )

            audits = (
                (
                    await connection.execute(
                        text(
                            "SELECT event, outcome, actor_id, target_id, reason "
                            "FROM auth_audit ORDER BY id"
                        )
                    )
                )
                .mappings()
                .all()
            )
            assert audits[0]["event"] == "login"
            assert audits[0]["reason"] == "existing"
            migrated = next(row for row in audits if row["event"] == "auth.migrated")
            assert migrated["outcome"] == "ok"
            assert migrated["actor_id"] == owner_id
            assert migrated["target_id"] == "auth_state"
            assert "credentials=1 recovery=2" in migrated["reason"]
            assert (
                "discarded sessions=1 challenges=1 attempts=1" in (migrated["reason"])
            )
    finally:
        await engine.dispose()


async def _read_sessions(store: PostgresNormalizedAuthStore) -> list[Any]:
    async with store.transaction() as tx:
        owner = await tx.devices.get_owner()
        assert owner is not None
        return await tx.sessions.list_sessions(owner.id)


async def _read_session(
    store: PostgresNormalizedAuthStore, session_id: str | UUID
) -> Any:
    async with store.transaction() as tx:
        return await tx.sessions.lock_session(UUID(str(session_id)))


async def _read_devices(store: PostgresNormalizedAuthStore) -> list[Any]:
    async with store.transaction() as tx:
        owner = await tx.devices.get_owner()
        assert owner is not None
        return await tx.devices.list_devices(owner.id)


async def _read_device_keys(
    store: PostgresNormalizedAuthStore, device_id: str | UUID
) -> list[Any]:
    async with store.transaction() as tx:
        return await tx.devices.list_device_keys(UUID(str(device_id)))


async def _read_credentials(
    store: PostgresNormalizedAuthStore, *, active_only: bool = False
) -> list[Any]:
    async with store.transaction() as tx:
        owner = await tx.devices.get_owner()
        assert owner is not None
        return await tx.credentials.list_credentials(owner.id, active_only=active_only)


async def _read_active_recovery_codes(
    store: PostgresNormalizedAuthStore, *, now: datetime
) -> list[Any]:
    async with store.transaction() as tx:
        owner = await tx.devices.get_owner()
        assert owner is not None
        return await tx.credentials.list_active_recovery_codes(owner.id, now=now)


async def _read_active_challenge_count(
    store: PostgresNormalizedAuthStore, *, now: datetime
) -> int:
    async with store.transaction() as tx:
        return await tx.credentials.count_active_challenges(now=now)


async def _read_revocations(store: PostgresNormalizedAuthStore) -> list[Any]:
    async with store.transaction() as tx:
        return await tx.devices.list_revocations(limit=500)


async def _audit_events(store: PostgresNormalizedAuthStore) -> list[str]:
    async with store.transaction() as tx:
        # Audit events are append-only; use the transaction's session when
        # available through the store helper or fall back to direct SQL.
        devices: Any = tx.devices
        session = getattr(devices, "_session", None)
        if session is None:
            raise AssertionError("expected PostgreSQL auth transaction")
        rows = (
            (await session.execute(text("SELECT event FROM auth_audit ORDER BY id")))
            .scalars()
            .all()
        )
        return list(rows)


def _events_app(dsn: str) -> tuple[Any, PostgresNormalizedAuthStore, Any]:
    engine = create_null_pool_engine(dsn)
    store = PostgresNormalizedAuthStore(create_sessionmaker(engine))
    app = create_app(origin=ORIGIN)
    install_auth(
        app,
        AuthSettings(
            origin=ORIGIN,
            attempt_limit=100,
            activity_write_interval_seconds=0,
        ),
        store,
    )
    app.state.chat = _Events()
    install_providers(app, origin=ORIGIN)
    return app, store, engine


def _expect_disconnect(socket: Any, *, timeout: float = 5.0) -> float:
    started = time.monotonic()
    deadline = started + timeout
    while time.monotonic() < deadline:
        try:
            socket.receive_json()
        except WebSocketDisconnect:
            return time.monotonic() - started
    pytest.fail("websocket stayed open")
    return timeout


def _start_sse(
    client: TestClient,
    path: str,
    *,
    started: threading.Event,
    ended: threading.Event,
    errors: list[BaseException],
) -> threading.Thread:
    def reader() -> None:
        try:
            with client.stream("GET", path) as response:
                if response.status_code != 200:
                    raise AssertionError(
                        f"unexpected SSE status {response.status_code}"
                    )
                for line in response.iter_lines():
                    if line == ": keepalive":
                        started.set()
        except BaseException as exc:  # noqa: BLE001 - surfaced by the test
            errors.append(exc)
            started.set()
        finally:
            ended.set()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    return thread


def test_legacy_transition_to_device_bound_lifecycle(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    monkeypatch.setattr(auth_module, "utc_now", clock)
    passkey = Authenticator()
    owner_id = uuid4()
    asyncio.run(
        _seed_legacy_and_upgrade(
            postgres_dsn,
            passkey=passkey,
            owner_id=owner_id,
            clock=clock,
        )
    )

    app, store, engine = _events_app(postgres_dsn)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            # A legacy session cookie is dead on the very first request.
            client.cookies.set("__Host-pda-session", LEGACY_TOKEN)
            client.cookies.set("__Host-pda-csrf", LEGACY_CSRF)
            legacy = client.get("/api/v1/settings/expression")
            assert legacy.status_code == 401
            assert legacy.json()["code"] in {"session_missing", "session_revoked"}

            # Existing Passkey logs in at Level 0 without re-registration.
            client.cookies.clear()
            login_options = post(client, "login-options")
            assert login_options.status_code == 200
            login_complete = post(
                client,
                "complete",
                {"credential": passkey.respond(login_options.json())},
            )
            assert login_complete.status_code == 200, login_complete.text
            status = client.get("/api/v1/auth/status").json()
            assert status["authenticated"] is True
            assert status["assurance_level"] == 0
            assert status["device_id"] is None
            assert status["device_trusted"] is False
            assert status["session_id"]

            # Explicit UV step-up before device registration.
            reauth = post(
                client, "reauth-options", {"action": "device-register-options"}
            )
            assert reauth.status_code == 200, reauth.text
            reauth_complete = post(
                client,
                "complete",
                {
                    "credential": passkey.respond(reauth.json()),
                    "action": "device-register-options",
                },
            )
            assert reauth_complete.status_code == 200, reauth_complete.text

            device_key = DeviceKey()
            registered = _register_device(client, device_key, clock=clock)
            device_id = registered["device_id"]
            session_id = registered["session_id"]
            assert registered["assurance_level"] == 1
            assert registered["device_trusted"] is True
            status = client.get("/api/v1/auth/status").json()
            assert status["assurance_level"] == 1
            assert status["device_trusted"] is True
            assert status["device_key_state"] == "active"
            assert status["device_id"] == device_id
            assert status["session_id"] == session_id

            # Old clients without Device Proof cannot use the new session.
            missing_proof = client.get("/api/v1/settings/expression")
            assert missing_proof.status_code == 401
            assert missing_proof.json()["code"] == "device_proof_required"
            command_without_proof = client.post(
                "/api/v1/auth/sessions",
                json={},
                headers={"Origin": ORIGIN, "X-CSRF-Token": _csrf(client)},
            )
            assert command_without_proof.status_code == 401
            assert command_without_proof.json()["code"] == "device_proof_required"
            tool_without_proof = client.post(
                "/api/v1/tools/calls",
                json={"tool_id": "fixture", "arguments": {}},
                headers={
                    "Origin": ORIGIN,
                    "X-CSRF-Token": _csrf(client),
                    "Idempotency-Key": str(uuid4()),
                },
            )
            assert tool_without_proof.status_code == 401
            assert tool_without_proof.json()["code"] == "device_proof_required"
            # Stream connections from the registered trusted device are
            # accepted without a connection ticket.
            with client.stream("GET", "/api/v1/events/stream?after=0") as sse:
                assert sse.status_code == 200
                assert next(sse.iter_lines()) == ": keepalive"
            with client.websocket_connect(
                "wss://testserver/api/v1/events/ws",
                headers={"Origin": ORIGIN},
            ) as socket:
                assert socket.receive_json() == {"type": "keepalive"}

            # Valid Device Proof API use, including a user-activity mutation.
            api_proof = _proof(
                device_key,
                htm="GET",
                path="/api/v1/settings/expression",
                did=device_id,
                sid=session_id,
                clock=clock,
            )
            ok = client.get(
                "/api/v1/settings/expression",
                headers={"X-PDA-Device-Proof": api_proof},
            )
            assert ok.status_code == 200
            chat_proof = _proof(
                device_key,
                htm="GET",
                path="/api/v1/messages",
                did=device_id,
                sid=session_id,
                clock=clock,
            )
            chat_page = client.get(
                "/api/v1/messages",
                headers={"X-PDA-Device-Proof": chat_proof},
            )
            assert chat_page.status_code == 200
            assert chat_page.json()["items"] == []
            activity_proof = _proof(
                device_key,
                htm="PUT",
                path="/api/v1/settings/expression",
                did=device_id,
                sid=session_id,
                clock=clock,
            )
            activity = client.put(
                "/api/v1/settings/expression",
                json={"expression_intensity": 0.5},
                headers={
                    "Origin": ORIGIN,
                    "X-CSRF-Token": _csrf(client),
                    "X-PDA-Device-Proof": activity_proof,
                },
            )
            assert activity.status_code == 200

            # Level 1 idle (7d) and absolute (30d) expiry.
            clock.advance(days=7, seconds=1)
            assert client.get("/api/v1/auth/status").json()["authenticated"] is False
            idle_expired = _auth_post(
                client,
                "sessions",
                key=device_key,
                device_id=device_id,
                session_id=session_id,
                clock=clock,
            )
            assert idle_expired.status_code == 401
            assert idle_expired.json()["code"] == "session_idle_expired"
            clock.advance(days=23, hours=1)
            absolute_expired = _auth_post(
                client,
                "sessions",
                key=device_key,
                device_id=device_id,
                session_id=session_id,
                clock=clock,
            )
            assert absolute_expired.status_code == 401
            assert absolute_expired.json()["code"] == "session_expired"

            # Browser/PWA restart without cookies: silent Device Proof reissue.
            client.cookies.clear()
            missing_cookie = post(client, "device-proof-options")
            assert missing_cookie.status_code == 401
            assert missing_cookie.json()["code"] == "session_missing"
            options_response = post(
                client,
                "device-proof-options",
                {"device_id": device_id, "session_id": session_id},
            )
            assert options_response.status_code == 200, options_response.text
            options = options_response.json()
            reissued = _complete_reissue(
                client,
                device_key,
                device_id=device_id,
                session_id=session_id,
                challenge=options["challenge"],
                clock=clock,
                path="/api/v1/auth/device-proof/complete",
            )
            assert reissued.status_code == 200, reissued.text
            new_session_id = reissued.json()["session_id"]
            assert new_session_id != session_id
            assert reissued.json()["assurance_level"] == 1
            assert reissued.json()["device_trusted"] is True
            status = client.get("/api/v1/auth/status").json()
            assert status["authenticated"] is True
            assert status["assurance_level"] == 1
            assert status["step_up_required"] is True
            assert status["session_id"] == new_session_id
            assert status["device_id"] == device_id

            # New session still needs Device Proof.
            no_proof = client.get("/api/v1/settings/expression")
            assert no_proof.status_code == 401
            assert no_proof.json()["code"] == "device_proof_required"
            fresh_proof = _proof(
                device_key,
                htm="GET",
                path="/api/v1/settings/expression",
                did=device_id,
                sid=new_session_id,
                clock=clock,
            )
            assert (
                client.get(
                    "/api/v1/settings/expression",
                    headers={"X-PDA-Device-Proof": fresh_proof},
                ).status_code
                == 200
            )

            # Sensitive action UV enforcement, including non-auth routes.
            providers_body = {
                "provider_key": "transition-check",
                "endpoint": "https://provider.example.test/v1",
            }
            providers_stale = client.post(
                "/api/v1/providers",
                json=providers_body,
                headers={
                    "Origin": ORIGIN,
                    "X-CSRF-Token": _csrf(client),
                    "X-PDA-Device-Proof": _proof(
                        device_key,
                        htm="POST",
                        path="/api/v1/providers",
                        did=device_id,
                        sid=new_session_id,
                        clock=clock,
                    ),
                },
            )
            assert providers_stale.status_code == 403
            assert providers_stale.json()["code"] == "step_up_required"
            revoke_stale = _auth_post(
                client,
                "revoke-device",
                {"id": device_id},
                key=device_key,
                device_id=device_id,
                session_id=new_session_id,
                clock=clock,
            )
            assert revoke_stale.status_code == 401
            assert revoke_stale.json()["code"] == "step_up_required"

            # Prepare live WS/SSE connections and a pending reissue challenge.
            ws_ticket_response = _auth_post(
                client,
                "connection-ticket",
                {"purpose": "events_ws"},
                key=device_key,
                device_id=device_id,
                session_id=new_session_id,
                clock=clock,
            )
            assert ws_ticket_response.status_code == 200, ws_ticket_response.text
            ticket = ws_ticket_response.json()["ticket"]
            sse_ticket_response = _auth_post(
                client,
                "connection-ticket",
                {"purpose": "events_sse"},
                key=device_key,
                device_id=device_id,
                session_id=new_session_id,
                clock=clock,
            )
            assert sse_ticket_response.status_code == 200, sse_ticket_response.text
            sse_ticket = sse_ticket_response.json()["ticket"]
            pending_response = post(client, "device-proof-options")
            assert pending_response.status_code == 200, pending_response.text
            pending_challenge = pending_response.json()["challenge"]

            # Explicit UV step-up for the destructive device revocation.
            _step_up(
                client,
                passkey,
                device_key,
                device_id=device_id,
                session_id=new_session_id,
                action="revoke-device",
                clock=clock,
            )
            sse_started = threading.Event()
            sse_ended = threading.Event()
            sse_errors: list[BaseException] = []
            sse_thread = _start_sse(
                client,
                f"/api/v1/events/stream?after=0&ticket={sse_ticket}",
                started=sse_started,
                ended=sse_ended,
                errors=sse_errors,
            )
            assert sse_started.wait(timeout=5.0)
            with client.websocket_connect(
                f"wss://testserver/api/v1/events/ws?ticket={ticket}",
                headers={"Origin": ORIGIN},
            ) as socket:
                assert socket.receive_json() == {"type": "keepalive"}
                started = time.monotonic()
                revoked = _auth_post(
                    client,
                    "revoke-device",
                    {"id": device_id},
                    key=device_key,
                    device_id=device_id,
                    session_id=new_session_id,
                    clock=clock,
                )
                assert revoked.status_code == 200, revoked.text
                assert revoked.json()["ok"] is True
                assert revoked.json()["revoked_sessions"] >= 1
                assert revoked.json()["revoked_keys"] >= 1
                elapsed = _expect_disconnect(socket, timeout=5.0)
                assert elapsed <= 5.0
                assert sse_ended.wait(timeout=5.0)
                assert time.monotonic() - started <= 5.0
                sse_thread.join(timeout=1.0)
                assert not sse_errors

            # Subsequent reissue is blocked with device_revoked.
            blocked_reissue = _complete_reissue(
                client,
                device_key,
                device_id=device_id,
                session_id=new_session_id,
                challenge=pending_challenge,
                clock=clock,
            )
            assert blocked_reissue.status_code == 401
            assert blocked_reissue.json()["code"] == "device_revoked"
            blocked_options = post(
                client,
                "device-proof-options",
                {"device_id": device_id, "session_id": new_session_id},
            )
            assert blocked_options.status_code == 401
            assert blocked_options.json()["code"] in {
                "session_revoked",
                "session_missing",
            }

            # Recovery: preserved legacy code atomically revokes everything.
            login_options = post(client, "login-options")
            assert login_options.status_code == 200
            login_complete = post(
                client,
                "complete",
                {"credential": passkey.respond(login_options.json())},
            )
            assert login_complete.status_code == 200, login_complete.text
            second_key = DeviceKey()
            second_device = _register_device(client, second_key, clock=clock)
            second_device_id = second_device["device_id"]
            second_session_id = second_device["session_id"]
            pending = post(client, "device-proof-options")
            assert pending.status_code == 200, pending.text

            recovered = post(client, "recover", {"code": LEGACY_RECOVERY_CODE_ONE})
            assert recovered.status_code == 200, recovered.text
            assert recovered.json() == {
                "ok": True,
                "registration_required": True,
                "existing_passkeys_revoked": True,
            }

            active_sessions = asyncio.run(_read_sessions(store))
            assert len(active_sessions) == 1
            recovery_session = active_sessions[0]
            assert recovery_session.recovery is True
            assert recovery_session.binding_level == 0
            assert recovery_session.auth_method == "recovery"
            assert (
                recovery_session.absolute_expires_at - recovery_session.issued_at
                == timedelta(seconds=app.state.auth.settings.reauth_seconds)
            )
            assert (
                asyncio.run(_read_session(store, second_session_id)).revoked_at
                is not None
            )
            devices = asyncio.run(_read_devices(store))
            assert devices
            assert all(
                device.revoked_at is not None and device.trust_state == "revoked"
                for device in devices
            )
            keys = asyncio.run(_read_device_keys(store, second_device_id))
            assert keys
            assert all(key.revoked_at is not None for key in keys)
            assert (
                asyncio.run(_read_active_challenge_count(store, now=clock.current)) == 0
            )
            assert (
                asyncio.run(_read_active_recovery_codes(store, now=clock.current)) == []
            )
            credentials = asyncio.run(_read_credentials(store))
            assert credentials
            assert all(
                item.revoked_at is not None and item.revoked_reason == "recovery"
                for item in credentials
            )
            assert asyncio.run(_read_credentials(store, active_only=True)) == []
            entity_types = {
                record.entity_type for record in asyncio.run(_read_revocations(store))
            }
            assert {
                "auth_session",
                "device",
                "device_key",
                "passkey_credential",
            } <= entity_types

            status = client.get("/api/v1/auth/status").json()
            assert status["authenticated"] is False
            assert status["recovery_pending"] is True
            assert status["existing_passkeys_revoked"] is True
            for action in (
                "sessions",
                "credentials",
                "device-register-options",
                "recovery-codes",
                "connection-ticket",
            ):
                forbidden = post(client, action, {"purpose": "events_ws"})
                assert forbidden.status_code == 401, (action, forbidden.text)
            assert client.get("/api/v1/settings/expression").status_code == 401

            # New UV Passkey registration restores a normal session.
            register_options = post(client, "register-options")
            assert register_options.status_code == 200, register_options.text
            no_uv = Authenticator()
            no_uv_response = post(
                client,
                "complete",
                {
                    "credential": no_uv.respond(
                        register_options.json(),
                        register=True,
                        flags=AuthenticatorData.FLAG.UP | AuthenticatorData.FLAG.AT,
                    )
                },
            )
            assert no_uv_response.status_code == 401
            assert no_uv_response.json()["code"] in {
                "step_up_required",
                "invalid_credential",
            }
            still_recovery = asyncio.run(_read_sessions(store))
            assert len(still_recovery) == 1
            assert still_recovery[0].recovery is True

            replacement = Authenticator()
            register_options = post(client, "register-options")
            assert register_options.status_code == 200
            registered_again = post(
                client,
                "complete",
                {
                    "credential": replacement.respond(
                        register_options.json(), register=True
                    )
                },
            )
            assert registered_again.status_code == 200, registered_again.text
            active_sessions = asyncio.run(_read_sessions(store))
            assert len(active_sessions) == 1
            normal_session = active_sessions[0]
            assert normal_session.recovery is False
            assert normal_session.binding_level == 0
            assert normal_session.last_verified_at is not None
            assert (
                asyncio.run(_read_session(store, recovery_session.id)).revoked_at
                is not None
            )
            assert post(client, "sessions").status_code == 200
            assert post(client, "device-register-options").status_code == 200
    finally:
        asyncio.run(engine.dispose())


async def _backup_manifest(store: PostgresNormalizedAuthStore) -> Any:
    async with store.transaction() as tx:
        return await capture_auth_backup_manifest(tx)


async def _apply_restore(
    store: PostgresNormalizedAuthStore,
    *,
    known_high_water: int | None,
    external: list[RevocationRecord],
    expected_audit_count: int | None,
) -> Any:
    async with store.transaction() as tx:
        return await verify_and_apply_auth_restore(
            tx,
            known_high_water=known_high_water,
            external_revocations=external,
            expected_audit_count=expected_audit_count,
            now=datetime.now(UTC),
            trace_id=uuid4(),
            actor="operator",
        )


async def _guard_active(store: PostgresNormalizedAuthStore) -> bool:
    async with store.transaction() as tx:
        return await is_restore_guard_active(tx)


async def _clear_guard(
    store: PostgresNormalizedAuthStore,
    *,
    owner_id: UUID,
    session_id: UUID,
) -> None:
    async with store.transaction() as tx:
        await clear_restore_guard_after_uv(
            tx,
            owner_id=owner_id,
            session_id=session_id,
            now=datetime.now(UTC),
            trace_id=uuid4(),
        )


async def _clear_guard_denied(
    store: PostgresNormalizedAuthStore,
    *,
    owner_id: UUID,
    session_id: UUID,
) -> str:
    async with store.transaction() as tx:
        try:
            await clear_restore_guard_after_uv(
                tx,
                owner_id=owner_id,
                session_id=session_id,
                now=datetime.now(UTC),
                trace_id=uuid4(),
            )
        except ValueError as exc:
            return str(exc)
    raise AssertionError("restore guard clearance unexpectedly succeeded")


async def _owner_id(store: PostgresNormalizedAuthStore) -> UUID:
    async with store.transaction() as tx:
        owner = await tx.devices.get_owner()
        assert owner is not None
        return owner.id


def test_backup_restore_guard_and_uv_gated_clearance(postgres_dsn: str) -> None:
    asyncio.run(apply_migrations(postgres_dsn))
    app, store, engine = _events_app(postgres_dsn)
    token = "synthetic-transition-restore-token-1234567890"
    try:
        asyncio.run(app.state.auth.bootstrap(token, time.time() + 600))
        passkey = Authenticator()
        with TestClient(app, base_url=ORIGIN) as client:
            assert setup(client, token, passkey).status_code == 200
            registered = _register_device(client, DeviceKey())
            assert registered["assurance_level"] == 1
            owner_id = asyncio.run(_owner_id(store))

            # A second session is the target of the verified revocation replay.
            with TestClient(app, base_url=ORIGIN) as second:
                login_options = post(second, "login-options")
                assert login_options.status_code == 200
                login_complete = post(
                    second,
                    "complete",
                    {"credential": passkey.respond(login_options.json())},
                )
                assert login_complete.status_code == 200
                second_session_id = UUID(
                    second.get("/api/v1/auth/status").json()["session_id"]
                )

            manifest = asyncio.run(_backup_manifest(store))
            assert manifest.revocation_count == len(manifest.revocations)
            assert manifest.revocation_high_water >= 1
            external = [
                RevocationRecord(
                    id=manifest.revocation_high_water + 1,
                    entity_type="auth_session",
                    entity_id=second_session_id,
                    revoked_at=datetime.now(UTC),
                    reason="owner_revoked",
                    actor="owner",
                    trace_id=uuid4(),
                )
            ]
            restored = asyncio.run(
                _apply_restore(
                    store,
                    known_high_water=manifest.revocation_high_water,
                    external=external,
                    expected_audit_count=manifest.audit_row_count,
                )
            )
            assert restored.restore_guard_active is False
            assert restored.reason is None
            assert restored.appended_revocations == 1
            assert restored.revoked_sessions == 1
            assert restored.high_water == manifest.revocation_high_water + 1
            assert (
                asyncio.run(_read_session(store, second_session_id)).revoked_at
                is not None
            )
            assert "auth.restore_verified" in asyncio.run(_audit_events(store))

            # Unproven high-water activates the fail-closed restore guard.
            manifest = asyncio.run(_backup_manifest(store))
            guarded = asyncio.run(
                _apply_restore(
                    store,
                    known_high_water=None,
                    external=[],
                    expected_audit_count=manifest.audit_row_count,
                )
            )
            assert guarded.restore_guard_active is True
            assert guarded.reason == "high_water_unproven"
            assert asyncio.run(_guard_active(store)) is True
            assert asyncio.run(_read_sessions(store)) == []
            devices = asyncio.run(_read_devices(store))
            assert devices
            assert all(
                device.revoked_at is not None and device.trust_state == "revoked"
                for device in devices
            )
            for device in devices:
                keys = asyncio.run(_read_device_keys(store, device.id))
                assert keys
                assert all(key.revoked_at is not None for key in keys)
            active_credentials = asyncio.run(_read_credentials(store, active_only=True))
            assert len(active_credentials) == 1
            assert "auth.restore_guard_activated" in asyncio.run(_audit_events(store))

            # Existing Passkey login still works, but UP-only UV is rejected.
            with TestClient(app, base_url=ORIGIN) as login_client:
                login_options = post(login_client, "login-options")
                assert login_options.status_code == 200
                login_complete = post(
                    login_client,
                    "complete",
                    {
                        "credential": passkey.respond(
                            login_options.json(),
                            flags=AuthenticatorData.FLAG.UP,
                        )
                    },
                )
                assert login_complete.status_code == 200, login_complete.text
                up_only_session_id = UUID(
                    login_client.get("/api/v1/auth/status").json()["session_id"]
                )
                assert (
                    asyncio.run(
                        _clear_guard_denied(
                            store,
                            owner_id=owner_id,
                            session_id=up_only_session_id,
                        )
                    )
                    == "uv_reauth_required"
                )
                assert asyncio.run(_guard_active(store)) is True
                assert "auth.restore_guard_clear_denied" in asyncio.run(
                    _audit_events(store)
                )

                login_options = post(login_client, "login-options")
                assert login_options.status_code == 200
                uv_login = post(
                    login_client,
                    "complete",
                    {"credential": passkey.respond(login_options.json())},
                )
                assert uv_login.status_code == 200, uv_login.text
                fresh_session_id = UUID(
                    login_client.get("/api/v1/auth/status").json()["session_id"]
                )
                asyncio.run(
                    _clear_guard(
                        store,
                        owner_id=owner_id,
                        session_id=fresh_session_id,
                    )
                )
                assert asyncio.run(_guard_active(store)) is False
                assert "auth.restore_guard_cleared" in asyncio.run(_audit_events(store))
                status = login_client.get("/api/v1/auth/status").json()
                assert status["authenticated"] is True
                assert status["step_up_required"] is False
                assert post(login_client, "device-register-options").status_code == 200
                re_enrolled = _register_device(login_client, DeviceKey())
                assert re_enrolled["assurance_level"] == 1
    finally:
        asyncio.run(engine.dispose())
