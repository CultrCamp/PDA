from uuid import UUID, uuid4

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.main import app, create_app


def test_default_server_protects_chat_and_redacts_invalid_requests() -> None:
    with TestClient(app) as client:
        protected = client.get("/api/v1/conversations/active")
        invalid = client.post("/api/v1/turns", json={"text": "synthetic secret"})
        schema = client.get("/api/v1/openapi.json").json()

    assert protected.status_code == 401
    assert invalid.status_code == 401
    assert protected.headers["Cache-Control"] == "no-store"
    assert set(protected.json()) == {"code", "message", "trace_id"}
    assert "synthetic secret" not in invalid.text
    assert schema["info"]["version"] == "1.0.0"
    assert "/api/v1/turns" in schema["paths"]


def test_mutations_require_same_origin_and_redact_invalid_payload() -> None:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    origin = "http://testserver"
    with TestClient(create_app(authorize=authorize, origin=origin)) as client:
        request = {"text": {"secret": "synthetic private text"}}
        headers = {"Idempotency-Key": str(uuid4())}
        cross_origin = client.post("/api/v1/turns", json=request, headers=headers)
        invalid = client.post(
            "/api/v1/turns", json=request, headers={**headers, "Origin": origin}
        )

    assert cross_origin.status_code == 403
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "invalid_request"
    assert invalid.headers["X-Trace-Id"] == invalid.json()["trace_id"]
    assert "synthetic private text" not in invalid.text
