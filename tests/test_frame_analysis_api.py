"""Frame analysis HTTP API contract, isolation and session lifecycle tests (FR-17, #34)."""

import base64
import struct
import zlib
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import Request
from fastapi.testclient import TestClient

from pda_api.frames import MAX_FRAME_BODY_BYTES, MAX_FRAME_BYTES, FrameAnalysisStore
from pda_api.main import create_app
from pda_providers.vision import (
    DEFAULT_VISION_PROMPT,
    MockVisionProvider,
    VisionAuthenticationError,
    VisionProviderError,
    VisionQueueFullError,
    VisionRateLimitError,
    VisionTimeoutError,
)

ORIGIN = "http://testserver"


def png_bytes(width: int = 2, height: int = 2) -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    return signature + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


PNG = png_bytes()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def payload(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": 1,
        "capture_session_id": str(uuid4()),
        "frame_seq": 1,
        "source": "camera",
        "conversation_id": str(uuid4()),
        "turn_idempotency_key": str(uuid4()),
        "mime": "image/png",
        "image_base64": b64(PNG),
    }
    body.update(overrides)
    return body


def make_client(
    *,
    provider: Any = None,
    model: str = "mock-vision",
    store: FrameAnalysisStore | None = None,
) -> tuple[TestClient, UUID]:
    owner_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    if provider is not None:
        app.state.vision_provider = provider
        app.state.vision_model = model
    if store is not None:
        app.state.frame_analysis = store
    return TestClient(app, base_url=ORIGIN), owner_id


def post_frame(
    client: TestClient,
    body: dict[str, Any],
    *,
    origin: str | None = ORIGIN,
):
    headers = {"Origin": origin} if origin is not None else {}
    return client.post("/api/v1/vision/frames", json=body, headers=headers)


def test_vision_capabilities_requires_owner_and_exposes_only_availability() -> None:
    anonymous = TestClient(create_app(origin=ORIGIN), base_url=ORIGIN)
    with anonymous:
        denied = anonymous.get("/api/v1/vision/capabilities")
    assert denied.status_code == 401

    unavailable, _ = make_client()
    with unavailable:
        response = unavailable.get("/api/v1/vision/capabilities")
    assert response.status_code == 200
    assert response.json() == {"available": False}
    assert response.headers["cache-control"] == "no-store"

    provider = MockVisionProvider(model="secret-vision-model")
    available, _ = make_client(provider=provider, model="secret-vision-model")
    with available:
        response = available.get("/api/v1/vision/capabilities")
    assert response.status_code == 200
    assert response.json() == {"available": True}
    assert response.headers["cache-control"] == "no-store"
    assert "secret-vision-model" not in response.text
    assert "mock-vision" not in response.text


def test_frame_post_requires_origin_and_strict_schema() -> None:
    client, _ = make_client(provider=MockVisionProvider(model="mock-vision"))
    with client:
        no_origin = post_frame(client, payload(), origin=None)
        assert no_origin.status_code == 403
        assert no_origin.json()["code"] == "origin_denied"

        for bad in (
            payload(extra="forbidden"),
            payload(schema_version=2),
            payload(frame_seq=0),
            payload(source="microphone"),
            payload(mime="image/gif"),
            payload(capture_session_id="not-a-uuid"),
        ):
            response = post_frame(client, bad)
            assert response.status_code == 422, response.text
            assert response.json()["code"] == "invalid_request"

        invalid_json = client.post(
            "/api/v1/vision/frames",
            content=b"{not-json",
            headers={"Origin": ORIGIN, "Content-Type": "application/json"},
        )
        assert invalid_json.status_code == 422
        assert invalid_json.json()["code"] == "invalid_request"

        bad_base64 = post_frame(client, payload(image_base64="not-base64!!"))
        assert bad_base64.status_code == 422

    anonymous = TestClient(create_app(origin=ORIGIN), base_url=ORIGIN)
    with anonymous:
        denied = anonymous.post(
            "/api/v1/vision/frames", json=payload(), headers={"Origin": ORIGIN}
        )
    assert denied.status_code == 401


def test_frame_post_enforces_body_and_image_limits() -> None:
    client, _ = make_client(provider=MockVisionProvider(model="mock-vision"))
    with client:
        oversized_body = b"{" + b" " * (MAX_FRAME_BODY_BYTES + 1) + b"}"
        too_large_body = client.post(
            "/api/v1/vision/frames",
            content=oversized_body,
            headers={"Origin": ORIGIN, "Content-Type": "application/json"},
        )
        assert too_large_body.status_code == 413
        assert too_large_body.json()["code"] == "frame_too_large"

        oversized_image = PNG + b"\x00" * (MAX_FRAME_BYTES + 1)
        too_large_image = post_frame(
            client, payload(image_base64=b64(oversized_image))
        )
        assert too_large_image.status_code == 413
        assert too_large_image.json()["code"] == "frame_too_large"

        mismatch = post_frame(
            client,
            payload(mime="image/jpeg", image_base64=b64(PNG)),
        )
        assert mismatch.status_code == 415
        assert mismatch.json()["code"] == "frame_type_mismatch"

        unsupported = post_frame(
            client,
            payload(image_base64=b64(b"GIF89a-unsupported")),
        )
        assert unsupported.status_code == 415
        assert unsupported.json()["code"] == "unsupported_frame_type"

        wide = post_frame(
            client, payload(image_base64=b64(png_bytes(1281, 2)))
        )
        assert wide.status_code == 413
        assert wide.json()["code"] == "frame_dimensions_too_large"

        pixels = post_frame(
            client, payload(image_base64=b64(png_bytes(1000, 1001)))
        )
        assert pixels.status_code == 413
        assert pixels.json()["code"] == "frame_too_large"


def test_frame_post_returns_metadata_without_analysis_text() -> None:
    provider = MockVisionProvider(
        model="mock-vision", response="SECRET FRAME OCR TEXT"
    )
    store = FrameAnalysisStore(clock=lambda: 1000.0)
    client, owner_id = make_client(
        provider=provider, model="mock-vision", store=store
    )
    session_id, conversation_id, turn_key = uuid4(), uuid4(), uuid4()
    body = payload(
        capture_session_id=str(session_id),
        conversation_id=str(conversation_id),
        turn_idempotency_key=str(turn_key),
    )
    with client:
        response = post_frame(client, body)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        result = response.json()
        assert set(result) == {
            "schema_version",
            "analysis_id",
            "status",
            "source",
            "model",
            "expires_at",
        }
        assert result["schema_version"] == 1
        assert result["status"] == "ok"
        assert result["source"] == "vision"
        assert result["model"] == "mock-vision"
        UUID(result["analysis_id"])
        expires = datetime.fromisoformat(result["expires_at"])
        assert expires.tzinfo == UTC
        assert "SECRET FRAME OCR TEXT" not in response.text

        # The analysis text is only held in server memory keyed by the turn binding.
        assert store.consume_for_turn(owner_id, conversation_id, turn_key) == (
            "SECRET FRAME OCR TEXT",
            "image/png",
        )
        assert store.consume_for_turn(owner_id, conversation_id, turn_key) is None

        assert len(provider.requests) == 1
        vision_request = provider.requests[0]
        assert vision_request.image == PNG
        assert vision_request.mime == "image/png"
        assert vision_request.model == "mock-vision"
        assert vision_request.prompt == DEFAULT_VISION_PROMPT
        assert vision_request.request_id == uuid5(
            NAMESPACE_URL, f"pda:frame:{owner_id}:{session_id}:1"
        )


def test_frame_post_maps_vision_errors_and_unavailable_provider() -> None:
    unavailable, _ = make_client()
    with unavailable:
        response = post_frame(unavailable, payload())
    assert response.status_code == 503
    assert response.json()["code"] == "vision_unavailable"

    cases = [
        (VisionQueueFullError, 503, "vision_busy"),
        (VisionTimeoutError, 504, "vision_timeout"),
        (VisionRateLimitError, 429, "vision_rate_limited"),
        (VisionAuthenticationError, 502, "vision_auth_failed"),
        (VisionProviderError, 502, "vision_failed"),
    ]
    for failure, status, code in cases:
        provider = MockVisionProvider(model="mock-vision", failure=failure)
        client, _ = make_client(
            provider=provider,
            store=FrameAnalysisStore(clock=lambda: 1000.0),
        )
        with client:
            response = post_frame(client, payload())
        assert response.status_code == status, (failure, response.text)
        assert response.json()["code"] == code

    empty = MockVisionProvider(model="mock-vision", response="   ")
    client, _ = make_client(
        provider=empty, store=FrameAnalysisStore(clock=lambda: 1000.0)
    )
    with client:
        response = post_frame(client, payload())
    assert response.status_code == 502
    assert response.json()["code"] == "vision_failed"


def test_delete_session_discards_stored_analysis_for_turn() -> None:
    now = [100.0]
    store = FrameAnalysisStore(clock=lambda: now[0])
    provider = MockVisionProvider(
        model="mock-vision", response="SECRET FRAME ANALYSIS"
    )
    client, owner_id = make_client(provider=provider, store=store)
    session_id, conversation_id, turn_key = uuid4(), uuid4(), uuid4()
    other_session, other_key = uuid4(), uuid4()
    body = payload(
        capture_session_id=str(session_id),
        conversation_id=str(conversation_id),
        turn_idempotency_key=str(turn_key),
    )
    with client:
        posted = post_frame(client, body)
        assert posted.status_code == 200, posted.text
        store.save(
            owner_id,
            conversation_id,
            other_key,
            capture_session_id=other_session,
            text="other session analysis",
            model="mock-vision",
            mime="image/webp",
        )

        deleted = client.delete(
            f"/api/v1/vision/frames/sessions/{session_id}",
            headers={"Origin": ORIGIN},
        )
        assert deleted.status_code == 204

        # The stored analysis is removed immediately and cannot reach a later turn.
        assert store.consume_for_turn(owner_id, conversation_id, turn_key) is None
        assert store.consume_for_turn(owner_id, conversation_id, other_key) == (
            "other session analysis",
            "image/webp",
        )
        cancelled = post_frame(
            client,
            payload(capture_session_id=str(session_id), frame_seq=2),
        )
        assert cancelled.status_code == 409
        assert cancelled.json()["code"] == "capture_cancelled"


def test_frame_session_gate_and_delete_cancels_session() -> None:
    now = [100.0]
    store = FrameAnalysisStore(clock=lambda: now[0])
    client, _ = make_client(
        provider=MockVisionProvider(model="mock-vision", response="frame text"),
        store=store,
    )
    session_id = uuid4()
    with client:
        first = post_frame(
            client,
            payload(capture_session_id=str(session_id), frame_seq=1),
        )
        assert first.status_code == 200, first.text

        too_fast = post_frame(
            client,
            payload(capture_session_id=str(session_id), frame_seq=2),
        )
        assert too_fast.status_code == 429
        assert too_fast.json()["code"] == "frame_rate_limited"

        now[0] += 1.0
        out_of_order = post_frame(
            client,
            payload(capture_session_id=str(session_id), frame_seq=1),
        )
        assert out_of_order.status_code == 409
        assert out_of_order.json()["code"] == "frame_out_of_order"

        no_origin_delete = client.delete(
            f"/api/v1/vision/frames/sessions/{session_id}"
        )
        assert no_origin_delete.status_code == 403

        deleted = client.delete(
            f"/api/v1/vision/frames/sessions/{session_id}",
            headers={"Origin": ORIGIN},
        )
        assert deleted.status_code == 204
        assert deleted.content == b""
        again = client.delete(
            f"/api/v1/vision/frames/sessions/{session_id}",
            headers={"Origin": ORIGIN},
        )
        assert again.status_code == 204

        cancelled = post_frame(
            client,
            payload(capture_session_id=str(session_id), frame_seq=3),
        )
        assert cancelled.status_code == 409
        assert cancelled.json()["code"] == "capture_cancelled"

        # Deleting an unknown session still makes later frames for it cancelled.
        unknown_session = uuid4()
        deleted_unknown = client.delete(
            f"/api/v1/vision/frames/sessions/{unknown_session}",
            headers={"Origin": ORIGIN},
        )
        assert deleted_unknown.status_code == 204
        unknown_post = post_frame(
            client,
            payload(capture_session_id=str(unknown_session), frame_seq=1),
        )
        assert unknown_post.status_code == 409
        assert unknown_post.json()["code"] == "capture_cancelled"

    anonymous = TestClient(create_app(origin=ORIGIN), base_url=ORIGIN)
    with anonymous:
        denied = anonymous.delete(
            f"/api/v1/vision/frames/sessions/{uuid4()}",
            headers={"Origin": ORIGIN},
        )
    assert denied.status_code == 401
