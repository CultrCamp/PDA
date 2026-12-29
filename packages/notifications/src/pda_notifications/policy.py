"""Severity routing policy and quiet-hours evaluation (FR-18, NFR-09).

A routing decision is a plan, never a delivery receipt. Delivery success is
recorded only after the push service returns a 2xx response.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

type Severity = Literal["CRITICAL", "HIGH", "NORMAL", "LOW", "SILENT"]
type Channel = Literal["inbox", "push"]
type TimezoneProvider = Callable[[], tzinfo | str | None]
type TimezoneSource = tzinfo | str | TimezoneProvider | None

SEVERITIES: tuple[Severity, ...] = ("CRITICAL", "HIGH", "NORMAL", "LOW", "SILENT")

# FR-18: CRITICAL 즉시 전달·확인 요청·미확인 재알림, HIGH 즉시 전달,
# NORMAL Push+Inbox, LOW Inbox 중심, SILENT Inbox만.
_ROUTING: dict[Severity, tuple[tuple[Channel, ...], bool, bool, int | None]] = {
    "CRITICAL": (("inbox", "push"), True, False, 300),
    "HIGH": (("inbox", "push"), False, False, None),
    "NORMAL": (("inbox", "push"), False, False, None),
    "LOW": (("inbox",), False, False, None),
    "SILENT": (("inbox",), False, True, None),
}

# Default quiet-hours exemptions: urgent grades bypass quiet hours.
_DEFAULT_QUIET_EXEMPT: frozenset[Severity] = frozenset({"CRITICAL", "HIGH"})


def resolve_tz(timezone: TimezoneSource) -> tzinfo | None:
    if timezone is None:
        return None
    if isinstance(timezone, str):
        return ZoneInfo(timezone)
    if isinstance(timezone, tzinfo):
        return timezone
    return resolve_tz(timezone())


# Backwards-compatible private alias for existing callers.
_resolve_tz = resolve_tz


class QuietHours(BaseModel):
    """Local-time quiet window; supports wrap-around (e.g. 22:00–07:00)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    start: time = time(22, 0)
    end: time = time(7, 0)

    def contains(self, moment: datetime, timezone: TimezoneSource = None) -> bool:
        if not self.enabled:
            return False
        if self.start == self.end:
            return False
        tz = resolve_tz(timezone)
        if tz is None:
            current = moment.timetz().replace(tzinfo=None)
        else:
            if moment.tzinfo is None:
                raise ValueError("moment must be timezone-aware when timezone is set")
            current = moment.astimezone(tz).time()
        if self.start < self.end:
            return self.start <= current < self.end
        return current >= self.start or current < self.end


def quiet_hours_end(
    moment: datetime,
    quiet_hours: QuietHours,
    *,
    timezone: TimezoneSource = None,
) -> datetime:
    """Return the UTC instant at which the current quiet window ends."""
    if moment.tzinfo is None:
        raise ValueError("moment must be timezone-aware")
    instant = moment.astimezone(UTC)
    if not quiet_hours.enabled or quiet_hours.start == quiet_hours.end:
        return instant
    tz = resolve_tz(timezone) or moment.tzinfo
    local_date = moment.astimezone(tz).date()
    for offset in range(3):
        day = local_date + timedelta(days=offset)
        candidate = datetime.combine(day, quiet_hours.end, tzinfo=tz)
        # ZoneInfo round-trip normalizes a DST gap to its first valid instant;
        # fold defaults to 0, selecting the earlier fall-back occurrence.
        candidate_utc = candidate.astimezone(UTC).astimezone(tz).astimezone(UTC)
        if candidate_utc > instant:
            return candidate_utc
    raise RuntimeError("no valid quiet-hours end found")


class NotificationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    quiet_hours: QuietHours = Field(default_factory=QuietHours)
    quiet_exempt: frozenset[Severity] = Field(
        default_factory=lambda: _DEFAULT_QUIET_EXEMPT
    )
    renotify_seconds: int = Field(default=300, ge=30, le=86400)
    renotify_limit: int = Field(default=3, ge=0, le=20)
    # LOW/SILENT never push unless the owner opts in via this set.
    push_opt_in: frozenset[Severity] = frozenset()

    @field_validator("quiet_exempt", "push_opt_in", mode="before")
    @classmethod
    def _validate_severities(cls, value: object) -> frozenset[str]:
        if value is None:
            return frozenset()
        if isinstance(value, str):
            items: frozenset[str] = frozenset({value})
        elif isinstance(value, (list, tuple, set, frozenset)):
            items = frozenset(str(item) for item in value)
        else:
            raise TypeError("severity list must be a collection of severity names")
        unknown = items - set(SEVERITIES)
        if unknown:
            raise ValueError(f"unknown severity: {sorted(unknown)}")
        return items


class RoutingDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    severity: Severity
    channels: tuple[Channel, ...]
    require_ack: bool
    push_silent: bool
    push_allowed: bool
    deferred_by_quiet_hours: bool
    generic_payload: bool = True
    renotify_seconds: int | None = None


def decide_routing(
    severity: Severity,
    policy: NotificationPolicy,
    *,
    now: datetime | None = None,
    timezone: TimezoneSource = None,
) -> RoutingDecision:
    if severity not in _ROUTING:
        raise ValueError(f"unknown severity: {severity}")
    channels, require_ack, push_silent, default_renotify = _ROUTING[severity]
    exempt = severity in policy.quiet_exempt
    in_quiet = (
        now is not None
        and policy.quiet_hours.enabled
        and policy.quiet_hours.contains(now, timezone)
        and not exempt
    )
    wants_push = "push" in channels or severity in policy.push_opt_in
    push_allowed = wants_push and not in_quiet
    resolved: tuple[Channel, ...] = (
        ("inbox", "push")
        if push_allowed
        else tuple(channel for channel in channels if channel != "push")
    )
    if "inbox" not in resolved:
        resolved = ("inbox", *resolved)
    renotify = None
    if require_ack:
        renotify = min(
            policy.renotify_seconds,
            default_renotify or policy.renotify_seconds,
        )
    return RoutingDecision(
        severity=severity,
        channels=resolved,
        require_ack=require_ack,
        push_silent=push_silent,
        push_allowed=push_allowed,
        deferred_by_quiet_hours=in_quiet and wants_push,
        generic_payload=True,
        renotify_seconds=renotify,
    )
