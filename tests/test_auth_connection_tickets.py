"""Connection tickets, connection binding, revocation propagation and re-proof (#480)."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pda_api.auth import digest, utc_now
from pda_persistence.auth_credentials import NewChallenge
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_providers.mock_speech import MockSTTProvider
from test_auth import ORIGIN, Authenticator, fixture, post, setup
from test_auth_device_binding import DeviceKey, register_device
from test_voice_api import SETUP_TOKEN, _UnconfirmedSlowProvider
from test_voice_api import fixture as voice_fixture
from test_voice_api import frame as voice_frame
from test_voice_api import record as voice_record


class _Events:
    async def events(self, *_args):
        return []


def _events_app(**settings):
    settings.setdefault("attempt_limit", 100)
    app, store, token = fixture(**settings)
    app.state.chat = _Events()
    return app, store, token


def _issue_ticket(
    client: TestClient,
    *,
    purpose: str = "events_ws",
    key: DeviceKey | None = None,
    device_id: str | None = None,
    session_id: str | None = None,
    include_proof: bool = True,
    include_csrf: bool = True,
):
    headers: dict[str, str] = {"Origin": ORIGIN}
    if include_csrf:
        headers["X-CSRF-Token"] = client.cookies.get("__Host-pda-csrf") or ""
    if key is not None and include_proof:
        assert device_id is not None and session_id is not None
        headers["X-PDA-Device-Proof"] = key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/connection-ticket",
            did=device_id,
            sid=session_id,
        )
    return client.post(
        "/api/v1/auth/connection-ticket",
        json={"purpose": purpose},
        headers=headers,
    )


def _post_proof(
    client: TestClient,
    action: str,
    key: DeviceKey,
    *,
    device_id: str,
    session_id: str,
    body: dict | None = None,
):
    headers: dict[str, str] = {
        "Origin": ORIGIN,
        "X-CSRF-Token": client.cookies.get("__Host-pda-csrf") or "",
        "X-PDA-Device-Proof": key.proof(
            htm="POST",
            htu=f"{ORIGIN}/api/v1/auth/{action}",
            did=device_id,
            sid=session_id,
        ),
    }
    return client.post(
        f"/api/v1/auth/{action}",
        json=body or {},
        headers=headers,
    )


def _register(client: TestClient):
    registered, key = register_device(client)
    return registered, key, registered["device_id"], registered["session_id"]


def _expect_disconnect(socket, *, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.receive_json()
        except WebSocketDisconnect:
            return
    pytest.fail("websocket stayed open")


def _expect_disconnect_until(socket, *, timeout: float = 3.0) -> float:
    started = time.monotonic()
    _expect_disconnect(socket, timeout=timeout)
    return time.monotonic() - started


def _insert_challenge(
    store: MemoryNormalizedAuthStore, challenge: NewChallenge
) -> None:
    async def mutate() -> None:
        async with store.transaction() as tx:
            assert await tx.credentials.insert_challenge(challenge)

    asyncio.run(mutate())


def _mark_device_revoked(
    store: MemoryNormalizedAuthStore, device_id: str
) -> None:
    async def mutate() -> None:
        async with store.transaction() as tx:
            assert await tx.devices.mark_device_revoked(
                UUID(device_id), reason="test", now=utc_now()
            )

    asyncio.run(mutate())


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
                    raise AssertionError(f"unexpected SSE status {response.status_code}")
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


def _wait_for_reproof(socket, *, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        message = socket.receive_json()
        if message.get("type") == "auth.reproof":
            return message
    pytest.fail("auth.reproof challenge not received")


def test_connection_ticket_issuance_requires_auth_csrf_device_proof_and_purpose():
    app, store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        anonymous = client.post(
            "/api/v1/auth/connection-ticket",
            json={"purpose": "events_ws"},
            headers={"Origin": ORIGIN},
        )
        assert anonymous.status_code == 401
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        assert (
            _issue_ticket(client, include_csrf=False).status_code == 403
        )
        assert _issue_ticket(client, purpose="unknown").status_code == 422
        level0 = _issue_ticket(client, purpose="events_ws")
        assert level0.status_code == 200
        payload = level0.json()
        assert payload["purpose"] == "events_ws"
        assert payload["expires_in"] == 30
        assert len(payload["ticket"]) >= 43
        challenges = [
            item
            for item in store.list_raw_challenges()
            if item.purpose == "connection_ticket"
        ]
        assert challenges
        challenge = challenges[-1]
        assert challenge.challenge_hash == digest(payload["ticket"])
        assert challenge.binding_type == "connection"
        assert challenge.binding_id == f"{ORIGIN}:events_ws"
        assert challenge.action_hash == digest("events_ws")
        assert challenge.device_id is None

    app, store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, key, device_id, session_id = _register(client)
        assert registered["assurance_level"] == 1
        missing_proof = _issue_ticket(
            client,
            key=key,
            device_id=device_id,
            session_id=session_id,
            include_proof=False,
        )
        assert missing_proof.status_code == 401
        assert missing_proof.json()["code"] == "device_proof_required"
        issued = _issue_ticket(
            client,
            purpose="voice_ws",
            key=key,
            device_id=device_id,
            session_id=session_id,
        )
        assert issued.status_code == 200
        ticket = issued.json()["ticket"]
        challenge = next(
            item
            for item in store.list_raw_challenges()
            if item.challenge_hash == digest(ticket)
        )
        assert challenge.purpose == "connection_ticket"
        assert challenge.session_id == UUID(session_id)
        assert challenge.device_id == UUID(device_id)
        assert challenge.binding_id == f"{ORIGIN}:voice_ws"
        assert challenge.action_hash == digest("voice_ws")
        assert challenge.expires_at - challenge.created_at == timedelta(seconds=30)


def test_connection_ticket_rejects_recovery_session_and_grace_token():
    app, _store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        codes = post(client, "recovery-codes").json()["codes"]
        assert post(client, "recover", {"code": codes[0]}).status_code == 200
        assert _issue_ticket(client).status_code == 401
    # A grace token is valid for authentication only, not ticket issuance.
    app, _store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        old_session = client.cookies.get("__Host-pda-session")
        old_csrf = client.cookies.get("__Host-pda-csrf")
        assert old_session is not None and old_csrf is not None
        assert post(client, "rotate").status_code == 200
        current_session = client.cookies.get("__Host-pda-session")
        current_csrf = client.cookies.get("__Host-pda-csrf")
        assert current_session is not None and current_session != old_session
        assert current_csrf is not None
        client.cookies.clear()
        client.cookies.set("__Host-pda-session", old_session)
        client.cookies.set("__Host-pda-csrf", old_csrf)
        assert _issue_ticket(client).status_code == 401
        client.cookies.clear()
        client.cookies.set("__Host-pda-session", current_session)
        client.cookies.set("__Host-pda-csrf", current_csrf)
        assert _issue_ticket(client).status_code == 200


def test_level1_streams_accept_trusted_device_without_ticket_and_keep_ticket_checks():
    app, store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        # Stream requests from the registered trusted device are accepted
        # without a connection ticket (SSE and WS).
        with client.stream("GET", "/api/v1/events/stream?after=0") as response:
            assert response.status_code == 200
            assert next(response.iter_lines()) == ": keepalive"
        with client.websocket_connect(
            "wss://testserver/api/v1/events/ws",
            headers={"Origin": ORIGIN},
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}

        ticket = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/events/ws?ticket={ticket}",
            headers={"Origin": ORIGIN},
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}
        # Reuse of the consumed ticket is rejected.
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                f"wss://testserver/api/v1/events/ws?ticket={ticket}",
                headers={"Origin": ORIGIN},
            ),
        ):
            pass

        sse_ticket = _issue_ticket(
            client, purpose="events_sse", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.stream(
            "GET", f"/api/v1/events/stream?after=0&ticket={sse_ticket}"
        ) as response:
            assert response.status_code == 200
            line = next(response.iter_lines())
            assert line == ": keepalive"
        # Wrong purpose is rejected and does not consume the other purpose.
        wrong = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        assert (
            client.get(f"/api/v1/events/stream?ticket={wrong}").status_code == 401
        )
        # Expired ticket is rejected.
        expired = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        asyncio.run(
            store.update_challenges(
                expires_at=datetime.now(UTC) - timedelta(seconds=1)
            )
        )
        assert (
            client.get(f"/api/v1/events/stream?ticket={expired}").status_code == 401
        )


def test_ticket_rejects_wrong_origin_revoked_session_and_device():
    app, store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        now = utc_now()
        wrong_origin_ticket = "wrong-origin-ticket-" + "x" * 32
        _insert_challenge(
            store,
            NewChallenge(
                purpose="connection_ticket",
                challenge_hash=digest(wrong_origin_ticket),
                binding_type="connection",
                binding_id="https://evil.test:events_ws",
                created_at=now,
                expires_at=now + timedelta(seconds=30),
                session_id=UUID(session_id),
                device_id=UUID(device_id),
                action_hash=digest("events_ws"),
                state={},
            ),
        )
        assert (
            client.get(
                f"/api/v1/events/stream?ticket={wrong_origin_ticket}"
            ).status_code
            == 401
        )

        revoked_session_ticket = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        asyncio.run(store.update_sessions(revoked_at=utc_now()))
        assert (
            client.get(
                f"/api/v1/events/stream?ticket={revoked_session_ticket}"
            ).status_code
            == 401
        )
        # A revoked session is no longer a trusted-device stream request.
        assert client.get("/api/v1/events/stream?after=0").status_code == 401

    app, store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        revoked_device_ticket = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        _mark_device_revoked(store, device_id)
        assert (
            client.get(
                f"/api/v1/events/stream?ticket={revoked_device_ticket}"
            ).status_code
            == 401
        )
        # A revoked device is not a trusted device: cookie streams are rejected.
        assert client.get("/api/v1/events/stream?after=0").status_code == 401


def test_voice_ws_accepts_trusted_device_without_ticket_and_rejects_bad_tickets(
    tmp_path,
):
    app, _store, _chat = voice_fixture(tmp_path, enforce=True)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, SETUP_TOKEN, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        # A voice stream from the registered trusted device is accepted
        # without a connection ticket.
        with client.websocket_connect(
            "wss://testserver/api/v1/voice/ws",
            headers={"origin": ORIGIN},
        ) as socket:
            socket.send_json(voice_frame("voice.start", str(uuid4()), 0))
            assert socket.receive_json()["type"] == "voice.ready"
        ticket = _issue_ticket(
            client, purpose="voice_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/voice/ws?ticket={ticket}",
            headers={"origin": ORIGIN},
        ) as socket:
            socket.send_json(voice_frame("voice.start", str(uuid4()), 0))
            assert socket.receive_json()["type"] == "voice.ready"
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                f"wss://testserver/api/v1/voice/ws?ticket={ticket}",
                headers={"origin": ORIGIN},
            ),
        ):
            pass
        wrong = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect(
                f"wss://testserver/api/v1/voice/ws?ticket={wrong}",
                headers={"origin": ORIGIN},
            ),
        ):
            pass


def test_revocation_propagates_immediately_to_events_ws():
    app, _store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        ticket = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/events/ws?ticket={ticket}",
            headers={"Origin": ORIGIN},
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}
            started = time.monotonic()
            response = _post_proof(
                client,
                "revoke-all",
                key,
                device_id=device_id,
                session_id=session_id,
            )
            assert response.status_code == 200
            _expect_disconnect(socket, timeout=1.0)
            assert time.monotonic() - started < 1.0


def test_revocation_propagates_immediately_to_sse():
    app, _store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        ticket = _issue_ticket(
            client, purpose="events_sse", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        started = threading.Event()
        ended = threading.Event()
        errors: list[BaseException] = []
        thread = _start_sse(
            client,
            f"/api/v1/events/stream?after=0&ticket={ticket}",
            started=started,
            ended=ended,
            errors=errors,
        )
        assert started.wait(timeout=5)
        revoked_at = time.monotonic()
        response = _post_proof(
            client,
            "revoke-all",
            key,
            device_id=device_id,
            session_id=session_id,
        )
        assert response.status_code == 200
        assert ended.wait(timeout=1.0)
        assert time.monotonic() - revoked_at < 1.0
        thread.join(timeout=1.0)
        assert not errors


def test_revocation_propagates_immediately_and_aborts_voice_streaming(tmp_path):
    app, _store, _chat = voice_fixture(
        tmp_path,
        enforce=True,
        stt=MockSTTProvider(text="긴 응답"),
        provider=_UnconfirmedSlowProvider(),
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, SETUP_TOKEN, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        ticket = _issue_ticket(
            client, purpose="voice_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/voice/ws?ticket={ticket}",
            headers={"origin": ORIGIN},
        ) as socket:
            generation = str(uuid4())
            voice_record(socket, generation)
            while socket.receive_json()["type"] != "speech.chunk":
                pass
            started = time.monotonic()
            response = _post_proof(
                client,
                "revoke-all",
                key,
                device_id=device_id,
                session_id=session_id,
            )
            assert response.status_code == 200
            _expect_disconnect(socket, timeout=1.0)
            assert time.monotonic() - started < 1.0


def test_multi_instance_revocation_propagates_without_local_event():
    app, store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        ticket = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/events/ws?ticket={ticket}",
            headers={"Origin": ORIGIN},
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}
            started = time.monotonic()
            # Simulate another instance committing revocation without local notify.
            asyncio.run(store.update_sessions(revoked_at=utc_now()))
            _expect_disconnect(socket, timeout=2.5)
            assert time.monotonic() - started <= 2.5

    app, store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        ticket = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/events/ws?ticket={ticket}",
            headers={"Origin": ORIGIN},
        ) as socket:
            assert socket.receive_json() == {"type": "keepalive"}
            started = time.monotonic()
            _mark_device_revoked(store, device_id)
            _expect_disconnect(socket, timeout=2.5)
            assert time.monotonic() - started <= 2.5


def _reproof_settings(**overrides):
    values = {
        "attempt_limit": 100,
        "connection_reproof_seconds": 1,
        "proof_iat_window_seconds": 1,
        "challenge_seconds": 2,
    }
    values.update(overrides)
    return values


def _reproof_proof(
    key: DeviceKey,
    *,
    device_id: str,
    session_id: str,
    challenge_frame: dict,
) -> str:
    return key.proof(
        htm=challenge_frame["htm"],
        htu=challenge_frame["htu"],
        did=device_id,
        sid=session_id,
        challenge=challenge_frame["challenge"],
    )


def test_periodic_reproof_succeeds_and_closes_on_invalid_or_missing_proof():
    app, _store, token = _events_app(**_reproof_settings())
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        ticket = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/events/ws?ticket={ticket}",
            headers={"Origin": ORIGIN},
        ) as socket:
            challenge_frame = _wait_for_reproof(socket)
            proof = _reproof_proof(
                key,
                device_id=device_id,
                session_id=session_id,
                challenge_frame=challenge_frame,
            )
            socket.send_json(
                {
                    "type": "auth.reproof",
                    "payload": {
                        "challenge": challenge_frame["challenge"],
                        "proof": proof,
                    },
                }
            )
            # Connection remains usable after a valid re-proof.
            next_frame = socket.receive_json()
            assert next_frame["type"] in {"keepalive", "auth.reproof"}

        invalid_ticket = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/events/ws?ticket={invalid_ticket}",
            headers={"Origin": ORIGIN},
        ) as socket:
            challenge_frame = _wait_for_reproof(socket)
            socket.send_json(
                {
                    "type": "auth.reproof",
                    "payload": {
                        "challenge": challenge_frame["challenge"],
                        "proof": "not-a-valid-proof",
                    },
                }
            )
            _expect_disconnect(socket, timeout=2.0)

        missing_ticket = _issue_ticket(
            client, purpose="events_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/events/ws?ticket={missing_ticket}",
            headers={"Origin": ORIGIN},
        ) as socket:
            _wait_for_reproof(socket)
            # No response: timeout terminates the connection.
            _expect_disconnect(socket, timeout=3.0)


def test_voice_periodic_reproof_succeeds_and_closes_on_invalid_proof(tmp_path):
    app, _store, _chat = voice_fixture(tmp_path, enforce=True)
    app.state.auth.settings = app.state.auth.settings.model_copy(
        update={
            "connection_reproof_seconds": 1,
            "proof_iat_window_seconds": 1,
            "challenge_seconds": 2,
        }
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, SETUP_TOKEN, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        ticket = _issue_ticket(
            client, purpose="voice_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/voice/ws?ticket={ticket}",
            headers={"origin": ORIGIN},
        ) as socket:
            challenge_frame = _wait_for_reproof(socket)
            proof = _reproof_proof(
                key,
                device_id=device_id,
                session_id=session_id,
                challenge_frame=challenge_frame,
            )
            socket.send_json(
                {
                    "type": "auth.reproof",
                    "payload": {
                        "challenge": challenge_frame["challenge"],
                        "proof": proof,
                    },
                }
            )
            socket.send_json(voice_frame("voice.start", str(uuid4()), 0))
            while True:
                message = socket.receive_json()
                if message["type"] == "voice.ready":
                    break

        invalid_ticket = _issue_ticket(
            client, purpose="voice_ws", key=key, device_id=device_id, session_id=session_id
        ).json()["ticket"]
        with client.websocket_connect(
            f"wss://testserver/api/v1/voice/ws?ticket={invalid_ticket}",
            headers={"origin": ORIGIN},
        ) as socket:
            challenge_frame = _wait_for_reproof(socket)
            socket.send_json(
                {
                    "type": "auth.reproof",
                    "payload": {
                        "challenge": challenge_frame["challenge"],
                        "proof": "not-a-valid-proof",
                    },
                }
            )
            _expect_disconnect(socket, timeout=2.0)


def _server_log_text(caplog) -> str:
    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if not record.name.startswith(("httpx", "httpcore"))
    )


def test_raw_connection_ticket_never_appears_in_logs_audit_or_store(caplog):
    caplog.set_level(logging.DEBUG)
    app, store, token = _events_app()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        _, key, device_id, session_id = _register(client)
        issued = _issue_ticket(
            client, purpose="events_sse", key=key, device_id=device_id, session_id=session_id
        )
        assert issued.status_code == 200
        ticket = issued.json()["ticket"]
        assert ticket not in _server_log_text(caplog)
        assert ticket not in str(store.audit_records)
        assert ticket not in str(store.list_raw_sessions())
        assert ticket not in str(store.list_raw_challenges())
        challenge = next(
            item
            for item in store.list_raw_challenges()
            if item.challenge_hash == digest(ticket)
        )
        assert ticket not in str(challenge)
        assert challenge.state == {}
        # Even rejected ticket presentations never leak the raw ticket to logs.
        rejected = client.get(
            f"/api/v1/events/stream?ticket={ticket}&ticket=second"
        )
        assert rejected.status_code == 401
        assert ticket not in _server_log_text(caplog)
