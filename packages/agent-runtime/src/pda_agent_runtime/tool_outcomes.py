"""Tool call lifecycle outcomes and structured logging (LOG-28, spec §12).

The canonical tool lifecycle has ten explicit states:

``proposed`` -> policy check -> ``denied`` | ``expired`` | ``claimed`` ->
``cancelled`` | ``skipped`` | ``succeeded`` | ``failed`` | ``timeout`` |
``unknown``.

Only the five existing ``tool_audit`` event values are written to the audit
table (``proposed``, ``claimed``, ``succeeded``, ``unknown``, ``denied``); the
finer-grained states are recorded in operational ``tool`` component events and
the ``tool.call.summary`` event. The audit table schema and constraints are
never extended here.

Invariants enforced by this module:

* ``skipped``, ``expired`` and ``cancelled`` guarantee that the tool was not
  dispatched, so no side effect occurred.
* ``timeout`` and ``unknown`` mean the effect may have occurred; automatic
  retry is forbidden. ``cancelled`` is also never retried automatically.

Operational events never include tool input arguments, tool output content,
external exception strings, or result hashes such as ``result_sha256``.

The terminal ``tool.call.summary`` event is emitted once via ``emit_once``
with the approved structured fields: ``tool_id``, ``effect_class``,
``outcome``, ``reason``, ``duration_ms``, ``validation_duration_ms``,
``execution_duration_ms``, ``policy_version``, ``attempt``, ``retry_index``,
``has_structured_content`` and ``is_error``. Missing execution identifiers are
omitted rather than fabricated, and raw tool I/O is never part of any
operational event.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum

from pda_logging import LogLevel, get_logger

__all__ = [
    "NO_AUTO_RETRY_OUTCOMES",
    "TOOL_CALL_CANCELLED_EVENT",
    "TOOL_CALL_CLAIMED_EVENT",
    "TOOL_CALL_DENIED_EVENT",
    "TOOL_CALL_EXPIRED_EVENT",
    "TOOL_CALL_FINISHED_EVENT",
    "TOOL_CALL_PROPOSED_EVENT",
    "TOOL_CALL_SKIPPED_EVENT",
    "TOOL_CALL_SUMMARY_EVENT",
    "TOOL_OUTCOME_AUDIT_STATUS",
    "TOOL_OUTCOME_EVENTS",
    "ZERO_SIDE_EFFECT_OUTCOMES",
    "ToolOutcome",
    "ToolUnknownReason",
    "emit_tool_call_cancelled",
    "emit_tool_call_claimed",
    "emit_tool_call_denied",
    "emit_tool_call_expired",
    "emit_tool_call_finished",
    "emit_tool_call_proposed",
    "emit_tool_call_skipped",
    "emit_tool_call_summary",
    "tool_effect_class",
    "tool_outcome_allows_automatic_retry",
    "tool_outcome_guarantees_no_side_effects",
    "tool_outcome_to_audit_status",
    "tool_unknown_reason_for_code",
]

_TOOL_LOGGER = get_logger("tool")

TOOL_CALL_PROPOSED_EVENT = "tool.call.proposed"
TOOL_CALL_DENIED_EVENT = "tool.call.denied"
TOOL_CALL_EXPIRED_EVENT = "tool.call.expired"
TOOL_CALL_CLAIMED_EVENT = "tool.call.claimed"
TOOL_CALL_CANCELLED_EVENT = "tool.call.cancelled"
TOOL_CALL_SKIPPED_EVENT = "tool.call.skipped"
TOOL_CALL_FINISHED_EVENT = "tool.call.finished"
TOOL_CALL_SUMMARY_EVENT = "tool.call.summary"

_SAFE_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
# Permission filter versions use forms like ``v1:<16hex>``, so ``:`` is allowed.
_SAFE_FILTER_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_MAX_IDENTIFIER_LENGTH = 512

_READ_EFFECTS = frozenset(
    {
        "server_read",
        "knowledge_read",
        "web_search",
        "weather_read",
        "email_read",
        "calendar_read",
        "task_read",
        "document_read",
        "smart_home_read",
    }
)
_WRITE_EFFECTS = frozenset(
    {
        "server_write",
        "email_write",
        "email_delete",
        "email_move",
        "payment",
        "shell",
        "docker_socket",
        "calendar_write",
        "task_write",
        "task_delete",
        "reminder_write",
        "document_write",
        "smart_home_write",
        "message_send",
    }
)


class ToolOutcome(StrEnum):
    """Canonical ten-state tool call lifecycle outcome."""

    PROPOSED = "proposed"
    DENIED = "denied"
    EXPIRED = "expired"
    CLAIMED = "claimed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"


class ToolUnknownReason(StrEnum):
    """Bounded reason a dispatched tool call has an unknown effect outcome."""

    TRANSPORT_ERROR = "transport_error"
    PROCESS_EXIT = "process_exit"
    AMBIGUOUS_RESPONSE = "ambiguous_response"
    SLOT_UNKNOWN = "slot_unknown"
    INTERNAL_ERROR = "internal_error"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    ADAPTER_ERROR = "adapter_error"
    INVALID_RESULT = "invalid_result"


TOOL_OUTCOME_EVENTS: Mapping[ToolOutcome, str] = {
    ToolOutcome.PROPOSED: TOOL_CALL_PROPOSED_EVENT,
    ToolOutcome.DENIED: TOOL_CALL_DENIED_EVENT,
    ToolOutcome.EXPIRED: TOOL_CALL_EXPIRED_EVENT,
    ToolOutcome.CLAIMED: TOOL_CALL_CLAIMED_EVENT,
    ToolOutcome.CANCELLED: TOOL_CALL_CANCELLED_EVENT,
    ToolOutcome.SKIPPED: TOOL_CALL_SKIPPED_EVENT,
    ToolOutcome.SUCCEEDED: TOOL_CALL_FINISHED_EVENT,
    ToolOutcome.FAILED: TOOL_CALL_FINISHED_EVENT,
    ToolOutcome.TIMEOUT: TOOL_CALL_FINISHED_EVENT,
    ToolOutcome.UNKNOWN: TOOL_CALL_FINISHED_EVENT,
}

# Mapping onto the existing append-only tool_audit event values only. The audit
# schema/constraints are not changed; finer detail stays in operational events.
TOOL_OUTCOME_AUDIT_STATUS: Mapping[ToolOutcome, str] = {
    ToolOutcome.PROPOSED: "proposed",
    ToolOutcome.DENIED: "denied",
    ToolOutcome.EXPIRED: "denied",
    ToolOutcome.CLAIMED: "claimed",
    ToolOutcome.CANCELLED: "denied",
    ToolOutcome.SKIPPED: "denied",
    ToolOutcome.SUCCEEDED: "succeeded",
    # A definite post-execution result (for example an isError tool result)
    # still completes the execution; the audit records "succeeded" exactly as
    # before, while operational logs distinguish "failed".
    ToolOutcome.FAILED: "succeeded",
    ToolOutcome.TIMEOUT: "unknown",
    ToolOutcome.UNKNOWN: "unknown",
}

ZERO_SIDE_EFFECT_OUTCOMES: frozenset[ToolOutcome] = frozenset(
    {ToolOutcome.SKIPPED, ToolOutcome.EXPIRED, ToolOutcome.CANCELLED}
)
NO_AUTO_RETRY_OUTCOMES: frozenset[ToolOutcome] = frozenset(
    {ToolOutcome.TIMEOUT, ToolOutcome.UNKNOWN, ToolOutcome.CANCELLED}
)
_TERMINAL_OUTCOMES: frozenset[ToolOutcome] = frozenset(
    {
        ToolOutcome.SUCCEEDED,
        ToolOutcome.FAILED,
        ToolOutcome.TIMEOUT,
        ToolOutcome.UNKNOWN,
    }
)


def _normalize_outcome(outcome: ToolOutcome | str) -> ToolOutcome:
    if isinstance(outcome, ToolOutcome):
        return outcome
    try:
        return ToolOutcome(outcome)
    except (TypeError, ValueError):
        raise ValueError(f"unsupported tool outcome: {outcome!r}") from None


def tool_outcome_to_audit_status(outcome: ToolOutcome) -> str:
    """Map a canonical outcome onto an existing ``tool_audit`` event value."""

    return TOOL_OUTCOME_AUDIT_STATUS[_normalize_outcome(outcome)]


def tool_outcome_guarantees_no_side_effects(outcome: ToolOutcome) -> bool:
    """Return whether the outcome guarantees the tool was not dispatched."""

    return _normalize_outcome(outcome) in ZERO_SIDE_EFFECT_OUTCOMES


def tool_outcome_allows_automatic_retry(outcome: ToolOutcome) -> bool:
    """Return whether an automatic retry is permitted for ``outcome``.

    ``timeout`` and ``unknown`` may have produced side effects, so they never
    trigger automatic retry. ``cancelled`` is also never retried.
    """

    return _normalize_outcome(outcome) not in NO_AUTO_RETRY_OUTCOMES


def tool_effect_class(effect: str | None) -> str:
    """Return the safe effect class (``read``/``write``/``unknown``)."""

    if isinstance(effect, str):
        if effect in _READ_EFFECTS:
            return "read"
        if effect in _WRITE_EFFECTS:
            return "write"
    return "unknown"


def tool_unknown_reason_for_code(code: str | None) -> ToolUnknownReason:
    """Classify a safe server error code into a ``ToolUnknownReason``."""

    if code in {"slot_unknown"}:
        return ToolUnknownReason.SLOT_UNKNOWN
    if code in {"process_exit", "worker_process_exit"}:
        return ToolUnknownReason.PROCESS_EXIT
    if code in {"transport_error"}:
        return ToolUnknownReason.TRANSPORT_ERROR
    if code in {"tool_adapter_failed", "execution_failed"}:
        return ToolUnknownReason.ADAPTER_ERROR
    if code in {"tool_timeout", "execution_timeout", "timeout"}:
        return ToolUnknownReason.TIMEOUT
    if code in {"execution_cancelled", "cancelled"}:
        return ToolUnknownReason.CANCELLED
    if code in {"tool_output_invalid", "invalid_result"}:
        return ToolUnknownReason.INVALID_RESULT
    if code in {"tool_input_required", "ambiguous_response"}:
        return ToolUnknownReason.AMBIGUOUS_RESPONSE
    return ToolUnknownReason.INTERNAL_ERROR


def _safe_reason(reason: object, default: str = "unknown") -> str:
    if isinstance(reason, str) and _SAFE_REASON_RE.fullmatch(reason):
        return reason
    return default


def _safe_identifier(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:_MAX_IDENTIFIER_LENGTH]


def _safe_attempt(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _safe_duration_ms(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _permission_filter_fields(
    *,
    permission_filter_verdict: str | None = None,
    filter_version: str | None = None,
    filter_latency_ms: int | None = None,
) -> dict[str, object]:
    """Return safe permission filter metadata fields for lifecycle events.

    Only the bounded verdict, validated filter version and non-negative latency
    are emitted. Raw filter reasons, arguments, descriptions, conversation text
    and model output are never part of these fields.
    """

    fields: dict[str, object] = {}
    if isinstance(permission_filter_verdict, str) and permission_filter_verdict in {
        "approved",
        "denied",
    }:
        fields["permission_filter_verdict"] = permission_filter_verdict
    if isinstance(filter_version, str) and _SAFE_FILTER_VERSION_RE.fullmatch(
        filter_version
    ):
        fields["filter_version"] = filter_version
    if (
        isinstance(filter_latency_ms, int)
        and not isinstance(filter_latency_ms, bool)
        and filter_latency_ms >= 0
    ):
        fields["filter_latency_ms"] = _safe_duration_ms(filter_latency_ms)
    return fields


def _identity_fields(
    *,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None,
) -> dict[str, object]:
    fields: dict[str, object] = {}
    for key, value in (
        ("tool_call_id", tool_call_id),
        ("tool_id", tool_id),
        ("request_id", request_id),
        ("trace_id", trace_id),
    ):
        safe = _safe_identifier(value)
        if safe is not None:
            fields[key] = safe
    safe_attempt = _safe_attempt(attempt)
    if safe_attempt is not None:
        fields["attempt"] = safe_attempt
    return fields


def _emit(
    event: str,
    *,
    message: str,
    outcome: ToolOutcome,
    reason: str | None,
    fields: Mapping[str, object],
    level: LogLevel = LogLevel.INFO,
    duration_ms: int | None = None,
    terminal: bool = False,
    dedup_key: str | None = None,
) -> None:
    safe_reason = None if reason is None else _safe_reason(reason)
    safe_duration = None if duration_ms is None else _safe_duration_ms(duration_ms)
    try:
        if dedup_key is not None:
            _TOOL_LOGGER.emit_once(
                event,
                dedup_key=dedup_key,
                level=level,
                message=message,
                outcome=outcome.value,
                reason=safe_reason,
                duration_ms=safe_duration,
                fields=fields,
                terminal=terminal,
            )
            return
        _TOOL_LOGGER.emit(
            event,
            level=level,
            message=message,
            outcome=outcome.value,
            reason=safe_reason,
            duration_ms=safe_duration,
            fields=fields,
            terminal=terminal,
        )
    except Exception:  # noqa: BLE001 - logging must never affect tool execution
        return


def emit_tool_call_proposed(
    *,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None = None,
) -> None:
    """Record that the model proposed a tool call (before policy checks)."""

    _emit(
        TOOL_CALL_PROPOSED_EVENT,
        message="tool call proposed",
        outcome=ToolOutcome.PROPOSED,
        reason=None,
        fields=_identity_fields(
            tool_call_id=tool_call_id,
            tool_id=tool_id,
            request_id=request_id,
            trace_id=trace_id,
            attempt=attempt,
        ),
    )


def _emit_state_event(
    event: str,
    *,
    message: str,
    outcome: ToolOutcome,
    reason: str,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None,
    permission_filter_verdict: str | None = None,
    filter_version: str | None = None,
    filter_latency_ms: int | None = None,
) -> None:
    fields = _identity_fields(
        tool_call_id=tool_call_id,
        tool_id=tool_id,
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
    )
    fields.update(
        _permission_filter_fields(
            permission_filter_verdict=permission_filter_verdict,
            filter_version=filter_version,
            filter_latency_ms=filter_latency_ms,
        )
    )
    _emit(
        event,
        message=message,
        outcome=outcome,
        reason=_safe_reason(reason),
        fields=fields,
    )


def emit_tool_call_denied(
    *,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None = None,
    reason: str,
    permission_filter_verdict: str | None = None,
    filter_version: str | None = None,
    filter_latency_ms: int | None = None,
) -> None:
    """Record a pre-execution denial (policy/scope/DENY/argument validation)."""

    _emit_state_event(
        TOOL_CALL_DENIED_EVENT,
        message="tool call denied",
        outcome=ToolOutcome.DENIED,
        reason=reason,
        tool_call_id=tool_call_id,
        tool_id=tool_id,
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        permission_filter_verdict=permission_filter_verdict,
        filter_version=filter_version,
        filter_latency_ms=filter_latency_ms,
    )


def emit_tool_call_expired(
    *,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None = None,
    reason: str = "tool_call_expired",
    permission_filter_verdict: str | None = None,
    filter_version: str | None = None,
    filter_latency_ms: int | None = None,
) -> None:
    """Record a pre-dispatch expiration (claim/approval/TTL)."""

    _emit_state_event(
        TOOL_CALL_EXPIRED_EVENT,
        message="tool call expired",
        outcome=ToolOutcome.EXPIRED,
        reason=reason,
        tool_call_id=tool_call_id,
        tool_id=tool_id,
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        permission_filter_verdict=permission_filter_verdict,
        filter_version=filter_version,
        filter_latency_ms=filter_latency_ms,
    )


def emit_tool_call_claimed(
    *,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None = None,
    reason: str = "execution_claimed",
    permission_filter_verdict: str | None = None,
    filter_version: str | None = None,
    filter_latency_ms: int | None = None,
) -> None:
    """Record that pre-execution checks passed and ownership was claimed."""

    _emit_state_event(
        TOOL_CALL_CLAIMED_EVENT,
        message="tool call claimed",
        outcome=ToolOutcome.CLAIMED,
        reason=reason,
        tool_call_id=tool_call_id,
        tool_id=tool_id,
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        permission_filter_verdict=permission_filter_verdict,
        filter_version=filter_version,
        filter_latency_ms=filter_latency_ms,
    )


def emit_tool_call_cancelled(
    *,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None = None,
    reason: str = "cancelled",
    permission_filter_verdict: str | None = None,
    filter_version: str | None = None,
    filter_latency_ms: int | None = None,
) -> None:
    """Record a pre-dispatch cancellation (guaranteed no side effect)."""

    _emit_state_event(
        TOOL_CALL_CANCELLED_EVENT,
        message="tool call cancelled",
        outcome=ToolOutcome.CANCELLED,
        reason=reason,
        tool_call_id=tool_call_id,
        tool_id=tool_id,
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        permission_filter_verdict=permission_filter_verdict,
        filter_version=filter_version,
        filter_latency_ms=filter_latency_ms,
    )


def emit_tool_call_skipped(
    *,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None = None,
    reason: str = "skipped",
    permission_filter_verdict: str | None = None,
    filter_version: str | None = None,
    filter_latency_ms: int | None = None,
) -> None:
    """Record a skipped tool call (loop limit or duplicate suppression)."""

    _emit_state_event(
        TOOL_CALL_SKIPPED_EVENT,
        message="tool call skipped",
        outcome=ToolOutcome.SKIPPED,
        reason=reason,
        tool_call_id=tool_call_id,
        tool_id=tool_id,
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
        permission_filter_verdict=permission_filter_verdict,
        filter_version=filter_version,
        filter_latency_ms=filter_latency_ms,
    )


def emit_tool_call_finished(
    *,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None = None,
    outcome: ToolOutcome,
    reason: str,
    duration_ms: int,
    unknown_reason: ToolUnknownReason | None = None,
    validation_duration_ms: int | None = None,
    execution_duration_ms: int | None = None,
    permission_filter_verdict: str | None = None,
    filter_version: str | None = None,
    filter_latency_ms: int | None = None,
) -> None:
    """Record the terminal result of a dispatched tool call.

    ``outcome`` must be one of ``succeeded``, ``failed``, ``timeout`` or
    ``unknown``. When ``outcome`` is ``unknown`` an explicit
    ``ToolUnknownReason`` is always present in the event fields.
    ``validation_duration_ms`` and ``execution_duration_ms`` separate
    pre-dispatch validation time from external execution time.
    """

    normalized = _normalize_outcome(outcome)
    if normalized not in _TERMINAL_OUTCOMES:
        raise ValueError(f"not a terminal tool outcome: {normalized.value}")
    fields = _identity_fields(
        tool_call_id=tool_call_id,
        tool_id=tool_id,
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
    )
    if validation_duration_ms is not None:
        fields["validation_duration_ms"] = _safe_duration_ms(validation_duration_ms)
    if execution_duration_ms is not None:
        fields["execution_duration_ms"] = _safe_duration_ms(execution_duration_ms)
    if normalized is ToolOutcome.UNKNOWN or unknown_reason is not None:
        if isinstance(unknown_reason, ToolUnknownReason):
            resolved_reason = unknown_reason
        elif isinstance(unknown_reason, str):
            try:
                resolved_reason = ToolUnknownReason(unknown_reason)
            except ValueError:
                resolved_reason = ToolUnknownReason.INTERNAL_ERROR
        else:
            resolved_reason = ToolUnknownReason.INTERNAL_ERROR
        fields["unknown_reason"] = resolved_reason.value
    fields.update(
        _permission_filter_fields(
            permission_filter_verdict=permission_filter_verdict,
            filter_version=filter_version,
            filter_latency_ms=filter_latency_ms,
        )
    )
    _emit(
        TOOL_CALL_FINISHED_EVENT,
        message="tool call finished",
        outcome=normalized,
        reason=_safe_reason(reason),
        fields=fields,
        duration_ms=_safe_duration_ms(duration_ms),
    )


def emit_tool_call_summary(
    *,
    tool_call_id: str | None,
    tool_id: str | None,
    request_id: str | None,
    trace_id: str | None,
    attempt: int | None = None,
    outcome: ToolOutcome,
    reason: str,
    duration_ms: int,
    effect_class: str = "unknown",
    policy_version: int | None = None,
    retry_index: int | None = None,
    has_structured_content: bool = False,
    is_error: bool = False,
    validation_duration_ms: int | None = None,
    execution_duration_ms: int | None = None,
    permission_filter_verdict: str | None = None,
    filter_version: str | None = None,
    filter_latency_ms: int | None = None,
) -> None:
    """Emit the terminal ``tool.call.summary`` event exactly once.

    Approved fields are ``tool_id``, ``effect_class``, ``outcome``, ``reason``,
    ``duration_ms``, ``validation_duration_ms``, ``execution_duration_ms``,
    ``policy_version``, ``attempt``, ``retry_index``,
    ``has_structured_content`` and ``is_error``. Raw tool arguments, raw tool
    results, ``result_sha256`` and external exception text are never included.
    Missing identifiers are omitted rather than fabricated.
    """

    normalized = _normalize_outcome(outcome)
    safe_reason = _safe_reason(reason)
    safe_duration = _safe_duration_ms(duration_ms)
    fields = _identity_fields(
        tool_call_id=tool_call_id,
        tool_id=tool_id,
        request_id=request_id,
        trace_id=trace_id,
        attempt=attempt,
    )
    safe_effect_class = (
        effect_class if effect_class in {"read", "write", "unknown"} else "unknown"
    )
    fields["effect_class"] = safe_effect_class
    fields["outcome"] = normalized.value
    fields["reason"] = safe_reason
    fields["duration_ms"] = safe_duration
    if validation_duration_ms is not None:
        fields["validation_duration_ms"] = _safe_duration_ms(validation_duration_ms)
    if execution_duration_ms is not None:
        fields["execution_duration_ms"] = _safe_duration_ms(execution_duration_ms)
    fields["has_structured_content"] = bool(has_structured_content)
    fields["is_error"] = bool(is_error)
    if isinstance(policy_version, int) and not isinstance(policy_version, bool):
        fields["policy_version"] = policy_version
    safe_retry_index = _safe_attempt(retry_index)
    if safe_retry_index is not None:
        fields["retry_index"] = safe_retry_index
    fields.update(
        _permission_filter_fields(
            permission_filter_verdict=permission_filter_verdict,
            filter_version=filter_version,
            filter_latency_ms=filter_latency_ms,
        )
    )
    dedup_key: str | None = None
    if trace_id is not None and tool_call_id is not None:
        safe_trace = _safe_identifier(trace_id)
        safe_call = _safe_identifier(tool_call_id)
        if safe_trace is not None and safe_call is not None:
            dedup_key = f"{TOOL_CALL_SUMMARY_EVENT}:{safe_trace}:{safe_call}"
    _emit(
        TOOL_CALL_SUMMARY_EVENT,
        message="tool call summary",
        outcome=normalized,
        reason=safe_reason,
        fields=fields,
        duration_ms=safe_duration,
        terminal=True,
        dedup_key=dedup_key,
    )
