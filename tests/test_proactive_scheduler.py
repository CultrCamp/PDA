"""Proactive rule scheduling tests."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

from pda_scheduler import (
    PROACTIVE_DELIVERY_KIND,
    PROACTIVE_JOB_KIND,
    PROACTIVE_JOB_KINDS,
    InMemoryJobRepository,
    Priority,
    PriorityJobScheduler,
    ProactiveRuleScheduler,
    ProactiveScheduleSpec,
    RuleTrigger,
    SchedulerPolicy,
)

SEOUL = ZoneInfo("Asia/Seoul")
NEW_YORK = ZoneInfo("America/New_York")


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


def make_scheduler(clock: FakeClock) -> PriorityJobScheduler:
    return PriorityJobScheduler(
        repository=InMemoryJobRepository(),
        policy=SchedulerPolicy(),
        clock=clock,
        rng=lambda: 0.0,
    )


def test_briefing_next_due_uses_service_timezone() -> None:
    clock = FakeClock(datetime(2026, 12, 25, 22, 0, tzinfo=UTC))  # 07:00 KST Dec 26
    scheduler = make_scheduler(clock)
    rules = ProactiveRuleScheduler(scheduler, timezone=SEOUL, clock=clock)
    spec = ProactiveScheduleSpec(
        rule_id="morning-briefing",
        trigger=RuleTrigger.MORNING_BRIEFING,
        category="briefing",
        time_of_day=time(8, 0),
    )

    due = rules.next_due(spec)
    assert due == datetime(2026, 12, 25, 23, 0, tzinfo=UTC)  # 08:00 KST Dec 26
    assert due.utcoffset() == timedelta(0)

    result = rules.ensure(spec)
    assert result is not None
    assert result.created is True
    assert result.job.kind == PROACTIVE_JOB_KIND
    assert result.job.priority_base is Priority.P3
    assert result.job.due_at == due
    assert result.job.idempotency_key == f"proactive:morning-briefing:{due.isoformat()}"
    assert result.job.payload == {
        "rule_id": "morning-briefing",
        "trigger": "morning_briefing",
        "category": "briefing",
        "due_at": due.isoformat(),
        "timezone": None,
    }
    assert PROACTIVE_JOB_KINDS == frozenset(
        {PROACTIVE_JOB_KIND, PROACTIVE_DELIVERY_KIND}
    )


def test_grace_includes_recent_occurrence_but_skips_stale() -> None:
    spec = ProactiveScheduleSpec(
        rule_id="evening-briefing",
        trigger=RuleTrigger.EVENING_BRIEFING,
        category="briefing",
        time_of_day=time(20, 0),
        grace_minutes=30,
    )

    # 20:20 KST is within the 30-minute grace window.
    recent_clock = FakeClock(datetime(2026, 12, 26, 11, 20, tzinfo=UTC))
    recent_scheduler = make_scheduler(recent_clock)
    recent_rules = ProactiveRuleScheduler(
        recent_scheduler, timezone=SEOUL, clock=recent_clock
    )
    recent_due = recent_rules.next_due(spec)
    assert recent_due == datetime(2026, 12, 26, 11, 0, tzinfo=UTC)  # 20:00 KST
    recent_result = recent_rules.ensure(spec)
    assert recent_result is not None
    assert recent_result.created is True
    assert recent_result.job.due_at == recent_due
    claimed = recent_scheduler.claim("worker-1")
    assert claimed is not None
    assert claimed[0].id == recent_result.job.id

    # 20:45 KST is past the grace window: skip today's stale occurrence.
    stale_clock = FakeClock(datetime(2026, 12, 26, 11, 45, tzinfo=UTC))
    stale_scheduler = make_scheduler(stale_clock)
    stale_rules = ProactiveRuleScheduler(
        stale_scheduler, timezone=SEOUL, clock=stale_clock
    )
    stale_due = stale_rules.next_due(spec)
    assert stale_due == datetime(2026, 12, 27, 11, 0, tzinfo=UTC)  # next 20:00 KST
    stale_result = stale_rules.ensure(spec)
    assert stale_result is not None
    assert stale_result.created is True
    assert stale_result.job.due_at == stale_due
    assert stale_scheduler.claim("worker-1") is None


def test_dst_gap_moves_to_first_valid_instant() -> None:
    clock = FakeClock(datetime(2026, 3, 8, 5, 0, tzinfo=UTC))  # 00:00 EST
    scheduler = make_scheduler(clock)
    rules = ProactiveRuleScheduler(scheduler, timezone=NEW_YORK, clock=clock)
    spec = ProactiveScheduleSpec(
        rule_id="gap",
        trigger=RuleTrigger.GREETING,
        category="greeting",
        time_of_day=time(2, 30),
        grace_minutes=0,
    )

    due = rules.next_due(spec)
    # 02:30 local does not exist; the first valid instant after the gap is 03:00 EDT.
    assert due == datetime(2026, 3, 8, 7, 0, tzinfo=UTC)
    assert due.astimezone(NEW_YORK).strftime("%H:%M") == "03:00"


def test_dst_fold_picks_first_occurrence() -> None:
    clock = FakeClock(datetime(2026, 11, 1, 4, 0, tzinfo=UTC))  # 00:00 EDT
    scheduler = make_scheduler(clock)
    rules = ProactiveRuleScheduler(scheduler, timezone=NEW_YORK, clock=clock)
    spec = ProactiveScheduleSpec(
        rule_id="fold",
        trigger=RuleTrigger.GREETING,
        category="greeting",
        time_of_day=time(1, 30),
        grace_minutes=0,
    )

    due = rules.next_due(spec)
    assert due == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert due.astimezone(NEW_YORK).utcoffset() == timedelta(hours=-4)


def test_ensure_is_idempotent_for_same_occurrence() -> None:
    clock = FakeClock(datetime(2026, 12, 25, 23, 10, tzinfo=UTC))  # 08:10 KST
    scheduler = make_scheduler(clock)
    rules = ProactiveRuleScheduler(scheduler, timezone=SEOUL, clock=clock)
    spec = ProactiveScheduleSpec(
        rule_id="morning-briefing",
        trigger=RuleTrigger.MORNING_BRIEFING,
        category="briefing",
        time_of_day=time(8, 0),
        grace_minutes=60,
    )

    first = rules.ensure(spec)
    assert first is not None
    assert first.created is True
    assert first.job.due_at == datetime(2026, 12, 25, 23, 0, tzinfo=UTC)

    clock.now = datetime(2026, 12, 25, 23, 25, tzinfo=UTC)  # 08:25 KST, same occurrence
    second = rules.ensure(spec)
    assert second is not None
    assert second.created is False
    assert second.job.id == first.job.id
    assert len(scheduler.repository.list_jobs(kinds=PROACTIVE_JOB_KINDS)) == 1

    restarted_scheduler = PriorityJobScheduler(
        repository=scheduler.repository,
        policy=scheduler.policy,
        clock=clock,
        rng=lambda: 0.0,
    )
    restarted_rules = ProactiveRuleScheduler(
        restarted_scheduler, timezone=SEOUL, clock=clock
    )
    third = restarted_rules.ensure(spec)
    assert third is not None
    assert third.created is False
    assert third.job.id == first.job.id
    assert len(scheduler.repository.list_jobs(kinds=PROACTIVE_JOB_KINDS)) == 1


def test_disabled_spec_skipped() -> None:
    clock = FakeClock(datetime(2026, 12, 25, 23, 10, tzinfo=UTC))
    scheduler = make_scheduler(clock)
    rules = ProactiveRuleScheduler(scheduler, timezone=SEOUL, clock=clock)
    spec = ProactiveScheduleSpec(
        rule_id="disabled",
        trigger=RuleTrigger.SUGGESTION,
        category="suggestion",
        time_of_day=time(8, 0),
        enabled=False,
    )

    assert rules.ensure(spec) is None
    assert scheduler.repository.list_jobs() == []
    assert rules.ensure_all([spec]) == []


def test_spec_timezone_override() -> None:
    clock = FakeClock(datetime(2026, 12, 25, 22, 0, tzinfo=UTC))  # 07:00 KST
    scheduler = make_scheduler(clock)
    rules = ProactiveRuleScheduler(scheduler, timezone=UTC, clock=clock)
    spec = ProactiveScheduleSpec(
        rule_id="seoul-briefing",
        trigger=RuleTrigger.MORNING_BRIEFING,
        category="briefing",
        time_of_day=time(8, 0),
        timezone="Asia/Seoul",
    )

    assert rules.next_due(spec) == datetime(2026, 12, 25, 23, 0, tzinfo=UTC)

    service_tz_spec = ProactiveScheduleSpec(
        rule_id="utc-briefing",
        trigger=RuleTrigger.MORNING_BRIEFING,
        category="briefing",
        time_of_day=time(8, 0),
    )
    assert rules.next_due(service_tz_spec) == datetime(2026, 12, 26, 8, 0, tzinfo=UTC)


def test_rule_scheduler_uses_live_timezone_provider() -> None:
    clock = FakeClock(datetime(2026, 12, 25, 22, 0, tzinfo=UTC))
    scheduler = make_scheduler(clock)
    zone = ["Asia/Seoul"]

    def provider() -> ZoneInfo:
        return ZoneInfo(zone[0])

    rules = ProactiveRuleScheduler(scheduler, timezone=provider, clock=clock)
    spec = ProactiveScheduleSpec(
        rule_id="morning-briefing",
        trigger=RuleTrigger.MORNING_BRIEFING,
        category="briefing",
        time_of_day=time(8, 0),
    )

    # 07:00 KST Dec 26 -> next 08:00 KST is 23:00 UTC Dec 25.
    assert rules.next_due(spec) == datetime(2026, 12, 25, 23, 0, tzinfo=UTC)

    zone[0] = "America/New_York"
    # 17:00 EST Dec 25 -> next 08:00 EST is 13:00 UTC Dec 26.
    assert rules.next_due(spec) == datetime(2026, 12, 26, 13, 0, tzinfo=UTC)

    result = rules.ensure(spec)
    assert result is not None
    assert result.created is True
    assert result.job.due_at == datetime(2026, 12, 26, 13, 0, tzinfo=UTC)

    override = ProactiveScheduleSpec(
        rule_id="seoul-override",
        trigger=RuleTrigger.MORNING_BRIEFING,
        category="briefing",
        time_of_day=time(8, 0),
        timezone="Asia/Seoul",
    )
    assert rules.next_due(override) == datetime(2026, 12, 25, 23, 0, tzinfo=UTC)

    with pytest.raises(TypeError):
        ProactiveRuleScheduler(
            scheduler,
            timezone=cast(Any, "Asia/Seoul"),
            clock=clock,
        )


def test_interval_schedule_uses_anchor_and_grace() -> None:
    anchor = datetime(2026, 12, 26, 0, 0, tzinfo=UTC)
    scheduler = make_scheduler(FakeClock(anchor))
    rules = ProactiveRuleScheduler(scheduler, timezone=UTC)
    spec = ProactiveScheduleSpec(
        rule_id="interval",
        trigger=RuleTrigger.INTEREST_UPDATE,
        category="interest",
        interval_minutes=15,
        anchor_at=anchor,
        grace_minutes=5,
    )

    assert rules.next_due(spec, now=anchor + timedelta(minutes=4)) == anchor
    assert rules.next_due(
        spec, now=anchor + timedelta(minutes=7)
    ) == anchor + timedelta(minutes=15)
    assert rules.next_due(
        spec, now=anchor + timedelta(minutes=15)
    ) == anchor + timedelta(minutes=15)


def test_spec_validation_rules() -> None:
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id=" ",
            trigger=RuleTrigger.GREETING,
            category="greeting",
            time_of_day=time(8, 0),
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r",
            trigger=RuleTrigger.GREETING,
            category="",
            time_of_day=time(8, 0),
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r", trigger=RuleTrigger.GREETING, category="greeting"
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r",
            trigger=RuleTrigger.GREETING,
            category="greeting",
            time_of_day=time(8, 0),
            interval_minutes=5,
            anchor_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r",
            trigger=RuleTrigger.GREETING,
            category="greeting",
            interval_minutes=5,
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r",
            trigger=RuleTrigger.GREETING,
            category="greeting",
            interval_minutes=5,
            anchor_at=datetime(2026, 1, 1),
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r",
            trigger=RuleTrigger.GREETING,
            category="greeting",
            interval_minutes=0,
            anchor_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r",
            trigger=RuleTrigger.GREETING,
            category="greeting",
            time_of_day=time(8, 0),
            weekdays=frozenset(),
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r",
            trigger=RuleTrigger.GREETING,
            category="greeting",
            time_of_day=time(8, 0),
            weekdays=frozenset({7}),
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r",
            trigger=RuleTrigger.GREETING,
            category="greeting",
            time_of_day=time(8, 0),
            timezone="Not/AZone",
        )
    with pytest.raises(ValueError):
        ProactiveScheduleSpec(
            rule_id="r",
            trigger=RuleTrigger.GREETING,
            category="greeting",
            time_of_day=time(8, 0),
            grace_minutes=-1,
        )
