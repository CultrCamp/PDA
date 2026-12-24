import asyncio
from contextlib import aclosing
from typing import Any, cast
from uuid import uuid4

import pytest

from pda_providers.llm import (
    CancelResult,
    LLMCompleted,
    LLMMessage,
    LLMNamedToolChoice,
    LLMProvider,
    LLMRateLimited,
    LLMRequest,
    LLMRequestActive,
    LLMRequestCancelled,
    LLMTextDelta,
    LLMTimeout,
    LLMToolCall,
    LLMToolCallDelta,
    LLMToolDefinition,
    UnsupportedLLMModel,
)
from pda_providers.mock_llm import MockLLMProvider


def make_request(model: str = "test-model") -> LLMRequest:
    return LLMRequest(uuid4(), model, (LLMMessage("user", "synthetic prompt"),))


def test_text_stream_advertises_model_and_completes_after_deltas() -> None:
    async def run() -> None:
        provider: LLMProvider = MockLLMProvider(model="test-model", deltas=("A", "B"))
        request = make_request()

        assert (await provider.capabilities()).text_models == {request.model}
        assert [event async for event in provider.stream(request)] == [
            LLMTextDelta(request.request_id, "A"),
            LLMTextDelta(request.request_id, "B"),
            LLMCompleted(request.request_id),
        ]

    asyncio.run(run())


def test_unsupported_model_yields_no_events() -> None:
    async def run() -> None:
        provider = MockLLMProvider(model="test-model", deltas=("A",))
        request = make_request(model="unsupported")

        with pytest.raises(UnsupportedLLMModel):
            await anext(provider.stream(request))
        assert await provider.cancel(request.request_id) is CancelResult.UNCONFIRMED

    asyncio.run(run())


@pytest.mark.parametrize(
    ("deltas", "failure"),
    [((), LLMRateLimited), (("partial",), LLMTimeout)],
)
def test_failed_stream_yields_no_completion(
    deltas: tuple[str, ...], failure: type[LLMRateLimited | LLMTimeout]
) -> None:
    async def run() -> None:
        provider = MockLLMProvider(model="test-model", deltas=deltas, failure=failure)
        request = make_request()
        events = []

        with pytest.raises(failure):
            async for event in provider.stream(request):
                events.append(event)

        assert events == [LLMTextDelta(request.request_id, delta) for delta in deltas]

    asyncio.run(run())


def test_confirmed_cancellation_stops_deltas_and_completion() -> None:
    async def run() -> None:
        provider = MockLLMProvider(model="test-model", deltas=("first", "late"))
        request = make_request()

        async with aclosing(provider.stream(request)) as stream:
            assert await anext(stream) == LLMTextDelta(request.request_id, "first")
            assert await provider.cancel(uuid4()) is CancelResult.UNCONFIRMED
            assert await provider.cancel(request.request_id) is CancelResult.CONFIRMED
            with pytest.raises(LLMRequestCancelled):
                await anext(stream)
            with pytest.raises(StopAsyncIteration):
                await anext(stream)

    asyncio.run(run())


def test_duplicate_stream_does_not_replace_active_request() -> None:
    async def run() -> None:
        provider = MockLLMProvider(model="test-model", deltas=("A", "B"))
        request = make_request()

        async with aclosing(provider.stream(request)) as stream:
            assert await anext(stream) == LLMTextDelta(request.request_id, "A")
            with pytest.raises(LLMRequestActive):
                await anext(provider.stream(request))
            assert await anext(stream) == LLMTextDelta(request.request_id, "B")

        assert await provider.cancel(request.request_id) is CancelResult.UNCONFIRMED

    asyncio.run(run())


def test_tool_calling_contract_validates_standard_fields() -> None:
    with pytest.raises(ValueError):
        LLMToolDefinition("")
    with pytest.raises(ValueError):
        LLMToolCall("", "f", "{}")
    with pytest.raises(ValueError):
        LLMToolCall("call_1", "f", cast(Any, {}))
    with pytest.raises(ValueError):
        LLMMessage("tool", "result")
    with pytest.raises(ValueError):
        LLMMessage("user", "hello", tool_call_id="call_1")
    with pytest.raises(ValueError):
        LLMMessage("user", "hello", tool_calls=(LLMToolCall("call_1", "f", "{}"),))
    with pytest.raises(ValueError):
        LLMToolCallDelta(uuid4(), index=-1)
    with pytest.raises(ValueError):
        LLMToolCallDelta(uuid4(), index=0, type=cast(Any, "web_search"))

    tool = LLMToolDefinition("get_weather")
    message = LLMMessage("user", "weather")
    with pytest.raises(ValueError):
        LLMRequest(uuid4(), "m", (message,), tool_choice="auto")
    with pytest.raises(ValueError):
        LLMRequest(uuid4(), "m", (message,), parallel_tool_calls=True)
    with pytest.raises(ValueError):
        LLMRequest(uuid4(), "m", (message,), tools=(tool, tool))
    with pytest.raises(ValueError):
        LLMRequest(
            uuid4(),
            "m",
            (message,),
            tools=(tool,),
            tool_choice=cast(Any, "bad"),
        )
    with pytest.raises(ValueError):
        LLMRequest(
            uuid4(),
            "m",
            (message,),
            tools=(tool,),
            tool_choice=LLMNamedToolChoice("missing"),
        )

    valid = LLMRequest(
        uuid4(),
        "m",
        (
            LLMMessage("user", "weather"),
            LLMMessage(
                "assistant",
                "",
                tool_calls=(LLMToolCall("call_1", "get_weather", "{}"),),
            ),
            LLMMessage("tool", '{"temp":20}', tool_call_id="call_1"),
        ),
        tools=(tool,),
        tool_choice=LLMNamedToolChoice("get_weather"),
        parallel_tool_calls=False,
    )
    assert valid.tools == (tool,)
    assert valid.parallel_tool_calls is False


def test_mock_provider_streams_tool_call_deltas_and_completion() -> None:
    async def run() -> None:
        calls = (LLMToolCall("call_1", "get_weather", '{"city":"Seoul"}'),)
        provider: LLMProvider = MockLLMProvider(
            model="test-model", deltas=(), tool_calls=calls
        )
        request = LLMRequest(
            uuid4(),
            "test-model",
            (LLMMessage("user", "weather"),),
            tools=(LLMToolDefinition("get_weather"),),
            tool_choice="auto",
        )
        events = [event async for event in provider.stream(request)]
        assert events == [
            LLMToolCallDelta(
                request.request_id,
                index=0,
                id="call_1",
                name="get_weather",
                arguments='{"city":"Seoul"}',
            ),
            LLMCompleted(
                request.request_id,
                finish_reason="tool_calls",
                tool_calls=calls,
            ),
        ]

    asyncio.run(run())
