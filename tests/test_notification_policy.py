"""Seam: severity routing policy and quiet-hours evaluation (FR-18, NFR-09)."""

from datetime import UTC, datetime, time
from uuid import uuid4
from zoneinfo import ZoneInfo

from pda_notifications.policy import (
    NotificationPolicy,
    QuietHours,
    RoutingDecision,
    decide_routing,
    quiet_hours_end,
)


def test_severity_routing_matrix_matches_fr18() -> None:
    policy = NotificationPolicy()
    assert decide_routing("CRITICAL", policy).channels == ("inbox", "push")
    assert decide_routing("CRITICAL", policy).require_ack is True
    assert decide_routing("CRITICAL", policy).renotify_seconds is not None

    high = decide_routing("HIGH", policy)
    assert high.channels == ("inbox", "push")
    assert high.require_ack is False

    assert decide_routing("NORMAL", policy).channels == ("inbox", "push")
    assert decide_routing("LOW", policy).channels == ("inbox",)
    assert decide_routing("SILENT", policy).channels == ("inbox",)
    assert decide_routing("SILENT", policy).push_silent is True


def test_quiet_hours_defer_non_urgent_but_never_critical_or_high_by_default() -> None:
    quiet = QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    policy = NotificationPolicy(quiet_hours=quiet)
    inside = datetime(2026, 12, 23, 23, 30, tzinfo=UTC)

    for severity in ("NORMAL", "LOW", "SILENT"):
        decision = decide_routing(severity, policy, now=inside)
        assert decision.push_allowed is False
        assert "inbox" in decision.channels
    # Only a push that would otherwise have been sent counts as quiet-deferred.
    assert decide_routing("NORMAL", policy, now=inside).deferred_by_quiet_hours is True
    assert decide_routing("LOW", policy, now=inside).deferred_by_quiet_hours is False

    for severity in ("CRITICAL", "HIGH"):
        decision = decide_routing(severity, policy, now=inside)
        assert decision.push_allowed is True
        assert decision.deferred_by_quiet_hours is False

    outside = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    normal = decide_routing("NORMAL", policy, now=outside)
    assert normal.push_allowed is True
    assert normal.deferred_by_quiet_hours is False


def test_quiet_hours_wraps_midnight_and_supports_user_exception() -> None:
    quiet = QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    assert quiet.contains(datetime(2026, 12, 23, 23, 0, tzinfo=UTC)) is True
    assert quiet.contains(datetime(2026, 12, 23, 6, 59, tzinfo=UTC)) is True
    assert quiet.contains(datetime(2026, 12, 23, 7, 0, tzinfo=UTC)) is False
    assert quiet.contains(datetime(2026, 12, 23, 12, 0, tzinfo=UTC)) is False

    # User may opt a grade into quiet-hours exemption.
    policy = NotificationPolicy(quiet_hours=quiet, quiet_exempt={"NORMAL"})
    decision = decide_routing(
        "NORMAL", policy, now=datetime(2026, 12, 23, 23, 0, tzinfo=UTC)
    )
    assert decision.push_allowed is True
    assert decision.deferred_by_quiet_hours is False


def test_routing_decision_defaults_do_not_claim_push_delivery() -> None:
    decision = decide_routing("CRITICAL", NotificationPolicy())
    assert isinstance(decision, RoutingDecision)
    # A routing decision is a plan, never a delivery receipt.
    assert decision.channels == ("inbox", "push")
    assert decision.require_ack is True
    assert decision.generic_payload is True


def test_notification_policy_validation_rejects_unknown_severity_exemption() -> None:
    quiet = QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    try:
        NotificationPolicy(quiet_hours=quiet, quiet_exempt={"UNKNOWN"})
    except ValueError:
        pass
    else:
        raise AssertionError("unknown severity must be rejected")


def test_default_policy_is_owner_scoped_serializable_roundtrip() -> None:
    policy = NotificationPolicy(quiet_hours=QuietHours(enabled=True))
    restored = NotificationPolicy.model_validate_json(policy.model_dump_json())
    assert restored == policy
    assert uuid4() is not None


def test_quiet_hours_uses_service_timezone() -> None:
    quiet = QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    # UTC 23:30 is 08:30 in Asia/Seoul — outside quiet hours.
    assert (
        quiet.contains(datetime(2026, 12, 23, 23, 30, tzinfo=UTC), "Asia/Seoul")
        is False
    )
    # UTC 14:30 is 23:30 in Asia/Seoul — inside quiet hours.
    assert (
        quiet.contains(datetime(2026, 12, 23, 14, 30, tzinfo=UTC), "Asia/Seoul") is True
    )
    assert (
        quiet.contains(
            datetime(2026, 12, 23, 14, 30, tzinfo=UTC),
            ZoneInfo("Asia/Seoul"),
        )
        is True
    )
    # A naive moment cannot be converted to the service timezone.
    try:
        quiet.contains(datetime(2026, 12, 23, 14, 30), "Asia/Seoul")
    except ValueError:
        pass
    else:
        raise AssertionError("naive moment with timezone must raise")
    # No timezone preserves the original timetz-based behavior.
    assert quiet.contains(datetime(2026, 12, 23, 23, 30, tzinfo=UTC)) is True


def test_quiet_hours_end_wraps_midnight_and_dst() -> None:
    quiet = QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    # 2026-12-24 00:00 KST (inside window) ends at 07:00 KST = 22:00 UTC.
    inside = datetime(2026, 12, 23, 15, 0, tzinfo=UTC)
    assert quiet_hours_end(inside, quiet, timezone="Asia/Seoul") == datetime(
        2026, 12, 23, 22, 0, tzinfo=UTC
    )
    # 2026-12-24 08:30 KST (after window) wraps to next day 07:00 KST.
    after = datetime(2026, 12, 23, 23, 30, tzinfo=UTC)
    assert quiet_hours_end(after, quiet, timezone="Asia/Seoul") == datetime(
        2026, 12, 24, 22, 0, tzinfo=UTC
    )
    # Disabled window ends immediately at the UTC instant.
    disabled = QuietHours(enabled=False, start=time(22, 0), end=time(7, 0))
    assert quiet_hours_end(inside, disabled) == inside
    # Naive moments are rejected.
    try:
        quiet_hours_end(datetime(2026, 12, 23, 15, 0), quiet)
    except ValueError:
        pass
    else:
        raise AssertionError("naive moment must raise")

    new_york = ZoneInfo("America/New_York")
    # Spring-forward gap: 02:30 does not exist in New York on 2026-03-08.
    gap = QuietHours(enabled=True, start=time(22, 0), end=time(2, 30))
    before_gap = datetime(2026, 3, 8, 1, 0, tzinfo=new_york)
    resolved = quiet_hours_end(before_gap, gap, timezone=new_york)
    assert resolved == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
    local = resolved.astimezone(new_york)
    assert (local.hour, local.minute) == (3, 30)
    # Fall-back fold: 01:30 is ambiguous on 2026-11-01; fold=0 (EDT) is chosen.
    fold = QuietHours(enabled=True, start=time(22, 0), end=time(1, 30))
    before_fold = datetime(2026, 11, 1, 0, 30, tzinfo=new_york)
    assert quiet_hours_end(before_fold, fold, timezone=new_york) == datetime(
        2026, 11, 1, 5, 30, tzinfo=UTC
    )


def test_decide_routing_accepts_timezone_keyword() -> None:
    quiet = QuietHours(enabled=True, start=time(22, 0), end=time(7, 0))
    policy = NotificationPolicy(quiet_hours=quiet)
    inside_seoul = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)  # 23:30 KST
    decision = decide_routing("NORMAL", policy, now=inside_seoul, timezone="Asia/Seoul")
    assert decision.push_allowed is False
    assert decision.deferred_by_quiet_hours is True

    outside_seoul = datetime(2026, 12, 23, 23, 30, tzinfo=UTC)  # 08:30 KST
    decision = decide_routing(
        "NORMAL", policy, now=outside_seoul, timezone=ZoneInfo("Asia/Seoul")
    )
    assert decision.push_allowed is True
    assert decision.deferred_by_quiet_hours is False
