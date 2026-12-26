"""In-memory frame analysis store, validation, gates and Vision isolation tests (FR-17, #34)."""

import asyncio
import base64
import struct
import zlib
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest

from pda_api.frames import (
    MAX_FRAME_BYTES,
    FrameAnalysisError,
    FrameAnalysisRecord,
    FrameAnalysisStore,
    decode_frame_image,
)
from pda_providers.vision import (
    DEFAULT_VISION_PROMPT,
    MockVisionProvider,
    VisionAuthenticationError,
    VisionProviderError,
    VisionQueueFullError,
    VisionRateLimitError,
    VisionResult,
    VisionTimeoutError,
)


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


def app_for(provider=None, model: str = "mock-vision"):
    state = SimpleNamespace()
    if provider is not None:
        state.vision_provider = provider
        state.vision_model = model
    return SimpleNamespace(state=state)


class _BlockingProvider:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.requests: list = []

    async def capabilities(self):
        return SimpleNamespace(model="mock-vision")

    async def analyze(self, request):
        self.requests.append(request)
        self.started.set()
        try:
            await self.release.wait()
            return VisionResult(text="blocked frame result", model=request.model)
        finally:
            if not self.release.is_set():
                self.cancelled.set()


def test_frame_analysis_record_repr_omits_analysis_text() -> None:
    record = FrameAnalysisRecord(
        analysis_id=uuid4(),
        owner_id=uuid4(),
        conversation_id=uuid4(),
        turn_idempotency_key=uuid4(),
        capture_session_id=uuid4(),
        text="SECRET OCR TEXT FROM CAMERA",
        mime="image/webp",
        model="vision-model",
        expires_at=datetime(2026, 12, 26, 12, 2, tzinfo=UTC),
    )
    rendered = repr(record)
    assert "SECRET OCR TEXT FROM CAMERA" not in rendered
    assert "SECRET OCR TEXT FROM CAMERA" not in str(record)
    assert "analysis_id" in rendered
    assert "vision-model" in rendered
    assert "image/webp" in rendered


def test_frame_analysis_store_single_use_scope_expiry_eviction_and_close() -> None:
    now = [100.0]
    store = FrameAnalysisStore(clock=lambda: now[0])
    owner_id, other_owner = uuid4(), uuid4()
    conversation_id, other_conversation = uuid4(), uuid4()
    key, other_key = uuid4(), uuid4()

    record = store.save(
        owner_id,
        conversation_id,
        key,
        capture_session_id=uuid4(),
        text="frame analysis text",
        model="vision-model",
        mime="image/png",
    )
    assert record.source == "vision"
    assert record.model == "vision-model"
    assert record.mime == "image/png"
    assert record.expires_at.tzinfo is not None
    # Wrong owner/conversation/key never matches.
    assert store.consume_for_turn(other_owner, conversation_id, key) is None
    assert store.consume_for_turn(owner_id, other_conversation, key) is None
    assert store.consume_for_turn(owner_id, conversation_id, other_key) is None
    assert store.consume_for_turn(owner_id, conversation_id, key) == (
        "frame analysis text",
        "image/png",
    )
    # Single use.
    assert store.consume_for_turn(owner_id, conversation_id, key) is None

    # TTL expiry.
    store.save(
        owner_id,
        conversation_id,
        key,
        capture_session_id=uuid4(),
        text="expiring",
        model="vision-model",
    )
    now[0] += 120.1
    assert store.consume_for_turn(owner_id, conversation_id, key) is None

    # Per-owner maximum of 8 records evicts the oldest.
    keys = [uuid4() for _ in range(9)]
    for index, item in enumerate(keys):
        store.save(
            owner_id,
            conversation_id,
            item,
            capture_session_id=uuid4(),
            text=f"text-{index}",
            model="vision-model",
        )
    assert store.consume_for_turn(owner_id, conversation_id, keys[0]) is None
    assert store.consume_for_turn(owner_id, conversation_id, keys[-1]) == (
        "text-8",
        "image/jpeg",
    )

    store.save(
        owner_id,
        conversation_id,
        uuid4(),
        capture_session_id=uuid4(),
        text="clear me",
        model="m",
    )
    store.close()
    assert store.consume_for_turn(owner_id, conversation_id, keys[-1]) is None


def test_session_expiry_and_owner_cap_evict_oldest_idle() -> None:
    owner_id, other_owner = uuid4(), uuid4()
    conversation_id = uuid4()
    now = [100.0]
    store = FrameAnalysisStore(
        clock=lambda: now[0],
        session_ttl_seconds=10.0,
        max_sessions_per_owner=2,
    )
    provider = MockVisionProvider(model="mock-vision", response="ok")
    app = app_for(provider)

    async def analyze(session: UUID, seq: int, *, owner: UUID = owner_id) -> None:
        now[0] += 1.0
        await store.analyze_frame(
            app,
            owner,
            capture_session_id=session,
            frame_seq=seq,
            source="camera",
            conversation_id=conversation_id,
            turn_idempotency_key=uuid4(),
            mime="image/png",
            image=PNG,
        )

    async def exercise() -> None:
        first, second, third = uuid4(), uuid4(), uuid4()
        await analyze(first, 1)
        await analyze(second, 1)
        # Cap is 2; the oldest idle session is evicted and its sequence resets.
        await analyze(third, 1)
        await analyze(first, 1)

        # Other owners have an independent session cap.
        other_sessions = [uuid4() for _ in range(3)]
        for session in other_sessions:
            await analyze(session, 1, owner=other_owner)

        # Idle sessions expire after the session TTL and their sequence resets.
        expiring = uuid4()
        await analyze(expiring, 5)
        now[0] += 10.1
        await analyze(expiring, 1)

    asyncio.run(exercise())


def test_in_flight_session_is_not_expired_or_evicted() -> None:
    owner_id, conversation_id = uuid4(), uuid4()
    now = [100.0]
    store = FrameAnalysisStore(
        clock=lambda: now[0],
        session_ttl_seconds=5.0,
        max_sessions_per_owner=1,
    )
    blocking = _BlockingProvider()
    session = uuid4()

    async def exercise() -> None:
        task = asyncio.create_task(
            store.analyze_frame(
                app_for(blocking),
                owner_id,
                capture_session_id=session,
                frame_seq=1,
                source="camera",
                conversation_id=conversation_id,
                turn_idempotency_key=uuid4(),
                mime="image/png",
                image=PNG,
            )
        )
        await blocking.started.wait()
        now[0] += 100.0
        # Triggers session expiry and owner-cap pruning while the frame is busy.
        store.cancel_session(owner_id, uuid4())
        assert (owner_id, session) in store._sessions
        blocking.release.set()
        record = await task
        assert record.text == "blocked frame result"
        now[0] += 1.0
        with pytest.raises(FrameAnalysisError) as order:
            await store.analyze_frame(
                app_for(blocking),
                owner_id,
                capture_session_id=session,
                frame_seq=1,
                source="camera",
                conversation_id=conversation_id,
                turn_idempotency_key=uuid4(),
                mime="image/png",
                image=PNG,
            )
        assert order.value.status == 409
        assert order.value.code == "frame_out_of_order"

    asyncio.run(exercise())


def test_cancel_session_deletes_stored_analysis_records_immediately() -> None:
    owner_id, other_owner = uuid4(), uuid4()
    conversation_id = uuid4()
    session_id, other_session = uuid4(), uuid4()
    key_1, key_2, key_3 = uuid4(), uuid4(), uuid4()
    store = FrameAnalysisStore(clock=lambda: 100.0)
    store.save(
        owner_id,
        conversation_id,
        key_1,
        capture_session_id=session_id,
        text="SECRET FRAME TEXT",
        model="vision-model",
        mime="image/webp",
    )
    store.save(
        owner_id,
        conversation_id,
        key_2,
        capture_session_id=other_session,
        text="other session text",
        model="vision-model",
        mime="image/png",
    )
    store.save(
        other_owner,
        conversation_id,
        key_3,
        capture_session_id=session_id,
        text="other owner text",
        model="vision-model",
    )
    assert any(
        record.text == "SECRET FRAME TEXT" for record in store._records.values()
    )
    store.cancel_session(owner_id, session_id)
    assert all(
        record.text != "SECRET FRAME TEXT" for record in store._records.values()
    )
    assert store.consume_for_turn(owner_id, conversation_id, key_1) is None
    assert store.consume_for_turn(owner_id, conversation_id, key_2) == (
        "other session text",
        "image/png",
    )
    assert store.consume_for_turn(other_owner, conversation_id, key_3) == (
        "other owner text",
        "image/jpeg",
    )


def test_decode_frame_image_validates_base64_type_magic_and_dimensions() -> None:
    assert decode_frame_image("image/png", b64(PNG)) == PNG

    with pytest.raises(FrameAnalysisError) as invalid:
        decode_frame_image("image/png", "not-valid-base64!!")
    assert invalid.value.status == 422

    with pytest.raises(FrameAnalysisError) as mismatch:
        decode_frame_image("image/jpeg", b64(PNG))
    assert mismatch.value.status == 415
    assert mismatch.value.code == "frame_type_mismatch"

    with pytest.raises(FrameAnalysisError) as unsupported:
        decode_frame_image("image/png", b64(b"GIF89a-not-supported"))
    assert unsupported.value.status == 415
    assert unsupported.value.code == "unsupported_frame_type"

    oversized = PNG + b"\x00" * (MAX_FRAME_BYTES + 1)
    with pytest.raises(FrameAnalysisError) as too_large:
        decode_frame_image("image/png", b64(oversized))
    assert too_large.value.status == 413
    assert too_large.value.code == "frame_too_large"

    wide = png_bytes(1281, 2)
    with pytest.raises(FrameAnalysisError) as edge:
        decode_frame_image("image/png", b64(wide))
    assert edge.value.status == 413
    assert edge.value.code == "frame_dimensions_too_large"

    many_pixels = png_bytes(1000, 1001)
    with pytest.raises(FrameAnalysisError) as pixels:
        decode_frame_image("image/png", b64(many_pixels))
    assert pixels.value.status == 413
    assert pixels.value.code == "frame_too_large"


def test_analyze_frame_sends_isolated_vision_request_and_stores_text_once() -> None:
    owner_id, conversation_id, key = uuid4(), uuid4(), uuid4()
    session_id = uuid4()
    provider = MockVisionProvider(model="mock-vision", response="  Frame shows 42  ")
    store = FrameAnalysisStore(clock=lambda: 1000.0)

    async def exercise() -> None:
        record = await store.analyze_frame(
            app_for(provider),
            owner_id,
            capture_session_id=session_id,
            frame_seq=1,
            source="camera",
            conversation_id=conversation_id,
            turn_idempotency_key=key,
            mime="image/png",
            image=PNG,
        )
        assert record.model == "mock-vision"
        assert record.source == "vision"
        assert record.text == "  Frame shows 42  "
        assert len(provider.requests) == 1
        request = provider.requests[0]
        assert request.image == PNG
        assert request.mime == "image/png"
        assert request.model == "mock-vision"
        assert request.prompt == DEFAULT_VISION_PROMPT
        assert request.request_id == uuid5(
            NAMESPACE_URL, f"pda:frame:{owner_id}:{session_id}:1"
        )
        assert store.consume_for_turn(owner_id, conversation_id, key) == (
            "  Frame shows 42  ",
            "image/png",
        )
        assert store.consume_for_turn(owner_id, conversation_id, key) is None

    asyncio.run(exercise())


def test_analyze_frame_rejects_empty_result_and_maps_vision_errors() -> None:
    owner_id, conversation_id, key, session_id = (uuid4() for _ in range(4))

    async def exercise() -> None:
        empty = MockVisionProvider(model="mock-vision", response="   ")
        store = FrameAnalysisStore(clock=lambda: 1000.0)
        with pytest.raises(FrameAnalysisError) as blank:
            await store.analyze_frame(
                app_for(empty),
                owner_id,
                capture_session_id=session_id,
                frame_seq=1,
                source="camera",
                conversation_id=conversation_id,
                turn_idempotency_key=key,
                mime="image/png",
                image=PNG,
            )
        assert blank.value.status == 502
        assert blank.value.code == "vision_failed"
        assert store.consume_for_turn(owner_id, conversation_id, key) is None

        with pytest.raises(FrameAnalysisError) as unavailable:
            await store.analyze_frame(
                app_for(None),
                owner_id,
                capture_session_id=session_id,
                frame_seq=2,
                source="camera",
                conversation_id=conversation_id,
                turn_idempotency_key=key,
                mime="image/png",
                image=PNG,
            )
        assert unavailable.value.status == 503
        assert unavailable.value.code == "vision_unavailable"

        cases = [
            (VisionQueueFullError, 503, "vision_busy"),
            (VisionTimeoutError, 504, "vision_timeout"),
            (VisionRateLimitError, 429, "vision_rate_limited"),
            (VisionAuthenticationError, 502, "vision_auth_failed"),
            (VisionProviderError, 502, "vision_failed"),
        ]
        for failure, status, code in cases:
            failing = MockVisionProvider(model="mock-vision", failure=failure)
            store = FrameAnalysisStore(clock=lambda: 2000.0)
            with pytest.raises(FrameAnalysisError) as exc:
                await store.analyze_frame(
                    app_for(failing),
                    owner_id,
                    capture_session_id=uuid4(),
                    frame_seq=1,
                    source="screen",
                    conversation_id=conversation_id,
                    turn_idempotency_key=key,
                    mime="image/png",
                    image=PNG,
                )
            assert exc.value.status == status
            assert exc.value.code == code
            assert store.consume_for_turn(owner_id, conversation_id, key) is None

    asyncio.run(exercise())


def test_session_gate_rate_sequence_in_flight_and_cancelled() -> None:
    owner_id, conversation_id, key = uuid4(), uuid4(), uuid4()
    session_id = uuid4()
    now = [100.0]
    store = FrameAnalysisStore(clock=lambda: now[0])
    provider = MockVisionProvider(model="mock-vision", response="ok")
    app = app_for(provider)

    async def analyze(seq: int, *, session: UUID = session_id):
        return await store.analyze_frame(
            app,
            owner_id,
            capture_session_id=session,
            frame_seq=seq,
            source="camera",
            conversation_id=conversation_id,
            turn_idempotency_key=key,
            mime="image/png",
            image=PNG,
        )

    async def exercise() -> None:
        await analyze(1)
        with pytest.raises(FrameAnalysisError) as limited:
            await analyze(2)
        assert limited.value.status == 429
        assert limited.value.code == "frame_rate_limited"

        now[0] += 0.5
        with pytest.raises(FrameAnalysisError) as order:
            await analyze(1)
        assert order.value.status == 409
        assert order.value.code == "frame_out_of_order"

        await analyze(2)

        # 12 frames per minute, minimum 0.5s interval.
        burst_owner = uuid4()
        burst_session = uuid4()
        now[0] = 200.0
        for seq in range(1, 13):
            await store.analyze_frame(
                app,
                burst_owner,
                capture_session_id=burst_session,
                frame_seq=seq,
                source="screen",
                conversation_id=conversation_id,
                turn_idempotency_key=key,
                mime="image/png",
                image=PNG,
            )
            now[0] += 1.0
        with pytest.raises(FrameAnalysisError) as burst:
            await store.analyze_frame(
                app,
                burst_owner,
                capture_session_id=burst_session,
                frame_seq=13,
                source="screen",
                conversation_id=conversation_id,
                turn_idempotency_key=key,
                mime="image/png",
                image=PNG,
            )
        assert burst.value.status == 429
        assert burst.value.code == "frame_rate_limited"

        # One in-flight frame per session.
        blocking = _BlockingProvider()
        store2 = FrameAnalysisStore(clock=lambda: 300.0)
        in_flight_session = uuid4()
        task = asyncio.create_task(
            store2.analyze_frame(
                app_for(blocking),
                owner_id,
                capture_session_id=in_flight_session,
                frame_seq=1,
                source="camera",
                conversation_id=conversation_id,
                turn_idempotency_key=key,
                mime="image/png",
                image=PNG,
            )
        )
        await blocking.started.wait()
        with pytest.raises(FrameAnalysisError) as busy:
            await store2.analyze_frame(
                app_for(blocking),
                owner_id,
                capture_session_id=in_flight_session,
                frame_seq=2,
                source="camera",
                conversation_id=conversation_id,
                turn_idempotency_key=key,
                mime="image/png",
                image=PNG,
            )
        assert busy.value.status == 409
        assert busy.value.code == "frame_in_progress"
        blocking.release.set()
        record = await task
        assert record.model == "mock-vision"

        # Cancelled session rejects later frames.
        store2.cancel_session(owner_id, in_flight_session)
        with pytest.raises(FrameAnalysisError) as cancelled:
            await store2.analyze_frame(
                app_for(blocking),
                owner_id,
                capture_session_id=in_flight_session,
                frame_seq=3,
                source="camera",
                conversation_id=conversation_id,
                turn_idempotency_key=key,
                mime="image/png",
                image=PNG,
            )
        assert cancelled.value.status == 409
        assert cancelled.value.code == "capture_cancelled"

    asyncio.run(exercise())


def test_disconnect_and_session_cancel_abort_provider_and_do_not_store() -> None:
    owner_id, conversation_id, key = uuid4(), uuid4(), uuid4()

    async def exercise() -> None:
        blocking = _BlockingProvider()
        store = FrameAnalysisStore(clock=lambda: 100.0)
        session_id = uuid4()

        async def disconnected() -> bool:
            await blocking.started.wait()
            return True

        with pytest.raises(FrameAnalysisError) as gone:
            await store.analyze_frame(
                app_for(blocking),
                owner_id,
                capture_session_id=session_id,
                frame_seq=1,
                source="camera",
                conversation_id=conversation_id,
                turn_idempotency_key=key,
                mime="image/png",
                image=PNG,
                is_disconnected=disconnected,
            )
        assert gone.value.status == 499
        assert gone.value.code == "client_disconnected"
        assert blocking.cancelled.is_set()
        assert store.consume_for_turn(owner_id, conversation_id, key) is None

        blocking2 = _BlockingProvider()
        store2 = FrameAnalysisStore(clock=lambda: 200.0)
        session2 = uuid4()
        task = asyncio.create_task(
            store2.analyze_frame(
                app_for(blocking2),
                owner_id,
                capture_session_id=session2,
                frame_seq=1,
                source="screen",
                conversation_id=conversation_id,
                turn_idempotency_key=key,
                mime="image/png",
                image=PNG,
            )
        )
        await blocking2.started.wait()
        store2.cancel_session(owner_id, session2)
        with pytest.raises(FrameAnalysisError) as cancelled:
            await task
        assert cancelled.value.status == 409
        assert cancelled.value.code == "capture_cancelled"
        assert blocking2.cancelled.is_set()
        assert store2.consume_for_turn(owner_id, conversation_id, key) is None

    asyncio.run(exercise())
