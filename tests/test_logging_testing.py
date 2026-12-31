"""Tests for the test-only logging utilities (LOG-10)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from pda_logging.context import (
    TraceCarrier,
    bind_trace,
    clear_trace,
    get_trace,
    start_trace,
)
from pda_logging.schema import EventEnvelope, LogLevel
from pda_logging.testing import (
    DEFAULT_SPAN_ID,
    DEFAULT_TIMESTAMP,
    DEFAULT_TRACE_ID,
    FakeMonotonicClock,
    MemoryCaptureSink,
    isolated_trace_context,
    make_envelope,
    make_trace,
)
from pda_logging.timing import MonotonicTimer, SpanCollector, TimingSummary


@pytest.fixture(autouse=True)
def _isolate_trace_context() -> Iterator[None]:
    clear_trace()
    yield
    clear_trace()


def test_make_trace_defaults_are_deterministic_and_do_not_fabricate_ids() -> None:
    carrier = make_trace()

    assert carrier == TraceCarrier(
        trace_id=DEFAULT_TRACE_ID,
        span_id=DEFAULT_SPAN_ID,
    )
    assert carrier.trace_id == "trace-test-0001"
    assert carrier.span_id == "span-test-0001"
    assert carrier.turn_id is None
    assert carrier.job_id is None
    assert carrier.request_id is None
    assert carrier.parent_span_id is None
    assert carrier.tool_call_id is None
    assert carrier.external_request_id is None
    assert carrier.attempt is None
    assert carrier.retry_index is None
    assert carrier.parallel_branch_id is None

    assert make_trace() == carrier


def test_make_trace_applies_overrides_without_inventing_other_fields() -> None:
    carrier = make_trace(
        trace_id="trace-custom",
        job_id="job-test-0001",
        tool_call_id="tool-test-0001",
        attempt=2,
    )

    assert carrier.trace_id == "trace-custom"
    assert carrier.span_id == DEFAULT_SPAN_ID
    assert carrier.job_id == "job-test-0001"
    assert carrier.tool_call_id == "tool-test-0001"
    assert carrier.attempt == 2
    assert carrier.request_id is None
    assert carrier.retry_index is None
    assert carrier.parallel_branch_id is None

    cleared = make_trace(trace_id=None, span_id=None)
    assert cleared.trace_id is None
    assert cleared.span_id is None

    with pytest.raises(TypeError):
        make_trace(unknown_field="value")


def test_make_envelope_defaults_and_overrides() -> None:
    envelope = make_envelope()

    assert envelope.timestamp == DEFAULT_TIMESTAMP
    assert envelope.level is LogLevel.INFO
    assert envelope.component == "test"
    assert envelope.trace is None
    assert envelope.event == "test.event"
    assert envelope.message == "test event"
    assert envelope.outcome == "ok"
    assert envelope.reason is None
    assert envelope.duration_ms is None
    assert envelope.fields == {}

    overridden = make_envelope(
        level="warning",
        component="api",
        event="request.finished",
        message="request done",
        outcome="failed",
        reason="timeout",
        duration_ms=25,
        trace=make_trace(job_id="job-test-0001").to_dict(),
        fields={"count": 2, "label": "합성"},
    )

    assert overridden.level is LogLevel.WARNING
    assert overridden.component == "api"
    assert overridden.event == "request.finished"
    assert overridden.message == "request done"
    assert overridden.outcome == "failed"
    assert overridden.reason == "timeout"
    assert overridden.duration_ms == 25
    assert overridden.trace is not None
    assert overridden.trace["job_id"] == "job-test-0001"
    assert overridden.fields == {"count": 2, "label": "합성"}

    with pytest.raises(ValueError):
        make_envelope(level="unsupported")
    with pytest.raises(ValueError):
        make_envelope(duration_ms=-1)
    with pytest.raises(TypeError):
        make_envelope(unknown_field="value")


def test_make_envelope_round_trips_through_json() -> None:
    envelope = make_envelope(
        trace=make_trace().to_dict(),
        fields={"count": 2, "label": "합성"},
        duration_ms=12,
    )

    payload = json.loads(envelope.to_json())

    assert payload == envelope.to_dict()
    assert json.loads(json.dumps(envelope.to_dict())) == envelope.to_dict()
    assert EventEnvelope.from_dict(payload) == envelope


def test_memory_capture_sink_emit_write_events_dicts_and_snapshots() -> None:
    sink = MemoryCaptureSink()
    first = make_envelope(event="test.first")
    second = make_envelope(event="test.second", component="api")
    third = make_envelope(event="test.third")

    sink.emit(first)
    sink.write(second)
    sink.emit(third.to_dict())

    assert sink.events == [first, second, third]
    assert len(sink) == 3
    assert sink.dicts == [first.to_dict(), second.to_dict(), third.to_dict()]
    assert json.loads(json.dumps(sink.dicts)) == sink.dicts

    snapshot = sink.events
    snapshot.clear()
    assert sink.events == [first, second, third]

    dict_snapshot = sink.dicts
    dict_snapshot[0]["event"] = "mutated"
    assert sink.dicts[0]["event"] == "test.first"

    bad: Any = "not-an-envelope"
    with pytest.raises(TypeError):
        sink.emit(bad)
    with pytest.raises(ValueError):
        sink.write({"event": "incomplete"})


def test_memory_capture_sink_find_filters_and_clear() -> None:
    sink = MemoryCaptureSink()
    info_ok = make_envelope(
        event="request.started",
        component="api",
        level=LogLevel.INFO,
        outcome="ok",
    )
    error_failed = make_envelope(
        event="request.failed",
        component="worker",
        level=LogLevel.ERROR,
        outcome="failed",
    )
    warning_failed = make_envelope(
        event="request.started",
        component="api",
        level=LogLevel.WARNING,
        outcome="failed",
    )
    for item in (info_ok, error_failed, warning_failed):
        sink.emit(item)

    assert sink.find() == [info_ok, error_failed, warning_failed]
    assert sink.find(event="request.started") == [info_ok, warning_failed]
    assert sink.find(component="api") == [info_ok, warning_failed]
    assert sink.find(level="error") == [error_failed]
    assert sink.find(level=LogLevel.WARNING) == [warning_failed]
    assert sink.find(outcome="failed") == [error_failed, warning_failed]
    assert sink.find(component="api", outcome="failed") == [warning_failed]
    assert sink.find(event="request.started", level="warning") == [warning_failed]
    assert sink.find(event="missing") == []

    with pytest.raises(ValueError):
        sink.find(level="unsupported")

    sink.clear()
    assert sink.events == []
    assert sink.dicts == []
    assert len(sink) == 0


def test_memory_capture_sink_context_manager_clears_on_exit_and_exception() -> None:
    sink = MemoryCaptureSink()
    sink.emit(make_envelope(event="before"))

    with sink as entered:
        assert entered is sink
        sink.emit(make_envelope(event="inside"))
        assert [event.event for event in sink.events] == ["before", "inside"]

    assert sink.events == []

    with pytest.raises(RuntimeError), sink:
        sink.emit(make_envelope(event="boom"))
        raise RuntimeError("boom")

    assert sink.events == []
    assert len(sink) == 0


def test_memory_capture_sink_is_thread_safe_for_concurrent_writes() -> None:
    sink = MemoryCaptureSink()
    worker_count = 8
    events_per_worker = 25
    barrier = threading.Barrier(worker_count)

    def worker(index: int) -> None:
        barrier.wait()
        for number in range(events_per_worker):
            sink.emit(
                make_envelope(
                    event=f"event-{index}-{number}",
                    component=f"component-{index}",
                )
            )

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        list(executor.map(worker, range(worker_count)))

    captured = sink.events
    assert len(captured) == worker_count * events_per_worker
    assert len(sink) == worker_count * events_per_worker
    assert {event.event for event in captured} == {
        f"event-{index}-{number}"
        for index in range(worker_count)
        for number in range(events_per_worker)
    }
    assert len(sink.find(component="component-3")) == events_per_worker

    sink.clear()
    assert sink.events == []


def test_fake_monotonic_clock_now_advance_set_and_validation() -> None:
    clock = FakeMonotonicClock(100.0)

    assert clock.now == 100.0
    assert clock() == 100.0
    assert clock.advance(0.25) == 100.25
    assert clock.advance_ms(125) == 100.375
    assert clock.set(5.0) == 5.0
    assert clock.now == 5.0
    assert clock() == 5.0

    with pytest.raises(TypeError):
        FakeMonotonicClock(True)
    bad: Any = "not-a-number"
    with pytest.raises(TypeError):
        FakeMonotonicClock(bad)
    with pytest.raises(ValueError):
        FakeMonotonicClock(float("nan"))
    with pytest.raises(ValueError):
        FakeMonotonicClock(float("inf"))
    with pytest.raises(ValueError):
        clock.advance(-0.1)
    with pytest.raises(ValueError):
        clock.advance(float("nan"))
    with pytest.raises(ValueError):
        clock.advance_ms(-1)
    with pytest.raises(ValueError):
        clock.advance_ms(float("inf"))
    with pytest.raises(ValueError):
        clock.set(float("nan"))
    with pytest.raises(TypeError):
        clock.advance(True)
    with pytest.raises(TypeError):
        clock.set(bad)


def test_fake_monotonic_clock_advances_are_thread_safe() -> None:
    clock = FakeMonotonicClock(0.0)
    worker_count = 8
    barrier = threading.Barrier(worker_count)

    def worker(_: int) -> None:
        barrier.wait()
        for _ in range(100):
            clock.advance(1.0)

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        list(executor.map(worker, range(worker_count)))

    assert clock.now == 800.0


def test_fake_monotonic_clock_drives_monotonic_timer_reproducibly() -> None:
    clock = FakeMonotonicClock(1000.0)
    timer = MonotonicTimer(clock)

    assert timer.start_monotonic == 1000.0
    assert timer.elapsed_ms() == 0

    clock.advance_ms(125)
    assert timer.elapsed_ms() == 125

    clock.advance_ms(1)
    assert timer.elapsed_ms() == 126

    assert timer.stop() == 126
    clock.advance(10.0)
    assert timer.elapsed_ms() == 126
    assert timer.stop() == 126

    replay_clock = FakeMonotonicClock(1000.0)
    replay_timer = MonotonicTimer(replay_clock)
    replay_clock.advance_ms(125)
    replay_clock.advance_ms(1)
    assert replay_timer.stop() == timer.stop()


def test_fake_monotonic_clock_drives_span_collector_reproducibly() -> None:
    clock = FakeMonotonicClock(1000.0)
    collector = SpanCollector(clock)

    clock.advance_ms(10)
    with collector.span("first"):
        clock.advance_ms(20)
    clock.advance_ms(5)
    with collector.span("second"):
        clock.advance_ms(15)
    clock.advance_ms(10)

    summary = collector.stop()

    assert summary == TimingSummary(
        wall_ms=60,
        child_sum_ms=35,
        parallel_overlap_ms=0,
    )
    assert [
        (span.name, span.start_ms, span.end_ms, span.duration_ms)
        for span in collector.spans
    ] == [("first", 10, 30, 20), ("second", 35, 50, 15)]

    overlap_clock = FakeMonotonicClock(0.0)
    overlap_collector = SpanCollector(overlap_clock)
    overlap_clock.set(0.070)
    first = overlap_collector.record_span("parallel-a", 0.010, 0.060)
    second = overlap_collector.record_span("parallel-b", 0.020, 0.070)

    assert first.duration_ms == 50
    assert second.duration_ms == 50
    assert overlap_collector.stop() == TimingSummary(
        wall_ms=70,
        child_sum_ms=100,
        parallel_overlap_ms=30,
    )


def test_isolated_trace_context_clears_existing_and_binds_carrier() -> None:
    bind_trace(start_trace())
    assert get_trace() is not None

    with isolated_trace_context() as entered:
        assert entered is None
        assert get_trace() is None
    assert get_trace() is None

    bind_trace(start_trace())
    carrier = make_trace(job_id="job-test-0001")

    with isolated_trace_context(carrier) as entered_carrier:
        assert entered_carrier is carrier
        assert get_trace() is carrier
    assert get_trace() is None


def test_isolated_trace_context_clears_on_exception() -> None:
    carrier = make_trace(job_id="job-test-0001")
    bind_trace(start_trace())

    with (
        pytest.raises(RuntimeError),
        isolated_trace_context(carrier) as entered,
    ):
        assert entered is carrier
        assert get_trace() is carrier
        raise RuntimeError("boom")

    assert get_trace() is None

    bind_trace(start_trace())

    with pytest.raises(ValueError), isolated_trace_context():
        assert get_trace() is None
        raise ValueError("boom")

    assert get_trace() is None


def test_isolated_trace_context_rejects_non_carrier() -> None:
    bind_trace(start_trace())
    existing = get_trace()
    bad: Any = "not-a-carrier"

    with pytest.raises(TypeError), isolated_trace_context(bad):
        pass

    assert get_trace() is existing
