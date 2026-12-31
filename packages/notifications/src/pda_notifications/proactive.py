"""Deterministic proactive notification policy evaluation (FR-05, FR-18).

Proactive outputs are proposals. The notification worker re-evaluates every
proposal against fresh policy, recent activity, caps, cooldown, duplicate
state and quiet hours immediately before delivery.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta
from enum import StrEnum
from typing import Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from pda_notifications.policy import (
    NotificationPolicy,
    RoutingDecision,
    Severity,
    TimezoneSource,
    _resolve_tz,
    decide_routing,
    quiet_hours_end,
)

ProactiveTrigger = Literal[
    "morning_briefing",
    "evening_briefing",
    "schedule_reminder",
    "interest_update",
    "greeting",
    "suggestion",
]
ProactiveChannel = Literal["inbox", "push"]
ProactiveDecision = Literal["send", "defer", "skip"]
ProactiveSeverity = Literal["NORMAL", "LOW", "SILENT"]
BriefingSource = Literal["calendar", "weather", "mail", "server"]
ProactiveSettingCategory = Literal["schedule", "interest", "greeting", "suggestion"]


class ProactiveCategory(StrEnum):
    BRIEFING = "briefing"
    SCHEDULE = "schedule"
    INTEREST = "interest"
    GREETING = "greeting"
    SUGGESTION = "suggestion"


class ProactiveReasonCode(StrEnum):
    DUE = "due"
    QUIET_HOURS = "quiet_hours"
    RECENT_ACTIVITY = "recent_activity"
    CAP_REACHED = "cap_reached"
    COOLDOWN_ACTIVE = "cooldown_active"
    DUPLICATE = "duplicate"
    CATEGORY_DISABLED = "category_disabled"
    CONSENT_MISSING = "consent_missing"
    OPT_OUT = "opt_out"
    USER_STOPPED = "user_stopped"
    LOW_VALUE = "low_value"
    NO_CONTENT = "no_content"
    INVALID_PROPOSAL = "invalid_proposal"
    LLM_FALLBACK = "llm_fallback"


class ProactiveResolutionCode(StrEnum):
    DELIVER = "deliver"
    DEFER_QUIET_HOURS = "defer_quiet_hours"
    DEFER_NEXT_REVIEW = "defer_next_review"
    SKIP_USER_STOPPED = "skip_user_stopped"
    SKIP_OPT_OUT = "skip_opt_out"
    SKIP_CATEGORY_DISABLED = "skip_category_disabled"
    SKIP_CONSENT_MISSING = "skip_consent_missing"
    SKIP_RECENT_ACTIVITY = "skip_recent_activity"
    SKIP_DUPLICATE = "skip_duplicate"
    SKIP_COOLDOWN = "skip_cooldown"
    SKIP_CAP = "skip_cap"
    SKIP_NO_CONTENT = "skip_no_content"
    SKIP_INVALID = "skip_invalid"
    SKIP_LOW_VALUE = "skip_low_value"


_PROACTIVE_FORBIDDEN_SEVERITIES: frozenset[str] = frozenset({"HIGH", "CRITICAL"})
_RECENT_ACTIVITY_SUPPRESSED: frozenset[ProactiveCategory] = frozenset(
    {
        ProactiveCategory.INTEREST,
        ProactiveCategory.GREETING,
        ProactiveCategory.SUGGESTION,
    }
)


class BriefingPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    morning_enabled: bool = False
    morning_time: time = time(8, 0)
    evening_enabled: bool = False
    evening_time: time = time(20, 0)
    sources: tuple[BriefingSource, ...] = (
        "calendar",
        "weather",
        "mail",
        "server",
    )
    daily_cap: int = Field(default=2, ge=0, le=20)
    cooldown_minutes: int = Field(default=60, ge=0, le=1440)
    channel: ProactiveChannel = "push"
    consent: bool = True
    opt_out: bool = False

    @field_validator("sources", mode="before")
    @classmethod
    def _dedup_sources(cls, value: Any) -> Any:
        if isinstance(value, (list, tuple)):
            seen: list[Any] = []
            for item in value:
                if item not in seen:
                    seen.append(item)
            return tuple(seen)
        return value


class ProactiveCategoryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    daily_cap: int = Field(default=3, ge=0, le=20)
    cooldown_minutes: int = Field(default=60, ge=0, le=1440)
    channel: ProactiveChannel = "inbox"
    consent: bool = False
    opt_out: bool = False


def default_proactive_categories() -> dict[
    ProactiveSettingCategory, ProactiveCategoryPolicy
]:
    return {
        "schedule": ProactiveCategoryPolicy(),
        "interest": ProactiveCategoryPolicy(),
        "greeting": ProactiveCategoryPolicy(),
        "suggestion": ProactiveCategoryPolicy(),
    }


class ProactivePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    briefings: BriefingPolicy = Field(default_factory=BriefingPolicy)
    categories: dict[ProactiveSettingCategory, ProactiveCategoryPolicy] = Field(
        default_factory=default_proactive_categories
    )
    daily_cap: int = Field(default=5, ge=0, le=50)
    recent_activity_minutes: int = Field(default=30, ge=0, le=1440)
    max_lateness_minutes: int = Field(default=60, ge=0, le=1440)

    @field_validator("categories", mode="before")
    @classmethod
    def _merge_categories(cls, value: Any) -> Any:
        defaults = default_proactive_categories()
        if value is None:
            return defaults
        if not isinstance(value, dict):
            raise TypeError("categories must be a mapping")
        unknown = [key for key in value if key not in defaults]
        if unknown:
            raise ValueError(
                f"unknown proactive category settings: {sorted(map(str, unknown))}"
            )
        merged: dict[ProactiveSettingCategory, ProactiveCategoryPolicy] = dict(defaults)
        for key, item in value.items():
            merged[key] = item
        return merged


class ProactiveProposalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str
    trigger: ProactiveTrigger
    category: ProactiveCategory
    due_at: AwareDatetime
    decision: ProactiveDecision
    reason_code: ProactiveReasonCode
    severity: ProactiveSeverity | None = None
    channel: ProactiveChannel | None = None
    content: str | None = None
    next_review_at: AwareDatetime | None = None
    candidate_job: str | None = None
    dedup_key: str
    source_refs: tuple[str, ...] = ()
    created_at: AwareDatetime

    @field_validator("severity", mode="before")
    @classmethod
    def _reject_forbidden_severity(cls, value: Any) -> Any:
        if isinstance(value, str) and value in _PROACTIVE_FORBIDDEN_SEVERITIES:
            raise ValueError(
                f"proactive severity {value!r} is not allowed; "
                "use NORMAL, LOW, or SILENT"
            )
        return value

    @model_validator(mode="after")
    def _cross_field_rules(self) -> ProactiveProposalPayload:
        if self.decision == "send":
            if self.content is None or not self.content.strip():
                raise ValueError("send requires non-blank content")
            if self.severity is None:
                raise ValueError("send requires severity")
            if self.channel is None:
                raise ValueError("send requires channel")
            if self.next_review_at is not None:
                raise ValueError("send must not include next_review_at")
        elif self.decision == "defer":
            if self.next_review_at is None:
                raise ValueError("defer requires next_review_at")
            if self.candidate_job is not None:
                raise ValueError("defer must not include candidate_job")
        else:
            if any(
                value is not None
                for value in (
                    self.content,
                    self.severity,
                    self.channel,
                    self.next_review_at,
                    self.candidate_job,
                )
            ):
                raise ValueError("skip must not include proposal fields")
        return self


@dataclass(frozen=True, slots=True)
class RecentActivity:
    interactions: int = 0
    last_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ProactiveResolution:
    decision: ProactiveDecision
    reason_code: ProactiveReasonCode
    resolution_code: ProactiveResolutionCode
    next_review_at: datetime | None
    routing: RoutingDecision
    effective_channel: ProactiveChannel | None
    policy_version: int | None = None
    notification_policy_version: int | None = None


_SKIP_CODE_BY_REASON: dict[ProactiveReasonCode, ProactiveResolutionCode] = {
    ProactiveReasonCode.USER_STOPPED: ProactiveResolutionCode.SKIP_USER_STOPPED,
    ProactiveReasonCode.OPT_OUT: ProactiveResolutionCode.SKIP_OPT_OUT,
    ProactiveReasonCode.CATEGORY_DISABLED: (
        ProactiveResolutionCode.SKIP_CATEGORY_DISABLED
    ),
    ProactiveReasonCode.CONSENT_MISSING: (ProactiveResolutionCode.SKIP_CONSENT_MISSING),
    ProactiveReasonCode.RECENT_ACTIVITY: (ProactiveResolutionCode.SKIP_RECENT_ACTIVITY),
    ProactiveReasonCode.DUPLICATE: ProactiveResolutionCode.SKIP_DUPLICATE,
    ProactiveReasonCode.COOLDOWN_ACTIVE: ProactiveResolutionCode.SKIP_COOLDOWN,
    ProactiveReasonCode.CAP_REACHED: ProactiveResolutionCode.SKIP_CAP,
    ProactiveReasonCode.NO_CONTENT: ProactiveResolutionCode.SKIP_NO_CONTENT,
    ProactiveReasonCode.LOW_VALUE: ProactiveResolutionCode.SKIP_LOW_VALUE,
    ProactiveReasonCode.INVALID_PROPOSAL: ProactiveResolutionCode.SKIP_INVALID,
    ProactiveReasonCode.LLM_FALLBACK: ProactiveResolutionCode.SKIP_INVALID,
}


def _coerce_category(category: ProactiveCategory | str) -> ProactiveCategory:
    if isinstance(category, ProactiveCategory):
        return category
    try:
        return ProactiveCategory(category)
    except ValueError as error:
        raise ValueError(f"unknown proactive category: {category!r}") from error


def _inbox_only_routing(severity: Severity) -> RoutingDecision:
    return RoutingDecision(
        severity=severity,
        channels=("inbox",),
        require_ack=False,
        push_silent=False,
        push_allowed=False,
        deferred_by_quiet_hours=False,
        generic_payload=True,
        renotify_seconds=None,
    )


def _category_settings(
    policy: ProactivePolicy, category: ProactiveCategory
) -> BriefingPolicy | ProactiveCategoryPolicy:
    if category is ProactiveCategory.BRIEFING:
        return policy.briefings
    return policy.categories.get(category, ProactiveCategoryPolicy())


def _category_enabled(
    settings: BriefingPolicy | ProactiveCategoryPolicy,
    trigger: ProactiveTrigger,
) -> bool:
    if isinstance(settings, BriefingPolicy):
        if trigger == "morning_briefing":
            return settings.morning_enabled
        if trigger == "evening_briefing":
            return settings.evening_enabled
        return settings.morning_enabled or settings.evening_enabled
    return settings.enabled


def _skip_resolution(
    reason: ProactiveReasonCode,
    code: ProactiveResolutionCode,
    *,
    severity: Severity,
    policy_version: int | None = None,
    notification_policy_version: int | None = None,
) -> ProactiveResolution:
    return ProactiveResolution(
        decision="skip",
        reason_code=reason,
        resolution_code=code,
        next_review_at=None,
        routing=_inbox_only_routing(severity),
        effective_channel=None,
        policy_version=policy_version,
        notification_policy_version=notification_policy_version,
    )


def precheck_proactive_trigger(
    *,
    policy: ProactivePolicy,
    notification_policy: NotificationPolicy,
    now: datetime,
    timezone: TimezoneSource,
    category: ProactiveCategory | str,
    trigger: ProactiveTrigger,
    severity: ProactiveSeverity,
    recent_activity: RecentActivity,
    daily_count: int,
    category_count: int,
    last_delivered_at: datetime | None = None,
    duplicate: bool = False,
) -> ProactiveResolution | None:
    """Evaluate policy gates that apply before a proposal is considered.

    Returns a skip resolution when a gate blocks delivery, or ``None`` when
    the proposal may proceed to proposal-level decision and routing.
    """
    del notification_policy, timezone
    resolved_category = _coerce_category(category)
    settings = _category_settings(policy, resolved_category)

    if not policy.enabled:
        return _skip_resolution(
            ProactiveReasonCode.USER_STOPPED,
            ProactiveResolutionCode.SKIP_USER_STOPPED,
            severity=severity,
        )
    if settings.opt_out:
        return _skip_resolution(
            ProactiveReasonCode.OPT_OUT,
            ProactiveResolutionCode.SKIP_OPT_OUT,
            severity=severity,
        )
    if not _category_enabled(settings, trigger):
        return _skip_resolution(
            ProactiveReasonCode.CATEGORY_DISABLED,
            ProactiveResolutionCode.SKIP_CATEGORY_DISABLED,
            severity=severity,
        )
    if not settings.consent:
        return _skip_resolution(
            ProactiveReasonCode.CONSENT_MISSING,
            ProactiveResolutionCode.SKIP_CONSENT_MISSING,
            severity=severity,
        )
    if (
        recent_activity.interactions > 0
        and resolved_category in _RECENT_ACTIVITY_SUPPRESSED
    ):
        return _skip_resolution(
            ProactiveReasonCode.RECENT_ACTIVITY,
            ProactiveResolutionCode.SKIP_RECENT_ACTIVITY,
            severity=severity,
        )
    if duplicate:
        return _skip_resolution(
            ProactiveReasonCode.DUPLICATE,
            ProactiveResolutionCode.SKIP_DUPLICATE,
            severity=severity,
        )
    if (
        last_delivered_at is not None
        and settings.cooldown_minutes > 0
        and last_delivered_at + timedelta(minutes=settings.cooldown_minutes) > now
    ):
        return _skip_resolution(
            ProactiveReasonCode.COOLDOWN_ACTIVE,
            ProactiveResolutionCode.SKIP_COOLDOWN,
            severity=severity,
        )
    if daily_count >= policy.daily_cap or category_count >= settings.daily_cap:
        return _skip_resolution(
            ProactiveReasonCode.CAP_REACHED,
            ProactiveResolutionCode.SKIP_CAP,
            severity=severity,
        )
    return None


def evaluate_proactive_trigger(
    proposal: ProactiveProposalPayload,
    *,
    policy: ProactivePolicy,
    notification_policy: NotificationPolicy,
    now: datetime,
    timezone: TimezoneSource,
    recent_activity: RecentActivity,
    daily_count: int,
    category_count: int,
    last_delivered_at: datetime | None = None,
    duplicate: bool = False,
    policy_version: int | None = None,
    notification_policy_version: int | None = None,
) -> ProactiveResolution:
    category = _coerce_category(proposal.category)
    proactive_severity: ProactiveSeverity = (
        proposal.severity if proposal.severity is not None else "NORMAL"
    )
    precheck = precheck_proactive_trigger(
        policy=policy,
        notification_policy=notification_policy,
        now=now,
        timezone=timezone,
        category=category,
        trigger=proposal.trigger,
        severity=proactive_severity,
        recent_activity=recent_activity,
        daily_count=daily_count,
        category_count=category_count,
        last_delivered_at=last_delivered_at,
        duplicate=duplicate,
    )
    if precheck is not None:
        return replace(
            precheck,
            policy_version=policy_version,
            notification_policy_version=notification_policy_version,
        )

    if proposal.decision == "skip":
        return ProactiveResolution(
            decision="skip",
            reason_code=proposal.reason_code,
            resolution_code=_SKIP_CODE_BY_REASON.get(
                proposal.reason_code, ProactiveResolutionCode.SKIP_LOW_VALUE
            ),
            next_review_at=None,
            routing=_inbox_only_routing(proactive_severity),
            effective_channel=None,
            policy_version=policy_version,
            notification_policy_version=notification_policy_version,
        )

    if proposal.decision == "defer":
        if proposal.next_review_at is None or proposal.next_review_at <= now:
            return _skip_resolution(
                ProactiveReasonCode.INVALID_PROPOSAL,
                ProactiveResolutionCode.SKIP_INVALID,
                severity=proactive_severity,
                policy_version=policy_version,
                notification_policy_version=notification_policy_version,
            )
        return ProactiveResolution(
            decision="defer",
            reason_code=proposal.reason_code,
            resolution_code=ProactiveResolutionCode.DEFER_NEXT_REVIEW,
            next_review_at=proposal.next_review_at,
            routing=_inbox_only_routing(proactive_severity),
            effective_channel=None,
            policy_version=policy_version,
            notification_policy_version=notification_policy_version,
        )

    if (
        proposal.severity is None
        or proposal.channel is None
        or proposal.content is None
        or not proposal.content.strip()
    ):
        return _skip_resolution(
            ProactiveReasonCode.INVALID_PROPOSAL,
            ProactiveResolutionCode.SKIP_INVALID,
            severity=proactive_severity,
            policy_version=policy_version,
            notification_policy_version=notification_policy_version,
        )

    settings = _category_settings(policy, category)
    effective_channel: ProactiveChannel = (
        "push" if settings.channel == "push" and proposal.channel == "push" else "inbox"
    )
    severity: Severity = proposal.severity
    resolved_timezone = _resolve_tz(timezone)
    routing = decide_routing(
        severity, notification_policy, now=now, timezone=resolved_timezone
    )
    if effective_channel == "push" and routing.deferred_by_quiet_hours:
        next_review = quiet_hours_end(
            now, notification_policy.quiet_hours, timezone=resolved_timezone
        )
        return ProactiveResolution(
            decision="defer",
            reason_code=ProactiveReasonCode.QUIET_HOURS,
            resolution_code=ProactiveResolutionCode.DEFER_QUIET_HOURS,
            next_review_at=next_review,
            routing=routing,
            effective_channel="push",
            policy_version=policy_version,
            notification_policy_version=notification_policy_version,
        )
    if effective_channel == "push" and not routing.push_allowed:
        effective_channel = "inbox"
    if effective_channel == "inbox":
        routing = _inbox_only_routing(severity)
    return ProactiveResolution(
        decision="send",
        reason_code=proposal.reason_code,
        resolution_code=ProactiveResolutionCode.DELIVER,
        next_review_at=None,
        routing=routing,
        effective_channel=effective_channel,
        policy_version=policy_version,
        notification_policy_version=notification_policy_version,
    )


def revalidate_proactive_delivery(
    proposal: ProactiveProposalPayload,
    *,
    policy: ProactivePolicy,
    notification_policy: NotificationPolicy,
    now: datetime,
    timezone: TimezoneSource,
    recent_activity: RecentActivity,
    daily_count: int,
    category_count: int,
    last_delivered_at: datetime | None = None,
    duplicate: bool = False,
    policy_version: int | None = None,
    notification_policy_version: int | None = None,
) -> ProactiveResolution:
    """Re-run all proactive policy rules immediately before delivery."""
    return evaluate_proactive_trigger(
        proposal,
        policy=policy,
        notification_policy=notification_policy,
        now=now,
        timezone=timezone,
        recent_activity=recent_activity,
        daily_count=daily_count,
        category_count=category_count,
        last_delivered_at=last_delivered_at,
        duplicate=duplicate,
        policy_version=policy_version,
        notification_policy_version=notification_policy_version,
    )


__all__ = [
    "BriefingPolicy",
    "BriefingSource",
    "ProactiveCategory",
    "ProactiveCategoryPolicy",
    "ProactiveChannel",
    "ProactiveDecision",
    "ProactivePolicy",
    "ProactiveProposalPayload",
    "ProactiveReasonCode",
    "ProactiveResolution",
    "ProactiveResolutionCode",
    "ProactiveSettingCategory",
    "ProactiveSeverity",
    "ProactiveTrigger",
    "RecentActivity",
    "default_proactive_categories",
    "evaluate_proactive_trigger",
    "precheck_proactive_trigger",
    "revalidate_proactive_delivery",
]
