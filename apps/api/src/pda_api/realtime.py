"""Realtime stream helpers: owner event reads, merge, SSE cursor encoding, and
streaming session diagnostics (LOG-40, spec §13).

Streaming session logging
-------------------------
:class:`StreamSessionTracker` records one streaming session with
``stream.session.started`` and exactly one terminal summary emitted through
``emit_once(..., terminal=True)``: ``stream.session.finished``,
``stream.session.failed`` or ``stream.session.cancelled``. The terminal summary
carries only counts, monotonic timings, byte lengths and safe codes:

``frames``, ``text_deltas``, ``voice_deltas``, ``part_events``, ``bytes``,
``ttft_ms``, ``wall_ms``, ``last_chunk_delay_ms``, ``late_chunks_dropped``,
``barge_in``, ``generation`` and ``reason``.

Raw frame/chunk text is never placed in operational logs, summaries, audit or
metrics. When a :class:`~pda_logging.content.ContentCapturePolicy` is supplied
with ``log_stream_frames: True`` (and ``ephemeral=False``), raw payloads are
routed exclusively to ``content_policy.capture(ContentCategory.STREAM_FRAME,
...)``; otherwise only counts and byte lengths are recorded. Partial receipt is
reported with ``outcome="partial"`` and never as ``outcome="ok"``. Normal close
emits one start event and one terminal event with no redundant close lines.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pda_logging import LogLevel, TraceCarrier, get_logger
from pda_logging.content import ContentCapturePolicy, ContentCategory
from pda_logging.redaction import classify_exception
from pda_logging.timing import Clock, elapsed_ms
from pda_persistence.chat import ChatEvent
from pda_persistence.realtime import OwnerEvent, merge_realtime_events

STREAM_LOG_COMPONENT = "stream"

STREAM_SESSION_STARTED = "stream.session.started"
STREAM_SESSION_FINISHED = "stream.session.finished"
STREAM_SESSION_FAILED = "stream.session.failed"
STREAM_SESSION_CANCELLED = "stream.session.cancelled"

_STREAM_LOGGER = get_logger(STREAM_LOG_COMPONENT)
_SAFE_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class StreamSessionOutcome(StrEnum):
    """Terminal outcome values recorded for a streaming session."""

    OK = "ok"
    PARTIAL = "partial"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class _TerminalResolution:
    event: str
    outcome: str
    reason: str | None
    level: LogLevel
    message: str


def _require_non_negative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must not be negative")
    return value


def _safe_reason_code(value: str | None, default: str | None) -> str | None:
    if value is None:
        return default
    if isinstance(value, str) and _SAFE_REASON_RE.fullmatch(value):
        return value
    return default


def _payload_byte_length(payload: Any) -> int:
    if payload is None:
        return 0
    if isinstance(payload, str):
        return len(payload.encode("utf-8"))
    if isinstance(payload, memoryview):
        return payload.nbytes
    if isinstance(payload, (bytes, bytearray)):
        return len(payload)
    if isinstance(payload, Mapping):
        try:
            encoded = json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return 0
        return len(encoded.encode("utf-8"))
    return len(str(payload).encode("utf-8"))


def _resolve_byte_count(payload: Any, byte_count: int | None) -> int:
    if byte_count is not None:
        return _require_non_negative_int("byte_count", byte_count)
    return _payload_byte_length(payload)


def _resolve_stream_terminal(
    *,
    outcome: str,
    reason: str | None,
    partial: bool,
    expected_frames: int | None,
    received_frames: int | None,
    frames: int,
    barge_in: bool,
) -> _TerminalResolution:
    normalized = outcome.strip().lower() if isinstance(outcome, str) else ""
    if normalized == "failed":
        return _TerminalResolution(
            STREAM_SESSION_FAILED,
            StreamSessionOutcome.FAILED.value,
            _safe_reason_code(reason, "operation_failed"),
            LogLevel.WARNING,
            "stream session failed",
        )
    if normalized == "cancelled" or barge_in:
        default_reason = "barge_in" if barge_in else "cancelled"
        return _TerminalResolution(
            STREAM_SESSION_CANCELLED,
            StreamSessionOutcome.CANCELLED.value,
            _safe_reason_code(reason, default_reason),
            LogLevel.INFO,
            "stream session cancelled",
        )
    is_partial = partial or normalized == StreamSessionOutcome.PARTIAL.value
    if not is_partial and expected_frames is not None:
        observed = received_frames if received_frames is not None else frames
        if observed < expected_frames:
            is_partial = True
    if is_partial:
        return _TerminalResolution(
            STREAM_SESSION_FINISHED,
            StreamSessionOutcome.PARTIAL.value,
            _safe_reason_code(reason, "partial_stream"),
            LogLevel.WARNING,
            "stream session partial",
        )
    if normalized == StreamSessionOutcome.OK.value:
        return _TerminalResolution(
            STREAM_SESSION_FINISHED,
            StreamSessionOutcome.OK.value,
            _safe_reason_code(reason, None),
            LogLevel.INFO,
            "stream session finished",
        )
    return _TerminalResolution(
        STREAM_SESSION_FAILED,
        StreamSessionOutcome.FAILED.value,
        _safe_reason_code(reason, "operation_failed"),
        LogLevel.WARNING,
        "stream session failed",
    )


class StreamSessionTracker:
    """Instrument one streaming session with counts, timings and safe codes.

    ``clock`` defaults to ``time.monotonic`` and all durations use monotonic
    milliseconds. Raw frame/chunk payloads are accepted only to measure their
    byte length and, when ``content_policy`` allows it, to route them to the
    isolated content sink. They are never copied into operational logs.
    """

    def __init__(
        self,
        *,
        clock: Clock = time.monotonic,
        trace: Mapping[str, Any] | TraceCarrier | None = None,
        content_policy: ContentCapturePolicy | None = None,
        ephemeral: bool = False,
        generation: int = 0,
        session_id: str | None = None,
    ) -> None:
        self._clock = clock
        self._started_at = clock()
        self._trace = trace
        self._content_policy = content_policy
        self._ephemeral = bool(ephemeral)
        self._generation = _require_non_negative_int("generation", generation)
        self._session_id = session_id if session_id else uuid4().hex
        self._lock = threading.Lock()
        self._started = False
        self._finished = False
        self._frames = 0
        self._text_deltas = 0
        self._voice_deltas = 0
        self._part_events = 0
        self._byte_count = 0
        self._frame_index = 0
        self._first_output_at: float | None = None
        self._last_chunk_at: float | None = None
        self._last_chunk_delay_ms: int | None = None
        self._late_chunks_dropped = 0
        self._barge_in = False

    def _dedup_key(self) -> str:
        return f"stream.session.terminal:{self._session_id}"

    def _emit_started(self, generation: int) -> bool:
        try:
            return _STREAM_LOGGER.emit(
                STREAM_SESSION_STARTED,
                level=LogLevel.INFO,
                message="stream session started",
                outcome="ok",
                reason=None,
                duration_ms=None,
                fields={"generation": generation},
                trace=self._trace,
            )
        except Exception:  # noqa: BLE001 - logging must never break streaming
            return False

    def _mark_chunk_locked(self, now: float) -> None:
        if self._first_output_at is None:
            self._first_output_at = now
        if self._last_chunk_at is not None:
            self._last_chunk_delay_ms = elapsed_ms(self._last_chunk_at, now)
        self._last_chunk_at = now

    def _capture_stream_content(
        self,
        payload: Any,
        *,
        frame_index: int,
        generation: int,
        byte_length: int,
        kind: str,
    ) -> bool:
        policy = self._content_policy
        if policy is None:
            return False
        record: dict[str, Any] = {
            "frame": payload,
            "frame_index": frame_index,
            "generation": generation,
            "bytes": byte_length,
            "kind": kind,
        }
        try:
            return policy.capture(
                ContentCategory.STREAM_FRAME,
                record,
                ephemeral=self._ephemeral,
                trace=self._trace,
            )
        except Exception:  # noqa: BLE001 - capture must never break streaming
            return False

    def started(self) -> bool:
        """Emit ``stream.session.started`` once for this session."""

        with self._lock:
            if self._started or self._finished:
                return False
            self._started = True
            generation = self._generation
        return self._emit_started(generation)

    def record_frame(
        self,
        payload: Any = None,
        *,
        generation: int | None = None,
        byte_count: int | None = None,
        kind: str = "frame",
    ) -> bool:
        """Count one stream frame and route raw content to the content sink.

        Returns ``False`` when the session is already terminal or the frame
        belongs to a different (stale) generation; stale frames increment
        ``late_chunks_dropped`` and are not captured.
        """

        now = self._clock()
        size = _resolve_byte_count(payload, byte_count)
        requested_generation = (
            None
            if generation is None
            else _require_non_negative_int("generation", generation)
        )
        with self._lock:
            if self._finished:
                return False
            if (
                requested_generation is not None
                and requested_generation != self._generation
            ):
                self._late_chunks_dropped += 1
                return False
            self._frames += 1
            self._frame_index += 1
            frame_index = self._frame_index
            current_generation = self._generation
            self._byte_count += size
            self._mark_chunk_locked(now)
        self._capture_stream_content(
            payload,
            frame_index=frame_index,
            generation=current_generation,
            byte_length=size,
            kind=kind,
        )
        return True

    def record_chunk(
        self,
        payload: Any = None,
        *,
        generation: int | None = None,
        byte_count: int | None = None,
    ) -> bool:
        """Alias of :meth:`record_frame` for stream chunks."""

        return self.record_frame(
            payload,
            generation=generation,
            byte_count=byte_count,
            kind="chunk",
        )

    def _record_delta(
        self,
        field: str,
        content: Any,
        *,
        byte_count: int | None,
    ) -> bool:
        now = self._clock()
        size = _resolve_byte_count(content, byte_count)
        with self._lock:
            if self._finished:
                return False
            if field == "text":
                self._text_deltas += 1
                kind = "text_delta"
            else:
                self._voice_deltas += 1
                kind = "voice_delta"
            self._frame_index += 1
            frame_index = self._frame_index
            current_generation = self._generation
            self._byte_count += size
            self._mark_chunk_locked(now)
        self._capture_stream_content(
            content,
            frame_index=frame_index,
            generation=current_generation,
            byte_length=size,
            kind=kind,
        )
        return True

    def record_text_delta(
        self,
        text: Any = None,
        *,
        byte_count: int | None = None,
    ) -> bool:
        """Count one text delta; raw text only goes to the content sink."""

        return self._record_delta("text", text, byte_count=byte_count)

    def record_voice_delta(
        self,
        text: Any = None,
        *,
        byte_count: int | None = None,
    ) -> bool:
        """Count one voice delta; raw text only goes to the content sink."""

        return self._record_delta("voice", text, byte_count=byte_count)

    def record_part(self, count: int = 1) -> bool:
        """Count one or more part events without recording their content."""

        value = _require_non_negative_int("count", count)
        with self._lock:
            if self._finished:
                return False
            self._part_events += value
        return True

    def set_generation(self, generation: int) -> int:
        """Set the active generation used to reject stale frames."""

        value = _require_non_negative_int("generation", generation)
        with self._lock:
            self._generation = value
        return value

    def advance_generation(self) -> int:
        """Advance the active generation and return the new value."""

        with self._lock:
            self._generation += 1
            return self._generation

    def mark_barge_in(self, *, generation: int | None = None) -> int:
        """Record a barge-in and advance (or set) the active generation."""

        requested = (
            None
            if generation is None
            else _require_non_negative_int("generation", generation)
        )
        with self._lock:
            self._barge_in = True
            if requested is None:
                self._generation += 1
            else:
                self._generation = requested
            return self._generation

    def drop_late_chunk(self, count: int = 1) -> int:
        """Explicitly count late-arriving chunks dropped by the caller."""

        value = _require_non_negative_int("count", count)
        with self._lock:
            self._late_chunks_dropped += value
            return self._late_chunks_dropped

    def finish(
        self,
        *,
        outcome: str = "ok",
        reason: str | None = None,
        partial: bool = False,
        expected_frames: int | None = None,
        received_frames: int | None = None,
    ) -> bool:
        """Emit exactly one terminal summary through ``emit_once``.

        ``outcome`` is ``"ok"``, ``"partial"``, ``"failed"`` or
        ``"cancelled"``. Partial receipt (explicit ``partial`` or fewer frames
        than ``expected_frames``) is never recorded as ``outcome="ok"``.
        Repeated, concurrent or post-close calls return ``False`` and never
        emit a second terminal event.
        """

        if not isinstance(outcome, str):
            raise TypeError("outcome must be a string")
        expected = (
            None
            if expected_frames is None
            else _require_non_negative_int("expected_frames", expected_frames)
        )
        received = (
            None
            if received_frames is None
            else _require_non_negative_int("received_frames", received_frames)
        )
        now = self._clock()
        with self._lock:
            if self._finished:
                return False
            self._finished = True
            need_started = not self._started
            if need_started:
                self._started = True
            started_generation = self._generation
            frames = self._frames
            text_deltas = self._text_deltas
            voice_deltas = self._voice_deltas
            part_events = self._part_events
            byte_count = self._byte_count
            first_output_at = self._first_output_at
            last_chunk_delay_ms = self._last_chunk_delay_ms
            late_chunks_dropped = self._late_chunks_dropped
            barge_in = self._barge_in
            generation = self._generation
            wall_ms = elapsed_ms(self._started_at, now)
            ttft_ms = (
                elapsed_ms(self._started_at, first_output_at)
                if first_output_at is not None
                else None
            )
        if need_started:
            self._emit_started(started_generation)
        resolution = _resolve_stream_terminal(
            outcome=outcome,
            reason=reason,
            partial=partial,
            expected_frames=expected,
            received_frames=received,
            frames=frames,
            barge_in=barge_in,
        )
        fields: dict[str, Any] = {
            "frames": frames,
            "text_deltas": text_deltas,
            "voice_deltas": voice_deltas,
            "part_events": part_events,
            "bytes": byte_count,
            "ttft_ms": ttft_ms,
            "wall_ms": wall_ms,
            "last_chunk_delay_ms": last_chunk_delay_ms,
            "late_chunks_dropped": late_chunks_dropped,
            "barge_in": barge_in,
            "generation": generation,
            "reason": resolution.reason,
        }
        try:
            return _STREAM_LOGGER.emit_once(
                resolution.event,
                dedup_key=self._dedup_key(),
                level=resolution.level,
                message=resolution.message,
                outcome=resolution.outcome,
                reason=resolution.reason,
                duration_ms=wall_ms,
                fields=fields,
                trace=self._trace,
                terminal=True,
            )
        except Exception:  # noqa: BLE001 - logging must never break streaming
            return False

    def close(
        self,
        *,
        outcome: str = "ok",
        reason: str | None = None,
        partial: bool = False,
        expected_frames: int | None = None,
        received_frames: int | None = None,
    ) -> bool:
        """Close the session; alias of :meth:`finish`."""

        return self.finish(
            outcome=outcome,
            reason=reason,
            partial=partial,
            expected_frames=expected_frames,
            received_frames=received_frames,
        )

    def failed(
        self,
        *,
        reason: str | None = None,
        error: BaseException | None = None,
    ) -> bool:
        """Emit one ``stream.session.failed`` terminal summary."""

        if error is not None:
            _, classified = classify_exception(
                error,
                default_reason="operation_failed",
            )
            if reason is None:
                reason = classified
        return self.finish(outcome=StreamSessionOutcome.FAILED.value, reason=reason)

    def cancelled(self, *, reason: str | None = None) -> bool:
        """Emit one ``stream.session.cancelled`` terminal summary."""

        return self.finish(outcome=StreamSessionOutcome.CANCELLED.value, reason=reason)


async def owner_events_from(
    store: Any, owner_id: UUID, after: int, limit: int
) -> list[OwnerEvent]:
    """Read durable owner events, tolerating stores without an owner reader."""
    reader = getattr(store, "owner_events", None)
    if not callable(reader):
        return []
    events: list[OwnerEvent] = await reader(owner_id, after, limit)
    return events


def merge_stream_batch(
    chat_events: Sequence[ChatEvent], owner_events: Sequence[OwnerEvent]
) -> list[dict[str, Any]]:
    return [
        event.model_dump(mode="json")
        for event in merge_realtime_events(chat_events, owner_events)
    ]


def _parse_cursor(value: str) -> int:
    if not value.isascii() or not value.isdigit():
        raise ValueError("invalid_last_event_id")
    return int(value)


def parse_last_event_id(raw: str | None) -> tuple[int | None, int | None]:
    if raw is None or raw == "":
        return (None, None)
    parts = raw.split(":")
    if len(parts) == 1:
        return (_parse_cursor(parts[0]), None)
    if len(parts) == 2:
        return (_parse_cursor(parts[0]), _parse_cursor(parts[1]))
    raise ValueError("invalid_last_event_id")


def sse_event_id(chat_seq: int, owner_seq: int) -> str:
    return f"{chat_seq}:{owner_seq}"
