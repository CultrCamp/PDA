"""Speech performance and error instrumentation (LOG-35, spec §15).

This module records STT and TTS request metrics and a voice-turn terminal
summary through ``pda_logging`` using ``component="speech"``. It only observes
monotonic timings, byte/chunk counts and stable outcome/reason codes.

Privacy invariant: transcript text, audio binary, Base64 audio, full Speech IR
and other sensitive content are never recorded. Chunk helpers accept content
only to derive its length; transcript/Speech IR parameters are accepted only so
callers cannot accidentally attach them to an event and are ignored.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pda_logging import LogLevel, TraceCarrier, emit, emit_once
from pda_logging.redaction import SAFE_ERROR_CODES, classify_exception
from pda_logging.timing import Clock, elapsed_ms

__all__ = [
    "SPEECH_EXPRESSION_LOSS",
    "SPEECH_LOG_COMPONENT",
    "STT_REQUEST_FAILED",
    "STT_REQUEST_FINISHED",
    "STT_REQUEST_STARTED",
    "TTS_REQUEST_FAILED",
    "TTS_REQUEST_FINISHED",
    "TTS_REQUEST_FIRST_AUDIO",
    "TTS_REQUEST_STARTED",
    "VOICE_TURN_SUMMARY",
    "ClientPlaybackFeedback",
    "PlaybackFeedbackValidation",
    "STTRequestTracker",
    "TTSRequestTracker",
    "VoiceTurnOutcome",
    "VoiceTurnTracker",
    "compute_rtf",
    "emit_expression_loss",
    "emit_stt_failed",
    "emit_stt_finished",
    "emit_stt_started",
    "emit_tts_failed",
    "emit_tts_finished",
    "emit_tts_first_audio",
    "emit_tts_started",
    "emit_voice_turn_summary",
    "normalize_voice_turn_outcome",
    "validate_playback_feedback",
]

SPEECH_LOG_COMPONENT = "speech"

STT_REQUEST_STARTED = "stt.request.started"
STT_REQUEST_FINISHED = "stt.request.finished"
STT_REQUEST_FAILED = "stt.request.failed"

TTS_REQUEST_STARTED = "tts.request.started"
TTS_REQUEST_FIRST_AUDIO = "tts.request.first_audio"
TTS_REQUEST_FINISHED = "tts.request.finished"
TTS_REQUEST_FAILED = "tts.request.failed"

SPEECH_EXPRESSION_LOSS = "speech.expression.loss"

VOICE_TURN_SUMMARY = "voice.turn.summary"

type TraceLike = Mapping[str, Any] | TraceCarrier | None
type ChunkLike = bytes | bytearray | memoryview | str

_SPEECH_REASON_CODES: frozenset[str] = SAFE_ERROR_CODES | frozenset(
    {
        "text_fallback",
        "partial_playback",
        "barge_in",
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
        "tts_unavailable",
        "no_bindings",
        "all_bindings_failed",
        "no_eligible_binding",
        "profile_version_mismatch",
    }
)

_REQUIRED_FEATURE_PREFIX = "required_feature_unsatisfied:"
_REQUIRED_FEATURE_NAMES: frozenset[str] = frozenset(
    {
        "language",
        "rate",
        "pitch",
        "volume",
        "breathiness",
        "pause",
        "vocalization",
        "emotion",
        "emotion_intensity",
        "style",
        "segment_emotion",
    }
)
_IDENTIFIER_MAX_LENGTH = 128
_IDENTIFIER_CHARS: frozenset[str] = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:/+@-"
)


def _safe_identifier(value: object) -> str | None:
    """Bound provider/model identifiers to a safe ASCII charset and length."""

    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > _IDENTIFIER_MAX_LENGTH:
        return None
    if any(char not in _IDENTIFIER_CHARS for char in text):
        return None
    return text


def _safe_config_version(value: object) -> int | str | None:
    """Accept a non-negative version number or a bounded identifier only."""

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    return _safe_identifier(value)


def _safe_required_feature_code(value: object) -> str | None:
    """Accept only the allow-listed ``required_feature_unsatisfied:<feature>`` code."""

    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith(_REQUIRED_FEATURE_PREFIX):
        return None
    feature = text[len(_REQUIRED_FEATURE_PREFIX) :]
    if feature not in _REQUIRED_FEATURE_NAMES:
        return None
    return text


class VoiceTurnOutcome(StrEnum):
    """Terminal outcome of one voice turn."""

    OK = "ok"
    PARTIAL = "partial"
    FALLBACK = "fallback"
    CANCELLED = "cancelled"
    FAILED = "failed"


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True, slots=True)
class ClientPlaybackFeedback:
    """Validated client-reported playback feedback.

    Client-reported values are kept separate from server-measured values and
    are never allowed to overwrite them. ``generation`` is the server turn
    generation counter the feedback refers to.
    """

    generation: int
    playback_started_ms: int | None = None
    playback_completed: bool = False
    played_chunks: int = 0
    expected_chunks: int | None = None
    barge_in_stopped_ms: int | None = None
    late_chunks_dropped: int = 0

    def __post_init__(self) -> None:
        if not _is_plain_int(self.generation):
            raise TypeError("invalid_generation")
        if self.generation < 0:
            raise ValueError("invalid_generation")
        if self.playback_started_ms is not None:
            if not _is_plain_int(self.playback_started_ms):
                raise TypeError("invalid_playback_started_ms")
            if self.playback_started_ms < 0:
                raise ValueError("invalid_playback_started_ms")
        if not isinstance(self.playback_completed, bool):
            raise TypeError("invalid_playback_completed")
        if not _is_plain_int(self.played_chunks):
            raise TypeError("invalid_played_chunks")
        if self.played_chunks < 0:
            raise ValueError("invalid_played_chunks")
        if self.expected_chunks is not None:
            if not _is_plain_int(self.expected_chunks):
                raise TypeError("invalid_expected_chunks")
            if self.expected_chunks < 0:
                raise ValueError("invalid_expected_chunks")
        if self.barge_in_stopped_ms is not None:
            if not _is_plain_int(self.barge_in_stopped_ms):
                raise TypeError("invalid_barge_in_stopped_ms")
            if self.barge_in_stopped_ms < 0:
                raise ValueError("invalid_barge_in_stopped_ms")
        if not _is_plain_int(self.late_chunks_dropped):
            raise TypeError("invalid_late_chunks_dropped")
        if self.late_chunks_dropped < 0:
            raise ValueError("invalid_late_chunks_dropped")

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> ClientPlaybackFeedback:
        """Parse and validate one client feedback payload."""

        if not isinstance(payload, Mapping):
            raise TypeError("invalid_feedback")
        allowed = {
            "generation",
            "playback_started_ms",
            "playback_completed",
            "played_chunks",
            "expected_chunks",
            "barge_in_stopped_ms",
            "late_chunks_dropped",
        }
        if set(payload) - allowed:
            raise ValueError("invalid_feedback")
        try:
            return cls(
                generation=payload["generation"],
                playback_started_ms=payload.get("playback_started_ms"),
                playback_completed=payload["playback_completed"],
                played_chunks=payload["played_chunks"],
                expected_chunks=payload.get("expected_chunks"),
                barge_in_stopped_ms=payload.get("barge_in_stopped_ms"),
                late_chunks_dropped=payload.get("late_chunks_dropped", 0),
            )
        except KeyError as exc:
            raise ValueError("invalid_feedback") from exc


@dataclass(frozen=True, slots=True)
class PlaybackFeedbackValidation:
    """Validation result of client feedback against server-received metrics."""

    client_playback_completed: bool | None
    client_played_chunks: int | None
    client_feedback_valid: bool
    feedback_mismatch_reason: str | None


def validate_playback_feedback(
    feedback: ClientPlaybackFeedback | None,
    *,
    server_chunks_sent: int,
    expected_generation: int | None = None,
    feedback_invalid: bool = False,
) -> PlaybackFeedbackValidation:
    """Validate client feedback without replacing server-measured metrics.

    The server always keeps its own ``server_chunks_sent`` and synthesis
    timing. Client feedback is only accepted as complete evidence when it is
    structurally valid, refers to the current generation, reports completion
    and accounts for at least every chunk the server sent.
    """

    server_chunks = _coerce_non_negative_int(server_chunks_sent)
    if feedback is None:
        reason = "feedback_invalid" if feedback_invalid else "feedback_missing"
        return PlaybackFeedbackValidation(
            client_playback_completed=None,
            client_played_chunks=None,
            client_feedback_valid=False,
            feedback_mismatch_reason=reason,
        )
    reason: str | None = None
    if feedback_invalid:
        reason = "feedback_invalid"
    elif (
        expected_generation is not None
        and feedback.generation != expected_generation
    ):
        reason = "generation_mismatch"
    elif feedback.played_chunks < server_chunks:
        reason = "chunks_shortfall"
    elif feedback.played_chunks > server_chunks:
        reason = "chunks_excess"
    elif (
        feedback.expected_chunks is not None
        and feedback.expected_chunks < server_chunks
    ):
        reason = "expected_chunks_mismatch"
    elif (
        feedback.expected_chunks is not None
        and feedback.played_chunks > feedback.expected_chunks
    ):
        reason = "played_exceeds_expected"
    return PlaybackFeedbackValidation(
        client_playback_completed=feedback.playback_completed,
        client_played_chunks=feedback.played_chunks,
        client_feedback_valid=reason is None,
        feedback_mismatch_reason=reason,
    )


def _playback_validation(
    *,
    client_feedback: ClientPlaybackFeedback | None,
    feedback_invalid: bool,
    server_chunks_sent: int | None,
    generation: int | None,
) -> PlaybackFeedbackValidation | None:
    if (
        client_feedback is None
        and not feedback_invalid
        and server_chunks_sent is None
    ):
        return None
    return validate_playback_feedback(
        client_feedback,
        server_chunks_sent=0 if server_chunks_sent is None else server_chunks_sent,
        expected_generation=generation,
        feedback_invalid=feedback_invalid,
    )


def _coerce_non_negative_int(value: object, *, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(0, value)


def _coerce_optional_non_negative_int(value: object) -> int | None:
    if value is None or isinstance(value, bool) or not isinstance(value, int):
        return None
    return max(0, value)


def _coerce_audio_duration_ms(value: object) -> int | None:
    if value is None or isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def _safe_reason(reason: str | None, *, default: str | None = None) -> str | None:
    if reason is None:
        return default
    if not isinstance(reason, str):
        return "operation_failed"
    if reason in _SPEECH_REASON_CODES:
        return reason
    required = _safe_required_feature_code(reason)
    if required is not None:
        return required
    return "operation_failed"


def _failure_reason(
    error: BaseException | None,
    reason: str | None,
) -> str:
    if isinstance(error, BaseException):
        try:
            _, code = classify_exception(error)
        except Exception:  # noqa: BLE001 - classification must never break speech
            return "internal_error"
        return code
    if reason is not None:
        return _safe_reason(reason, default="operation_failed") or "operation_failed"
    return "operation_failed"


def _chunk_size(chunk: ChunkLike | None, byte_count: int | None) -> int:
    if byte_count is not None:
        return _coerce_non_negative_int(byte_count)
    if chunk is None:
        return 0
    return len(chunk)


def compute_rtf(
    duration_ms: int | None,
    audio_duration_ms: int | None,
) -> float | None:
    """Return ``duration_ms / audio_duration_ms`` when audio duration is positive."""

    if duration_ms is None or audio_duration_ms is None:
        return None
    if duration_ms < 0 or audio_duration_ms <= 0:
        return None
    return duration_ms / audio_duration_ms


def _stt_fields(
    *,
    duration_ms: int | None,
    audio_duration_ms: int | None,
    chunk_count: int,
    byte_count: int,
    reason: str | None,
    provider: str | None = None,
    model: str | None = None,
    config_version: int | str | None = None,
) -> dict[str, Any]:
    return {
        "duration_ms": duration_ms,
        "audio_duration_ms": audio_duration_ms,
        "rtf": compute_rtf(duration_ms, audio_duration_ms),
        "chunk_count": _coerce_non_negative_int(chunk_count),
        "bytes": _coerce_non_negative_int(byte_count),
        "reason": reason,
        "provider": _safe_identifier(provider),
        "model": _safe_identifier(model),
        "config_version": _safe_config_version(config_version),
    }


def _tts_fields(
    *,
    ttfa_ms: int | None,
    duration_ms: int | None,
    audio_duration_ms: int | None,
    chunk_count: int,
    byte_count: int,
    reason: str | None,
    provider: str | None = None,
    model: str | None = None,
    config_version: int | str | None = None,
) -> dict[str, Any]:
    return {
        "ttfa_ms": ttfa_ms,
        "duration_ms": duration_ms,
        "audio_duration_ms": audio_duration_ms,
        "rtf": compute_rtf(duration_ms, audio_duration_ms),
        "chunk_count": _coerce_non_negative_int(chunk_count),
        "bytes": _coerce_non_negative_int(byte_count),
        "reason": reason,
        "provider": _safe_identifier(provider),
        "model": _safe_identifier(model),
        "config_version": _safe_config_version(config_version),
    }


def emit_stt_started(
    *,
    audio_duration_ms: int | None = None,
    chunk_count: int = 0,
    byte_count: int = 0,
    provider: str | None = None,
    model: str | None = None,
    config_version: int | str | None = None,
    trace: TraceLike = None,
) -> bool:
    """Emit ``stt.request.started`` for one transcription request."""

    audio = _coerce_audio_duration_ms(audio_duration_ms)
    return emit(
        SPEECH_LOG_COMPONENT,
        STT_REQUEST_STARTED,
        level=LogLevel.INFO,
        message="stt request started",
        outcome="ok",
        reason=None,
        duration_ms=None,
        fields=_stt_fields(
            duration_ms=None,
            audio_duration_ms=audio,
            chunk_count=chunk_count,
            byte_count=byte_count,
            reason=None,
            provider=provider,
            model=model,
            config_version=config_version,
        ),
        trace=trace,
    )


def emit_stt_finished(
    *,
    duration_ms: int,
    audio_duration_ms: int | None = None,
    chunk_count: int = 0,
    byte_count: int = 0,
    provider: str | None = None,
    model: str | None = None,
    config_version: int | str | None = None,
    trace: TraceLike = None,
) -> bool:
    """Emit ``stt.request.finished`` with monotonic duration and RTF."""

    duration = _coerce_non_negative_int(duration_ms)
    audio = _coerce_audio_duration_ms(audio_duration_ms)
    return emit(
        SPEECH_LOG_COMPONENT,
        STT_REQUEST_FINISHED,
        level=LogLevel.INFO,
        message="stt request finished",
        outcome="ok",
        reason=None,
        duration_ms=duration,
        fields=_stt_fields(
            duration_ms=duration,
            audio_duration_ms=audio,
            chunk_count=chunk_count,
            byte_count=byte_count,
            reason=None,
            provider=provider,
            model=model,
            config_version=config_version,
        ),
        trace=trace,
    )


def emit_stt_failed(
    *,
    duration_ms: int,
    audio_duration_ms: int | None = None,
    chunk_count: int = 0,
    byte_count: int = 0,
    error: BaseException | None = None,
    reason: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    config_version: int | str | None = None,
    trace: TraceLike = None,
) -> bool:
    """Emit ``stt.request.failed`` with a safe reason code only."""

    duration = _coerce_non_negative_int(duration_ms)
    audio = _coerce_audio_duration_ms(audio_duration_ms)
    safe_reason = _failure_reason(error, reason)
    return emit(
        SPEECH_LOG_COMPONENT,
        STT_REQUEST_FAILED,
        level=LogLevel.WARNING,
        message="stt request failed",
        outcome="failed",
        reason=safe_reason,
        duration_ms=duration,
        fields=_stt_fields(
            duration_ms=duration,
            audio_duration_ms=audio,
            chunk_count=chunk_count,
            byte_count=byte_count,
            reason=safe_reason,
            provider=provider,
            model=model,
            config_version=config_version,
        ),
        trace=trace,
    )


def emit_tts_started(
    *,
    audio_duration_ms: int | None = None,
    provider: str | None = None,
    model: str | None = None,
    config_version: int | str | None = None,
    trace: TraceLike = None,
) -> bool:
    """Emit ``tts.request.started`` for one synthesis request."""

    audio = _coerce_audio_duration_ms(audio_duration_ms)
    return emit(
        SPEECH_LOG_COMPONENT,
        TTS_REQUEST_STARTED,
        level=LogLevel.INFO,
        message="tts request started",
        outcome="ok",
        reason=None,
        duration_ms=None,
        fields=_tts_fields(
            ttfa_ms=None,
            duration_ms=None,
            audio_duration_ms=audio,
            chunk_count=0,
            byte_count=0,
            reason=None,
            provider=provider,
            model=model,
            config_version=config_version,
        ),
        trace=trace,
    )


def emit_tts_first_audio(
    *,
    ttfa_ms: int,
    audio_duration_ms: int | None = None,
    chunk_count: int = 1,
    byte_count: int = 0,
    provider: str | None = None,
    model: str | None = None,
    config_version: int | str | None = None,
    trace: TraceLike = None,
) -> bool:
    """Emit ``tts.request.first_audio`` with monotonic TTFA."""

    ttfa = _coerce_non_negative_int(ttfa_ms)
    audio = _coerce_audio_duration_ms(audio_duration_ms)
    return emit(
        SPEECH_LOG_COMPONENT,
        TTS_REQUEST_FIRST_AUDIO,
        level=LogLevel.INFO,
        message="tts first audio ready",
        outcome="ok",
        reason=None,
        duration_ms=ttfa,
        fields=_tts_fields(
            ttfa_ms=ttfa,
            duration_ms=ttfa,
            audio_duration_ms=audio,
            chunk_count=chunk_count,
            byte_count=byte_count,
            reason=None,
            provider=provider,
            model=model,
            config_version=config_version,
        ),
        trace=trace,
    )


def emit_tts_finished(
    *,
    duration_ms: int,
    ttfa_ms: int | None = None,
    audio_duration_ms: int | None = None,
    chunk_count: int = 0,
    byte_count: int = 0,
    provider: str | None = None,
    model: str | None = None,
    config_version: int | str | None = None,
    trace: TraceLike = None,
) -> bool:
    """Emit ``tts.request.finished`` with TTFA, monotonic duration and RTF."""

    duration = _coerce_non_negative_int(duration_ms)
    ttfa = _coerce_optional_non_negative_int(ttfa_ms)
    audio = _coerce_audio_duration_ms(audio_duration_ms)
    return emit(
        SPEECH_LOG_COMPONENT,
        TTS_REQUEST_FINISHED,
        level=LogLevel.INFO,
        message="tts request finished",
        outcome="ok",
        reason=None,
        duration_ms=duration,
        fields=_tts_fields(
            ttfa_ms=ttfa,
            duration_ms=duration,
            audio_duration_ms=audio,
            chunk_count=chunk_count,
            byte_count=byte_count,
            reason=None,
            provider=provider,
            model=model,
            config_version=config_version,
        ),
        trace=trace,
    )


def emit_tts_failed(
    *,
    duration_ms: int,
    ttfa_ms: int | None = None,
    audio_duration_ms: int | None = None,
    chunk_count: int = 0,
    byte_count: int = 0,
    error: BaseException | None = None,
    reason: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    config_version: int | str | None = None,
    trace: TraceLike = None,
) -> bool:
    """Emit ``tts.request.failed`` with a safe reason code only."""

    duration = _coerce_non_negative_int(duration_ms)
    ttfa = _coerce_optional_non_negative_int(ttfa_ms)
    audio = _coerce_audio_duration_ms(audio_duration_ms)
    safe_reason = _failure_reason(error, reason)
    return emit(
        SPEECH_LOG_COMPONENT,
        TTS_REQUEST_FAILED,
        level=LogLevel.WARNING,
        message="tts request failed",
        outcome="failed",
        reason=safe_reason,
        duration_ms=duration,
        fields=_tts_fields(
            ttfa_ms=ttfa,
            duration_ms=duration,
            audio_duration_ms=audio,
            chunk_count=chunk_count,
            byte_count=byte_count,
            reason=safe_reason,
            provider=provider,
            model=model,
            config_version=config_version,
        ),
        trace=trace,
    )


def emit_expression_loss(
    *,
    applied: int = 0,
    approximate: int = 0,
    omitted: int = 0,
    required_feature_failed: str | None = None,
    fallback_reason: str | None = None,
    trace: TraceLike = None,
) -> bool:
    """Emit ``speech.expression.loss`` with bounded counts and safe codes only."""

    required = _safe_required_feature_code(required_feature_failed)
    fallback = _safe_reason(fallback_reason, default=None)
    if required is not None:
        outcome = "failed"
    elif fallback is not None:
        outcome = "fallback"
    else:
        outcome = "ok"
    level = LogLevel.INFO if outcome == "ok" else LogLevel.WARNING
    return emit(
        SPEECH_LOG_COMPONENT,
        SPEECH_EXPRESSION_LOSS,
        level=level,
        message="speech expression loss",
        outcome=outcome,
        reason=required or fallback,
        duration_ms=None,
        fields={
            "applied": _coerce_non_negative_int(applied),
            "approximate": _coerce_non_negative_int(approximate),
            "omitted": _coerce_non_negative_int(omitted),
            "required_feature_failed": required,
            "fallback_reason": fallback,
        },
        trace=trace,
    )


class STTRequestTracker:
    """Track one STT request with monotonic timing and safe metrics.

    Content passed to :meth:`record_chunk` or :meth:`finished` is never logged:
    chunks contribute only their length and the transcript is ignored.
    """

    def __init__(
        self,
        *,
        audio_duration_ms: int | None = None,
        chunk_count: int = 0,
        byte_count: int = 0,
        provider: str | None = None,
        model: str | None = None,
        config_version: int | str | None = None,
        clock: Clock = time.monotonic,
        trace: TraceLike = None,
    ) -> None:
        self._clock = clock
        self._started_at = clock()
        self._audio_duration_ms = _coerce_audio_duration_ms(audio_duration_ms)
        self._chunk_count = _coerce_non_negative_int(chunk_count)
        self._byte_count = _coerce_non_negative_int(byte_count)
        self._provider = _safe_identifier(provider)
        self._model = _safe_identifier(model)
        self._config_version = _safe_config_version(config_version)
        self._trace = trace
        self._started = False
        self._terminal = False

    @property
    def elapsed_ms(self) -> int:
        return elapsed_ms(self._started_at, self._clock())

    @property
    def chunk_count(self) -> int:
        return self._chunk_count

    @property
    def byte_count(self) -> int:
        return self._byte_count

    @property
    def audio_duration_ms(self) -> int | None:
        return self._audio_duration_ms

    def set_identifiers(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        config_version: int | str | None = None,
    ) -> None:
        """Attach allow-listed provider identifiers resolved after start."""

        self._provider = _safe_identifier(provider)
        self._model = _safe_identifier(model)
        self._config_version = _safe_config_version(config_version)

    def started(self) -> bool:
        if self._started or self._terminal:
            return False
        self._started = True
        return emit_stt_started(
            audio_duration_ms=self._audio_duration_ms,
            chunk_count=self._chunk_count,
            byte_count=self._byte_count,
            provider=self._provider,
            model=self._model,
            config_version=self._config_version,
            trace=self._trace,
        )

    def record_chunk(
        self,
        chunk: ChunkLike | None = None,
        *,
        byte_count: int | None = None,
    ) -> None:
        """Count one audio chunk; only its length is retained."""

        self._chunk_count += 1
        self._byte_count += _chunk_size(chunk, byte_count)

    def _ensure_started(self) -> None:
        if not self._started:
            self.started()

    def finished(self, transcript: str | None = None) -> bool:
        """Emit ``stt.request.finished``; ``transcript`` is ignored."""

        del transcript
        if self._terminal:
            return False
        self._ensure_started()
        self._terminal = True
        return emit_stt_finished(
            duration_ms=self.elapsed_ms,
            audio_duration_ms=self._audio_duration_ms,
            chunk_count=self._chunk_count,
            byte_count=self._byte_count,
            provider=self._provider,
            model=self._model,
            config_version=self._config_version,
            trace=self._trace,
        )

    def failed(
        self,
        error: BaseException | None = None,
        *,
        reason: str | None = None,
    ) -> bool:
        """Emit ``stt.request.failed`` with a safe reason code."""

        if self._terminal:
            return False
        self._ensure_started()
        self._terminal = True
        return emit_stt_failed(
            duration_ms=self.elapsed_ms,
            audio_duration_ms=self._audio_duration_ms,
            chunk_count=self._chunk_count,
            byte_count=self._byte_count,
            error=error,
            reason=reason,
            provider=self._provider,
            model=self._model,
            config_version=self._config_version,
            trace=self._trace,
        )


class TTSRequestTracker:
    """Track one TTS request with monotonic TTFA/duration and safe metrics.

    Audio chunks passed to :meth:`record_chunk` or :meth:`first_audio` are
    counted by length only and never logged. ``speech_ir`` passed to
    :meth:`finished` is ignored.
    """

    def __init__(
        self,
        *,
        audio_duration_ms: int | None = None,
        provider: str | None = None,
        model: str | None = None,
        config_version: int | str | None = None,
        clock: Clock = time.monotonic,
        trace: TraceLike = None,
    ) -> None:
        self._clock = clock
        self._started_at = clock()
        self._audio_duration_ms = _coerce_audio_duration_ms(audio_duration_ms)
        self._provider = _safe_identifier(provider)
        self._model = _safe_identifier(model)
        self._config_version = _safe_config_version(config_version)
        self._trace = trace
        self._chunk_count = 0
        self._byte_count = 0
        self._first_audio_at: float | None = None
        self._ttfa_ms: int | None = None
        self._started = False
        self._terminal = False

    def set_identifiers(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        config_version: int | str | None = None,
    ) -> None:
        """Attach allow-listed provider identifiers resolved after start."""

        self._provider = _safe_identifier(provider)
        self._model = _safe_identifier(model)
        self._config_version = _safe_config_version(config_version)

    @property
    def elapsed_ms(self) -> int:
        return elapsed_ms(self._started_at, self._clock())

    @property
    def ttfa_ms(self) -> int | None:
        return self._ttfa_ms

    @property
    def chunk_count(self) -> int:
        return self._chunk_count

    @property
    def byte_count(self) -> int:
        return self._byte_count

    @property
    def audio_duration_ms(self) -> int | None:
        return self._audio_duration_ms

    def set_audio_duration_ms(self, audio_duration_ms: int | None) -> None:
        """Replace the estimated duration with the actual emitted audio duration."""

        self._audio_duration_ms = _coerce_audio_duration_ms(audio_duration_ms)

    def started(self) -> bool:
        if self._started or self._terminal:
            return False
        self._started = True
        return emit_tts_started(
            audio_duration_ms=self._audio_duration_ms,
            provider=self._provider,
            model=self._model,
            config_version=self._config_version,
            trace=self._trace,
        )

    def _ensure_started(self) -> None:
        if not self._started:
            self.started()

    def _emit_first_audio(self) -> bool:
        self._first_audio_at = self._clock()
        self._ttfa_ms = elapsed_ms(self._started_at, self._first_audio_at)
        self._ensure_started()
        return emit_tts_first_audio(
            ttfa_ms=self._ttfa_ms,
            audio_duration_ms=self._audio_duration_ms,
            chunk_count=self._chunk_count,
            byte_count=self._byte_count,
            provider=self._provider,
            model=self._model,
            config_version=self._config_version,
            trace=self._trace,
        )

    def record_chunk(
        self,
        chunk: ChunkLike | None = None,
        *,
        byte_count: int | None = None,
    ) -> bool:
        """Count one audio chunk and emit ``tts.request.first_audio`` once.

        Returns ``True`` when this call emitted the first-audio event.
        """

        self._chunk_count += 1
        size = _chunk_size(chunk, byte_count)
        self._byte_count += size
        if self._first_audio_at is None and size > 0:
            return self._emit_first_audio()
        return False

    def first_audio(
        self,
        chunk: ChunkLike | None = None,
        *,
        byte_count: int | None = None,
    ) -> bool:
        """Mark the first playable audio chunk and emit once."""

        if self._first_audio_at is not None:
            return False
        if (
            (chunk is not None or byte_count is not None)
            and _chunk_size(chunk, byte_count) > 0
        ):
            return self.record_chunk(chunk, byte_count=byte_count)
        return self._emit_first_audio()

    def finished(self, *, speech_ir: object | None = None) -> bool:
        """Emit ``tts.request.finished``; ``speech_ir`` is ignored."""

        del speech_ir
        if self._terminal:
            return False
        self._ensure_started()
        self._terminal = True
        return emit_tts_finished(
            duration_ms=self.elapsed_ms,
            ttfa_ms=self._ttfa_ms,
            audio_duration_ms=self._audio_duration_ms,
            chunk_count=self._chunk_count,
            byte_count=self._byte_count,
            provider=self._provider,
            model=self._model,
            config_version=self._config_version,
            trace=self._trace,
        )

    def failed(
        self,
        error: BaseException | None = None,
        *,
        reason: str | None = None,
    ) -> bool:
        """Emit ``tts.request.failed`` with a safe reason code."""

        if self._terminal:
            return False
        self._ensure_started()
        self._terminal = True
        return emit_tts_failed(
            duration_ms=self.elapsed_ms,
            ttfa_ms=self._ttfa_ms,
            audio_duration_ms=self._audio_duration_ms,
            chunk_count=self._chunk_count,
            byte_count=self._byte_count,
            error=error,
            reason=reason,
            provider=self._provider,
            model=self._model,
            config_version=self._config_version,
            trace=self._trace,
        )


def normalize_voice_turn_outcome(
    outcome: VoiceTurnOutcome | str | None = None,
    *,
    playback_completed: bool | None = None,
    chunks_played: int | None = None,
    chunks_total: int | None = None,
    played_audio_ms: int | None = None,
    audio_duration_ms: int | None = None,
    barge_in: bool = False,
    text_fallback: bool = False,
    failed: bool = False,
    client_playback_completed: bool | None = None,
    client_played_chunks: int | None = None,
    server_chunks_sent: int | None = None,
    client_feedback_valid: bool | None = None,
) -> VoiceTurnOutcome:
    """Resolve the terminal voice-turn outcome without ever marking partial as ok.

    Precedence: ``failed`` > ``cancelled`` (barge-in/interruption) >
    ``fallback`` (text fallback) > explicit ``partial`` > ``ok`` only when the
    supplied playback evidence shows full playback. Missing or incomplete
    playback evidence, invalid client feedback, or fewer client-played chunks
    than server-sent chunks downgrade ``ok`` to ``partial``.
    """

    raw = outcome.value if isinstance(outcome, VoiceTurnOutcome) else outcome
    if failed or raw == VoiceTurnOutcome.FAILED.value:
        return VoiceTurnOutcome.FAILED
    if barge_in or raw == VoiceTurnOutcome.CANCELLED.value:
        return VoiceTurnOutcome.CANCELLED
    if text_fallback or raw == VoiceTurnOutcome.FALLBACK.value:
        return VoiceTurnOutcome.FALLBACK
    if raw == VoiceTurnOutcome.PARTIAL.value:
        return VoiceTurnOutcome.PARTIAL
    if raw is not None and raw != VoiceTurnOutcome.OK.value:
        return VoiceTurnOutcome.FAILED

    if playback_completed is not None:
        full_playback = bool(playback_completed)
    elif client_playback_completed is not None:
        full_playback = bool(client_playback_completed)
    else:
        full_playback = False
    if client_playback_completed is not None and not client_playback_completed:
        full_playback = False
    if client_feedback_valid is not None and not client_feedback_valid:
        full_playback = False
    if (
        chunks_played is not None
        and chunks_total is not None
        and _coerce_non_negative_int(chunks_played)
        < _coerce_non_negative_int(chunks_total)
    ):
        full_playback = False
    if (
        client_played_chunks is not None
        and server_chunks_sent is not None
        and _coerce_non_negative_int(client_played_chunks)
        < _coerce_non_negative_int(server_chunks_sent)
    ):
        full_playback = False
    if (
        played_audio_ms is not None
        and audio_duration_ms is not None
        and audio_duration_ms > 0
        and _coerce_non_negative_int(played_audio_ms)
        < _coerce_non_negative_int(audio_duration_ms)
    ):
        full_playback = False
    return VoiceTurnOutcome.OK if full_playback else VoiceTurnOutcome.PARTIAL


def emit_voice_turn_summary(
    *,
    outcome: VoiceTurnOutcome | str | None = None,
    playback_completed: bool | None = None,
    chunks_played: int | None = None,
    chunks_total: int | None = None,
    played_audio_ms: int | None = None,
    barge_in: bool = False,
    text_fallback: bool = False,
    failed: bool = False,
    error: BaseException | None = None,
    reason: str | None = None,
    request_to_first_playback_ms: int | None = None,
    synth_to_first_audio_ms: int | None = None,
    playback_wait_ms: int | None = None,
    barge_in_to_stop_ms: int | None = None,
    duration_ms: int | None = None,
    chunk_count: int = 0,
    byte_count: int = 0,
    audio_duration_ms: int | None = None,
    client_feedback: ClientPlaybackFeedback | None = None,
    feedback_invalid: bool = False,
    server_chunks_sent: int | None = None,
    generation: int | None = None,
    late_chunks_dropped: int = 0,
    late_expression_dropped: int = 0,
    dedup_key: str | None = None,
    trace: TraceLike = None,
) -> bool:
    """Emit one terminal voice-turn summary through ``emit_once``.

    Client playback feedback is validated against server-received metrics and
    recorded alongside them; it never overwrites server-measured values.
    """

    validation = _playback_validation(
        client_feedback=client_feedback,
        feedback_invalid=feedback_invalid,
        server_chunks_sent=server_chunks_sent,
        generation=generation,
    )
    resolved = normalize_voice_turn_outcome(
        outcome,
        playback_completed=playback_completed,
        chunks_played=chunks_played,
        chunks_total=chunks_total,
        played_audio_ms=played_audio_ms,
        audio_duration_ms=audio_duration_ms,
        barge_in=barge_in,
        text_fallback=text_fallback,
        failed=failed,
        client_playback_completed=(
            validation.client_playback_completed
            if validation is not None
            else None
        ),
        client_played_chunks=(
            validation.client_played_chunks if validation is not None else None
        ),
        server_chunks_sent=server_chunks_sent,
        client_feedback_valid=(
            validation.client_feedback_valid if validation is not None else None
        ),
    )
    if resolved is VoiceTurnOutcome.FAILED:
        reason_code = _failure_reason(error, reason)
    elif reason is not None:
        reason_code = _safe_reason(reason, default=None)
    elif resolved is VoiceTurnOutcome.CANCELLED:
        reason_code = "cancelled"
    elif resolved is VoiceTurnOutcome.FALLBACK:
        reason_code = "text_fallback"
    elif resolved is VoiceTurnOutcome.PARTIAL:
        reason_code = "partial_playback"
    else:
        reason_code = None

    safe_barge_in_to_stop = _coerce_optional_non_negative_int(barge_in_to_stop_ms)
    if resolved is not VoiceTurnOutcome.CANCELLED:
        safe_barge_in_to_stop = None
    safe_synth_to_first_audio = _coerce_optional_non_negative_int(
        synth_to_first_audio_ms,
    )

    fields: dict[str, Any] = {
        "request_to_first_playback_ms": _coerce_optional_non_negative_int(
            request_to_first_playback_ms,
        ),
        "synth_to_first_audio_ms": safe_synth_to_first_audio,
        "playback_wait_ms": _coerce_optional_non_negative_int(playback_wait_ms),
        "barge_in_to_stop_ms": safe_barge_in_to_stop,
        "chunk_count": _coerce_non_negative_int(chunk_count),
        "bytes": _coerce_non_negative_int(byte_count),
        "audio_duration_ms": _coerce_audio_duration_ms(audio_duration_ms),
        "reason": reason_code,
    }
    if (
        validation is not None
        or generation is not None
        or late_chunks_dropped
        or late_expression_dropped
    ):
        fields.update(
            {
                "server_synth_to_first_audio_ms": safe_synth_to_first_audio,
                "server_chunks_sent": _coerce_optional_non_negative_int(
                    server_chunks_sent,
                ),
                "client_playback_completed": (
                    validation.client_playback_completed
                    if validation is not None
                    else None
                ),
                "client_played_chunks": (
                    validation.client_played_chunks
                    if validation is not None
                    else None
                ),
                "client_feedback_valid": (
                    validation.client_feedback_valid
                    if validation is not None
                    else False
                ),
                "feedback_mismatch_reason": (
                    validation.feedback_mismatch_reason
                    if validation is not None
                    else None
                ),
                "generation": _coerce_optional_non_negative_int(generation),
                "late_chunks_dropped": _coerce_non_negative_int(late_chunks_dropped),
                "late_expression_dropped": _coerce_non_negative_int(
                    late_expression_dropped
                ),
            }
        )
    level = (
        LogLevel.WARNING
        if resolved in (VoiceTurnOutcome.PARTIAL, VoiceTurnOutcome.FAILED)
        else LogLevel.INFO
    )
    return emit_once(
        SPEECH_LOG_COMPONENT,
        VOICE_TURN_SUMMARY,
        dedup_key=dedup_key,
        level=level,
        message="voice turn summary",
        outcome=resolved.value,
        reason=reason_code,
        duration_ms=_coerce_optional_non_negative_int(duration_ms),
        fields=fields,
        trace=trace,
        terminal=True,
    )


class VoiceTurnTracker:
    """Collect monotonic voice-turn markers and emit one terminal summary.

    Timing anchors are separated so queueing and synthesis delays stay
    distinguishable: ``request_to_first_playback_ms`` spans user request to
    actual playback, ``synth_to_first_audio_ms`` spans synthesis request to
    first playable audio, ``playback_wait_ms`` spans first playable audio to
    first actual playback, and ``barge_in_to_stop_ms`` spans interruption to
    actual stop for cancelled/barge-in turns.
    """

    def __init__(
        self,
        *,
        turn_id: str | None = None,
        dedup_key: str | None = None,
        clock: Clock = time.monotonic,
        trace: TraceLike = None,
        chunk_count: int = 0,
        byte_count: int = 0,
        audio_duration_ms: int | None = None,
    ) -> None:
        self._clock = clock
        self._request_started_at = clock()
        self._synth_started_at: float | None = None
        self._first_audio_at: float | None = None
        self._first_playback_at: float | None = None
        self._barge_in_at: float | None = None
        self._stopped_at: float | None = None
        self._trace = trace
        self._chunk_count = _coerce_non_negative_int(chunk_count)
        self._byte_count = _coerce_non_negative_int(byte_count)
        self._audio_duration_ms = _coerce_audio_duration_ms(audio_duration_ms)
        if dedup_key is not None:
            self._dedup_key: str | None = dedup_key
        elif turn_id is not None:
            self._dedup_key = f"{VOICE_TURN_SUMMARY}:{turn_id}"
        else:
            self._dedup_key = None
        self._lock = threading.Lock()
        self._emitted = False

    def mark_synth_started(self) -> None:
        self._synth_started_at = self._clock()

    def mark_first_audio(self) -> None:
        if self._first_audio_at is None:
            self._first_audio_at = self._clock()

    def mark_first_playback(self) -> None:
        if self._first_playback_at is None:
            self._first_playback_at = self._clock()

    def mark_barge_in(self) -> None:
        if self._barge_in_at is None:
            self._barge_in_at = self._clock()

    def mark_stopped(self) -> None:
        if self._stopped_at is None:
            self._stopped_at = self._clock()

    def finish(
        self,
        *,
        outcome: VoiceTurnOutcome | str | None = None,
        playback_completed: bool | None = None,
        chunks_played: int | None = None,
        chunks_total: int | None = None,
        played_audio_ms: int | None = None,
        barge_in: bool = False,
        text_fallback: bool = False,
        failed: bool = False,
        error: BaseException | None = None,
        reason: str | None = None,
        request_to_first_playback_ms: int | None = None,
        synth_to_first_audio_ms: int | None = None,
        playback_wait_ms: int | None = None,
        barge_in_to_stop_ms: int | None = None,
        chunk_count: int | None = None,
        byte_count: int | None = None,
        audio_duration_ms: int | None = None,
        client_feedback: ClientPlaybackFeedback | None = None,
        feedback_invalid: bool = False,
        server_chunks_sent: int | None = None,
        generation: int | None = None,
        late_chunks_dropped: int = 0,
        late_expression_dropped: int = 0,
        speech_ir: object | None = None,
    ) -> bool:
        """Emit the terminal summary exactly once; ``speech_ir`` is ignored."""

        del speech_ir
        with self._lock:
            if self._emitted:
                return False
            self._emitted = True

        validation = _playback_validation(
            client_feedback=client_feedback,
            feedback_invalid=feedback_invalid,
            server_chunks_sent=server_chunks_sent,
            generation=generation,
        )
        resolved = normalize_voice_turn_outcome(
            outcome,
            playback_completed=playback_completed,
            chunks_played=chunks_played,
            chunks_total=chunks_total,
            played_audio_ms=played_audio_ms,
            audio_duration_ms=audio_duration_ms,
            barge_in=barge_in,
            text_fallback=text_fallback,
            failed=failed,
            client_playback_completed=(
                validation.client_playback_completed
                if validation is not None
                else None
            ),
            client_played_chunks=(
                validation.client_played_chunks
                if validation is not None
                else None
            ),
            server_chunks_sent=server_chunks_sent,
            client_feedback_valid=(
                validation.client_feedback_valid
                if validation is not None
                else None
            ),
        )
        now = self._clock()
        stop_at = self._stopped_at if self._stopped_at is not None else now
        total_duration = elapsed_ms(self._request_started_at, stop_at)

        if request_to_first_playback_ms is None and self._first_playback_at is not None:
            request_to_first_playback_ms = elapsed_ms(
                self._request_started_at,
                self._first_playback_at,
            )
        if (
            synth_to_first_audio_ms is None
            and self._synth_started_at is not None
            and self._first_audio_at is not None
        ):
            synth_to_first_audio_ms = elapsed_ms(
                self._synth_started_at,
                self._first_audio_at,
            )
        if (
            playback_wait_ms is None
            and self._first_audio_at is not None
            and self._first_playback_at is not None
        ):
            playback_wait_ms = elapsed_ms(
                self._first_audio_at,
                self._first_playback_at,
            )
        if (
            barge_in_to_stop_ms is None
            and resolved is VoiceTurnOutcome.CANCELLED
            and self._barge_in_at is not None
            and self._stopped_at is not None
        ):
            barge_in_to_stop_ms = elapsed_ms(
                self._barge_in_at,
                self._stopped_at,
            )

        return emit_voice_turn_summary(
            outcome=resolved,
            playback_completed=playback_completed,
            chunks_played=chunks_played,
            chunks_total=chunks_total,
            played_audio_ms=played_audio_ms,
            barge_in=barge_in or resolved is VoiceTurnOutcome.CANCELLED,
            text_fallback=text_fallback,
            failed=failed or resolved is VoiceTurnOutcome.FAILED,
            error=error,
            reason=reason,
            request_to_first_playback_ms=request_to_first_playback_ms,
            synth_to_first_audio_ms=synth_to_first_audio_ms,
            playback_wait_ms=playback_wait_ms,
            barge_in_to_stop_ms=barge_in_to_stop_ms,
            duration_ms=total_duration,
            chunk_count=(
                self._chunk_count
                if chunk_count is None
                else _coerce_non_negative_int(chunk_count)
            ),
            byte_count=(
                self._byte_count
                if byte_count is None
                else _coerce_non_negative_int(byte_count)
            ),
            audio_duration_ms=(
                self._audio_duration_ms
                if audio_duration_ms is None
                else _coerce_audio_duration_ms(audio_duration_ms)
            ),
            client_feedback=client_feedback,
            feedback_invalid=feedback_invalid,
            server_chunks_sent=server_chunks_sent,
            generation=generation,
            late_chunks_dropped=late_chunks_dropped,
            late_expression_dropped=late_expression_dropped,
            dedup_key=self._dedup_key,
            trace=self._trace,
        )
