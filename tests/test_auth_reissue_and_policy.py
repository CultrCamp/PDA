"""Assurance-level timing policy (#479) and silent Device Proof reissue (#476)."""

from __future__ import annotations

import asyncio
import secrets
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from pda_api import auth as auth_module
from pda_api.auth import AuthSettings, digest, utc_now
from pda_persistence.auth_proof import hash_challenge
from test_auth import ORIGIN, Authenticator, fixture, post, setup
from test_auth_device_binding import (
    DeviceKey,
    _expire_device_trust,
    _register_body,
    _revoke_device,
    _revoke_device_key,
    register_device,
)

COMPLETE_PATH = "/api/v1/auth/device-proof-complete"
SLASH_COMPLETE_PATH = "/api/v1/auth/device-proof/complete"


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


def _session(store, session_id: str):
    return next(
        item for item in store.list_raw_sessions() if item.id == UUID(session_id)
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


def _proof(
    key: DeviceKey,
    *,
    device_id: str,
    session_id: str,
    htu: str,
    challenge: str | None = None,
    htm: str = "POST",
    aud: str = ORIGIN,
    iat: int | None = None,
    jti: str | None = None,
) -> str:
    return key.proof(
        htm=htm,
        htu=htu,
        did=device_id,
        sid=session_id,
        challenge=challenge,
        aud=aud,
        iat=int(time.time()) if iat is None else iat,
        jti=jti,
    )


def _complete(
    client: TestClient,
    *,
    key: DeviceKey,
    device_id: str,
    session_id: str,
    challenge: str,
    path: str = COMPLETE_PATH,
    proof: str | None = None,
    iat: int | None = None,
    jti: str | None = None,
    aud: str = ORIGIN,
    htm: str = "POST",
    htu: str | None = None,
):
    proof_value = proof or _proof(
        key,
        device_id=device_id,
        session_id=session_id,
        htu=htu or f"{ORIGIN}{path}",
        challenge=challenge,
        aud=aud,
        htm=htm,
        iat=iat,
        jti=jti,
    )
    csrf = client.cookies.get("__Host-pda-csrf") or ""
    return client.post(
        path,
        json={
            "device_id": device_id,
            "session_id": session_id,
            "challenge": challenge,
            "proof": proof_value,
        },
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
    )


def _device_post(
    client: TestClient,
    key: DeviceKey,
    device_id: str,
    session_id: str,
    action: str,
    body: dict | None = None,
):
    csrf = client.cookies.get("__Host-pda-csrf") or ""
    path = f"/api/v1/auth/{action}"
    return client.post(
        path,
        json=body or {},
        headers={
            "Origin": ORIGIN,
            "X-CSRF-Token": csrf,
            "X-PDA-Device-Proof": key.proof(
                htm="POST",
                htu=f"{ORIGIN}{path}",
                did=device_id,
                sid=session_id,
            ),
        },
    )


def _device_get(
    client: TestClient,
    key: DeviceKey,
    device_id: str,
    session_id: str,
    *,
    iat: int | None = None,
):
    path = "/api/v1/settings/expression"
    proof = key.proof(
        htm="GET",
        htu=f"{ORIGIN}{path}",
        did=device_id,
        sid=session_id,
        iat=int(time.time()) if iat is None else iat,
    )
    return client.get(path, headers={"X-PDA-Device-Proof": proof})


# ---------------------------------------------------------------------------
# #479 — Assurance-level timing policy
# ---------------------------------------------------------------------------


def test_auth_timing_defaults_and_validation() -> None:
    settings = AuthSettings(origin=ORIGIN)
    assert settings.idle_seconds == 1800
    assert settings.absolute_seconds == 86400
    assert settings.level1_idle_seconds == 7 * 86400
    assert settings.level1_absolute_seconds == 30 * 86400
    assert settings.session_rotation_seconds == 24 * 3600
    assert settings.token_grace_seconds == 60
    assert settings.proof_iat_window_seconds == 60
    assert settings.connection_reproof_seconds == 300
    assert settings.connection_ticket_seconds == 30
    assert settings.challenge_seconds == 120
    assert settings.device_trust_seconds == 180 * 86400
    assert settings.reauth_seconds == 300
    invalid: list[dict[str, object]] = [
        {"idle_seconds": 86401, "absolute_seconds": 86400},
        {
            "level1_idle_seconds": 30 * 86400 + 1,
            "level1_absolute_seconds": 30 * 86400,
        },
        {"token_grace_seconds": 86400, "session_rotation_seconds": 86400},
        {"token_grace_seconds": 86401, "session_rotation_seconds": 86400},
        {"proof_iat_window_seconds": 120, "challenge_seconds": 120},
        {"proof_iat_window_seconds": 121, "challenge_seconds": 120},
        {"idle_seconds": 0},
        {"absolute_seconds": 0},
        {"level1_idle_seconds": 0},
        {"level1_absolute_seconds": 0},
        {"session_rotation_seconds": 0},
        {"token_grace_seconds": 0},
        {"proof_iat_window_seconds": 0},
        {"connection_reproof_seconds": 0},
        {"connection_ticket_seconds": 0},
        {"challenge_seconds": 0},
        {"device_trust_seconds": 0},
        {"reauth_seconds": 0},
    ]
    for overrides in invalid:
        with pytest.raises(ValueError):
            AuthSettings.model_validate({"origin": ORIGIN, **overrides})


def test_level_zero_session_keeps_30m_idle_and_24h_absolute(clock: FakeClock) -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        session = store.list_raw_sessions()[0]
        assert session.binding_level == 0
        assert session.absolute_expires_at == clock.current + timedelta(hours=24)
        clock.advance(minutes=29)
        assert client.get("/api/v1/auth/status").json()["authenticated"] is True
        clock.advance(minutes=2)
        assert client.get("/api/v1/auth/status").json()["authenticated"] is False
        idle_expired = post(client, "sessions")
        assert idle_expired.status_code == 401
        assert idle_expired.json()["code"] == "session_idle_expired"
        asyncio.run(store.update_sessions(last_activity_at=clock.current))
        clock.advance(hours=24)
        absolute_expired = post(client, "sessions")
        assert absolute_expired.status_code == 401
        assert absolute_expired.json()["code"] == "session_expired"


def test_level_one_session_gets_7d_idle_and_30d_absolute(clock: FakeClock) -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = _register_device_at(client, clock)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        session = _session(store, session_id)
        assert session.binding_level == 1
        assert session.absolute_expires_at == clock.current + timedelta(days=30)
        clock.advance(days=6, hours=23, minutes=59)
        assert client.get("/api/v1/auth/status").json()["authenticated"] is True
        assert (
            _device_get(
                client, key, device_id, session_id, iat=int(clock.current.timestamp())
            ).status_code
            == 200
        )
        clock.current = session.absolute_expires_at - timedelta(seconds=1)
        asyncio.run(store.update_sessions(last_activity_at=clock.current))
        assert client.get("/api/v1/auth/status").json()["authenticated"] is True
        clock.current = session.absolute_expires_at + timedelta(seconds=1)
        expired = post(client, "sessions")
        assert expired.status_code == 401
        assert expired.json()["code"] == "session_expired"


def test_level_one_idle_expiry_after_7d_without_activity(clock: FakeClock) -> None:
    app, _store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _register_device_at(client, clock)
        clock.advance(days=6, hours=23, minutes=59)
        assert client.get("/api/v1/auth/status").json()["authenticated"] is True
        clock.advance(minutes=2)
        assert client.get("/api/v1/auth/status").json()["authenticated"] is False
        idle_expired = post(client, "sessions")
        assert idle_expired.status_code == 401
        assert idle_expired.json()["code"] == "session_idle_expired"


def test_level_one_absolute_is_capped_by_device_trust(clock: FakeClock) -> None:
    app, store, token = fixture(
        attempt_limit=100,
        device_trust_seconds=3600,
        level1_absolute_seconds=30 * 86400,
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, _ = _register_device_at(client, clock)
        session = _session(store, registered["session_id"])
        assert session.absolute_expires_at == clock.current + timedelta(seconds=3600)


def test_timing_config_changes_apply_without_mutating_stored_rows(
    clock: FakeClock,
) -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = _register_device_at(client, clock)
        device_id = registered["device_id"]
        old_session_id = registered["session_id"]
        old_absolute = _session(store, old_session_id).absolute_expires_at
        assert old_absolute == clock.current + timedelta(days=30)

        app.state.auth.settings = AuthSettings(
            origin=ORIGIN,
            attempt_limit=100,
            level1_idle_seconds=60,
            level1_absolute_seconds=120,
        )
        assert _session(store, old_session_id).absolute_expires_at == old_absolute
        clock.advance(seconds=61)
        idle_expired = post(client, "sessions")
        assert idle_expired.status_code == 401
        assert idle_expired.json()["code"] == "session_idle_expired"

        app.state.auth.settings = AuthSettings(
            origin=ORIGIN,
            attempt_limit=100,
            level1_idle_seconds=120,
            level1_absolute_seconds=120,
        )
        asyncio.run(store.update_sessions(last_activity_at=clock.current))
        clock.advance(seconds=61)
        # The shorter absolute setting applies at the next evaluation, while the
        # already stored absolute_expires_at is left untouched.
        assert client.get("/api/v1/auth/status").json()["authenticated"] is False
        absolute_expired = post(client, "sessions")
        assert absolute_expired.status_code == 401
        assert absolute_expired.json()["code"] == "session_expired"
        assert _session(store, old_session_id).absolute_expires_at == old_absolute

        options_response = post(client, "device-proof-options")
        assert options_response.status_code == 200, options_response.text
        options = options_response.json()
        complete = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=old_session_id,
            challenge=options["challenge"],
            iat=int(clock.current.timestamp()),
        )
        assert complete.status_code == 200, complete.text
        new_session_id = complete.json()["session_id"]
        new_session = _session(store, new_session_id)
        assert new_session.absolute_expires_at == clock.current + timedelta(seconds=120)
        assert _session(store, old_session_id).absolute_expires_at == old_absolute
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


# ---------------------------------------------------------------------------
# #476 — Silent expired-session reissue via Device Proof
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("expiry", ["idle", "absolute"])
def test_expired_level_one_session_is_silently_reissued(expiry: str) -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        old_session_id = registered["session_id"]
        old_session = _session(store, old_session_id)
        if expiry == "idle":
            asyncio.run(
                store.update_sessions(
                    last_activity_at=datetime.now(UTC) - timedelta(days=8)
                )
            )
            expected_code = "session_idle_expired"
        else:
            asyncio.run(
                store.update_sessions(
                    absolute_expires_at=datetime.now(UTC) - timedelta(seconds=1)
                )
            )
            expected_code = "session_expired"
        expired = post(client, "sessions")
        assert expired.status_code == 401
        assert expired.json()["code"] == expected_code

        options_response = post(client, "device-proof-options")
        assert options_response.status_code == 200, options_response.text
        options = options_response.json()
        assert options["device_id"] == device_id
        assert options["session_id"] == old_session_id
        assert options["expires_in"] == 120
        challenge_record = next(
            record
            for record in store.list_raw_challenges()
            if record.challenge_hash == hash_challenge(options["challenge"])
        )
        assert challenge_record.purpose == "device_proof"
        assert challenge_record.binding_type == "device"
        assert challenge_record.binding_id == device_id
        assert challenge_record.session_id == UUID(old_session_id)
        assert challenge_record.device_id == UUID(device_id)
        assert challenge_record.action_hash == digest("device-proof-complete")
        assert challenge_record.expires_at > utc_now()

        complete = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=old_session_id,
            challenge=options["challenge"],
        )
        assert complete.status_code == 200, complete.text
        payload = complete.json()
        assert payload["ok"] is True
        assert payload["device_id"] == device_id
        assert payload["assurance_level"] == 1
        assert payload["device_trusted"] is True
        new_session_id = payload["session_id"]
        assert new_session_id != old_session_id

        # New session requires Device Proof and still requires UV for step-up.
        without_proof = client.get("/api/v1/settings/expression")
        assert without_proof.status_code == 401
        assert without_proof.json()["code"] == "device_proof_required"
        assert _device_get(client, key, device_id, new_session_id).status_code == 200
        status = client.get("/api/v1/auth/status").json()
        assert status["authenticated"] is True
        assert status["assurance_level"] == 1
        assert status["step_up_required"] is True
        assert status["session_id"] == new_session_id
        assert status["device_id"] == device_id

        new_session = _session(store, new_session_id)
        assert new_session.auth_method == "device_renewal"
        assert new_session.binding_level == 1
        assert new_session.device_id == UUID(device_id)
        assert new_session.initial_credential_id == old_session.initial_credential_id
        assert new_session.last_verified_at is None
        assert new_session.absolute_expires_at > utc_now() + timedelta(
            days=30
        ) - timedelta(minutes=1)
        assert _session(store, old_session_id).revoked_at is not None

        audits = [
            record
            for record in store.audit_records
            if record.event == "device-proof-complete" and record.outcome == "ok"
        ]
        assert len(audits) == 1
        assert audits[0].device_id == UUID(device_id)
        assert audits[0].key_id == key.key_id
        assert audits[0].assurance_level == 1


def test_reissue_without_cookie_after_client_restart() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        asyncio.run(
            store.update_sessions(
                last_activity_at=datetime.now(UTC) - timedelta(days=8)
            )
        )
        client.cookies.clear()
        missing = post(client, "device-proof-options")
        assert missing.status_code == 401
        assert missing.json()["code"] == "session_missing"
        options_response = post(
            client,
            "device-proof-options",
            {"device_id": device_id, "session_id": session_id},
        )
        assert options_response.status_code == 200, options_response.text
        options = options_response.json()
        complete = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
            path=SLASH_COMPLETE_PATH,
        )
        assert complete.status_code == 200, complete.text
        new_session_id = complete.json()["session_id"]
        assert client.cookies.get("__Host-pda-session")
        assert _device_get(client, key, device_id, new_session_id).status_code == 200


def test_reissue_rejects_revoked_session() -> None:
    app, _store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        options = post(client, "device-proof-options").json()
        assert (
            _device_post(client, key, device_id, session_id, "logout").status_code
            == 200
        )
        rejected_options = post(
            client,
            "device-proof-options",
            {"device_id": device_id, "session_id": session_id},
        )
        assert rejected_options.status_code == 401
        assert rejected_options.json()["code"] == "session_revoked"
        complete = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
        )
        assert complete.status_code == 401
        assert complete.json()["code"] == "session_revoked"


@pytest.mark.parametrize("failure", ["revoked", "trust_expired"])
def test_reissue_rejects_untrusted_device(failure: str) -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        options = post(client, "device-proof-options").json()
        if failure == "revoked":
            _revoke_device(store, device_id)
            expected = "device_revoked"
        else:
            _expire_device_trust(store, device_id)
            expected = "device_trust_expired"
        rejected_options = post(
            client,
            "device-proof-options",
            {"device_id": device_id, "session_id": session_id},
        )
        assert rejected_options.status_code == 401
        assert rejected_options.json()["code"] == expected
        complete = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
        )
        assert complete.status_code == 401
        assert complete.json()["code"] == expected


def test_reissue_rejects_revoked_and_unknown_device_key() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        options = post(client, "device-proof-options").json()
        _revoke_device_key(store, device_id)
        rejected_options = post(
            client,
            "device-proof-options",
            {"device_id": device_id, "session_id": session_id},
        )
        assert rejected_options.status_code == 401
        assert rejected_options.json()["code"] == "device_proof_invalid"
        complete = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
        )
        assert complete.status_code == 401
        assert complete.json()["code"] == "device_proof_invalid"

    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, _ = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        options = post(client, "device-proof-options").json()
        unknown_key = DeviceKey()
        complete = _complete(
            client,
            key=unknown_key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
        )
        assert complete.status_code == 401
        assert complete.json()["code"] == "device_proof_invalid"


def test_reissue_rejects_level_zero_session() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        session = store.list_raw_sessions()[0]
        assert session.binding_level == 0
        rejected = post(client, "device-proof-options")
        assert rejected.status_code == 401
        assert rejected.json()["code"] == "device_proof_invalid"
        client.cookies.clear()
        rejected_body = post(
            client,
            "device-proof-options",
            {"device_id": str(uuid4()), "session_id": str(session.id)},
        )
        assert rejected_body.status_code == 401
        assert rejected_body.json()["code"] == "device_proof_invalid"


def test_reissue_rejects_reused_and_expired_challenge() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        options = post(client, "device-proof-options").json()
        first = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
        )
        assert first.status_code == 200, first.text
        new_session_id = first.json()["session_id"]
        reuse = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
        )
        assert reuse.status_code == 401
        assert reuse.json()["code"] == "challenge_invalid"

        options_response = post(
            client,
            "device-proof-options",
            {"device_id": device_id, "session_id": new_session_id},
        )
        assert options_response.status_code == 200, options_response.text
        asyncio.run(
            store.update_challenges(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        expired = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=new_session_id,
            challenge=options_response.json()["challenge"],
        )
        assert expired.status_code == 401
        assert expired.json()["code"] == "challenge_invalid"


def test_reissue_rejects_wrong_request_binding() -> None:
    app, _store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        for aud, htm, htu in (
            ("https://evil.test", "POST", None),
            (ORIGIN, "GET", None),
            (ORIGIN, "POST", f"{ORIGIN}{COMPLETE_PATH}?x=1"),
        ):
            options = post(client, "device-proof-options").json()
            complete = _complete(
                client,
                key=key,
                device_id=device_id,
                session_id=session_id,
                challenge=options["challenge"],
                aud=aud,
                htm=htm,
                htu=htu,
            )
            assert complete.status_code == 401
            assert complete.json()["code"] == "device_proof_invalid"

        options = post(client, "device-proof-options").json()
        wrong_sid_proof = _proof(
            key,
            device_id=device_id,
            session_id=str(uuid4()),
            htu=f"{ORIGIN}{COMPLETE_PATH}",
            challenge=options["challenge"],
        )
        wrong_sid = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
            proof=wrong_sid_proof,
        )
        assert wrong_sid.status_code == 401
        assert wrong_sid.json()["code"] == "device_proof_invalid"

        options = post(client, "device-proof-options").json()
        wrong_did_proof = _proof(
            key,
            device_id=str(uuid4()),
            session_id=session_id,
            htu=f"{ORIGIN}{COMPLETE_PATH}",
            challenge=options["challenge"],
        )
        wrong_did = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
            proof=wrong_did_proof,
        )
        assert wrong_did.status_code == 401
        assert wrong_did.json()["code"] == "device_proof_invalid"


def test_reissue_rejects_replayed_jti() -> None:
    app, store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key = register_device(client)
        device_id = registered["device_id"]
        session_id = registered["session_id"]
        options = post(client, "device-proof-options").json()
        jti = secrets.token_urlsafe(24)
        proof = _proof(
            key,
            device_id=device_id,
            session_id=session_id,
            htu=f"{ORIGIN}{COMPLETE_PATH}",
            challenge=options["challenge"],
            jti=jti,
        )
        first = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
            proof=proof,
        )
        assert first.status_code == 200, first.text
        replay = _complete(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            challenge=options["challenge"],
            proof=proof,
        )
        assert replay.status_code == 401
        assert replay.json()["code"] == "device_proof_invalid"
        assert any(
            record.event == "device_proof"
            and record.outcome == "denied"
            and record.reason == "jti_replayed"
            for record in store.audit_records
        )


def test_device_proof_options_enforces_active_challenge_limit() -> None:
    app, _store, token = fixture(attempt_limit=100)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        register_device(client)
        for _ in range(32):
            response = post(client, "device-proof-options")
            assert response.status_code == 200, response.text
        limited = post(client, "device-proof-options")
        assert limited.status_code == 429
        assert limited.json()["code"] == "rate_limited"
