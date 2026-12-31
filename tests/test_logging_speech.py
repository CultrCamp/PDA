"""Speech STT/TTS and voice-turn instrumentation (LOG-35, spec §15)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
from collections.abc import AsyncGenerator, Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from starlette.websockets import WebSocket

from pda_api.speech_pipeline import (
    PhraseSynthesizer,
    plan_phrase,
    snapshot_utterance,
)
from pda_api.voice import VoiceSession
from pda_emotion.canonical import CanonicalEmotion
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import FakeMonotonicClock, MemoryCaptureSink
from pda_providers.mock_speech import MockSTTProvider
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
)
from pda_speech import (
    SPEECH_LOG_COMPONENT,
    STT_REQUEST_FAILED,
    STT_REQUEST_FINISHED,
    STT_REQUEST_STARTED,
    TTS_REQUEST_FAILED,
    TTS_REQUEST_FINISHED,
    TTS_REQUEST_FIRST_AUDIO,
    TTS_REQUEST_STARTED,
    VOICE_TURN_SUMMARY,
    Delivery,
    SegmentEmotion,
    SpeechIR,
    SpeechSegment,
    STTRequestTracker,
    TTSRequestTracker,
    VoiceTurnOutcome,
    VoiceTurnTracker,
    compute_rtf,
    emit_voice_turn_summary,
    normalize_voice_turn_outcome,
)
from pda_speech.instrumentation import SPEECH_EXPRESSION_LOSS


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


def _speech_ir(secret_text: str) -> SpeechIR:
    emotion = CanonicalEmotion(
        primary="neutral",
        intensity=0.5,
        valence=0.0,
        arousal=0.3,
        dominance=0.5,
    )
    return SpeechIR(
        utterance_id=uuid4(),
        generation_id=uuid4(),
        character_id="character-log-35",
        character_version=1,
        speech_config_id="speech-config-log-35",
        profile_version=1,
        voice_profile_id="voice-log-35",
        language="ko-KR",
        emotion=emotion,
        delivery=Delivery(),
        segments=(
            SpeechSegment(
                id="seg_1",
                text=secret_text,
                emotion=SegmentEmotion(primary="neutral", intensity=0.5),
            ),
        ),
    )


def test_stt_lifecycle_events_include_rtf_and_safe_failure_reason(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(100.0)
    tracker = STTRequestTracker(audio_duration_ms=4000, clock=clock)

    assert tracker.started() is True
    assert tracker.started() is False
    clock.advance_ms(100)
    tracker.record_chunk(b"\x00\x01" * 100)
    clock.advance_ms(900)
    tracker.record_chunk(b"\x02" * 50)
    clock.advance_ms(500)
    assert tracker.finished(transcript="SENSITIVE_TRANSCRIPT_523") is True
    assert tracker.finished(transcript="SENSITIVE_TRANSCRIPT_523") is False

    started = sink.find(event=STT_REQUEST_STARTED)
    finished = sink.find(event=STT_REQUEST_FINISHED)
    assert len(started) == 1
    assert len(finished) == 1

    start_event = started[0]
    assert start_event.component == SPEECH_LOG_COMPONENT
    assert start_event.outcome == "ok"
    assert start_event.duration_ms is None
    assert start_event.fields["duration_ms"] is None
    assert start_event.fields["audio_duration_ms"] == 4000
    assert start_event.fields["rtf"] is None
    assert start_event.fields["chunk_count"] == 0
    assert start_event.fields["bytes"] == 0
    assert start_event.fields["reason"] is None

    finish_event = finished[0]
    assert finish_event.component == SPEECH_LOG_COMPONENT
    assert finish_event.outcome == "ok"
    assert finish_event.duration_ms == 1500
    assert finish_event.fields["duration_ms"] == 1500
    assert finish_event.fields["audio_duration_ms"] == 4000
    assert finish_event.fields["rtf"] == pytest.approx(1500 / 4000)
    assert finish_event.fields["chunk_count"] == 2
    assert finish_event.fields["bytes"] == 250
    assert finish_event.fields["reason"] is None
    assert compute_rtf(1500, 4000) == pytest.approx(0.375)
    assert compute_rtf(1500, 0) is None
    assert compute_rtf(1500, None) is None

    failing = STTRequestTracker(audio_duration_ms=0, clock=clock)
    failing.started()
    clock.advance_ms(250)
    assert failing.failed(error=TimeoutError("EXTERNAL_SECRET_523")) is True
    assert failing.failed(error=TimeoutError("EXTERNAL_SECRET_523")) is False

    failed = sink.find(event=STT_REQUEST_FAILED)
    assert len(failed) == 1
    failed_event = failed[0]
    assert failed_event.component == SPEECH_LOG_COMPONENT
    assert failed_event.level == "warning"
    assert failed_event.outcome == "failed"
    assert failed_event.reason == "timeout"
    assert failed_event.duration_ms == 250
    assert failed_event.fields["duration_ms"] == 250
    assert failed_event.fields["audio_duration_ms"] == 0
    assert failed_event.fields["rtf"] is None
    assert failed_event.fields["chunk_count"] == 0
    assert failed_event.fields["bytes"] == 0
    assert failed_event.fields["reason"] == "timeout"
    assert "EXTERNAL_SECRET_523" not in _stream.getvalue()


def test_tts_lifecycle_events_include_ttfa_rtf_and_safe_failure_reason(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    clock = FakeMonotonicClock(50.0)
    tracker = TTSRequestTracker(audio_duration_ms=2000, clock=clock)

    assert tracker.started() is True
    assert tracker.started() is False
    clock.advance_ms(300)
    assert tracker.record_chunk(b"\x00" * 100) is True
    assert tracker.first_audio() is False
    clock.advance_ms(200)
    assert tracker.record_chunk(b"\x01" * 150) is False
    clock.advance_ms(500)
    assert tracker.finished(speech_ir=_speech_ir("TTS_IR_SECRET_523")) is True
    assert tracker.finished(speech_ir=_speech_ir("TTS_IR_SECRET_523")) is False

    started = sink.find(event=TTS_REQUEST_STARTED)
    first_audio = sink.find(event=TTS_REQUEST_FIRST_AUDIO)
    finished = sink.find(event=TTS_REQUEST_FINISHED)
    assert len(started) == 1
    assert len(first_audio) == 1
    assert len(finished) == 1

    start_event = started[0]
    assert start_event.component == SPEECH_LOG_COMPONENT
    assert start_event.outcome == "ok"
    assert start_event.duration_ms is None
    assert start_event.fields["ttfa_ms"] is None
    assert start_event.fields["duration_ms"] is None
    assert start_event.fields["audio_duration_ms"] == 2000
    assert start_event.fields["rtf"] is None
    assert start_event.fields["chunk_count"] == 0
    assert start_event.fields["bytes"] == 0
    assert start_event.fields["reason"] is None

    first_event = first_audio[0]
    assert first_event.component == SPEECH_LOG_COMPONENT
    assert first_event.outcome == "ok"
    assert first_event.duration_ms == 300
    assert first_event.fields["ttfa_ms"] == 300
    assert first_event.fields["duration_ms"] == 300
    assert first_event.fields["audio_duration_ms"] == 2000
    assert first_event.fields["rtf"] == pytest.approx(300 / 2000)
    assert first_event.fields["chunk_count"] == 1
    assert first_event.fields["bytes"] == 100
    assert first_event.fields["reason"] is None

    finish_event = finished[0]
    assert finish_event.component == SPEECH_LOG_COMPONENT
    assert finish_event.outcome == "ok"
    assert finish_event.duration_ms == 1000
    assert finish_event.fields["ttfa_ms"] == 300
    assert finish_event.fields["duration_ms"] == 1000
    assert finish_event.fields["audio_duration_ms"] == 2000
    assert finish_event.fields["rtf"] == pytest.approx(1000 / 2000)
    assert finish_event.fields["chunk_count"] == 2
    assert finish_event.fields["bytes"] == 250
    assert finish_event.fields["reason"] is None

    failing = TTSRequestTracker(audio_duration_ms=1000, clock=clock)
    failing.started()
    clock.advance_ms(100)
    assert failing.record_chunk(b"abc") is True
    clock.advance_ms(200)
    assert failing.failed(error=TimeoutError("EXTERNAL_TTS_SECRET_523")) is True

    failed = sink.find(event=TTS_REQUEST_FAILED)
    assert len(failed) == 1
    failed_event = failed[0]
    assert failed_event.component == SPEECH_LOG_COMPONENT
    assert failed_event.level == "warning"
    assert failed_event.outcome == "failed"
    assert failed_event.reason == "timeout"
    assert failed_event.duration_ms == 300
    assert failed_event.fields["ttfa_ms"] == 100
    assert failed_event.fields["duration_ms"] == 300
    assert failed_event.fields["audio_duration_ms"] == 1000
    assert failed_event.fields["rtf"] == pytest.approx(300 / 1000)
    assert failed_event.fields["chunk_count"] == 1
    assert failed_event.fields["bytes"] == 3
    assert failed_event.fields["reason"] == "timeout"
    assert "EXTERNAL_TTS_SECRET_523" not in stream.getvalue()


def test_speech_fixed_error_codes_are_preserved_and_raw_text_is_rejected(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    codes = [
        "invalid_audio",
        "audio_limit",
        "empty_audio",
        "empty_transcript",
        "invalid_response",
        "transport_error",
        "invalid_request",
        "unsupported_option",
        "unsupported_format",
        "not_configured",
        "response_too_large",
        "provider_unavailable",
        "compile_failed",
    ]
    for code in codes:
        tracker = TTSRequestTracker()
        tracker.failed(reason=code)
    raw = TTSRequestTracker()
    raw.failed(reason="RAW_PROVIDER_ERROR_SECRET_523")
    stt_raw = STTRequestTracker()
    stt_raw.failed(reason="ANOTHER_RAW_ERROR_SECRET_523")

    tts_failed = sink.find(event=TTS_REQUEST_FAILED)
    assert [event.reason for event in tts_failed] == [*codes, "operation_failed"]
    stt_failed = sink.find(event=STT_REQUEST_FAILED)
    assert [event.reason for event in stt_failed] == ["operation_failed"]
    assert "RAW_PROVIDER_ERROR_SECRET_523" not in stream.getvalue()
    assert "ANOTHER_RAW_ERROR_SECRET_523" not in stream.getvalue()


def test_voice_turn_summary_separates_all_four_timings_and_emits_once(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(1000.0)
    tracker = VoiceTurnTracker(turn_id="turn-ok-523", clock=clock)

    clock.advance_ms(100)
    tracker.mark_synth_started()
    clock.advance_ms(250)
    tracker.mark_first_audio()
    clock.advance_ms(150)
    tracker.mark_first_playback()
    clock.advance_ms(500)

    assert (
        tracker.finish(
            outcome="ok",
            playback_completed=True,
            chunks_played=4,
            chunks_total=4,
            audio_duration_ms=1200,
            played_audio_ms=1200,
            chunk_count=4,
            byte_count=4800,
        )
        is True
    )
    assert tracker.finish(outcome="ok", playback_completed=True) is False

    events = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(events) == 1
    event = events[0]
    assert event.component == SPEECH_LOG_COMPONENT
    assert event.outcome == "ok"
    assert event.reason is None
    assert event.duration_ms == 1000
    assert event.fields["request_to_first_playback_ms"] == 500
    assert event.fields["synth_to_first_audio_ms"] == 250
    assert event.fields["playback_wait_ms"] == 150
    assert event.fields["barge_in_to_stop_ms"] is None
    assert event.fields["chunk_count"] == 4
    assert event.fields["bytes"] == 4800
    assert event.fields["audio_duration_ms"] == 1200
    assert event.fields["reason"] is None

    # emit_once dedupes the same turn key even when called through the helper.
    assert (
        emit_voice_turn_summary(
            outcome="ok",
            playback_completed=True,
            dedup_key="voice.turn.summary:turn-ok-523",
        )
        is False
    )
    assert len(sink.find(event=VOICE_TURN_SUMMARY)) == 1


def test_voice_turn_summary_distinguishes_outcomes_and_never_marks_partial_ok(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture

    assert normalize_voice_turn_outcome("ok") is VoiceTurnOutcome.PARTIAL
    assert normalize_voice_turn_outcome(None) is VoiceTurnOutcome.PARTIAL
    assert (
        normalize_voice_turn_outcome("ok", playback_completed=True)
        is VoiceTurnOutcome.OK
    )
    assert (
        normalize_voice_turn_outcome("ok", playback_completed=False)
        is VoiceTurnOutcome.PARTIAL
    )
    assert (
        normalize_voice_turn_outcome(
            "ok",
            chunks_played=2,
            chunks_total=5,
        )
        is VoiceTurnOutcome.PARTIAL
    )
    assert (
        normalize_voice_turn_outcome(
            "ok",
            played_audio_ms=400,
            audio_duration_ms=1000,
        )
        is VoiceTurnOutcome.PARTIAL
    )
    assert (
        normalize_voice_turn_outcome("barge_in_unknown") is VoiceTurnOutcome.FAILED
    )

    emit_voice_turn_summary(
        outcome="ok",
        playback_completed=True,
        dedup_key="turn-ok",
    )
    emit_voice_turn_summary(
        outcome="ok",
        playback_completed=False,
        dedup_key="turn-partial-playback",
    )
    emit_voice_turn_summary(
        outcome="ok",
        chunks_played=2,
        chunks_total=5,
        dedup_key="turn-partial-chunks",
    )
    emit_voice_turn_summary(
        outcome="fallback",
        dedup_key="turn-fallback",
    )
    emit_voice_turn_summary(
        outcome="cancelled",
        barge_in_to_stop_ms=80,
        dedup_key="turn-cancelled",
    )
    emit_voice_turn_summary(
        outcome="failed",
        error=TimeoutError("SECRET_VOICE_ERROR_523"),
        dedup_key="turn-failed",
    )

    events = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(events) == 6
    assert [event.outcome for event in events] == [
        "ok",
        "partial",
        "partial",
        "fallback",
        "cancelled",
        "failed",
    ]
    assert events[0].reason is None
    assert events[1].reason == "partial_playback"
    assert events[2].reason == "partial_playback"
    assert events[3].reason == "text_fallback"
    assert events[4].reason == "cancelled"
    assert events[4].fields["barge_in_to_stop_ms"] == 80
    assert events[5].reason == "timeout"
    assert all(
        event.outcome != "ok" for event in events[1:3]
    )
    assert "SECRET_VOICE_ERROR_523" not in _stream.getvalue()

    # A barge-in tracker measures interruption-to-actual-stop separately.
    sink.clear()
    clock = FakeMonotonicClock(2000.0)
    tracker = VoiceTurnTracker(turn_id="turn-barge-in", clock=clock)
    tracker.mark_synth_started()
    clock.advance_ms(200)
    tracker.mark_first_audio()
    clock.advance_ms(100)
    tracker.mark_first_playback()
    clock.advance_ms(300)
    tracker.mark_barge_in()
    clock.advance_ms(80)
    tracker.mark_stopped()
    assert tracker.finish(barge_in=True) is True

    cancelled = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(cancelled) == 1
    event = cancelled[0]
    assert event.outcome == "cancelled"
    assert event.reason == "cancelled"
    assert event.fields["request_to_first_playback_ms"] == 300
    assert event.fields["synth_to_first_audio_ms"] == 200
    assert event.fields["playback_wait_ms"] == 100
    assert event.fields["barge_in_to_stop_ms"] == 80


def test_speech_instrumentation_never_logs_transcript_audio_or_speech_ir(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    transcript_secret = "SYNTHETIC_TRANSCRIPT_SECRET_523"
    lowercase_transcript_secret = transcript_secret.lower()
    binary_secret = b"\x00SYNTHETIC_BINARY_AUDIO_523\xff" * 8
    audio_secret_text = "SYNTHETIC_AUDIO_BYTES_523"
    base64_secret = base64.b64encode(binary_secret).decode("ascii")
    ir_secret = "SPEECH_IR_SECRET_TEXT_523"
    ir = _speech_ir(ir_secret)

    clock = FakeMonotonicClock(10.0)
    stt = STTRequestTracker(audio_duration_ms=1000, clock=clock)
    stt.started()
    stt.record_chunk(binary_secret)
    stt.record_chunk(base64_secret)
    clock.advance_ms(120)
    stt.finished(transcript=transcript_secret)

    stt_failure = STTRequestTracker(clock=clock)
    stt_failure.started()
    clock.advance_ms(30)
    stt_failure.failed(error=RuntimeError(f"{transcript_secret} {base64_secret}"))

    tts = TTSRequestTracker(audio_duration_ms=1000, clock=clock)
    tts.started()
    clock.advance_ms(90)
    tts.record_chunk(binary_secret)
    tts.record_chunk(base64_secret)
    clock.advance_ms(60)
    tts.finished(speech_ir=ir)

    tts_failure = TTSRequestTracker(clock=clock)
    tts_failure.started()
    clock.advance_ms(40)
    tts_failure.failed(error=RuntimeError(f"{ir_secret} {transcript_secret}"))

    voice = VoiceTurnTracker(turn_id="turn-privacy-523", clock=clock)
    clock.advance_ms(100)
    voice.finish(
        outcome="ok",
        playback_completed=True,
        speech_ir=ir,
        reason=lowercase_transcript_secret,
    )

    events = sink.events
    assert events
    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False) for event in events
    )
    output = stream.getvalue()
    for secret in (
        transcript_secret,
        lowercase_transcript_secret,
        base64_secret,
        audio_secret_text,
        ir_secret,
        "SYNTHETIC_BINARY_AUDIO_523",
    ):
        assert secret not in serialized
        assert secret not in output

    allowed_field_keys = {
        "duration_ms",
        "ttfa_ms",
        "audio_duration_ms",
        "rtf",
        "chunk_count",
        "bytes",
        "reason",
        "provider",
        "model",
        "config_version",
        "request_to_first_playback_ms",
        "synth_to_first_audio_ms",
        "playback_wait_ms",
        "barge_in_to_stop_ms",
    }
    for event in events:
        assert event.component == SPEECH_LOG_COMPONENT
        assert set(event.fields) <= allowed_field_keys
        assert "transcript" not in event.message
        assert "base64" not in event.message.lower()
        assert "speech_ir" not in event.message.lower()
        if event.reason is not None:
            assert event.reason != transcript_secret
            assert event.reason != lowercase_transcript_secret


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


class _SecretTTS:
    def __init__(self, audio: bytes) -> None:
        self.audio = audio
        self.requests: list[SpeechRequest] = []

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(
            voices=("alloy",),
            supports_style=False,
            supports_language=False,
            sample_rate=24000,
            audio_format="pcm_s16le",
        )

    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        self.requests.append(request)
        yield self.audio


def test_wired_stt_and_tts_paths_emit_structured_events_without_leaking(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    owner_id = uuid4()
    transcript_secret = "SYNTHETIC_WIRED_TRANSCRIPT_523"
    phrase_text = "SYNTHETIC_WIRED_PHRASE_523"
    audio_secret = b"SYNTHETIC_WIRED_AUDIO_523\x00\x01\x02" * 16
    base64_secret = base64.b64encode(audio_secret).decode("ascii")
    pcm = b"\x01\x00" * 2400

    # Real voice.py STT success path (generation mismatch stops before chat submit).
    stt_app = FastAPI()
    stt_app.state.auth = _Auth(owner_id)
    stt_app.state.voice_stt = MockSTTProvider(text=transcript_secret)
    stt_socket = _FakeVoiceSocket(stt_app)
    session = VoiceSession(cast(WebSocket, stt_socket), owner_id)
    session.generation = uuid4()
    asyncio.run(session.transcribe(uuid4(), pcm))

    # Real voice.py STT failure path.
    failing_app = FastAPI()
    failing_app.state.auth = _Auth(owner_id)
    failing_app.state.voice_stt = MockSTTProvider(failure="timeout")
    failing_socket = _FakeVoiceSocket(failing_app)
    failing_session = VoiceSession(cast(WebSocket, failing_socket), owner_id)
    failure_generation = uuid4()
    failing_session.generation = failure_generation
    asyncio.run(failing_session.transcribe(failure_generation, pcm))
    assert any(event["type"] == "voice.failed" for event in failing_socket.sent)

    # Real speech_pipeline.py TTS path.
    tts_app = FastAPI()
    tts = _SecretTTS(audio_secret)
    tts_app.state.voice_tts = tts
    snapshot = asyncio.run(
        snapshot_utterance(tts_app, owner_id, generation_id=uuid4())
    )
    phrase = plan_phrase(snapshot, phrase_text)
    plans: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    failures: list[str] = []

    async def emit_plan(payload: dict[str, Any]) -> None:
        plans.append(payload)

    async def emit_chunk(payload: dict[str, Any]) -> None:
        chunks.append(payload)

    async def emit_failure(code: str) -> None:
        failures.append(code)

    result = asyncio.run(
        PhraseSynthesizer(snapshot).synthesize(
            phrase,
            emit_plan=emit_plan,
            emit_chunk=emit_chunk,
            emit_failure=emit_failure,
        )
    )
    assert result == "ok"
    assert failures == []
    assert len(plans) == 1
    assert len(chunks) == 1
    assert [request.text for request in tts.requests] == [phrase_text]

    stt_started = sink.find(event=STT_REQUEST_STARTED)
    stt_finished = sink.find(event=STT_REQUEST_FINISHED)
    stt_failed = sink.find(event=STT_REQUEST_FAILED)
    assert len(stt_started) == 2
    assert len(stt_finished) == 1
    assert len(stt_failed) == 1

    finished = stt_finished[0]
    assert finished.component == SPEECH_LOG_COMPONENT
    assert finished.outcome == "ok"
    assert finished.fields["audio_duration_ms"] == 100
    assert finished.fields["chunk_count"] == 1
    assert finished.fields["bytes"] == len(pcm)
    assert finished.fields["rtf"] == pytest.approx(
        finished.fields["duration_ms"] / 100
    )
    assert finished.fields["reason"] is None

    failed = stt_failed[0]
    assert failed.component == SPEECH_LOG_COMPONENT
    assert failed.level == "warning"
    assert failed.outcome == "failed"
    assert failed.fields["reason"] == "timeout"
    assert failed.fields["bytes"] == len(pcm)

    tts_started = sink.find(event=TTS_REQUEST_STARTED)
    tts_first_audio = sink.find(event=TTS_REQUEST_FIRST_AUDIO)
    tts_finished = sink.find(event=TTS_REQUEST_FINISHED)
    assert len(tts_started) == 1
    assert len(tts_first_audio) == 1
    assert len(tts_finished) == 1

    first = tts_first_audio[0]
    assert first.component == SPEECH_LOG_COMPONENT
    assert first.outcome == "ok"
    assert first.fields["ttfa_ms"] == first.duration_ms
    assert first.fields["chunk_count"] == 1
    assert first.fields["bytes"] == len(audio_secret)
    assert first.fields["audio_duration_ms"] > 0
    assert first.fields["rtf"] == pytest.approx(
        first.fields["duration_ms"] / first.fields["audio_duration_ms"]
    )

    done = tts_finished[0]
    assert done.component == SPEECH_LOG_COMPONENT
    assert done.outcome == "ok"
    assert done.fields["ttfa_ms"] == first.fields["ttfa_ms"]
    assert done.fields["chunk_count"] == 1
    assert done.fields["bytes"] == len(audio_secret)
    assert done.fields["audio_duration_ms"] == round(
        len(audio_secret) / (24000 * 2) * 1000
    )
    assert done.fields["reason"] is None
    assert done.fields["provider"] == "injected"
    assert done.fields["model"] is None
    assert done.fields["config_version"] == 1
    assert finished.fields["provider"] == "injected"

    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False) for event in sink.events
    )
    output = stream.getvalue()
    for secret in (
        transcript_secret,
        phrase_text,
        base64_secret,
        "SYNTHETIC_WIRED_AUDIO_523",
    ):
        assert secret not in serialized
        assert secret not in output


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


class _BlockingTTS:
    def __init__(self, audio: bytes) -> None:
        self.audio = audio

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
        await asyncio.Event().wait()


class _FailingTTS:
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
        raise SpeechProviderError("invalid_request")
        yield b""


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


def test_voice_session_wired_turn_summary_emitted_once_on_normal_turn(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner_id = uuid4()
    generation = uuid4()
    turn_id = uuid4()
    app = FastAPI()
    app.state.auth = _Auth(owner_id)
    app.state.voice_stt = MockSTTProvider(text="안녕하세요")
    app.state.voice_tts = _SecretTTS(b"\x01\x00" * 2400)
    app.state.chat = _FakeChat(
        turn_id,
        [
            SimpleNamespace(
                seq=1,
                stream_id=turn_id,
                type="chat.voice",
                payload=SimpleNamespace(text="안녕하세요. "),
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
        _socket, session = await _commit_voice_session(app, owner_id, generation)
        assert session.task is not None
        await session.task

    asyncio.run(run())

    summaries = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(summaries) == 1
    event = summaries[0]
    assert event.component == SPEECH_LOG_COMPONENT
    assert event.outcome == "partial"
    assert event.reason == "partial_playback"
    assert event.fields["synth_to_first_audio_ms"] is not None


def test_voice_session_wired_turn_summary_emitted_once_on_barge_in(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner_id = uuid4()
    generation = uuid4()
    turn_id = uuid4()
    app = FastAPI()
    app.state.auth = _Auth(owner_id)
    app.state.voice_stt = MockSTTProvider(text="긴 응답")
    app.state.voice_tts = _BlockingTTS(b"\x01\x00" * 2400)
    app.state.chat = _FakeChat(
        turn_id,
        [
            SimpleNamespace(
                seq=1,
                stream_id=turn_id,
                type="chat.voice",
                payload=SimpleNamespace(text="긴 응답. "),
            ),
        ],
    )

    async def run() -> None:
        socket, session = await _commit_voice_session(app, owner_id, generation)
        task = session.task
        assert task is not None
        for _ in range(200):
            if any(frame["type"] == "speech.chunk" for frame in socket.sent):
                break
            await asyncio.sleep(0.005)
        else:
            raise AssertionError("speech.chunk was not emitted")
        await session.handle(_voice_frame("voice.cancel", generation, 3))
        assert task.done()

    asyncio.run(run())

    summaries = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(summaries) == 1
    event = summaries[0]
    assert event.outcome == "cancelled"
    assert event.reason == "cancelled"
    assert event.fields["barge_in_to_stop_ms"] is not None


def test_voice_session_wired_turn_summary_emitted_once_on_text_fallback(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    owner_id = uuid4()
    generation = uuid4()
    turn_id = uuid4()
    app = FastAPI()
    app.state.auth = _Auth(owner_id)
    app.state.voice_stt = MockSTTProvider(text="안녕하세요")
    app.state.voice_tts = _FailingTTS()
    app.state.chat = _FakeChat(
        turn_id,
        [
            SimpleNamespace(
                seq=1,
                stream_id=turn_id,
                type="chat.voice",
                payload=SimpleNamespace(text="안녕하세요. "),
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
        _socket, session = await _commit_voice_session(app, owner_id, generation)
        assert session.task is not None
        await session.task

    asyncio.run(run())

    summaries = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(summaries) == 1
    event = summaries[0]
    assert event.outcome == "fallback"
    assert event.reason == "invalid_request"

    tts_failed = sink.find(event=TTS_REQUEST_FAILED)
    assert len(tts_failed) == 1
    assert tts_failed[0].reason == "invalid_request"
    assert tts_failed[0].fields["audio_duration_ms"] > 0


def test_speech_trackers_record_only_allow_listed_provider_identifiers(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    clock = FakeMonotonicClock(5.0)
    stt = STTRequestTracker(
        audio_duration_ms=1000,
        clock=clock,
        provider="openai_compatible",
        model="whisper-1",
        config_version=4,
    )
    stt.started()
    clock.advance_ms(50)
    stt.record_chunk(b"\x00" * 20)
    stt.finished(transcript="TRANSCRIPT_SECRET_IDENT_523")

    tts = TTSRequestTracker(
        audio_duration_ms=500,
        clock=clock,
        provider="openai_compatible",
        model="tts-1",
        config_version="profile-v2",
    )
    tts.started()
    clock.advance_ms(25)
    tts.record_chunk(b"\x00" * 10)
    tts.finished()

    unsafe = TTSRequestTracker(
        provider="sk-SECRET_KEY_523 with space",
        model="모델-이름",
        config_version="x" * 300,
    )
    unsafe.started()
    unsafe.record_chunk(b"\x00" * 4)
    unsafe.finished()

    stt_finished = sink.find(event=STT_REQUEST_FINISHED)[0]
    assert stt_finished.fields["provider"] == "openai_compatible"
    assert stt_finished.fields["model"] == "whisper-1"
    assert stt_finished.fields["config_version"] == 4

    tts_started = sink.find(event=TTS_REQUEST_STARTED)
    assert len(tts_started) == 2
    assert tts_started[0].fields["provider"] == "openai_compatible"
    assert tts_started[0].fields["model"] == "tts-1"
    assert tts_started[0].fields["config_version"] == "profile-v2"
    assert tts_started[1].fields["provider"] is None
    assert tts_started[1].fields["model"] is None
    assert tts_started[1].fields["config_version"] is None

    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False) for event in sink.events
    )
    output = stream.getvalue()
    for secret in (
        "sk-SECRET_KEY_523",
        "모델-이름",
        "TRANSCRIPT_SECRET_IDENT_523",
    ):
        assert secret not in serialized
        assert secret not in output


def test_required_feature_failure_and_expression_loss_use_bounded_counts(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    owner_id = uuid4()
    phrase_text = "SYNTHETIC_REQUIRED_FEATURE_PHRASE_523"
    app = FastAPI()
    app.state.voice_tts = _SecretTTS(b"\x01\x00" * 240)
    snapshot = asyncio.run(
        snapshot_utterance(app, owner_id, generation_id=uuid4())
    )

    async def run(target_snapshot: Any) -> tuple[str, list[str]]:
        phrase = plan_phrase(target_snapshot, phrase_text)
        failures: list[str] = []

        async def emit_plan(payload: dict[str, Any]) -> None:
            del payload

        async def emit_chunk(payload: dict[str, Any]) -> None:
            del payload

        async def emit_failure(code: str) -> None:
            failures.append(code)

        result = await PhraseSynthesizer(target_snapshot).synthesize(
            phrase,
            emit_plan=emit_plan,
            emit_chunk=emit_chunk,
            emit_failure=emit_failure,
        )
        return result, failures

    result, failures = asyncio.run(run(snapshot))
    assert result == "ok"
    assert failures == []

    required_profile = snapshot.profile.model_copy(
        update={"required_features": ("style",)}
    )
    required_snapshot = replace(snapshot, profile=required_profile)
    result, failures = asyncio.run(run(required_snapshot))
    assert result == "failed"
    assert failures == ["required_feature_unsatisfied:style"]

    events = sink.find(event=SPEECH_EXPRESSION_LOSS)
    assert len(events) == 2
    success_event, failure_event = events
    expected_keys = {
        "applied",
        "approximate",
        "omitted",
        "required_feature_failed",
        "fallback_reason",
    }
    for event in events:
        assert event.component == SPEECH_LOG_COMPONENT
        assert set(event.fields) == expected_keys
        counts = [event.fields[key] for key in ("applied", "approximate", "omitted")]
        assert all(isinstance(value, int) and value >= 0 for value in counts)
        assert sum(counts) > 0

    assert success_event.outcome == "ok"
    assert success_event.fields["required_feature_failed"] is None
    assert success_event.fields["fallback_reason"] is None
    assert failure_event.outcome == "failed"
    assert (
        failure_event.fields["required_feature_failed"]
        == "required_feature_unsatisfied:style"
    )
    assert failure_event.fields["fallback_reason"] == "no_eligible_binding"
    assert failure_event.fields["omitted"] >= 1

    # The required-feature code survives as a safe reason on the turn summary.
    emit_voice_turn_summary(
        outcome="fallback",
        reason="required_feature_unsatisfied:style",
        dedup_key="required-feature-summary-523",
    )
    summaries = sink.find(event=VOICE_TURN_SUMMARY)
    assert len(summaries) == 1
    assert summaries[0].reason == "required_feature_unsatisfied:style"

    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False) for event in sink.events
    )
    output = stream.getvalue()
    assert phrase_text not in serialized
    assert phrase_text not in output
