"""Specialist worker, agent-run recording, and dynamic agent routing tests."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from pda_agent_runtime.llm_gateway import LLMGateway, LLMGatewayBusy
from pda_agent_runtime.llm_slot import (
    LLMSlotStore,
    LLMSlotUnavailable,
    SlotLifecycle,
    SlotState,
)
from pda_agent_runtime.provider_router import PolicyLLMRouter
from pda_agent_runtime.specialist.executor import (
    RoleExecutionResult,
    RoleExecutionStatus,
    RoleExecutor,
    SpecialistRequest,
)
from pda_agent_runtime.specialist.tools import RoleToolBridge, role_tool_alias
from pda_agents import SPECIALIST_ROLES, AgentManifestRegistry, AgentRole
from pda_mcp.manager import MCPManager
from pda_mcp.model import IntegrationCreate, IntegrationKind, IntegrationSource
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport
from pda_notifications.proactive import BriefingPolicy, ProactivePolicy
from pda_notifications.proactive_store import (
    InMemoryNotificationPolicyReader,
    InMemoryProactiveDeliveryStore,
    InMemoryProactivePolicyStore,
    InMemoryRecentActivityReader,
)
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_persistence.chat import EventType, Turn
from pda_persistence.integrations import IntegrationUnavailable
from pda_persistence.postgres import Claim, PostgresChat
from pda_persistence.providers import ProviderRepository, ProviderUnavailable
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import (
    CancelResult,
    LLMCapabilities,
    LLMCompleted,
    LLMEndpointBlocked,
    LLMEvent,
    LLMRequest,
    LLMTextDelta,
    LLMTimeout,
    LLMToolCall,
    LLMToolCallDelta,
    LLMUsage,
)
from pda_scheduler import (
    AgentRunStart,
    AgentRunStatus,
    InMemoryJobRepository,
    JobBudget,
    JobState,
    JobUsage,
    NewJob,
    Priority,
    PriorityJobScheduler,
    RetryPolicy,
    SchedulerPolicy,
)
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolError,
    ToolRegistry,
    Trace,
)
from pda_worker.proactive import ProactiveRuntime
from pda_worker.reconciler import SlotReconciler
from pda_worker.runtime import (
    DynamicAgentWorker,
    DynamicProviderChatWorker,
    LLMBundle,
)
from pda_worker.specialist import SpecialistWorker

T0 = datetime(2026, 12, 26, 0, 0, tzinfo=UTC)


class _FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> datetime:
        self.now += timedelta(**kwargs)
        return self.now


class _Runs:
    def __init__(self) -> None:
        self.begun: list[AgentRunStart] = []
        self.provider_requests: list[tuple[str, str]] = []
        self.finished: list[
            tuple[str, AgentRunStatus, Mapping[str, Any] | None, str | None]
        ] = []

    def begin_agent_run(
        self, run: AgentRunStart, *, now: datetime | None = None
    ) -> str:
        del now
        self.begun.append(run)
        return "run-1"

    def set_provider_request(self, run_id: str, provider_request_id: str) -> None:
        self.provider_requests.append((run_id, provider_request_id))

    def finish_agent_run(
        self,
        run_id: str,
        *,
        status: AgentRunStatus,
        sanitized_result: Mapping[str, Any] | None = None,
        error_code: str | None = None,
        now: datetime | None = None,
    ) -> None:
        del now
        self.finished.append((run_id, status, sanitized_result, error_code))


class _FakeExecutor:
    def __init__(self, outcome: Any) -> None:
        self.registry = AgentManifestRegistry.load_default()
        self.outcome = outcome
        self.calls: list[SpecialistRequest] = []
        self.should_yield: Any = None
        self.on_provider_request: Any = None

    async def execute(
        self,
        request: SpecialistRequest,
        *,
        should_yield: Any = None,
        on_provider_request: Any = None,
    ) -> RoleExecutionResult:
        self.calls.append(request)
        self.should_yield = should_yield
        self.on_provider_request = on_provider_request
        if callable(self.outcome):
            result = self.outcome(request)
            if asyncio.iscoroutine(result):
                return cast(RoleExecutionResult, await result)
            return cast(RoleExecutionResult, result)
        return cast(RoleExecutionResult, self.outcome)


def _scheduler(clock: _FakeClock, *, max_attempts: int = 2) -> PriorityJobScheduler:
    return PriorityJobScheduler(
        InMemoryJobRepository(),
        policy=SchedulerPolicy(
            retry=RetryPolicy(
                max_attempts=max_attempts,
                base_delay_ms=1000,
                max_delay_ms=1000,
                jitter_ratio=0.0,
            ),
            lease_seconds=30.0,
        ),
        clock=clock,
        rng=lambda: 0.0,
    )


def _result(
    request: SpecialistRequest,
    status: RoleExecutionStatus,
    *,
    error_code: str | None = None,
    usage: JobUsage | None = None,
    checkpoint_ref: str | None = None,
    cancel_confirmed: bool | None = None,
    sanitized_result: dict[str, object] | None = None,
) -> RoleExecutionResult:
    return RoleExecutionResult(
        status=status,
        role=request.intake.role,
        sanitized_result=sanitized_result,
        error_code=error_code,
        attempts=1,
        steps=1,
        usage=usage or JobUsage(),
        checkpoint_ref=checkpoint_ref or request.checkpoint_ref,
        cancel_confirmed=cancel_confirmed,
    )


def _research_job(
    scheduler: PriorityJobScheduler,
    key: str,
    *,
    priority: Priority = Priority.P2,
    budget: JobBudget | None = None,
    request_id: str | None = None,
) -> str:
    return scheduler.enqueue(
        NewJob(
            kind="research",
            idempotency_key=key,
            priority=priority,
            payload={"query": "synthetic", "area": "weather", "freshness": "today"},
            budget=budget,
            trace_id=f"trace-{key}",
            request_id=request_id,
        )
    ).job.id


def test_specialist_worker_records_agent_run_and_completes() -> None:
    clock = _FakeClock()
    scheduler = _scheduler(clock)
    job_id = _research_job(
        scheduler,
        "success",
        budget=JobBudget(max_tokens=100),
        request_id="req-success",
    )
    runs = _Runs()
    executor = _FakeExecutor(
        lambda request: _result(
            request,
            RoleExecutionStatus.SUCCEEDED,
            usage=JobUsage(tokens=5, time_ms=10, calls=1),
            checkpoint_ref="cp-1",
            sanitized_result={"answer_summary": "ok"},
        )
    )
    worker = SpecialistWorker(
        scheduler,
        uuid4(),
        executor,
        worker_id="specialist-1",
        runs=runs,
    )

    assert asyncio.run(worker.tick()) is True
    job = scheduler.get(job_id)
    assert job.state is JobState.SUCCEEDED
    assert job.usage.tokens == 5
    assert job.checkpoint_ref == "cp-1"
    assert job.result_ref == "agent-run:run-1"
    assert job.lease_owner is None

    assert len(runs.begun) == 1
    run = runs.begun[0]
    assert run.job_id == job_id
    assert run.role == "research"
    assert run.trace_id == "trace-success"
    manifest = executor.registry.get(AgentRole.RESEARCH)
    assert run.prompt_version == manifest.prompt_version
    assert run.prompt_sha256 == manifest.prompt_sha256
    assert runs.provider_requests == [("run-1", "req-success")]
    assert runs.finished == [
        ("run-1", AgentRunStatus.SUCCEEDED, {"answer_summary": "ok"}, None)
    ]
    # The job was not claimed a second time.
    assert asyncio.run(worker.tick()) is False


def test_specialist_worker_maps_retryable_nonretryable_and_dead_letter() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock, max_attempts=2)
        runs = _Runs()
        executor = _FakeExecutor(
            lambda request: _result(
                request, RoleExecutionStatus.FAILED, error_code="provider_error"
            )
        )
        worker = SpecialistWorker(
            scheduler, uuid4(), executor, worker_id="specialist-1", runs=runs
        )
        retryable_id = _research_job(scheduler, "retryable")
        assert await worker.tick() is True
        first = scheduler.get(retryable_id)
        assert first.state is JobState.RETRY_WAIT
        assert first.last_error_code == "provider_error"
        assert first.attempts == 1
        assert first.next_attempt_at == clock.now + timedelta(seconds=1)
        assert runs.finished[-1][1] is AgentRunStatus.FAILED
        assert runs.finished[-1][3] == "provider_error"

        clock.advance(seconds=2)
        assert await worker.tick() is True
        dead = scheduler.get(retryable_id)
        assert dead.state is JobState.DEAD_LETTER
        assert dead.attempts == 2
        assert dead.lease_owner is None

        non_retryable_executor = _FakeExecutor(
            lambda request: _result(
                request, RoleExecutionStatus.FAILED, error_code="invalid_input"
            )
        )
        non_retryable_worker = SpecialistWorker(
            scheduler,
            uuid4(),
            non_retryable_executor,
            worker_id="specialist-2",
            runs=_Runs(),
        )
        failed_id = _research_job(scheduler, "non-retryable")
        assert await non_retryable_worker.tick() is True
        failed = scheduler.get(failed_id)
        assert failed.state is JobState.FAILED
        assert failed.last_error_code == "invalid_input"
        assert failed.attempts == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (ToolError("tool_unavailable", 503), "tool_unavailable"),
        (ToolError("integration_unavailable", 503), "integration_unavailable"),
        (IntegrationUnavailable(), "integration_unavailable"),
    ],
)
def test_specialist_worker_retries_transient_tool_and_integration_errors(
    failure: Exception, expected_code: str
) -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock, max_attempts=2)

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            del request
            raise failure

        executor = _FakeExecutor(outcome)
        worker = SpecialistWorker(
            scheduler, uuid4(), executor, worker_id="specialist-1", runs=_Runs()
        )
        job_id = _research_job(scheduler, f"transient-{expected_code}")

        assert await worker.tick() is True
        job = scheduler.get(job_id)
        assert job.state is JobState.RETRY_WAIT
        assert job.last_error_code == expected_code
        assert job.attempts == 1

    asyncio.run(exercise())


def test_specialist_worker_pauses_on_budget_and_resumes_with_new_budget() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        job_id = _research_job(scheduler, "budget", budget=JobBudget(max_tokens=10))
        state = {"paused": True}

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            if state["paused"]:
                return _result(
                    request,
                    RoleExecutionStatus.PAUSED,
                    error_code="budget_exhausted",
                    usage=JobUsage(tokens=10),
                    checkpoint_ref="cp-budget",
                )
            return _result(
                request,
                RoleExecutionStatus.SUCCEEDED,
                usage=JobUsage(tokens=12),
                checkpoint_ref="cp-budget",
                sanitized_result={"answer_summary": "done"},
            )

        executor = _FakeExecutor(outcome)
        worker = SpecialistWorker(
            scheduler, uuid4(), executor, worker_id="specialist-1", runs=_Runs()
        )
        assert await worker.tick() is True
        paused = scheduler.get(job_id)
        assert paused.state is JobState.PAUSED
        assert paused.paused_reason == "budget"
        assert paused.checkpoint_ref == "cp-budget"
        assert paused.usage.tokens == 10

        scheduler.resume(job_id, budget=JobBudget(max_tokens=20))
        state["paused"] = False
        assert await worker.tick() is True
        resumed = scheduler.get(job_id)
        assert resumed.state is JobState.SUCCEEDED
        assert executor.calls[-1].budget == JobBudget(max_tokens=20)
        assert executor.calls[-1].checkpoint_ref == "cp-budget"
        assert executor.calls[-1].usage.tokens == 10

    asyncio.run(exercise())


def test_specialist_worker_cancel_confirmed_and_unconfirmed() -> None:
    async def exercise() -> None:
        for confirmed, expected_state in (
            (True, JobState.CANCELLED),
            (False, JobState.CANCEL_PENDING),
        ):
            clock = _FakeClock()
            scheduler = _scheduler(clock)
            job_id = _research_job(scheduler, f"cancel-{confirmed}")

            def outcome(
                request: SpecialistRequest,
                *,
                scheduler: PriorityJobScheduler = scheduler,
                confirmed: bool = confirmed,
            ) -> RoleExecutionResult:
                scheduler.request_cancel(
                    str(request.intake.job_id), reason="test_cancel"
                )
                if confirmed:
                    return _result(
                        request,
                        RoleExecutionStatus.CANCELLED,
                        error_code="cancelled",
                        checkpoint_ref="cp-cancel",
                        cancel_confirmed=True,
                    )
                return _result(
                    request,
                    RoleExecutionStatus.CANCEL_PENDING,
                    error_code="cancel_pending",
                    checkpoint_ref="cp-cancel",
                    cancel_confirmed=False,
                )

            runs = _Runs()
            worker = SpecialistWorker(
                scheduler,
                uuid4(),
                _FakeExecutor(outcome),
                worker_id="specialist-1",
                runs=runs,
            )
            assert await worker.tick() is True
            job = scheduler.get(job_id)
            assert job.state is expected_state
            assert runs.finished[-1][1] is AgentRunStatus.CANCELLED
            if confirmed:
                assert job.lease_owner is None
                assert job.last_error_code is None or job.last_error_code == "cancelled"
            else:
                assert job.lease_owner == "specialist-1"
                assert job.cancel_reason is not None

    asyncio.run(exercise())


def test_specialist_worker_does_not_commit_after_lease_lost() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        job_id = _research_job(scheduler, "lease-lost")
        runs = _Runs()

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            with scheduler.repository.transaction():
                stored = scheduler.repository.get(str(request.intake.job_id))
                assert stored is not None
                scheduler.repository.put(replace(stored, lease_owner="someone-else"))
            return _result(
                request,
                RoleExecutionStatus.SUCCEEDED,
                checkpoint_ref="cp-lost",
                sanitized_result={"answer_summary": "must-not-commit"},
            )

        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            _FakeExecutor(outcome),
            worker_id="specialist-1",
            runs=runs,
        )
        assert await worker.tick() is True
        job = scheduler.get(job_id)
        assert job.state is JobState.RUNNING
        assert job.lease_owner == "someone-else"
        assert job.result_ref is None
        assert job.usage.tokens == 0
        assert runs.finished[-1][1] is AgentRunStatus.FAILED
        assert runs.finished[-1][3] == "lease_lost"

    asyncio.run(exercise())


def test_specialist_worker_fails_main_and_unsupported_kind() -> None:
    async def exercise() -> None:
        for kind in ("main", "chat", "unknown-kind"):
            clock = _FakeClock()
            scheduler = _scheduler(clock)
            job = scheduler.enqueue(
                NewJob(
                    kind=kind,
                    idempotency_key=f"unsupported-{kind}",
                    priority=Priority.P2,
                )
            ).job
            runs = _Runs()
            worker = SpecialistWorker(
                scheduler,
                uuid4(),
                _FakeExecutor(
                    lambda request: _result(request, RoleExecutionStatus.SUCCEEDED)
                ),
                worker_id="specialist-1",
                runs=runs,
            )
            assert await worker.tick() is True
            stored = scheduler.get(job.id)
            assert stored.state is JobState.FAILED
            assert stored.last_error_code == "unsupported_job_kind"
            assert stored.attempts == 1
            assert runs.begun == []

    asyncio.run(exercise())


class _FakeRouter:
    def __init__(self) -> None:
        self.requests: list[LLMRequest] = []
        self.tags: list[str] = []

    @property
    def active_request_id(self) -> UUID | None:
        return None

    def slot_state(self) -> Any:
        return SimpleNamespace(
            lifecycle_state="idle",
            request_id=None,
            owner_epoch=0,
            unknown_reason=None,
        )

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.requests.append(request)
        text = "\n".join(message.text for message in request.messages)
        if "Role input" in text:
            self.tags.append("specialist")
            payload = (
                '{"answer_summary":"ok","source_refs":[],'
                '"timestamp":"2026-12-26T00:00:00Z","confidence":0.5,'
                '"conflicts":[],"knowledge_candidate":null}'
            )
        else:
            self.tags.append("chat")
            payload = "chat ok"
        yield LLMTextDelta(request.request_id, payload)
        yield LLMCompleted(
            request.request_id,
            usage=LLMUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
        )

    async def cancel_active(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED

    async def confirm_termination(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


class _ChatStore:
    def __init__(self, claims: list[Claim]) -> None:
        self._claims = list(claims)
        self.finished: list[tuple[str, str | None, str | None]] = []
        self.deltas: list[str] = []
        self.heartbeats: list[str] = []

    @asynccontextmanager
    async def worker_lock(self) -> AsyncGenerator[bool]:
        yield True

    async def record_worker_heartbeat(self, _worker_id: UUID, status: str) -> None:
        self.heartbeats.append(status)

    async def claim(self, _owner_id: UUID, _worker_id: UUID) -> Claim | None:
        if not self._claims:
            return None
        return self._claims.pop(0)

    async def job_counts(self, _owner_id: UUID) -> dict[str, int]:
        return {"queued": len(self._claims)}

    async def context(self, _claim: Claim) -> list[tuple[str, str]]:
        return [("user", "hello")]

    async def delta(self, _claim: Claim, text: str) -> bool:
        self.deltas.append(text)
        return True

    async def voice(self, _claim: Claim, text: str) -> bool:
        del text
        return True

    async def renew_lease(self, _claim: Claim) -> bool:
        return False

    async def finish(
        self,
        _claim: Claim,
        event_type: EventType,
        *,
        reply: str | None = None,
        code: str | None = None,
        parts: tuple[object, ...] = (),
    ) -> None:
        del parts
        self.finished.append((event_type, reply, code))


class _PendingChatStore(_ChatStore):
    async def claim(self, _owner_id: UUID, _worker_id: UUID) -> Claim | None:
        return None


def _chat_claim() -> Claim:
    return Claim(
        Turn(
            id=uuid4(),
            conversation_id=uuid4(),
            state="running",
            trace_id=uuid4(),
            version=1,
        ),
        uuid4(),
        uuid4(),
        1,
        1,
        "concise",
    )


def _dynamic_worker(
    scheduler: PriorityJobScheduler,
    chat_store: _ChatStore,
    router: _FakeRouter,
) -> DynamicAgentWorker:
    async def build_bundle(
        _provider_store: ProviderRepository,
        _owner_id: UUID,
        **_kwargs: object,
    ) -> LLMBundle:
        return LLMBundle(
            router=cast(PolicyLLMRouter, router),
            slot_stores=(),
            model="mock-model",
            signature="sig-1",
        )

    return DynamicAgentWorker(
        cast(PostgresChat, chat_store),
        cast(ProviderRepository, object()),
        slot_root=Path("unused"),
        scheduler=scheduler,
        bundle_builder=build_bundle,
    )


def test_dynamic_agent_worker_runs_p0_specialist_before_chat() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        p0_id = _research_job(
            scheduler, "p0", priority=Priority.P0, budget=JobBudget(max_tokens=100000)
        )
        p2_id = _research_job(
            scheduler, "p2", priority=Priority.P2, budget=JobBudget(max_tokens=100000)
        )
        chat_store = _ChatStore([_chat_claim()])
        router = _FakeRouter()
        worker = _dynamic_worker(scheduler, chat_store, router)

        assert await worker.tick_owner(uuid4()) is True
        # P0 specialist preempts the P1 chat turn; P2 waits until chat is idle.
        assert router.tags == ["specialist", "chat"]
        assert scheduler.get(p0_id).state is JobState.SUCCEEDED
        assert scheduler.get(p2_id).state is JobState.QUEUED

        assert await worker.tick_owner(uuid4()) is True
        assert router.tags == ["specialist", "chat", "specialist"]
        assert scheduler.get(p2_id).state is JobState.SUCCEEDED
        await worker.aclose()

    asyncio.run(exercise())


def test_dynamic_agent_worker_p2_specialist_does_not_block_chat() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        p2_id = _research_job(
            scheduler,
            "p2-only",
            priority=Priority.P2,
            budget=JobBudget(max_tokens=100000),
        )
        chat_store = _ChatStore([_chat_claim()])
        router = _FakeRouter()
        worker = _dynamic_worker(scheduler, chat_store, router)

        assert await worker.tick_owner(uuid4()) is True
        assert router.tags == ["chat"]
        assert scheduler.get(p2_id).state is JobState.QUEUED

        assert await worker.tick_owner(uuid4()) is True
        assert router.tags == ["chat", "specialist"]
        assert scheduler.get(p2_id).state is JobState.SUCCEEDED

    asyncio.run(exercise())


def test_dynamic_agent_worker_does_not_claim_p2_while_chat_pending() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        p2_id = _research_job(
            scheduler,
            "p2-blocked",
            priority=Priority.P2,
            budget=JobBudget(max_tokens=100000),
        )
        chat_store = _PendingChatStore([_chat_claim()])
        router = _FakeRouter()
        worker = _dynamic_worker(scheduler, chat_store, router)
        owner_id = uuid4()
        outbox_before = len(scheduler.outbox())

        for _ in range(3):
            assert await worker.tick_owner(owner_id) is False

        blocked = scheduler.get(p2_id)
        assert blocked.state is JobState.QUEUED
        assert blocked.attempts == 0
        assert blocked.lease_epoch == 0
        assert len(scheduler.outbox()) == outbox_before
        assert router.tags == []

        # P1 specialists keep their existing policy while chat is pending.
        p1_id = _research_job(
            scheduler,
            "p1-unblocked",
            priority=Priority.P1,
            budget=JobBudget(max_tokens=100000),
        )
        assert await worker.tick_owner(owner_id) is True
        assert scheduler.get(p1_id).state is JobState.SUCCEEDED
        assert scheduler.get(p2_id).state is JobState.QUEUED
        assert scheduler.get(p2_id).attempts == 0
        assert router.tags == ["specialist"]
        await worker.aclose()

    asyncio.run(exercise())


def test_dynamic_agent_worker_shares_one_bundle_for_chat_and_specialist() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        _research_job(
            scheduler,
            "shared",
            priority=Priority.P0,
            budget=JobBudget(max_tokens=100000),
        )
        chat_store = _ChatStore([_chat_claim()])
        router = _FakeRouter()
        built: list[LLMBundle] = []

        async def build_bundle(
            _provider_store: ProviderRepository,
            _owner_id: UUID,
            **_kwargs: object,
        ) -> LLMBundle:
            bundle = LLMBundle(
                router=cast(PolicyLLMRouter, router),
                slot_stores=(),
                model="mock-model",
                signature="sig-shared",
            )
            built.append(bundle)
            return bundle

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            scheduler=scheduler,
            bundle_builder=build_bundle,
        )
        assert await worker.tick_owner(uuid4()) is True
        assert router.tags == ["specialist", "chat"]
        assert len(built) == 1
        # Both requests went through the same shared router/slot bundle.
        assert len(router.requests) == 2
        assert worker.bundle is built[0]

    asyncio.run(exercise())


RESEARCH_OUTPUT_JSON = json.dumps(
    {
        "answer_summary": "synthetic summary",
        "source_refs": [],
        "timestamp": "2026-12-26T00:00:00Z",
        "confidence": 0.5,
        "conflicts": [],
        "knowledge_candidate": None,
    }
)


def test_specialist_worker_strips_intake_keys_for_strict_role_inputs() -> None:
    async def exercise() -> None:
        outputs = {
            "research": RESEARCH_OUTPUT_JSON,
            "secretary": json.dumps(
                {
                    "status": "completed",
                    "summary": "ok",
                    "data_summaries": [],
                    "proposal": None,
                    "action_receipt": None,
                    "follow_up": None,
                }
            ),
            "infrastructure": json.dumps(
                {
                    "incident_ref": "inc-1",
                    "facts": [],
                    "hypotheses": [],
                    "impact": "",
                    "suggested_actions": [],
                    "severity_suggestion": None,
                    "unanswered_questions": [],
                }
            ),
        }

        class _RoleGateway:
            def __init__(self) -> None:
                self.requests: list[LLMRequest] = []
                self.active_request_id: UUID | None = None

            async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
                self.requests.append(request)
                text = "\n".join(message.text for message in request.messages)
                if "role=research" in text:
                    payload = outputs["research"]
                elif "role=secretary" in text:
                    payload = outputs["secretary"]
                else:
                    payload = outputs["infrastructure"]
                yield LLMTextDelta(request.request_id, payload)
                yield LLMCompleted(
                    request.request_id,
                    usage=LLMUsage(
                        prompt_tokens=1, completion_tokens=1, total_tokens=2
                    ),
                )

            async def cancel_active(self, request_id: UUID) -> CancelResult:
                del request_id
                return CancelResult.UNCONFIRMED

            async def confirm_termination(self, request_id: UUID) -> CancelResult:
                del request_id
                return CancelResult.UNCONFIRMED

        gateway = _RoleGateway()
        executor = RoleExecutor(
            gateway, "mock-model", registry=AgentManifestRegistry.load_default()
        )
        role_payloads: dict[str, dict[str, object]] = {
            "research": {
                "query": "synthetic",
                "area": "weather",
                "freshness": "today",
            },
            "secretary": {
                "request": "synthetic",
                "timezone": "UTC",
                "resources": [],
            },
            "infrastructure": {
                "target": "api",
                "window": "15m",
                "signals": ["cpu"],
                "incident_ref": "inc-1",
            },
        }
        intake_extras: dict[str, object] = {
            "temporary": False,
            "origin_character_id": str(uuid4()),
            "bundle_version": "bundle-v1",
            "generation_id": "gen-1",
            "persona_id": str(uuid4()),
            "scope_kind": "owner_shared",
            "source": "scheduler",
        }
        for kind, payload in role_payloads.items():
            clock = _FakeClock()
            scheduler = _scheduler(clock)
            job = scheduler.enqueue(
                NewJob(
                    kind=kind,
                    idempotency_key=f"intake-{kind}",
                    priority=Priority.P2,
                    payload={**payload, **intake_extras},
                )
            ).job
            worker = SpecialistWorker(
                scheduler,
                uuid4(),
                executor,
                worker_id="specialist-intake",
                runs=_Runs(),
            )
            assert await worker.tick() is True
            stored = scheduler.get(job.id)
            assert stored.state is JobState.SUCCEEDED, (
                kind,
                stored.last_error_code,
            )
        assert len(gateway.requests) == 3

    asyncio.run(exercise())


class _BusyGateway:
    def __init__(self) -> None:
        self.requests: list[UUID] = []

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.requests.append(request.request_id)
        raise LLMGatewayBusy("slot busy")
        yield  # pragma: no cover - unreachable, keeps generator shape.

    async def cancel_active(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED

    async def confirm_termination(self, request_id: UUID) -> CancelResult:
        del request_id
        return CancelResult.UNCONFIRMED


class _TimeoutProvider:
    def __init__(self, cancel_result: CancelResult) -> None:
        self.cancel_result = cancel_result
        self.requests: list[UUID] = []
        self.cancelled: list[UUID] = []

    async def capabilities(self) -> LLMCapabilities:
        return LLMCapabilities(frozenset({"test-model"}))

    def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        async def generate() -> AsyncGenerator[LLMEvent]:
            self.requests.append(request.request_id)
            raise LLMTimeout("timeout")
            yield  # pragma: no cover - unreachable, keeps generator shape.

        return generate()

    async def cancel(self, request_id: UUID) -> CancelResult:
        self.cancelled.append(request_id)
        return self.cancel_result


def test_real_gateway_timeout_confirmed_releases_slot_and_retries(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock, max_attempts=2)
        job_id = _research_job(scheduler, "real-confirmed")
        slot_store = LLMSlotStore.initialize(
            tmp_path / "slot-confirmed", subscription_id=uuid4()
        )
        provider = _TimeoutProvider(CancelResult.CONFIRMED)
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=5.0)
        executor = RoleExecutor(
            gateway, "test-model", registry=AgentManifestRegistry.load_default()
        )
        runs = _Runs()
        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            executor,
            worker_id="specialist-real",
            runs=runs,
        )

        assert await worker.tick() is True
        job = scheduler.get(job_id)
        assert job.state is JobState.RETRY_WAIT
        assert job.last_error_code == "provider_timeout"
        assert provider.cancelled == provider.requests
        assert job.request_id == str(provider.requests[0])
        assert runs.provider_requests == [("run-1", job.request_id)]
        state = slot_store.inspect()
        assert state.lifecycle_state == "idle"
        assert state.request_id is None

    asyncio.run(exercise())


def test_real_gateway_timeout_unconfirmed_blocks_via_job_request_id(
    tmp_path: Path,
) -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        job_id = _research_job(scheduler, "real-unconfirmed")
        slot_store = LLMSlotStore.initialize(
            tmp_path / "slot-unconfirmed", subscription_id=uuid4()
        )
        provider = _TimeoutProvider(CancelResult.UNCONFIRMED)
        gateway = LLMGateway(provider, slot_store=slot_store, timeout_seconds=5.0)
        executor = RoleExecutor(
            gateway, "test-model", registry=AgentManifestRegistry.load_default()
        )
        runs = _Runs()
        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            executor,
            worker_id="specialist-real",
            runs=runs,
        )

        assert await worker.tick() is True
        job = scheduler.get(job_id)
        assert job.state is JobState.CANCEL_PENDING
        assert job.request_id is not None
        assert job.request_id == str(provider.requests[0])
        assert runs.provider_requests == [("run-1", job.request_id)]
        slot_state = slot_store.inspect()
        assert slot_state.lifecycle_state == "unknown"
        assert str(slot_state.request_id) == job.request_id

        report = SlotReconciler(scheduler, (slot_store,)).reconcile(now=clock.now)
        assert report.cancel_pending == ()
        assert scheduler.get(job_id).state is JobState.CANCEL_PENDING
        assert scheduler.claim("worker-2") is None

    asyncio.run(exercise())


def test_specialist_worker_renews_lease_during_long_execution() -> None:
    async def exercise() -> None:
        scheduler = PriorityJobScheduler(
            InMemoryJobRepository(),
            policy=SchedulerPolicy(
                retry=RetryPolicy(
                    max_attempts=2,
                    base_delay_ms=1000,
                    max_delay_ms=1000,
                    jitter_ratio=0.0,
                ),
                lease_seconds=0.3,
            ),
            rng=lambda: 0.0,
        )
        job_id = _research_job(scheduler, "long-running")

        async def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            await asyncio.sleep(0.75)
            return _result(
                request,
                RoleExecutionStatus.SUCCEEDED,
                checkpoint_ref="cp-long",
                sanitized_result={"answer_summary": "ok"},
            )

        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            _FakeExecutor(outcome),
            worker_id="specialist-long",
            runs=_Runs(),
            lease_renew_interval_seconds=0.05,
        )
        assert await worker.tick() is True
        job = scheduler.get(job_id)
        assert job.state is JobState.SUCCEEDED
        assert job.checkpoint_ref == "cp-long"

    asyncio.run(exercise())


def test_specialist_worker_cancels_execution_on_lease_lost() -> None:
    async def exercise() -> None:
        scheduler = PriorityJobScheduler(
            InMemoryJobRepository(),
            policy=SchedulerPolicy(
                retry=RetryPolicy(
                    max_attempts=2,
                    base_delay_ms=1000,
                    max_delay_ms=1000,
                    jitter_ratio=0.0,
                ),
                lease_seconds=30.0,
            ),
            rng=lambda: 0.0,
        )
        job_id = _research_job(scheduler, "lease-lost-mid")
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return _result(
                request,
                RoleExecutionStatus.SUCCEEDED,
                sanitized_result={"answer_summary": "never"},
            )

        runs = _Runs()
        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            _FakeExecutor(outcome),
            worker_id="specialist-1",
            runs=runs,
            lease_renew_interval_seconds=0.02,
        )
        task = asyncio.create_task(worker.tick())
        await started.wait()
        with scheduler.repository.transaction():
            current = scheduler.repository.get(job_id)
            assert current is not None
            scheduler.repository.put(replace(current, lease_owner="someone-else"))
        assert await asyncio.wait_for(task, timeout=5) is True
        assert cancelled.is_set()
        job = scheduler.get(job_id)
        assert job.state is not JobState.SUCCEEDED
        assert job.lease_owner == "someone-else"
        assert runs.finished[-1][1] is AgentRunStatus.FAILED
        assert runs.finished[-1][3] == "lease_lost"

    asyncio.run(exercise())


def test_specialist_worker_treats_tool_effect_unknown_as_non_retryable() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock, max_attempts=3)
        job_id = _research_job(scheduler, "tool-unknown")
        executor = _FakeExecutor(
            lambda request: _result(
                request,
                RoleExecutionStatus.FAILED,
                error_code="tool_effect_unknown",
            )
        )
        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            executor,
            worker_id="specialist-1",
            runs=_Runs(),
        )
        assert await worker.tick() is True
        job = scheduler.get(job_id)
        assert job.state is JobState.FAILED
        assert job.last_error_code == "tool_effect_unknown"
        assert await worker.tick() is False

    asyncio.run(exercise())


def test_dynamic_agent_worker_yields_p2_specialist_for_p0_and_resumes() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        p2_id = _research_job(
            scheduler,
            "yield-p2",
            priority=Priority.P2,
            budget=JobBudget(max_tokens=100000),
        )
        attempts: dict[str, int] = {}
        order: list[str] = []
        p0_ids: list[str] = []

        class _YieldGateway:
            def __init__(self) -> None:
                self.active_request_id: UUID | None = None

            async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
                text = "\n".join(message.text for message in request.messages)
                match = re.search(r"job_id=([0-9a-f-]+)", text)
                assert match is not None
                job_id = match.group(1)
                count = attempts.get(job_id, 0) + 1
                attempts[job_id] = count
                if job_id == p2_id and count == 1:
                    p0 = scheduler.enqueue(
                        NewJob(
                            kind="research",
                            idempotency_key="p0-arrived",
                            priority=Priority.P0,
                            payload={
                                "query": "synthetic",
                                "area": "weather",
                                "freshness": "today",
                            },
                            budget=JobBudget(max_tokens=100000),
                        )
                    ).job
                    p0_ids.append(p0.id)
                    order.append("p2:1")
                    payload = "not-json"
                elif job_id == p2_id:
                    order.append("p2:2")
                    payload = RESEARCH_OUTPUT_JSON
                else:
                    order.append("p0:1")
                    payload = RESEARCH_OUTPUT_JSON
                yield LLMTextDelta(request.request_id, payload)
                yield LLMCompleted(
                    request.request_id,
                    usage=LLMUsage(total_tokens=2),
                )

            async def cancel_active(self, request_id: UUID) -> CancelResult:
                del request_id
                return CancelResult.UNCONFIRMED

            async def confirm_termination(self, request_id: UUID) -> CancelResult:
                del request_id
                return CancelResult.UNCONFIRMED

        gateway = _YieldGateway()
        inner = RoleExecutor(
            gateway, "mock-model", registry=AgentManifestRegistry.load_default()
        )
        recorded: list[SpecialistRequest] = []

        class _RecordingExecutor:
            def __init__(self) -> None:
                self.registry = inner.registry

            async def execute(
                self,
                request: SpecialistRequest,
                *,
                should_yield: Any = None,
                on_provider_request: Any = None,
            ) -> RoleExecutionResult:
                recorded.append(request)
                return await inner.execute(
                    request,
                    should_yield=should_yield,
                    on_provider_request=on_provider_request,
                )

        executor = _RecordingExecutor()
        chat_store = _ChatStore([])
        router = _FakeRouter()

        async def build_bundle(
            _provider_store: ProviderRepository,
            _owner_id: UUID,
            **_kwargs: object,
        ) -> LLMBundle:
            return LLMBundle(
                router=cast(PolicyLLMRouter, router),
                slot_stores=(),
                model="mock-model",
                signature="sig-yield",
            )

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            scheduler=scheduler,
            bundle_builder=build_bundle,
            specialist_factory=lambda _bundle: executor,
        )
        owner_id = uuid4()

        assert await worker.tick_owner(owner_id) is True
        first = scheduler.get(p2_id)
        assert first.state is JobState.QUEUED
        assert first.checkpoint_ref is not None
        assert first.attempts == 0
        assert len(p0_ids) == 1
        assert scheduler.get(p0_ids[0]).state is JobState.QUEUED
        yielded_checkpoint = first.checkpoint_ref

        assert await worker.tick_owner(owner_id) is True
        assert scheduler.get(p0_ids[0]).state is JobState.SUCCEEDED
        assert scheduler.get(p2_id).state is JobState.SUCCEEDED
        assert order == ["p2:1", "p0:1", "p2:2"]
        assert len(recorded) == 3
        assert recorded[0].checkpoint_ref is None
        assert recorded[2].checkpoint_ref == yielded_checkpoint
        await worker.aclose()

    asyncio.run(exercise())


def test_specialist_worker_kinds_filter_excludes_proactive_delivery() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        proactive_job = scheduler.enqueue(
            NewJob(
                kind="proactive",
                idempotency_key="proactive-filter",
                priority=Priority.P3,
                payload={
                    "rule_id": "greeting-rule",
                    "trigger": "greeting",
                    "category": "greeting",
                    "due_at": clock.now.isoformat(),
                },
            )
        ).job
        research_id = _research_job(scheduler, "research-filter")
        executor = _FakeExecutor(
            lambda request: _result(request, RoleExecutionStatus.SUCCEEDED)
        )
        research_worker = SpecialistWorker(
            scheduler,
            uuid4(),
            executor,
            worker_id="specialist-research",
            runs=_Runs(),
            kinds=[AgentRole.RESEARCH],
        )
        pending = research_worker.next_priority()
        assert pending is not None
        assert pending.rank < Priority.P3.rank
        assert await research_worker.tick() is True
        assert scheduler.get(research_id).state is JobState.SUCCEEDED
        assert scheduler.get(proactive_job.id).state is JobState.QUEUED
        assert await research_worker.tick() is False

        proactive_worker = SpecialistWorker(
            scheduler,
            uuid4(),
            executor,
            worker_id="specialist-proactive",
            runs=_Runs(),
            kinds={AgentRole.PROACTIVE.value},
        )
        assert await proactive_worker.tick() is True
        assert scheduler.get(proactive_job.id).state is JobState.SUCCEEDED

    asyncio.run(exercise())


def test_specialist_worker_records_fallback_and_llm_failure_as_failed_run() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        runs = _Runs()
        executor = _FakeExecutor(
            lambda request: RoleExecutionResult(
                status=RoleExecutionStatus.FALLBACK,
                role=request.intake.role,
                error_code="provider_error",
                attempts=1,
                steps=1,
                usage=JobUsage(),
                checkpoint_ref=request.checkpoint_ref,
                llm_called=True,
                llm_failed=True,
            )
        )
        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            executor,
            worker_id="specialist-1",
            runs=runs,
        )
        job_id = _research_job(scheduler, "fallback-run")
        assert await worker.tick() is True
        assert scheduler.get(job_id).state is JobState.SUCCEEDED
        assert runs.finished == [
            ("run-1", AgentRunStatus.FAILED, None, "provider_error")
        ]

        runs2 = _Runs()
        executor2 = _FakeExecutor(
            lambda request: RoleExecutionResult(
                status=RoleExecutionStatus.SUCCEEDED,
                role=request.intake.role,
                sanitized_result={"answer_summary": "ok"},
                error_code=None,
                attempts=1,
                steps=1,
                usage=JobUsage(),
                checkpoint_ref=request.checkpoint_ref,
                llm_called=True,
                llm_failed=True,
            )
        )
        worker2 = SpecialistWorker(
            scheduler,
            uuid4(),
            executor2,
            worker_id="specialist-2",
            runs=runs2,
        )
        job_id2 = _research_job(scheduler, "llm-failed-run")
        assert await worker2.tick() is True
        assert scheduler.get(job_id2).state is JobState.SUCCEEDED
        assert runs2.finished == [("run-1", AgentRunStatus.FAILED, None, "llm_failed")]

    asyncio.run(exercise())


def test_dynamic_agent_worker_without_llm_runs_proactive_fallback() -> None:
    async def exercise() -> None:
        clock = _FakeClock(datetime(2026, 12, 26, 2, 0, tzinfo=UTC))
        scheduler = _scheduler(clock)
        owner = uuid4()
        policies = InMemoryProactivePolicyStore()
        policy = ProactivePolicy(
            enabled=True,
            briefings=BriefingPolicy(
                morning_enabled=True,
                evening_enabled=False,
                consent=True,
                channel="push",
            ),
        )
        _current, version = await policies.get(owner)
        await policies.set(owner, policy, expected_version=version, now=clock.now)
        notifications = NotificationService(InMemoryNotificationStore(), now=clock)
        runtime = ProactiveRuntime(
            policies=policies,
            notification_policies=InMemoryNotificationPolicyReader(),
            recent_activity=InMemoryRecentActivityReader(),
            deliveries=InMemoryProactiveDeliveryStore(),
            notifications=notifications,
            timezone="Asia/Seoul",
            now=clock,
        )
        job = scheduler.enqueue(
            NewJob(
                kind="proactive",
                idempotency_key="proactive-unconfigured",
                priority=Priority.P3,
                due_at=clock.now,
                payload={
                    "rule_id": "morning-briefing",
                    "trigger": "morning_briefing",
                    "category": "briefing",
                    "due_at": clock.now.isoformat(),
                    "timezone": None,
                },
            )
        ).job

        async def failing_builder(*_args: object, **_kwargs: object) -> LLMBundle:
            raise ValueError("No enabled LLM provider configured")

        worker = DynamicAgentWorker(
            cast(PostgresChat, _ChatStore([])),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            scheduler=scheduler,
            bundle_builder=failing_builder,
            proactive_runtime=runtime,
        )
        assert await worker.tick_owner(owner) is True
        assert scheduler.get(job.id).state is JobState.SUCCEEDED
        created = await notifications.list_notifications(owner)
        assert len(created) == 1
        assert created[0].type == "proactive"
        assert created[0].severity == "NORMAL"
        await worker.aclose()

    asyncio.run(exercise())


class _MutableSlotStore:
    def __init__(
        self,
        lifecycle_state: SlotLifecycle = "idle",
        request_id: UUID | None = None,
    ) -> None:
        self._subscription_id = uuid4()
        self.lifecycle_state = lifecycle_state
        self.request_id = request_id
        self.state_calls = 0
        self.inspect_calls = 0

    def _slot_state(self) -> SlotState:
        return SlotState(
            subscription_id=self._subscription_id,
            request_id=self.request_id,
            owner_epoch=0,
            lifecycle_state=self.lifecycle_state,
            unknown_reason=None,
            started_at=None,
            updated_at=None,
        )

    def state(self) -> SlotState:
        self.state_calls += 1
        return self._slot_state()

    def inspect(self) -> SlotState:
        self.inspect_calls += 1
        return self._slot_state()

    def close(self) -> None:
        pass


def test_specialist_worker_maps_gateway_busy_to_retryable_provider_busy() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock, max_attempts=2)
        job_id = _research_job(scheduler, "gateway-busy")
        runs = _Runs()

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            del request
            raise LLMGatewayBusy("slot busy")

        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            _FakeExecutor(outcome),
            worker_id="specialist-busy",
            runs=runs,
        )

        assert await worker.tick() is True
        job = scheduler.get(job_id)
        assert job.state is JobState.RETRY_WAIT
        assert job.last_error_code == "provider_busy"
        assert job.attempts == 1
        assert runs.finished == [
            ("run-1", AgentRunStatus.FAILED, None, "provider_busy")
        ]

    asyncio.run(exercise())


def test_specialist_worker_gateway_busy_retries_without_usage_calls() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock, max_attempts=2)
        job_id = _research_job(scheduler, "real-busy-retry")
        gateway = _BusyGateway()
        executor = RoleExecutor(
            gateway, "test-model", registry=AgentManifestRegistry.load_default()
        )
        runs = _Runs()
        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            executor,
            worker_id="specialist-busy-retry",
            runs=runs,
        )

        assert await worker.tick() is True
        job = scheduler.get(job_id)
        assert job.state is JobState.RETRY_WAIT
        assert job.last_error_code == "provider_busy"
        assert job.attempts == 1
        assert job.usage.calls == 0

        clock.advance(seconds=1)
        assert await worker.tick() is True
        job = scheduler.get(job_id)
        assert job.state is JobState.DEAD_LETTER
        assert job.last_error_code == "provider_busy"
        assert job.attempts == 2
        assert job.usage.calls == 0
        assert len(gateway.requests) == 2

    asyncio.run(exercise())


@pytest.mark.parametrize("lifecycle", ["active", "unknown"])
def test_specialist_worker_defers_llm_jobs_while_slot_blocked_then_recovers(
    lifecycle: SlotLifecycle,
) -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        research_id = _research_job(scheduler, f"slot-{lifecycle}")
        memory_job = scheduler.enqueue(
            NewJob(
                kind="memory",
                idempotency_key=f"memory-{lifecycle}",
                priority=Priority.P2,
            )
        ).job
        slot_store = _MutableSlotStore(lifecycle, request_id=uuid4())
        executor = _FakeExecutor(
            lambda request: _result(request, RoleExecutionStatus.SUCCEEDED)
        )
        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            executor,
            worker_id=f"specialist-{lifecycle}",
            runs=_Runs(),
            slot_stores=(slot_store,),
        )

        assert await worker.tick() is True
        assert slot_store.state_calls == 1
        assert slot_store.inspect_calls == 0
        assert scheduler.get(memory_job.id).state is JobState.SUCCEEDED
        research = scheduler.get(research_id)
        assert research.state is JobState.QUEUED
        assert research.attempts == 0
        assert [call.intake.role for call in executor.calls] == [AgentRole.MEMORY]
        assert await worker.tick() is False
        assert slot_store.state_calls == 2
        assert slot_store.inspect_calls == 0
        assert scheduler.get(research_id).state is JobState.QUEUED

        slot_store.lifecycle_state = "idle"
        slot_store.request_id = None
        assert await worker.tick() is True
        assert slot_store.state_calls == 3
        assert slot_store.inspect_calls == 0
        assert scheduler.get(research_id).state is JobState.SUCCEEDED
        assert [call.intake.role for call in executor.calls] == [
            AgentRole.MEMORY,
            AgentRole.RESEARCH,
        ]

    asyncio.run(exercise())


def test_dynamic_agent_worker_defers_p0_specialist_while_slot_unknown_then_recovers() -> (
    None
):
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        p0_id = _research_job(
            scheduler,
            "slot-p0",
            priority=Priority.P0,
            budget=JobBudget(max_tokens=100000),
        )
        chat_store = _ChatStore([])
        router = _FakeRouter()
        slot_store = _MutableSlotStore("unknown", request_id=uuid4())

        async def build_bundle(
            _provider_store: ProviderRepository,
            _owner_id: UUID,
            **_kwargs: object,
        ) -> LLMBundle:
            return LLMBundle(
                router=cast(PolicyLLMRouter, router),
                slot_stores=(cast(LLMSlotStore, slot_store),),
                model="mock-model",
                signature="sig-slot",
            )

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            scheduler=scheduler,
            bundle_builder=build_bundle,
        )
        owner_id = uuid4()

        assert await worker.tick_owner(owner_id) is False
        job = scheduler.get(p0_id)
        assert job.state is JobState.QUEUED
        assert job.attempts == 0
        assert router.tags == []

        slot_store.lifecycle_state = "idle"
        slot_store.request_id = None
        assert await worker.tick_owner(owner_id) is True
        assert scheduler.get(p0_id).state is JobState.SUCCEEDED
        assert router.tags == ["specialist"]
        await worker.aclose()

    asyncio.run(exercise())


def test_dynamic_agent_worker_isolates_bundle_slot_failure_and_runs_proactive() -> None:
    async def exercise() -> None:
        clock = _FakeClock(datetime(2026, 12, 26, 2, 0, tzinfo=UTC))
        scheduler = _scheduler(clock)
        owner = uuid4()
        policies = InMemoryProactivePolicyStore()
        policy = ProactivePolicy(
            enabled=True,
            briefings=BriefingPolicy(
                morning_enabled=True,
                evening_enabled=False,
                consent=True,
                channel="push",
            ),
        )
        _current, version = await policies.get(owner)
        await policies.set(owner, policy, expected_version=version, now=clock.now)
        notifications = NotificationService(InMemoryNotificationStore(), now=clock)
        runtime = ProactiveRuntime(
            policies=policies,
            notification_policies=InMemoryNotificationPolicyReader(),
            recent_activity=InMemoryRecentActivityReader(),
            deliveries=InMemoryProactiveDeliveryStore(),
            notifications=notifications,
            timezone="Asia/Seoul",
            now=clock,
        )
        job = scheduler.enqueue(
            NewJob(
                kind="proactive",
                idempotency_key="proactive-slot-unavailable",
                priority=Priority.P3,
                due_at=clock.now,
                payload={
                    "rule_id": "morning-briefing",
                    "trigger": "morning_briefing",
                    "category": "briefing",
                    "due_at": clock.now.isoformat(),
                    "timezone": None,
                },
            )
        ).job
        chat_store = _ChatStore([_chat_claim()])

        async def failing_builder(*_args: object, **_kwargs: object) -> LLMBundle:
            raise LLMSlotUnavailable("slot state unavailable")

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            scheduler=scheduler,
            bundle_builder=failing_builder,
            proactive_runtime=runtime,
        )
        assert await worker.tick_owner(owner) is True
        assert scheduler.get(job.id).state is JobState.SUCCEEDED
        assert chat_store.finished == []
        created = await notifications.list_notifications(owner)
        assert len(created) == 1
        assert created[0].type == "proactive"
        await worker.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "error_type",
    [ValueError, LLMSlotUnavailable, RuntimeError],
    ids=["value_error", "slot_unavailable", "unexpected"],
)
def test_dynamic_agent_worker_ticks_proactive_deliveries_once_on_bundle_failure(
    monkeypatch: pytest.MonkeyPatch, error_type: type[Exception]
) -> None:
    async def exercise() -> None:
        clock = _FakeClock(datetime(2026, 12, 26, 2, 0, tzinfo=UTC))
        scheduler = _scheduler(clock)
        owner = uuid4()
        policies = InMemoryProactivePolicyStore()
        policy = ProactivePolicy(
            enabled=True,
            briefings=BriefingPolicy(
                morning_enabled=True,
                evening_enabled=False,
                consent=True,
                channel="push",
            ),
        )
        _current, version = await policies.get(owner)
        await policies.set(owner, policy, expected_version=version, now=clock.now)
        notifications = NotificationService(InMemoryNotificationStore(), now=clock)
        runtime = ProactiveRuntime(
            policies=policies,
            notification_policies=InMemoryNotificationPolicyReader(),
            recent_activity=InMemoryRecentActivityReader(),
            deliveries=InMemoryProactiveDeliveryStore(),
            notifications=notifications,
            timezone="Asia/Seoul",
            now=clock,
        )
        delivery_calls: list[UUID] = []
        original = runtime.tick_deliveries

        async def spy(owner_id: UUID) -> bool:
            delivery_calls.append(owner_id)
            return await original(owner_id)

        monkeypatch.setattr(runtime, "tick_deliveries", spy)
        job = scheduler.enqueue(
            NewJob(
                kind="proactive",
                idempotency_key="proactive-once",
                priority=Priority.P3,
                due_at=clock.now,
                payload={
                    "rule_id": "morning-briefing",
                    "trigger": "morning_briefing",
                    "category": "briefing",
                    "due_at": clock.now.isoformat(),
                    "timezone": None,
                },
            )
        ).job

        async def failing_builder(*_args: object, **_kwargs: object) -> LLMBundle:
            raise error_type("bundle unavailable")

        worker = DynamicAgentWorker(
            cast(PostgresChat, _ChatStore([])),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            scheduler=scheduler,
            bundle_builder=failing_builder,
            proactive_runtime=runtime,
        )
        assert await worker.tick_owner(owner) is True
        assert scheduler.get(job.id).state is JobState.SUCCEEDED
        assert delivery_calls == [owner]
        created = await notifications.list_notifications(owner)
        assert len(created) == 1
        assert created[0].type == "proactive"
        await worker.aclose()

    asyncio.run(exercise())


def test_dynamic_provider_chat_worker_isolates_slot_failure_without_failing_chat() -> (
    None
):
    async def exercise() -> None:
        chat_store = _ChatStore([_chat_claim()])

        class _FailingProviderStore:
            async def list_providers(self, _owner_id: UUID) -> list[object]:
                raise LLMSlotUnavailable("slot state unavailable")

        worker = DynamicProviderChatWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, _FailingProviderStore()),
            slot_root=Path("unused"),
        )

        assert await worker.tick_owner(uuid4()) is False
        assert chat_store.finished == []

    asyncio.run(exercise())


def test_dynamic_agent_worker_records_blocked_heartbeat_on_transient_bundle_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        chat_store = _ChatStore([_chat_claim()])
        secret_detail = "transient outage sk-secret-123"

        async def failing_builder(*_args: object, **_kwargs: object) -> LLMBundle:
            raise ProviderUnavailable(secret_detail)

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            bundle_builder=failing_builder,
        )
        with caplog.at_level(logging.WARNING):
            assert await worker.tick_owner(owner) is False
        assert chat_store.heartbeats == ["blocked"]
        assert chat_store.finished == []
        assert any(
            "agent_worker_bundle_unavailable" in record.message
            and "reason=provider_unavailable" in record.message
            and "error_type=ProviderUnavailable" in record.message
            and "persistent=false" in record.message
            for record in caplog.records
        )
        assert all(secret_detail not in record.message for record in caplog.records)

    asyncio.run(exercise())


def test_dynamic_agent_worker_fails_pending_turns_after_bounded_bundle_failures(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        chat_store = _ChatStore([_chat_claim(), _chat_claim()])
        secret_detail = "disk failure sk-secret-456"

        async def failing_builder(*_args: object, **_kwargs: object) -> LLMBundle:
            raise OSError(secret_detail)

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            bundle_builder=failing_builder,
        )
        with caplog.at_level(logging.WARNING):
            assert await worker.tick_owner(owner) is False
            assert await worker.tick_owner(owner) is False
            assert chat_store.finished == []
            assert await worker.tick_owner(owner) is True
        assert chat_store.heartbeats == ["blocked", "blocked", "blocked"]
        assert chat_store.finished == [
            ("chat.failed", None, "provider_unavailable"),
            ("chat.failed", None, "provider_unavailable"),
        ]
        failed_logs = [
            record.message
            for record in caplog.records
            if "chat_failed code=provider_unavailable" in record.message
        ]
        assert len(failed_logs) == 2
        assert all(secret_detail not in record.message for record in caplog.records)

    asyncio.run(exercise())


def test_dynamic_agent_worker_fails_pending_turns_immediately_on_blocked_endpoint() -> (
    None
):
    async def exercise() -> None:
        owner = uuid4()
        chat_store = _ChatStore([_chat_claim()])

        async def failing_builder(*_args: object, **_kwargs: object) -> LLMBundle:
            raise LLMEndpointBlocked("Provider host is blocked by SSRF policy")

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            bundle_builder=failing_builder,
        )
        assert await worker.tick_owner(owner) is True
        assert chat_store.heartbeats == ["blocked"]
        assert chat_store.finished == [("chat.failed", None, "endpoint_blocked")]

    asyncio.run(exercise())


def test_dynamic_provider_chat_worker_records_blocked_heartbeat_and_fails_pending_turn() -> (
    None
):
    async def exercise() -> None:
        chat_store = _ChatStore([_chat_claim()])

        class _FailingProviderStore:
            async def list_providers(self, _owner_id: UUID) -> list[object]:
                raise ProviderUnavailable("provider store unavailable")

        worker = DynamicProviderChatWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, _FailingProviderStore()),
            slot_root=Path("unused"),
        )
        owner = uuid4()
        assert await worker.tick_owner(owner) is False
        assert await worker.tick_owner(owner) is False
        assert chat_store.heartbeats == ["blocked", "blocked"]
        assert chat_store.finished == []
        assert await worker.tick_owner(owner) is True
        assert chat_store.heartbeats == ["blocked", "blocked", "blocked"]
        assert chat_store.finished == [("chat.failed", None, "provider_unavailable")]

    asyncio.run(exercise())


def test_dynamic_provider_chat_worker_fails_pending_turn_on_blocked_endpoint() -> None:
    async def exercise() -> None:
        chat_store = _ChatStore([_chat_claim()])

        class _BlockedProviderStore:
            async def list_providers(self, _owner_id: UUID) -> list[object]:
                raise LLMEndpointBlocked("Provider host is blocked by SSRF policy")

        worker = DynamicProviderChatWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, _BlockedProviderStore()),
            slot_root=Path("unused"),
        )
        assert await worker.tick_owner(uuid4()) is True
        assert chat_store.heartbeats == ["blocked"]
        assert chat_store.finished == [("chat.failed", None, "endpoint_blocked")]

    asyncio.run(exercise())


class _ToolValueArguments(ToolArguments):
    value: str = ""


def _registered_role_tool(
    tool_id: str,
    effect: Effect,
    *,
    roles: frozenset[str],
) -> RegisteredTool:
    async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, object]:
        del arguments, trace
        return {"content": "visible", "secret": "hidden"}

    return RegisteredTool(
        ToolDefinition(
            tool_id=tool_id,
            effect=effect,
            argument_type=_ToolValueArguments,
            roles=roles,
            resources=frozenset({"res-1"}),
        ),
        invoke,
    )


class _ToolCapturingExecutor:
    def __init__(self) -> None:
        self.registry = AgentManifestRegistry.load_default()
        self.tools: list[object] = []

    async def execute(
        self,
        request: SpecialistRequest,
        *,
        should_yield: Any = None,
        on_provider_request: Any = None,
        tools: Any = None,
    ) -> RoleExecutionResult:
        del should_yield, on_provider_request
        self.tools.append(tools)
        return _result(
            request,
            RoleExecutionStatus.SUCCEEDED,
            sanitized_result={"answer_summary": "ok"},
        )


def test_specialist_worker_wires_role_tool_bridge_with_effect_policy() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        service = ToolService(
            MemoryToolStore(),
            ToolRegistry(
                [
                    _registered_role_tool(
                        "web.search",
                        Effect.WEB_SEARCH,
                        roles=frozenset({"research"}),
                    ),
                    _registered_role_tool(
                        "cal.write",
                        Effect.CALENDAR_WRITE,
                        roles=frozenset({"research"}),
                    ),
                ]
            ),
        )
        executor = _ToolCapturingExecutor()
        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            cast(Any, executor),
            worker_id="specialist-tools",
            runs=_Runs(),
            tool_service=service,
            tool_classes={
                "web.search": "research_read",
                "cal.write": "research_read",
            },
            result_allowlists={"web.search": {"content"}},
        )
        _research_job(scheduler, "wired-tools")

        assert await worker.tick() is True
        assert len(executor.tools) == 1
        bridge = executor.tools[0]
        assert isinstance(bridge, RoleToolBridge)
        assert bridge.principal.role == "research"
        assert bridge.principal.source == "agent"
        assert bridge.principal.authenticated is True
        names = {definition.name for definition in bridge.definitions}
        assert role_tool_alias("web.search") in names
        # research uses proposal_only: write effects are denied fail-closed.
        assert role_tool_alias("cal.write") not in names
        assert (
            bridge.denied[role_tool_alias("cal.write")].code == "effect_policy_denied"
        )
        assert bridge.entries[role_tool_alias("web.search")].result_allowlist == (
            frozenset({"content"})
        )

    asyncio.run(exercise())


def test_specialist_worker_disabled_mode_marks_bridge_unauthenticated() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        service = ToolService(
            MemoryToolStore(),
            ToolRegistry(
                [
                    _registered_role_tool(
                        "web.search",
                        Effect.WEB_SEARCH,
                        roles=frozenset({"research"}),
                    )
                ]
            ),
        )
        executor = _ToolCapturingExecutor()
        worker = SpecialistWorker(
            scheduler,
            uuid4(),
            cast(Any, executor),
            worker_id="specialist-disabled",
            runs=_Runs(),
            tool_service=service,
            principal_mode="disabled",
            tool_classes={"web.search": "research_read"},
        )
        _research_job(scheduler, "wired-disabled")

        assert await worker.tick() is True
        bridge = executor.tools[0]
        assert isinstance(bridge, RoleToolBridge)
        assert bridge.principal.mode == "disabled"
        assert bridge.principal.authenticated is False

    asyncio.run(exercise())


def test_specialist_worker_rejects_unbound_persona_from_job_payload() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        owner = uuid4()
        character = uuid4()
        persona = uuid4()
        job = scheduler.enqueue(
            NewJob(
                kind="research",
                idempotency_key="persona-binding",
                priority=Priority.P2,
                payload={
                    "query": "synthetic",
                    "area": "weather",
                    "freshness": "today",
                    "origin_character_id": str(character),
                    "persona_id": str(persona),
                },
            )
        ).job
        executor = _FakeExecutor(
            lambda request: _result(request, RoleExecutionStatus.SUCCEEDED)
        )

        class _MismatchedBinding:
            async def persona_for_character(
                self, owner_id: UUID, character_id: UUID
            ) -> UUID | None:
                del owner_id, character_id
                return uuid4()

        worker = SpecialistWorker(
            scheduler,
            owner,
            executor,
            worker_id="specialist-persona",
            runs=_Runs(),
            persona_binding=_MismatchedBinding(),
        )

        assert await worker.tick() is True
        assert scheduler.get(job.id).state is JobState.SUCCEEDED
        assert executor.calls[0].intake.persona_id is None

    asyncio.run(exercise())


class _ToolCallingRouter(_FakeRouter):
    def __init__(self, alias: str) -> None:
        super().__init__()
        self.alias = alias
        self.steps = 0

    async def stream(self, request: LLMRequest) -> AsyncGenerator[LLMEvent]:
        self.requests.append(request)
        self.steps += 1
        if self.steps == 1:
            call = LLMToolCall(
                id="call-1",
                name=self.alias,
                arguments='{"payload":{}}',
            )
            yield LLMToolCallDelta(
                request.request_id,
                index=0,
                id=call.id,
                name=call.name,
                arguments=call.arguments,
            )
            yield LLMCompleted(
                request.request_id,
                finish_reason="tool_calls",
                tool_calls=(call,),
            )
            return
        yield LLMTextDelta(request.request_id, "chat ok")
        yield LLMCompleted(
            request.request_id,
            usage=LLMUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
        )


def _server_mcp_manager(owner: UUID) -> tuple[MCPManager, MockMCPTransport]:
    transport = MockMCPTransport(
        tools=[
            {"name": "status", "description": "Read status"},
            {"name": "cal_read", "description": "Read calendar"},
            {"name": "cal_write", "description": "Write calendar"},
            {"name": "web_search", "description": "Search web"},
        ],
        results={
            "status": {
                "state": "ok",
                "next_page_token": "page-2",
                "max_tokens": 12,
                "token": "tool-token-secret",
                "access_token": "tool-access-secret",
            },
            "cal_read": {
                "resource": "cal-1",
                "item": {"id": "item-1", "title": "Meeting"},
                "token": "cal-secret",
            },
            "cal_write": {"resource": "cal-1", "id": "item-1", "deleted": False},
            "web_search": {"content": "web"},
        },
    )
    manager = MCPManager(
        InMemoryIntegrationStore(),
        transport_factory=lambda _, _secret: transport,
    )
    return manager, transport


async def _register_monitoring(manager: MCPManager, owner: UUID) -> None:
    await manager.register(
        owner,
        IntegrationCreate(
            label="monitoring",
            kind=IntegrationKind.MCP_HTTP,
            endpoint="https://mcp.example.test/mcp",
            config_schema={
                "tool_effects": {
                    "status": "server_read",
                    "cal_read": "calendar_read",
                    "cal_write": "calendar_write",
                    "web_search": "web_search",
                }
            },
        ),
        source=IntegrationSource.BUNDLED,
    )


def test_production_wiring_applies_chat_result_allowlist_and_specialist_tools() -> None:
    async def exercise() -> None:
        from pda_api.server import server_result_allowlist, server_tool_class

        owner = uuid4()
        manager, _ = _server_mcp_manager(owner)
        await _register_monitoring(manager, owner)
        service = ToolService(MemoryToolStore(), ToolRegistry([]))
        chat_store = _ChatStore([_chat_claim()])
        alias = role_tool_alias("monitoring.status")
        router = _ToolCallingRouter(alias)

        async def build_bundle(
            _provider_store: ProviderRepository,
            _owner_id: UUID,
            **_kwargs: object,
        ) -> LLMBundle:
            return LLMBundle(
                router=cast(PolicyLLMRouter, router),
                slot_stores=(),
                model="mock-model",
                signature="sig-server-policy",
            )

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            bundle_builder=build_bundle,
            tool_service=service,
            mcp_manager=manager,
            tool_classes=server_tool_class,
            result_allowlists=server_result_allowlist,
        )

        assert await worker.tick_owner(owner) is True
        assert len(router.requests) == 2
        tool_messages = [
            message for message in router.requests[1].messages if message.role == "tool"
        ]
        assert len(tool_messages) == 1
        text = tool_messages[0].text
        assert '"state":"ok"' in text
        assert '"next_page_token":"page-2"' in text
        assert '"max_tokens":12' in text
        assert "tool-token-secret" not in text
        assert "tool-access-secret" not in text
        assert '"token"' not in text
        assert '"access_token"' not in text
        await worker.aclose()

    asyncio.run(exercise())


def test_production_wiring_exposes_allowed_specialist_tools_and_denies_others() -> None:
    async def exercise() -> None:
        from pda_api.server import server_result_allowlist, server_tool_class

        owner = uuid4()
        manager, _ = _server_mcp_manager(owner)
        await _register_monitoring(manager, owner)
        service = ToolService(MemoryToolStore(), ToolRegistry([]))
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        job = scheduler.enqueue(
            NewJob(
                kind="secretary",
                idempotency_key="production-specialist",
                priority=Priority.P2,
                payload={
                    "request": "synthetic",
                    "timezone": "UTC",
                    "resources": ["calendar"],
                },
                budget=JobBudget(max_tokens=100000),
            )
        ).job
        executor = _ToolCapturingExecutor()
        chat_store = _ChatStore([])
        router = _FakeRouter()

        async def build_bundle(
            _provider_store: ProviderRepository,
            _owner_id: UUID,
            **_kwargs: object,
        ) -> LLMBundle:
            return LLMBundle(
                router=cast(PolicyLLMRouter, router),
                slot_stores=(),
                model="mock-model",
                signature="sig-server-policy-specialist",
            )

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            scheduler=scheduler,
            bundle_builder=build_bundle,
            specialist_factory=lambda _bundle: cast(Any, executor),
            tool_service=service,
            mcp_manager=manager,
            tool_classes=server_tool_class,
            result_allowlists=server_result_allowlist,
        )

        assert await worker.tick_owner(owner) is True
        assert scheduler.get(job.id).state is JobState.SUCCEEDED
        assert len(executor.tools) == 1
        bridge = executor.tools[0]
        assert isinstance(bridge, RoleToolBridge)
        names = {definition.name for definition in bridge.definitions}
        assert role_tool_alias("monitoring.cal_read") in names
        assert role_tool_alias("monitoring.cal_write") in names
        assert role_tool_alias("monitoring.status") not in names
        assert role_tool_alias("monitoring.web_search") not in names
        assert (
            bridge.denied[role_tool_alias("monitoring.status")].code
            == "tool_scope_denied"
        )
        assert (
            bridge.denied[role_tool_alias("monitoring.web_search")].code
            == "tool_scope_denied"
        )
        content = await bridge.execute(
            LLMToolCall(
                id="call-1",
                name=role_tool_alias("monitoring.cal_read"),
                arguments='{"payload":{}}',
            ),
            request_id=uuid4(),
            step_index=0,
        )
        assert '"status":"succeeded"' in content
        assert '"resource":"cal-1"' in content
        assert "cal-secret" not in content
        await worker.aclose()

    asyncio.run(exercise())


def test_specialist_roles_never_expose_user_mcp_integrations() -> None:
    async def exercise() -> None:
        from pda_api.server import server_result_allowlist, server_tool_class

        owner = uuid4()
        manager, _ = _server_mcp_manager(owner)
        await _register_monitoring(manager, owner)
        await manager.register(
            owner,
            IntegrationCreate(
                label="personal",
                kind=IntegrationKind.MCP_HTTP,
                endpoint="https://mcp.example.test/mcp",
                config_schema={
                    "tool_effects": {
                        "status": "server_read",
                        "cal_read": "calendar_read",
                        "cal_write": "calendar_write",
                    }
                },
            ),
        )
        service = ToolService(MemoryToolStore(), ToolRegistry([]))
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        job = scheduler.enqueue(
            NewJob(
                kind="secretary",
                idempotency_key="production-specialist-user-mcp",
                priority=Priority.P2,
                payload={
                    "request": "synthetic",
                    "timezone": "UTC",
                    "resources": ["calendar"],
                },
                budget=JobBudget(max_tokens=100000),
            )
        ).job
        executor = _ToolCapturingExecutor()
        chat_store = _ChatStore([])
        router = _FakeRouter()

        async def build_bundle(
            _provider_store: ProviderRepository,
            _owner_id: UUID,
            **_kwargs: object,
        ) -> LLMBundle:
            return LLMBundle(
                router=cast(PolicyLLMRouter, router),
                slot_stores=(),
                model="mock-model",
                signature="sig-user-mcp-specialist",
            )

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            scheduler=scheduler,
            bundle_builder=build_bundle,
            specialist_factory=lambda _bundle: cast(Any, executor),
            tool_service=service,
            mcp_manager=manager,
            tool_classes=server_tool_class,
            result_allowlists=server_result_allowlist,
        )

        owner_service = await worker._owner_tool_service(owner)
        assert owner_service is not None
        user_tool = owner_service.registry.tools["personal.cal_read"]
        assert user_tool.definition.effect is Effect.USER_MCP
        assert server_tool_class(user_tool.definition) == "mcp_tool"
        manifests = AgentManifestRegistry.load_default()
        assert "mcp_tool" not in manifests.get(AgentRole.SECRETARY).allowed_tool_classes

        assert await worker.tick_owner(owner) is True
        assert scheduler.get(job.id).state is JobState.SUCCEEDED
        assert len(executor.tools) == 1
        bridge = executor.tools[0]
        assert isinstance(bridge, RoleToolBridge)
        names = {definition.name for definition in bridge.definitions}
        assert role_tool_alias("monitoring.cal_read") in names
        assert role_tool_alias("monitoring.cal_write") in names
        assert role_tool_alias("personal.cal_read") not in names
        assert role_tool_alias("personal.status") not in names
        assert (
            bridge.denied[role_tool_alias("personal.cal_read")].code
            == "tool_scope_denied"
        )
        assert (
            bridge.denied[role_tool_alias("personal.status")].code
            == "tool_scope_denied"
        )
        await worker.aclose()

    asyncio.run(exercise())


def test_owner_tool_service_widens_owner_role_only_for_owner_mcp_tools() -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, _ = _server_mcp_manager(owner)
        await _register_monitoring(manager, owner)
        service = ToolService(
            MemoryToolStore(),
            ToolRegistry(
                [
                    _registered_role_tool(
                        "base.owner",
                        Effect.SERVER_READ,
                        roles=frozenset({"owner"}),
                    ),
                    _registered_role_tool(
                        "web.search",
                        Effect.WEB_SEARCH,
                        roles=frozenset({"research"}),
                    ),
                ]
            ),
        )
        worker = DynamicAgentWorker(
            cast(PostgresChat, _ChatStore([])),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            tool_service=service,
            mcp_manager=manager,
        )

        owner_service = await worker._owner_tool_service(owner)

        assert owner_service is not None
        base_owner = owner_service.registry.tools["base.owner"]
        assert base_owner.definition.roles == frozenset({"owner"})
        mcp_tool = owner_service.registry.tools["monitoring.cal_read"]
        expected = frozenset({"owner"} | {role.value for role in SPECIALIST_ROLES})
        assert mcp_tool.definition.roles == expected

    asyncio.run(exercise())


def test_dynamic_agent_worker_wires_tools_to_specialist_worker() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        owner = uuid4()
        service = ToolService(
            MemoryToolStore(),
            ToolRegistry(
                [
                    _registered_role_tool(
                        "web.search",
                        Effect.WEB_SEARCH,
                        roles=frozenset({"research"}),
                    )
                ]
            ),
        )
        executor = _ToolCapturingExecutor()
        chat_store = _ChatStore([])
        router = _FakeRouter()

        async def build_bundle(
            _provider_store: ProviderRepository,
            _owner_id: UUID,
            **_kwargs: object,
        ) -> LLMBundle:
            return LLMBundle(
                router=cast(PolicyLLMRouter, router),
                slot_stores=(),
                model="mock-model",
                signature="sig-tools",
            )

        worker = DynamicAgentWorker(
            cast(PostgresChat, chat_store),
            cast(ProviderRepository, object()),
            slot_root=Path("unused"),
            scheduler=scheduler,
            bundle_builder=build_bundle,
            specialist_factory=lambda _bundle: cast(Any, executor),
            tool_service=service,
            tool_classes={"web.search": "research_read"},
            result_allowlists={"web.search": {"content"}},
        )
        _research_job(
            scheduler,
            "dynamic-wired",
            budget=JobBudget(max_tokens=100000),
        )

        assert await worker.tick_owner(owner) is True
        assert len(executor.tools) == 1
        bridge = executor.tools[0]
        assert isinstance(bridge, RoleToolBridge)
        assert role_tool_alias("web.search") in {
            definition.name for definition in bridge.definitions
        }
        assert bridge.entries[role_tool_alias("web.search")].result_allowlist == (
            frozenset({"content"})
        )
        await worker.aclose()

    asyncio.run(exercise())
