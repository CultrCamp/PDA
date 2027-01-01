"""Local operation while Redis is unavailable (Issue #36)."""

from __future__ import annotations

import asyncio
from base64 import b64encode
from collections.abc import AsyncGenerator
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_bytes
from threading import Thread
from uuid import UUID, uuid4

import fakeredis
import pytest
from sqlalchemy import insert, select

from chat_fixture import seed, worker
from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.jobs import PostgresJobRepository
from pda_persistence.outbox import OutboxEvent, OutboxPoller, PostgresOutboxRepository
from pda_persistence.resources import open_chat
from pda_persistence.schema import job_attempt, outbox
from pda_persistence.settings import ChatSettings
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMRequest,
    LLMTextDelta,
)
from pda_scheduler import (
    JobState,
    NewJob,
    Priority,
    PriorityJobScheduler,
)

MIGRATIONS_DIR = Path("migrations")
T0 = datetime(2026, 12, 26, 0, 0, tzinfo=UTC)
MODEL = "degraded-model"


class _FakeRedisServer:
    def __init__(self) -> None:
        self._server = fakeredis.TcpFakeServer(("127.0.0.1", 0), server_version=(7,))
        # Windows request handlers block on readline; never join them on close.
        self._server.daemon_threads = True
        self._server.block_on_close = False
        self._thread = Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.url = f"redis://127.0.0.1:{self._server.server_address[1]}/0"
        self._stopped = False

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._server.shutdown()
        self._thread.join(timeout=5)
        self._server.server_close()

    def close(self) -> None:
        self.stop()


def _chat_settings(tmp_path: Path, dsn: str, redis_url: str) -> ChatSettings:
    settings = ChatSettings(
        schema_version=1,
        owner_id=uuid4(),
        postgres_ref=tmp_path / "postgres",
        redis_ref=tmp_path / "redis",
        chat_keys_ref=tmp_path / "keys.json",
        active_key_version=1,
        gateway_slot_directory=tmp_path / "worker-slot",
    )
    settings.postgres_ref.write_text(dsn)
    settings.redis_ref.write_text(redis_url)
    key = b64encode(token_bytes(32)).decode()
    settings.chat_keys_ref.write_text(f'{{"1":"{key}"}}')
    return settings


async def _wait_for_assistant(store, owner_id: UUID, turn_id: UUID) -> None:
    async with asyncio.timeout(15):
        while True:
            messages = await store.messages(owner_id, 0, 100)
            if any(
                message.turn_id == turn_id and message.role == "assistant"
                for message in messages
            ):
                return
            await asyncio.sleep(0.05)


class _BlockingProvider:
    def __init__(self) -> None:
        self.calls: list[UUID] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({MODEL}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.calls.append(request.request_id)
        yield LLMTextDelta(request.request_id, "partial")
        self.started.set()
        await self.release.wait()
        yield LLMCompleted(request.request_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.CONFIRMED


def _request() -> LLMRequest:
    return LLMRequest(uuid4(), MODEL, (LLMMessage("user", "synthetic hello"),))


def test_local_operation_survives_redis_stop(tmp_path: Path, postgres_dsn: str) -> None:
    asyncio.run(_exercise_degraded_redis(tmp_path, postgres_dsn))


async def _exercise_degraded_redis(tmp_path: Path, dsn: str) -> None:
    redis = _FakeRedisServer()
    db_engine = create_engine(dsn, pool_size=8, pool_timeout=5.0, command_timeout=5.0)
    sessions = create_sessionmaker(db_engine)
    try:
        settings = _chat_settings(tmp_path, dsn, redis.url)
        await seed(settings, migrations_dir=MIGRATIONS_DIR)

        async with open_chat(settings) as (store, wakeup):
            assert await wakeup.reachable() is True
            turn = await store.submit(
                settings.owner_id, uuid4(), "degraded redis hello", uuid4()
            )

            redis.stop()
            assert await wakeup.reachable() is False

            chat_worker = worker(store, settings, request_timeout_seconds=5.0)
            task = asyncio.create_task(chat_worker.run(wakeup, poll_interval=0.05))
            try:
                await _wait_for_assistant(store, settings.owner_id, turn.id)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            messages = await store.messages(settings.owner_id, 0, 100)
            assistant = [
                message
                for message in messages
                if message.turn_id == turn.id and message.role == "assistant"
            ]
            assert len(assistant) == 1
            assert assistant[0].text
            assert await wakeup.reachable() is False

            delivered: list[OutboxEvent] = []

            async def handle(event: OutboxEvent) -> None:
                delivered.append(event)

            event_id = uuid4()
            async with sessions() as session, session.begin():
                await session.execute(
                    insert(outbox).values(
                        event_id=event_id,
                        owner_id=settings.owner_id,
                        topic="degraded.test",
                        entity_type="test",
                        entity_id=uuid4(),
                        payload={"value": 1},
                        schema_version=1,
                        created_at=datetime.now(UTC),
                        trace_id=uuid4(),
                    )
                )
            outbox_repo = PostgresOutboxRepository(sessions)
            poller = OutboxPoller(
                outbox_repo, settings.owner_id, {"degraded.test": handle}
            )
            assert await poller.tick() == 1
            assert [event.event_id for event in delivered] == [event_id]

            repo_engine = create_engine(
                dsn, pool_size=10, pool_timeout=5.0, command_timeout=5.0
            )
            job_repo = PostgresJobRepository(
                create_sessionmaker(repo_engine),
                owner_id=settings.owner_id,
                dispose_engine=repo_engine,
            )
            try:
                scheduler = PriorityJobScheduler(
                    job_repo, clock=lambda: T0, rng=lambda: 0.0
                )
                enqueued = scheduler.enqueue(
                    NewJob(
                        kind="chat",
                        idempotency_key="degraded-claim",
                        priority=Priority.P2,
                    )
                )

                def claim(index: int):
                    return scheduler.claim(f"worker-{index}", now=T0)

                with ThreadPoolExecutor(max_workers=4) as pool:
                    results = list(pool.map(claim, range(4)))
                winners = [result for result in results if result is not None]
                assert len(winners) == 1
                assert winners[0][0].id == enqueued.job.id
                assert winners[0][1].epoch == 1
                stored = job_repo.get(enqueued.job.id)
                assert stored is not None
                assert stored.state is JobState.RUNNING
                assert stored.attempts == 1
                assert stored.lease_epoch == 1
                async with sessions() as session:
                    attempts = (
                        (await session.execute(select(job_attempt))).mappings().all()
                    )
                assert len(attempts) == 1
            finally:
                job_repo.close()

            slot_dir = tmp_path / "degraded-gateway-slot"
            slot_store = LLMSlotStore.initialize(slot_dir, subscription_id=uuid4())
            provider = _BlockingProvider()
            gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=5.0)
            first = _request()
            second = _request()
            stream = gateway.stream(first)
            first_event = await anext(stream)
            assert isinstance(first_event, LLMTextDelta)
            try:
                with pytest.raises(LLMGatewayBusy):
                    async for _ in gateway.stream(second):
                        pass
                provider.release.set()
                remaining = [event async for event in stream]
            finally:
                provider.release.set()
                await stream.aclose()
            assert isinstance(remaining[-1], LLMCompleted)
            assert provider.calls == [first.request_id]
            assert await wakeup.reachable() is False
    finally:
        redis.close()
        await db_engine.dispose()
