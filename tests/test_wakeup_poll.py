"""Bounded Redis wakeup polling and degraded fallback (Issue #36)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Self
from uuid import uuid4

import pytest
from redis.exceptions import RedisError

from pda_api.server import _DynamicWakeup
from pda_persistence.resources import Wakeup


class _BlpopRedis:
    def __init__(self, *, error: Exception | None = None, delay: float = 0.0) -> None:
        self._error = error
        self._delay = delay
        self.calls: list[float] = []

    async def blpop(self, key: str, timeout: float = 0) -> None:
        del key
        self.calls.append(timeout)
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error


@pytest.mark.parametrize(
    "error",
    [RedisError("down"), OSError("down"), TimeoutError()],
)
def test_wakeup_wait_falls_back_to_bounded_sleep(error: Exception) -> None:
    async def run() -> None:
        redis = _BlpopRedis(error=error)
        wakeup = Wakeup(redis, uuid4())
        started = time.monotonic()
        await wakeup.wait(0.02)
        elapsed = time.monotonic() - started
        assert redis.calls == [0.02]
        assert elapsed >= 0.02
        assert elapsed < 1.0

    asyncio.run(asyncio.wait_for(run(), timeout=2))


def test_wakeup_wait_bounds_hanging_redis_call() -> None:
    async def run() -> None:
        redis = _BlpopRedis(delay=5.0)
        wakeup = Wakeup(redis, uuid4())
        started = time.monotonic()
        await wakeup.wait(0.02)
        elapsed = time.monotonic() - started
        assert elapsed >= 0.02
        assert elapsed < 1.0

    asyncio.run(asyncio.wait_for(run(), timeout=2))


class _Pipeline:
    def __init__(self, redis: _SignalRedis) -> None:
        self._redis = redis

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        del exc
        return False

    def lpush(self, *args: object) -> Self:
        del args
        return self

    def ltrim(self, *args: object) -> Self:
        del args
        return self

    def expire(self, *args: object) -> Self:
        del args
        return self

    async def execute(self) -> list[int]:
        if self._redis.fail:
            raise RedisError("down")
        return [1, 1, 1]


class _SignalRedis:
    def __init__(self) -> None:
        self.fail = True

    def pipeline(self, transaction: bool = True) -> _Pipeline:
        del transaction
        return _Pipeline(self)


def test_wakeup_signal_logs_unavailable_only_on_transition(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def run() -> None:
        redis = _SignalRedis()
        wakeup = Wakeup(redis, uuid4())
        await wakeup.signal()
        await wakeup.signal()
        redis.fail = False
        await wakeup.signal()
        redis.fail = True
        await wakeup.signal()
        await wakeup.signal()

    with caplog.at_level(logging.WARNING, logger="pda_persistence.resources"):
        asyncio.run(asyncio.wait_for(run(), timeout=2))
    warnings = [
        record
        for record in caplog.records
        if "chat_wakeup_unavailable" in record.getMessage()
    ]
    assert len(warnings) == 2


def test_dynamic_wakeup_wait_without_redis_sleeps_bounded() -> None:
    async def run() -> None:
        wakeup = _DynamicWakeup(None, None, key_prefix="")  # type: ignore[arg-type]
        started = time.monotonic()
        await wakeup.wait(0.02)
        elapsed = time.monotonic() - started
        assert elapsed >= 0.02
        assert elapsed < 1.0

    asyncio.run(asyncio.wait_for(run(), timeout=2))
