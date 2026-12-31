"""Proactive briefing/message runtime, specialist executor and deterministic fallback."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import Any, cast
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError

from pda_agent_runtime.specialist.executor import (
    RoleExecutionResult,
    RoleExecutionStatus,
    SpecialistRequest,
)
from pda_agent_runtime.specialist.tools import RoleToolBridge
from pda_agent_runtime.specialist.types import (
    AssembledContext,
    ContextItem,
    ContextSection,
)
from pda_agents import (
    AgentManifestRegistry,
    AgentRole,
    ProactiveInput,
    ProactiveOutput,
)
from pda_logging.redaction import classify_exception
from pda_notifications.policy import (
    NotificationPolicy,
    TimezoneSource,
    _resolve_tz,
    decide_routing,
    quiet_hours_end,
)
from pda_notifications.proactive import (
    BriefingPolicy,
    BriefingSource,
    ProactiveCategory,
    ProactiveCategoryPolicy,
    ProactivePolicy,
    ProactiveProposalPayload,
    ProactiveReasonCode,
    ProactiveResolution,
    ProactiveResolutionCode,
    ProactiveSeverity,
    ProactiveTrigger,
    RecentActivity,
    evaluate_proactive_trigger,
    precheck_proactive_trigger,
)
from pda_notifications.proactive_store import (
    NotificationPolicyReader,
    ProactiveDeliveryStore,
    ProactivePolicyStore,
    RecentActivityReader,
)
from pda_notifications.push import PushDispatcher
from pda_notifications.service import NotificationService
from pda_notifications.worker import ProactiveNotificationWorker
from pda_scheduler import (
    PROACTIVE_JOB_KIND,
    PROACTIVE_JOB_KINDS,
    EnqueueResult,
    JobConflict,
    JobUnavailable,
    NewJob,
    Priority,
    PriorityJobScheduler,
    ProactiveRuleScheduler,
    ProactiveScheduleSpec,
    RuleTrigger,
)
from pda_worker.specialist import SpecialistExecutor, run_sync

logger = logging.getLogger(__name__)

type BriefingProvider = (
    Callable[[UUID, ProactiveJobPayload], Awaitable[Sequence[BriefingItem]]]
    | Callable[[UUID, ProactiveJobPayload], Sequence[BriefingItem]]
)


class ProactiveJobPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    trigger: ProactiveTrigger
    category: ProactiveCategory
    due_at: AwareDatetime
    timezone: str | None = None
    title: str | None = None
    message: str | None = None
    source_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BriefingItem:
    kind: str
    title: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class BriefingCollectionResult:
    items: tuple[BriefingItem, ...] = ()
    failed_sources: tuple[BriefingSource, ...] = ()
    attempted_sources: tuple[BriefingSource, ...] = ()


class BriefingSourceCollector:
    """Read-only briefing source collection with per-source failure isolation."""

    def __init__(
        self,
        providers: Mapping[BriefingSource, BriefingProvider]
        | Sequence[tuple[BriefingSource, BriefingProvider]]
        | None = None,
    ) -> None:
        if providers is None:
            self._providers: dict[BriefingSource, BriefingProvider] = {}
        elif isinstance(providers, Mapping):
            self._providers = dict(providers)
        else:
            self._providers = dict(providers)

    async def collect_detailed(
        self,
        owner_id: UUID,
        payload: ProactiveJobPayload,
        *,
        sources: Sequence[BriefingSource] | None = None,
    ) -> BriefingCollectionResult:
        selected = tuple(sources) if sources is not None else tuple(self._providers)
        items: list[BriefingItem] = []
        failed_sources: list[BriefingSource] = []
        attempted_sources: list[BriefingSource] = []
        for source in selected:
            provider = self._providers.get(source)
            if provider is None:
                continue
            attempted_sources.append(source)
            try:
                outcome: object = provider(owner_id, payload)
                if inspect.isawaitable(outcome):
                    outcome = await cast(Awaitable[Sequence[BriefingItem]], outcome)
                if outcome is None:
                    continue
                for item in outcome:
                    if not isinstance(item, BriefingItem):
                        raise TypeError(
                            "briefing provider must return BriefingItem values"
                        )
                    items.append(item)
            except Exception as exc:  # noqa: BLE001 - per-source failure isolation.
                failed_sources.append(source)
                exception_class, reason = classify_exception(exc)
                logger.warning(
                    "briefing_source_failed source=%s exception_class=%s reason=%s",
                    source,
                    exception_class,
                    reason,
                )
        return BriefingCollectionResult(
            items=tuple(items),
            failed_sources=tuple(failed_sources),
            attempted_sources=tuple(attempted_sources),
        )

    async def collect(
        self,
        owner_id: UUID,
        payload: ProactiveJobPayload,
        *,
        sources: Sequence[BriefingSource] | None = None,
    ) -> list[BriefingItem]:
        result = await self.collect_detailed(owner_id, payload, sources=sources)
        return list(result.items)


class DeterministicFallbackComposer:
    """Compose a safe proactive proposal when the LLM path is unavailable."""

    def compose(
        self,
        payload: ProactiveJobPayload,
        sources: Sequence[BriefingItem],
        *,
        collection: BriefingCollectionResult | None = None,
    ) -> ProactiveOutput:
        trigger = payload.trigger
        if trigger in ("morning_briefing", "evening_briefing"):
            if (
                collection is not None
                and collection.attempted_sources
                and len(collection.failed_sources) == len(collection.attempted_sources)
            ):
                return self._skip()
            header = "아침 브리핑" if trigger == "morning_briefing" else "저녁 브리핑"
            lines: list[str] = []
            for item in sources:
                title = item.title.strip()
                detail = item.detail.strip()
                if title and detail:
                    lines.append(f"- {title}: {detail}")
                elif title:
                    lines.append(f"- {title}")
                elif detail:
                    lines.append(f"- {detail}")
            content = (
                f"{header}\n" + "\n".join(lines)
                if lines
                else f"{header}: 확인할 새 소식이 없습니다."
            )
            return ProactiveOutput(
                decision="send",
                reason_code="llm_fallback",
                proposed_content=content,
                severity="NORMAL",
                channel="push",
            )
        if trigger == "schedule_reminder":
            parts = [
                part.strip()
                for part in (payload.title, payload.message)
                if part is not None and part.strip()
            ]
            if not parts:
                return self._skip()
            return ProactiveOutput(
                decision="send",
                reason_code="llm_fallback",
                proposed_content=": ".join(parts),
                severity="NORMAL",
                channel="inbox",
            )
        if trigger in ("interest_update", "suggestion"):
            if payload.message is not None and payload.message.strip():
                return ProactiveOutput(
                    decision="send",
                    reason_code="llm_fallback",
                    proposed_content=payload.message,
                    severity="LOW",
                    channel="inbox",
                )
            return self._skip()
        content = (
            payload.message
            if payload.message is not None and payload.message.strip()
            else "안녕하세요."
        )
        return ProactiveOutput(
            decision="send",
            reason_code="llm_fallback",
            proposed_content=content,
            severity="LOW",
            channel="inbox",
        )

    @staticmethod
    def _skip() -> ProactiveOutput:
        return ProactiveOutput(decision="skip", reason_code="no_content")


def _category_settings(
    policy: ProactivePolicy, category: ProactiveCategory
) -> BriefingPolicy | ProactiveCategoryPolicy:
    if category is ProactiveCategory.BRIEFING:
        return policy.briefings
    return policy.categories.get(category, ProactiveCategoryPolicy())


def _dedup_key(payload: ProactiveJobPayload) -> str:
    return f"proactive:{payload.rule_id}:{payload.due_at.astimezone(UTC).isoformat()}"


def _parse_aware(value: str | None) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("next_review_at must include timezone information")
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class _PolicyContext:
    policy: ProactivePolicy
    policy_version: int
    notification_policy: NotificationPolicy
    notification_policy_version: int
    recent_activity: RecentActivity
    daily_count: int
    category_count: int
    last_delivered_at: datetime | None
    duplicate: bool


class ProactiveRuntime:
    """Policy-gated proactive scheduling, precheck, proposal and delivery seam."""

    def __init__(
        self,
        policies: ProactivePolicyStore,
        notification_policies: NotificationPolicyReader,
        recent_activity: RecentActivityReader,
        deliveries: ProactiveDeliveryStore,
        notifications: NotificationService,
        *,
        dispatcher: PushDispatcher | None = None,
        timezone: TimezoneSource = None,
        worker_id: str = "proactive-worker",
        now: Callable[[], datetime] | None = None,
        collector: BriefingSourceCollector | None = None,
        composer: DeterministicFallbackComposer | None = None,
        scheduler: PriorityJobScheduler | None = None,
    ) -> None:
        self._policies = policies
        self._notification_policies = notification_policies
        self._recent_activity = recent_activity
        self._deliveries = deliveries
        self._notifications = notifications
        self._dispatcher = dispatcher
        self._timezone = timezone
        self._clock = now or (lambda: datetime.now(UTC))
        self._collector = collector or BriefingSourceCollector()
        self._composer = composer or DeterministicFallbackComposer()
        self._scheduler: PriorityJobScheduler | None = None
        self._rule_scheduler: ProactiveRuleScheduler | None = None
        self._worker = ProactiveNotificationWorker(
            delivery_store=deliveries,
            policies=policies,
            notification_policies=notification_policies,
            recent_activity=recent_activity,
            notifications=notifications,
            dispatcher=dispatcher,
            timezone=timezone,
            worker_id=worker_id,
            now=self._clock,
        )
        if scheduler is not None:
            self.set_scheduler(scheduler)

    @property
    def composer(self) -> DeterministicFallbackComposer:
        return self._composer

    def _resolve_now(self, now: datetime | None) -> datetime:
        value = now if now is not None else self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ValueError("proactive clock must return a timezone-aware datetime")
        return value.astimezone(UTC)

    def now(self) -> datetime:
        return self._resolve_now(None)

    def _current_tz(self) -> tzinfo:
        return _resolve_tz(self._timezone) or UTC

    def set_scheduler(self, scheduler: PriorityJobScheduler | None) -> None:
        self._scheduler = scheduler
        if scheduler is None:
            self._rule_scheduler = None
            return
        self._rule_scheduler = ProactiveRuleScheduler(
            scheduler, timezone=self._current_tz, clock=scheduler.clock
        )

    def _day_bounds(self, now: datetime) -> tuple[datetime, datetime]:
        tz = self._current_tz()
        local_now = now.astimezone(tz)
        start_local = datetime.combine(local_now.date(), time(0, 0), tzinfo=tz)
        end_local = datetime.combine(
            local_now.date() + timedelta(days=1), time(0, 0), tzinfo=tz
        )
        return start_local.astimezone(UTC), end_local.astimezone(UTC)

    async def _load_context(
        self,
        owner_id: UUID,
        *,
        category: ProactiveCategory,
        dedup_key: str,
        now: datetime,
    ) -> _PolicyContext:
        policy, policy_version = await self._policies.get(owner_id)
        (
            notification_policy,
            notification_policy_version,
        ) = await self._notification_policies.get(owner_id)
        activity = await self._recent_activity.read(
            owner_id,
            since=now - timedelta(minutes=policy.recent_activity_minutes),
        )
        day_start, day_end = self._day_bounds(now)
        daily_count = await self._deliveries.count_delivered(
            owner_id, since=day_start, until=day_end
        )
        category_count = await self._deliveries.count_delivered(
            owner_id,
            since=day_start,
            until=day_end,
            category=category,
        )
        last_delivered_at = await self._deliveries.last_delivered_at(
            owner_id, category=category
        )
        duplicate = await self._deliveries.has_delivered_dedup(owner_id, dedup_key)
        return _PolicyContext(
            policy=policy,
            policy_version=policy_version,
            notification_policy=notification_policy,
            notification_policy_version=notification_policy_version,
            recent_activity=activity,
            daily_count=daily_count,
            category_count=category_count,
            last_delivered_at=last_delivered_at,
            duplicate=duplicate,
        )

    async def schedule_rules(
        self, owner_id: UUID, *, now: datetime | None = None
    ) -> list[EnqueueResult]:
        rule_scheduler = self._rule_scheduler
        if rule_scheduler is None:
            return []
        moment = self._resolve_now(now)
        policy, _version = await self._policies.get(owner_id)
        if (
            not policy.enabled
            or policy.briefings.opt_out
            or not policy.briefings.consent
        ):
            return []
        briefings = policy.briefings
        specs: list[ProactiveScheduleSpec] = []
        if briefings.morning_enabled:
            specs.append(
                ProactiveScheduleSpec(
                    rule_id="morning-briefing",
                    trigger=RuleTrigger.MORNING_BRIEFING,
                    category=ProactiveCategory.BRIEFING.value,
                    time_of_day=briefings.morning_time,
                    grace_minutes=policy.max_lateness_minutes,
                )
            )
        if briefings.evening_enabled:
            specs.append(
                ProactiveScheduleSpec(
                    rule_id="evening-briefing",
                    trigger=RuleTrigger.EVENING_BRIEFING,
                    category=ProactiveCategory.BRIEFING.value,
                    time_of_day=briefings.evening_time,
                    grace_minutes=policy.max_lateness_minutes,
                )
            )
        if not specs:
            return []
        return await run_sync(rule_scheduler.ensure_all, specs, now=moment)

    async def precheck(
        self,
        owner_id: UUID,
        payload: ProactiveJobPayload,
        *,
        now: datetime | None = None,
    ) -> ProactiveResolution | None:
        moment = self._resolve_now(now)
        context = await self._load_context(
            owner_id,
            category=payload.category,
            dedup_key=_dedup_key(payload),
            now=moment,
        )
        resolution = precheck_proactive_trigger(
            policy=context.policy,
            notification_policy=context.notification_policy,
            now=moment,
            timezone=payload.timezone or self._timezone,
            category=payload.category,
            trigger=payload.trigger,
            severity="NORMAL",
            recent_activity=context.recent_activity,
            daily_count=context.daily_count,
            category_count=context.category_count,
            last_delivered_at=context.last_delivered_at,
            duplicate=context.duplicate,
        )
        if resolution is not None:
            return resolution
        return self._quiet_hours_defer(
            payload,
            context=context,
            now=moment,
        )

    def _quiet_hours_defer(
        self,
        payload: ProactiveJobPayload,
        *,
        context: _PolicyContext,
        now: datetime,
    ) -> ProactiveResolution | None:
        settings = _category_settings(context.policy, payload.category)
        if settings.channel != "push":
            return None
        tz = _resolve_tz(payload.timezone or self._timezone)
        severity: ProactiveSeverity = "NORMAL"
        routing = decide_routing(
            severity,
            context.notification_policy,
            now=now,
            timezone=tz,
        )
        if not routing.deferred_by_quiet_hours:
            return None
        next_review = quiet_hours_end(
            now,
            context.notification_policy.quiet_hours,
            timezone=tz,
        )
        return ProactiveResolution(
            decision="defer",
            reason_code=ProactiveReasonCode.QUIET_HOURS,
            resolution_code=ProactiveResolutionCode.DEFER_QUIET_HOURS,
            next_review_at=next_review,
            routing=routing,
            effective_channel="push",
            policy_version=context.policy_version,
            notification_policy_version=context.notification_policy_version,
        )

    async def prepare_input(
        self,
        owner_id: UUID,
        payload: ProactiveJobPayload,
        *,
        now: datetime | None = None,
    ) -> ProactiveInput:
        moment = self._resolve_now(now)
        context = await self._load_context(
            owner_id,
            category=payload.category,
            dedup_key=_dedup_key(payload),
            now=moment,
        )
        tz = payload.timezone or self._timezone
        quiet = (
            context.notification_policy.quiet_hours.contains(moment, tz)
            if context.notification_policy.quiet_hours.enabled
            else False
        )
        return ProactiveInput(
            trigger=payload.trigger,
            due_at=payload.due_at.astimezone(UTC).isoformat(),
            quiet_hours=quiet,
            severity="NORMAL",
            recent_interactions=context.recent_activity.interactions,
            cap_counters={
                "daily": context.daily_count,
                "category": context.category_count,
            },
        )

    async def collect_briefing_sources_detailed(
        self,
        owner_id: UUID,
        payload: ProactiveJobPayload,
    ) -> BriefingCollectionResult:
        policy, _version = await self._policies.get(owner_id)
        return await self._collector.collect_detailed(
            owner_id, payload, sources=policy.briefings.sources
        )

    async def collect_briefing_sources(
        self,
        owner_id: UUID,
        payload: ProactiveJobPayload,
    ) -> list[BriefingItem]:
        result = await self.collect_briefing_sources_detailed(owner_id, payload)
        return list(result.items)

    async def resolve_proposal(
        self,
        owner_id: UUID,
        proposal: ProactiveProposalPayload,
        *,
        now: datetime | None = None,
    ) -> ProactiveResolution:
        moment = self._resolve_now(now)
        context = await self._load_context(
            owner_id,
            category=proposal.category,
            dedup_key=proposal.dedup_key,
            now=moment,
        )
        return evaluate_proactive_trigger(
            proposal,
            policy=context.policy,
            notification_policy=context.notification_policy,
            now=moment,
            timezone=self._timezone,
            recent_activity=context.recent_activity,
            daily_count=context.daily_count,
            category_count=context.category_count,
            last_delivered_at=context.last_delivered_at,
            duplicate=context.duplicate,
            policy_version=context.policy_version,
            notification_policy_version=context.notification_policy_version,
        )

    async def enqueue_delivery(
        self,
        owner_id: UUID,
        proposal: ProactiveProposalPayload,
        *,
        due_at: datetime | None = None,
        now: datetime | None = None,
    ) -> str:
        moment = self._resolve_now(now)
        if due_at is not None:
            if due_at.tzinfo is None:
                raise ValueError("due_at must be a timezone-aware datetime")
            proposal = proposal.model_copy(update={"due_at": due_at})
        claim = await self._deliveries.enqueue(owner_id, proposal, now=moment)
        return claim.id

    async def schedule_review(
        self,
        owner_id: UUID,
        payload: ProactiveJobPayload,
        *,
        next_review_at: datetime,
        now: datetime | None = None,
    ) -> EnqueueResult | None:
        del owner_id
        scheduler = self._scheduler
        if scheduler is None:
            return None
        if next_review_at.tzinfo is None:
            raise ValueError("next_review_at must be a timezone-aware datetime")
        moment = self._resolve_now(now)
        review_at = next_review_at.astimezone(UTC)
        max_review_at = moment + timedelta(hours=24)
        review_at = min(review_at, max_review_at)
        updated = payload.model_copy(update={"due_at": review_at})
        request = NewJob(
            kind=PROACTIVE_JOB_KIND,
            priority=Priority.P3,
            due_at=review_at,
            idempotency_key=(
                f"proactive-review:{payload.rule_id}:{review_at.isoformat()}"
            ),
            payload=updated.model_dump(mode="json"),
        )
        return await run_sync(scheduler.enqueue, request, now=moment)

    async def tick_deliveries(self, owner_id: UUID) -> bool:
        return await self._worker.tick_owner(owner_id)


_PROPAGATE_STATUSES: frozenset[RoleExecutionStatus] = frozenset(
    {
        RoleExecutionStatus.PAUSED,
        RoleExecutionStatus.YIELDED,
        RoleExecutionStatus.CANCELLED,
        RoleExecutionStatus.CANCEL_PENDING,
    }
)
_FALLBACK_ERROR_CODES: frozenset[str] = frozenset(
    {"llm_unavailable", "provider_error", "provider_timeout", "invalid_output"}
)


def _format_briefing_item(item: BriefingItem) -> str:
    title = item.title.strip()
    detail = item.detail.strip()
    if title and detail:
        return f"{item.kind}: {title} - {detail}"
    if title:
        return f"{item.kind}: {title}"
    if detail:
        return f"{item.kind}: {detail}"
    return item.kind


def _context_with_briefing_sources(
    request: SpecialistRequest, items: Sequence[BriefingItem]
) -> AssembledContext:
    base = request.context
    metadata = base.metadata if base is not None else request.intake
    briefing_items = tuple(
        ContextItem(
            content=_format_briefing_item(item),
            source_ids=(f"briefing:{item.kind}",),
            area="briefing",
            scope_kind="owner_shared",
            untrusted=True,
        )
        for item in items
    )
    existing_memory = base.memory.items if base is not None else ()
    memory = ContextSection(
        kind="briefing_sources",
        items=tuple(existing_memory) + briefing_items,
    )
    emotion = base.emotion if base is not None else ContextSection(kind="emotion")
    return AssembledContext(metadata=metadata, memory=memory, emotion=emotion)


class ProactiveSpecialistExecutor:
    """Route proactive role jobs through policy, LLM and deterministic fallback."""

    def __init__(
        self,
        llm: SpecialistExecutor | None,
        runtime: ProactiveRuntime,
    ) -> None:
        self._llm = llm
        self._runtime = runtime
        self.registry: AgentManifestRegistry = (
            llm.registry if llm is not None else AgentManifestRegistry.load_default()
        )
        self._composer = runtime.composer

    async def execute(
        self,
        request: SpecialistRequest,
        *,
        should_yield: Callable[[], Awaitable[bool]] | None = None,
        on_provider_request: Callable[[str], Awaitable[None]] | None = None,
        tools: RoleToolBridge | None = None,
    ) -> RoleExecutionResult:
        if request.intake.role is not AgentRole.PROACTIVE:
            if self._llm is None:
                return RoleExecutionResult(
                    status=RoleExecutionStatus.FAILED,
                    role=request.intake.role,
                    error_code="llm_unavailable",
                    usage=request.usage,
                    checkpoint_ref=request.checkpoint_ref,
                    llm_called=False,
                    llm_failed=True,
                )
            kwargs: dict[str, Any] = {
                "should_yield": should_yield,
                "on_provider_request": on_provider_request,
            }
            if tools is not None:
                kwargs["tools"] = tools
            return await self._llm.execute(request, **kwargs)
        return await self._execute_proactive(
            request,
            should_yield=should_yield,
            on_provider_request=on_provider_request,
            tools=tools,
        )

    async def _execute_proactive(
        self,
        request: SpecialistRequest,
        *,
        should_yield: Callable[[], Awaitable[bool]] | None,
        on_provider_request: Callable[[str], Awaitable[None]] | None,
        tools: RoleToolBridge | None = None,
    ) -> RoleExecutionResult:
        role = AgentRole.PROACTIVE
        owner_id = request.intake.owner_id
        try:
            payload = ProactiveJobPayload.model_validate(dict(request.payload))
        except ValidationError:
            return RoleExecutionResult(
                status=RoleExecutionStatus.FAILED,
                role=role,
                error_code="invalid_input",
                usage=request.usage,
                checkpoint_ref=request.checkpoint_ref,
                llm_called=False,
                llm_failed=False,
            )

        moment = self._runtime.now()
        precheck = await self._runtime.precheck(owner_id, payload, now=moment)
        if precheck is not None and precheck.decision in {"skip", "defer"}:
            if precheck.decision == "defer" and precheck.next_review_at is not None:
                await self._runtime.schedule_review(
                    owner_id,
                    payload,
                    next_review_at=precheck.next_review_at,
                    now=moment,
                )
            return RoleExecutionResult(
                status=RoleExecutionStatus.SUCCEEDED,
                role=role,
                sanitized_result={
                    "decision": precheck.decision,
                    "reason_code": precheck.reason_code.value,
                    "resolution_code": precheck.resolution_code.value,
                },
                error_code=None,
                usage=request.usage,
                checkpoint_ref=request.checkpoint_ref,
                llm_called=False,
                llm_failed=False,
            )

        input_data = await self._runtime.prepare_input(owner_id, payload, now=moment)
        is_briefing = payload.trigger in ("morning_briefing", "evening_briefing")
        collection: BriefingCollectionResult | None = None
        if is_briefing:
            collection = await self._runtime.collect_briefing_sources_detailed(
                owner_id, payload
            )
        llm_context = (
            _context_with_briefing_sources(request, collection.items)
            if collection is not None
            else request.context
        )
        llm_result: RoleExecutionResult | None = None
        if self._llm is not None:
            sub_request = SpecialistRequest(
                intake=request.intake,
                payload=input_data.model_dump(mode="json"),
                budget=request.budget,
                usage=request.usage,
                checkpoint_ref=request.checkpoint_ref,
                context=llm_context,
            )
            kwargs: dict[str, Any] = {
                "should_yield": should_yield,
                "on_provider_request": on_provider_request,
            }
            if tools is not None:
                kwargs["tools"] = tools
            llm_result = await self._llm.execute(sub_request, **kwargs)
            if (
                llm_result.status in _PROPAGATE_STATUSES
                or llm_result.error_code == "tool_effect_unknown"
            ):
                return llm_result

        output: ProactiveOutput | None = None
        fallback = False
        fallback_error: str | None = None
        if llm_result is None:
            fallback = True
            fallback_error = "llm_unavailable"
        elif llm_result.status is RoleExecutionStatus.SUCCEEDED and isinstance(
            llm_result.output, ProactiveOutput
        ):
            output = llm_result.output
        elif llm_result.status is RoleExecutionStatus.FALLBACK or (
            llm_result.status is RoleExecutionStatus.FAILED
            and llm_result.error_code in _FALLBACK_ERROR_CODES
        ):
            fallback = True
            fallback_error = llm_result.error_code or "llm_failed"
        elif llm_result.status is RoleExecutionStatus.SUCCEEDED:
            fallback = True
            fallback_error = "invalid_output"
        else:
            return llm_result

        if fallback:
            sources: list[BriefingItem] = []
            if is_briefing:
                if collection is None:
                    collection = await self._runtime.collect_briefing_sources_detailed(
                        owner_id, payload
                    )
                sources = list(collection.items)
            output = self._composer.compose(payload, sources, collection=collection)

        assert output is not None
        proposal = self._build_proposal(payload, output, now=moment)
        resolution = await self._runtime.resolve_proposal(
            owner_id, proposal, now=moment
        )
        await self._apply_resolution(
            owner_id, payload, proposal, resolution, now=moment
        )

        if not fallback:
            assert llm_result is not None
            return llm_result

        return RoleExecutionResult(
            status=RoleExecutionStatus.FALLBACK,
            role=role,
            output=output,
            sanitized_result=dict(output.model_dump(mode="json")),
            error_code=fallback_error,
            attempts=llm_result.attempts if llm_result is not None else 0,
            steps=llm_result.steps if llm_result is not None else 0,
            tool_calls=llm_result.tool_calls if llm_result is not None else 0,
            usage=llm_result.usage if llm_result is not None else request.usage,
            checkpoint_ref=(
                llm_result.checkpoint_ref
                if llm_result is not None and llm_result.checkpoint_ref
                else request.checkpoint_ref
            ),
            cancel_confirmed=None,
            llm_called=(llm_result.llm_called if llm_result is not None else False),
            llm_failed=True,
        )

    def _build_proposal(
        self,
        payload: ProactiveJobPayload,
        output: ProactiveOutput,
        *,
        now: datetime,
    ) -> ProactiveProposalPayload:
        return ProactiveProposalPayload(
            rule_id=payload.rule_id,
            trigger=payload.trigger,
            category=payload.category,
            due_at=payload.due_at,
            decision=output.decision,
            reason_code=output.reason_code,
            severity=output.severity,
            channel=output.channel,
            content=output.proposed_content,
            next_review_at=_parse_aware(output.next_review_at),
            candidate_job=output.candidate_job,
            dedup_key=_dedup_key(payload),
            source_refs=payload.source_refs,
            created_at=now,
        )

    async def _apply_resolution(
        self,
        owner_id: UUID,
        payload: ProactiveJobPayload,
        proposal: ProactiveProposalPayload,
        resolution: ProactiveResolution,
        *,
        now: datetime,
    ) -> None:
        if resolution.decision == "send":
            await self._runtime.enqueue_delivery(
                owner_id, proposal, due_at=now, now=now
            )
            return
        if resolution.resolution_code is ProactiveResolutionCode.DEFER_QUIET_HOURS:
            if resolution.next_review_at is None:
                return
            if proposal.content is not None and proposal.content.strip():
                await self._runtime.enqueue_delivery(
                    owner_id,
                    proposal,
                    due_at=resolution.next_review_at,
                    now=now,
                )
            else:
                await self._runtime.schedule_review(
                    owner_id,
                    payload,
                    next_review_at=resolution.next_review_at,
                    now=now,
                )
            return
        if (
            resolution.resolution_code is ProactiveResolutionCode.DEFER_NEXT_REVIEW
            and resolution.next_review_at is not None
        ):
            await self._runtime.schedule_review(
                owner_id,
                payload,
                next_review_at=resolution.next_review_at,
                now=now,
            )


async def cancel_pending_proactive_jobs(
    scheduler: PriorityJobScheduler,
    owner_id: UUID,
    *,
    delivery_store: ProactiveDeliveryStore | None = None,
    now: datetime | None = None,
) -> int:
    if now is not None:
        moment = now.astimezone(UTC)
    else:
        clock_now = scheduler.clock()
        if clock_now.tzinfo is None:
            raise ValueError("scheduler clock must return a timezone-aware datetime")
        moment = clock_now.astimezone(UTC)
    jobs = await run_sync(scheduler.repository.list_jobs, kinds=PROACTIVE_JOB_KINDS)
    cancelled = 0
    for job in jobs:
        if job.state.is_terminal:
            continue
        try:
            await run_sync(
                scheduler.request_cancel,
                job.id,
                reason="user_stop",
                now=moment,
            )
            cancelled += 1
        except JobConflict, JobUnavailable:
            continue
    if delivery_store is not None:
        cancelled += await delivery_store.cancel_pending(owner_id, now=moment)
    return cancelled


__all__ = [
    "BriefingCollectionResult",
    "BriefingItem",
    "BriefingProvider",
    "BriefingSourceCollector",
    "DeterministicFallbackComposer",
    "ProactiveJobPayload",
    "ProactiveRuntime",
    "ProactiveSpecialistExecutor",
    "cancel_pending_proactive_jobs",
]
