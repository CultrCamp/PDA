"""#483 sensitive-action Step-up binding and #484 atomic recovery tests."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient
from fido2.webauthn import AuthenticatorData

from pda_api.auth import (
    ACTIONS,
    SENSITIVE_ACTIONS,
    SENSITIVE_ROUTE_POLICIES,
    AuthSettings,
    digest,
    install_auth,
    sensitive_route_policy,
)
from pda_api.main import create_app
from pda_api.providers import install_providers
from pda_api.setup import SetupSettings, install_setup
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_credentials import PostgresChallengeCredentialOps
from pda_persistence.auth_store import (
    MemoryNormalizedAuthStore,
    PostgresNormalizedAuthStore,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ServerEnvConfig
from test_auth import (
    ORIGIN,
    Authenticator,
    audit_event,
    fixture,
    post,
    raw_sessions,
    setup,
)
from test_auth_device_binding import DeviceKey, _register_body, register_device


def _action_with_proof(
    client: TestClient,
    action: str,
    key: DeviceKey | None,
    device_id: str | None,
    session_id: str | None,
    body: dict | None = None,
    *,
    include_proof: bool = True,
):
    headers: dict[str, str] = {
        "Origin": ORIGIN,
        "X-CSRF-Token": client.cookies.get("__Host-pda-csrf") or "",
    }
    if include_proof:
        assert key is not None and device_id is not None and session_id is not None
        headers["X-PDA-Device-Proof"] = key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/{action}",
            did=device_id,
            sid=session_id,
        )
    return client.post(f"/api/v1/auth/{action}", json=body or {}, headers=headers)


def _complete_with_proof(
    client: TestClient,
    options: dict,
    authenticator: Authenticator,
    key: DeviceKey | None,
    device_id: str | None,
    session_id: str | None,
    *,
    action: str | None = None,
    flags: int | None = None,
):
    body: dict = {"credential": authenticator.respond(options, flags=flags)}
    if action is not None:
        body["action"] = action
    headers: dict[str, str] = {
        "Origin": ORIGIN,
        "X-CSRF-Token": client.cookies.get("__Host-pda-csrf") or "",
    }
    if key is not None:
        assert device_id is not None and session_id is not None
        headers["X-PDA-Device-Proof"] = key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/complete",
            did=device_id,
            sid=session_id,
        )
    return client.post("/api/v1/auth/complete", json=body, headers=headers)


def _session(store, session_id: UUID | str):
    return next(
        item for item in store.list_raw_sessions() if item.id == UUID(str(session_id))
    )


def _device(store, device_id: str):
    async def read():
        async with store.transaction() as tx:
            return await tx.devices.get_device(UUID(device_id))

    return asyncio.run(read())


def _device_keys(store, device_id: str):
    async def read():
        async with store.transaction() as tx:
            return await tx.devices.list_device_keys(UUID(device_id))

    return asyncio.run(read())


def _revocations(store):
    async def read():
        async with store.transaction() as tx:
            return await tx.devices.list_revocations(limit=200)

    return asyncio.run(read())


# ---------------------------------------------------------------------------
# #483 — Step-up binding, single use, rotation and UV policy
# ---------------------------------------------------------------------------


def test_level1_device_proof_never_replaces_uv_for_sensitive_actions():
    app, store, token = fixture(attempt_limit=100)
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        asyncio.run(
            store.update_sessions(
                last_verified_at=datetime.now(UTC) - timedelta(seconds=301)
            )
        )
        assert client.get("/api/v1/auth/status").json()["step_up_required"] is True
        sensitive_calls = (
            ("register-options", {}),
            ("device-register-options", {}),
            ("device-register", {}),
            ("device-retrust", {"device_id": device_id}),
            ("revoke-device", {"id": device_id}),
            ("revoke-credential", {"id": ""}),
            ("revoke-session", {"id": str(uuid4())}),
            ("revoke-all", {}),
            ("recovery-codes", {}),
        )
        for action, body in sensitive_calls:
            response = _action_with_proof(
                client, action, key, device_id, session_id, body
            )
            assert response.status_code in (401, 403), (action, response.text)
            assert response.json()["code"] == "step_up_required", (
                action,
                response.text,
            )
        assert _device(store, device_id).revoked_at is None
        assert len(raw_sessions(store)) == 1
        assert all(
            item.revoked_at is None for item in store.list_raw_credentials()
        )


def test_step_up_challenge_action_binding_rotation_and_no_auto_execution():
    app, store, token = fixture(attempt_limit=100)
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        stale = datetime.now(UTC) - timedelta(seconds=301)
        asyncio.run(store.update_sessions(last_verified_at=stale))
        session_before = _session(store, session_id)
        token_before = client.cookies.get("__Host-pda-session")
        csrf_before = client.cookies.get("__Host-pda-csrf")
        assert token_before is not None and csrf_before is not None
        codes_before = len(store.list_raw_recovery_codes())

        issued = _action_with_proof(
            client,
            "reauth-options",
            key,
            device_id,
            session_id,
            {"action": "recovery-codes"},
        )
        assert issued.status_code == 200, issued.text
        options = issued.json()
        assert options["publicKey"]["userVerification"] == "required"
        flow = client.cookies.get("__Host-pda-ceremony")
        assert flow is not None
        challenge = next(
            item
            for item in store.list_raw_challenges()
            if item.challenge_hash == digest(flow)
        )
        assert challenge.purpose == "reauth"
        assert challenge.binding_type == "session"
        assert challenge.binding_id == digest(token_before)
        assert challenge.session_id == UUID(session_id)
        assert challenge.device_id == UUID(device_id)
        assert challenge.action_hash == digest(f"{ORIGIN}:recovery-codes")
        assert challenge.state["origin"] == ORIGIN
        assert challenge.expires_at - challenge.created_at == timedelta(
            seconds=app.state.auth.settings.challenge_seconds
        )

        mismatch = _complete_with_proof(
            client,
            options,
            passkey,
            key,
            device_id,
            session_id,
            action="revoke-all",
        )
        assert mismatch.status_code == 401
        assert mismatch.json()["code"] == "challenge_invalid"
        # The mismatched action did not execute or consume the bound challenge.
        assert len(raw_sessions(store)) == 1
        assert len(store.list_raw_recovery_codes()) == codes_before

        completed = _complete_with_proof(
            client,
            options,
            passkey,
            key,
            device_id,
            session_id,
            action="recovery-codes",
        )
        assert completed.status_code == 200, completed.text
        session_after = _session(store, session_id)
        assert client.cookies.get("__Host-pda-session") != token_before
        assert client.cookies.get("__Host-pda-csrf") != csrf_before
        assert session_after.absolute_expires_at == session_before.absolute_expires_at
        assert session_after.last_verified_at is not None
        assert session_after.last_verified_at > stale
        # Step-up completion never auto-executes the target sensitive action.
        assert len(store.list_raw_recovery_codes()) == codes_before

        # Replaying the consumed challenge is rejected even with a fresh token.
        client.cookies.set("__Host-pda-ceremony", flow)
        replayed = _complete_with_proof(
            client,
            options,
            passkey,
            key,
            device_id,
            session_id,
            action="recovery-codes",
        )
        assert replayed.status_code == 401
        assert replayed.json()["code"] == "challenge_invalid"

        # The caller must re-issue the sensitive request; it now succeeds.
        reissued = _action_with_proof(
            client, "recovery-codes", key, device_id, session_id, {}
        )
        assert reissued.status_code == 200, reissued.text
        assert len(reissued.json()["codes"]) == 8
        assert len(store.list_raw_recovery_codes()) == codes_before + 8


def test_step_up_challenge_is_bound_to_session_token_device_origin_and_ttl():
    app, store, token = fixture(attempt_limit=100)
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        with TestClient(app, base_url=ORIGIN) as other:
            login = post(other, "login-options").json()
            assert (
                post(
                    other,
                    "complete",
                    {"credential": passkey.respond(login)},
                ).status_code
                == 200
            )
            issued = _action_with_proof(
                client,
                "reauth-options",
                key,
                device_id,
                session_id,
                {"action": "recovery-codes"},
            )
            assert issued.status_code == 200
            options = issued.json()
            flow = client.cookies.get("__Host-pda-ceremony")
            assert flow is not None
            other.cookies.set("__Host-pda-ceremony", flow)
            wrong_session = _complete_with_proof(
                other,
                options,
                passkey,
                None,
                None,
                None,
                action="recovery-codes",
            )
            assert wrong_session.status_code == 401
            assert wrong_session.json()["code"] == "challenge_invalid"

            # A token rotation after issuing the challenge invalidates the token
            # binding (binding_id is the current session token hash).
            rotated = _action_with_proof(
                client, "rotate", key, device_id, session_id, {}
            )
            assert rotated.status_code == 200, rotated.text
            wrong_token = _complete_with_proof(
                client,
                options,
                passkey,
                key,
                device_id,
                session_id,
                action="recovery-codes",
            )
            assert wrong_token.status_code == 401
            assert wrong_token.json()["code"] == "challenge_invalid"

            # Device binding mismatch.
            issued = _action_with_proof(
                client,
                "reauth-options",
                key,
                device_id,
                session_id,
                {"action": "recovery-codes"},
            )
            assert issued.status_code == 200
            options = issued.json()
            asyncio.run(store.update_challenges(device_id=uuid4()))
            wrong_device = _complete_with_proof(
                client,
                options,
                passkey,
                key,
                device_id,
                session_id,
                action="recovery-codes",
            )
            assert wrong_device.status_code == 401
            assert wrong_device.json()["code"] == "challenge_invalid"

            # Origin binding mismatch.
            issued = _action_with_proof(
                client,
                "reauth-options",
                key,
                device_id,
                session_id,
                {"action": "recovery-codes"},
            )
            assert issued.status_code == 200
            options = issued.json()
            flow = client.cookies.get("__Host-pda-ceremony")
            assert flow is not None
            record = next(
                item
                for item in store.list_raw_challenges()
                if item.challenge_hash == digest(flow)
            )
            asyncio.run(
                store.update_challenges(
                    state={**record.state, "origin": "https://evil.test"}
                )
            )
            wrong_origin = _complete_with_proof(
                client,
                options,
                passkey,
                key,
                device_id,
                session_id,
                action="recovery-codes",
            )
            assert wrong_origin.status_code == 401
            assert wrong_origin.json()["code"] == "challenge_invalid"

            # Expired challenge.
            issued = _action_with_proof(
                client,
                "reauth-options",
                key,
                device_id,
                session_id,
                {"action": "recovery-codes"},
            )
            assert issued.status_code == 200
            options = issued.json()
            asyncio.run(
                store.update_challenges(
                    expires_at=datetime.now(UTC) - timedelta(seconds=1)
                )
            )
            expired = _complete_with_proof(
                client,
                options,
                passkey,
                key,
                device_id,
                session_id,
                action="recovery-codes",
            )
            assert expired.status_code == 401
            assert expired.json()["code"] == "challenge_invalid"


def test_sensitive_action_policy_classifies_live_routes_and_actions(tmp_path):
    app = create_app(origin=ORIGIN)
    install_auth(app, AuthSettings(origin=ORIGIN), MemoryNormalizedAuthStore())
    install_providers(app, origin=ORIGIN)
    install_setup(
        app,
        settings=SetupSettings(
            config_path=tmp_path / "install.yaml",
            server=ServerEnvConfig.model_validate(
                {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                    "origin": ORIGIN,
                    "timezone": "Asia/Seoul",
                }
            ),
        ),
    )

    def flatten(routes):
        for route in routes:
            original = getattr(route, "original_router", None)
            if original is not None:
                yield from flatten(original.routes)
                continue
            methods = getattr(route, "methods", None)
            path = getattr(route, "path", None)
            if methods and isinstance(path, str):
                for method in methods:
                    if method not in ("HEAD", "OPTIONS"):
                        yield method, path

    live = set(flatten(app.routes))
    assert ("POST", "/api/v1/auth/{action}") in live
    assert ("POST", "/api/v1/setup/complete") in live
    sensitive_actions = {
        action
        for action in ACTIONS
        if any(
            marker in action
            for marker in ("register", "revoke", "recovery", "retrust")
        )
    }
    assert sensitive_actions == SENSITIVE_ACTIONS
    for action in sensitive_actions:
        assert sensitive_route_policy(
            "POST", "/api/v1/auth/{action}", action=action
        ) is not None
        assert sensitive_route_policy(
            "POST", f"/api/v1/auth/{action}", action=action
        ) is not None
    for action in ACTIONS - SENSITIVE_ACTIONS:
        assert sensitive_route_policy(
            "POST", "/api/v1/auth/{action}", action=action
        ) is None
        assert sensitive_route_policy("POST", f"/api/v1/auth/{action}") is None
    assert sensitive_route_policy("POST", "/api/v1/auth/sessions") is None
    assert SENSITIVE_ROUTE_POLICIES
    keys = [
        (policy.method, policy.path, policy.action)
        for policy in SENSITIVE_ROUTE_POLICIES
    ]
    assert len(keys) == len(set(keys))
    for policy in SENSITIVE_ROUTE_POLICIES:
        assert policy.category
        if policy.action is not None:
            assert policy.action in ACTIONS
            assert policy.action in SENSITIVE_ACTIONS

    def sensitive_category(method: str, path: str) -> str | None:
        if method == "DELETE" and path.startswith("/api/v1/"):
            return "destructive_deletion"
        if method == "GET" and path.endswith("/export"):
            return "data_export"
        if path.startswith("/api/v1/providers") and method in {
            "POST",
            "PATCH",
            "PUT",
        }:
            return "provider_secret_management"
        if path.startswith("/api/v1/integrations") and method in {
            "POST",
            "PATCH",
            "PUT",
        }:
            return "external_credential_management"
        if path.startswith("/api/v1/mail/accounts") and method in {
            "POST",
            "PATCH",
            "PUT",
        }:
            return "external_credential_management"
        if path.startswith("/api/v1/mail/allowlist") and method in {
            "POST",
            "PUT",
            "DELETE",
        }:
            return "security_boundary"
        if (
            path == "/api/v1/settings/notifications/channels/{kind}"
            and method == "PUT"
        ):
            return "external_credential_management"
        if path.startswith("/api/v1/push/subscriptions") and method in {
            "POST",
            "PATCH",
            "PUT",
        }:
            return "external_credential_management"
        if path == "/api/v1/settings/retention" and method == "PUT":
            return "security_boundary"
        if path == "/api/v1/diagnostics/context/settings" and method == "PUT":
            return "security_boundary"
        if path.startswith("/api/v1/setup/") and method == "POST":
            return "security_boundary"
        return None

    for method, path in sorted(live):
        category = sensitive_category(method, path)
        if category is None:
            continue
        policy = sensitive_route_policy(method, path)
        assert policy is not None, f"Unclassified sensitive route: {method} {path}"
        assert policy.category


# ---------------------------------------------------------------------------
# #484 — Atomic full revocation and restricted recovery session
# ---------------------------------------------------------------------------


def test_recovery_atomically_revokes_all_credentials_and_applies_restricted_session():
    app, store, token = fixture(attempt_limit=100)
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        with TestClient(app, base_url=ORIGIN) as second:
            login = post(second, "login-options").json()
            assert (
                post(
                    second,
                    "complete",
                    {"credential": passkey.respond(login)},
                ).status_code
                == 200
            )
            assert len(raw_sessions(store)) == 2
        codes = _action_with_proof(
            client, "recovery-codes", key, device_id, session_id, {}
        ).json()["codes"]
        assert len(codes) == 8
        reauth = _action_with_proof(
            client, "reauth-options", key, device_id, session_id, {}
        )
        assert reauth.status_code == 200
        owner_id = store.owner_id
        assert owner_id is not None
        connection = app.state.auth.register_connection(
            session_id=None, device_id=None, owner_id=owner_id
        )
        try:
            recovered = post(client, "recover", {"code": codes[0]})
            assert recovered.status_code == 200, recovered.text
            assert recovered.json() == {
                "ok": True,
                "registration_required": True,
                "existing_passkeys_revoked": True,
            }
            assert connection.event.is_set()
        finally:
            connection.unregister()

        active_sessions = raw_sessions(store)
        assert len(active_sessions) == 1
        recovery_session = active_sessions[0]
        assert recovery_session.recovery is True
        assert recovery_session.binding_level == 0
        assert recovery_session.auth_method == "recovery"
        assert recovery_session.absolute_expires_at - recovery_session.issued_at == (
            timedelta(seconds=app.state.auth.settings.reauth_seconds)
        )
        assert all(
            item.revoked_at is not None
            for item in store.list_raw_sessions()
            if item.id != recovery_session.id
        )
        device = _device(store, device_id)
        assert device is not None
        assert device.revoked_at is not None
        assert device.trust_state == "revoked"
        keys = _device_keys(store, device_id)
        assert keys
        assert all(item.revoked_at is not None for item in keys)
        assert [item for item in store.list_raw_challenges() if item.consumed_at is None] == []
        raw_codes = store.list_raw_recovery_codes()
        assert any(item.used_at is not None for item in raw_codes)
        assert all(
            item.used_at is not None or item.revoked_at is not None
            for item in raw_codes
        )
        credentials = store.list_raw_credentials()
        assert credentials
        assert all(
            item.revoked_at is not None and item.revoked_reason == "recovery"
            for item in credentials
        )
        entity_types = {item.entity_type for item in _revocations(store)}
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

        forbidden = (
            ("sessions", {}),
            ("credentials", {}),
            ("revoke-all", {}),
            ("revoke-session", {"id": str(uuid4())}),
            ("revoke-credential", {"id": ""}),
            ("recovery-codes", {}),
            ("rotate", {}),
            ("reauth-options", {}),
            ("connection-ticket", {"purpose": "events_ws"}),
            ("device-register-options", {}),
            ("device-register", {}),
            ("device-retrust", {"device_id": device_id}),
            ("device-proof-options", {}),
            (
                "device-proof/complete",
                {
                    "device_id": device_id,
                    "session_id": str(recovery_session.id),
                    "challenge": "x",
                    "proof": "x",
                },
            ),
            ("device-key-rotate-options", {}),
            ("device-key-rotate", {}),
            ("device-rename", {"id": device_id, "name": "x"}),
        )
        for action, body in forbidden:
            response = post(client, action, body)
            assert response.status_code == 401, (action, response.text)
        assert client.get("/api/v1/auth/devices").status_code == 401
        assert client.get("/api/v1/settings/expression").status_code == 401

        # New Passkey registration is allowed and requires UV.
        options = post(client, "register-options")
        assert options.status_code == 200
        no_uv_device = Authenticator()
        no_uv = post(
            client,
            "complete",
            {
                "credential": no_uv_device.respond(
                    options.json(),
                    register=True,
                    flags=AuthenticatorData.FLAG.UP
                    | AuthenticatorData.FLAG.AT,
                )
            },
        )
        assert no_uv.status_code == 401
        still_recovery = raw_sessions(store)
        assert len(still_recovery) == 1
        assert still_recovery[0].recovery is True

        replacement = Authenticator()
        options = post(client, "register-options")
        assert options.status_code == 200
        completed = post(
            client,
            "complete",
            {"credential": replacement.respond(options.json(), register=True)},
        )
        assert completed.status_code == 200, completed.text
        active = raw_sessions(store)
        assert len(active) == 1
        assert active[0].recovery is False
        assert active[0].binding_level == 0
        assert active[0].last_verified_at is not None
        assert active[0].absolute_expires_at - active[0].issued_at > timedelta(
            seconds=app.state.auth.settings.absolute_seconds - 5
        )
        assert _session(store, recovery_session.id).revoked_at is not None
        assert post(client, "sessions").status_code == 200
        assert post(client, "device-register-options").status_code == 200


def test_recovery_session_can_logout():
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        code = post(client, "recovery-codes").json()["codes"][0]
        assert post(client, "recover", {"code": code}).status_code == 200
        assert raw_sessions(store)[0].recovery is True
        assert post(client, "logout").status_code == 200
        assert raw_sessions(store) == []
        status = client.get("/api/v1/auth/status").json()
        assert status["authenticated"] is False
        assert status["recovery_pending"] is False


def test_failed_recovery_is_rate_limited_audited_and_does_not_reveal_code_state():
    app, store, token = fixture(attempt_limit=2)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        first_generation = post(client, "recovery-codes").json()["codes"]
        second_generation = post(client, "recovery-codes").json()["codes"]
        wrong = post(client, "recover", {"code": "definitely-wrong-code"})
        revoked = post(client, "recover", {"code": first_generation[0]})
        assert wrong.status_code == revoked.status_code == 401
        assert wrong.json()["code"] == revoked.json()["code"]
        limited = post(client, "recover", {"code": second_generation[0]})
        assert limited.status_code == 429
        assert limited.json()["code"] == "rate_limited"
        denied = [
            item
            for item in store.audit_records
            if item.event == "recover" and item.outcome == "denied"
        ]
        assert len(denied) >= 3
        assert all(
            item.error_code in {"authentication_rejected", "rate_limited"}
            for item in denied
        )
        serialized = json.dumps([audit_event(item) for item in store.audit_records])
        assert "definitely-wrong-code" not in serialized
        assert first_generation[0] not in serialized
        assert second_generation[0] not in serialized
        assert len(raw_sessions(store)) == 1
        assert all(
            item.revoked_at is None for item in store.list_raw_credentials()
        )


def test_postgres_recovery_is_atomic_and_revokes_everything(
    postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(_postgres_recovery(postgres_dsn, monkeypatch))


async def _postgres_recovery(
    dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=4, pool_timeout=5.0, command_timeout=5.0)
    sessions = create_sessionmaker(engine)
    try:
        store = PostgresNormalizedAuthStore(sessions)
        app = create_app(origin=ORIGIN)
        service = install_auth(
            app,
            AuthSettings(
                origin=ORIGIN,
                attempt_limit=100,
                activity_write_interval_seconds=0,
            ),
            store,
        )
        token = "synthetic-postgres-recovery-token-1234567890"
        await service.bootstrap(token, time.time() + 600)
        passkey = Authenticator()
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url=ORIGIN) as client:

            async def post_auth(action: str, body: dict | None = None):
                return await client.post(
                    f"/api/v1/auth/{action}",
                    json=body or {},
                    headers={
                        "Origin": ORIGIN,
                        "X-CSRF-Token": client.cookies.get("__Host-pda-csrf") or "",
                    },
                )

            options = await post_auth("setup-options", {"token": token})
            assert options.status_code == 200
            completed = await post_auth(
                "complete",
                {"credential": passkey.respond(options.json(), register=True)},
            )
            assert completed.status_code == 200
            codes = (await post_auth("recovery-codes")).json()["codes"]
            assert len(codes) == 8

            second_passkey = Authenticator()
            register_options = await post_auth("register-options")
            assert register_options.status_code == 200
            registered_passkey = await post_auth(
                "complete",
                {
                    "credential": second_passkey.respond(
                        register_options.json(), register=True
                    )
                },
            )
            assert registered_passkey.status_code == 200

            key = DeviceKey()
            device_options = await post_auth("device-register-options")
            assert device_options.status_code == 200
            device_registered = await post_auth(
                "device-register", _register_body(key, device_options.json())
            )
            assert device_registered.status_code == 200, device_registered.text
            device_id = device_registered.json()["device_id"]

            async with httpx2.AsyncClient(
                transport=transport, base_url=ORIGIN
            ) as second:
                login = await second.post(
                    "/api/v1/auth/login-options",
                    json={},
                    headers={"Origin": ORIGIN},
                )
                assert login.status_code == 200
                login_complete = await second.post(
                    "/api/v1/auth/complete",
                    json={"credential": passkey.respond(login.json())},
                    headers={"Origin": ORIGIN},
                )
                assert login_complete.status_code == 200

            login_options = await post_auth("login-options")
            assert login_options.status_code == 200
            pending_flow = client.cookies.get("__Host-pda-ceremony")
            assert pending_flow

            async with store.transaction() as tx:
                owner = await tx.devices.get_owner()
                assert owner is not None
                owner_id = owner.id
                before_sessions = await tx.sessions.list_sessions(owner_id)
                before_devices = await tx.devices.list_devices(owner_id)
                before_credentials = await tx.credentials.list_credentials(
                    owner_id, active_only=True
                )
            assert len([s for s in before_sessions if s.revoked_at is None]) == 2
            assert len(before_devices) == 1
            assert len(before_credentials) == 2

            original = PostgresChallengeCredentialOps.revoke_all_credentials

            async def fail_revoke_all(
                self, owner_id: UUID, *, reason: str, now: datetime
            ):
                del self, owner_id, reason, now
                raise AuthUnavailable

            monkeypatch.setattr(
                PostgresChallengeCredentialOps,
                "revoke_all_credentials",
                fail_revoke_all,
            )
            failed = await post_auth("recover", {"code": codes[0]})
            assert failed.status_code == 503
            monkeypatch.setattr(
                PostgresChallengeCredentialOps,
                "revoke_all_credentials",
                original,
            )

            async with store.transaction() as tx:
                after_failure_sessions = await tx.sessions.list_sessions(owner_id)
                after_failure_devices = await tx.devices.list_devices(owner_id)
                after_failure_keys = await tx.devices.list_device_keys(
                    UUID(device_id)
                )
                after_failure_credentials = await tx.credentials.list_credentials(
                    owner_id, active_only=True
                )
                after_failure_codes = (
                    await tx.credentials.list_active_recovery_codes(
                        owner_id, now=datetime.now(UTC)
                    )
                )
                pending = await tx.get_challenge_by_hash(digest(pending_flow))
            assert len([s for s in after_failure_sessions if s.revoked_at is None]) == 2
            assert all(device.revoked_at is None for device in after_failure_devices)
            assert all(key.revoked_at is None for key in after_failure_keys)
            assert len(after_failure_credentials) == 2
            assert len(after_failure_codes) == 8
            assert pending is not None and pending.consumed_at is None

            recovered = await post_auth("recover", {"code": codes[0]})
            assert recovered.status_code == 200, recovered.text
            assert recovered.json() == {
                "ok": True,
                "registration_required": True,
                "existing_passkeys_revoked": True,
            }

            async with store.transaction() as tx:
                final_sessions = await tx.sessions.list_sessions(owner_id)
                final_devices = await tx.devices.list_devices(owner_id)
                final_keys = await tx.devices.list_device_keys(UUID(device_id))
                final_credentials = await tx.credentials.list_credentials(
                    owner_id, active_only=True
                )
                final_codes = await tx.credentials.list_active_recovery_codes(
                    owner_id, now=datetime.now(UTC)
                )
                consumed_pending = await tx.get_challenge_by_hash(
                    digest(pending_flow)
                )
                revocations = await tx.devices.list_revocations(limit=200)
            active = [s for s in final_sessions if s.revoked_at is None]
            assert len(active) == 1
            assert active[0].recovery is True
            assert active[0].binding_level == 0
            assert active[0].auth_method == "recovery"
            assert all(device.revoked_at is not None for device in final_devices)
            assert all(key.revoked_at is not None for key in final_keys)
            assert final_credentials == []
            assert final_codes == []
            assert consumed_pending is not None
            assert consumed_pending.consumed_at is not None
            entity_types = {item.entity_type for item in revocations}
            assert {
                "auth_session",
                "device",
                "device_key",
                "passkey_credential",
            } <= entity_types
            assert (await post_auth("sessions")).status_code == 401
    finally:
        await engine.dispose()
