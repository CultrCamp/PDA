"""Proactive rule scheduling on top of the priority job scheduler."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pda_scheduler.model import EnqueueResult, NewJob, Priority
from pda_scheduler.scheduler import PriorityJobScheduler

PROACTIVE_JOB_KIND = "proactive"
PROACTIVE_DELIVERY_KIND = "proactive_delivery"
PROACTIVE_JOB_KINDS = frozenset({PROACTIVE_JOB_KIND, PROACTIVE_DELIVERY_KIND})

type ProactiveTimezone = tzinfo | Callable[[], tzinfo]


class RuleTrigger(StrEnum):
    MORNING_BRIEFING = "morning_briefing"
    EVENING_BRIEFING = "evening_briefing"
    SCHEDULE_REMINDER = "schedule_reminder"
    INTEREST_UPDATE = "interest_update"
    GREETING = "greeting"
    SUGGESTION = "suggestion"


@dataclass(frozen=True, slots=True)
class ProactiveScheduleSpec:
    rule_id: str
    trigger: RuleTrigger
    category: str
    time_of_day: time | None = None
    weekdays: frozenset[int] = frozenset(range(7))
    interval_minutes: int | None = None
    anchor_at: datetime | None = None
    timezone: str | None = None
    grace_minutes: int = 60
    enabled: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.rule_id, str) or not self.rule_id.strip():
            raise ValueError("rule_id must be a non-empty string")
        if not isinstance(self.category, str) or not self.category.strip():
            raise ValueError("category must be a non-empty string")
        if not isinstance(self.trigger, RuleTrigger):
            try:
                object.__setattr__(self, "trigger", RuleTrigger(self.trigger))
            except (TypeError, ValueError) as error:
                raise ValueError(f"unknown rule trigger: {self.trigger!r}") from error
        if self.time_of_day is not None:
            if not isinstance(self.time_of_day, time):
                raise ValueError("time_of_day must be a time")
            if self.time_of_day.tzinfo is not None:
                raise ValueError("time_of_day must be a naive time")
        if (self.time_of_day is None) == (self.interval_minutes is None):
            raise ValueError(
                "exactly one of time_of_day or interval_minutes is required"
            )
        if self.interval_minutes is not None:
            if type(self.interval_minutes) is not int or self.interval_minutes < 1:
                raise ValueError("interval_minutes must be an integer >= 1")
            if (
                not isinstance(self.anchor_at, datetime)
                or self.anchor_at.tzinfo is None
            ):
                raise ValueError(
                    "anchor_at must be a timezone-aware datetime for interval schedules"
                )
        elif self.anchor_at is not None and (
            not isinstance(self.anchor_at, datetime) or self.anchor_at.tzinfo is None
        ):
            raise ValueError("anchor_at must be a timezone-aware datetime")
        try:
            weekdays = frozenset(self.weekdays)
        except TypeError as error:
            raise ValueError(
                "weekdays must be a collection of weekday integers"
            ) from error
        if not weekdays:
            raise ValueError("weekdays must not be empty")
        for day in weekdays:
            if type(day) is not int or not 0 <= day <= 6:
                raise ValueError("weekdays must contain integers between 0 and 6")
        object.__setattr__(self, "weekdays", weekdays)
        if self.timezone is not None:
            if not isinstance(self.timezone, str) or not self.timezone.strip():
                raise ValueError("timezone must be a non-empty string")
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise ValueError(f"unknown timezone: {self.timezone!r}") from error
        if type(self.grace_minutes) is not int or self.grace_minutes < 0:
            raise ValueError("grace_minutes must be an integer >= 0")
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a boolean")


def _first_valid_instant_after_gap(local: datetime, tz: tzinfo) -> datetime:
    """Return the transition instant where a spring-forward gap ends."""
    first = local.replace(fold=0).astimezone(UTC)
    second = local.replace(fold=1).astimezone(UTC)
    low, high = (first, second) if first <= second else (second, first)
    after_offset = high.astimezone(tz).utcoffset()
    low_seconds = int(low.timestamp())
    high_seconds = int(high.timestamp())
    while low_seconds < high_seconds:
        middle = (low_seconds + high_seconds) // 2
        offset = datetime.fromtimestamp(middle, UTC).astimezone(tz).utcoffset()
        if offset == after_offset:
            high_seconds = middle
        else:
            low_seconds = middle + 1
    return datetime.fromtimestamp(low_seconds, UTC)


def _resolve_local_occurrence(day: date, at: time, tz: tzinfo) -> datetime:
    """Resolve a local wall-clock occurrence to a UTC instant.

    Ambiguous fall-back times pick fold=0 (the first occurrence). Nonexistent
    spring-forward times round-trip through ZoneInfo and move to the first
    valid instant after the gap.
    """
    local = datetime.combine(day, at, tzinfo=tz)
    utc = local.astimezone(UTC)
    roundtrip = utc.astimezone(tz)
    if roundtrip.replace(tzinfo=None) != local.replace(tzinfo=None):
        return _first_valid_instant_after_gap(local, tz)
    return utc


class ProactiveRuleScheduler:
    """Compute due occurrences and idempotently enqueue proactive jobs."""

    def __init__(
        self,
        scheduler: PriorityJobScheduler,
        *,
        timezone: ProactiveTimezone,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(timezone, tzinfo) and not callable(timezone):
            raise TypeError("timezone must be a tzinfo or callable")
        self._scheduler = scheduler
        self._timezone = timezone
        self._clock = clock if clock is not None else scheduler.clock

    def _now(self, now: datetime | None) -> datetime:
        value = now if now is not None else self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ValueError("proactive clock must return a timezone-aware datetime")
        return value.astimezone(UTC)

    def _timezone_for(self, spec: ProactiveScheduleSpec) -> tzinfo:
        if spec.timezone is None:
            if isinstance(self._timezone, tzinfo):
                return self._timezone
            return self._timezone()
        return ZoneInfo(spec.timezone)

    def next_due(
        self, spec: ProactiveScheduleSpec, *, now: datetime | None = None
    ) -> datetime:
        resolved_now = self._now(now)
        tz = self._timezone_for(spec)
        if spec.time_of_day is not None:
            return self._next_time_of_day_due(spec, tz, resolved_now)
        return self._next_interval_due(spec, resolved_now)

    def _next_time_of_day_due(
        self, spec: ProactiveScheduleSpec, tz: tzinfo, now_utc: datetime
    ) -> datetime:
        assert spec.time_of_day is not None
        grace = timedelta(minutes=spec.grace_minutes)
        local_day = now_utc.astimezone(tz).date()
        occurrences: list[datetime] = []
        for offset in range(-8, 9):
            day = local_day + timedelta(days=offset)
            if day.weekday() not in spec.weekdays:
                continue
            occurrences.append(_resolve_local_occurrence(day, spec.time_of_day, tz))
        occurrences.sort()
        recent = [occ for occ in occurrences if occ <= now_utc]
        if recent and now_utc - recent[-1] <= grace:
            return recent[-1]
        for occurrence in occurrences:
            if occurrence > now_utc:
                return occurrence
        raise RuntimeError("no upcoming proactive occurrence found")

    def _next_interval_due(
        self, spec: ProactiveScheduleSpec, now_utc: datetime
    ) -> datetime:
        assert spec.interval_minutes is not None and spec.anchor_at is not None
        anchor = spec.anchor_at.astimezone(UTC)
        interval = timedelta(minutes=spec.interval_minutes)
        grace = timedelta(minutes=spec.grace_minutes)
        if now_utc < anchor:
            return anchor
        steps = (now_utc - anchor) // interval
        latest = anchor + steps * interval
        if now_utc - latest <= grace:
            return latest
        return latest + interval

    def ensure(
        self, spec: ProactiveScheduleSpec, *, now: datetime | None = None
    ) -> EnqueueResult | None:
        if not spec.enabled:
            return None
        resolved_now = self._now(now)
        occurrence = self.next_due(spec, now=resolved_now).astimezone(UTC)
        request = NewJob(
            kind=PROACTIVE_JOB_KIND,
            priority=Priority.P3,
            due_at=occurrence,
            idempotency_key=f"proactive:{spec.rule_id}:{occurrence.isoformat()}",
            payload={
                "rule_id": spec.rule_id,
                "trigger": spec.trigger.value,
                "category": spec.category,
                "due_at": occurrence.isoformat(),
                "timezone": spec.timezone,
            },
        )
        return self._scheduler.enqueue(request, now=resolved_now)

    def ensure_all(
        self,
        specs: Sequence[ProactiveScheduleSpec],
        *,
        now: datetime | None = None,
    ) -> list[EnqueueResult]:
        results: list[EnqueueResult] = []
        for spec in specs:
            result = self.ensure(spec, now=now)
            if result is not None:
                results.append(result)
        return results
