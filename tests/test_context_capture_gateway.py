"""LLM Gateway context capture seam (ADR-032 / FR-13, issue #195)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing, asynccontextmanager
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from pda_agent_runtime.character_card import build_character_card_fill_request
from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_agent_runtime.neutral_calibration import NeutralCalibrationCaller
from pda_persistence.chat import EventType, Turn
from pda_persistence.postgres import Claim, PostgresChat
from pda_providers.capture import (
    CaptureMissingReason,
    CaptureStepRecord,
    ContextCaptureUnavailable,
)
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCaptureContext,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMProviderError,
    LLMRateLimited,
    LLMRequest,
    LLMRequestCancelled,
    LLMStreamRef,
    LLMTextDelta,
    LLMToolCall,
    LLMToolDefinition,
    LLMUsage,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_worker.chat import ChatWorker

MODEL = "mock-text"


class _RecordingWriter:
    def __init__(self, *, enabled: bool = True, fail: bool = False) -> None:
        self.enabled_value = enabled
        self.fail = fail
        self.fail_with: BaseException | None = None
        self.enabled_fail: BaseException | None = None
        self.missing_fail = False
        self.steps: list[CaptureStepRecord] = []
        self.missing: list[tuple[CaptureStepRecord, CaptureMissingReason]] = []
        self.slot_states: list[str] = []
        self.gateway: LLMGateway | None = None
        self.provider_id: UUID | None = None

    async def enabled(self, owner_id: UUID) -> bool:
        del owner_id
        if self.enabled_fail is not None:
            raise self.enabled_fail
        return self.enabled_value

    async def record(self, step: CaptureStepRecord) -> None:
        if self.gateway is not None:
            self.slot_states.append(self.gateway.slot_state().lifecycle_state)
        if self.fail_with is not None:
            raise self.fail_with
        if self.fail:
            raise RuntimeError("synthetic-capture-write-failure")
        self.steps.append(step)

    async def record_missing(
        self, step: CaptureStepRecord, *, reason: CaptureMissingReason
    ) -> None:
        if self.missing_fail:
            raise RuntimeError("synthetic-missing-write-failure")
        self.missing.append((step, reason))


class _ScriptedProvider:
    def __init__(self, scripts: list[dict[str, Any]]) -> None:
        self._scripts = scripts
        self.requests: list[LLMRequest] = []

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({MODEL}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.requests.append(request)
        script = self._scripts[min(len(self.requests) - 1, len(self._scripts) - 1)]
        provider = MockLLMProvider(
            model=MODEL,
            deltas=script.get("deltas", ()),
            tool_calls=script.get("tool_calls", ()),
            failure=script.get("failure"),
        )
        async for event in provider.stream(request):
            if isinstance(event, LLMCompleted) and "usage" in script:
                event = LLMCompleted(
                    event.request_id,
                    usage=script["usage"],
                    remote_id=script.get("remote_id"),
                    finish_reason=event.finish_reason,
                    tool_calls=event.tool_calls,
                )
            yield event

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


class _Tools:
    definitions = (
        LLMToolDefinition(
            name="lookup",
            description="Look up status",
            parameters={
                "type": "object",
                "properties": {"q": {"type": "string"}},
                "required": ["q"],
            },
        ),
    )

    def __init__(self) -> None:
        self.calls: list[tuple[LLMToolCall, UUID]] = []

    async def execute(self, call: LLMToolCall, *, request_id: UUID) -> str:
        self.calls.append((call, request_id))
        return '{"state":"ok","note":"synthetic-tool-result"}'


class _FakeChatStore:
    def __init__(
        self,
        claim: Claim,
        *,
        history: list[tuple[str, str]] | None = None,
    ) -> None:
        self._claim: Claim | None = claim
        self._history = history or [("user", "synthetic hello")]
        self.finished: list[tuple[EventType, str | None, str | None]] = []

    @asynccontextmanager
    async def worker_lock(self) -> AsyncGenerator[bool]:
        yield True

    async def record_worker_heartbeat(self, worker_id: UUID, status: str) -> None:
        del worker_id, status

    async def claim(self, owner_id: UUID, worker_id: UUID) -> Claim | None:
        del owner_id, worker_id
        claim = self._claim
        self._claim = None
        return claim

    async def context(self, claim: Claim) -> list[tuple[str, str]]:
        del claim
        return list(self._history)

    async def delta(self, claim: Claim, text: str) -> bool:
        del claim, text
        return True

    async def renew_lease(self, claim: Claim) -> bool:
        del claim
        return False

    async def finish(
        self,
        claim: Claim,
        event_type: EventType,
        *,
        reply: str | None = None,
        code: str | None = None,
        parts: tuple[object, ...] = (),
    ) -> None:
        del claim, parts
        self.finished.append((event_type, reply, code))


def _capture(
    owner_id: UUID,
    turn_id: UUID,
    trace_id: UUID,
    *,
    prompt_hash: str = "a" * 64,
) -> LLMCaptureContext:
    return LLMCaptureContext(
        stream=LLMStreamRef("conversation", uuid4(), owner_id),
        trace_id=trace_id,
        turn_id=turn_id,
        core_prompt_version=1,
        prompt_hash=prompt_hash,
        character_id=uuid4(),
        character_name="Aria",
        bundle_version=3,
        recalled_memory_ids=(uuid4(),),
    )


def _gateway(
    tmp_path,
    owner_id: UUID,
    provider: Any,
    writer: _RecordingWriter | None,
) -> LLMGateway:
    provider_id = uuid4()
    tmp_path.mkdir(parents=True, exist_ok=True)
    gateway = LLMGateway(
        provider,
        slot_store=LLMSlotStore.initialize(tmp_path / "slot", subscription_id=owner_id),
        timeout_seconds=2,
        capture=writer,
        provider_id=provider_id,
        provider_key="synthetic-provider",
    )
    if writer is not None:
        writer.gateway = gateway
        writer.provider_id = provider_id
    return gateway


async def _publish(_delta: Any) -> bool:
    return True


def test_tool_loop_turn_captures_each_model_request_matching_provider_input(
    tmp_path,
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        turn_id = uuid4()
        trace_id = uuid4()
        call = LLMToolCall(id="call-1", name="lookup", arguments='{"q":"status"}')
        usage = LLMUsage(
            prompt_tokens=21, completion_tokens=7, total_tokens=28, measured=True
        )
        provider = _ScriptedProvider(
            [
                {
                    "deltas": ("확인해볼게요. ",),
                    "tool_calls": (call,),
                    "usage": usage,
                },
                {"deltas": ("상태는 정상입니다.",), "usage": usage},
            ]
        )
        writer = _RecordingWriter()
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        agent = MainAgent(gateway, MODEL)
        capture = _capture(owner_id, turn_id, trace_id, prompt_hash=agent.prompt_hash)
        tools = _Tools()

        result = await agent.run_turn(
            uuid4(),
            1,
            "concise and kind",
            [("user", "상태 알려줘")],
            _publish,
            system_prompt="A librarian from the moon.",
            personality_expression="speaks warmly",
            memory_context="- synthetic memory",
            tools=tools,
            capture=capture,
        )

        assert result is not None
        assert len(provider.requests) == 2
        assert len(tools.calls) == 1
        assert len(writer.steps) == 2
        assert writer.slot_states == ["idle", "idle"]

        first, second = writer.steps
        for step, request in zip(writer.steps, provider.requests, strict=True):
            assert step.request_id == request.request_id
            assert step.turn_id == turn_id
            assert step.trace_id == trace_id
            assert step.stream_kind == "conversation"
            assert step.stream_id == capture.stream.stream_id
            assert step.owner_id == owner_id
            assert step.model == MODEL
            assert step.provider_id == writer.provider_id
            assert step.provider_key == "synthetic-provider"
            assert step.core_prompt_version == 1
            assert step.prompt_hash == agent.prompt_hash
            assert step.character_id == capture.character_id
            assert step.character_name == "Aria"
            assert step.bundle_version == 3
            assert step.recalled_memory_ids == capture.recalled_memory_ids
            assert step.outcome == "succeeded"
            assert step.error_code is None
            assert step.usage.input_tokens == 21
            assert step.usage.output_tokens == 7
            assert step.usage.total_tokens == 28
            assert step.usage.measured is True
            assert step.started_at <= step.ended_at
            offset = 0
            for component in step.components:
                assert component.token_offset == offset
                offset += component.tokens
                assert component.chars > 0
                assert component.tokens >= 1
                assert component.token_measured is False

        assert [component.kind for component in first.components] == [
            "core_prompt",
            "tone",
            "character_card",
            "personality_expression",
            "memory_recall",
            "conversation_history",
            "tool_definition",
        ]
        assert [component.location for component in first.components] == [
            "system",
            "system",
            "system",
            "system",
            "system",
            "messages",
            "tools",
        ]
        for component, message in zip(
            first.components[:6], provider.requests[0].messages, strict=True
        ):
            assert component.body == message.text
        definition = first.components[-1].body
        assert isinstance(definition, dict)
        assert definition["type"] == "function"
        function = definition["function"]
        assert isinstance(function, dict)
        assert function["name"] == "lookup"
        assert function["description"] == "Look up status"
        assert function["parameters"] == _Tools.definitions[0].parameters

        assert [component.kind for component in second.components] == [
            "core_prompt",
            "tone",
            "character_card",
            "personality_expression",
            "memory_recall",
            "conversation_history",
            "conversation_history",
            "tool_call",
            "tool_result",
            "tool_definition",
        ]
        tool_call = second.components[7]
        assert tool_call.body == {
            "id": "call-1",
            "type": "function",
            "function": {"name": "lookup", "arguments": '{"q":"status"}'},
        }
        assert tool_call.ref == {
            "turn_id": str(turn_id),
            "message_index": 6,
            "tool_call_id": "call-1",
        }
        tool_result = second.components[8]
        assert tool_result.body == '{"state":"ok","note":"synthetic-tool-result"}'
        assert tool_result.ref == {
            "turn_id": str(turn_id),
            "message_index": 7,
            "tool_call_id": "call-1",
        }
        assert second.components[-1].body == definition

    asyncio.run(exercise())


def test_requests_without_stream_ref_disabled_or_ephemeral_are_not_captured(
    tmp_path,
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": ("Hello.",)}])
        writer = _RecordingWriter()
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        agent = MainAgent(gateway, MODEL)
        capture = _capture(owner_id, uuid4(), uuid4())

        await agent.run_turn(uuid4(), 1, "concise", [("user", "hello")], _publish)
        assert writer.steps == []

        writer.enabled_value = False
        await agent.run_turn(
            uuid4(),
            1,
            "concise",
            [("user", "hello")],
            _publish,
            capture=capture,
        )
        assert writer.steps == []

        writer.enabled_value = True
        ephemeral_claim = Claim(
            Turn(
                id=uuid4(),
                conversation_id=uuid4(),
                state="running",
                trace_id=uuid4(),
                version=2,
            ),
            uuid4(),
            uuid4(),
            1,
            1,
            "concise",
            owner_id=owner_id,
            ephemeral=True,
            temporary=True,
        )
        store = _FakeChatStore(ephemeral_claim)
        worker = ChatWorker(
            cast(PostgresChat, store), MainAgent(gateway, MODEL), owner_id
        )
        assert await worker.tick() is True
        assert store.finished == [("chat.completed", "Hello.", None)]
        assert writer.steps == []

        durable_claim = Claim(
            Turn(
                id=uuid4(),
                conversation_id=uuid4(),
                state="running",
                trace_id=uuid4(),
                version=2,
            ),
            uuid4(),
            uuid4(),
            1,
            1,
            "concise",
            owner_id=owner_id,
            character_name="Aria",
            bundle_version=3,
        )
        durable_store = _FakeChatStore(durable_claim)
        durable_worker = ChatWorker(
            cast(PostgresChat, durable_store), MainAgent(gateway, MODEL), owner_id
        )
        assert await durable_worker.tick() is True
        assert len(writer.steps) == 1
        step = writer.steps[0]
        assert step.stream_id == durable_claim.turn.conversation_id
        assert step.turn_id == durable_claim.turn.id
        assert step.character_name == "Aria"
        assert step.bundle_version == 3

        assert (
            build_character_card_fill_request(uuid4(), MODEL, "synthetic card").capture
            is None
        )

        requests: list[LLMRequest] = []

        class _NeutralRouter:
            primary = SimpleNamespace(model=MODEL)

            async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
                requests.append(request)
                yield LLMCompleted(request.request_id)

        await NeutralCalibrationCaller(_NeutralRouter())("synthetic prompt")
        assert requests and requests[0].capture is None

    asyncio.run(exercise())


def test_capture_records_failed_and_cancelled_requests(tmp_path) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        capture = _capture(owner_id, uuid4(), uuid4())

        failing_provider = _ScriptedProvider(
            [{"deltas": (), "failure": LLMRateLimited}]
        )
        writer = _RecordingWriter()
        gateway = _gateway(tmp_path / "fail", owner_id, failing_provider, writer)
        request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic request"),),
            capture=capture,
        )
        with pytest.raises(LLMRateLimited):
            async for _ in gateway.stream(request):
                pass
        assert len(writer.steps) == 1
        assert writer.steps[0].outcome == "failed"
        assert writer.steps[0].error_code == "rate_limited"
        assert writer.steps[0].usage.measured is False

        class _CancelProvider:
            async def capabilities(self) -> LLMCapabilities:
                return LLMCapabilities(frozenset({MODEL}))

            async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
                yield LLMTextDelta(request.request_id, "partial")
                raise LLMRequestCancelled("synthetic cancellation")

            async def cancel(self, request_id: UUID) -> CancelResult:
                del request_id
                return CancelResult.UNCONFIRMED

        cancel_writer = _RecordingWriter()
        cancel_gateway = _gateway(
            tmp_path / "cancel", owner_id, _CancelProvider(), cancel_writer
        )
        cancel_request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic request"),),
            capture=capture,
        )
        with pytest.raises(LLMRequestCancelled):
            async for _ in cancel_gateway.stream(cancel_request):
                pass
        assert len(cancel_writer.steps) == 1
        assert cancel_writer.steps[0].outcome == "cancelled"
        assert cancel_writer.steps[0].error_code == "cancelled"

        class _EndlessProvider:
            async def capabilities(self) -> LLMCapabilities:
                return LLMCapabilities(frozenset({MODEL}))

            async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
                yield LLMTextDelta(request.request_id, "first")
                yield LLMTextDelta(request.request_id, "second")

            async def cancel(self, request_id: UUID) -> CancelResult:
                del request_id
                return CancelResult.UNCONFIRMED

        close_writer = _RecordingWriter()
        close_gateway = _gateway(
            tmp_path / "close", owner_id, _EndlessProvider(), close_writer
        )
        close_request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic request"),),
            capture=capture,
        )
        async with aclosing(close_gateway.stream(close_request)) as stream:
            assert isinstance(await anext(stream), LLMTextDelta)
        assert len(close_writer.steps) == 1
        assert close_writer.steps[0].outcome == "cancelled"
        assert close_writer.steps[0].error_code == "cancelled"

    asyncio.run(exercise())


def test_capture_write_failure_does_not_break_chat(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": ("Hello.",)}])
        writer = _RecordingWriter(fail=True)
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        agent = MainAgent(gateway, MODEL)
        capture = _capture(owner_id, uuid4(), uuid4())

        with caplog.at_level(logging.WARNING):
            result = await agent.run_turn(
                uuid4(),
                1,
                "concise",
                [("user", "synthetic hello")],
                _publish,
                capture=capture,
            )
        assert result is not None
        assert result.raw == "Hello."
        assert writer.steps == []
        assert len(writer.missing) == 1
        assert writer.missing[0][1] == "write_failed"
        assert gateway.slot_state().lifecycle_state == "idle"
        assert len(provider.requests) == 1
        assert "context_capture_write_failed" in caplog.text
        assert "synthetic-capture-write-failure" not in caplog.text
        assert "synthetic hello" not in caplog.text

    asyncio.run(exercise())


def test_capture_excludes_model_output_and_estimates_usage(tmp_path) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        capture = _capture(owner_id, uuid4(), uuid4())
        output_secret = "synthetic-model-output-secret"
        remote_reasoning = "synthetic-remote-reasoning-field"

        provider_secret = "synthetic-provider-secret"
        authorization_header = "Bearer synthetic-auth-header"

        class _OutputProvider:
            def __init__(self) -> None:
                self.api_key = provider_secret
                self.headers = {"Authorization": authorization_header}

            async def capabilities(self) -> LLMCapabilities:
                return LLMCapabilities(frozenset({MODEL}))

            async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
                yield LLMTextDelta(request.request_id, output_secret)
                yield LLMCompleted(
                    request.request_id,
                    remote_id=remote_reasoning,
                    finish_reason="stop",
                )

            async def cancel(self, request_id: UUID) -> CancelResult:
                del request_id
                return CancelResult.UNCONFIRMED

        writer = _RecordingWriter()
        gateway = _gateway(tmp_path, owner_id, _OutputProvider(), writer)
        request = LLMRequest(
            uuid4(),
            MODEL,
            (
                LLMMessage("system", "synthetic core prompt"),
                LLMMessage("user", "synthetic request text"),
            ),
            capture=capture,
        )
        events = [event async for event in gateway.stream(request)]
        assert len(events) == 2
        assert len(writer.steps) == 1
        step = writer.steps[0]
        serialized = json.dumps(asdict(step), default=str, ensure_ascii=False)
        assert output_secret not in serialized
        assert remote_reasoning not in serialized
        assert provider_secret not in serialized
        assert authorization_header not in serialized
        assert step.usage.measured is False
        assert step.usage.input_tokens == sum(
            component.tokens for component in step.components
        )
        assert step.usage.output_tokens >= 1
        assert step.usage.total_tokens == (
            step.usage.input_tokens + step.usage.output_tokens
        )

    asyncio.run(exercise())


def test_capture_does_not_change_llm_call_count(tmp_path) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": ("Hello.",)}])
        writer = _RecordingWriter()
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        agent = MainAgent(gateway, MODEL)
        capture = _capture(owner_id, uuid4(), uuid4())

        without_capture = await agent.run_turn(
            uuid4(), 1, "concise", [("user", "hello")], _publish
        )
        with_capture = await agent.run_turn(
            uuid4(),
            1,
            "concise",
            [("user", "hello")],
            _publish,
            capture=capture,
        )
        assert without_capture is not None and with_capture is not None
        assert len(provider.requests) == 2
        assert len(writer.steps) == 1
        assert gateway.slot_state().lifecycle_state == "idle"
        assert isinstance(provider.requests[0], LLMRequest)
        assert provider.requests[0].capture is None
        assert provider.requests[1].capture is capture

    asyncio.run(exercise())


def test_gateway_busy_is_not_captured(tmp_path) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        started = asyncio.Event()
        release = asyncio.Event()

        class _BlockingProvider:
            async def capabilities(self) -> LLMCapabilities:
                return LLMCapabilities(frozenset({MODEL}))

            async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
                started.set()
                await release.wait()
                yield LLMCompleted(request.request_id)

            async def cancel(self, request_id: UUID) -> CancelResult:
                del request_id
                return CancelResult.UNCONFIRMED

        writer = _RecordingWriter()
        gateway = _gateway(tmp_path, owner_id, _BlockingProvider(), writer)

        async def consume(request: LLMRequest) -> list[LLMEvent]:
            return [event async for event in gateway.stream(request)]

        first = asyncio.create_task(
            consume(
                LLMRequest(
                    uuid4(),
                    MODEL,
                    (LLMMessage("user", "synthetic prompt"),),
                )
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        busy_request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic prompt"),),
            capture=_capture(owner_id, uuid4(), uuid4()),
        )
        with pytest.raises(LLMGatewayBusy):
            await consume(busy_request)
        release.set()
        events = await asyncio.wait_for(first, timeout=1)
        assert len(events) == 1
        assert writer.steps == []

    asyncio.run(exercise())


def test_gateway_provider_error_without_capture_context_does_not_capture(
    tmp_path,
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": (), "failure": LLMRateLimited}])
        writer = _RecordingWriter()
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        request = LLMRequest(uuid4(), MODEL, (LLMMessage("user", "synthetic prompt"),))
        with pytest.raises(LLMProviderError):
            async for _ in gateway.stream(request):
                pass
        assert writer.steps == []

    asyncio.run(exercise())


def test_capture_check_failure_records_missing_store_unavailable(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": ("Hello.",)}])
        writer = _RecordingWriter()
        writer.enabled_fail = RuntimeError("synthetic-enabled-secret")
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        capture = _capture(owner_id, uuid4(), uuid4())
        request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic request"),),
            capture=capture,
        )
        with caplog.at_level(logging.WARNING):
            events = [event async for event in gateway.stream(request)]
        assert len(events) == 2
        assert writer.steps == []
        assert len(writer.missing) == 1
        step, reason = writer.missing[0]
        assert reason == "store_unavailable"
        assert step.request_id == request.request_id
        assert step.outcome == "succeeded"
        assert "context_capture_unavailable code=RuntimeError" in caplog.text
        assert "synthetic-enabled-secret" not in caplog.text
        assert gateway.slot_state().lifecycle_state == "idle"

    asyncio.run(exercise())


def test_capture_check_unavailable_reason_is_logged_safely(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": ("Hello.",)}])
        writer = _RecordingWriter()
        writer.enabled_fail = ContextCaptureUnavailable("database_unavailable")
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic request"),),
            capture=_capture(owner_id, uuid4(), uuid4()),
        )
        with caplog.at_level(logging.WARNING):
            events = [event async for event in gateway.stream(request)]
        assert len(events) == 2
        assert "context_capture_unavailable code=database_unavailable" in caplog.text
        assert len(writer.missing) == 1
        assert writer.missing[0][1] == "store_unavailable"

    asyncio.run(exercise())


def test_capture_store_unavailable_on_write_records_missing_store_unavailable(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": ("Hello.",)}])
        writer = _RecordingWriter()
        writer.fail_with = ContextCaptureUnavailable("encryption_unavailable")
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic request"),),
            capture=_capture(owner_id, uuid4(), uuid4()),
        )
        with caplog.at_level(logging.WARNING):
            events = [event async for event in gateway.stream(request)]
        assert len(events) == 2
        assert writer.steps == []
        assert len(writer.missing) == 1
        assert writer.missing[0][1] == "store_unavailable"
        assert "context_capture_write_failed code=encryption_unavailable" in caplog.text
        assert "synthetic request" not in caplog.text

    asyncio.run(exercise())


def test_capture_disabled_writes_no_step_or_missing_record(tmp_path) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": ("Hello.",)}])
        writer = _RecordingWriter(enabled=False)
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic request"),),
            capture=_capture(owner_id, uuid4(), uuid4()),
        )
        events = [event async for event in gateway.stream(request)]
        assert len(events) == 2
        assert writer.steps == []
        assert writer.missing == []

    asyncio.run(exercise())


def test_missing_capture_write_failure_never_breaks_chat(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": ("Hello.",)}])
        writer = _RecordingWriter(fail=True)
        writer.missing_fail = True
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        agent = MainAgent(gateway, MODEL)
        capture = _capture(owner_id, uuid4(), uuid4())
        with caplog.at_level(logging.WARNING):
            result = await agent.run_turn(
                uuid4(),
                1,
                "concise",
                [("user", "synthetic hello")],
                _publish,
                capture=capture,
            )
        assert result is not None
        assert result.raw == "Hello."
        assert writer.steps == []
        assert writer.missing == []
        assert "context_capture_missing_write_failed code=RuntimeError" in caplog.text
        assert "synthetic-missing-write-failure" not in caplog.text
        assert "synthetic hello" not in caplog.text

    asyncio.run(exercise())


def test_gateway_busy_does_not_record_missing_after_check_failure(tmp_path) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        started = asyncio.Event()
        release = asyncio.Event()

        class _BlockingProvider:
            async def capabilities(self) -> LLMCapabilities:
                return LLMCapabilities(frozenset({MODEL}))

            async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
                started.set()
                await release.wait()
                yield LLMCompleted(request.request_id)

            async def cancel(self, request_id: UUID) -> CancelResult:
                del request_id
                return CancelResult.UNCONFIRMED

        writer = _RecordingWriter()
        writer.enabled_fail = RuntimeError("synthetic-enabled-secret")
        gateway = _gateway(tmp_path, owner_id, _BlockingProvider(), writer)

        async def consume(request: LLMRequest) -> list[LLMEvent]:
            return [event async for event in gateway.stream(request)]

        first = asyncio.create_task(
            consume(
                LLMRequest(
                    uuid4(),
                    MODEL,
                    (LLMMessage("user", "synthetic prompt"),),
                )
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        busy_request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic prompt"),),
            capture=_capture(owner_id, uuid4(), uuid4()),
        )
        with pytest.raises(LLMGatewayBusy):
            await consume(busy_request)
        release.set()
        events = await asyncio.wait_for(first, timeout=1)
        assert len(events) == 1
        assert writer.steps == []
        assert writer.missing == []

    asyncio.run(exercise())


def test_capture_write_timeout_is_recorded_as_write_failed(
    tmp_path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from pda_agent_runtime import llm_gateway as llm_gateway_module

    async def exercise() -> None:
        monkeypatch.setattr(llm_gateway_module, "CAPTURE_WRITE_TIMEOUT_SECONDS", 0.05)
        monkeypatch.setattr(
            llm_gateway_module, "CAPTURE_MISSING_WRITE_RESERVE_SECONDS", 0.02
        )

        class _SlowWriter(_RecordingWriter):
            async def record(self, step: CaptureStepRecord) -> None:
                del step
                await asyncio.sleep(0.2)

        owner_id = uuid4()
        provider = _ScriptedProvider([{"deltas": ("Hello.",)}])
        writer = _SlowWriter()
        gateway = _gateway(tmp_path, owner_id, provider, writer)
        request = LLMRequest(
            uuid4(),
            MODEL,
            (LLMMessage("user", "synthetic request"),),
            capture=_capture(owner_id, uuid4(), uuid4()),
        )
        with caplog.at_level(logging.WARNING):
            events = [event async for event in gateway.stream(request)]
        assert len(events) == 2
        assert len(writer.missing) == 1
        assert writer.missing[0][1] == "write_failed"
        assert "context_capture_write_failed code=TimeoutError" in caplog.text

    asyncio.run(exercise())
