"""Device management, trust renewal, key rotation and key loss tests (#481/#482)."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx2
import pytest
from fastapi.testclient import TestClient
from fido2.webauthn import AuthenticatorData
from sqlalchemy import select

from pda_api import auth as auth_module
from pda_api.auth import AuthSettings, digest, install_auth
from pda_api.main import create_app
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth_proof import hash_challenge
from pda_persistence.auth_store import PostgresNormalizedAuthStore
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.schema import auth_session
from test_auth import ORIGIN, Authenticator, fixture, post, setup
from test_auth_connection_tickets import (
    _events_app,
    _expect_disconnect,
    _issue_ticket,
    _register,
)
from test_auth_device_binding import DeviceKey, _register_body, register_device
from test_auth_reissue_and_policy import FakeClock, _session

DEVICE_LIST_KEYS = {
    "id",
    "name",
    "client_type",
    "trust_state",
    "assurance_level",
    "trust_established_at",
    "trust_expires_at",
    "created_at",
    "last_seen_at",
    "last_proof_at",
    "revoked_at",
    "key_state",
    "current",
}


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(auth_module, "utc_now", fake)
    return fake


def _post_with_proof(
    client: TestClient,
    path: str,
    key: DeviceKey | None,
    device_id: str | None,
    session_id: str | None,
    body: dict | None = None,
    *,
    iat: int | None = None,
    include_csrf: bool = True,
    include_proof: bool = True,
    proof_override: str | None = None,
):
    headers: dict[str, str] = {"Origin": ORIGIN}
    if include_csrf:
        headers["X-CSRF-Token"] = client.cookies.get("__Host-pda-csrf") or ""
    if include_proof:
        if proof_override is not None:
            headers["X-PDA-Device-Proof"] = proof_override
        else:
            assert key is not None and device_id is not None and session_id is not None
            headers["X-PDA-Device-Proof"] = key.proof(
                htm="POST",
                htu=f"{ORIGIN}{path}",
                did=device_id,
                sid=session_id,
                iat=iat,
            )
    return client.post(path, json=body or {}, headers=headers)


def _action_with_proof(
    client: TestClient,
    action: str,
    key: DeviceKey | None,
    device_id: str | None,
    session_id: str | None,
    body: dict | None = None,
    **kwargs,
):
    return _post_with_proof(
        client,
        f"/api/v1/auth/{action}",
        key,
        device_id,
        session_id,
        body,
        **kwargs,
    )


def _device_get(
    client: TestClient,
    key: DeviceKey,
    device_id: str,
    session_id: str,
    *,
    path: str = "/api/v1/settings/expression",
    iat: int | None = None,
):
    return client.get(
        path,
        headers={
            "X-PDA-Device-Proof": key.proof(
                htm="GET",
                htu=f"{ORIGIN}{path}",
                did=device_id,
                sid=session_id,
                iat=iat,
            )
        },
    )


def _register_device_at(client: TestClient, clock: FakeClock) -> tuple[dict, DeviceKey]:
    key = DeviceKey()
    options_response = post(client, "device-register-options")
    assert options_response.status_code == 200
    options = options_response.json()
    proof = key.proof(
        htm="POST",
        htu=f"{ORIGIN}/api/v1/auth/device-register",
        did=options["device_id"],
        sid=options["session_id"],
        challenge=options["challenge"],
        iat=int(clock.current.timestamp()),
    )
    response = post(
        client, "device-register", _register_body(key, options, proof=proof)
    )
    assert response.status_code == 200, response.text
    return response.json(), key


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


def _set_device_expired(store, device_id: str, now: datetime) -> None:
    async def mutate() -> None:
        async with store.transaction() as tx:
            current = await tx.devices.lock_device(UUID(device_id))
            assert current is not None
            updated = await tx.devices.update_device_trust(
                UUID(device_id),
                trust_state="expired",
                assurance_level=current.assurance_level,
                trust_established_at=now - timedelta(days=1),
                trust_expires_at=now - timedelta(seconds=1),
                now=now,
                expected_version=current.version,
            )
            assert updated

    asyncio.run(mutate())


def _revoke_device_direct(store, device_id: str) -> None:
    async def mutate() -> None:
        async with store.transaction() as tx:
            assert await tx.devices.mark_device_revoked(
                UUID(device_id), reason="test", now=datetime.now(UTC)
            )

    asyncio.run(mutate())


def _revoke_device_key_direct(store, device_id: str) -> None:
    async def mutate() -> None:
        async with store.transaction() as tx:
            keys = await tx.devices.list_device_keys(UUID(device_id))
            assert keys
            assert await tx.devices.revoke_device_key(
                keys[0].id, reason="test", now=datetime.now(UTC)
            )

    asyncio.run(mutate())


# ---------------------------------------------------------------------------
# #481 — Device management APIs and passkey metadata
# ---------------------------------------------------------------------------


def test_devices_list_returns_only_safe_metadata_and_current_flag() -> None:
    app, store, token = fixture(attempt_limit=100)
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        initial = client.get("/api/v1/auth/devices")
        assert initial.status_code == 200
        assert initial.json() == {"devices": []}

        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]

        missing = client.get("/api/v1/auth/devices")
        assert missing.status_code == 401
        assert missing.json()["code"] == "device_proof_required"

        listed = _device_get(
            client, key, device_id, session_id, path="/api/v1/auth/devices"
        )
        assert listed.status_code == 200, listed.text
        devices = listed.json()["devices"]
        assert len(devices) == 1
        item = devices[0]
        assert set(item) == DEVICE_LIST_KEYS
        assert item["id"] == device_id
        assert item["name"] == "Test Browser"
        assert item["client_type"] == "web_browser"
        assert item["trust_state"] == "trusted"
        assert item["assurance_level"] == 1
        assert item["key_state"] == "active"
        assert item["current"] is True
        assert item["revoked_at"] is None
        assert item["trust_established_at"] is not None
        assert item["trust_expires_at"] is not None
        assert item["created_at"] is not None
        serialized = str(item)
        assert key.key_id not in serialized
        assert "public_key" not in serialized
        assert "private" not in serialized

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
            second_registered, _ = register_device(second)
        listed_again = _device_get(
            client, key, device_id, session_id, path="/api/v1/auth/devices"
        )
        assert listed_again.status_code == 200
        by_id = {entry["id"]: entry for entry in listed_again.json()["devices"]}
        assert set(by_id) == {device_id, second_registered["device_id"]}
        assert by_id[device_id]["current"] is True
        assert by_id[second_registered["device_id"]]["current"] is False
        assert store is not None


def test_device_rename_requires_current_session_csrf_proof_and_validates() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]

        missing_proof = _action_with_proof(
            client,
            "device-rename",
            None,
            device_id,
            session_id,
            {"id": device_id, "name": "Renamed"},
            include_proof=False,
        )
        assert missing_proof.status_code == 401
        assert missing_proof.json()["code"] == "device_proof_required"

        missing_csrf = _action_with_proof(
            client,
            "device-rename",
            key,
            device_id,
            session_id,
            {"id": device_id, "name": "Renamed"},
            include_csrf=False,
        )
        assert missing_csrf.status_code == 403
        assert missing_csrf.json()["code"] == "csrf_rejected"

        for bad_name in ("", "   ", "x" * 121, "bad\x00name", "bad\nname"):
            invalid = _action_with_proof(
                client,
                "device-rename",
                key,
                device_id,
                session_id,
                {"id": device_id, "name": bad_name},
            )
            assert invalid.status_code == 422
            assert invalid.json()["code"] == "invalid_request"

        unknown = _action_with_proof(
            client,
            "device-rename",
            key,
            device_id,
            session_id,
            {"id": "00000000-0000-0000-0000-000000000000", "name": "Nope"},
        )
        assert unknown.status_code == 404

        renamed = _action_with_proof(
            client,
            "device-rename",
            key,
            device_id,
            session_id,
            {"id": device_id, "name": "  Renamed Device  "},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["name"] == "Renamed Device"
        assert _device(store, device_id).name == "Renamed Device"
        audits = [
            record
            for record in store.audit_records
            if record.event == "device-rename" and record.outcome == "ok"
        ]
        assert audits
        assert audits[-1].device_id == UUID(device_id)

        old_token = client.cookies.get("__Host-pda-session")
        old_csrf = client.cookies.get("__Host-pda-csrf")
        assert old_token is not None and old_csrf is not None
        rotated = _action_with_proof(client, "rotate", key, device_id, session_id)
        assert rotated.status_code == 200
        assert client.cookies.get("__Host-pda-session") != old_token
        client.cookies.clear()
        client.cookies.set("__Host-pda-session", old_token)
        client.cookies.set("__Host-pda-csrf", old_csrf)
        grace = _action_with_proof(
            client,
            "device-rename",
            key,
            device_id,
            session_id,
            {"id": device_id, "name": "Grace Rename"},
        )
        assert grace.status_code == 401
        assert grace.json()["code"] == "session_revoked"


def test_revoke_device_requires_uv_and_terminates_live_connection() -> None:
    app, store, token = _events_app()
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        _registered, key, device_id, session_id = _register(client)

        missing_proof = _action_with_proof(
            client,
            "revoke-device",
            None,
            device_id,
            session_id,
            {"id": device_id},
            include_proof=False,
        )
        assert missing_proof.status_code == 401
        assert missing_proof.json()["code"] == "device_proof_required"

        asyncio.run(
            store.update_sessions(
                last_verified_at=datetime.now(UTC) - timedelta(seconds=301)
            )
        )
        stale = _action_with_proof(
            client,
            "revoke-device",
            key,
            device_id,
            session_id,
            {"id": device_id},
        )
        assert stale.status_code == 401
        assert stale.json()["code"] == "step_up_required"
        asyncio.run(store.update_sessions(last_verified_at=datetime.now(UTC)))

        ticket = _issue_ticket(
            client,
            purpose="events_ws",
            key=key,
            device_id=device_id,
            session_id=session_id,
        ).json()["ticket"]
        pending_ticket = _issue_ticket(
            client,
            purpose="events_ws",
            key=key,
            device_id=device_id,
            session_id=session_id,
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/events/ws?ticket={ticket}",
            headers={"Origin": ORIGIN},
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}
            started = time.monotonic()
            revoked = _action_with_proof(
                client,
                "revoke-device",
                key,
                device_id,
                session_id,
                {"id": device_id},
            )
            assert revoked.status_code == 200, revoked.text
            _expect_disconnect(socket, timeout=1.0)
            assert time.monotonic() - started < 1.0

        assert not client.cookies.get("__Host-pda-session")
        assert not client.cookies.get("__Host-pda-csrf")
        device = _device(store, device_id)
        assert device.revoked_at is not None
        assert device.trust_state == "revoked"
        keys = _device_keys(store, device_id)
        assert keys
        assert all(item.revoked_at is not None for item in keys)
        session = _session(store, session_id)
        assert session.revoked_at is not None
        pending = next(
            record
            for record in store.list_raw_challenges()
            if record.challenge_hash == digest(pending_ticket)
        )
        assert pending.consumed_at is not None
        assert any(
            record.event == "revoke-device" and record.outcome == "ok"
            for record in store.audit_records
        )
        entity_types = {record.entity_type for record in _revocations(store)}
        assert {"device", "device_key", "auth_session"} <= entity_types

        reissue = post(
            client,
            "device-proof-options",
            {"device_id": device_id, "session_id": session_id},
        )
        assert reissue.status_code == 401


def test_revoke_other_device_keeps_current_session_cookies() -> None:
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
            second_registered, _ = register_device(second)
        other_id = second_registered["device_id"]

        revoked = _action_with_proof(
            client,
            "revoke-device",
            key,
            device_id,
            session_id,
            {"id": other_id},
        )
        assert revoked.status_code == 200, revoked.text
        assert client.cookies.get("__Host-pda-session")
        assert _device(store, other_id).revoked_at is not None
        assert _device(store, device_id).revoked_at is None


def test_credentials_include_sync_kind_created_and_last_used_metadata() -> None:
    app, store, token = fixture(attempt_limit=100)
    first = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, first).status_code == 200
        options = post(client, "register-options").json()
        synced_flags = (
            AuthenticatorData.FLAG.UP
            | AuthenticatorData.FLAG.UV
            | AuthenticatorData.FLAG.AT
            | AuthenticatorData.FLAG.BE
        )
        added = post(
            client,
            "complete",
            {
                "credential": Authenticator().respond(
                    options, register=True, flags=synced_flags
                ),
                "label": "Synced Passkey",
            },
        )
        assert added.status_code == 200, added.text

        client.cookies.clear()
        login = post(client, "login-options").json()
        assert (
            post(client, "complete", {"credential": first.respond(login)}).status_code
            == 200
        )
        listed = post(client, "credentials")
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 2
        by_label = {item["label"]: item for item in items}
        for item in items:
            assert set(item) == {
                "id",
                "label",
                "sync_kind",
                "created_at",
                "last_used_at",
            }
            assert isinstance(item["created_at"], str)
        assert by_label["Passkey"]["sync_kind"] == "device_bound"
        assert by_label["Passkey"]["last_used_at"] is not None
        assert by_label["Synced Passkey"]["sync_kind"] == "synced"
        assert by_label["Synced Passkey"]["last_used_at"] is None
        assert store is not None


# ---------------------------------------------------------------------------
# #482 — Trust expiry, UV re-trust, key rotation and key loss
# ---------------------------------------------------------------------------


def test_trust_expiry_invalidates_session_before_absolute_without_auto_extend(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = _register_device_at(client, clock)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        session = _session(store, session_id)
        assert session.absolute_expires_at > clock.current

        clock.advance(minutes=1)
        _set_device_expired(store, device_id, clock.current)
        expired_device = _device(store, device_id)
        assert expired_device is not None
        expired_at = expired_device.trust_expires_at
        assert expired_at is not None and expired_at <= clock.current
        assert session.absolute_expires_at > clock.current
        iat = int(clock.current.timestamp())

        request = _device_get(client, key, device_id, session_id, iat=iat)
        assert request.status_code == 401
        assert request.json()["code"] == "device_trust_expired"

        reissue = post(
            client,
            "device-proof-options",
            {"device_id": device_id, "session_id": session_id},
        )
        assert reissue.status_code == 401
        assert reissue.json()["code"] == "device_trust_expired"

        rotate = _action_with_proof(
            client,
            "device-key-rotate-options",
            key,
            device_id,
            session_id,
            iat=iat,
        )
        assert rotate.status_code == 401
        assert rotate.json()["code"] == "device_trust_expired"

        unchanged = _device(store, device_id)
        assert unchanged is not None
        assert unchanged.trust_expires_at == expired_at


def test_device_retrust_requires_uv_and_valid_proof_and_renews_trust(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(attempt_limit=100, device_trust_seconds=180 * 86400)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = _register_device_at(client, clock)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        clock.advance(seconds=10)
        _set_device_expired(store, device_id, clock.current)
        asyncio.run(
            store.update_sessions(
                last_verified_at=clock.current - timedelta(seconds=301)
            )
        )
        iat = int(clock.current.timestamp())
        stale = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            session_id,
            iat=iat,
        )
        assert stale.status_code == 401
        assert stale.json()["code"] == "step_up_required"

        asyncio.run(store.update_sessions(last_verified_at=clock.current))
        missing = _action_with_proof(
            client,
            "device-retrust",
            None,
            device_id,
            session_id,
            iat=iat,
            include_proof=False,
        )
        assert missing.status_code == 401
        assert missing.json()["code"] == "device_proof_required"

        bad_proof = key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/device-retrust",
            did=device_id,
            sid=session_id,
            aud="https://evil.test",
            iat=iat,
        )
        rejected = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            session_id,
            iat=iat,
            proof_override=bad_proof,
        )
        assert rejected.status_code == 401
        assert rejected.json()["code"] == "device_proof_invalid"

        before = _device(store, device_id)
        assert before is not None
        renewed = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            session_id,
            iat=iat,
        )
        assert renewed.status_code == 200, renewed.text
        payload = renewed.json()
        expected_expiry = clock.current + timedelta(days=180)
        assert payload["trust_state"] == "trusted"
        assert payload["assurance_level"] == 1
        assert payload["trust_established_at"] == clock.current.isoformat()
        assert payload["trust_expires_at"] == expected_expiry.isoformat()
        after = _device(store, device_id)
        assert after is not None
        assert after.trust_state == "trusted"
        assert after.assurance_level == 1
        assert after.trust_established_at == clock.current
        assert after.trust_expires_at == expected_expiry
        assert after.version == before.version + 1
        audits = [
            record
            for record in store.audit_records
            if record.event == "device-retrust" and record.outcome == "ok"
        ]
        assert audits
        assert audits[-1].device_id == UUID(device_id)
        assert (
            _device_get(
                client,
                key,
                device_id,
                session_id,
                iat=int(clock.current.timestamp()),
            ).status_code
            == 200
        )


def test_device_retrust_rejects_revoked_device_and_revoked_key(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = _register_device_at(client, clock)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        _set_device_expired(store, device_id, clock.current)
        _revoke_device_key_direct(store, device_id)
        iat = int(clock.current.timestamp())
        revoked_key = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            session_id,
            iat=iat,
        )
        assert revoked_key.status_code == 401
        assert revoked_key.json()["code"] == "device_proof_invalid"

    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = _register_device_at(client, clock)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        _set_device_expired(store, device_id, clock.current)
        _revoke_device_direct(store, device_id)
        iat = int(clock.current.timestamp())
        revoked_device = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            session_id,
            iat=iat,
        )
        assert revoked_device.status_code == 401
        assert revoked_device.json()["code"] == "device_revoked"


def _expire_trust_and_login_level_zero(
    client: TestClient,
    clock: FakeClock,
    passkey: Authenticator,
    old_session_id: str,
) -> str:
    clock.advance(seconds=180 * 86400 + 1)
    client.cookies.clear()
    login = post(client, "login-options").json()
    assert (
        post(client, "complete", {"credential": passkey.respond(login)}).status_code
        == 200
    )
    status = client.get("/api/v1/auth/status").json()
    assert status["assurance_level"] == 0
    assert status["session_id"] != old_session_id
    return status["session_id"]


def test_device_retrust_after_natural_trust_expiry_rebinds_level1_session(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(attempt_limit=100, device_trust_seconds=180 * 86400)
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        registered, key = _register_device_at(client, clock)
        device_id = registered["device_id"]
        old_session_id = registered["session_id"]

        clock.advance(seconds=180 * 86400 + 1)
        iat = int(clock.current.timestamp())
        expired = _device_get(client, key, device_id, old_session_id, iat=iat)
        assert expired.status_code == 401
        assert expired.json()["code"] == "device_trust_expired"

        client.cookies.clear()
        login = post(client, "login-options").json()
        assert (
            post(client, "complete", {"credential": passkey.respond(login)}).status_code
            == 200
        )
        reauth = post(client, "reauth-options").json()
        assert (
            post(
                client, "complete", {"credential": passkey.respond(reauth)}
            ).status_code
            == 200
        )
        level_zero = client.get("/api/v1/auth/status").json()
        assert level_zero["assurance_level"] == 0
        level_zero_session_id = level_zero["session_id"]
        assert level_zero_session_id != old_session_id

        iat = int(clock.current.timestamp())
        renewed = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            level_zero_session_id,
            {"device_id": device_id},
            iat=iat,
        )
        assert renewed.status_code == 200, renewed.text
        payload = renewed.json()
        expected_expiry = clock.current + timedelta(days=180)
        assert payload["device_id"] == device_id
        assert payload["trust_state"] == "trusted"
        assert payload["assurance_level"] == 1
        assert payload["trust_established_at"] == clock.current.isoformat()
        assert payload["trust_expires_at"] == expected_expiry.isoformat()
        new_session_id = payload["session_id"]
        assert new_session_id != level_zero_session_id

        device = _device(store, device_id)
        assert device is not None
        assert device.trust_state == "trusted"
        assert device.trust_expires_at == expected_expiry
        assert _session(store, level_zero_session_id).revoked_at is not None
        new_session = _session(store, new_session_id)
        assert new_session.binding_level == 1
        assert new_session.device_id == UUID(device_id)
        assert new_session.last_verified_at is not None
        assert any(
            record.event == "device-retrust"
            and record.outcome == "ok"
            and record.device_id == UUID(device_id)
            for record in store.audit_records
        )

        status = client.get("/api/v1/auth/status").json()
        assert status["assurance_level"] == 1
        assert status["device_id"] == device_id
        assert status["device_trusted"] is True
        assert status["session_id"] == new_session_id
        assert (
            _device_get(
                client,
                key,
                device_id,
                new_session_id,
                iat=int(clock.current.timestamp()),
            ).status_code
            == 200
        )


def test_device_retrust_after_clock_expiry_requires_uv_and_valid_proof(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(attempt_limit=100, device_trust_seconds=180 * 86400)
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        registered, key = _register_device_at(client, clock)
        device_id = registered["device_id"]
        level_zero_session_id = _expire_trust_and_login_level_zero(
            client, clock, passkey, registered["session_id"]
        )

        clock.advance(seconds=301)
        iat = int(clock.current.timestamp())
        stale = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            level_zero_session_id,
            {"device_id": device_id},
            iat=iat,
        )
        assert stale.status_code == 401
        assert stale.json()["code"] == "step_up_required"

        reauth = post(client, "reauth-options").json()
        assert (
            post(
                client, "complete", {"credential": passkey.respond(reauth)}
            ).status_code
            == 200
        )
        iat = int(clock.current.timestamp())
        missing = _action_with_proof(
            client,
            "device-retrust",
            None,
            device_id,
            level_zero_session_id,
            {"device_id": device_id},
            iat=iat,
            include_proof=False,
        )
        assert missing.status_code == 401
        assert missing.json()["code"] == "device_proof_required"

        bad_proof = key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/device-retrust",
            did=device_id,
            sid=level_zero_session_id,
            aud="https://evil.test",
            iat=iat,
        )
        rejected = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            level_zero_session_id,
            {"device_id": device_id},
            iat=iat,
            proof_override=bad_proof,
        )
        assert rejected.status_code == 401
        assert rejected.json()["code"] == "device_proof_invalid"

        wrong_sid = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            "00000000-0000-0000-0000-000000000000",
            {"device_id": device_id},
            iat=iat,
        )
        assert wrong_sid.status_code == 401
        assert wrong_sid.json()["code"] == "device_proof_invalid"
        assert _session(store, level_zero_session_id).revoked_at is None
        assert _device(store, device_id).trust_state == "trusted"
        assert _device(store, device_id).trust_expires_at <= clock.current


def test_device_retrust_after_clock_expiry_rejects_revoked_device(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(attempt_limit=100, device_trust_seconds=180 * 86400)
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        registered, key = _register_device_at(client, clock)
        device_id = registered["device_id"]
        level_zero_session_id = _expire_trust_and_login_level_zero(
            client, clock, passkey, registered["session_id"]
        )
        _revoke_device_direct(store, device_id)
        iat = int(clock.current.timestamp())
        revoked = _action_with_proof(
            client,
            "device-retrust",
            key,
            device_id,
            level_zero_session_id,
            {"device_id": device_id},
            iat=iat,
        )
        assert revoked.status_code == 401
        assert revoked.json()["code"] == "device_revoked"


def test_device_register_rejects_control_characters_in_name(clock: FakeClock) -> None:
    app, _, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        for bad_name in ("bad\x00name", "bad\nname"):
            key = DeviceKey()
            options = post(client, "device-register-options").json()
            response = post(
                client,
                "device-register",
                _register_body(key, options, name=bad_name),
            )
            assert response.status_code == 422
            assert response.json()["code"] == "invalid_request"


def test_device_key_rotate_retires_old_key_with_grace_and_prevents_re_rotation(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(attempt_limit=100, token_grace_seconds=60)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key_a = _register_device_at(client, clock)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        iat = int(clock.current.timestamp())

        options = _action_with_proof(
            client,
            "device-key-rotate-options",
            key_a,
            device_id,
            session_id,
            iat=iat,
        )
        assert options.status_code == 200, options.text
        payload = options.json()
        challenge = payload["challenge"]
        assert payload["device_id"] == device_id
        assert payload["session_id"] == session_id
        assert payload["expires_in"] == 120
        record = next(
            item
            for item in store.list_raw_challenges()
            if item.challenge_hash == hash_challenge(challenge)
        )
        assert record.purpose == "device_key_rotate"
        assert record.binding_type == "device"
        assert record.binding_id == device_id
        assert record.session_id == UUID(session_id)
        assert record.device_id == UUID(device_id)
        assert record.action_hash == digest("device-key-rotate")
        assert record.expires_at - record.created_at == timedelta(seconds=120)

        key_b = DeviceKey()
        rotate_body = {
            "challenge": challenge,
            "old_proof": key_a.proof(
                htm="POST",
                htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                did=device_id,
                sid=session_id,
                challenge=challenge,
                iat=iat,
            ),
            "new_key_id": key_b.key_id,
            "new_public_key_jwk": key_b.jwk,
            "protection": "software_non_extractable",
            "new_proof": key_b.proof(
                htm="POST",
                htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                did=device_id,
                sid=session_id,
                challenge=challenge,
                iat=iat,
            ),
        }
        rotated = _action_with_proof(
            client,
            "device-key-rotate",
            key_a,
            device_id,
            session_id,
            rotate_body,
            iat=iat,
        )
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["key_id"] == key_b.key_id
        keys = _device_keys(store, device_id)
        old_record = next(item for item in keys if item.key_id == key_a.key_id)
        new_record = next(item for item in keys if item.key_id == key_b.key_id)
        assert old_record.retired_at == clock.current
        assert old_record.expires_at == clock.current + timedelta(seconds=60)
        assert new_record.retired_at is None
        assert new_record.rotated_from_key_id == old_record.id
        audits = [
            item
            for item in store.audit_records
            if item.event == "device-key-rotate" and item.outcome == "ok"
        ]
        assert audits
        assert audits[-1].device_id == UUID(device_id)
        assert audits[-1].key_id == key_b.key_id

        old_works = _device_get(client, key_a, device_id, session_id, iat=iat)
        assert old_works.status_code == 200, old_works.text

        second_options = _action_with_proof(
            client,
            "device-key-rotate-options",
            key_a,
            device_id,
            session_id,
            iat=iat,
        )
        assert second_options.status_code == 200
        second_challenge = second_options.json()["challenge"]
        key_c = DeviceKey()
        re_rotate_body = {
            "challenge": second_challenge,
            "old_proof": key_a.proof(
                htm="POST",
                htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                did=device_id,
                sid=session_id,
                challenge=second_challenge,
                iat=iat,
            ),
            "new_key_id": key_c.key_id,
            "new_public_key_jwk": key_c.jwk,
            "protection": "software_non_extractable",
            "new_proof": key_c.proof(
                htm="POST",
                htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                did=device_id,
                sid=session_id,
                challenge=second_challenge,
                iat=iat,
            ),
        }
        re_rotate = _action_with_proof(
            client,
            "device-key-rotate",
            key_a,
            device_id,
            session_id,
            re_rotate_body,
            iat=iat,
        )
        assert re_rotate.status_code == 401
        assert re_rotate.json()["code"] == "device_proof_invalid"
        assert not any(
            item.key_id == key_c.key_id for item in _device_keys(store, device_id)
        )

        clock.advance(seconds=61)
        after_grace = int(clock.current.timestamp())
        old_expired = _device_get(client, key_a, device_id, session_id, iat=after_grace)
        assert old_expired.status_code == 401
        assert old_expired.json()["code"] == "device_proof_invalid"
        new_works = _device_get(client, key_b, device_id, session_id, iat=after_grace)
        assert new_works.status_code == 200, new_works.text


def test_device_key_rotate_rejects_invalid_proofs_and_payloads(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key_a = _register_device_at(client, clock)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        iat = int(clock.current.timestamp())
        options = _action_with_proof(
            client,
            "device-key-rotate-options",
            key_a,
            device_id,
            session_id,
            iat=iat,
        )
        assert options.status_code == 200
        challenge = options.json()["challenge"]
        key_b = DeviceKey()

        def rotate_body(**overrides: object) -> dict:
            body: dict[str, object] = {
                "challenge": challenge,
                "old_proof": key_a.proof(
                    htm="POST",
                    htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                    did=device_id,
                    sid=session_id,
                    challenge=challenge,
                    iat=iat,
                ),
                "new_key_id": key_b.key_id,
                "new_public_key_jwk": key_b.jwk,
                "protection": "software_non_extractable",
                "new_proof": key_b.proof(
                    htm="POST",
                    htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                    did=device_id,
                    sid=session_id,
                    challenge=challenge,
                    iat=iat,
                ),
            }
            body.update(overrides)
            return body

        missing_old = _action_with_proof(
            client,
            "device-key-rotate",
            key_a,
            device_id,
            session_id,
            rotate_body(old_proof=""),
            iat=iat,
        )
        assert missing_old.status_code == 401
        assert missing_old.json()["code"] == "device_proof_required"
        missing_new = _action_with_proof(
            client,
            "device-key-rotate",
            key_a,
            device_id,
            session_id,
            rotate_body(new_proof=""),
            iat=iat,
        )
        assert missing_new.status_code == 401
        assert missing_new.json()["code"] == "device_proof_required"
        private_jwk = _action_with_proof(
            client,
            "device-key-rotate",
            key_a,
            device_id,
            session_id,
            rotate_body(new_public_key_jwk={**key_b.jwk, "d": "private"}),
            iat=iat,
        )
        assert private_jwk.status_code == 422
        assert private_jwk.json()["code"] == "invalid_request"
        duplicate = _action_with_proof(
            client,
            "device-key-rotate",
            key_a,
            device_id,
            session_id,
            rotate_body(new_key_id=key_a.key_id),
            iat=iat,
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "conflict"

        wrong_old = DeviceKey()
        bad_old = _action_with_proof(
            client,
            "device-key-rotate",
            key_a,
            device_id,
            session_id,
            rotate_body(
                old_proof=wrong_old.proof(
                    htm="POST",
                    htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                    did=device_id,
                    sid=session_id,
                    challenge=challenge,
                    iat=iat,
                )
            ),
            iat=iat,
        )
        assert bad_old.status_code == 401
        assert bad_old.json()["code"] == "device_proof_invalid"

        second_options = _action_with_proof(
            client,
            "device-key-rotate-options",
            key_a,
            device_id,
            session_id,
            iat=iat,
        )
        second_challenge = second_options.json()["challenge"]
        wrong_new = DeviceKey()
        bad_new = _action_with_proof(
            client,
            "device-key-rotate",
            key_a,
            device_id,
            session_id,
            {
                "challenge": second_challenge,
                "old_proof": key_a.proof(
                    htm="POST",
                    htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                    did=device_id,
                    sid=session_id,
                    challenge=second_challenge,
                    iat=iat,
                ),
                "new_key_id": key_b.key_id,
                "new_public_key_jwk": key_b.jwk,
                "protection": "software_non_extractable",
                "new_proof": wrong_new.proof(
                    htm="POST",
                    htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                    did=device_id,
                    sid=session_id,
                    challenge=second_challenge,
                    iat=iat,
                ),
            },
            iat=iat,
        )
        assert bad_new.status_code == 401
        assert bad_new.json()["code"] == "device_proof_invalid"
        keys = _device_keys(store, device_id)
        assert [item.key_id for item in keys] == [key_a.key_id]
        assert keys[0].retired_at is None

    app, _, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        level_zero = post(client, "device-key-rotate-options")
        assert level_zero.status_code == 401
        assert level_zero.json()["code"] == "device_proof_invalid"


def test_key_loss_invalidates_requests_and_allows_passkey_uv_reregistration() -> None:
    app, store, token = fixture(attempt_limit=100)
    passkey = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, passkey).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]

        missing = client.get("/api/v1/settings/expression")
        assert missing.status_code == 401
        assert missing.json()["code"] == "device_proof_required"
        lost_key = DeviceKey()
        invalid = _device_get(client, lost_key, device_id, session_id)
        assert invalid.status_code == 401
        assert invalid.json()["code"] == "device_proof_invalid"

        client.cookies.clear()
        login = post(client, "login-options").json()
        assert (
            post(client, "complete", {"credential": passkey.respond(login)}).status_code
            == 200
        )
        reauth = post(client, "reauth-options").json()
        assert (
            post(
                client, "complete", {"credential": passkey.respond(reauth)}
            ).status_code
            == 200
        )
        new_key = DeviceKey()
        new_registered, _ = register_device(client, new_key)
        new_device_id = new_registered["device_id"]
        new_session_id = new_registered["session_id"]
        assert new_device_id != device_id
        assert new_registered["assurance_level"] == 1
        assert (
            _device_get(client, new_key, new_device_id, new_session_id).status_code
            == 200
        )
        old_device = _device(store, device_id)
        assert old_device is not None
        assert old_device.revoked_at is None
        assert key.key_id != new_key.key_id


# ---------------------------------------------------------------------------
# Real PostgreSQL persistence and concurrency
# ---------------------------------------------------------------------------


def test_postgres_device_revocation_and_key_rotation_concurrency_persist(
    postgres_dsn: str,
) -> None:
    asyncio.run(_postgres_device_lifecycle(postgres_dsn))


async def _postgres_device_lifecycle(dsn: str) -> None:
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=6, pool_timeout=5.0, command_timeout=5.0)
    sessions = create_sessionmaker(engine)
    reader_engine = None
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
        token = "synthetic-postgres-device-lifecycle-token-1234567890"
        await service.bootstrap(token, time.time() + 600)
        passkey = Authenticator()
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url=ORIGIN) as client:

            async def post_auth(
                action: str,
                body: dict | None = None,
                *,
                headers: dict[str, str] | None = None,
            ):
                merged = {
                    "Origin": ORIGIN,
                    "X-CSRF-Token": client.cookies.get("__Host-pda-csrf") or "",
                }
                if headers:
                    merged.update(headers)
                return await client.post(
                    f"/api/v1/auth/{action}", json=body or {}, headers=merged
                )

            options = await post_auth("setup-options", {"token": token})
            assert options.status_code == 200
            complete = await post_auth(
                "complete",
                {"credential": passkey.respond(options.json(), register=True)},
            )
            assert complete.status_code == 200

            key_a = DeviceKey()
            register_options = await post_auth("device-register-options")
            assert register_options.status_code == 200
            registered = await post_auth(
                "device-register",
                _register_body(key_a, register_options.json()),
            )
            assert registered.status_code == 200, registered.text
            registration = registered.json()
            device_id = registration["device_id"]
            session_id = registration["session_id"]

            async def rotation_options():
                return await post_auth(
                    "device-key-rotate-options",
                    headers={
                        "X-PDA-Device-Proof": key_a.proof(
                            htm="POST",
                            htu=f"{ORIGIN}/api/v1/auth/device-key-rotate-options",
                            did=device_id,
                            sid=session_id,
                        )
                    },
                )

            first_options, second_options = await asyncio.gather(
                rotation_options(), rotation_options()
            )
            assert first_options.status_code == 200
            assert second_options.status_code == 200
            key_b1, key_b2 = DeviceKey(), DeviceKey()

            async def rotate(challenge: str, new_key: DeviceKey):
                return await post_auth(
                    "device-key-rotate",
                    {
                        "challenge": challenge,
                        "old_proof": key_a.proof(
                            htm="POST",
                            htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                            did=device_id,
                            sid=session_id,
                            challenge=challenge,
                        ),
                        "new_key_id": new_key.key_id,
                        "new_public_key_jwk": new_key.jwk,
                        "protection": "software_non_extractable",
                        "new_proof": new_key.proof(
                            htm="POST",
                            htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                            did=device_id,
                            sid=session_id,
                            challenge=challenge,
                        ),
                    },
                    headers={
                        "X-PDA-Device-Proof": key_a.proof(
                            htm="POST",
                            htu=f"{ORIGIN}/api/v1/auth/device-key-rotate",
                            did=device_id,
                            sid=session_id,
                        )
                    },
                )

            first_rotate, second_rotate = await asyncio.gather(
                rotate(first_options.json()["challenge"], key_b1),
                rotate(second_options.json()["challenge"], key_b2),
            )
            rotate_statuses = sorted(
                [first_rotate.status_code, second_rotate.status_code]
            )
            assert rotate_statuses[0] == 200
            assert rotate_statuses[1] in (401, 409)
            winner = first_rotate if first_rotate.status_code == 200 else second_rotate
            winner_key_id = winner.json()["key_id"]
            winner_key = key_b1 if winner_key_id == key_b1.key_id else key_b2

            reader_engine = create_engine(
                dsn, pool_size=2, pool_timeout=5.0, command_timeout=5.0
            )
            reader_store = PostgresNormalizedAuthStore(
                create_sessionmaker(reader_engine)
            )
            async with reader_store.transaction() as tx:
                persisted_keys = await tx.devices.list_device_keys(UUID(device_id))
                persisted_device = await tx.devices.get_device(UUID(device_id))
            assert persisted_device is not None
            assert persisted_device.trust_state == "trusted"
            old_key = next(
                item for item in persisted_keys if item.key_id == key_a.key_id
            )
            active_keys = [
                item
                for item in persisted_keys
                if item.key_id in (key_b1.key_id, key_b2.key_id)
            ]
            assert old_key.retired_at is not None
            assert old_key.expires_at is not None
            assert len(active_keys) == 1
            assert active_keys[0].key_id == winner_key_id
            assert active_keys[0].retired_at is None
            assert active_keys[0].revoked_at is None
            assert active_keys[0].rotated_from_key_id == old_key.id

            async def revoke():
                return await post_auth(
                    "revoke-device",
                    {"id": device_id},
                    headers={
                        "X-PDA-Device-Proof": winner_key.proof(
                            htm="POST",
                            htu=f"{ORIGIN}/api/v1/auth/revoke-device",
                            did=device_id,
                            sid=session_id,
                        )
                    },
                )

            first_revoke, second_revoke = await asyncio.gather(revoke(), revoke())
            revoke_statuses = sorted(
                [first_revoke.status_code, second_revoke.status_code]
            )
            assert revoke_statuses[0] == 200
            assert revoke_statuses[1] in (401, 404)

            async with reader_store.transaction() as tx:
                final_device = await tx.devices.get_device(UUID(device_id))
                final_keys = await tx.devices.list_device_keys(UUID(device_id))
                revocations = await tx.devices.list_revocations(limit=200)
            async with reader_engine.connect() as connection:
                session_rows = (
                    (
                        await connection.execute(
                            select(auth_session).where(
                                auth_session.c.device_id == UUID(device_id)
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
            assert final_device is not None
            assert final_device.revoked_at is not None
            assert final_device.trust_state == "revoked"
            assert final_keys
            assert all(item.revoked_at is not None for item in final_keys)
            assert session_rows
            assert all(row["revoked_at"] is not None for row in session_rows)
            entity_types = {item.entity_type for item in revocations}
            assert {"device", "device_key", "auth_session"} <= entity_types

            reissue = await post_auth(
                "device-proof-options",
                {"device_id": device_id, "session_id": session_id},
            )
            assert reissue.status_code == 401
    finally:
        if reader_engine is not None:
            await reader_engine.dispose()
        await engine.dispose()
