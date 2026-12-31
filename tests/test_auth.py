import asyncio
import hashlib
import json
import secrets
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from fido2 import cbor
from fido2.cose import ES256
from fido2.utils import websafe_encode
from fido2.webauthn import (
    AttestationObject,
    AttestedCredentialData,
    AuthenticatorData,
    UserVerificationRequirement,
)
from starlette.websockets import WebSocketDisconnect

from pda_api.auth import (
    MAX_RECOVERY_KDF_ITERATIONS,
    AuthSettings,
    attested_credential_data,
    digest,
    install_auth,
    utc_now,
)
from pda_api.main import create_app
from pda_persistence.auth_credentials import NewChallenge, NewRecoveryCode
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.tools import MemoryToolStore


def test_auth_defaults_to_enforce_and_rejects_unsafe_configuration() -> None:
    settings = AuthSettings(origin="https://companion.example.test")
    assert settings.mode == "enforce"
    for origin in ("http://companion.example.test", "https://example.test/path"):
        with pytest.raises(ValueError):
            AuthSettings(origin=origin)
    with pytest.raises(ValueError):
        AuthSettings.model_validate(
            {"origin": "https://example.test", "mode": "invalid"}
        )


def test_auth_is_fail_closed_without_store_and_rejects_http_and_foreign_origin() -> (
    None
):
    app = create_app()
    install_auth(app, AuthSettings(origin="https://testserver"))
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/v1/auth/status").status_code == 503
        assert (
            client.post(
                "/api/v1/auth/login-options",
                json={},
                headers={"Origin": "https://evil.test"},
            ).status_code
            == 403
        )
    with TestClient(app) as client:
        assert client.get("/api/v1/auth/status").status_code == 403


ORIGIN = "https://testserver"


class Authenticator:
    """Synthetic WebAuthn device: private key never enters the application."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.id = secrets.token_bytes(32)
        self.counter = 0

    def respond(
        self, options, *, register=False, origin=ORIGIN, flags=None, rp_id="testserver"
    ):
        public = options["publicKey"]
        client = json.dumps(
            {
                "type": "webauthn.create" if register else "webauthn.get",
                "challenge": public["challenge"],
                "origin": origin,
            }
        ).encode()
        self.counter += 1
        if flags is None:
            flags = AuthenticatorData.FLAG.UP | AuthenticatorData.FLAG.UV
            if register:
                flags |= AuthenticatorData.FLAG.AT
        credential = (
            AttestedCredentialData.create(
                bytes(16), self.id, ES256.from_cryptography_key(self.key.public_key())
            )
            if register
            else b""
        )
        data = AuthenticatorData.create(
            hashlib.sha256(rp_id.encode()).digest(),
            AuthenticatorData.FLAG(flags),
            self.counter,
            credential,
        )
        response = {"clientDataJSON": websafe_encode(client)}
        if register:
            response["attestationObject"] = websafe_encode(
                AttestationObject(
                    cbor.encode({"fmt": "none", "attStmt": {}, "authData": bytes(data)})
                )
            )
        else:
            response["authenticatorData"] = websafe_encode(bytes(data))
            response["signature"] = websafe_encode(
                self.key.sign(
                    bytes(data) + hashlib.sha256(client).digest(),
                    ec.ECDSA(hashes.SHA256()),
                )
            )
        return {
            "id": websafe_encode(self.id),
            "rawId": websafe_encode(self.id),
            "type": "public-key",
            "response": response,
        }


def post(client, action, body=None):
    csrf = client.cookies.get("__Host-pda-csrf", "")
    return client.post(
        f"/api/v1/auth/{action}",
        json=body or {},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
    )


def fixture(**settings):
    store = MemoryNormalizedAuthStore()
    app = create_app(origin=ORIGIN)
    service = install_auth(app, AuthSettings(origin=ORIGIN, **settings), store)
    token = secrets.token_urlsafe(32)
    asyncio.run(service.bootstrap(token, time.time() + 600))
    return app, store, token


def audit_event(record):
    return {
        "event": record.event,
        "outcome": record.outcome,
        "actor_id": str(record.actor_id) if record.actor_id else None,
        "session_id": str(record.session_id) if record.session_id else None,
        "target_id": record.target_id,
        "status_code": record.status_code,
        "error_code": record.error_code,
    }


def raw_sessions(store: MemoryNormalizedAuthStore):
    return [item for item in store.list_raw_sessions() if item.revoked_at is None]


def attempt_count(store: MemoryNormalizedAuthStore, bucket: str) -> int:
    return [name for name, _ in store.list_raw_attempts()].count(digest(bucket))


def complete(client, options, device, *, flags=None, register=False, origin=ORIGIN):
    return post(
        client,
        "complete",
        {
            "credential": device.respond(
                options, register=register, origin=origin, flags=flags
            )
        },
    )


def setup(client, token, device):
    options = post(client, "setup-options", {"token": token})
    assert options.status_code == 200
    return complete(client, options.json(), device, register=True)


def test_forwarded_host_supports_auth_commands_and_authenticated_websocket():
    app, _, token = fixture()

    class Events:
        async def events(self, *_args):
            return []

    app.state.chat = Events()
    proxy_headers = {"Host": "localhost:9444", "X-Forwarded-Host": "testserver"}
    with TestClient(app, base_url=ORIGIN, headers=proxy_headers) as client:
        assert client.get("/api/v1/auth/status").status_code == 200
        assert setup(client, token, Authenticator()).status_code == 200
        assert client.get("/api/v1/auth/status").json()["authenticated"]
        assert client.post("/api/v1/auth/revoke-all", json={}).status_code == 403
        assert (
            client.post(
                "/api/v1/auth/revoke-all", json={}, headers={"Origin": ORIGIN}
            ).status_code
            == 403
        )
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws",
            headers={**proxy_headers, "Origin": ORIGIN},
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                "wss://testserver/api/v1/events/ws",
                headers={**proxy_headers, "Origin": "https://evil.test"},
            ),
        ):
            pass
        assert (
            client.post(
                "/api/v1/auth/login-options",
                json={},
                headers={"Origin": "https://evil.test"},
            ).status_code
            == 403
        )
    with TestClient(app, headers=proxy_headers) as client:
        assert client.get("/api/v1/auth/status").status_code == 403


@pytest.mark.parametrize(
    "forwarded",
    [
        [("X-Forwarded-Host", "")],
        [("X-Forwarded-Host", "evil.test")],
        [("X-Forwarded-Host", "testserver:9444")],
        [("X-Forwarded-Host", " testserver")],
        [("X-Forwarded-Host", "testserver ")],
        [("X-Forwarded-Host", "testserver, evil.test")],
        [("X-Forwarded-Host", "evil.test, testserver")],
        [("X-Forwarded-Host", "testserver"), ("X-Forwarded-Host", "evil.test")],
        [("X-Forwarded-Host", "evil.test"), ("X-Forwarded-Host", "testserver")],
        [("X-Forwarded-Host", "testserver"), ("X-Forwarded-Host", "testserver")],
    ],
)
def test_invalid_forwarded_host_never_falls_back_to_valid_host(forwarded):
    app, _, token = fixture()

    class Events:
        async def events(self, *_args):
            return []

    app.state.chat = Events()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws", headers={"Origin": ORIGIN}
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}
        assert client.get("/api/v1/auth/status", headers=forwarded).status_code == 403
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                "wss://testserver/api/v1/events/ws",
                headers={
                    "X-Forwarded-Host": ", ".join(value for _, value in forwarded),
                    "Origin": ORIGIN,
                },
            ),
        ):
            pass


def test_forwarded_host_must_include_the_exact_public_port():
    app = create_app()
    install_auth(app, AuthSettings(origin="https://testserver:8443"))
    with TestClient(app, base_url="https://localhost:9444") as client:
        # A valid boundary reaches the existing fail-closed missing-store check.
        assert (
            client.get(
                "/api/v1/auth/status",
                headers={"X-Forwarded-Host": "testserver:8443"},
            ).status_code
            == 503
        )
        assert (
            client.get(
                "/api/v1/auth/status", headers={"X-Forwarded-Host": "testserver"}
            ).status_code
            == 403
        )


def test_setup_consumes_token_and_creates_secure_session_without_public_signup():
    app, store, token = fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert post(client, "setup-options", {"token": "wrong"}).status_code == 401
        response = setup(client, token, Authenticator())
        assert response.status_code == 200
        cookies = response.headers.get_list("set-cookie")
        assert any(
            "__Host-pda-session=" in cookie
            and all(
                flag in cookie
                for flag in ("HttpOnly", "Secure", "SameSite=strict", "Path=/")
            )
            for cookie in cookies
        )
        assert client.get("/api/v1/auth/status").json()["authenticated"]
        assert post(client, "setup-options", {"token": token}).status_code == 404
        assert post(client, "complete", {"credential": {}}).status_code == 401
        assert client.post("/api/v1/register", json={}).status_code == 404
    persisted = str(store.list_raw_setup_tokens()) + str(
        store.list_raw_recovery_codes()
    )
    assert token not in persisted
    assert all(
        item.consumed_at is not None for item in store.list_raw_setup_tokens()
    )
    assert store.owner_id is not None


def test_logout_only_revokes_the_calling_session_even_with_another_session_id():
    app, store, token = fixture(attempt_limit=100)
    device = Authenticator()
    with (
        TestClient(app, base_url=ORIGIN) as first,
        TestClient(app, base_url=ORIGIN) as second,
    ):
        assert setup(first, token, device).status_code == 200
        options = post(second, "login-options").json()
        assert (
            post(
                second, "complete", {"credential": device.respond(options)}
            ).status_code
            == 200
        )
        other = next(
            item["id"]
            for item in post(first, "sessions").json()["items"]
            if not item["current"]
        )
        asyncio.run(
            store.update_sessions(
                last_verified_at=datetime.fromtimestamp(
                    time.time() - 301, tz=UTC
                )
            )
        )
        assert post(first, "logout", {"id": other}).status_code == 200
        assert not first.get("/api/v1/auth/status").json()["authenticated"]
        assert second.get("/api/v1/auth/status").json()["authenticated"]


def test_passkey_label_uses_submitted_name_and_defaults_when_blank():
    app, _, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        options = post(client, "setup-options", {"token": token}).json()
        response = post(
            client,
            "complete",
            {
                "credential": device.respond(options, register=True),
                "label": "  Laptop Passkey  ",
            },
        )
        assert response.status_code == 200
        assert [
            item["label"] for item in post(client, "credentials").json()["items"]
        ] == ["Laptop Passkey"]

        options = post(client, "register-options").json()
        response = post(
            client,
            "complete",
            {
                "credential": Authenticator().respond(options, register=True),
                "label": "   ",
            },
        )
        assert response.status_code == 200
        labels = sorted(
            item["label"] for item in post(client, "credentials").json()["items"]
        )
        assert labels == ["Laptop Passkey", "Passkey"]


def test_recovery_revokes_existing_credentials_and_registers_replacement():
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        for _ in range(15):
            options = post(client, "register-options").json()
            assert (
                post(
                    client,
                    "complete",
                    {"credential": Authenticator().respond(options, register=True)},
                ).status_code
                == 200
            )
        code = post(client, "recovery-codes").json()["codes"][0]
        recovered = post(client, "recover", {"code": code})
        assert recovered.status_code == 200
        assert recovered.json()["existing_passkeys_revoked"] is True
        assert all(
            item.revoked_at is not None for item in store.list_raw_credentials()
        )
        options = post(client, "register-options")
        assert options.status_code == 200
        assert (
            post(
                client,
                "complete",
                {"credential": Authenticator().respond(options.json(), register=True)},
            ).status_code
            == 200
        )
        assert len(post(client, "credentials").json()["items"]) == 1
        raw = store.list_raw_credentials()
        assert len(raw) == 17
        assert sum(item.revoked_at is None for item in raw) == 1


def test_auth_audit_identifies_actor_target_and_failure_without_secrets():
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        session = post(client, "sessions").json()["items"][0]
        secret = client.cookies.get("__Host-pda-session")
        csrf = client.cookies.get("__Host-pda-csrf")
        assert (
            client.post(
                "/api/v1/auth/recovery-codes", json={}, headers={"Origin": ORIGIN}
            ).status_code
            == 403
        )
        denied = audit_event(store.audit_records[-1])
        assert denied["actor_id"] == str(store.owner_id)
        assert denied["session_id"] == session["id"]
        assert denied["status_code"] == 403
        assert denied["error_code"] == "csrf_rejected"
        assert post(client, "revoke-session", {"id": session["id"]}).status_code == 200
        revoked = audit_event(store.audit_records[-1])
        assert revoked["target_id"] == f"session:{session['id']}"
        assert revoked["status_code"] == 200
        assert revoked["error_code"] is None
        serialized = json.dumps(
            [audit_event(event) for event in store.audit_records]
        )
        assert token not in serialized
        assert "__Host-pda-session" not in serialized
        assert secret and secret not in serialized
        assert csrf and csrf not in serialized


@pytest.mark.parametrize(
    "body,code", [([], "invalid_request"), ({"code": "x" * 33000}, "request_too_large")]
)
def test_invalid_auth_bodies_are_audited_without_the_body(body, code):
    app, store, _ = fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.post(
            "/api/v1/auth/recover", json=body, headers={"Origin": ORIGIN}
        )
        assert response.status_code == 422
        assert store.audit_records
        event = audit_event(store.audit_records[-1])
        assert event["event"] == "recover"
        assert event["error_code"] == code
        assert event["status_code"] == 422
        assert "x" * 100 not in json.dumps(event)


def test_login_reauth_rotation_recovery_and_revocation():
    app, store, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        original = client.cookies.get("__Host-pda-session")
        codes = post(client, "recovery-codes").json()["codes"]
        assert all(
            code not in str(store.list_raw_recovery_codes()) for code in codes
        )
        assert post(client, "rotate").status_code == 200
        assert client.cookies.get("__Host-pda-session") != original
        assert post(client, "logout").status_code == 200
        assert not client.get("/api/v1/auth/status").json()["authenticated"]
        options = post(client, "login-options").json()
        assert (
            post(
                client, "complete", {"credential": device.respond(options)}
            ).status_code
            == 200
        )
        assert len(post(client, "credentials").json()["items"]) == 1
        assert len(post(client, "sessions").json()["items"]) == 1
        asyncio.run(
            store.update_sessions(
                last_verified_at=datetime.fromtimestamp(
                    time.time() - 301, tz=UTC
                )
            )
        )
        assert post(client, "recovery-codes").status_code == 401
        options = post(client, "reauth-options").json()
        assert (
            post(
                client, "complete", {"credential": device.respond(options)}
            ).status_code
            == 200
        )
        assert post(client, "recover", {"code": codes[0]}).status_code == 200
        assert post(client, "recover", {"code": codes[0]}).status_code == 401
        assert post(client, "sessions").status_code == 401
        replacement = Authenticator()
        options = post(client, "register-options").json()
        assert (
            post(
                client,
                "complete",
                {"credential": replacement.respond(options, register=True)},
            ).status_code
            == 200
        )
        assert len(post(client, "credentials").json()["items"]) == 1
        assert post(client, "revoke-all").status_code == 200
        assert post(client, "sessions").status_code == 401


@pytest.mark.parametrize(
    "origin,flags",
    [
        ("https://evil.test", None),
        (ORIGIN, AuthenticatorData.FLAG.UP | AuthenticatorData.FLAG.AT),
        (ORIGIN, AuthenticatorData.FLAG.UV | AuthenticatorData.FLAG.AT),
    ],
)
def test_webauthn_requires_exact_origin_presence_and_verification(origin, flags):
    app, _, token = fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        options = post(client, "setup-options", {"token": token}).json()
        device = Authenticator()
        assert (
            complete(
                client,
                options,
                device,
                register=True,
                origin=origin,
                flags=flags,
            ).status_code
            == 401
        )
        assert complete(client, options, device, register=True).status_code == 401


def test_passkey_login_skips_user_verification_but_reauth_requires_it():
    app, _, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        setup_options = post(client, "setup-options", {"token": token}).json()
        assert (
            setup_options["publicKey"]["authenticatorSelection"]["userVerification"]
            == "required"
        )
        assert complete(client, setup_options, device, register=True).status_code == 200
        assert post(client, "logout").status_code == 200
        login_options = post(client, "login-options").json()
        assert login_options["publicKey"]["userVerification"] == "discouraged"
        assert (
            complete(
                client,
                login_options,
                device,
                flags=AuthenticatorData.FLAG.UP,
            ).status_code
            == 200
        )
        for flags, status in ((AuthenticatorData.FLAG.UP, 401), (None, 200)):
            reauth_options = post(client, "reauth-options").json()
            assert reauth_options["publicKey"]["userVerification"] == "required"
            assert (
                complete(client, reauth_options, device, flags=flags).status_code
                == status
            )


def test_auth_expiry_csrf_and_database_outage():
    app, store, token = fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        assert (
            client.post(
                "/api/v1/auth/sessions", json={}, headers={"Origin": ORIGIN}
            ).status_code
            == 403
        )
        asyncio.run(
            store.update_sessions(
                last_activity_at=datetime.fromtimestamp(
                    time.time() - 1801, tz=UTC
                )
            )
        )
        assert post(client, "sessions").status_code == 401
        store.available = False
        assert client.get("/api/v1/auth/status").status_code == 503
        assert client.get("/api/v1/messages").status_code == 503


def test_rate_limit_and_challenge_expiry():
    app, store, token = fixture(attempt_limit=3)
    with TestClient(app, base_url=ORIGIN) as client:
        options = post(client, "setup-options", {"token": token}).json()
        asyncio.run(
            store.update_challenges(
                expires_at=datetime.fromtimestamp(time.time() - 1, tz=UTC)
            )
        )
        assert (
            post(
                client,
                "complete",
                {"credential": Authenticator().respond(options, register=True)},
            ).status_code
            == 401
        )
        assert post(client, "setup-options", {"token": "wrong"}).status_code == 401
        assert post(client, "setup-options", {"token": "wrong"}).status_code == 401
        assert post(client, "setup-options", {"token": token}).status_code == 429


def test_successful_auth_actions_do_not_consume_rate_limit():
    app, _, token = fixture(attempt_limit=2)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        for _ in range(5):
            assert post(client, "sessions").status_code == 200
            assert post(client, "credentials").status_code == 200
        options = post(client, "reauth-options").json()
        assert (
            post(
                client, "complete", {"credential": device.respond(options)}
            ).status_code
            == 200
        )
        options = post(client, "register-options").json()
        assert (
            post(
                client,
                "complete",
                {"credential": Authenticator().respond(options, register=True)},
            ).status_code
            == 200
        )
        assert len(post(client, "credentials").json()["items"]) == 2


def test_setup_and_session_absolute_expiry_and_same_origin():
    app, store, token = fixture()
    asyncio.run(
        store.update_setup_tokens(
            expires_at=datetime.fromtimestamp(time.time() - 1, tz=UTC)
        )
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert post(client, "setup-options", {"token": token}).status_code == 401
        asyncio.run(
            store.update_setup_tokens(
                expires_at=datetime.fromtimestamp(time.time() + 600, tz=UTC)
            )
        )
        assert setup(client, token, Authenticator()).status_code == 200
        assert (
            client.get(
                "/api/v1/auth/status",
                headers={"Origin": "https://testserver.evil.test"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/turns", json={"text": "hi"}, headers={"Origin": ORIGIN}
            ).status_code
            == 403
        )
        asyncio.run(
            store.update_sessions(
                absolute_expires_at=datetime.fromtimestamp(
                    time.time() - 1, tz=UTC
                )
            )
        )
        assert post(client, "sessions").status_code == 401


def test_revoking_device_closes_its_sessions_and_recovery_expires():
    app, store, token = fixture(attempt_limit=100)
    first = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, first).status_code == 200
        original = client.cookies.get("__Host-pda-session")
        options = post(client, "register-options").json()
        assert (
            post(
                client,
                "complete",
                {"credential": Authenticator().respond(options, register=True)},
            ).status_code
            == 200
        )
        assert (
            post(
                client, "revoke-credential", {"id": websafe_encode(first.id)}
            ).status_code
            == 200
        )
        codes = post(client, "recovery-codes").json()["codes"]
        asyncio.run(
            store.update_recovery_codes(
                expires_at=datetime.fromtimestamp(time.time() - 1, tz=UTC)
            )
        )
        assert post(client, "recover", {"code": codes[0]}).status_code == 401
        client.cookies.clear()
        assert original is not None
        client.cookies.set("__Host-pda-session", original)
        assert post(client, "sessions").status_code == 401


def test_explicit_disabled_preserves_database_requirement_and_audit(caplog):
    app, store, token = fixture(mode="disabled")
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        client.cookies.clear()
        assert client.get("/api/v1/auth/status").json()["warning"]
        # Authorization succeeds, but the unrelated chat store is not configured.
        assert client.get("/api/v1/messages").json()["code"] == "storage_unavailable"
        assert any(item.event == "disabled_access" for item in store.audit_records)
        store.available = False
        assert client.get("/api/v1/messages").status_code == 503
    assert "DISABLED" in caplog.text


def test_websocket_origin_and_live_session_revocation():
    app, _, token = fixture()

    class Events:
        async def events(self, *_args):
            return []

    app.state.chat = Events()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                "wss://testserver/api/v1/events/ws",
                headers={"Origin": "https://evil.test"},
            ),
        ):
            pass
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws", headers={"Origin": ORIGIN}
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}
            assert post(client, "revoke-all").status_code == 200
            with pytest.raises(WebSocketDisconnect):
                socket.receive_json()


def test_concurrent_setup_ceremonies_create_only_one_owner():
    app, _, token = fixture()
    from concurrent.futures import ThreadPoolExecutor

    with (
        TestClient(app, base_url=ORIGIN) as first,
        TestClient(app, base_url=ORIGIN) as second,
    ):
        first_options = post(first, "setup-options", {"token": token}).json()
        second_options = post(second, "setup-options", {"token": token}).json()
        with ThreadPoolExecutor(2) as pool:
            responses = list(
                pool.map(
                    lambda item: (
                        post(
                            item[0],
                            "complete",
                            {
                                "credential": Authenticator().respond(
                                    item[1], register=True
                                )
                            },
                        ).status_code
                    ),
                    [(first, first_options), (second, second_options)],
                )
            )
        assert sorted(responses) == [200, 401]


def test_disabled_general_api_does_not_consume_auth_attempt_budget():
    app, store, token = fixture(mode="disabled", attempt_limit=2)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        owner_id = store.owner_id
        assert owner_id is not None
        client.cookies.clear()
        for _ in range(5):
            assert client.get("/api/v1/messages").status_code == 503
        bucket = f"api:disabled:{owner_id}"
        assert attempt_count(store, bucket) == 5
        assert attempt_count(store, "auth") == 0
        assert post(client, "recover", {"code": "wrong"}).status_code == 401
        assert post(client, "recover", {"code": "wrong"}).status_code == 401
        assert post(client, "recover", {"code": "wrong"}).status_code == 429


def test_disabled_api_and_tool_buckets_are_independent():
    app, store, token = fixture(mode="disabled", api_limit=1, tool_limit=1)
    app.state.tools.repository = MemoryToolStore()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        owner_id = store.owner_id
        assert owner_id is not None
        client.cookies.clear()
        assert client.get("/api/v1/messages").status_code == 503
        assert client.get("/api/v1/messages").status_code == 429
        missing = uuid4()
        assert client.get(f"/api/v1/tools/calls/{missing}").status_code == 404
        assert client.get(f"/api/v1/tools/calls/{missing}").status_code == 429
        assert attempt_count(store, f"api:disabled:{owner_id}") == 1
        assert attempt_count(store, f"tool:{owner_id}:read") == 1


def test_legacy_attempts_format_still_enforced_and_ignored_for_new_buckets():
    app, store, token = fixture(
        mode="disabled", attempt_limit=2, api_limit=5, tool_limit=5
    )
    app.state.tools.repository = MemoryToolStore()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        client.cookies.clear()
        now_dt = utc_now()
        store.seed_attempts(digest("auth"), [now_dt, now_dt])
        store.seed_attempts(digest("disabled"), [now_dt] * 100)
        store.seed_attempts(digest("tools"), [now_dt] * 100)
        for _ in range(5):
            assert client.get("/api/v1/messages").status_code == 503
        assert client.get("/api/v1/messages").status_code == 429
        missing = uuid4()
        assert client.get(f"/api/v1/tools/calls/{missing}").status_code == 404
        assert post(client, "recover", {"code": "wrong"}).status_code == 429
        assert attempt_count(store, "disabled") == 100
        assert attempt_count(store, "tools") == 100


def test_up_only_login_keeps_session_but_is_not_uv_fresh():
    app, store, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        assert post(client, "logout").status_code == 200
        options = post(client, "login-options").json()
        assert (
            complete(
                client, options, device, flags=AuthenticatorData.FLAG.UP
            ).status_code
            == 200
        )
        assert client.get("/api/v1/auth/status").json()["authenticated"]
        active = raw_sessions(store)
        assert len(active) == 1
        assert active[0].last_verified_at is None
        assert post(client, "recovery-codes").status_code == 401
        assert post(client, "revoke-credential", {"id": ""}).status_code == 401
        assert post(client, "revoke-all").status_code == 401
        assert post(client, "revoke-session", {"id": ""}).status_code == 401
        assert post(client, "register-options").status_code == 401
        reauth_options = post(client, "reauth-options")
        assert reauth_options.status_code == 200
        assert (
            complete(
                client,
                reauth_options.json(),
                device,
                flags=AuthenticatorData.FLAG.UP,
            ).status_code
            == 401
        )


def test_rotation_preserves_uv_freshness():
    app, store, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        original_verified = store.list_raw_sessions()[0].last_verified_at
        assert original_verified is not None
        assert post(client, "rotate").status_code == 200
        rotated = raw_sessions(store)
        assert len(rotated) == 1
        assert rotated[0].last_verified_at == original_verified
        assert post(client, "recovery-codes").status_code == 200
        stale = datetime.fromtimestamp(time.time() - 301, tz=UTC)
        asyncio.run(store.update_sessions(last_verified_at=stale))
        assert post(client, "rotate").status_code == 200
        rotated = raw_sessions(store)
        assert len(rotated) == 1
        assert rotated[0].last_verified_at == stale
        assert post(client, "recovery-codes").status_code == 401


def test_uv_backed_login_is_uv_fresh():
    app, store, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        assert post(client, "logout").status_code == 200
        options = post(client, "login-options").json()
        before = time.time()
        assert complete(client, options, device).status_code == 200
        active = raw_sessions(store)
        assert len(active) == 1
        assert active[0].last_verified_at is not None
        assert (
            datetime.fromtimestamp(before, tz=UTC)
            <= active[0].last_verified_at
            <= utc_now()
        )
        assert post(client, "recovery-codes").status_code == 200


def test_recovery_session_cannot_request_reauth():
    app, _, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        code = post(client, "recovery-codes").json()["codes"][0]
        assert post(client, "recover", {"code": code}).status_code == 200
        assert post(client, "reauth-options").status_code == 401


def test_recovery_complete_rejects_reauth_and_registration_restores_full_lifetime():
    app, store, token = fixture(attempt_limit=100)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        code = post(client, "recovery-codes").json()["codes"][0]
        assert post(client, "recover", {"code": code}).status_code == 200
        recovery_session = raw_sessions(store)[0]
        assert recovery_session.recovery
        credentials = [
            attested_credential_data(item)
            for item in store.list_raw_credentials()
            if item.revoked_at is None
        ]
        options, internal = app.state.auth.server.authenticate_begin(
            credentials=credentials,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        flow = secrets.token_urlsafe(32)
        challenge_now = utc_now()

        async def insert_reauth_challenge():
            async with store.transaction() as tx:
                assert await tx.credentials.insert_challenge(
                    NewChallenge(
                        purpose="reauth",
                        challenge_hash=digest(flow),
                        binding_type="session",
                        binding_id=str(recovery_session.id),
                        created_at=challenge_now,
                        expires_at=challenge_now + timedelta(seconds=120),
                        session_id=recovery_session.id,
                        state=internal,
                    )
                )

        asyncio.run(insert_reauth_challenge())
        client.cookies.set("__Host-pda-ceremony", flow)
        assert (
            post(
                client, "complete", {"credential": device.respond(options)}
            ).status_code
            == 401
        )
        before = time.time()
        options = post(client, "register-options")
        assert options.status_code == 200
        assert (
            post(
                client,
                "complete",
                {"credential": Authenticator().respond(options.json(), register=True)},
            ).status_code
            == 200
        )
        active = raw_sessions(store)
        assert len(active) == 1
        assert not active[0].recovery
        assert active[0].absolute_expires_at.timestamp() > before + 600
        assert active[0].absolute_expires_at.timestamp() > before + 86400 - 60
        assert post(client, "sessions").status_code == 200


def test_ordinary_authenticated_api_request_does_not_append_auth_audit():
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        store.clear_audit()
        response = client.get("/api/v1/messages")
        assert response.status_code != 401
        assert store.audit_records == []
        with TestClient(app, base_url=ORIGIN) as anonymous:
            assert anonymous.get("/api/v1/messages").status_code == 401
        events = [
            item for item in store.audit_records if item.event == "session_access"
        ]
        assert len(events) == 1
        assert events[0].outcome == "denied"
        assert events[0].status_code == 401
        assert events[0].error_code == "session_missing"


def test_authenticated_request_throttles_activity_writes():
    app, store, token = fixture(
        attempt_limit=100, activity_write_interval_seconds=60
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200

        def activity_request():
            return client.put(
                "/api/v1/settings/expression",
                json={"expression_intensity": 0.5},
                headers={
                    "Origin": ORIGIN,
                    "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", ""),
                },
            )

        initial_activity = raw_sessions(store)[0].last_activity_at
        store.clear_audit()
        assert activity_request().status_code != 401
        assert activity_request().status_code != 401
        assert store.audit_records == []
        assert raw_sessions(store)[0].last_activity_at == initial_activity
        old_activity = utc_now() - timedelta(seconds=61)
        asyncio.run(store.update_sessions(last_activity_at=old_activity))
        before = utc_now()
        assert activity_request().status_code != 401
        updated = raw_sessions(store)[0].last_activity_at
        assert updated > old_activity
        assert updated >= before
        assert store.audit_records == []


def test_revoke_credential_invalidates_sessions_and_challenges_and_protects_last_active():
    app, store, token = fixture(attempt_limit=100)
    first = Authenticator()
    second = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, first).status_code == 200
        options = post(client, "register-options").json()
        assert (
            post(
                client,
                "complete",
                {"credential": second.respond(options, register=True)},
            ).status_code
            == 200
        )
        assert post(client, "logout").status_code == 200
        options = post(client, "login-options").json()
        assert complete(client, options, first).status_code == 200
        assert post(client, "register-options").status_code == 200
        challenge = next(
            item
            for item in store.list_raw_challenges()
            if item.consumed_at is None
        )
        session = raw_sessions(store)[0]
        first_record = next(
            item
            for item in store.list_raw_credentials()
            if item.credential_id == websafe_encode(first.id)
        )
        assert session.initial_credential_id == first_record.id
        response = post(client, "revoke-credential", {"id": websafe_encode(first.id)})
        assert response.status_code == 200
        assert raw_sessions(store) == []
        invalidated = next(
            item
            for item in store.list_raw_challenges()
            if item.id == challenge.id
        )
        assert invalidated.consumed_at is not None
        assert client.cookies.get("__Host-pda-session") is None
        assert client.cookies.get("__Host-pda-csrf") is None
        login = post(client, "login-options").json()
        assert complete(client, login, second).status_code == 200
        assert (
            post(client, "revoke-credential", {"id": websafe_encode(second.id)}).status_code
            == 409
        )
        assert len(
            [
                item
                for item in store.list_raw_credentials()
                if item.revoked_at is None
            ]
        ) == 1


def test_revoking_current_credential_clears_cookies_and_other_credential_preserves_them():
    app, _, token = fixture(attempt_limit=100)
    first = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, first).status_code == 200
        second = Authenticator()
        options = post(client, "register-options").json()
        assert (
            post(
                client,
                "complete",
                {"credential": second.respond(options, register=True)},
            ).status_code
            == 200
        )
        third = Authenticator()
        options = post(client, "register-options").json()
        assert (
            post(
                client,
                "complete",
                {"credential": third.respond(options, register=True)},
            ).status_code
            == 200
        )
        session_cookie = client.cookies.get("__Host-pda-session")
        csrf_cookie = client.cookies.get("__Host-pda-csrf")
        response = post(client, "revoke-credential", {"id": websafe_encode(first.id)})
        assert response.status_code == 200
        headers = response.headers.get_list("set-cookie")
        assert not any(
            header.startswith("__Host-pda-session=") and "Max-Age=0" in header
            for header in headers
        )
        assert not any(
            header.startswith("__Host-pda-csrf=") and "Max-Age=0" in header
            for header in headers
        )
        assert client.cookies.get("__Host-pda-session") == session_cookie
        assert client.cookies.get("__Host-pda-csrf") == csrf_cookie
        assert client.get("/api/v1/auth/status").json()["authenticated"]
        response = post(client, "revoke-credential", {"id": websafe_encode(third.id)})
        assert response.status_code == 200
        headers = response.headers.get_list("set-cookie")
        assert any(
            header.startswith("__Host-pda-session=")
            and "Max-Age=0" in header
            and all(
                flag in header for flag in ("HttpOnly", "Secure", "SameSite=strict")
            )
            for header in headers
        )
        assert any(
            header.startswith("__Host-pda-csrf=")
            and "Max-Age=0" in header
            and "Secure" in header
            and "SameSite=strict" in header
            for header in headers
        )
        assert client.cookies.get("__Host-pda-session") is None
        assert client.cookies.get("__Host-pda-csrf") is None
        assert not client.get("/api/v1/auth/status").json()["authenticated"]


def test_recovery_codes_use_pbkdf2_and_legacy_hashes_still_recover():
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        codes = post(client, "recovery-codes").json()["codes"]
        assert len(codes) == 8
        raw_codes = store.list_raw_recovery_codes()
        assert len(raw_codes) == len(codes)
        for entry, code in zip(raw_codes, codes, strict=True):
            assert entry.digest.startswith("pbkdf2_sha256$")
            assert (
                entry.digest != hashlib.sha256((entry.salt + code).encode()).hexdigest()
            )
        assert post(client, "recover", {"code": codes[0]}).status_code == 200
        assert post(client, "recover", {"code": codes[0]}).status_code == 401
        assert post(client, "register-options").status_code == 200

    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        code = secrets.token_urlsafe(24)
        salt = secrets.token_hex(16)
        owner_id = store.owner_id
        assert owner_id is not None
        seed_now = utc_now()

        async def seed_legacy_recovery_code():
            async with store.transaction() as tx:
                await tx.credentials.replace_recovery_codes(
                    owner_id,
                    records=[
                        NewRecoveryCode(
                            salt=salt,
                            digest=hashlib.sha256(
                                (salt + code).encode()
                            ).hexdigest(),
                            expires_at=seed_now + timedelta(seconds=600),
                        )
                    ],
                    now=seed_now,
                )

        asyncio.run(seed_legacy_recovery_code())
        assert post(client, "recover", {"code": code}).status_code == 200
        assert post(client, "recover", {"code": code}).status_code == 401


def test_recovery_rejects_pbkdf2_iterations_above_bound_without_hashing(monkeypatch):
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        salt = secrets.token_hex(16)
        owner_id = store.owner_id
        assert owner_id is not None
        seed_now = utc_now()

        async def seed_oversized_recovery_code():
            async with store.transaction() as tx:
                await tx.credentials.replace_recovery_codes(
                    owner_id,
                    records=[
                        NewRecoveryCode(
                            salt=salt,
                            digest=(
                                f"pbkdf2_sha256${MAX_RECOVERY_KDF_ITERATIONS + 1}$"
                                + "00" * 32
                            ),
                            expires_at=seed_now + timedelta(seconds=600),
                        )
                    ],
                    now=seed_now,
                )

        asyncio.run(seed_oversized_recovery_code())

        def unexpected_pbkdf2(*_args, **_kwargs):
            raise AssertionError("PBKDF2 must not run above the iteration bound")

        monkeypatch.setattr(hashlib, "pbkdf2_hmac", unexpected_pbkdf2)
        assert post(client, "recover", {"code": "candidate"}).status_code == 401
