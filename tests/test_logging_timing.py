"""Tests for monotonic timing and span collection (LOG-04)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError

import pytest

from pda_logging.timing import (
    MonotonicTimer,
    SpanCollector,
    SpanRecord,
    TimingSummary,
    compute_timing_summary,
    elapsed_ms,
)


class FakeClock:
    """Deterministic monotonic clock for tests; no real sleeps are needed."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_elapsed_ms_uses_injected_clock_and_rounds_to_integer_milliseconds() -> None:
    clock = FakeClock(100.0)

    assert elapsed_ms(100.0, clock=clock) == 0

    clock.advance(0.250)
    assert elapsed_ms(100.0, clock=clock) == 250
    assert elapsed_ms(100.0, 100.250) == 250
    assert isinstance(elapsed_ms(100.0, 100.250), int)

    assert elapsed_ms(100.0, 100.0004) == 0
    assert elapsed_ms(100.0, 100.0016) == 2
    assert elapsed_ms(100.0, 100.0) == 0
    assert elapsed_ms(100.0, 99.5) == 0


def test_monotonic_timer_live_elapsed_and_idempotent_stop() -> None:
    clock = FakeClock(5.0)
    timer = MonotonicTimer(clock)

    assert timer.start_monotonic == 5.0
    assert timer.elapsed_ms() == 0

    clock.advance(0.125)
    assert timer.elapsed_ms() == 125

    clock.advance(0.001)
    assert timer.elapsed_ms() == 126

    assert timer.stop() == 126

    clock.advance(10.0)
    assert timer.elapsed_ms() == 126
    assert timer.stop() == 126


def test_monotonic_timer_context_manager_stops_even_on_exception() -> None:
    clock = FakeClock(1.0)
    timer = MonotonicTimer(clock)

    with pytest.raises(RuntimeError), timer as entered:
        assert entered is timer
        clock.advance(0.050)
        raise RuntimeError("boom")

    assert timer.elapsed_ms() == 50
    clock.advance(1.0)
    assert timer.stop() == 50


def test_monotonic_timer_clamps_backward_clock_jitter_to_zero() -> None:
    clock = FakeClock(10.0)
    timer = MonotonicTimer(clock)

    clock.advance(-5.0)

    assert timer.elapsed_ms() == 0
    assert timer.stop() == 0


def test_compute_timing_summary_sequential_empty_and_zero_cases() -> None:
    assert compute_timing_summary(100, []) == TimingSummary(
        wall_ms=100,
        child_sum_ms=0,
        parallel_overlap_ms=0,
    )
    assert compute_timing_summary(0, []) == TimingSummary(
        wall_ms=0,
        child_sum_ms=0,
        parallel_overlap_ms=0,
    )
    assert compute_timing_summary(100, [20, 30]) == TimingSummary(
        wall_ms=100,
        child_sum_ms=50,
        parallel_overlap_ms=0,
    )
    assert compute_timing_summary(100, [20, 30, 50]) == TimingSummary(
        wall_ms=100,
        child_sum_ms=100,
        parallel_overlap_ms=0,
    )
    assert compute_timing_summary(0, [0, 0]) == TimingSummary(
        wall_ms=0,
        child_sum_ms=0,
        parallel_overlap_ms=0,
    )


def test_compute_timing_summary_parallel_overlap_and_negative_clamping() -> None:
    assert compute_timing_summary(100, [80, 80]) == TimingSummary(
        wall_ms=100,
        child_sum_ms=160,
        parallel_overlap_ms=60,
    )
    assert compute_timing_summary(50, [40, 60]) == TimingSummary(
        wall_ms=50,
        child_sum_ms=100,
        parallel_overlap_ms=50,
    )

    # Negative overlap and jitter-like negative inputs are clamped to zero.
    assert compute_timing_summary(100, [10, -5]) == TimingSummary(
        wall_ms=100,
        child_sum_ms=10,
        parallel_overlap_ms=0,
    )
    assert compute_timing_summary(-10, [5, 7]) == TimingSummary(
        wall_ms=0,
        child_sum_ms=12,
        parallel_overlap_ms=12,
    )


def test_span_collector_sequential_spans_have_zero_overlap() -> None:
    clock = FakeClock(1000.0)
    collector = SpanCollector(clock)

    clock.advance(0.010)
    with collector.span("first"):
        clock.advance(0.020)
    clock.advance(0.005)
    with collector.span("second"):
        clock.advance(0.015)
    clock.advance(0.010)

    summary = collector.stop()

    assert summary == TimingSummary(
        wall_ms=60,
        child_sum_ms=35,
        parallel_overlap_ms=0,
    )
    assert collector.wall_ms() == 60

    spans = collector.spans
    assert [span.name for span in spans] == ["first", "second"]
    assert [span.start_ms for span in spans] == [10, 35]
    assert [span.end_ms for span in spans] == [30, 50]
    assert [span.duration_ms for span in spans] == [20, 15]


def test_span_collector_parallel_overlapping_spans_report_overlap() -> None:
    clock = FakeClock(0.0)
    collector = SpanCollector(clock)

    clock.now = 0.070
    first = collector.record_span("parallel-a", 0.010, 0.060)
    second = collector.record_span("parallel-b", 0.020, 0.070)

    summary = collector.stop()

    assert first == SpanRecord(
        name="parallel-a",
        start_ms=10,
        end_ms=60,
        duration_ms=50,
    )
    assert second == SpanRecord(
        name="parallel-b",
        start_ms=20,
        end_ms=70,
        duration_ms=50,
    )
    assert summary == TimingSummary(
        wall_ms=70,
        child_sum_ms=100,
        parallel_overlap_ms=30,
    )


def test_span_collector_record_span_defaults_end_and_clamps_jitter() -> None:
    clock = FakeClock(10.0)
    collector = SpanCollector(clock)

    clock.advance(0.020)
    finished_now = collector.record_span("finished-now", 10.005)

    assert finished_now == SpanRecord(
        name="finished-now",
        start_ms=5,
        end_ms=20,
        duration_ms=15,
    )

    backwards = collector.record_span("jitter", 10.050, 10.010)
    assert backwards == SpanRecord(
        name="jitter",
        start_ms=50,
        end_ms=50,
        duration_ms=0,
    )

    before_anchor = collector.record_span("before-anchor", 9.990, 10.010)
    assert before_anchor.start_ms == 0
    assert before_anchor.duration_ms == 20

    summary = collector.stop()
    assert summary.wall_ms == 20
    assert summary.child_sum_ms == 35
    assert summary.parallel_overlap_ms == 15


def test_span_collector_context_manager_and_summary_after_stop() -> None:
    clock = FakeClock(0.0)

    with SpanCollector(clock) as collector:
        clock.advance(0.010)
        with collector.span("child"):
            clock.advance(0.030)
        clock.advance(0.010)

        assert collector.summary() == TimingSummary(
            wall_ms=50,
            child_sum_ms=30,
            parallel_overlap_ms=0,
        )

    stopped = collector.summary()
    assert stopped == TimingSummary(
        wall_ms=50,
        child_sum_ms=30,
        parallel_overlap_ms=0,
    )

    clock.advance(5.0)
    assert collector.wall_ms() == 50
    assert collector.stop() == stopped


def test_span_collector_summary_is_live_before_stop() -> None:
    clock = FakeClock(0.0)
    collector = SpanCollector(clock)

    clock.advance(0.010)
    assert collector.summary() == TimingSummary(
        wall_ms=10,
        child_sum_ms=0,
        parallel_overlap_ms=0,
    )

    clock.advance(0.015)
    assert collector.wall_ms() == 25
    assert collector.stop() == TimingSummary(
        wall_ms=25,
        child_sum_ms=0,
        parallel_overlap_ms=0,
    )


def test_span_context_manager_records_span_when_body_raises() -> None:
    clock = FakeClock(0.0)
    collector = SpanCollector(clock)

    with pytest.raises(ValueError), collector.span("failing"):
        clock.advance(0.025)
        raise ValueError("boom")

    spans = collector.spans
    assert len(spans) == 1
    assert spans[0].name == "failing"
    assert spans[0].duration_ms == 25
    assert collector.stop() == TimingSummary(
        wall_ms=25,
        child_sum_ms=25,
        parallel_overlap_ms=0,
    )


def test_span_collector_records_concurrent_spans_without_loss() -> None:
    clock_lock = threading.Lock()
    now = 0.0

    def clock() -> float:
        with clock_lock:
            return now

    collector = SpanCollector(clock)
    barrier = threading.Barrier(8)

    def worker(index: int) -> None:
        barrier.wait()
        collector.record_span(f"span-{index}", 0.0, 0.002)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(worker, range(8)))

    spans = collector.spans
    assert len(spans) == 8
    assert {span.name for span in spans} == {f"span-{index}" for index in range(8)}
    assert collector.stop() == TimingSummary(
        wall_ms=0,
        child_sum_ms=16,
        parallel_overlap_ms=16,
    )


def test_span_record_and_timing_summary_are_frozen() -> None:
    record = SpanRecord(name="x", start_ms=0, end_ms=1, duration_ms=1)
    summary = TimingSummary(wall_ms=1, child_sum_ms=1, parallel_overlap_ms=0)

    with pytest.raises(FrozenInstanceError):
        setattr(record, "name", "y")  # noqa: B010
    with pytest.raises(FrozenInstanceError):
        setattr(summary, "wall_ms", 2)  # noqa: B010
