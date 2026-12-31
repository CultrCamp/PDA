"""Test-only utilities for PDA logging (LOG-10).

This module is standard-library only and imports only from ``pda_logging``
itself. Production code must not import it; it exists so logging tests share
one deterministic event factory, capture sink, monotonic clock, and trace
isolation helper instead of duplicating private helpers.

Example::

    from pda_logging.testing import (
        FakeMonotonicClock,
        MemoryCaptureSink,
        isolated_trace_context,
        make_envelope,
        make_trace,
    )

    sink = MemoryCaptureSink()
    with isolated_trace_context(make_trace(job_id="job-test-0001")):
        sink.emit(make_envelope(event="job.started"))
    assert sink.find(event="job.started")[0].trace is None  # trace set by caller

    clock = FakeMonotonicClock(1000.0)
    timer = MonotonicTimer(clock)
    clock.advance_ms(250)
    assert timer.elapsed_ms() == 250
"""

from __future__ import annotations

import math
import threading
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from types import TracebackType
from typing import Any, Self

from pda_logging.context import (
    TraceCarrier,
    bind_trace,
    clear_trace,
)
from pda_logging.schema import EventEnvelope, LogLevel, parse_level

__all__ = [
    "DEFAULT_SPAN_ID",
    "DEFAULT_TIMESTAMP",
    "DEFAULT_TRACE_ID",
    "FakeMonotonicClock",
    "MemoryCaptureSink",
    "isolated_trace_context",
    "make_envelope",
    "make_trace",
]

DEFAULT_TRACE_ID = "trace-test-0001"
DEFAULT_SPAN_ID = "span-test-0001"
DEFAULT_TIMESTAMP = "2026-12-31T00:00:00Z"


def make_trace(**overrides: Any) -> TraceCarrier:
    """Return a synthetic :class:`TraceCarrier` for tests.

    ``trace_id`` and ``span_id`` default to deterministic synthetic IDs
    (:data:`DEFAULT_TRACE_ID` and :data:`DEFAULT_SPAN_ID`) unless overridden.
    Every other field (``job_id``, ``tool_call_id``, ``request_id``, and so
    on) stays ``None`` unless explicitly passed; no optional ID is fabricated.

    Example::

        carrier = make_trace(job_id="job-test-0001")
        assert carrier.trace_id == "trace-test-0001"
        assert carrier.job_id == "job-test-0001"
        assert carrier.tool_call_id is None
    """

    values: dict[str, Any] = {
        "trace_id": DEFAULT_TRACE_ID,
        "span_id": DEFAULT_SPAN_ID,
    }
    values.update(overrides)
    return TraceCarrier(**values)


def make_envelope(**overrides: Any) -> EventEnvelope:
    """Return a valid synthetic :class:`EventEnvelope` for tests.

    Defaults are deterministic so assertions never depend on the wall clock:
    ``component="test"``, ``level=LogLevel.INFO``, ``event="test.event"``,
    ``message="test event"``, ``outcome="ok"``, ``trace=None``, and
    ``timestamp=DEFAULT_TIMESTAMP``. Any envelope field can be overridden.

    Example::

        envelope = make_envelope(
            component="api",
            level=LogLevel.WARNING,
            trace=make_trace().to_dict(),
        )
        assert envelope.component == "api"
    """

    values: dict[str, Any] = {
        "timestamp": DEFAULT_TIMESTAMP,
        "level": LogLevel.INFO,
        "component": "test",
        "trace": None,
        "event": "test.event",
        "message": "test event",
        "outcome": "ok",
        "reason": None,
        "duration_ms": None,
        "fields": {},
    }
    values.update(overrides)
    return EventEnvelope(**values)


def _as_envelope(
    envelope: EventEnvelope | Mapping[str, Any],
) -> EventEnvelope:
    if isinstance(envelope, EventEnvelope):
        return envelope
    if isinstance(envelope, Mapping):
        return EventEnvelope.from_dict(envelope)
    raise TypeError("envelope must be an EventEnvelope or a mapping")


class MemoryCaptureSink:
    """Thread-safe in-memory sink that captures structured log events.

    Events are stored as immutable :class:`EventEnvelope` instances, so the
    sink is safe to share between threads. :attr:`events` and :attr:`dicts`
    return fresh snapshot lists; mutating a returned list never affects the
    captured state. :meth:`clear` resets the sink, and using the sink as a
    context manager clears it on exit (including when the block raises) so no
    residual events leak between tests.

    Example::

        sink = MemoryCaptureSink()
        sink.emit(make_envelope(event="test.started"))
        sink.write(make_envelope(event="test.finished").to_dict())
        assert len(sink.find(event="test.finished")) == 1
        assert sink.dicts[0]["event"] == "test.started"
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: list[EventEnvelope] = []

    def emit(self, envelope: EventEnvelope | Mapping[str, Any]) -> None:
        """Capture an envelope (or a serializable envelope mapping)."""

        event = _as_envelope(envelope)
        with self._lock:
            self._events.append(event)

    def write(self, envelope: EventEnvelope | Mapping[str, Any]) -> None:
        """Alias for :meth:`emit` for sink-style callers."""

        self.emit(envelope)

    @property
    def events(self) -> list[EventEnvelope]:
        """Return a snapshot list of captured envelopes."""

        with self._lock:
            return list(self._events)

    @property
    def dicts(self) -> list[dict[str, Any]]:
        """Return a snapshot list of serializable ``to_dict()`` mappings."""

        with self._lock:
            events = list(self._events)
        return [event.to_dict() for event in events]

    def find(
        self,
        *,
        event: str | None = None,
        component: str | None = None,
        level: str | LogLevel | None = None,
        outcome: str | None = None,
    ) -> list[EventEnvelope]:
        """Return captured envelopes matching all supplied filters.

        Omitted filters match any value. ``level`` accepts a :class:`LogLevel`
        or a supported level string such as ``"warning"``.

        Example::

            assert sink.find(component="api", level="error") == []
        """

        target_level = None if level is None else parse_level(level)
        events = self.events
        matches: list[EventEnvelope] = []
        for item in events:
            if event is not None and item.event != event:
                continue
            if component is not None and item.component != component:
                continue
            if target_level is not None and item.level != target_level:
                continue
            if outcome is not None and item.outcome != outcome:
                continue
            matches.append(item)
        return matches

    def clear(self) -> None:
        """Remove all captured events."""

        with self._lock:
            self._events.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.clear()


def _coerce_finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a real number")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite")
    return numeric


class FakeMonotonicClock:
    """Thread-safe deterministic monotonic clock for tests.

    Compatible with :data:`pda_logging.timing.Clock` (``Callable[[], float]``),
    so it can be passed to :class:`~pda_logging.timing.MonotonicTimer` and
    :class:`~pda_logging.timing.SpanCollector`. Time moves only when the test
    calls :meth:`advance`, :meth:`advance_ms`, or :meth:`set`, making
    ``duration_ms`` values 100% reproducible without sleeping.

    Example::

        clock = FakeMonotonicClock(1000.0)
        timer = MonotonicTimer(clock)
        clock.advance_ms(250)
        assert timer.elapsed_ms() == 250
    """

    def __init__(self, start: float = 0.0) -> None:
        self._lock = threading.Lock()
        self._now = _coerce_finite("start", start)

    @property
    def now(self) -> float:
        """Current clock reading in seconds."""

        with self._lock:
            return self._now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        """Move the clock forward by ``seconds`` and return the new reading."""

        delta = _coerce_finite("seconds", seconds)
        if delta < 0:
            raise ValueError("advance requires a non-negative number of seconds")
        with self._lock:
            self._now += delta
            return self._now

    def advance_ms(self, ms: float) -> float:
        """Move the clock forward by ``ms`` milliseconds and return the reading."""

        delta = _coerce_finite("ms", ms)
        if delta < 0:
            raise ValueError(
                "advance_ms requires a non-negative number of milliseconds"
            )
        with self._lock:
            self._now += delta / 1000.0
            return self._now

    def set(self, value: float) -> float:
        """Set the clock to ``value`` seconds and return the new reading.

        Explicitly setting the clock may move it backwards, which is useful
        for deterministic jitter tests.
        """

        numeric = _coerce_finite("value", value)
        with self._lock:
            self._now = numeric
            return self._now


@contextmanager
def isolated_trace_context(
    carrier: TraceCarrier | None = None,
) -> Generator[TraceCarrier | None]:
    """Run a block with a clean trace context and clear it on exit.

    Any existing trace binding is cleared on entry. When ``carrier`` is given
    it is bound for the block; otherwise no trace is active. On exit the
    context is cleared again, even when the block raises, so no residual trace
    leaks between tests.

    Example::

        with isolated_trace_context(make_trace(job_id="job-test-0001")):
            assert get_trace() is not None
        assert get_trace() is None
    """

    if carrier is not None and not isinstance(carrier, TraceCarrier):
        raise TypeError("carrier must be a TraceCarrier or None")
    clear_trace()
    if carrier is not None:
        bind_trace(carrier)
    try:
        yield carrier
    finally:
        clear_trace()
