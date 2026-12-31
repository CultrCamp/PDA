import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import LLMSlotStore, LLMSlotUnavailable
from pda_providers.llm import (
    CancelResult,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMRequest,
    LLMTextDelta,
)
from pda_providers.mock_llm import MockLLMProvider


class ProcessMockProvider(MockLLMProvider):
    """The mock remote state stays outside each gateway process."""

    def __init__(self, state: Path, *, pause: bool = False) -> None:
        super().__init__(model="test-model", deltas=())
        self._state = state
        self._pause = pause

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        with (self._state / "submissions").open("a", encoding="utf-8") as log:
            log.write(f"{request.request_id}\n")
        active = self._state / "remote-active"
        # Opening exclusively detects even a single overlapping remote attempt.
        with active.open("x", encoding="utf-8") as marker:
            marker.write(str(request.request_id))
        yield LLMTextDelta(request.request_id, "mock text")
        if self._pause:
            await asyncio.Event().wait()
        active.unlink()
        yield LLMCompleted(request.request_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        with (self._state / "cancel-attempts").open("a", encoding="utf-8") as log:
            log.write(f"{request_id}\n")
        terminated = self._state / f"terminated-{request_id}"
        return (
            CancelResult.CONFIRMED if terminated.exists() else CancelResult.UNCONFIRMED
        )


def make_request() -> LLMRequest:
    return LLMRequest(uuid4(), "test-model", (LLMMessage("user", "synthetic prompt"),))


async def collect(gateway: LLMGateway, request: LLMRequest) -> list[LLMEvent]:
    return [event async for event in gateway.stream(request)]


def run_owner(
    state: Path, subscription_id: UUID, request: LLMRequest, ready: Connection
) -> None:
    async def run() -> None:
        store = LLMSlotStore(state / "gateway", subscription_id=subscription_id)
        gateway = LLMGateway(
            ProcessMockProvider(state, pause=True), slot_store=store, timeout_seconds=60
        )
        async with aclosing(gateway.stream(request)) as stream:
            assert await anext(stream) == LLMTextDelta(request.request_id, "mock text")
            assert store.request_id() == request.request_id
            with ready:
                ready.send(request.request_id)
            await anext(stream)

    asyncio.run(run())


def run_restarted_gateway(
    state: Path,
    subscription_id: UUID,
    previous_id: UUID,
    next_request: LLMRequest,
    expected: CancelResult,
) -> None:
    async def run() -> None:
        store = LLMSlotStore(state / "gateway", subscription_id=subscription_id)
        gateway = LLMGateway(
            ProcessMockProvider(state), slot_store=store, timeout_seconds=2
        )
        assert gateway.active_request_id == previous_id
        with pytest.raises(LLMGatewayBusy):
            await collect(gateway, next_request)
        assert await gateway.confirm_termination(previous_id) is expected
        if expected is CancelResult.UNCONFIRMED:
            with pytest.raises(LLMGatewayBusy):
                await collect(gateway, next_request)
        else:
            assert (await collect(gateway, next_request))[-1] == LLMCompleted(
                next_request.request_id
            )

    asyncio.run(run())


def stop_process(process: BaseProcess) -> None:
    if process.is_alive():
        process.kill()
        process.join(10)
    process.close()


def test_live_owner_and_restart_block_submission_until_remote_termination(
    tmp_path: Path,
) -> None:
    context = get_context("spawn")
    subscription_id = uuid4()
    first, second = make_request(), make_request()
    directory = tmp_path / "gateway"
    store = LLMSlotStore.initialize(directory, subscription_id=subscription_id)
    provider = ProcessMockProvider(tmp_path)
    competing = LLMGateway(provider, slot_store=store, timeout_seconds=2)

    reader, writer = context.Pipe(duplex=False)
    with reader, writer:
        owner = context.Process(
            target=run_owner, args=(tmp_path, subscription_id, first, writer)
        )
        owner.start()
        writer.close()
        try:
            assert reader.poll(10), "Mock owner did not start"
            assert reader.recv() == first.request_id
            assert store.request_id() == first.request_id
            with pytest.raises(LLMGatewayBusy):
                asyncio.run(collect(competing, second))
            assert (
                asyncio.run(competing.confirm_termination(first.request_id))
                is CancelResult.UNCONFIRMED
            )
            assert not (tmp_path / "cancel-attempts").exists()
            owner.kill()
            owner.join(10)
            assert owner.exitcode not in (None, 0)
        finally:
            stop_process(owner)

    remote_active = tmp_path / "remote-active"
    assert remote_active.read_text(encoding="utf-8") == str(first.request_id)
    for result in (CancelResult.UNCONFIRMED, CancelResult.CONFIRMED):
        if result is CancelResult.CONFIRMED:
            assert store.request_id() == first.request_id
            assert (tmp_path / "submissions").read_text().splitlines() == [
                str(first.request_id)
            ]
            remote_active.unlink()
            (tmp_path / f"terminated-{first.request_id}").touch()

        restarted = context.Process(
            target=run_restarted_gateway,
            args=(tmp_path, subscription_id, first.request_id, second, result),
        )
        restarted.start()
        try:
            restarted.join(10)
            assert restarted.exitcode == 0
        finally:
            stop_process(restarted)

    assert (tmp_path / "submissions").read_text().splitlines() == [
        str(first.request_id),
        str(second.request_id),
    ]
    assert (tmp_path / "cancel-attempts").read_text().splitlines() == [
        str(first.request_id)
    ] * 2
    assert store.request_id() is None


@pytest.mark.parametrize(
    ("filename", "error"),
    [
        ("slot.sqlite3", SQLAlchemyError),
        ("slot.lock", FileNotFoundError),
    ],
)
def test_missing_slot_state_blocks_provider_and_is_not_recreated(
    tmp_path: Path, filename: str, error: type[Exception]
) -> None:
    directory = tmp_path / "gateway"
    subscription_id = uuid4()
    LLMSlotStore.initialize(directory, subscription_id=subscription_id)
    (directory / filename).unlink()
    reopened = LLMSlotStore(directory, subscription_id=subscription_id)
    gateway = LLMGateway(
        ProcessMockProvider(tmp_path), slot_store=reopened, timeout_seconds=2
    )

    with pytest.raises(error):
        asyncio.run(collect(gateway, make_request()))
    with pytest.raises(FileExistsError):
        LLMSlotStore.initialize(directory, subscription_id=subscription_id)
    assert not (directory / filename).exists()
    assert not (tmp_path / "submissions").exists()


def test_different_subscription_cannot_reuse_store(tmp_path: Path) -> None:
    directory = tmp_path / "gateway"
    LLMSlotStore.initialize(directory, subscription_id=uuid4())
    reopened = LLMSlotStore(directory, subscription_id=uuid4())
    gateway = LLMGateway(
        ProcessMockProvider(tmp_path), slot_store=reopened, timeout_seconds=2
    )

    with pytest.raises(LLMSlotUnavailable):
        asyncio.run(collect(gateway, make_request()))
    assert not (tmp_path / "submissions").exists()


def test_slot_initialize_cleans_up_staging_on_mid_init_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pda_agent_runtime import llm_slot

    directory = tmp_path / "gateway"
    subscription_id = uuid4()
    original = llm_slot._initialize_schema

    async def failing_schema(engine, subscription_id: UUID, now: str) -> None:
        del subscription_id, now
        async with engine.connect() as connection:
            await connection.execute(text("CREATE TABLE partial (id INTEGER)"))
            await connection.commit()
        raise RuntimeError("simulated mid-initialization failure")

    monkeypatch.setattr(llm_slot, "_initialize_schema", failing_schema)
    with pytest.raises(RuntimeError, match="simulated mid-initialization failure"):
        LLMSlotStore.initialize(directory, subscription_id=subscription_id)
    assert not directory.exists()
    assert list(tmp_path.iterdir()) == []

    monkeypatch.setattr(llm_slot, "_initialize_schema", original)
    store = LLMSlotStore.initialize(directory, subscription_id=subscription_id)
    try:
        assert store.state().lifecycle_state == "idle"
    finally:
        store.close()
