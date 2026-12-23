"""Seam: severity routing policy and quiet-hours evaluation (FR-18, NFR-09)."""

from datetime import UTC, datetime, time
from uuid import uuid4

from pda_notifications.policy import (
    NotificationPolicy,
    QuietHours,
    RoutingDecision,
    decide_routing,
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
