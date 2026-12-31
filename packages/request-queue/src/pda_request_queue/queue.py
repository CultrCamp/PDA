"""Bounded FIFO request scheduling for asyncio providers (ADR-024)."""

import asyncio
import logging
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass

from pda_logging.context import (
    TraceCarrier,
    child_span,
    get_trace,
    trace_scope,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _QueuedTrace:
    """Trace snapshot captured when a job is enqueued (LOG-22).

    ``carrier.trace_id`` and ``carrier.span_id`` (the parent span of the
    queued job) are carried across the queue boundary. Missing fields stay
    ``None``; the queue never fabricates a ``job_id``, and the worker binds
    the real persisted job ID when the job exists.
    """

    carrier: TraceCarrier


def _capture_queued_trace() -> _QueuedTrace | None:
    """Capture the active trace for a queued job without fabricating IDs."""

    current = get_trace()
    if current is None or current.trace_id is None:
        return None
    return _QueuedTrace(current)


@contextmanager
def _job_trace_scope(queued: _QueuedTrace | None) -> Generator[None]:
    """Bind the queued job's child span without fabricating missing IDs."""

    if queued is None:
        yield
        return
    parent = queued.carrier
    with trace_scope(parent), child_span():
        yield


@dataclass(frozen=True, slots=True)
class QueueConfig:
    concurrency: int = 1
    buffer_size: int = 20

    def __post_init__(self) -> None:
        if type(self.concurrency) is not int or self.concurrency < 1:
            raise ValueError("concurrency must be an integer >= 1")
        if type(self.buffer_size) is not int or self.buffer_size < 0:
            raise ValueError("buffer_size must be an integer >= 0")


class RequestQueueFull(Exception):
    code = "REQUEST_QUEUE_FULL"


class RequestQueue:
    """Bound running jobs and waiting jobs independently on one event loop."""

    def __init__(
        self,
        config: QueueConfig = QueueConfig(),
        *,
        on_change: Callable[[int, int, bool], None] | None = None,
    ) -> None:
        self._config = config
        self._waiters: deque[asyncio.Future[None]] = deque()
        self._inflight = 0
        self._on_change = on_change

    @property
    def config(self) -> QueueConfig:
        return self._config

    @property
    def depth(self) -> int:
        return len(self._waiters)

    @property
    def inflight(self) -> int:
        return self._inflight

    def update_config(self, config: QueueConfig) -> None:
        """Apply new limits and grant free slots to existing waiters first."""
        self._config = config
        self._grant_waiting_slots()
        self._notify()

    def _notify(self, *, rejected: bool = False) -> None:
        if self._on_change is not None:
            try:
                self._on_change(self.depth, self.inflight, rejected)
            # Observability failures must not interrupt slot ownership changes.
            except Exception:  # noqa: BLE001
                logger.warning("Provider request queue observer failed")

    def _grant_waiting_slots(self) -> None:
        while self._waiters and self._inflight < self._config.concurrency:
            waiter = self._waiters.popleft()
            if waiter.cancelled():
                continue
            self._inflight += 1
            waiter.set_result(None)

    async def _acquire(self) -> None:
        if self._inflight < self._config.concurrency and not self._waiters:
            self._inflight += 1
            self._notify()
            return

        if self._waiters and self.depth >= self._config.buffer_size:
            # A task can cancel its future before resuming to remove it.
            self._waiters = deque(
                waiter for waiter in self._waiters if not waiter.cancelled()
            )
        if self.depth >= self._config.buffer_size:
            self._notify(rejected=True)
            raise RequestQueueFull("Provider request queue is full")

        waiter = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        self._notify()
        try:
            await waiter
        except asyncio.CancelledError:
            if waiter in self._waiters:
                self._waiters.remove(waiter)
            elif not waiter.cancelled():
                # Cancellation beat the task resumption after a granted slot.
                self._inflight -= 1
                self._grant_waiting_slots()
            self._notify()
            raise

    @asynccontextmanager
    async def _slot(
        self, queued_trace: _QueuedTrace | None = None
    ) -> AsyncGenerator[None]:
        await self._acquire()
        try:
            with _job_trace_scope(queued_trace):
                yield
        finally:
            self._inflight -= 1
            self._grant_waiting_slots()
            self._notify()

    async def submit[T](self, job: Callable[[], Awaitable[T]]) -> T:
        """Run an awaitable job after acquiring a slot."""
        queued_trace = _capture_queued_trace()
        async with self._slot(queued_trace):
            return await job()

    @asynccontextmanager
    async def stream[T](
        self, job: Callable[[], AsyncGenerator[T]]
    ) -> AsyncGenerator[AsyncGenerator[T]]:
        """Open a scoped stream that closes if the consumer exits early.

        The slot spans iteration, including source cleanup on exhaustion.
        Exiting the context also closes a stream suspended between items.
        """
        queued_trace = _capture_queued_trace()
        async with aclosing(self._run_stream(job, queued_trace)) as stream:
            yield stream

    async def _run_stream[T](
        self,
        job: Callable[[], AsyncGenerator[T]],
        queued_trace: _QueuedTrace | None = None,
    ) -> AsyncGenerator[T]:
        async with self._slot(queued_trace), aclosing(job()) as source:
            async for item in source:
                yield item
