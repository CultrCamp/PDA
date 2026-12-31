"""End-to-end trace context propagation tests (LOG-22)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from pydantic import JsonValue

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_agent_runtime.provider_router import (
    PolicyLLMRouter,
    ProviderRoute,
    UsagePolicy,
    compute_key_scope_hash,
)
from pda_logging.context import (
    TraceCarrier,
    clear_trace,
    create_task_with_context,
    get_trace,
    retry_span,
    run_in_branch,
    spawn_branch,
    start_trace,
    to_thread_with_context,
    trace_scope,
)
from pda_persistence.chat import EventType, Turn
from pda_persistence.postgres import Claim, PostgresChat
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCompleted,
    LLMEvent,
    LLMMessage,
    LLMProvider,
    LLMRateLimited,
    LLMRequest,
    LLMTextDelta,
    LLMToolCall,
)
from pda_providers.mock_llm import MockLLMProvider
from pda_providers.openai_compatible import (
    OpenAICompatibleConfig,
    OpenAICompatibleLLMProvider,
)
from pda_request_queue import QueueConfig, RequestQueue
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolRegistry,
    Trace,
)
from pda_worker.chat import ChatWorker
from pda_worker.chat_tools import build_chat_tool_session, tool_alias

MODEL = "mock-text"


@pytest.fixture(autouse=True)
def _isolate_trace_context() -> Iterator[None]:
    clear_trace()
    yield
    clear_trace()


class _ValueArguments(ToolArguments):
    value: str = ""


class _TraceRecordingProvider:
    def __init__(self, scripts: list[dict[str, Any]]) -> None:
        self._scripts = scripts
        self.traces: list[TraceCarrier | None] = []
        self.request_ids: list[UUID] = []

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({MODEL}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.traces.append(get_trace())
        self.request_ids.append(request.request_id)
        index = len(self.request_ids) - 1
        script = self._scripts[min(index, len(self._scripts) - 1)]
        provider = MockLLMProvider(
            model=MODEL,
            deltas=script.get("deltas", ()),
            tool_calls=script.get("tool_calls", ()),
        )
        async for event in provider.stream(request):
            yield event

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


class _Store:
    def __init__(
        self,
        claim: Claim,
        history: list[tuple[str, str]],
    ) -> None:
        self._claim = claim
        self._history = history
        self.deltas: list[str] = []
        self.finished: list[tuple[EventType, str | None, str | None]] = []
        self.context_traces: list[TraceCarrier | None] = []
        self.finish_traces: list[TraceCarrier | None] = []

    @asynccontextmanager
    async def worker_lock(self) -> AsyncGenerator[bool]:
        yield True

    async def record_worker_heartbeat(self, worker_id: UUID, status: str) -> None:
        del worker_id, status

    async def claim(self, owner_id: UUID, worker_id: UUID) -> Claim | None:
        del owner_id, worker_id
        return self._claim

    async def context(self, claim: Claim) -> list[tuple[str, str]]:
        del claim
        self.context_traces.append(get_trace())
        return list(self._history)

    async def delta(self, claim: Claim, text: str) -> bool:
        del claim
        self.deltas.append(text)
        return True

    async def voice(self, claim: Claim, text: str) -> bool:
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
        self.finish_traces.append(get_trace())
        self.finished.append((event_type, reply, code))


def _claim(owner: UUID) -> Claim:
    return Claim(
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
        owner_id=owner,
    )


def _gateway(tmp_path: Path, owner: UUID, provider: LLMProvider) -> LLMGateway:
    return LLMGateway(
        provider,
        slot_store=LLMSlotStore.initialize(
            tmp_path / f"slot-{uuid4()}",
            subscription_id=owner,
        ),
        timeout_seconds=2,
    )


def _tool_service(
    traces: list[TraceCarrier | None],
) -> ToolService:
    async def invoke(
        arguments: ToolArguments, trace: Trace
    ) -> dict[str, JsonValue]:
        del arguments, trace
        traces.append(get_trace())
        return {"ok": True}

    tool = RegisteredTool(
        ToolDefinition(
            tool_id="propagation.fixture",
            effect=Effect.TASK_READ,
            argument_type=_ValueArguments,
            roles=frozenset({"owner"}),
            resources=frozenset({"tasks"}),
        ),
        invoke,
    )
    return ToolService(MemoryToolStore(), ToolRegistry([tool]))


def test_trace_propagates_from_root_through_queue_worker_gateway_tool_to_provider(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        claim = _claim(owner)
        tool_traces: list[TraceCarrier | None] = []
        service = _tool_service(tool_traces)
        alias = tool_alias("propagation.fixture")
        provider = _TraceRecordingProvider(
            [
                {
                    "deltas": (),
                    "tool_calls": (
                        LLMToolCall(
                            id="call-propagation-1",
                            name=alias,
                            arguments='{"value":"synthetic"}',
                        ),
                    ),
                },
                {
                    "deltas": (
                        '{"version":1,"chat":"완료","voice":"완료"}',
                    )
                },
            ]
        )
        store = _Store(claim, [("user", "상태 알려줘")])
        worker = ChatWorker(
            cast(PostgresChat, store),
            MainAgent(_gateway(tmp_path, owner, provider), MODEL),
            owner,
            tool_service=service,
            result_allowlists={"propagation.fixture": {"ok"}},
        )
        root = start_trace(
            trace_id=str(claim.turn.trace_id),
            request_id="req-root",
        )
        queue_traces: list[TraceCarrier | None] = []

        async def job() -> None:
            queue_traces.append(get_trace())
            assert await worker.tick() is True

        with trace_scope(root):
            await RequestQueue(QueueConfig(concurrency=1)).submit(job)
            assert get_trace() is root

        assert len(queue_traces) == 1
        queue_trace = queue_traces[0]
        assert queue_trace is not None
        assert queue_trace.trace_id == root.trace_id
        assert queue_trace.parent_span_id == root.span_id
        assert queue_trace.span_id is not None
        assert queue_trace.span_id != root.span_id
        assert queue_trace.job_id is None
        assert queue_trace.turn_id is None
        assert queue_trace.request_id == "req-root"
        assert queue_trace.tool_call_id is None
        assert queue_trace.external_request_id is None
        assert queue_trace.attempt is None
        assert queue_trace.retry_index is None
        assert queue_trace.parallel_branch_id is None

        assert len(store.context_traces) == 1
        work_trace = store.context_traces[0]
        assert work_trace is not None
        assert work_trace.trace_id == root.trace_id
        assert work_trace.turn_id == str(claim.turn.id)
        assert work_trace.job_id == str(claim.turn.id)
        assert work_trace.request_id == str(claim.request_id)
        assert work_trace.parallel_branch_id is not None
        assert work_trace.tool_call_id is None
        assert work_trace.external_request_id is None
        assert work_trace.attempt is None
        assert work_trace.retry_index is None

        assert len(store.finish_traces) == 1
        finish_trace = store.finish_traces[0]
        assert finish_trace is not None
        assert finish_trace.trace_id == root.trace_id
        assert finish_trace.turn_id == str(claim.turn.id)
        assert finish_trace.job_id == str(claim.turn.id)
        assert finish_trace.request_id == str(claim.request_id)
        assert finish_trace.parent_span_id == queue_trace.span_id
        assert finish_trace.span_id is not None
        assert finish_trace.span_id not in {queue_trace.span_id, work_trace.span_id}
        assert finish_trace.parallel_branch_id is None

        assert work_trace.parent_span_id == finish_trace.span_id
        assert work_trace.span_id is not None
        assert work_trace.span_id != queue_trace.span_id

        assert len(provider.traces) == 2
        first_request_id, second_request_id = provider.request_ids
        assert first_request_id == claim.request_id
        assert second_request_id != first_request_id
        first_provider = provider.traces[0]
        second_provider = provider.traces[1]
        assert first_provider is not None
        assert second_provider is not None
        for index, provider_trace in enumerate((first_provider, second_provider)):
            assert provider_trace.trace_id == root.trace_id
            assert provider_trace.turn_id == str(claim.turn.id)
            assert provider_trace.job_id == str(claim.turn.id)
            assert provider_trace.request_id == str(provider.request_ids[index])
            assert provider_trace.attempt == index
            assert provider_trace.retry_index is None
            assert provider_trace.tool_call_id is None
            assert provider_trace.external_request_id is None
            assert provider_trace.parent_span_id == work_trace.span_id
            assert (
                provider_trace.parallel_branch_id
                == work_trace.parallel_branch_id
            )
            assert provider_trace.span_id is not None
            assert provider_trace.span_id not in {
                queue_trace.span_id,
                work_trace.span_id,
                finish_trace.span_id,
            }
        assert first_provider.span_id != second_provider.span_id

        assert len(tool_traces) == 1
        tool_trace = tool_traces[0]
        assert tool_trace is not None
        assert tool_trace.trace_id == root.trace_id
        assert tool_trace.turn_id == str(claim.turn.id)
        assert tool_trace.job_id == str(claim.turn.id)
        assert tool_trace.request_id == str(first_request_id)
        assert tool_trace.tool_call_id == "call-propagation-1"
        assert tool_trace.attempt is None
        assert tool_trace.retry_index is None
        assert tool_trace.external_request_id is None
        assert tool_trace.parent_span_id == work_trace.span_id
        assert tool_trace.parallel_branch_id == work_trace.parallel_branch_id
        assert tool_trace.span_id is not None
        assert tool_trace.span_id != work_trace.span_id

        assert store.finished[0][0] == "chat.completed"

    asyncio.run(exercise())


def test_queue_preserves_existing_fields_and_does_not_create_a_trace() -> None:
    async def exercise() -> None:
        queue = RequestQueue()
        unbound: list[TraceCarrier | None] = []

        async def unbound_job() -> None:
            unbound.append(get_trace())

        await queue.submit(unbound_job)
        assert unbound == [None]
        assert get_trace() is None

        root = start_trace(
            trace_id="trace-queue-1",
            request_id="req-queue-1",
            job_id="job-queue-existing",
            tool_call_id="tool-queue-1",
            attempt=2,
            retry_index=3,
            parallel_branch_id="branch-queue-1",
        )
        observed: list[TraceCarrier | None] = []

        async def job() -> None:
            observed.append(get_trace())

        with trace_scope(root):
            await queue.submit(job)
            assert get_trace() is root

        assert len(observed) == 1
        queued = observed[0]
        assert queued is not None
        assert queued.trace_id == "trace-queue-1"
        assert queued.parent_span_id == root.span_id
        assert queued.span_id is not None
        assert queued.span_id != root.span_id
        assert queued.job_id == "job-queue-existing"
        assert queued.turn_id is None
        assert queued.request_id == "req-queue-1"
        assert queued.tool_call_id == "tool-queue-1"
        assert queued.external_request_id is None
        assert queued.attempt == 2
        assert queued.retry_index == 3
        assert queued.parallel_branch_id == "branch-queue-1"

        root_no_job = start_trace(
            trace_id="trace-queue-2",
            request_id="req-queue-2",
        )
        without_job: list[TraceCarrier | None] = []

        async def without_job_job() -> None:
            without_job.append(get_trace())

        with trace_scope(root_no_job):
            await queue.submit(without_job_job)

        assert len(without_job) == 1
        queued_without_job = without_job[0]
        assert queued_without_job is not None
        assert queued_without_job.trace_id == "trace-queue-2"
        assert queued_without_job.parent_span_id == root_no_job.span_id
        assert queued_without_job.span_id is not None
        assert queued_without_job.span_id != root_no_job.span_id
        assert queued_without_job.job_id is None
        assert queued_without_job.turn_id is None
        assert queued_without_job.tool_call_id is None
        assert queued_without_job.external_request_id is None
        assert queued_without_job.attempt is None
        assert queued_without_job.retry_index is None
        assert queued_without_job.parallel_branch_id is None

        streamed: list[TraceCarrier | None] = []

        async def stream_job() -> AsyncGenerator[int]:
            streamed.append(get_trace())
            yield 1

        with trace_scope(root_no_job):
            async with queue.stream(stream_job) as stream:
                assert [item async for item in stream] == [1]
            assert get_trace() is root_no_job

        assert len(streamed) == 1
        stream_trace = streamed[0]
        assert stream_trace is not None
        assert stream_trace.trace_id == "trace-queue-2"
        assert stream_trace.parent_span_id == root_no_job.span_id
        assert stream_trace.job_id is None
        assert stream_trace.tool_call_id is None

    asyncio.run(exercise())


def test_worker_agent_and_tool_do_not_fabricate_missing_ids_without_trace(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        claim = _claim(owner)
        tool_traces: list[TraceCarrier | None] = []
        service = _tool_service(tool_traces)
        provider = _TraceRecordingProvider([{"deltas": ("Hello.",)}])
        store = _Store(claim, [("user", "Hello")])
        worker = ChatWorker(
            cast(PostgresChat, store),
            MainAgent(_gateway(tmp_path, owner, provider), MODEL),
            owner,
            tool_service=service,
        )

        assert get_trace() is None
        assert await worker.tick() is True
        assert get_trace() is None

        assert len(store.context_traces) == 1
        work_trace = store.context_traces[0]
        assert work_trace is not None
        assert len(store.finish_traces) == 1
        finish_trace = store.finish_traces[0]
        assert finish_trace is not None

        assert finish_trace.trace_id == str(claim.turn.trace_id)
        assert finish_trace.turn_id == str(claim.turn.id)
        assert finish_trace.job_id == str(claim.turn.id)
        assert finish_trace.request_id == str(claim.request_id)
        assert finish_trace.parent_span_id is None
        assert finish_trace.parallel_branch_id is None
        assert finish_trace.tool_call_id is None
        assert finish_trace.external_request_id is None
        assert finish_trace.attempt is None
        assert finish_trace.retry_index is None

        assert work_trace.trace_id == str(claim.turn.trace_id)
        assert work_trace.turn_id == str(claim.turn.id)
        assert work_trace.job_id == str(claim.turn.id)
        assert work_trace.request_id == str(claim.request_id)
        assert work_trace.parent_span_id == finish_trace.span_id
        assert work_trace.span_id != finish_trace.span_id
        assert work_trace.parallel_branch_id is not None
        assert work_trace.tool_call_id is None
        assert work_trace.external_request_id is None
        assert work_trace.attempt is None
        assert work_trace.retry_index is None

        provider_trace = provider.traces[0]
        assert provider_trace is not None
        assert provider_trace.trace_id == str(claim.turn.trace_id)
        assert provider_trace.turn_id == str(claim.turn.id)
        assert provider_trace.job_id == str(claim.turn.id)
        assert provider_trace.request_id == str(claim.request_id)
        assert provider_trace.attempt == 0
        assert provider_trace.retry_index is None
        assert provider_trace.tool_call_id is None
        assert provider_trace.external_request_id is None
        assert provider_trace.parent_span_id == work_trace.span_id
        assert provider_trace.parallel_branch_id == work_trace.parallel_branch_id

        principal = Principal(
            owner_id=owner,
            session_id=None,
            mode="enforce",
            authenticated=True,
            role="owner",
            source="agent",
        )
        session = await build_chat_tool_session(
            service,
            owner,
            principal=principal,
            correlation_id=claim.turn.trace_id,
            job_id=claim.turn.id,
        )
        assert session is not None
        result = await session.execute(
            LLMToolCall(
                id="call-unbound-1",
                name=tool_alias("propagation.fixture"),
                arguments='{"value":"x"}',
            ),
            request_id=claim.request_id,
        )
        assert '"status":"succeeded"' in result
        assert tool_traces == [None]
        assert get_trace() is None

        unbound_provider = _TraceRecordingProvider([{"deltas": ("Hello.",)}])
        agent = MainAgent(_gateway(tmp_path, owner, unbound_provider), MODEL)

        async def publish(_delta: str) -> bool:
            return True

        assert (
            await agent.reply(
                uuid4(),
                1,
                "concise",
                [("user", "Hi")],
                publish,
            )
            == "Hello."
        )
        assert unbound_provider.traces == [None]
        assert get_trace() is None

    asyncio.run(exercise())


def test_retry_span_keeps_trace_and_turn_with_fresh_span() -> None:
    parent = start_trace(
        trace_id="trace-retry-1",
        turn_id="turn-retry-1",
        job_id="job-retry-1",
        request_id="req-retry-1",
    )
    with trace_scope(parent):
        with retry_span(1) as first_retry:
            assert first_retry.trace_id == parent.trace_id
            assert first_retry.turn_id == "turn-retry-1"
            assert first_retry.job_id == "job-retry-1"
            assert first_retry.request_id == "req-retry-1"
            assert first_retry.span_id is not None
            assert first_retry.span_id != parent.span_id
            assert first_retry.parent_span_id == parent.span_id
            assert first_retry.retry_index == 1
            assert first_retry.attempt is None

            with retry_span(2, attempt=3) as second_retry:
                assert second_retry.trace_id == parent.trace_id
                assert second_retry.turn_id == "turn-retry-1"
                assert second_retry.job_id == "job-retry-1"
                assert second_retry.request_id == "req-retry-1"
                assert second_retry.span_id not in {
                    parent.span_id,
                    first_retry.span_id,
                }
                assert second_retry.parent_span_id == first_retry.span_id
                assert second_retry.retry_index == 2
                assert second_retry.attempt == 3

            assert get_trace() is first_retry
        assert get_trace() is parent
    assert get_trace() is None


def test_thread_task_and_branch_contexts_are_copied_and_isolated() -> None:
    async def exercise() -> None:
        parent = start_trace(
            trace_id="trace-branch-1",
            turn_id="turn-branch-1",
            job_id="job-branch-1",
            request_id="req-branch-1",
        )
        with trace_scope(parent):

            def read_in_thread() -> TraceCarrier | None:
                carrier = get_trace()
                with trace_scope(job_id="thread-job"):
                    mutated = get_trace()
                    assert mutated is not None
                    assert mutated.job_id == "thread-job"
                return carrier

            thread_trace = await to_thread_with_context(read_in_thread)
            assert thread_trace is parent
            assert get_trace() is parent

            def read_in_branch() -> TraceCarrier | None:
                return get_trace()

            branch_sync = run_in_branch(read_in_branch)
            assert branch_sync is not None
            assert branch_sync.trace_id == parent.trace_id
            assert branch_sync.turn_id == parent.turn_id
            assert branch_sync.span_id != parent.span_id
            assert branch_sync.parent_span_id == parent.span_id
            assert branch_sync.parallel_branch_id is not None
            assert get_trace() is parent

            async def read_and_mutate() -> TraceCarrier | None:
                before = get_trace()
                with trace_scope(tool_call_id="task-tool"):
                    after = get_trace()
                    assert after is not None
                    assert after.tool_call_id == "task-tool"
                return before

            task = create_task_with_context(
                read_and_mutate(),
                name="propagation-branch",
            )
            task_trace = await task
            assert task_trace is not None
            assert task_trace.trace_id == parent.trace_id
            assert task_trace.turn_id == parent.turn_id
            assert task_trace.job_id == parent.job_id
            assert task_trace.span_id != parent.span_id
            assert task_trace.parent_span_id == parent.span_id
            assert task_trace.parallel_branch_id is not None
            assert get_trace() is parent

            async def failing_branch() -> None:
                with trace_scope(tool_call_id="failing-tool"):
                    raise RuntimeError("branch failed")

            failing = create_task_with_context(failing_branch())
            with pytest.raises(RuntimeError, match="branch failed"):
                await failing
            assert get_trace() is parent

            ctx_a, branch_a = spawn_branch()
            ctx_b, branch_b = spawn_branch()
            assert branch_a.trace_id == branch_b.trace_id == parent.trace_id
            assert branch_a.span_id != branch_b.span_id
            assert branch_a.parallel_branch_id != branch_b.parallel_branch_id
            assert ctx_a.run(get_trace) is branch_a
            assert ctx_b.run(get_trace) is branch_b

            def mutate_branch_a() -> None:
                with trace_scope(tool_call_id="branch-a-only"):
                    mutated = get_trace()
                    assert mutated is not None
                    assert mutated.tool_call_id == "branch-a-only"
                clear_trace()

            ctx_a.run(mutate_branch_a)
            assert ctx_a.run(get_trace) is None
            assert ctx_b.run(get_trace) is branch_b
            assert get_trace() is parent
        assert get_trace() is None

    asyncio.run(exercise())


class _SSEStream(httpx2.AsyncByteStream):
    def __init__(
        self,
        chunks: tuple[bytes, ...],
        traces: list[TraceCarrier | None],
    ) -> None:
        self._chunks = chunks
        self._traces = traces

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            self._traces.append(get_trace())
            yield chunk

    async def aclose(self) -> None:
        return None


@pytest.mark.parametrize("remote_id", ["chatcmpl-remote-1", None])
def test_provider_external_request_id_is_set_only_when_present(
    remote_id: str | None,
) -> None:
    async def exercise() -> None:
        chunk: dict[str, Any] = {
            "choices": [{"delta": {"content": "hi"}}],
        }
        if remote_id is not None:
            chunk["id"] = remote_id
        chunks = (
            f"data: {json.dumps(chunk)}\n\n".encode(),
            b"data: [DONE]\n\n",
        )
        captured: list[TraceCarrier | None] = []

        def handler(request: httpx2.Request) -> httpx2.Response:
            del request
            return httpx2.Response(200, stream=_SSEStream(chunks, captured))

        provider = OpenAICompatibleLLMProvider(
            OpenAICompatibleConfig("https://llm.example.test/v1"),
            api_key_supplier=lambda: None,
            transport=httpx2.MockTransport(handler),
        )
        root = start_trace(
            trace_id="trace-provider-1",
            turn_id="turn-provider-1",
            job_id="job-provider-1",
            request_id="req-provider-1",
        )
        request = LLMRequest(
            uuid4(),
            "model",
            (LLMMessage("user", "Hello"),),
        )
        with trace_scope(root):
            events: list[LLMEvent] = []
            async with aclosing(provider.stream(request)) as stream:
                async for event in stream:
                    events.append(event)
            assert get_trace() is root

        assert events
        assert isinstance(events[-1], LLMCompleted)
        assert events[-1].remote_id == remote_id
        assert len(captured) == 2
        queue_trace = captured[0]
        provider_trace = captured[1]
        assert queue_trace is not None
        assert queue_trace.trace_id == root.trace_id
        assert queue_trace.turn_id == root.turn_id
        assert queue_trace.job_id == root.job_id
        assert queue_trace.request_id == root.request_id
        assert queue_trace.parent_span_id == root.span_id
        assert queue_trace.span_id is not None
        assert queue_trace.span_id != root.span_id
        assert queue_trace.tool_call_id is None
        assert queue_trace.external_request_id is None
        assert queue_trace.attempt is None
        assert queue_trace.retry_index is None
        assert queue_trace.parallel_branch_id is None

        assert provider_trace is not None
        assert provider_trace.trace_id == root.trace_id
        assert provider_trace.turn_id == root.turn_id
        assert provider_trace.job_id == root.job_id
        assert provider_trace.request_id == root.request_id
        assert provider_trace.tool_call_id is None
        assert provider_trace.attempt is None
        assert provider_trace.retry_index is None
        assert provider_trace.parallel_branch_id is None
        if remote_id is None:
            assert provider_trace.external_request_id is None
            assert provider_trace is queue_trace
        else:
            assert provider_trace.external_request_id == remote_id
            assert provider_trace.span_id is not None
            assert provider_trace.span_id != queue_trace.span_id
            assert provider_trace.parent_span_id == queue_trace.span_id

        # Without an active trace the provider must not create one.
        captured.clear()
        async with aclosing(provider.stream(request)) as stream:
            async for _event in stream:
                pass
        assert captured == [None, None]
        assert get_trace() is None

    asyncio.run(exercise())


class _RateLimitOnceProvider:
    """Fails the first attempt with a pre-execution rate limit, then succeeds."""

    def __init__(self) -> None:
        self.traces: list[TraceCarrier | None] = []

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({MODEL}))

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.traces.append(get_trace())
        if len(self.traces) == 1:
            raise LLMRateLimited("Provider rate limit exceeded")
        yield LLMTextDelta(request.request_id, "recovered")
        yield LLMCompleted(request.request_id)

    async def cancel(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


def test_router_rate_limit_retry_uses_fresh_span_with_same_trace_and_turn(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        provider = _RateLimitOnceProvider()
        owner = uuid4()
        gateway = _gateway(tmp_path, owner, provider)
        router = PolicyLLMRouter(
            [
                ProviderRoute(
                    provider_id=owner,
                    provider_key="primary",
                    model=MODEL,
                    key_scope_hash=compute_key_scope_hash(
                        "https://llm.example.test/v1", "key-retry"
                    ),
                    gateway=gateway,
                    policy=UsagePolicy(),
                )
            ],
            allow_fallback=False,
            rate_limit_retry_delays=(0.0,),
        )
        root = start_trace(
            trace_id="trace-router-retry-1",
            turn_id="turn-router-retry-1",
            job_id="job-router-retry-1",
            request_id="req-router-retry-1",
        )
        request = LLMRequest(uuid4(), MODEL, (LLMMessage("user", "Hello"),))
        with trace_scope(root):
            events = [event async for event in router.stream(request)]
            assert get_trace() is root

        assert [type(event).__name__ for event in events] == [
            "LLMTextDelta",
            "LLMCompleted",
        ]
        assert len(provider.traces) == 2
        initial_trace, retry_trace = provider.traces
        assert initial_trace is not None
        assert retry_trace is not None
        assert initial_trace.trace_id == root.trace_id
        assert retry_trace.trace_id == root.trace_id
        assert initial_trace.turn_id == "turn-router-retry-1"
        assert retry_trace.turn_id == "turn-router-retry-1"
        assert initial_trace.job_id == "job-router-retry-1"
        assert retry_trace.job_id == "job-router-retry-1"
        assert initial_trace.request_id == "req-router-retry-1"
        assert retry_trace.request_id == "req-router-retry-1"
        assert initial_trace.span_id == root.span_id
        assert retry_trace.span_id is not None
        assert retry_trace.span_id != initial_trace.span_id
        assert retry_trace.parent_span_id == root.span_id
        assert initial_trace.retry_index is None
        assert retry_trace.retry_index == 1

    asyncio.run(exercise())
