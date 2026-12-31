"""Proactive worker runtime: rule scheduling, specialist fallback and delivery."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4

from pda_agent_runtime.specialist.executor import (
    RoleExecutionResult,
    RoleExecutionStatus,
    SpecialistRequest,
)
from pda_agent_runtime.specialist.types import IntakeMetadata
from pda_agents import AgentManifestRegistry, AgentRole, ProactiveOutput
from pda_notifications.policy import (
    NotificationPolicy,
    QuietHours,
    RoutingDecision,
    TimezoneSource,
)
from pda_notifications.proactive import (
    BriefingPolicy,
    BriefingSource,
    ProactiveCategoryPolicy,
    ProactiveChannel,
    ProactivePolicy,
    ProactiveProposalPayload,
    ProactiveReasonCode,
    ProactiveSettingCategory,
)
from pda_notifications.proactive_store import (
    InMemoryNotificationPolicyReader,
    InMemoryProactiveDeliveryStore,
    InMemoryProactivePolicyStore,
    InMemoryRecentActivityReader,
)
from pda_notifications.push import PushDispatcher, PushOutcome
from pda_notifications.service import NotificationService
from pda_notifications.store import InMemoryNotificationStore
from pda_scheduler import (
    PROACTIVE_DELIVERY_KIND,
    PROACTIVE_JOB_KIND,
    AgentRunStart,
    AgentRunStatus,
    InMemoryJobRepository,
    JobState,
    JobUsage,
    NewJob,
    Priority,
    PriorityJobScheduler,
    SchedulerPolicy,
)
from pda_worker.proactive import (
    BriefingItem,
    BriefingSourceCollector,
    DeterministicFallbackComposer,
    ProactiveJobPayload,
    ProactiveRuntime,
    ProactiveSpecialistExecutor,
    cancel_pending_proactive_jobs,
)
from pda_worker.specialist import SpecialistWorker

NOW = datetime(2026, 12, 26, 2, 0, tzinfo=UTC)  # 11:00 KST
SEOUL = "Asia/Seoul"


class FakeClock:
    def __init__(self, start: datetime = NOW) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


class RecordingDispatcher(PushDispatcher):
    def __init__(self, service: NotificationService) -> None:
        super().__init__(service, vapid=None, subject="mailto:owner@example.test")
        self.calls: list[tuple[UUID, UUID, RoutingDecision | None]] = []

    async def deliver(
        self,
        owner_id: UUID,
        notification_id: UUID,
        *,
        routing: RoutingDecision | None = None,
    ) -> PushOutcome:
        self.calls.append((owner_id, notification_id, routing))
        return PushOutcome(sent=1)


def make_policy(
    *,
    enabled: bool = True,
    briefing: bool = True,
    briefing_channel: ProactiveChannel = "push",
    category_channel: ProactiveChannel = "inbox",
    opt_out: bool = False,
    consent: bool = True,
) -> ProactivePolicy:
    categories: dict[ProactiveSettingCategory, ProactiveCategoryPolicy] = {
        "schedule": ProactiveCategoryPolicy(
            enabled=True, consent=consent, channel="inbox", opt_out=opt_out
        ),
        "interest": ProactiveCategoryPolicy(
            enabled=True, consent=consent, channel="inbox", opt_out=opt_out
        ),
        "greeting": ProactiveCategoryPolicy(
            enabled=True,
            consent=consent,
            channel=category_channel,
            opt_out=opt_out,
        ),
        "suggestion": ProactiveCategoryPolicy(
            enabled=True, consent=consent, channel="inbox", opt_out=opt_out
        ),
    }
    return ProactivePolicy(
        enabled=enabled,
        briefings=BriefingPolicy(
            morning_enabled=briefing,
            evening_enabled=briefing,
            consent=consent,
            channel=briefing_channel,
            opt_out=opt_out,
        ),
        categories=categories,
    )


type BriefingProvider = Callable[
    [UUID, ProactiveJobPayload], Awaitable[Sequence[BriefingItem]]
]


class Harness:
    def __init__(
        self,
        *,
        start: datetime = NOW,
        timezone: TimezoneSource = SEOUL,
        providers: Mapping[BriefingSource, BriefingProvider] | None = None,
    ) -> None:
        self.clock = FakeClock(start)
        self.owner = uuid4()
        self.notifications = NotificationService(
            InMemoryNotificationStore(), now=self.clock
        )
        self.policies = InMemoryProactivePolicyStore()
        self.notification_policies = InMemoryNotificationPolicyReader()
        self.activity = InMemoryRecentActivityReader()
        self.deliveries = InMemoryProactiveDeliveryStore()
        self.dispatcher = RecordingDispatcher(self.notifications)
        self.collector = BriefingSourceCollector(providers)
        self.runtime = ProactiveRuntime(
            policies=self.policies,
            notification_policies=self.notification_policies,
            recent_activity=self.activity,
            deliveries=self.deliveries,
            notifications=self.notifications,
            dispatcher=self.dispatcher,
            timezone=timezone,
            worker_id="proactive-worker-1",
            now=self.clock,
            collector=self.collector,
        )

    async def save_policy(self, policy: ProactivePolicy) -> None:
        _current, version = await self.policies.get(self.owner)
        await self.policies.set(
            self.owner, policy, expected_version=version, now=self.clock.now
        )


def make_scheduler(clock: FakeClock) -> PriorityJobScheduler:
    return PriorityJobScheduler(
        repository=InMemoryJobRepository(),
        policy=SchedulerPolicy(),
        clock=clock,
        rng=lambda: 0.0,
    )


def _intake(owner_id: UUID) -> IntakeMetadata:
    return IntakeMetadata(
        owner_id=owner_id,
        job_id=uuid4(),
        trace_id=uuid4(),
        role=AgentRole.PROACTIVE,
        source="scheduler",
    )


class _FakeLLM:
    def __init__(
        self,
        outcome: Callable[[SpecialistRequest], RoleExecutionResult],
    ) -> None:
        self.registry = AgentManifestRegistry.load_default()
        self.calls: list[SpecialistRequest] = []
        self._outcome = outcome

    async def execute(
        self,
        request: SpecialistRequest,
        *,
        should_yield: Any = None,
        on_provider_request: Any = None,
    ) -> RoleExecutionResult:
        del should_yield, on_provider_request
        self.calls.append(request)
        return self._outcome(request)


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


def _job_payload(
    *,
    rule_id: str,
    trigger: str,
    category: str,
    due_at: datetime,
    title: str | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "trigger": trigger,
        "category": category,
        "due_at": due_at.isoformat(),
        "timezone": None,
        "title": title,
        "message": message,
    }


def test_rule_scheduler_enqueues_morning_and_evening_briefings() -> None:
    async def run() -> None:
        harness = Harness(start=datetime(2026, 12, 25, 22, 0, tzinfo=UTC))
        await harness.save_policy(make_policy())
        scheduler = make_scheduler(harness.clock)
        harness.runtime.set_scheduler(scheduler)

        results = await harness.runtime.schedule_rules(harness.owner)

        assert len(results) == 2
        jobs = {job.payload["trigger"]: job for job in scheduler.repository.list_jobs()}
        assert set(jobs) == {"morning_briefing", "evening_briefing"}
        morning = jobs["morning_briefing"]
        evening = jobs["evening_briefing"]
        assert morning.kind == PROACTIVE_JOB_KIND
        assert morning.priority_base is Priority.P3
        assert morning.due_at == datetime(2026, 12, 25, 23, 0, tzinfo=UTC)
        assert morning.payload["category"] == "briefing"
        assert evening.due_at == datetime(2026, 12, 26, 11, 0, tzinfo=UTC)

        # Re-running is idempotent for the same occurrence.
        again = await harness.runtime.schedule_rules(harness.owner)
        assert len(again) == 2
        assert all(not result.created for result in again)

        # Opt-out returns no specs even when briefings are enabled.
        opted_out = Harness(start=datetime(2026, 12, 25, 22, 0, tzinfo=UTC))
        await opted_out.save_policy(make_policy(opt_out=True))
        opted_scheduler = make_scheduler(opted_out.clock)
        opted_out.runtime.set_scheduler(opted_scheduler)
        assert await opted_out.runtime.schedule_rules(opted_out.owner) == []
        assert opted_scheduler.repository.list_jobs() == []

    asyncio.run(run())


def test_proactive_specialist_uses_llm_output_when_successful() -> None:
    async def run() -> None:
        harness = Harness()
        await harness.save_policy(make_policy(category_channel="inbox"))
        payload = ProactiveJobPayload(
            rule_id="greeting-rule",
            trigger="greeting",
            category="greeting",
            due_at=harness.clock.now,
        )
        output = ProactiveOutput(
            decision="send",
            reason_code="due",
            proposed_content="좋은 아침입니다.",
            severity="LOW",
            channel="inbox",
        )

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            return RoleExecutionResult(
                status=RoleExecutionStatus.SUCCEEDED,
                role=request.intake.role,
                output=output,
                sanitized_result=output.model_dump(mode="json"),
                attempts=1,
                steps=1,
                usage=JobUsage(calls=1),
                checkpoint_ref=request.checkpoint_ref,
                llm_called=True,
                llm_failed=False,
            )

        llm = _FakeLLM(outcome)
        executor = ProactiveSpecialistExecutor(llm, harness.runtime)
        request = SpecialistRequest(
            intake=_intake(harness.owner),
            payload=payload.model_dump(mode="json"),
            checkpoint_ref="cp-proactive",
        )

        result = await executor.execute(request)

        assert result.status is RoleExecutionStatus.SUCCEEDED
        assert result.llm_called is True
        assert result.llm_failed is False
        assert isinstance(result.output, ProactiveOutput)
        assert result.output.proposed_content == "좋은 아침입니다."
        assert result.sanitized_result is not None
        assert result.sanitized_result["proposed_content"] == "좋은 아침입니다."
        assert len(llm.calls) == 1
        assert llm.calls[0].payload["trigger"] == "greeting"
        assert llm.calls[0].payload["quiet_hours"] is False

        claim = await harness.deliveries.claim_due(
            harness.owner, "probe", now=harness.clock.now
        )
        assert claim is not None
        assert claim.proposal.content == "좋은 아침입니다."
        assert claim.proposal.dedup_key == (
            f"proactive:{payload.rule_id}:{payload.due_at.astimezone(UTC).isoformat()}"
        )

    asyncio.run(run())


def test_proactive_specialist_falls_back_on_provider_error_and_records_llm_failed() -> (
    None
):
    async def run() -> None:
        async def calendar(
            _owner_id: UUID, _payload: ProactiveJobPayload
        ) -> Sequence[BriefingItem]:
            return [BriefingItem(kind="calendar", title="회의", detail="10:00")]

        async def weather(
            _owner_id: UUID, _payload: ProactiveJobPayload
        ) -> Sequence[BriefingItem]:
            raise RuntimeError("weather source unavailable")

        harness = Harness(providers={"calendar": calendar, "weather": weather})
        await harness.save_policy(make_policy())
        scheduler = make_scheduler(harness.clock)
        job = scheduler.enqueue(
            NewJob(
                kind=PROACTIVE_JOB_KIND,
                idempotency_key="proactive-fallback",
                priority=Priority.P3,
                due_at=harness.clock.now,
                payload=_job_payload(
                    rule_id="morning-briefing",
                    trigger="morning_briefing",
                    category="briefing",
                    due_at=harness.clock.now,
                ),
            )
        ).job

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            return RoleExecutionResult(
                status=RoleExecutionStatus.FAILED,
                role=request.intake.role,
                error_code="provider_error",
                attempts=1,
                steps=1,
                usage=JobUsage(calls=1),
                checkpoint_ref=request.checkpoint_ref,
                llm_called=True,
                llm_failed=True,
            )

        llm = _FakeLLM(outcome)
        runs = _Runs()
        worker = SpecialistWorker(
            scheduler,
            harness.owner,
            ProactiveSpecialistExecutor(llm, harness.runtime),
            worker_id="specialist-proactive",
            runs=runs,
            clock=harness.clock,
        )

        assert await worker.tick() is True
        assert scheduler.get(job.id).state is JobState.SUCCEEDED
        assert len(llm.calls) == 1
        assert runs.finished == [
            ("run-1", AgentRunStatus.FAILED, None, "provider_error")
        ]

        assert await harness.runtime.tick_deliveries(harness.owner) is True
        notifications = await harness.notifications.list_notifications(harness.owner)
        assert len(notifications) == 1
        assert notifications[0].severity == "NORMAL"
        assert "회의" in notifications[0].summary
        assert len(harness.dispatcher.calls) == 1

    asyncio.run(run())


def test_proactive_specialist_skips_without_llm_when_policy_disabled() -> None:
    async def run() -> None:
        harness = Harness()
        await harness.save_policy(make_policy(enabled=False))
        payload = ProactiveJobPayload(
            rule_id="greeting-rule",
            trigger="greeting",
            category="greeting",
            due_at=harness.clock.now,
        )
        called: list[SpecialistRequest] = []

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            called.append(request)
            raise AssertionError("LLM must not be called when policy is disabled")

        executor = ProactiveSpecialistExecutor(_FakeLLM(outcome), harness.runtime)
        request = SpecialistRequest(
            intake=_intake(harness.owner),
            payload=payload.model_dump(mode="json"),
        )

        result = await executor.execute(request)

        assert result.status is RoleExecutionStatus.SUCCEEDED
        assert result.llm_called is False
        assert result.llm_failed is False
        assert result.sanitized_result is not None
        assert result.sanitized_result["decision"] == "skip"
        assert result.sanitized_result["reason_code"] == "user_stopped"
        assert called == []
        assert (
            await harness.deliveries.claim_due(
                harness.owner, "probe", now=harness.clock.now
            )
            is None
        )

    asyncio.run(run())


def test_quiet_hours_precheck_defers_without_llm() -> None:
    async def run() -> None:
        harness = Harness(start=datetime(2026, 12, 26, 14, 30, tzinfo=UTC))
        await harness.save_policy(make_policy(category_channel="push"))
        harness.notification_policies.set(
            harness.owner,
            NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
        )
        scheduler = make_scheduler(harness.clock)
        harness.runtime.set_scheduler(scheduler)
        payload = ProactiveJobPayload(
            rule_id="greeting-rule",
            trigger="greeting",
            category="greeting",
            due_at=harness.clock.now,
        )
        called: list[SpecialistRequest] = []

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            called.append(request)
            raise AssertionError("LLM must not be called during quiet hours")

        executor = ProactiveSpecialistExecutor(_FakeLLM(outcome), harness.runtime)
        request = SpecialistRequest(
            intake=_intake(harness.owner),
            payload=payload.model_dump(mode="json"),
        )

        result = await executor.execute(request)

        assert result.status is RoleExecutionStatus.SUCCEEDED
        assert result.llm_called is False
        assert result.llm_failed is False
        assert result.sanitized_result is not None
        assert result.sanitized_result["decision"] == "defer"
        assert result.sanitized_result["reason_code"] == "quiet_hours"
        assert called == []
        assert (
            await harness.deliveries.claim_due(
                harness.owner, "probe", now=harness.clock.now
            )
            is None
        )

        review_jobs = scheduler.repository.list_jobs(kinds={PROACTIVE_JOB_KIND})
        assert len(review_jobs) == 1
        review = review_jobs[0]
        assert review.due_at == datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
        assert review.payload["rule_id"] == "greeting-rule"
        assert review.payload["trigger"] == "greeting"
        assert review.payload["due_at"] in {
            "2026-12-26T22:00:00Z",
            "2026-12-26T22:00:00+00:00",
        }

    asyncio.run(run())


def test_runtime_quiet_hours_and_scheduler_follow_live_timezone_provider() -> None:
    async def run() -> None:
        start = datetime(2026, 12, 26, 14, 30, tzinfo=UTC)  # 23:30 KST / 09:30 EST
        zone = ["Asia/Seoul"]

        def provider() -> str:
            return zone[0]

        harness = Harness(start=start, timezone=provider)
        await harness.save_policy(make_policy(category_channel="push"))
        harness.notification_policies.set(
            harness.owner,
            NotificationPolicy(
                quiet_hours=QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
            ),
        )
        scheduler = make_scheduler(harness.clock)
        harness.runtime.set_scheduler(scheduler)
        payload = ProactiveJobPayload(
            rule_id="greeting-rule",
            trigger="greeting",
            category="greeting",
            due_at=harness.clock.now - timedelta(minutes=1),
        )

        deferred = await harness.runtime.precheck(
            harness.owner, payload, now=harness.clock.now
        )
        assert deferred is not None
        assert deferred.decision == "defer"
        assert deferred.reason_code == ProactiveReasonCode.QUIET_HOURS
        assert deferred.next_review_at == datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
        before_input = await harness.runtime.prepare_input(
            harness.owner, payload, now=harness.clock.now
        )
        assert before_input.quiet_hours is True

        seoul_jobs = await harness.runtime.schedule_rules(
            harness.owner, now=harness.clock.now
        )
        assert [result.job.due_at for result in seoul_jobs] == [
            datetime(2026, 12, 26, 23, 0, tzinfo=UTC),
            datetime(2026, 12, 27, 11, 0, tzinfo=UTC),
        ]

        zone[0] = "America/New_York"

        assert (
            await harness.runtime.precheck(
                harness.owner, payload, now=harness.clock.now
            )
            is None
        )
        after_input = await harness.runtime.prepare_input(
            harness.owner, payload, now=harness.clock.now
        )
        assert after_input.quiet_hours is False
        ny_jobs = await harness.runtime.schedule_rules(
            harness.owner, now=harness.clock.now
        )
        assert [result.job.due_at for result in ny_jobs] == [
            datetime(2026, 12, 27, 13, 0, tzinfo=UTC),
            datetime(2026, 12, 27, 1, 0, tzinfo=UTC),
        ]

    asyncio.run(run())


def test_cancel_pending_proactive_jobs_cancels_scheduler_and_delivery() -> None:
    async def run() -> None:
        harness = Harness()
        await harness.save_policy(make_policy())
        scheduler = make_scheduler(harness.clock)
        proactive_job = scheduler.enqueue(
            NewJob(
                kind=PROACTIVE_JOB_KIND,
                idempotency_key="cancel-proactive",
                priority=Priority.P3,
                due_at=harness.clock.now,
                payload=_job_payload(
                    rule_id="greeting-rule",
                    trigger="greeting",
                    category="greeting",
                    due_at=harness.clock.now,
                ),
            )
        ).job
        delivery_job = scheduler.enqueue(
            NewJob(
                kind=PROACTIVE_DELIVERY_KIND,
                idempotency_key="cancel-delivery",
                priority=Priority.P3,
            )
        ).job
        research_job = scheduler.enqueue(
            NewJob(
                kind="research",
                idempotency_key="cancel-research",
                priority=Priority.P2,
            )
        ).job

        proposal = ProactiveProposalPayload(
            rule_id="greeting-rule",
            trigger="greeting",
            category="greeting",
            due_at=harness.clock.now,
            decision="send",
            reason_code="due",
            severity="LOW",
            channel="inbox",
            content="안녕하세요.",
            dedup_key="greeting:cancel",
            created_at=harness.clock.now,
        )
        await harness.runtime.enqueue_delivery(
            harness.owner, proposal, due_at=harness.clock.now
        )

        cancelled = await cancel_pending_proactive_jobs(
            scheduler,
            harness.owner,
            delivery_store=harness.deliveries,
            now=harness.clock.now,
        )

        assert cancelled == 3
        for job_id in (proactive_job.id, delivery_job.id):
            stored = scheduler.get(job_id)
            assert stored.state is JobState.CANCELLED
            assert stored.cancel_reason == "user_stop"
        assert scheduler.get(research_job.id).state is JobState.QUEUED
        assert (
            await harness.deliveries.claim_due(
                harness.owner, "probe", now=harness.clock.now
            )
            is None
        )
        assert (
            await harness.deliveries.cancel_pending(
                harness.owner, now=harness.clock.now
            )
            == 0
        )

    asyncio.run(run())


def test_runtime_tick_deliveries_delivers_proposal() -> None:
    async def run() -> None:
        harness = Harness()
        await harness.save_policy(make_policy(category_channel="push"))
        proposal = ProactiveProposalPayload(
            rule_id="greeting-rule",
            trigger="greeting",
            category="greeting",
            due_at=harness.clock.now,
            decision="send",
            reason_code="due",
            severity="NORMAL",
            channel="push",
            content="좋은 아침입니다.",
            dedup_key="greeting:today",
            created_at=harness.clock.now,
        )
        delivery_id = await harness.runtime.enqueue_delivery(
            harness.owner, proposal, due_at=harness.clock.now
        )
        assert delivery_id

        assert await harness.runtime.tick_deliveries(harness.owner) is True
        notifications = await harness.notifications.list_notifications(harness.owner)
        assert len(notifications) == 1
        assert notifications[0].summary == "좋은 아침입니다."
        assert notifications[0].dedup_key == "greeting:today"
        assert len(harness.dispatcher.calls) == 1
        assert harness.dispatcher.calls[0][2] is not None
        assert harness.dispatcher.calls[0][2].push_allowed is True

        assert await harness.runtime.tick_deliveries(harness.owner) is False

    asyncio.run(run())


def test_deterministic_fallback_composer_covers_triggers() -> None:
    composer = DeterministicFallbackComposer()
    briefing = ProactiveJobPayload(
        rule_id="morning-briefing",
        trigger="morning_briefing",
        category="briefing",
        due_at=NOW,
    )
    output = composer.compose(
        briefing, [BriefingItem(kind="calendar", title="회의", detail="10:00")]
    )
    assert output.decision == "send"
    assert output.reason_code == "llm_fallback"
    assert output.severity == "NORMAL"
    assert output.channel == "push"
    assert output.proposed_content is not None
    assert "회의" in output.proposed_content

    empty_briefing = composer.compose(briefing, [])
    assert empty_briefing.decision == "send"
    assert empty_briefing.proposed_content

    reminder = ProactiveJobPayload(
        rule_id="schedule-1",
        trigger="schedule_reminder",
        category="schedule",
        due_at=NOW,
        title="치과",
        message="15:00 예약",
    )
    reminder_output = composer.compose(reminder, [])
    assert reminder_output.decision == "send"
    assert reminder_output.proposed_content is not None
    assert "치과" in reminder_output.proposed_content
    assert "15:00 예약" in reminder_output.proposed_content

    no_content = ProactiveJobPayload(
        rule_id="schedule-2",
        trigger="schedule_reminder",
        category="schedule",
        due_at=NOW,
    )
    skip_output = composer.compose(no_content, [])
    assert skip_output.decision == "skip"
    assert skip_output.reason_code == "no_content"

    suggestion = ProactiveJobPayload(
        rule_id="suggestion-1",
        trigger="suggestion",
        category="suggestion",
        due_at=NOW,
        message="산책해 보세요.",
    )
    suggestion_output = composer.compose(suggestion, [])
    assert suggestion_output.decision == "send"
    assert suggestion_output.severity == "LOW"
    assert suggestion_output.channel == "inbox"
    assert suggestion_output.proposed_content == "산책해 보세요."

    greeting = ProactiveJobPayload(
        rule_id="greeting-1",
        trigger="greeting",
        category="greeting",
        due_at=NOW,
    )
    greeting_output = composer.compose(greeting, [])
    assert greeting_output.decision == "send"
    assert greeting_output.severity == "LOW"
    assert greeting_output.channel == "inbox"
    assert greeting_output.proposed_content


def test_briefing_collector_separates_failed_sources_and_skips_when_all_fail() -> None:
    async def run() -> None:
        async def calendar(
            _owner_id: UUID, _payload: ProactiveJobPayload
        ) -> Sequence[BriefingItem]:
            return [BriefingItem(kind="calendar", title="회의", detail="10:00")]

        async def weather(
            _owner_id: UUID, _payload: ProactiveJobPayload
        ) -> Sequence[BriefingItem]:
            raise RuntimeError("weather unavailable")

        collector = BriefingSourceCollector({"calendar": calendar, "weather": weather})
        owner = uuid4()
        payload = ProactiveJobPayload(
            rule_id="morning-briefing",
            trigger="morning_briefing",
            category="briefing",
            due_at=NOW,
        )

        partial = await collector.collect_detailed(
            owner, payload, sources=("calendar", "weather", "mail")
        )
        assert partial.items == (BriefingItem("calendar", "회의", "10:00"),)
        assert partial.failed_sources == ("weather",)
        assert partial.attempted_sources == ("calendar", "weather")
        assert await collector.collect(
            owner, payload, sources=("calendar", "weather")
        ) == [BriefingItem("calendar", "회의", "10:00")]

        failing = BriefingSourceCollector({"weather": weather})
        all_failed = await failing.collect_detailed(
            owner, payload, sources=("calendar", "weather")
        )
        assert all_failed.items == ()
        assert all_failed.failed_sources == ("weather",)
        assert all_failed.attempted_sources == ("weather",)
        composer = DeterministicFallbackComposer()
        output = composer.compose(
            payload, list(all_failed.items), collection=all_failed
        )
        assert output.decision == "skip"
        assert output.reason_code == "no_content"

    asyncio.run(run())


def test_briefing_llm_receives_collected_sources_as_untrusted_context() -> None:
    async def run() -> None:
        provider_calls: list[ProactiveJobPayload] = []

        async def calendar(
            _owner_id: UUID, payload: ProactiveJobPayload
        ) -> Sequence[BriefingItem]:
            provider_calls.append(payload)
            return [BriefingItem(kind="calendar", title="회의", detail="10:00")]

        harness = Harness(providers={"calendar": calendar})
        await harness.save_policy(make_policy())
        payload = ProactiveJobPayload(
            rule_id="morning-briefing",
            trigger="morning_briefing",
            category="briefing",
            due_at=harness.clock.now,
        )
        output = ProactiveOutput(
            decision="send",
            reason_code="due",
            proposed_content="오늘 일정: 회의 10:00",
            severity="NORMAL",
            channel="push",
        )

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            return RoleExecutionResult(
                status=RoleExecutionStatus.SUCCEEDED,
                role=request.intake.role,
                output=output,
                sanitized_result=output.model_dump(mode="json"),
                attempts=1,
                steps=1,
                usage=JobUsage(calls=1),
                checkpoint_ref=request.checkpoint_ref,
                llm_called=True,
                llm_failed=False,
            )

        llm = _FakeLLM(outcome)
        executor = ProactiveSpecialistExecutor(llm, harness.runtime)
        request = SpecialistRequest(
            intake=_intake(harness.owner),
            payload=payload.model_dump(mode="json"),
        )

        result = await executor.execute(request)

        assert result.status is RoleExecutionStatus.SUCCEEDED
        assert len(provider_calls) == 1
        assert len(llm.calls) == 1
        context = llm.calls[0].context
        assert context is not None
        assert context.memory.kind == "briefing_sources"
        assert len(context.memory.items) == 1
        item = context.memory.items[0]
        assert item.untrusted is True
        assert "회의" in item.content
        assert "10:00" in item.content
        rendered = context.render()
        assert "UNTRUSTED DATA" in rendered
        assert "[briefing_sources]" in rendered
        assert "회의" in rendered

    asyncio.run(run())


def test_briefing_fallback_skips_when_all_sources_fail() -> None:
    async def run() -> None:
        async def calendar(
            _owner_id: UUID, _payload: ProactiveJobPayload
        ) -> Sequence[BriefingItem]:
            raise RuntimeError("calendar down")

        async def weather(
            _owner_id: UUID, _payload: ProactiveJobPayload
        ) -> Sequence[BriefingItem]:
            raise RuntimeError("weather down")

        harness = Harness(providers={"calendar": calendar, "weather": weather})
        await harness.save_policy(make_policy())
        payload = ProactiveJobPayload(
            rule_id="morning-briefing",
            trigger="morning_briefing",
            category="briefing",
            due_at=harness.clock.now,
        )

        def outcome(request: SpecialistRequest) -> RoleExecutionResult:
            return RoleExecutionResult(
                status=RoleExecutionStatus.FAILED,
                role=request.intake.role,
                error_code="provider_error",
                attempts=1,
                steps=1,
                usage=JobUsage(calls=1),
                checkpoint_ref=request.checkpoint_ref,
                llm_called=True,
                llm_failed=True,
            )

        llm = _FakeLLM(outcome)
        executor = ProactiveSpecialistExecutor(llm, harness.runtime)
        request = SpecialistRequest(
            intake=_intake(harness.owner),
            payload=payload.model_dump(mode="json"),
        )

        result = await executor.execute(request)

        assert result.status is RoleExecutionStatus.FALLBACK
        assert isinstance(result.output, ProactiveOutput)
        assert result.output.decision == "skip"
        assert result.output.reason_code == "no_content"
        assert (
            await harness.deliveries.claim_due(
                harness.owner, "probe", now=harness.clock.now
            )
            is None
        )

    asyncio.run(run())


def test_schedule_review_clamps_to_24_hours() -> None:
    async def run() -> None:
        harness = Harness()
        await harness.save_policy(make_policy())
        scheduler = make_scheduler(harness.clock)
        harness.runtime.set_scheduler(scheduler)
        payload = ProactiveJobPayload(
            rule_id="greeting-rule",
            trigger="greeting",
            category="greeting",
            due_at=harness.clock.now,
        )

        result = await harness.runtime.schedule_review(
            harness.owner,
            payload,
            next_review_at=harness.clock.now + timedelta(hours=48),
            now=harness.clock.now,
        )

        assert result is not None
        assert result.job.due_at == harness.clock.now + timedelta(hours=24)

    asyncio.run(run())
