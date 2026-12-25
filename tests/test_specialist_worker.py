"""Specialist worker, agent-run recording, and dynamic agent routing tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

from pda_agent_runtime.provider_router import PolicyLLMRouter
from pda_agent_runtime.specialist.executor import (
    RoleExecutionResult,
    RoleExecutionStatus,
    SpecialistRequest,
)
from pda_agents import AgentManifestRegistry, AgentRole
from pda_persistence.chat import EventType, Turn
from pda_persistence.postgres import Claim, PostgresChat
from pda_persistence.providers import ProviderRepository
from pda_providers.llm import (
    CancelResult,
    LLMCompleted,
    LLMEvent,
    LLMRequest,
    LLMTextDelta,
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
from pda_worker.runtime import DynamicAgentWorker, LLMBundle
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

    async def execute(self, request: SpecialistRequest) -> RoleExecutionResult:
        self.calls.append(request)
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


def test_specialist_worker_pauses_on_budget_and_resumes_with_new_budget() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        job_id = _research_job(
            scheduler, "budget", budget=JobBudget(max_tokens=10)
        )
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
                scheduler.repository.put(
                    replace(stored, lease_owner="someone-else")
                )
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

    @asynccontextmanager
    async def worker_lock(self) -> AsyncGenerator[bool]:
        yield True

    async def record_worker_heartbeat(self, _worker_id: UUID, _status: str) -> None:
        pass

    async def claim(self, _owner_id: UUID, _worker_id: UUID) -> Claim | None:
        if not self._claims:
            return None
        return self._claims.pop(0)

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
            scheduler, "p2-only", priority=Priority.P2, budget=JobBudget(max_tokens=100000)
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


def test_dynamic_agent_worker_shares_one_bundle_for_chat_and_specialist() -> None:
    async def exercise() -> None:
        clock = _FakeClock()
        scheduler = _scheduler(clock)
        _research_job(
            scheduler, "shared", priority=Priority.P0, budget=JobBudget(max_tokens=100000)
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
