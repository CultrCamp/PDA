"""Monotonic timing and span collection helpers (LOG-04).

All durations in this module are derived from a monotonic clock (by default
``time.monotonic``). Wall-clock timestamps and ``datetime`` differences are
never used for duration measurement.

Terminology used by :class:`TimingSummary`:

``wall_ms``
    Actual elapsed time of the parent operation, measured from the
    collector's start anchor to its stop (or current) monotonic instant.

``child_sum_ms``
    Sum of the recorded child span durations. Child spans may overlap, so
    this value can exceed ``wall_ms`` even though each individual span is
    contained in the parent.

``parallel_overlap_ms``
    Amount by which the child durations exceed the parent's actual elapsed
    time: ``max(0, child_sum_ms - wall_ms)``. Negative overlap is clamped to
    ``0`` so sequential or idle child time is never reported as overlap.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Self

__all__ = [
    "Clock",
    "MonotonicTimer",
    "SpanCollector",
    "SpanRecord",
    "TimingSummary",
    "compute_timing_summary",
    "elapsed_ms",
]

type Clock = Callable[[], float]


def elapsed_ms(
    start_monotonic: float,
    end_monotonic: float | None = None,
    *,
    clock: Clock = time.monotonic,
) -> int:
    """Return the elapsed monotonic time in non-negative whole milliseconds.

    When ``end_monotonic`` is omitted, ``clock()`` supplies the end instant.
    The raw difference is converted with ``round((end - start) * 1000)`` so
    results use nearest-millisecond rounding, and negative values (for
    example from clock jitter) are clamped to ``0``.
    """

    if end_monotonic is None:
        end_monotonic = clock()
    return max(0, round((end_monotonic - start_monotonic) * 1000))


class MonotonicTimer:
    """Measure elapsed time with an injectable monotonic clock.

    The timer captures its start instant on construction. :meth:`elapsed_ms`
    returns the live elapsed time until :meth:`stop` is called, after which
    it returns the frozen final duration. ``stop`` is idempotent.
    """

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._start = clock()
        self._stopped_at: float | None = None

    @property
    def start_monotonic(self) -> float:
        """Monotonic instant captured when the timer was created."""

        return self._start

    def elapsed_ms(self) -> int:
        """Return elapsed time in non-negative whole milliseconds."""

        end = self._stopped_at
        if end is None:
            end = self._clock()
        return elapsed_ms(self._start, end)

    def stop(self) -> int:
        """Stop the timer (idempotently) and return the final duration in ms."""

        if self._stopped_at is None:
            self._stopped_at = self._clock()
        return elapsed_ms(self._start, self._stopped_at)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()


@dataclass(frozen=True, slots=True)
class SpanRecord:
    """Immutable record of one child span.

    ``start_ms`` and ``end_ms`` are integer millisecond offsets from the
    owning collector's monotonic start anchor (not wall-clock timestamps).
    ``duration_ms`` is non-negative and equals ``end_ms - start_ms``.
    """

    name: str
    start_ms: int
    end_ms: int
    duration_ms: int


@dataclass(frozen=True, slots=True)
class TimingSummary:
    """Immutable timing breakdown for a parent operation.

    ``wall_ms`` is the parent's actual elapsed time. ``child_sum_ms`` is the
    sum of all recorded child durations. ``parallel_overlap_ms`` is
    ``max(0, child_sum_ms - wall_ms)``, representing time counted more than
    once because child spans ran in parallel; it is never negative.
    """

    wall_ms: int
    child_sum_ms: int
    parallel_overlap_ms: int


def compute_timing_summary(
    wall_ms: int,
    child_durations_ms: Iterable[int],
) -> TimingSummary:
    """Compute a :class:`TimingSummary` from a wall time and child durations.

    ``child_sum_ms`` is the sum of the child durations. Negative wall or
    child values (for example from clock jitter) are treated as ``0``, and
    ``parallel_overlap_ms`` is always ``max(0, child_sum_ms - wall_ms)``.
    """

    wall = max(0, wall_ms)
    child_sum = sum(max(0, duration) for duration in child_durations_ms)
    return TimingSummary(
        wall_ms=wall,
        child_sum_ms=child_sum,
        parallel_overlap_ms=max(0, child_sum - wall),
    )


class SpanCollector:
    """Thread-safe collector for a parent span and its child spans.

    The collector captures the parent start instant on construction. Child
    spans are recorded either with :meth:`record_span` (explicit monotonic
    start/end instants) or with the :meth:`span` context manager. Calling
    :meth:`stop` freezes the parent end instant idempotently; :meth:`summary`
    and :meth:`stop` return a :class:`TimingSummary` with ``wall_ms``,
    ``child_sum_ms`` and clamped ``parallel_overlap_ms``.
    """

    def __init__(self, clock: Clock = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._start = clock()
        self._stopped_at: float | None = None
        self._spans: list[SpanRecord] = []

    @property
    def spans(self) -> tuple[SpanRecord, ...]:
        """Return an immutable snapshot of the recorded child spans."""

        with self._lock:
            return tuple(self._spans)

    def _offset_ms(self, timestamp: float) -> int:
        return elapsed_ms(self._start, timestamp)

    def record_span(
        self,
        name: str,
        start_monotonic: float,
        end_monotonic: float | None = None,
    ) -> SpanRecord:
        """Record a child span and return its immutable :class:`SpanRecord`.

        ``end_monotonic`` defaults to ``clock()``. If the clock moved
        backwards, the span duration is clamped to ``0``. Offsets are
        measured from the collector's start anchor and never go negative.
        """

        if end_monotonic is None:
            end_monotonic = self._clock()
        effective_end = max(start_monotonic, end_monotonic)
        start_ms = max(0, self._offset_ms(start_monotonic))
        duration_ms = elapsed_ms(start_monotonic, effective_end)
        record = SpanRecord(
            name=name,
            start_ms=start_ms,
            end_ms=start_ms + duration_ms,
            duration_ms=duration_ms,
        )
        with self._lock:
            self._spans.append(record)
        return record

    @contextmanager
    def span(self, name: str) -> Generator[None]:
        """Record a child span around the ``with`` block's execution."""

        start = self._clock()
        try:
            yield
        finally:
            end = self._clock()
            self.record_span(name, start, end)

    def _summary_for_end(self, end: float, durations: list[int]) -> TimingSummary:
        wall = elapsed_ms(self._start, end)
        return compute_timing_summary(wall, durations)

    def wall_ms(self) -> int:
        """Return the parent's elapsed time in ms (frozen after :meth:`stop`)."""

        with self._lock:
            end = self._stopped_at
            if end is None:
                end = self._clock()
        return elapsed_ms(self._start, end)

    def summary(self) -> TimingSummary:
        """Return the current timing summary without stopping the parent."""

        with self._lock:
            end = self._stopped_at
            if end is None:
                end = self._clock()
            durations = [span.duration_ms for span in self._spans]
        return self._summary_for_end(end, durations)

    def stop(self) -> TimingSummary:
        """Stop the parent span (idempotently) and return its summary."""

        with self._lock:
            if self._stopped_at is None:
                self._stopped_at = self._clock()
            end = self._stopped_at
            durations = [span.duration_ms for span in self._spans]
        return self._summary_for_end(end, durations)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()
