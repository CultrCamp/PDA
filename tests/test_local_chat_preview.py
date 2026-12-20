from pathlib import Path
from runpy import run_path
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pda_api.main import create_app
from pda_persistence.chat import CHAT_EVENT

ORIGIN = "http://localhost:5173"


def test_local_preview_requires_login_then_streams_mock_chat() -> None:
    fixture = run_path(str(Path(__file__).with_name("local_chat_preview.py")))
    app = fixture["create_preview_app"](create_app)
    with TestClient(
        app,
        base_url="https://localhost:5173",
        client=("127.0.0.1", 51001),
        headers={"Origin": ORIGIN},
    ) as client:
        initial = client.get("/api/v1/conversations/active")
        assert initial.status_code == 401
        assert initial.headers["X-PDA-Mock-Login"] == "1"
        assert (
            client.post(
                "/api/v1/mock-login", headers={"Origin": "http://other.test"}
            ).status_code
            == 403
        )
        login = client.post("/api/v1/mock-login")
        assert login.status_code == 200
        assert "HttpOnly" in login.headers["Set-Cookie"]
        assert "Secure" in login.headers["Set-Cookie"]
        assert client.get("/api/v1/conversations/active").status_code == 200
        sent = client.post(
            "/api/v1/turns",
            json={"text": "합성 브라우저 테스트"},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert sent.status_code == 202
        deadline = monotonic() + 4
        while monotonic() < deadline:
            messages = client.get("/api/v1/messages").json()["items"]
            if len(messages) == 2:
                break
            sleep(0.05)
        assert [message["role"] for message in messages] == ["user", "assistant"]
        assert messages[1]["text"] == "모의 응답입니다. 메시지를 받았어요."
        events = client.get("/api/v1/events").json()["items"]
        assert "chat.delta" in {event["type"] for event in events}
        assert events[-1]["type"] == "chat.completed"
        delta = next(event for event in events if event["type"] == "chat.delta")
        with pytest.raises(ValidationError):
            CHAT_EVENT.validate_python({**delta, "payload": {}})
        with pytest.raises(ValidationError):
            CHAT_EVENT.validate_python(
                {**events[-1], "payload": {"code": "reply_failed"}}
            )

    with TestClient(app, base_url=ORIGIN, client=("192.0.2.10", 51002)) as client:
        assert (
            client.post("/api/v1/mock-login", headers={"Origin": ORIGIN}).status_code
            == 403
        )
