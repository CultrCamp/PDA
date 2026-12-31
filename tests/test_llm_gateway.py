import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest

from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMProviderError,
    LLMRateLimited,
    LLMRequest,
    LLMRequestQueueFull,
    LLMTextDelta,
    LLMTimeout,
    UnsupportedLLMModel,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_providers.openai_compatible import (
    OpenAICompatibleConfig,
    OpenAICompatibleLLMProvider,
)
from pda_request_queue import QueueConfig


class BlockingMockProvider:
    """A remote execution can outlive closure of its local stream."""

    def __init__(self) -> None:
        self.started: list[UUID] = []
        self.remote_active: set[UUID] = set()
        self.peak_active = 0
        self.first_started = asyncio.Event()
        self.finish_first = asyncio.Event()
        self.cancel_attempts: list[UUID] = []
        self.cancel_started = asyncio.Event()
        self.cancel_reply = asyncio.Event()
        self.cancel_reply.set()
        self.cancel_confirmed = False

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({"test-model"}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        request_id = request.request_id
        self.started.append(request_id)
        self.remote_active.add(request_id)
        self.peak_active = max(self.peak_active, len(self.remote_active))
        first = len(self.started) == 1
        if first:
            self.first_started.set()
        yield LLMTextDelta(request_id, "mock text")
        if first:
            await self.finish_first.wait()
        self.remote_active.remove(request_id)
        yield LLMCompleted(request_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        self.cancel_attempts.append(request_id)
        self.cancel_started.set()
        await self.cancel_reply.wait()
        if self.cancel_confirmed and request_id in self.remote_active:
            self.remote_active.remove(request_id)
            return CancelResult.CONFIRMED
        return CancelResult.UNCONFIRMED


def make_request(model: str = "test-model") -> LLMRequest:
    return LLMRequest(uuid4(), model, (LLMMessage("user", "synthetic prompt"),))


@pytest.fixture
def slot_store(tmp_path: Path) -> LLMSlotStore:
    return LLMSlotStore.initialize(tmp_path / "gateway", subscription_id=uuid4())


async def collect(gateway: LLMGateway, request: LLMRequest) -> list[LLMEvent]:
    return [event async for event in gateway.stream(request)]


def test_local_queue_rejection_leaves_gateway_slot_idle(
    slot_store: LLMSlotStore,
) -> None:
    async def run() -> None:
        discovering = asyncio.Event()
        finish_discovery = asyncio.Event()
        requests: list[str] = []

        async def handle(request: httpx2.Request) -> httpx2.Response:
            requests.append(request.method)
            if request.method == "GET":
                discovering.set()
                await finish_discovery.wait()
                return httpx2.Response(200, json={"data": [{"id": "test-model"}]})
            return httpx2.Response(200, content=b"data: [DONE]\n\n")

        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig(
                "https://llm.example.test/v1", queue=QueueConfig(buffer_size=0)
            ),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handle),
        )
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=1)
        models = asyncio.create_task(provider.capabilities())
        await asyncio.wait_for(discovering.wait(), timeout=1)

        with pytest.raises(LLMRequestQueueFull):
            await collect(gateway, make_request())
        assert gateway.slot_state().lifecycle_state == "idle"
        assert gateway.slot_state().owner_epoch == 0
        assert requests == ["GET"]

        finish_discovery.set()
        await asyncio.wait_for(models, timeout=1)
        request = make_request()
        async with aclosing(gateway.stream(request)) as stream:
            assert await anext(stream) == LLMCompleted(request.request_id)
            assert (await provider.capabilities()).text_models == {"test-model"}

    asyncio.run(run())


@pytest.mark.parametrize("outcome", ["complete", "cancel", "busy"])
def test_gateway_claims_durable_slot_only_after_provider_queue_wait(
    slot_store: LLMSlotStore, outcome: str
) -> None:
    async def run() -> None:
        discovering = asyncio.Event()
        finish_discovery = asyncio.Event()
        request = make_request()
        http_calls: list[str] = []

        async def handle(http_request: httpx2.Request) -> httpx2.Response:
            http_calls.append(http_request.method)
            if http_request.method == "GET":
                discovering.set()
                await finish_discovery.wait()
                return httpx2.Response(200, json={"data": [{"id": "test-model"}]})
            assert slot_store.request_id() == request.request_id
            assert slot_store.state().owner_epoch == 1
            return httpx2.Response(200, content=b"data: [DONE]\n\n")

        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig("https://llm.example.test/v1"),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handle),
        )
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=1)
        winner = make_request()

        async def collect_queued() -> list[LLMEvent]:
            if outcome == "busy":
                with pytest.raises(LLMGatewayBusy):
                    await collect(gateway, request)
                return []
            return await collect(gateway, request)

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(provider.capabilities())
            await discovering.wait()
            queued = tasks.create_task(collect_queued())
            await asyncio.sleep(0)
            assert not queued.done()
            with slot_store.locked() as slot:
                assert slot is not None
                assert slot.state().lifecycle_state == "idle"
                assert slot.state().owner_epoch == 0
            assert http_calls == ["GET"]

            if outcome == "cancel":
                queued.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await queued
            elif outcome == "busy":
                with slot_store.locked() as slot:
                    assert slot is not None
                    assert slot.claim(winner.request_id) == 1

            finish_discovery.set()

        if outcome == "busy":
            assert http_calls == ["GET"]
            assert slot_store.request_id() == winner.request_id
            assert slot_store.state().owner_epoch == 1
            await provider.capabilities()  # Queue capacity was returned by the loser.
            return
        if outcome == "cancel":
            assert http_calls == ["GET"]
            assert slot_store.state().owner_epoch == 0
            assert (await collect(gateway, request))[-1] == LLMCompleted(
                request.request_id
            )
        else:
            assert queued.result()[-1] == LLMCompleted(request.request_id)
        assert http_calls == ["GET", "POST"]
        assert slot_store.state().lifecycle_state == "idle"

    asyncio.run(asyncio.wait_for(run(), timeout=4))


def test_concurrent_request_cannot_reach_provider_until_completion(
    slot_store: LLMSlotStore,
) -> None:
    async def run() -> None:
        provider = BlockingMockProvider()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=2)
        first, second = make_request(), make_request()
        async with asyncio.TaskGroup() as tasks:
            active = tasks.create_task(collect(gateway, first))
            await provider.first_started.wait()
            with pytest.raises(LLMGatewayBusy):
                await collect(gateway, second)
            assert provider.started == [first.request_id]
            assert gateway.active_request_id == first.request_id
            provider.finish_first.set()

        assert active.result()[-1] == LLMCompleted(first.request_id)
        assert gateway.active_request_id is None
        assert (await collect(gateway, second))[-1] == LLMCompleted(second.request_id)
        assert provider.started == [first.request_id, second.request_id]
        assert provider.peak_active == 1

    asyncio.run(asyncio.wait_for(run(), timeout=4))


def test_gateway_deadline_holds_slot_until_provider_confirms_termination(
    slot_store: LLMSlotStore,
) -> None:
    async def run() -> None:
        provider = BlockingMockProvider()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=0.1)
        first, second = make_request(), make_request()

        async with aclosing(gateway.stream(first)) as stream:
            assert await anext(stream) == LLMTextDelta(first.request_id, "mock text")
            with pytest.raises(LLMTimeout):
                await anext(stream)

        assert provider.remote_active == {first.request_id}
        assert (
            await gateway.confirm_termination(second.request_id)
            is CancelResult.UNCONFIRMED
        )
        assert provider.cancel_attempts == []
        assert (
            await gateway.confirm_termination(first.request_id)
            is CancelResult.UNCONFIRMED
        )
        assert gateway.active_request_id == first.request_id
        with pytest.raises(LLMGatewayBusy):
            await collect(gateway, second)
        assert provider.started == [first.request_id]

        provider.cancel_confirmed = True
        assert (
            await gateway.confirm_termination(first.request_id)
            is CancelResult.CONFIRMED
        )
        assert not provider.remote_active
        assert gateway.active_request_id is None
        assert (await collect(gateway, second))[-1] == LLMCompleted(second.request_id)
        assert provider.peak_active == 1

    asyncio.run(asyncio.wait_for(run(), timeout=4))


def test_active_cancel_timeout_keeps_slot_owned(slot_store: LLMSlotStore) -> None:
    async def run() -> None:
        provider = BlockingMockProvider()
        provider.cancel_reply.clear()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=0.1)
        first, other = make_request(), make_request()

        async with aclosing(gateway.stream(first)) as stream:
            await anext(stream)
            assert (
                await gateway.cancel_active(other.request_id)
                is CancelResult.UNCONFIRMED
            )
            assert (
                await gateway.cancel_active(first.request_id)
                is CancelResult.UNCONFIRMED
            )
            assert provider.cancel_attempts == [first.request_id]
            with pytest.raises(LLMGatewayBusy):
                await collect(gateway, other)

        assert gateway.active_request_id == first.request_id

    asyncio.run(asyncio.wait_for(run(), timeout=2))


def test_provider_timeout_after_partial_output_does_not_release_slot(
    slot_store: LLMSlotStore,
) -> None:
    async def run() -> None:
        provider = MockLLMProvider(
            model="test-model", deltas=("partial",), failure=LLMTimeout
        )
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=2)
        request = make_request()

        async with aclosing(gateway.stream(request)) as stream:
            assert await anext(stream) == LLMTextDelta(request.request_id, "partial")
            with pytest.raises(LLMTimeout):
                await anext(stream)

        assert (
            await gateway.confirm_termination(request.request_id)
            is CancelResult.UNCONFIRMED
        )
        assert gateway.active_request_id == request.request_id
        with pytest.raises(LLMGatewayBusy):
            await collect(gateway, make_request())

    asyncio.run(run())


def test_no_new_request_or_second_cancel_while_confirmation_is_in_flight(
    slot_store: LLMSlotStore,
) -> None:
    async def run() -> None:
        provider = BlockingMockProvider()
        provider.cancel_confirmed = True
        provider.cancel_reply.clear()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=2)
        first, second = make_request(), make_request()

        async with aclosing(gateway.stream(first)) as stream:
            await anext(stream)

        async with asyncio.TaskGroup() as tasks:
            confirmation = tasks.create_task(
                gateway.confirm_termination(first.request_id)
            )
            await provider.cancel_started.wait()
            assert (
                await gateway.confirm_termination(first.request_id)
                is CancelResult.UNCONFIRMED
            )
            with pytest.raises(LLMGatewayBusy):
                await collect(gateway, second)
            assert provider.cancel_attempts == [first.request_id]
            provider.cancel_reply.set()

        assert confirmation.result() is CancelResult.CONFIRMED
        assert (await collect(gateway, second))[-1] == LLMCompleted(second.request_id)
        assert provider.peak_active == 1

    asyncio.run(asyncio.wait_for(run(), timeout=4))


def test_confirmation_timeout_preserves_slot(slot_store: LLMSlotStore) -> None:
    async def run() -> None:
        provider = BlockingMockProvider()
        provider.cancel_reply.clear()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=0.1)
        first, second = make_request(), make_request()
        async with aclosing(gateway.stream(first)) as stream:
            await anext(stream)

        assert (
            await gateway.confirm_termination(first.request_id)
            is CancelResult.UNCONFIRMED
        )
        assert provider.remote_active == {first.request_id}
        with pytest.raises(LLMGatewayBusy):
            await collect(gateway, second)

        provider.cancel_confirmed = True
        provider.cancel_reply.set()
        assert (
            await gateway.confirm_termination(first.request_id)
            is CancelResult.CONFIRMED
        )
        assert (await collect(gateway, second))[-1] == LLMCompleted(second.request_id)

    asyncio.run(asyncio.wait_for(run(), timeout=4))


def test_cancelling_local_consumer_leaves_remote_slot_held(
    slot_store: LLMSlotStore,
) -> None:
    async def run() -> None:
        provider = BlockingMockProvider()
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=2)
        first = make_request()
        async with asyncio.TaskGroup() as tasks:
            consumer = tasks.create_task(collect(gateway, first))
            await provider.first_started.wait()
            consumer.cancel()
            with pytest.raises(asyncio.CancelledError):
                await consumer

        assert provider.remote_active == {first.request_id}
        assert gateway.active_request_id == first.request_id
        with pytest.raises(LLMGatewayBusy):
            await collect(gateway, make_request())
        assert provider.started == [first.request_id]

    asyncio.run(asyncio.wait_for(run(), timeout=4))


@pytest.mark.parametrize(
    "send_wrong_completion", [False, True], ids=["eof", "wrong-id"]
)
def test_missing_request_completion_keeps_slot(
    send_wrong_completion: bool, slot_store: LLMSlotStore
) -> None:
    class IncompleteMockProvider(MockLLMProvider):
        async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
            yield LLMTextDelta(request.request_id, "partial")
            if send_wrong_completion:
                yield LLMCompleted(uuid4())

    async def run() -> None:
        provider = IncompleteMockProvider(model="test-model", deltas=())
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=2)
        first = make_request()
        async with aclosing(gateway.stream(first)) as stream:
            assert await anext(stream) == LLMTextDelta(first.request_id, "partial")
            with pytest.raises(LLMProviderError):
                await anext(stream)

        assert gateway.active_request_id == first.request_id
        with pytest.raises(LLMGatewayBusy):
            await collect(gateway, make_request())

    asyncio.run(run())


@pytest.mark.parametrize(
    ("model", "failure", "error"),
    [
        ("unknown-model", None, UnsupportedLLMModel),
        ("test-model", LLMRateLimited, LLMRateLimited),
    ],
)
def test_rejection_before_execution_releases_slot(
    model: str,
    failure: type[LLMRateLimited] | None,
    error: type[LLMProviderError],
    slot_store: LLMSlotStore,
) -> None:
    async def run() -> None:
        provider = MockLLMProvider(model="test-model", deltas=(), failure=failure)
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=2)
        with pytest.raises(error):
            await collect(gateway, make_request(model))
        assert gateway.active_request_id is None

    asyncio.run(run())
