"""Client playback feedback and barge-in latency validation (LOG-36, spec §13/§15)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from collections.abc import AsyncGenerator, Iterator
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from starlette.websockets import WebSocket

from pda_api.voice import VoiceSession
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import FakeMonotonicClock, MemoryCaptureSink
from pda_providers.mock_speech import MockSTTProvider
from pda_providers.speech import SpeechCapabilities, SpeechRequest
from pda_speech import VOICE_TURN_SUMMARY, VoiceTurnTracker, emit_voice_turn_summary
from pda_speech.instrumentation import (
    ClientPlaybackFeedback,
    PlaybackFeedbackValidation,
    validate_playback_feedback,
)


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    clear_trace()


@pytest.fixture
def capture() -> Iterator[tuple[MemoryCaptureSink, io.StringIO]]:
    sink = MemoryCaptureSink()
    stream = io.StringIO()
    configure_logging(LoggingRuntimeConfig(stream=stream, extra_sinks=[sink]))
    yield sink, stream


def test_client_playback_feedback_is_validated_and_kept_distinct_from_server_metrics(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(100.0)
    tracker = VoiceTurnTracker(turn_id="turn-feedback-531", clock=clock)
    clock.advance_ms(100)
    tracker.mark_synth_started()
    clock.advance_ms(120)
    tracker.mark_first_audio()
    clock.advance_ms(40)
    tracker.mark_first_playback()
    clock.advance_ms(200)

    feedback = ClientPlaybackFeedback(
        generation=3,
        playback_started_ms=999,
        playback_completed=True,
        played_chunks=4,
        expected_chunks=4,
        barge_in_stopped_ms=None,
        late_chunks_dropped=2,
    )
    assert (
        validate_playback_feedback(
            feedback,
            server_chunks_sent=4,
            expected_generation=3,
        )
        == PlaybackFeedbackValidation(
            client_playback_completed=True,
            client_played_chunks=4,
            client_feedback_valid=True,
            feedback_mismatch_reason=None,
        )
    )
    assert (
        tracker.finish(
            outcome="ok",
            server_chunks_sent=4,
            generation=3,
            late_chunks_dropped=2,
            client_feedback=feedback,
            chunk_count=4,
            byte_count=800,
        )
        is True
    )

    events = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(events) == 1
    event = events[0]
    assert event.outcome == "ok"
    fields = event.fields
    assert fields["server_synth_to_first_audio_ms"] == 120
    assert fields["synth_to_first_audio_ms"] == 120
    assert fields["request_to_first_playback_ms"] == 260
    assert fields["server_chunks_sent"] == 4
    assert fields["client_playback_completed"] is True
    assert fields["client_played_chunks"] == 4
    assert fields["client_feedback_valid"] is True
    assert fields["feedback_mismatch_reason"] is None
    assert fields["generation"] == 3
    assert fields["late_chunks_dropped"] == 2
    # Client-reported playback_started_ms never overwrites server timing.
    assert fields["synth_to_first_audio_ms"] != 999
    assert fields["server_synth_to_first_audio_ms"] != 999

    with pytest.raises(ValueError):
        ClientPlaybackFeedback(generation=1, played_chunks=-1)
    with pytest.raises(TypeError):
        ClientPlaybackFeedback(generation=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ClientPlaybackFeedback.from_payload({"generation": 1, "played_chunks": 1})
    with pytest.raises(ValueError):
        ClientPlaybackFeedback.from_payload(
            {
                "generation": 1,
                "playback_completed": True,
                "played_chunks": 1,
                "unexpected": "value",
            }
        )


def test_partial_receipt_and_invalid_client_feedback_never_record_ok(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    cases: list[tuple[str, dict[str, Any], str, bool, str | None]] = [
        (
            "valid",
            {
                "client_feedback": ClientPlaybackFeedback(
                    generation=1,
                    playback_completed=True,
                    played_chunks=4,
                    expected_chunks=4,
                ),
                "server_chunks_sent": 4,
                "generation": 1,
            },
            "ok",
            True,
            None,
        ),
        (
            "shortfall",
            {
                "client_feedback": ClientPlaybackFeedback(
                    generation=1,
                    playback_completed=True,
                    played_chunks=3,
                    expected_chunks=4,
                ),
                "server_chunks_sent": 4,
                "generation": 1,
            },
            "partial",
            False,
            "chunks_shortfall",
        ),
        (
            "incomplete",
            {
                "client_feedback": ClientPlaybackFeedback(
                    generation=1,
                    playback_completed=False,
                    played_chunks=4,
                    expected_chunks=4,
                ),
                "server_chunks_sent": 4,
                "generation": 1,
            },
            "partial",
            True,
            None,
        ),
        (
            "missing",
            {"server_chunks_sent": 4, "generation": 1},
            "partial",
            False,
            "feedback_missing",
        ),
        (
            "invalid",
            {"feedback_invalid": True, "server_chunks_sent": 4, "generation": 1},
            "partial",
            False,
            "feedback_invalid",
        ),
        (
            "generation",
            {
                "client_feedback": ClientPlaybackFeedback(
                    generation=9,
                    playback_completed=True,
                    played_chunks=4,
                ),
                "server_chunks_sent": 4,
                "generation": 1,
            },
            "partial",
            False,
            "generation_mismatch",
        ),
    ]
    for name, kwargs, _outcome, _valid, _reason in cases:
        assert (
            emit_voice_turn_summary(
                outcome="ok",
                dedup_key=f"playback-{name}",
                **kwargs,
            )
            is True
        )

    events = sink.find(event=VOICE_TURN_SUMMARY)
    assert [event.outcome for event in events] == [case[2] for case in cases]
    for event, (_name, _kwargs, _outcome, valid, reason) in zip(
        events, cases, strict=True
    ):
        assert event.fields["client_feedback_valid"] is valid
        assert event.fields["feedback_mismatch_reason"] == reason
    assert all(
        event.outcome != "ok"
        for event in events
        if event.fields["client_feedback_valid"] is not True
        or event.fields["client_playback_completed"] is not True
    )


class _FakeVoiceSocket:
    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)


class _Auth:
    def __init__(self, owner_id: UUID) -> None:
        self.owner_id = owner_id

    async def authorize(self, socket: Any, *, revalidate: bool = False) -> UUID:
        del socket, revalidate
        return self.owner_id


class _FakeChat:
    def __init__(self, turn_id: UUID, events: list[Any]) -> None:
        self.turn_id = turn_id
        self._events = events
        self.cancelled: list[UUID] = []

    async def submit(
        self,
        owner_id: UUID,
        key: Any,
        text: str,
        trace_id: Any,
        **kwargs: Any,
    ) -> Any:
        del owner_id, key, text, trace_id, kwargs
        return SimpleNamespace(id=self.turn_id)

    async def cancel(self, owner_id: UUID, turn_id: UUID) -> None:
        del owner_id
        self.cancelled.append(turn_id)

    async def turn_start_cursor(self, owner_id: UUID, turn_id: UUID) -> int:
        del owner_id, turn_id
        return 0

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[Any]:
        del owner_id
        return [event for event in self._events if event.seq > after][:limit]


class _GatedTTS:
    def __init__(self, audio: bytes) -> None:
        self.audio = audio
        self.release = asyncio.Event()

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(
            voices=("alloy",),
            supports_style=False,
            supports_language=False,
            sample_rate=24000,
            audio_format="pcm_s16le",
        )

    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        del request
        yield self.audio
        await self.release.wait()


def _voice_frame(
    kind: str,
    generation: UUID,
    seq: int,
    payload: dict[str, Any] | None = None,
) -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "type": kind,
            "generation_id": str(generation),
            "seq": seq,
            "payload": {} if payload is None else payload,
        }
    )


async def _commit_voice_session(
    app: FastAPI,
    owner_id: UUID,
    generation: UUID,
) -> tuple[_FakeVoiceSocket, VoiceSession]:
    socket = _FakeVoiceSocket(app)
    session = VoiceSession(cast(WebSocket, socket), owner_id)
    pcm = b"\x01\x00" * 2400
    await session.handle(_voice_frame("voice.start", generation, 0))
    await session.handle(
        _voice_frame(
            "voice.audio",
            generation,
            1,
            {"audio": base64.b64encode(pcm).decode("ascii")},
        )
    )
    await session.handle(_voice_frame("voice.commit", generation, 2))
    return socket, session


def test_voice_session_counts_late_chunks_and_generation_for_stale_frames(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner_id = uuid4()
    app = FastAPI()
    app.state.auth = _Auth(owner_id)
    app.state.chat = _FakeChat(uuid4(), [])
    socket = _FakeVoiceSocket(app)
    session = VoiceSession(cast(WebSocket, socket), owner_id)
    generation = uuid4()
    other = uuid4()
    audio = base64.b64encode(b"\x01\x00").decode("ascii")

    async def exercise() -> None:
        await session.handle(_voice_frame("voice.start", generation, 0))
        assert session.generation_counter == 1
        # Stale audio from a previous/invalidated generation is discarded and counted.
        await session.handle(
            _voice_frame("voice.audio", other, 1, {"audio": audio})
        )
        assert session.late_chunks_dropped == 1
        # Late audio after commit/cancel is discarded and counted.
        session.stage = "responding"
        session.input_seq = 1
        await session.handle(
            _voice_frame("voice.audio", generation, 2, {"audio": audio})
        )
        assert session.late_chunks_dropped == 2
        # Stale output chunk from the previous generation is also discarded.
        await session.emit(other, "speech.chunk", audio="late")
        assert session.late_chunks_dropped == 3
        # Stale expression plans from the previous generation are counted separately.
        await session.emit(other, "voice.plan", segment_id="late-plan")
        assert session.late_expression_dropped == 1
        session._begin_turn_tracker(generation)
        session._observe_voice_event("speech.chunk", {})
        session._observe_voice_event("speech.completed", {"text_fallback": False})

    asyncio.run(exercise())

    events = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(events) == 1
    event = events[0]
    assert event.outcome == "partial"
    assert event.fields["generation"] == 1
    assert event.fields["late_chunks_dropped"] == 3
    assert event.fields["late_expression_dropped"] == 1
    assert event.fields["server_chunks_sent"] == 1


def test_voice_session_measures_real_barge_in_to_stop_latency(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner_id = uuid4()
    app = FastAPI()
    app.state.auth = _Auth(owner_id)
    app.state.chat = _FakeChat(uuid4(), [])
    socket = _FakeVoiceSocket(app)
    session = VoiceSession(cast(WebSocket, socket), owner_id)
    generation = uuid4()

    async def exercise() -> None:
        await session.handle(_voice_frame("voice.start", generation, 0))
        session.input_seq = 2
        session.stage = "responding"
        session._begin_turn_tracker(generation)
        session._mark_synth_started()
        session._observe_voice_event("speech.chunk", {})
        started = asyncio.Event()

        async def slow_cancel_task() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0.08)
                raise

        session.task = asyncio.create_task(slow_cancel_task())
        await started.wait()
        await session.handle(_voice_frame("voice.cancel", generation, 3))
        assert session.task is None

    asyncio.run(exercise())

    events = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(events) == 1
    event = events[0]
    assert event.outcome == "cancelled"
    assert event.reason == "cancelled"
    assert event.fields["barge_in_to_stop_ms"] is not None
    assert event.fields["barge_in_to_stop_ms"] >= 50
    assert event.fields["generation"] == 1
    assert event.fields["server_chunks_sent"] == 1


def test_voice_session_accepts_valid_playback_feedback_frame_without_leaking(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    owner_id = uuid4()
    generation = uuid4()
    turn_id = uuid4()
    transcript_secret = "SYNTHETIC_PLAYBACK_TRANSCRIPT_531"
    phrase_text = "SYNTHETIC_PLAYBACK_PHRASE_531"
    audio_secret = b"\x02\x00" * 240
    base64_secret = base64.b64encode(audio_secret).decode("ascii")
    app = FastAPI()
    app.state.auth = _Auth(owner_id)
    app.state.voice_stt = MockSTTProvider(text=transcript_secret)
    tts = _GatedTTS(audio_secret)
    app.state.voice_tts = tts
    app.state.chat = _FakeChat(
        turn_id,
        [
            SimpleNamespace(
                seq=1,
                stream_id=turn_id,
                type="chat.voice",
                payload=SimpleNamespace(text=f"{phrase_text}. "),
            ),
            SimpleNamespace(
                seq=2,
                stream_id=turn_id,
                type="chat.completed",
                payload=SimpleNamespace(),
            ),
        ],
    )

    async def run() -> None:
        socket, session = await _commit_voice_session(app, owner_id, generation)
        task = session.task
        assert task is not None
        for _ in range(400):
            if any(frame["type"] == "speech.chunk" for frame in socket.sent):
                break
            await asyncio.sleep(0.005)
        else:
            raise AssertionError("speech.chunk was not emitted")
        await session.handle(
            _voice_frame(
                "voice.playback_feedback",
                generation,
                3,
                {
                    "generation": 1,
                    "playback_started_ms": 45,
                    "playback_completed": True,
                    "played_chunks": 1,
                    "expected_chunks": 1,
                    "barge_in_stopped_ms": None,
                    "late_chunks_dropped": 0,
                },
            )
        )
        tts.release.set()
        await task

    asyncio.run(run())

    events = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(events) == 1
    event = events[0]
    assert event.outcome == "ok"
    assert event.fields["server_chunks_sent"] == 1
    assert event.fields["client_played_chunks"] == 1
    assert event.fields["client_playback_completed"] is True
    assert event.fields["client_feedback_valid"] is True
    assert event.fields["feedback_mismatch_reason"] is None
    assert event.fields["generation"] == 1
    assert event.fields["server_synth_to_first_audio_ms"] is not None
    assert (
        event.fields["synth_to_first_audio_ms"]
        == event.fields["server_synth_to_first_audio_ms"]
    )

    serialized = "\n".join(
        json.dumps(item.to_dict(), ensure_ascii=False) for item in sink.events
    )
    output = stream.getvalue()
    for secret in (transcript_secret, phrase_text, base64_secret):
        assert secret not in serialized
        assert secret not in output


def test_voice_session_invalid_playback_feedback_frame_is_partial_not_protocol_error(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner_id = uuid4()
    app = FastAPI()
    app.state.auth = _Auth(owner_id)
    app.state.chat = _FakeChat(uuid4(), [])
    socket = _FakeVoiceSocket(app)
    session = VoiceSession(cast(WebSocket, socket), owner_id)
    generation = uuid4()

    async def exercise() -> None:
        await session.handle(_voice_frame("voice.start", generation, 0))
        session.input_seq = 2
        session.stage = "responding"
        session._begin_turn_tracker(generation)
        await session.handle(
            _voice_frame(
                "voice.playback_feedback",
                generation,
                3,
                {
                    "generation": 1,
                    "playback_completed": True,
                    "played_chunks": -1,
                },
            )
        )
        assert session.playback_feedback is None
        assert session.playback_feedback_invalid is True
        session._observe_voice_event("speech.chunk", {})
        session._observe_voice_event("speech.completed", {"text_fallback": False})

    asyncio.run(exercise())

    events = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(events) == 1
    event = events[0]
    assert event.outcome == "partial"
    assert event.fields["client_feedback_valid"] is False
    assert event.fields["feedback_mismatch_reason"] == "feedback_invalid"


def test_voice_session_ignores_duplicate_playback_feedback_for_same_generation(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner_id = uuid4()
    app = FastAPI()
    app.state.auth = _Auth(owner_id)
    app.state.chat = _FakeChat(uuid4(), [])
    socket = _FakeVoiceSocket(app)
    session = VoiceSession(cast(WebSocket, socket), owner_id)
    generation = uuid4()

    async def exercise() -> None:
        await session.handle(_voice_frame("voice.start", generation, 0))
        session.input_seq = 2
        session.stage = "responding"
        session._begin_turn_tracker(generation)
        await session.handle(
            _voice_frame(
                "voice.playback_feedback",
                generation,
                3,
                {
                    "generation": 1,
                    "playback_started_ms": 40,
                    "playback_completed": True,
                    "played_chunks": 1,
                    "expected_chunks": 1,
                    "barge_in_stopped_ms": None,
                    "late_chunks_dropped": 0,
                },
            )
        )
        # A duplicate frame for the same generation must be ignored, not overwrite.
        await session.handle(
            _voice_frame(
                "voice.playback_feedback",
                generation,
                4,
                {
                    "generation": 1,
                    "playback_started_ms": 999,
                    "playback_completed": True,
                    "played_chunks": 5,
                    "expected_chunks": 5,
                    "barge_in_stopped_ms": None,
                    "late_chunks_dropped": 0,
                },
            )
        )
        assert session.playback_feedback is not None
        assert session.playback_feedback.played_chunks == 1
        assert session.playback_feedback_invalid is False
        session._observe_voice_event("speech.chunk", {})
        session._observe_voice_event("speech.completed", {"text_fallback": False})

    asyncio.run(exercise())

    events = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(events) == 1
    event = events[0]
    assert event.outcome == "ok"
    assert event.fields["client_played_chunks"] == 1
    assert event.fields["client_playback_completed"] is True
    assert event.fields["client_feedback_valid"] is True
    assert event.fields["feedback_mismatch_reason"] is None
