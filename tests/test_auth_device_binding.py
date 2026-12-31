"""Device registration and API Device Proof enforcement tests (#472/#473)."""

from __future__ import annotations

import asyncio
import secrets
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from starlette.requests import Request

from pda_api.auth import AuthFailure, utc_now
from pda_api.tools import install_tools
from pda_persistence.auth_proof import public_key_to_jwk, sign_device_proof
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.tools import MemoryToolStore
from pda_security.tools import (
    Effect,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolRegistry,
)
from test_auth import ORIGIN, Authenticator, fixture, post, setup


class DeviceKey:
    def __init__(self) -> None:
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        self.jwk = public_key_to_jwk(self.private_key.public_key())
        self.key_id = f"device-key-{secrets.token_hex(8)}"

    def proof(
        self,
        *,
        htm: str,
        htu: str,
        did: str,
        sid: str,
        challenge: str | None = None,
        aud: str = ORIGIN,
        iat: int | None = None,
        jti: str | None = None,
        key: ec.EllipticCurvePrivateKey | None = None,
    ) -> str:
        claims: dict[str, object] = {
            "aud": aud,
            "htm": htm,
            "htu": htu,
            "iat": int(time.time()) if iat is None else iat,
            "jti": jti or secrets.token_urlsafe(24),
            "did": did,
            "sid": sid,
        }
        if challenge is not None:
            claims["ch"] = challenge
        return sign_device_proof(
            key or self.private_key, kid=self.key_id, claims=claims
        )


def _register_body(
    key: DeviceKey,
    options: dict,
    *,
    proof: str | None = None,
    **overrides: object,
) -> dict:
    body: dict[str, object] = {
        "name": "Test Browser",
        "client_type": "web_browser",
        "key_id": key.key_id,
        "public_key_jwk": key.jwk,
        "protection": "software_non_extractable",
        "proof": proof
        if proof is not None
        else key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/device-register",
            did=options["device_id"],
            sid=options["session_id"],
            challenge=options["challenge"],
        ),
    }
    body.update(overrides)
    return body


def register_device(
    client: TestClient, key: DeviceKey | None = None
) -> tuple[dict, DeviceKey]:
    key = key or DeviceKey()
    options_response = post(client, "device-register-options")
    assert options_response.status_code == 200
    options = options_response.json()
    response = post(client, "device-register", _register_body(key, options))
    assert response.status_code == 200, response.text
    return response.json(), key


def _expire_uv(store: MemoryNormalizedAuthStore) -> None:
    asyncio.run(
        store.update_sessions(
            last_verified_at=datetime.fromtimestamp(time.time() - 301, tz=UTC)
        )
    )


def _revoke_device(store: MemoryNormalizedAuthStore, device_id: str) -> None:
    async def mutate() -> None:
        async with store.transaction() as tx:
            await tx.devices.mark_device_revoked(
                UUID(device_id), reason="test", now=utc_now()
            )

    asyncio.run(mutate())


def _expire_device_trust(store: MemoryNormalizedAuthStore, device_id: str) -> None:
    async def mutate() -> None:
        async with store.transaction() as tx:
            now = utc_now()
            updated = await tx.devices.update_device_trust(
                UUID(device_id),
                trust_state="expired",
                assurance_level=1,
                trust_established_at=now - timedelta(days=1),
                trust_expires_at=now - timedelta(seconds=1),
                now=now,
                expected_version=1,
            )
            assert updated

    asyncio.run(mutate())


def _revoke_device_key(store: MemoryNormalizedAuthStore, device_id: str) -> None:
    async def mutate() -> None:
        async with store.transaction() as tx:
            keys = await tx.devices.list_device_keys(UUID(device_id))
            assert keys
            revoked = await tx.devices.revoke_device_key(
                keys[0].id, reason="test", now=utc_now()
            )
            assert revoked

    asyncio.run(mutate())


def test_level_zero_login_is_not_trusted_and_needs_no_proof() -> None:
    app, _, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        status = client.get("/api/v1/auth/status").json()
        assert status["authenticated"] is True
        assert status["assurance_level"] == 0
        assert status["device_id"] is None
        assert status["device_trusted"] is False
        assert status["device_key_state"] == "none"
        assert status["session_id"]
        assert post(client, "logout").status_code == 200
        options = post(client, "login-options").json()
        assert (
            post(
                client, "complete", {"credential": device.respond(options)}
            ).status_code
            == 200
        )
        status = client.get("/api/v1/auth/status").json()
        assert status["assurance_level"] == 0
        assert status["device_id"] is None
        assert status["device_trusted"] is False
        assert status["device_key_state"] == "none"
        # Approved #461 exception: a Level 0 session stays cookie-only.
        assert client.get("/api/v1/settings/expression").status_code == 200


def test_device_registration_and_status_contract() -> None:
    app, store, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        old_cookie = client.cookies.get("__Host-pda-session")
        _expire_uv(store)
        denied = post(client, "device-register-options")
        assert denied.status_code == 403
        assert denied.json()["code"] == "step_up_required"
        options = post(client, "reauth-options").json()
        assert (
            post(
                client,
                "complete",
                {"credential": device.respond(options)},
            ).status_code
            == 200
        )
        registered, key = register_device(client)
        assert registered["ok"] is True
        assert registered["assurance_level"] == 1
        assert registered["device_trusted"] is True
        assert client.cookies.get("__Host-pda-session") != old_cookie
        status = client.get("/api/v1/auth/status").json()
        assert status["authenticated"] is True
        assert status["assurance_level"] == 1
        assert status["device_trusted"] is True
        assert status["device_key_state"] == "active"
        assert status["step_up_required"] is False
        assert status["device_id"] == registered["device_id"]
        assert status["session_id"] == registered["session_id"]
        assert key.key_id not in str(status)
        assert "public_key" not in status
        audits = [
            record
            for record in store.audit_records
            if record.event == "device-register" and record.outcome == "ok"
        ]
        assert len(audits) == 1
        audit = audits[0]
        assert audit.device_id == UUID(registered["device_id"])
        assert audit.key_id == key.key_id
        assert audit.assurance_level == 1
        revoked = [
            item for item in store.list_raw_sessions() if item.revoked_at is not None
        ]
        assert revoked


def test_device_register_challenge_is_single_use_and_bound_to_session() -> None:
    app, store, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        options = post(client, "device-register-options").json()
        key = DeviceKey()
        wrong = key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/device-register",
            did=options["device_id"],
            sid=options["session_id"],
            challenge="not-the-challenge",
        )
        missing = post(
            client, "device-register", _register_body(key, options, proof=wrong)
        )
        assert missing.status_code == 401
        assert missing.json()["code"] == "challenge_invalid"
        # The challenge remains usable after an unverifiable proof attempt.
        proof = key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/device-register",
            did=options["device_id"],
            sid=options["session_id"],
            challenge=options["challenge"],
        )
        assert (
            post(
                client, "device-register", _register_body(key, options, proof=proof)
            ).status_code
            == 200
        )
        # Reusing the consumed challenge from a fresh Level 0 session is still
        # rejected with challenge_invalid.
        client.cookies.clear()
        login = post(client, "login-options").json()
        assert (
            post(client, "complete", {"credential": device.respond(login)}).status_code
            == 200
        )
        other = DeviceKey()
        replay = post(client, "device-register", _register_body(other, options))
        assert replay.status_code == 401
        assert replay.json()["code"] == "challenge_invalid"
        assert store is not None


def test_device_register_rejects_expired_challenge() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        options = post(client, "device-register-options").json()
        asyncio.run(
            store.update_challenges(
                expires_at=datetime.fromtimestamp(time.time() - 1, tz=UTC)
            )
        )
        response = post(client, "device-register", _register_body(DeviceKey(), options))
        assert response.status_code == 401
        assert response.json()["code"] == "challenge_invalid"


def test_device_register_rejects_invalid_jwk_protection_and_duplicate_key() -> None:
    app, _, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        options = post(client, "device-register-options").json()
        key = DeviceKey()
        private_jwk = {**key.jwk, "d": "private-material"}
        bad_jwk = post(
            client,
            "device-register",
            _register_body(key, options, public_key_jwk=private_jwk),
        )
        assert bad_jwk.status_code == 422
        bad_curve = post(
            client,
            "device-register",
            _register_body(
                key,
                options,
                public_key_jwk={**key.jwk, "crv": "P-384"},
            ),
        )
        assert bad_curve.status_code == 422
        bad_protection = post(
            client,
            "device-register",
            _register_body(key, options, protection="hardware_magic"),
        )
        assert bad_protection.status_code == 422
        missing_proof = post(
            client, "device-register", _register_body(key, options, proof="")
        )
        assert missing_proof.status_code == 401
        assert missing_proof.json()["code"] == "device_proof_required"
        assert (
            post(client, "device-register", _register_body(key, options)).status_code
            == 200
        )
        # A fresh Level 0 login cannot reuse an already registered key_id.
        client.cookies.clear()
        login = post(client, "login-options").json()
        assert (
            post(client, "complete", {"credential": device.respond(login)}).status_code
            == 200
        )
        status = client.get("/api/v1/auth/status").json()
        assert status["assurance_level"] == 0
        assert status["device_id"] is None
        assert status["device_trusted"] is False
        options = post(client, "device-register-options").json()
        duplicate = post(client, "device-register", _register_body(key, options))
        assert duplicate.status_code == 409


def test_device_bound_requests_require_proof_and_reject_bad_proofs() -> None:
    app, _, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        htu = f"{ORIGIN}/api/v1/settings/expression"
        missing = client.get("/api/v1/settings/expression")
        assert missing.status_code == 401
        assert missing.json()["code"] == "device_proof_required"
        proof = key.proof(htm="GET", htu=htu, did=device_id, sid=session_id)
        ok = client.get(
            "/api/v1/settings/expression",
            headers={"X-PDA-Device-Proof": proof},
        )
        assert ok.status_code == 200
        replayed = client.get(
            "/api/v1/settings/expression",
            headers={"X-PDA-Device-Proof": proof},
        )
        assert replayed.status_code == 401
        assert replayed.json()["code"] == "device_proof_invalid"
        for bad_proof in (
            key.proof(htm="GET", htu=f"{htu}?x=1", did=device_id, sid=session_id),
            key.proof(
                htm="GET",
                htu=htu,
                did=device_id,
                sid=session_id,
                aud="https://evil.test",
            ),
            key.proof(htm="GET", htu=htu, did=str(uuid4()), sid=session_id),
            key.proof(htm="GET", htu=htu, did=device_id, sid=str(uuid4())),
            key.proof(
                htm="GET",
                htu=htu,
                did=device_id,
                sid=session_id,
                key=ec.generate_private_key(ec.SECP256R1()),
            ),
        ):
            response = client.get(
                "/api/v1/settings/expression",
                headers={"X-PDA-Device-Proof": bad_proof},
            )
            assert response.status_code == 401
            assert response.json()["code"] == "device_proof_invalid"
        # Authenticated auth commands and tool boundaries enforce the same proof.
        csrf = client.cookies.get("__Host-pda-csrf") or ""
        command_without_proof = client.post(
            "/api/v1/auth/sessions",
            json={},
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
        )
        assert command_without_proof.status_code == 401
        assert command_without_proof.json()["code"] == "device_proof_required"
        command_proof = key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/sessions",
            did=device_id,
            sid=session_id,
        )
        assert (
            client.post(
                "/api/v1/auth/sessions",
                json={},
                headers={
                    "Origin": ORIGIN,
                    "X-CSRF-Token": csrf,
                    "X-PDA-Device-Proof": command_proof,
                },
            ).status_code
            == 200
        )
        tool_without_proof = client.post(
            "/api/v1/tools/calls",
            json={"tool_id": "fixture", "arguments": {}},
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": csrf,
                "Idempotency-Key": str(uuid4()),
            },
        )
        assert tool_without_proof.status_code == 401
        assert tool_without_proof.json()["code"] == "device_proof_required"


def test_revoked_device_and_expired_trust_are_distinct_errors() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        htu = f"{ORIGIN}/api/v1/settings/expression"
        _revoke_device(store, device_id)
        revoked = client.get(
            "/api/v1/settings/expression",
            headers={
                "X-PDA-Device-Proof": key.proof(
                    htm="GET", htu=htu, did=device_id, sid=session_id
                )
            },
        )
        assert revoked.status_code == 401
        assert revoked.json()["code"] == "device_revoked"
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        htu = f"{ORIGIN}/api/v1/settings/expression"
        _expire_device_trust(store, device_id)
        expired = client.get(
            "/api/v1/settings/expression",
            headers={
                "X-PDA-Device-Proof": key.proof(
                    htm="GET", htu=htu, did=device_id, sid=session_id
                )
            },
        )
        assert expired.status_code == 401
        assert expired.json()["code"] == "device_trust_expired"
        status = client.get("/api/v1/auth/status").json()
        assert status["device_trusted"] is False
        assert status["device_key_state"] == "active"


def test_device_key_state_reports_revoked() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, _ = register_device(client)
        _revoke_device_key(store, registered["device_id"])
        status = client.get("/api/v1/auth/status").json()
        assert status["assurance_level"] == 1
        assert status["device_key_state"] == "revoked"


@pytest.mark.parametrize("value", ["", "   ", "x" * 121])
def test_device_register_validates_name(value: str) -> None:
    app, _, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        options = post(client, "device-register-options").json()
        key = DeviceKey()
        response = post(
            client,
            "device-register",
            _register_body(key, options, name=value),
        )
        assert response.status_code == 422


class _Arguments(ToolArguments):
    value: str


def _device_tool_fixture():
    app, store, token = fixture(attempt_limit=100)
    calls: list[dict] = []

    async def invoke(arguments, context):
        del context
        calls.append(arguments.model_dump())
        return {"accepted": True}

    registry = ToolRegistry(
        [
            RegisteredTool(
                ToolDefinition(
                    tool_id="fixture",
                    effect=Effect.SERVER_READ,
                    argument_type=_Arguments,
                    roles=frozenset({"owner"}),
                    resources=frozenset({"doc-1"}),
                    enabled=True,
                ),
                invoke,
            )
        ]
    )
    install_tools(app, app.state.auth, MemoryToolStore(), registry)
    return app, store, token, calls


def _api_request(token: str, proof: str) -> Request:
    path = "/api/v1/settings/expression"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"origin", ORIGIN.encode()),
            (b"cookie", f"__Host-pda-session={token}".encode()),
            (b"x-pda-device-proof", proof.encode()),
        ],
        "client": ("testclient", 50000),
        "server": ("testserver", 443),
    }
    return Request(scope)


def test_device_bound_tool_revalidation_reuses_one_verified_proof() -> None:
    app, _, token, calls = _device_tool_fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        csrf = client.cookies.get("__Host-pda-csrf") or ""
        prepare_path = "/api/v1/tools/calls"
        prepared = client.post(
            prepare_path,
            json={
                "tool_id": "fixture",
                "arguments": {"resource_id": "doc-1", "value": "synthetic"},
            },
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": csrf,
                "Idempotency-Key": str(uuid4()),
                "X-PDA-Device-Proof": key.proof(
                    htm="POST",
                    htu=f"{ORIGIN}{prepare_path}",
                    did=device_id,
                    sid=session_id,
                ),
            },
        )
        assert prepared.status_code == 201, prepared.text
        proposal = prepared.json()
        execution_path = f"/api/v1/tools/calls/{proposal['id']}/execution"
        executed = client.post(
            execution_path,
            json={
                "tool_id": "fixture",
                "arguments": proposal["normalized_arguments"],
            },
            headers={
                "Origin": ORIGIN,
                "X-CSRF-Token": csrf,
                "X-PDA-Device-Proof": key.proof(
                    htm="POST",
                    htu=f"{ORIGIN}{execution_path}",
                    did=device_id,
                    sid=session_id,
                ),
            },
        )
        assert executed.status_code == 200, executed.text
        assert executed.json()["status"] == "succeeded"
        assert len(calls) == 1


def test_revalidation_rejects_device_or_key_revoked_after_initial_authorize() -> None:
    for revoked, expected in (
        ("device", "device_revoked"),
        ("key", "device_proof_invalid"),
    ):
        app, store, token = fixture(attempt_limit=100)
        with TestClient(app, base_url=ORIGIN) as client:
            assert setup(client, token, Authenticator()).status_code == 200
            registered, key = register_device(client)
            device_id = registered["device_id"]
            session_id = registered["session_id"]
            session_token = client.cookies.get("__Host-pda-session")
            assert session_token
            proof = key.proof(
                htm="GET",
                htu=f"{ORIGIN}/api/v1/settings/expression",
                did=device_id,
                sid=session_id,
            )
            request = _api_request(session_token, proof)
            service = app.state.auth
            asyncio.run(service.authorize(request))
            if revoked == "device":
                _revoke_device(store, device_id)
            else:
                _revoke_device_key(store, device_id)
            with pytest.raises(AuthFailure) as exc_info:
                asyncio.run(service.authorize(request, revalidate=True))
            assert exc_info.value.status_code == 401
            assert exc_info.value.code == expected


def test_same_proof_across_distinct_http_requests_is_jti_replayed() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        proof = key.proof(
            htm="GET",
            htu=f"{ORIGIN}/api/v1/settings/expression",
            did=device_id,
            sid=session_id,
        )
        first = client.get(
            "/api/v1/settings/expression",
            headers={"X-PDA-Device-Proof": proof},
        )
        assert first.status_code == 200
        replay = client.get(
            "/api/v1/settings/expression",
            headers={"X-PDA-Device-Proof": proof},
        )
        assert replay.status_code == 401
        assert replay.json()["code"] == "device_proof_invalid"
        assert any(
            record.event == "device_proof"
            and record.outcome == "denied"
            and record.reason == "jti_replayed"
            for record in store.audit_records
        )
