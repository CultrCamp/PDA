"""Structured operational events for the notification pipeline (LOG-39, §16).

Events are emitted through ``pda_logging`` with component ``"notification"``.
The active trace context is attached automatically by ``pda_logging``, so
``trace_id`` and ``job_id`` bound by the caller propagate to every event
without being passed explicitly.

Privacy contract: recipient addresses, push endpoint URLs, notification
payloads, summaries, dedup keys, source references, device identifiers and
destination references are never placed in event messages, reasons or fields.
Only allow-listed enums, UUID identifiers, booleans, counts and safe reason
codes are logged.

Events and fields
-----------------
- ``notification.dedup.evaluated``: ``notification_id``, ``severity``,
  ``created``, ``duplicate``.
- ``notification.dedup.suppressed``: ``notification_id``, ``severity``,
  ``duplicate``; outcome ``skipped``, reason ``duplicate``.
- ``notification.dnd.suppressed``: ``severity``, optional ``notification_id``
  and ``channel``; outcome ``skipped``, reason ``quiet_hours``.
- ``notification.channel.selected``: ``severity``, ``direct``, ``fallback``,
  ``push_allowed``, ``suppressed_by_quiet_hours``, optional
  ``notification_id``.
- ``notification.delivery.finished`` / ``notification.delivery.failed``:
  ``notification_id``, ``channel``, ``delivery_status``, ``attempt``,
  ``is_retry``, ``delivery_mode`` (``new`` | ``retry``).
- ``notification.ack.recorded``: ``notification_id``, ``action``
  (``read`` | ``ack``), ``status``.
- ``notification.subscription.disabled``: ``subscription_id``, ``disabled``,
  optional ``status_code``; reason ``gone`` | ``not_found``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from uuid import UUID

from pda_logging import LogLevel, get_logger

_LOGGER = get_logger("notification")

_SAFE_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SAFE_SEVERITIES = frozenset({"CRITICAL", "HIGH", "NORMAL", "LOW", "SILENT"})
_SAFE_CHANNELS = frozenset({"inbox", "push", "smtp", "webhook", "mqtt"})
_SAFE_STATUSES = frozenset({"unread", "read", "acked"})
_SAFE_DELIVERY_STATUSES = frozenset(
    {"pending", "sent", "failed", "timeout", "rejected", "deferred", "unknown"}
)
_SAFE_OUTCOMES = frozenset(
    {"ok", "denied", "failed", "cancelled", "unknown", "skipped"}
)


def _safe_token(value: str | None, default: str) -> str:
    if isinstance(value, str) and _SAFE_TOKEN_RE.match(value):
        return value
    return default


def _safe_severity(value: str) -> str:
    return value if value in _SAFE_SEVERITIES else "SILENT"


def _safe_channel(value: str) -> str:
    return value if value in _SAFE_CHANNELS else "unknown"


def _safe_channels(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value in _SAFE_CHANNELS and value not in result:
            result.append(value)
    return result


def _safe_status(value: str) -> str:
    return value if value in _SAFE_STATUSES else "unknown"


def _safe_delivery_status(value: str) -> str:
    return value if value in _SAFE_DELIVERY_STATUSES else "unknown"


def _safe_outcome(value: str, default: str = "failed") -> str:
    return value if value in _SAFE_OUTCOMES else default


def emit_dedup_evaluated(
    *,
    notification_id: UUID,
    severity: str,
    created: bool,
) -> None:
    """Record a dedup decision; the notification id is the existing/new row."""

    _LOGGER.emit(
        "notification.dedup.evaluated",
        message="notification dedup evaluated",
        outcome="ok",
        fields={
            "notification_id": str(notification_id),
            "severity": _safe_severity(severity),
            "created": bool(created),
            "duplicate": not created,
        },
    )


def emit_dedup_suppressed(
    *,
    notification_id: UUID,
    severity: str,
) -> None:
    """Record a notification create suppressed by an existing dedup key."""

    _LOGGER.emit(
        "notification.dedup.suppressed",
        message="notification deduplicated",
        outcome="skipped",
        reason="duplicate",
        fields={
            "notification_id": str(notification_id),
            "severity": _safe_severity(severity),
            "duplicate": True,
        },
    )


def emit_dnd_suppressed(
    *,
    severity: str,
    notification_id: UUID | None = None,
    channel: str | None = None,
    reason: str = "quiet_hours",
) -> None:
    """Record delivery suppression by quiet hours / do-not-disturb."""

    safe_reason = _safe_token(reason, "quiet_hours")
    fields: dict[str, object] = {
        "severity": _safe_severity(severity),
        "reason": safe_reason,
    }
    if notification_id is not None:
        fields["notification_id"] = str(notification_id)
    if channel is not None:
        fields["channel"] = _safe_channel(channel)
    _LOGGER.emit(
        "notification.dnd.suppressed",
        message="notification suppressed by quiet hours",
        outcome="skipped",
        reason=safe_reason,
        fields=fields,
    )


def emit_channel_selected(
    *,
    severity: str,
    direct: Iterable[str],
    fallback: Iterable[str],
    push_allowed: bool,
    suppressed_by_quiet_hours: bool,
    notification_id: UUID | None = None,
) -> None:
    """Record the planned channel selection for a notification severity."""

    fields: dict[str, object] = {
        "severity": _safe_severity(severity),
        "direct": _safe_channels(direct),
        "fallback": _safe_channels(fallback),
        "push_allowed": bool(push_allowed),
        "suppressed_by_quiet_hours": bool(suppressed_by_quiet_hours),
    }
    if notification_id is not None:
        fields["notification_id"] = str(notification_id)
    _LOGGER.emit(
        "notification.channel.selected",
        message="notification channel selected",
        outcome="ok",
        reason="quiet_hours" if suppressed_by_quiet_hours else None,
        fields=fields,
    )


def _emit_delivery(
    *,
    event: str,
    level: LogLevel,
    message: str,
    notification_id: UUID,
    channel: str,
    status: str,
    attempt: int,
    outcome: str,
    reason: str | None,
) -> None:
    safe_attempt = max(0, int(attempt))
    is_retry = safe_attempt > 1
    fields: dict[str, object] = {
        "notification_id": str(notification_id),
        "channel": _safe_channel(channel),
        "delivery_status": _safe_delivery_status(status),
        "attempt": safe_attempt,
        "is_retry": is_retry,
        "delivery_mode": "retry" if is_retry else "new",
    }
    safe_reason = (
        None if reason is None else _safe_token(reason, "delivery_failed")
    )
    _LOGGER.emit(
        event,
        level=level,
        message=message,
        outcome=_safe_outcome(outcome),
        reason=safe_reason,
        fields=fields,
    )


def emit_delivery_finished(
    *,
    notification_id: UUID,
    channel: str,
    status: str,
    attempt: int,
    outcome: str = "ok",
    reason: str | None = None,
) -> None:
    """Record a completed delivery attempt (sent or skipped)."""

    _emit_delivery(
        event="notification.delivery.finished",
        level=LogLevel.INFO,
        message="notification delivery finished",
        notification_id=notification_id,
        channel=channel,
        status=status,
        attempt=attempt,
        outcome=outcome,
        reason=reason,
    )


def emit_delivery_failed(
    *,
    notification_id: UUID,
    channel: str,
    status: str,
    attempt: int,
    outcome: str = "failed",
    reason: str | None = None,
) -> None:
    """Record a failed, timed-out, rejected, unknown or retry-wait attempt."""

    _emit_delivery(
        event="notification.delivery.failed",
        level=LogLevel.WARNING,
        message="notification delivery failed",
        notification_id=notification_id,
        channel=channel,
        status=status,
        attempt=attempt,
        outcome=outcome,
        reason=reason,
    )


def emit_ack_recorded(
    *,
    notification_id: UUID,
    action: str,
    status: str,
) -> None:
    """Record an inbox read or explicit ACK."""

    safe_action = action if action in {"read", "ack"} else "ack"
    _LOGGER.emit(
        "notification.ack.recorded",
        message="notification read/ack recorded",
        outcome="ok",
        fields={
            "notification_id": str(notification_id),
            "action": safe_action,
            "status": _safe_status(status),
        },
    )


def emit_subscription_disabled(
    *,
    subscription_id: UUID,
    reason: str | None,
    status_code: int | None = None,
) -> None:
    """Record permanent push subscription deactivation (never the endpoint)."""

    fields: dict[str, object] = {
        "subscription_id": str(subscription_id),
        "disabled": True,
    }
    if (
        status_code is not None
        and isinstance(status_code, int)
        and not isinstance(status_code, bool)
    ):
        fields["status_code"] = status_code
    _LOGGER.emit(
        "notification.subscription.disabled",
        message="push subscription disabled",
        outcome="ok",
        reason=_safe_token(reason, "gone"),
        fields=fields,
    )


__all__ = [
    "emit_ack_recorded",
    "emit_channel_selected",
    "emit_dedup_evaluated",
    "emit_dedup_suppressed",
    "emit_delivery_failed",
    "emit_delivery_finished",
    "emit_dnd_suppressed",
    "emit_subscription_disabled",
]
