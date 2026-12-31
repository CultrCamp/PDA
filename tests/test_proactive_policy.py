"""Seam: proactive notification policy evaluation (FR-05, FR-18)."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from pda_notifications.policy import (
    NotificationPolicy,
    QuietHours,
    TimezoneSource,
)
from pda_notifications.proactive import (
    BriefingPolicy,
    ProactiveCategory,
    ProactiveCategoryPolicy,
    ProactiveChannel,
    ProactivePolicy,
    ProactiveProposalPayload,
    ProactiveReasonCode,
    ProactiveResolutionCode,
    ProactiveSettingCategory,
    default_proactive_categories,
    evaluate_proactive_trigger,
    precheck_proactive_trigger,
    revalidate_proactive_delivery,
)
from pda_notifications.proactive_store import RecentActivity

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
SEOUL = ZoneInfo("Asia/Seoul")


def make_policy(
    *,
    enabled: bool = True,
    briefing_channel: ProactiveChannel = "push",
    category_channel: ProactiveChannel = "push",
    greeting_daily_cap: int = 3,
    greeting_cooldown: int = 60,
    daily_cap: int = 5,
) -> ProactivePolicy:
    categories: dict[ProactiveSettingCategory, ProactiveCategoryPolicy] = {
        "schedule": ProactiveCategoryPolicy(
            enabled=True, consent=True, channel=category_channel
        ),
        "interest": ProactiveCategoryPolicy(
            enabled=True, consent=True, channel=category_channel
        ),
        "greeting": ProactiveCategoryPolicy(
            enabled=True,
            consent=True,
            channel=category_channel,
            daily_cap=greeting_daily_cap,
            cooldown_minutes=greeting_cooldown,
        ),
        "suggestion": ProactiveCategoryPolicy(
            enabled=True, consent=True, channel=category_channel
        ),
    }
    briefings = BriefingPolicy(
        morning_enabled=True,
        evening_enabled=True,
        consent=True,
        channel=briefing_channel,
    )
    return ProactivePolicy(
        enabled=enabled,
        briefings=briefings,
        categories=categories,
        daily_cap=daily_cap,
    )


def make_proposal(**overrides: object) -> ProactiveProposalPayload:
    data: dict[str, object] = {
        "rule_id": "greeting-rule",
        "trigger": "greeting",
        "category": "greeting",
        "due_at": NOW - timedelta(minutes=1),
        "decision": "send",
        "reason_code": "due",
        "severity": "NORMAL",
        "channel": "push",
        "content": "좋은 아침입니다.",
        "dedup_key": "greeting:2026-12-26",
        "created_at": NOW,
    }
    data.update(overrides)
    return ProactiveProposalPayload.model_validate(data)


def evaluate(
    proposal: ProactiveProposalPayload,
    policy: ProactivePolicy,
    *,
    notification_policy: NotificationPolicy | None = None,
    now: datetime = NOW,
    timezone: TimezoneSource = None,
    recent_activity: RecentActivity | None = None,
    daily_count: int = 0,
    category_count: int = 0,
    last_delivered_at: datetime | None = None,
    duplicate: bool = False,
    policy_version: int | None = None,
    notification_policy_version: int | None = None,
):
    return evaluate_proactive_trigger(
        proposal,
        policy=policy,
        notification_policy=notification_policy or NotificationPolicy(),
        now=now,
        timezone=timezone,
        recent_activity=recent_activity or RecentActivity(),
        daily_count=daily_count,
        category_count=category_count,
        last_delivered_at=last_delivered_at,
        duplicate=duplicate,
        policy_version=policy_version,
        notification_policy_version=notification_policy_version,
    )


def test_policy_defaults_and_partial_category_merge() -> None:
    policy = ProactivePolicy()
    assert policy.enabled is False
    assert policy.daily_cap == 5
    assert policy.recent_activity_minutes == 30
    assert policy.max_lateness_minutes == 60
    assert policy.briefings.morning_enabled is False
    assert policy.briefings.evening_enabled is False
    assert policy.briefings.sources == ("calendar", "weather", "mail", "server")
    assert policy.briefings.daily_cap == 2
    assert policy.briefings.cooldown_minutes == 60
    assert policy.briefings.channel == "push"
    assert policy.briefings.consent is True
    assert policy.briefings.opt_out is False

    defaults = default_proactive_categories()
    assert set(defaults) == {"schedule", "interest", "greeting", "suggestion"}
    assert policy.categories == defaults
    for category_policy in defaults.values():
        assert category_policy.enabled is False
        assert category_policy.consent is False
        assert category_policy.channel == "inbox"
        assert category_policy.daily_cap == 3

    partial = ProactivePolicy(
        categories={"greeting": ProactiveCategoryPolicy(enabled=True, consent=True)}
    )
    assert partial.categories["greeting"].enabled is True
    assert partial.categories["schedule"] == ProactiveCategoryPolicy()

    with pytest.raises(ValidationError):
        ProactivePolicy(categories={"unknown": ProactiveCategoryPolicy()})

    deduped = BriefingPolicy(sources=("mail", "calendar", "mail", "weather"))
    assert deduped.sources == ("mail", "calendar", "weather")


def test_enabled_and_consent_allow_send() -> None:
    policy = make_policy()
    proposal = make_proposal()

    result = evaluate(
        proposal,
        policy,
        policy_version=3,
        notification_policy_version=7,
    )

    assert result.decision == "send"
    assert result.resolution_code == ProactiveResolutionCode.DELIVER
    assert result.reason_code == ProactiveReasonCode.DUE
    assert result.effective_channel == "push"
    assert result.routing.push_allowed is True
    assert result.routing.channels == ("inbox", "push")
    assert result.routing.deferred_by_quiet_hours is False
    assert result.next_review_at is None
    assert result.policy_version == 3
    assert result.notification_policy_version == 7

    precheck = precheck_proactive_trigger(
        policy=policy,
        notification_policy=NotificationPolicy(),
        now=NOW,
        timezone=None,
        category=ProactiveCategory.GREETING,
        trigger="greeting",
        severity="NORMAL",
        recent_activity=RecentActivity(),
        daily_count=0,
        category_count=0,
    )
    assert precheck is None


def test_user_stopped_blocks_everything() -> None:
    policy = make_policy(enabled=False)
    result = evaluate(make_proposal(), policy)
    assert result.decision == "skip"
    assert result.reason_code == ProactiveReasonCode.USER_STOPPED
    assert result.resolution_code == ProactiveResolutionCode.SKIP_USER_STOPPED
    assert result.effective_channel is None
    assert result.routing.push_allowed is False


def test_opt_out_blocks_category_and_briefing() -> None:
    policy = make_policy().model_copy(
        update={
            "categories": {
                **make_policy().categories,
                "greeting": ProactiveCategoryPolicy(
                    enabled=True,
                    consent=True,
                    channel="push",
                    opt_out=True,
                ),
            },
            "briefings": BriefingPolicy(
                morning_enabled=True,
                evening_enabled=True,
                consent=True,
                channel="push",
                opt_out=True,
            ),
        }
    )
    greeting = evaluate(make_proposal(), policy)
    assert greeting.decision == "skip"
    assert greeting.reason_code == ProactiveReasonCode.OPT_OUT
    assert greeting.resolution_code == ProactiveResolutionCode.SKIP_OPT_OUT

    briefing = evaluate(
        make_proposal(
            rule_id="morning",
            trigger="morning_briefing",
            category="briefing",
            dedup_key="briefing:2026-12-26",
        ),
        policy,
    )
    assert briefing.decision == "skip"
    assert briefing.reason_code == ProactiveReasonCode.OPT_OUT
    assert briefing.resolution_code == ProactiveResolutionCode.SKIP_OPT_OUT


def test_consent_missing_blocks() -> None:
    base = make_policy()
    policy = base.model_copy(
        update={
            "categories": {
                **base.categories,
                "greeting": ProactiveCategoryPolicy(
                    enabled=True, consent=False, channel="push"
                ),
            }
        }
    )
    result = evaluate(make_proposal(), policy)
    assert result.decision == "skip"
    assert result.reason_code == ProactiveReasonCode.CONSENT_MISSING
    assert result.resolution_code == ProactiveResolutionCode.SKIP_CONSENT_MISSING


def test_disabled_category_and_briefing_trigger_rules() -> None:
    base = make_policy()
    disabled_greeting = base.model_copy(
        update={
            "categories": {
                **base.categories,
                "greeting": ProactiveCategoryPolicy(
                    enabled=False, consent=True, channel="push"
                ),
            }
        }
    )
    result = evaluate(make_proposal(), disabled_greeting)
    assert result.decision == "skip"
    assert result.reason_code == ProactiveReasonCode.CATEGORY_DISABLED
    assert result.resolution_code == ProactiveResolutionCode.SKIP_CATEGORY_DISABLED

    morning_only = base.model_copy(
        update={
            "briefings": BriefingPolicy(
                morning_enabled=True,
                evening_enabled=False,
                consent=True,
                channel="push",
            )
        }
    )
    morning = evaluate(
        make_proposal(
            trigger="morning_briefing",
            category="briefing",
            dedup_key="briefing:m",
        ),
        morning_only,
    )
    assert morning.decision == "send"

    evening = evaluate(
        make_proposal(
            trigger="evening_briefing",
            category="briefing",
            dedup_key="briefing:e",
        ),
        morning_only,
    )
    assert evening.decision == "skip"
    assert evening.reason_code == ProactiveReasonCode.CATEGORY_DISABLED


def test_quiet_hours_defer_uses_service_timezone() -> None:
    policy = make_policy(category_channel="push")
    quiet = QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    notification_policy = NotificationPolicy(quiet_hours=quiet)
    inside_seoul = datetime(2026, 12, 26, 14, 30, tzinfo=UTC)  # 23:30 KST

    result = evaluate(
        make_proposal(due_at=inside_seoul - timedelta(minutes=1)),
        policy,
        notification_policy=notification_policy,
        now=inside_seoul,
        timezone="Asia/Seoul",
    )
    assert result.decision == "defer"
    assert result.reason_code == ProactiveReasonCode.QUIET_HOURS
    assert result.resolution_code == ProactiveResolutionCode.DEFER_QUIET_HOURS
    assert result.next_review_at == datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
    assert result.routing.deferred_by_quiet_hours is True

    # Inbox-only policy never pushes, so quiet hours do not defer it.
    inbox_policy = make_policy(category_channel="inbox")
    inbox_result = evaluate(
        make_proposal(due_at=inside_seoul - timedelta(minutes=1)),
        inbox_policy,
        notification_policy=notification_policy,
        now=inside_seoul,
        timezone="Asia/Seoul",
    )
    assert inbox_result.decision == "send"
    assert inbox_result.effective_channel == "inbox"


def test_quiet_hours_defer_accepts_live_timezone_provider() -> None:
    policy = make_policy(category_channel="push")
    quiet = QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    notification_policy = NotificationPolicy(quiet_hours=quiet)
    inside_seoul = datetime(2026, 12, 26, 14, 30, tzinfo=UTC)  # 23:30 KST / 09:30 EST
    zone = ["Asia/Seoul"]

    def provider() -> str:
        return zone[0]

    proposal = make_proposal(due_at=inside_seoul - timedelta(minutes=1))

    deferred = evaluate(
        proposal,
        policy,
        notification_policy=notification_policy,
        now=inside_seoul,
        timezone=provider,
    )
    assert deferred.decision == "defer"
    assert deferred.reason_code == ProactiveReasonCode.QUIET_HOURS
    assert deferred.resolution_code == ProactiveResolutionCode.DEFER_QUIET_HOURS
    assert deferred.next_review_at == datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
    assert deferred.routing.deferred_by_quiet_hours is True

    zone[0] = "America/New_York"

    sent = evaluate(
        proposal,
        policy,
        notification_policy=notification_policy,
        now=inside_seoul,
        timezone=provider,
    )
    assert sent.decision == "send"
    assert sent.effective_channel == "push"
    assert sent.routing.deferred_by_quiet_hours is False

    revalidated = revalidate_proactive_delivery(
        proposal,
        policy=policy,
        notification_policy=notification_policy,
        now=inside_seoul,
        timezone=provider,
        recent_activity=RecentActivity(),
        daily_count=0,
        category_count=0,
    )
    assert revalidated.decision == "send"


def test_recent_activity_suppresses_greeting_but_not_briefing() -> None:
    policy = make_policy()
    activity = RecentActivity(interactions=1, last_at=NOW - timedelta(minutes=5))

    greeting = evaluate(make_proposal(), policy, recent_activity=activity)
    assert greeting.decision == "skip"
    assert greeting.reason_code == ProactiveReasonCode.RECENT_ACTIVITY
    assert greeting.resolution_code == ProactiveResolutionCode.SKIP_RECENT_ACTIVITY

    briefing = evaluate(
        make_proposal(
            trigger="morning_briefing",
            category="briefing",
            dedup_key="briefing:2026-12-26",
        ),
        policy,
        recent_activity=activity,
    )
    assert briefing.decision == "send"


def test_cooldown_limits_repeated_delivery() -> None:
    policy = make_policy(greeting_cooldown=60)
    recent = evaluate(
        make_proposal(),
        policy,
        last_delivered_at=NOW - timedelta(minutes=30),
    )
    assert recent.decision == "skip"
    assert recent.reason_code == ProactiveReasonCode.COOLDOWN_ACTIVE
    assert recent.resolution_code == ProactiveResolutionCode.SKIP_COOLDOWN

    expired = evaluate(
        make_proposal(),
        policy,
        last_delivered_at=NOW - timedelta(minutes=61),
    )
    assert expired.decision == "send"

    no_cooldown = make_policy(greeting_cooldown=0)
    allowed = evaluate(
        make_proposal(),
        no_cooldown,
        last_delivered_at=NOW - timedelta(seconds=1),
    )
    assert allowed.decision == "send"


def test_duplicate_blocks() -> None:
    result = evaluate(make_proposal(), make_policy(), duplicate=True)
    assert result.decision == "skip"
    assert result.reason_code == ProactiveReasonCode.DUPLICATE
    assert result.resolution_code == ProactiveResolutionCode.SKIP_DUPLICATE


def test_daily_and_category_caps_block() -> None:
    policy = make_policy(daily_cap=5, greeting_daily_cap=1)

    category_capped = evaluate(
        make_proposal(),
        policy,
        daily_count=1,
        category_count=1,
    )
    assert category_capped.decision == "skip"
    assert category_capped.reason_code == ProactiveReasonCode.CAP_REACHED
    assert category_capped.resolution_code == ProactiveResolutionCode.SKIP_CAP

    daily_capped = evaluate(
        make_proposal(),
        policy,
        daily_count=5,
        category_count=0,
    )
    assert daily_capped.decision == "skip"
    assert daily_capped.reason_code == ProactiveReasonCode.CAP_REACHED
    assert daily_capped.resolution_code == ProactiveResolutionCode.SKIP_CAP

    zero_cap = make_policy(daily_cap=0)
    blocked = evaluate(make_proposal(), zero_cap)
    assert blocked.decision == "skip"
    assert blocked.resolution_code == ProactiveResolutionCode.SKIP_CAP


def test_channel_policy_downgrades_and_never_promotes() -> None:
    inbox_policy = make_policy(category_channel="inbox")
    result = evaluate(make_proposal(channel="push"), inbox_policy)
    assert result.decision == "send"
    assert result.effective_channel == "inbox"
    assert result.routing.channels == ("inbox",)
    assert result.routing.push_allowed is False
    assert result.routing.deferred_by_quiet_hours is False

    # LOW severity is not push-routable by default, so push downgrades to inbox.
    push_policy = make_policy(category_channel="push")
    low = evaluate(make_proposal(severity="LOW"), push_policy)
    assert low.decision == "send"
    assert low.effective_channel == "inbox"
    assert low.routing.push_allowed is False

    # Push policy with inbox proposal stays inbox.
    inbox_proposal = evaluate(make_proposal(channel="inbox"), push_policy)
    assert inbox_proposal.decision == "send"
    assert inbox_proposal.effective_channel == "inbox"


def test_high_and_critical_proactive_severity_rejected() -> None:
    for forbidden in ("HIGH", "CRITICAL"):
        with pytest.raises(ValidationError):
            make_proposal(severity=forbidden)


def test_proposal_cross_field_validation() -> None:
    with pytest.raises(ValidationError):
        make_proposal(content="   ")
    with pytest.raises(ValidationError):
        make_proposal(next_review_at=NOW + timedelta(minutes=5))
    with pytest.raises(ValidationError):
        make_proposal(
            decision="defer",
            severity=None,
            channel=None,
            content=None,
            next_review_at=None,
        )
    with pytest.raises(ValidationError):
        make_proposal(
            decision="defer",
            severity=None,
            channel=None,
            content=None,
            next_review_at=NOW + timedelta(minutes=5),
            candidate_job="job-1",
        )
    with pytest.raises(ValidationError):
        make_proposal(
            decision="skip",
            severity=None,
            channel=None,
            content=None,
            candidate_job="job-1",
        )


def test_proposal_skip_and_defer_validation() -> None:
    policy = make_policy()
    skip = evaluate(
        make_proposal(
            decision="skip",
            severity=None,
            channel=None,
            content=None,
            reason_code="no_content",
        ),
        policy,
    )
    assert skip.decision == "skip"
    assert skip.reason_code == ProactiveReasonCode.NO_CONTENT
    assert skip.resolution_code == ProactiveResolutionCode.SKIP_NO_CONTENT

    stale_defer = evaluate(
        make_proposal(
            decision="defer",
            severity=None,
            channel=None,
            content=None,
            next_review_at=NOW,
        ),
        policy,
    )
    assert stale_defer.decision == "skip"
    assert stale_defer.reason_code == ProactiveReasonCode.INVALID_PROPOSAL
    assert stale_defer.resolution_code == ProactiveResolutionCode.SKIP_INVALID

    review_at = NOW + timedelta(minutes=30)
    future_defer = evaluate(
        make_proposal(
            decision="defer",
            severity=None,
            channel=None,
            content=None,
            next_review_at=review_at,
        ),
        policy,
    )
    assert future_defer.decision == "defer"
    assert future_defer.resolution_code == ProactiveResolutionCode.DEFER_NEXT_REVIEW
    assert future_defer.next_review_at == review_at


def test_revalidate_matches_evaluate_rules() -> None:
    policy = make_policy()
    proposal = make_proposal()
    first = evaluate(proposal, policy)
    second = revalidate_proactive_delivery(
        proposal,
        policy=policy,
        notification_policy=NotificationPolicy(),
        now=NOW,
        timezone=None,
        recent_activity=RecentActivity(),
        daily_count=0,
        category_count=0,
    )
    assert second == first

    stopped = make_policy(enabled=False)
    revalidated = revalidate_proactive_delivery(
        proposal,
        policy=stopped,
        notification_policy=NotificationPolicy(),
        now=NOW,
        timezone=None,
        recent_activity=RecentActivity(),
        daily_count=0,
        category_count=0,
    )
    assert revalidated.decision == "skip"
    assert revalidated.resolution_code == ProactiveResolutionCode.SKIP_USER_STOPPED
