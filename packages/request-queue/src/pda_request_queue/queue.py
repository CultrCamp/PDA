"""Bounded FIFO request scheduling for asyncio providers (ADR-024)."""

import asyncio
import logging
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass

logger = logging.getLogger(__name__)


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
        self._release_waiters()
        self._notify()

    def _notify(self, *, rejected: bool = False) -> None:
        if self._on_change is not None:
            try:
                self._on_change(self.depth, self.inflight, rejected)
            # Observability failures must not interrupt slot ownership changes.
            except Exception:  # noqa: BLE001
                logger.warning("Provider request queue observer failed")

    def _release_waiters(self) -> None:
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
                self._release_waiters()
            self._notify()
            raise

    @asynccontextmanager
    async def _slot(self) -> AsyncGenerator[None]:
        await self._acquire()
        try:
            yield
        finally:
            self._inflight -= 1
            self._release_waiters()
            self._notify()

    async def submit[T](self, job: Callable[[], Awaitable[T]]) -> T:
        """Run an awaitable job after acquiring a slot."""
        async with self._slot():
            return await job()

    async def stream[T](
        self, job: Callable[[], AsyncGenerator[T]]
    ) -> AsyncGenerator[T]:
        """Hold a slot from first iteration until the source finishes closing.

        Use ``contextlib.aclosing`` when the consumer can stop early or be
        cancelled while processing an item between iterations.
        """
        async with self._slot(), aclosing(job()) as source:
            async for item in source:
                yield item
