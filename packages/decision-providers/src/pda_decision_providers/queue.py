"""Per-provider request queue with concurrency and buffer limits (ADR-022)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from pda_decision_providers.config import QueueConfig
from pda_decision_providers.errors import DecisionQueueFull

type _Job = Callable[[], Awaitable[Any]]


class RequestQueue:
    """Bounds in-flight executions and queued waiters.

    ``concurrency`` caps simultaneously running jobs. ``buffer_size`` caps the
    number of jobs waiting for a slot. A job arriving while the buffer is full
    is rejected immediately with ``DecisionQueueFull``.

    Slots are handed directly to a waiter when released, so a newly arriving
    job can never overtake an older waiter.
    """

    def __init__(
        self,
        config: QueueConfig,
        *,
        on_change: Callable[[int, int, bool], None] | None = None,
    ) -> None:
        self._config = config
        self._waiters: list[asyncio.Future[None]] = []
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
        """Apply new concurrency/buffer settings without dropping queued work."""
        self._config = config
        self._release_waiters()
        self._notify(rejected=False)

    def _notify(self, *, rejected: bool) -> None:
        if self._on_change is not None:
            self._on_change(self.depth, self._inflight, rejected)

    def _release_waiters(self) -> None:
        while self._waiters and self._inflight < self._config.concurrency:
            waiter = self._waiters.pop(0)
            if waiter.done():
                continue
            self._inflight += 1
            waiter.set_result(None)

    async def submit(self, job: _Job) -> Any:
        if self._inflight < self._config.concurrency and not self._waiters:
            self._inflight += 1
        elif len(self._waiters) < self._config.buffer_size:
            loop = asyncio.get_running_loop()
            waiter: asyncio.Future[None] = loop.create_future()
            self._waiters.append(waiter)
            self._notify(rejected=False)
            try:
                await waiter
            except asyncio.CancelledError:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)
                    waiter.cancel()
                elif waiter.done() and not waiter.cancelled():
                    # Slot was handed over just before cancellation; give it back.
                    self._inflight -= 1
                    self._release_waiters()
                self._notify(rejected=False)
                raise
        else:
            self._notify(rejected=True)
            raise DecisionQueueFull("Decision provider queue is full")

        self._notify(rejected=False)
        try:
            return await job()
        finally:
            self._inflight -= 1
            self._release_waiters()
            self._notify(rejected=False)
