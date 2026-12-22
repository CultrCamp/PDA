from uuid import uuid4

from fastapi.testclient import TestClient

from auth_preview import TOKEN, preview
from test_auth import Authenticator

ORIGIN = "https://localhost:9443"


def test_preview_serves_avatar_models_as_json_and_png():
    with TestClient(preview(), base_url=ORIGIN) as client:
        rig = client.get("/models/hanaka-haru/rig.json")
        assert rig.status_code == 200
        assert rig.headers["content-type"].startswith("application/json")
        assert isinstance(rig.json(), dict)
        texture = client.get("/models/hanaka-haru/avatar.png")
        assert texture.status_code == 200
        assert texture.headers["content-type"] == "image/png"


def test_registered_owner_can_chat_with_preview_mock():
    with TestClient(preview(), base_url=ORIGIN) as client:
        headers: dict[str, str] = {"Origin": ORIGIN}
        options = client.post(
            "/api/v1/auth/setup-options", json={"token": TOKEN}, headers=headers
        ).json()
        credential = Authenticator().respond(
            options, register=True, origin=ORIGIN, rp_id="localhost"
        )
        assert (
            client.post(
                "/api/v1/auth/complete",
                json={"credential": credential},
                headers=headers,
            ).status_code
            == 200
        )
        active = client.get("/api/v1/conversations/active")
        assert active.status_code == 200
        assert active.json()["mock_preview"]
        headers.update(
            {
                "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", "") or "",
                "Idempotency-Key": str(uuid4()),
            }
        )
        assert (
            client.post(
                "/api/v1/turns", json={"text": "검수 메시지"}, headers=headers
            ).status_code
            == 202
        )
        import time

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            messages = client.get("/api/v1/messages").json()["items"]
            if any(message["role"] == "assistant" for message in messages):
                break
            time.sleep(0.05)
        assert [(message["role"], message["text"]) for message in messages] == [
            ("user", "검수 메시지"),
            ("assistant", "모의 응답입니다. 메시지를 받았어요."),
        ]
