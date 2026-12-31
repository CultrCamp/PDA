"""Streaming session summary, normal-close suppression and frame diagnostics.

Covers LOG-40 / spec §13: ``stream.session.started`` plus exactly one
``emit_once(..., terminal=True)`` terminal summary
(``stream.session.finished`` / ``stream.session.failed`` /
``stream.session.cancelled``), the approved summary fields, monotonic timing,
stale-generation and late-chunk accounting, barge-in, partial receipt never
recorded as ``ok``, no duplicate start/close logs, and raw frame capture routed
only to the isolated content sink when ``log_stream_frames`` is enabled.
"""

from __future__ import annotations

import io
import json
import threading
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from pda_api.realtime import (
    STREAM_LOG_COMPONENT,
    STREAM_SESSION_CANCELLED,
    STREAM_SESSION_FAILED,
    STREAM_SESSION_FINISHED,
    STREAM_SESSION_STARTED,
    StreamSessionTracker,
)
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.content import (
    ContentCaptureConfig,
    ContentCapturePolicy,
    ContentCategory,
)
from pda_logging.context import clear_trace
from pda_logging.testing import FakeMonotonicClock, MemoryCaptureSink

_SUMMARY_FIELDS = {
    "frames",
    "text_deltas",
    "voice_deltas",
    "part_events",
    "bytes",
    "ttft_ms",
    "wall_ms",
    "last_chunk_delay_ms",
    "late_chunks_dropped",
    "barge_in",
    "generation",
    "reason",
}


class _RecordingContentSink:
    """Thread-safe in-memory content sink isolated from operational logs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.records: list[dict[str, Any]] = []

    def write_content(self, record: Mapping[str, Any]) -> None:
        with self._lock:
            self.records.append(dict(record))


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
    configure_logging(
        LoggingRuntimeConfig(level="debug", stream=stream, extra_sinks=(sink,))
    )
    yield sink, stream


def _operational_text(sink: MemoryCaptureSink, stream: io.StringIO) -> str:
    return "\n".join(event.to_json() for event in sink.events) + stream.getvalue()


@pytest.mark.parametrize(
    ("close_method", "expected_event", "expected_outcome", "expected_reason"),
    [
        ("finish", STREAM_SESSION_FINISHED, "ok", None),
        ("failed", STREAM_SESSION_FAILED, "failed", "timeout"),
        (
            "cancelled",
            STREAM_SESSION_CANCELLED,
            "cancelled",
            "client_cancelled",
        ),
    ],
)
def test_started_and_single_terminal_summary_across_outcomes(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    close_method: str,
    expected_event: str,
    expected_outcome: str,
    expected_reason: str | None,
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(100.0)
    tracker = StreamSessionTracker(clock=clock, session_id=f"session-{close_method}")

    assert tracker.started() is True
    assert tracker.started() is False
    clock.advance_ms(10)
    assert tracker.record_frame("frame-one") is True
    clock.advance_ms(10)

    if close_method == "finish":
        assert tracker.finish() is True
        assert tracker.finish() is False
    elif close_method == "failed":
        assert tracker.failed(reason="timeout") is True
        assert tracker.failed(reason="timeout") is False
    else:
        assert tracker.cancelled(reason="client_cancelled") is True
        assert tracker.cancelled(reason="client_cancelled") is False

    events = sink.find(component=STREAM_LOG_COMPONENT)
    assert [event.event for event in events] == [
        STREAM_SESSION_STARTED,
        expected_event,
    ]
    terminal = events[1]
    assert terminal.outcome == expected_outcome
    assert terminal.reason == expected_reason
    assert terminal.fields["reason"] == expected_reason
    assert terminal.duration_ms == 20
    assert terminal.fields["wall_ms"] == 20


def test_concurrent_close_and_start_calls_emit_each_event_once(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    tracker = StreamSessionTracker(session_id="session-race")

    with ThreadPoolExecutor(max_workers=8) as pool:
        start_results = list(pool.map(lambda _: tracker.started(), range(8)))
    assert start_results.count(True) == 1
    tracker.record_frame("race-frame")

    with ThreadPoolExecutor(max_workers=8) as pool:
        close_results = list(pool.map(lambda _: tracker.finish(), range(8)))
    assert close_results.count(True) == 1

    events = sink.find(component=STREAM_LOG_COMPONENT)
    assert [event.event for event in events] == [
        STREAM_SESSION_STARTED,
        STREAM_SESSION_FINISHED,
    ]
    assert len(sink.find(event=STREAM_SESSION_STARTED)) == 1
    assert len(sink.find(event=STREAM_SESSION_FINISHED)) == 1


def test_terminal_summary_contains_all_approved_fields_with_monotonic_timings(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(100.0)
    tracker = StreamSessionTracker(clock=clock, generation=3)

    assert tracker.started() is True
    clock.advance_ms(40)
    assert tracker.record_frame("first-frame", generation=3) is True
    clock.advance_ms(15)
    assert tracker.record_text_delta("text-delta") is True
    clock.advance_ms(25)
    assert tracker.record_voice_delta("voice") is True
    assert tracker.record_part(3) is True
    # A frame from an older generation is dropped and counted, not delivered.
    assert tracker.record_frame("stale-frame", generation=2) is False
    clock.advance_ms(20)
    assert tracker.finish() is True

    terminal = sink.find(event=STREAM_SESSION_FINISHED)[0]
    assert terminal.outcome == "ok"
    assert terminal.component == STREAM_LOG_COMPONENT
    assert set(terminal.fields) == _SUMMARY_FIELDS
    fields = terminal.fields
    assert fields["frames"] == 1
    assert fields["text_deltas"] == 1
    assert fields["voice_deltas"] == 1
    assert fields["part_events"] == 3
    # 11 + 10 + 5 UTF-8 bytes; the dropped stale frame is not counted.
    assert fields["bytes"] == 26
    assert fields["ttft_ms"] == 40
    assert fields["wall_ms"] == 100
    assert fields["last_chunk_delay_ms"] == 25
    assert fields["late_chunks_dropped"] == 1
    assert fields["barge_in"] is False
    assert fields["generation"] == 3
    assert fields["reason"] is None
    assert terminal.duration_ms == 100


def test_barge_in_is_recorded_with_advanced_generation_and_cancelled_outcome(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(200.0)
    tracker = StreamSessionTracker(clock=clock, generation=1)

    assert tracker.started() is True
    assert tracker.record_frame("frame-before-barge-in", generation=1) is True
    clock.advance_ms(30)
    assert tracker.mark_barge_in() == 2
    assert tracker.record_frame("late-old-generation", generation=1) is False
    clock.advance_ms(10)
    assert tracker.cancelled() is True

    terminal = sink.find(event=STREAM_SESSION_CANCELLED)[0]
    assert terminal.outcome == "cancelled"
    assert terminal.reason == "barge_in"
    fields = terminal.fields
    assert fields["barge_in"] is True
    assert fields["generation"] == 2
    assert fields["late_chunks_dropped"] == 1
    assert fields["reason"] == "barge_in"
    assert fields["frames"] == 1
    assert fields["wall_ms"] == 40


@pytest.mark.parametrize(
    "finish_kwargs",
    [
        {"expected_frames": 4},
        {"expected_frames": 4, "received_frames": 2},
        {"partial": True},
        {"outcome": "partial"},
    ],
)
def test_partial_receipt_is_never_recorded_as_ok(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    finish_kwargs: dict[str, Any],
) -> None:
    sink, _stream = capture
    clock = FakeMonotonicClock(300.0)
    tracker = StreamSessionTracker(clock=clock, session_id="session-partial")

    assert tracker.started() is True
    assert tracker.record_frame("received-1") is True
    clock.advance_ms(10)
    assert tracker.record_frame("received-2") is True
    assert tracker.finish(**finish_kwargs) is True
    assert tracker.finish(**finish_kwargs) is False

    events = sink.find(component=STREAM_LOG_COMPONENT)
    assert [event.event for event in events] == [
        STREAM_SESSION_STARTED,
        STREAM_SESSION_FINISHED,
    ]
    terminal = events[1]
    assert terminal.outcome == "partial"
    assert terminal.outcome != "ok"
    assert terminal.reason == "partial_stream"
    assert terminal.fields["reason"] == "partial_stream"
    assert terminal.fields["frames"] == 2
    assert all(event.outcome != "ok" for event in events[1:])


def test_failed_error_message_is_not_copied_into_operational_logs(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    secret = "SYNTHETIC_EXTERNAL_FAILURE_DETAIL_532"
    tracker = StreamSessionTracker(session_id="session-failed-error")

    tracker.started()
    assert tracker.failed(error=TimeoutError(secret)) is True

    terminal = sink.find(event=STREAM_SESSION_FAILED)[0]
    assert terminal.outcome == "failed"
    assert terminal.reason == "timeout"
    assert secret not in _operational_text(sink, stream)


def test_normal_close_has_no_duplicate_start_or_close_logs(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, stream = capture
    tracker = StreamSessionTracker(session_id="session-normal-close")

    assert tracker.started() is True
    assert tracker.started() is False
    tracker.record_frame("normal-frame")
    assert tracker.finish() is True
    assert tracker.finish() is False
    assert tracker.close() is False

    events = sink.find(component=STREAM_LOG_COMPONENT)
    assert [event.event for event in events] == [
        STREAM_SESSION_STARTED,
        STREAM_SESSION_FINISHED,
    ]
    output = stream.getvalue()
    assert output.count(STREAM_SESSION_STARTED) == 1
    assert output.count(STREAM_SESSION_FINISHED) == 1
    assert len(output.splitlines()) == 2
    assert "closed" not in output
    assert "stream.session.closed" not in output


@pytest.mark.parametrize("log_stream_frames", [False, True])
@pytest.mark.parametrize("ephemeral", [False, True])
def test_raw_stream_frames_route_only_to_isolated_content_sink(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    log_stream_frames: bool,
    ephemeral: bool,
) -> None:
    sink, stream = capture
    frame_sentinel = "SYNTHETIC_RAW_STREAM_FRAME_532"
    delta_sentinel = "SYNTHETIC_RAW_STREAM_DELTA_532"
    content_sink = _RecordingContentSink()
    policy = ContentCapturePolicy(
        ContentCaptureConfig(log_stream_frames=log_stream_frames),
        content_sink,
    )
    clock = FakeMonotonicClock(400.0)
    tracker = StreamSessionTracker(
        clock=clock,
        content_policy=policy,
        ephemeral=ephemeral,
        session_id="session-content",
    )

    tracker.started()
    assert tracker.record_frame(frame_sentinel) is True
    clock.advance_ms(5)
    assert tracker.record_text_delta(delta_sentinel) is True
    clock.advance_ms(5)
    assert tracker.finish() is True

    should_capture = log_stream_frames and not ephemeral
    if should_capture:
        assert len(content_sink.records) == 2
        assert all(
            record["content"] is True
            and record["category"] == ContentCategory.STREAM_FRAME.value
            for record in content_sink.records
        )
        captured = json.dumps(content_sink.records, ensure_ascii=False)
        assert frame_sentinel in captured
        assert delta_sentinel in captured
    else:
        assert content_sink.records == []

    operational = _operational_text(sink, stream)
    assert frame_sentinel not in operational
    assert delta_sentinel not in operational

    # The operational summary still carries counts and byte lengths only.
    terminal = sink.find(event=STREAM_SESSION_FINISHED)[0]
    assert terminal.fields["frames"] == 1
    assert terminal.fields["text_deltas"] == 1
    assert terminal.fields["bytes"] == len(frame_sentinel.encode("utf-8")) + len(
        delta_sentinel.encode("utf-8")
    )
    assert set(terminal.fields) == _SUMMARY_FIELDS
