import asyncio
from collections.abc import AsyncGenerator
from functools import partial

import pytest

from pda_request_queue import QueueConfig, RequestQueue, RequestQueueFull


def test_queue_defaults_and_invalid_bounds() -> None:
    queue = RequestQueue()
    assert (queue.config.concurrency, queue.config.buffer_size) == (1, 20)
    with pytest.raises(ValueError, match="concurrency"):
        QueueConfig(concurrency=0)
    with pytest.raises(ValueError, match="concurrency"):
        QueueConfig(concurrency=-1)
    with pytest.raises(ValueError, match="buffer_size"):
        QueueConfig(buffer_size=-1)


def test_default_queue_runs_fifo_and_rejects_beyond_twenty_waiters() -> None:
    async def run() -> None:
        queue = RequestQueue()
        release_first = asyncio.Event()
        started: list[int] = []

        async def job(index: int) -> int:
            started.append(index)
            if index == 0:
                await release_first.wait()
            return index

        requests = [
            asyncio.create_task(queue.submit(partial(job, index)))
            for index in range(21)
        ]
        await asyncio.sleep(0)

        assert (queue.inflight, queue.depth) == (1, 20)
        assert started == [0]
        with pytest.raises(RequestQueueFull) as raised:
            await asyncio.wait_for(queue.submit(partial(job, 21)), timeout=1)
        assert raised.value.code == "REQUEST_QUEUE_FULL"

        release_first.set()
        assert await asyncio.wait_for(asyncio.gather(*requests), timeout=1) == list(
            range(21)
        )
        assert started == list(range(21))
        assert (queue.inflight, queue.depth) == (0, 0)

    asyncio.run(run())


def test_cancelled_waiter_and_cancellation_after_handoff_free_capacity() -> None:
    async def run() -> None:
        queue = RequestQueue(QueueConfig(buffer_size=2))
        release_first = asyncio.Event()
        started: list[str] = []

        async def job(name: str) -> None:
            started.append(name)
            if name == "first":
                await release_first.wait()

        first = asyncio.create_task(queue.submit(partial(job, "first")))
        queued = asyncio.create_task(queue.submit(partial(job, "queued")))
        handoff = asyncio.create_task(queue.submit(partial(job, "handoff")))
        await asyncio.sleep(0)

        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        assert queue.depth == 1

        successor = asyncio.create_task(queue.submit(partial(job, "successor")))
        await asyncio.sleep(0)

        release_first.set()
        # The first job exits and grants a slot before the handoff task resumes.
        asyncio.get_running_loop().call_soon(handoff.cancel)
        with pytest.raises(asyncio.CancelledError):
            await handoff
        await asyncio.wait_for(asyncio.gather(first, successor), timeout=1)
        assert started == ["first", "successor"]
        assert (queue.inflight, queue.depth) == (0, 0)

    asyncio.run(run())


def test_cancelled_waiter_makes_buffer_space_before_its_task_resumes() -> None:
    async def run() -> None:
        queue = RequestQueue(QueueConfig(buffer_size=1))
        release_first = asyncio.Event()

        async def first_job() -> None:
            await release_first.wait()

        async def replacement() -> str:
            return "admitted"

        first = asyncio.create_task(queue.submit(first_job))
        cancelled = asyncio.create_task(queue.submit(replacement))
        await asyncio.sleep(0)
        assert (queue.inflight, queue.depth) == (1, 1)

        cancelled.cancel()
        asyncio.get_running_loop().call_soon(release_first.set)
        async with asyncio.timeout(1):
            assert await queue.submit(replacement) == "admitted"

        with pytest.raises(asyncio.CancelledError):
            await cancelled
        await first
        assert (queue.inflight, queue.depth) == (0, 0)

    asyncio.run(run())


def test_reconfiguring_capacity_preserves_waiters_and_reports_queue_state() -> None:
    async def run() -> None:
        changes: list[tuple[int, int, bool]] = []

        def observe(depth: int, inflight: int, rejected: bool) -> None:
            changes.append((depth, inflight, rejected))

        queue = RequestQueue(on_change=observe)
        finish = asyncio.Event()
        started: list[int] = []

        async def job(index: int) -> None:
            started.append(index)
            await finish.wait()

        requests = [
            asyncio.create_task(queue.submit(partial(job, index))) for index in range(4)
        ]
        await asyncio.sleep(0)
        assert changes[-1] == (3, 1, False)

        queue.update_config(QueueConfig(concurrency=3, buffer_size=0))
        await asyncio.sleep(0)
        assert started == [0, 1, 2]
        assert changes[-1] == (1, 3, False)

        with pytest.raises(RequestQueueFull):
            await asyncio.wait_for(queue.submit(partial(job, 4)), timeout=1)
        assert changes[-1] == (1, 3, True)
        assert sum(rejected for _, _, rejected in changes) == 1

        finish.set()
        await asyncio.wait_for(asyncio.gather(*requests), timeout=1)
        assert started == [0, 1, 2, 3]
        assert changes[-1] == (0, 0, False)

    asyncio.run(run())


@pytest.mark.parametrize("end", ["exhaust", "close", "cancel"])
def test_stream_holds_slot_through_source_cleanup(end: str) -> None:
    async def run() -> None:
        queue = RequestQueue()
        continue_source = asyncio.Event()
        requested_more = asyncio.Event()
        closed: list[str] = []

        async def source() -> AsyncGenerator[str]:
            try:
                yield "first chunk"
                requested_more.set()
                await continue_source.wait()
                yield "last chunk"
            finally:
                await asyncio.sleep(0)
                closed.append("source")

        async def next_job() -> None:
            closed.append("next job")

        async with queue.stream(source) as response:
            assert await anext(response) == "first chunk"
            successor = asyncio.create_task(queue.submit(next_job))
            await asyncio.sleep(0)
            assert (queue.inflight, queue.depth) == (1, 1)
            assert closed == []

            if end == "exhaust":
                continue_source.set()
                assert await anext(response) == "last chunk"
                assert (queue.inflight, queue.depth) == (1, 1)
                with pytest.raises(StopAsyncIteration):
                    await anext(response)
            elif end == "close":
                await response.aclose()
            else:

                async def read_next() -> str:
                    return await anext(response)

                reading = asyncio.create_task(read_next())
                await asyncio.wait_for(requested_more.wait(), timeout=1)
                reading.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await reading

        await asyncio.wait_for(successor, timeout=1)
        assert closed == ["source", "next job"]
        assert (queue.inflight, queue.depth) == (0, 0)

    asyncio.run(run())


def test_cancelling_stream_consumer_between_items_closes_source() -> None:
    async def run() -> None:
        queue = RequestQueue()
        processing = asyncio.Event()
        closed = asyncio.Event()

        async def source() -> AsyncGenerator[str]:
            try:
                yield "chunk"
            finally:
                closed.set()

        async def consume() -> None:
            async with queue.stream(source) as response:
                async for _ in response:
                    processing.set()
                    await asyncio.Future()

        consumer = asyncio.create_task(consume())
        await asyncio.wait_for(processing.wait(), timeout=1)
        consumer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await consumer

        assert closed.is_set()
        assert (queue.inflight, queue.depth) == (0, 0)

    asyncio.run(run())
