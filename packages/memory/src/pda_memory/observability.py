"""Structured diagnostics for memory and knowledge retrieval/indexing (LOG-37).

All events are emitted on the ``memory`` component:

* ``memory.search.finished``, ``memory.search.denied`` and
  ``memory.search.failed`` record the scope validation result, candidate and
  result counts, monotonic duration and index version.
* ``memory.index.updated``, ``memory.reindex.finished`` and
  ``memory.state.updated`` record the indexing stage, item count, outcome,
  reason, monotonic duration and index version.

Search query text, document/result text, embedding vectors and
personality/emotion suggestion text are never included in any event field,
message or reason. Reasons and stage names are stable allow-listed codes, never
raw exception strings.
"""

from __future__ import annotations

import re

from pda_logging import LogLevel, get_logger

__all__ = [
    "emit_index_updated",
    "emit_memory_apply_finished",
    "emit_reindex_finished",
    "emit_search_denied",
    "emit_search_failed",
    "emit_search_finished",
    "emit_state_updated",
    "safe_index_version",
]

_MEMORY_LOGGER = get_logger("memory")
_SAFE_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SAFE_INDEX_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


def _safe_code(value: object, default: str = "unknown") -> str:
    if isinstance(value, str) and _SAFE_CODE_RE.match(value):
        return value
    return default


def _safe_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def _safe_duration(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, value)


def safe_index_version(value: object) -> int | str:
    """Return a safe integer or allow-listed string index version."""

    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, str) and _SAFE_INDEX_VERSION_RE.match(value):
        return value
    return 0


def _emit(
    event: str,
    *,
    level: LogLevel,
    message: str,
    outcome: str,
    reason: str,
    duration_ms: int | None,
    fields: dict[str, object],
    trace: dict[str, object] | None = None,
) -> None:
    try:
        _MEMORY_LOGGER.emit(
            event,
            level=level,
            message=message,
            outcome=outcome,
            reason=reason,
            duration_ms=duration_ms,
            fields=fields,
            trace=trace,
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break memory paths
        return


def _search_fields(
    *,
    scope_valid: bool,
    scope_result: str,
    candidate_count: int,
    result_count: int,
    index_version: object,
    reason: str,
    duration_ms: int,
) -> dict[str, object]:
    return {
        "scope_valid": bool(scope_valid),
        "scope_result": _safe_code(scope_result, "invalid"),
        "candidate_count": _safe_count(candidate_count),
        "result_count": _safe_count(result_count),
        "index_version": safe_index_version(index_version),
        "reason": _safe_code(reason, "unknown"),
        "duration_ms": _safe_duration(duration_ms),
    }


def emit_search_finished(
    *,
    scope_valid: bool,
    scope_result: str,
    candidate_count: int,
    result_count: int,
    index_version: object,
    reason: str = "ok",
    duration_ms: int,
) -> None:
    """Emit a successful search event.

    A denied or invalid scope can never be reported as ``outcome="ok"`` even if
    a caller passes it here by mistake.
    """

    safe_scope = _safe_code(scope_result, "invalid")
    safe_reason = _safe_code(reason, "ok")
    safe_duration = _safe_duration(duration_ms)
    if scope_valid and safe_scope == "allowed":
        outcome = "ok"
    elif safe_scope == "denied":
        outcome = "denied"
    else:
        outcome = "failed"
    _emit(
        "memory.search.finished",
        level=LogLevel.INFO if outcome == "ok" else LogLevel.WARNING,
        message="memory search finished",
        outcome=outcome,
        reason=safe_reason,
        duration_ms=safe_duration,
        fields=_search_fields(
            scope_valid=scope_valid,
            scope_result=safe_scope,
            candidate_count=candidate_count,
            result_count=result_count,
            index_version=index_version,
            reason=safe_reason,
            duration_ms=safe_duration,
        ),
    )


def emit_search_denied(
    *,
    candidate_count: int = 0,
    result_count: int = 0,
    index_version: object = 0,
    reason: str = "scope_denied",
    duration_ms: int = 0,
) -> None:
    """Emit a scope-denied search event with ``outcome="denied"``."""

    safe_reason = _safe_code(reason, "scope_denied")
    safe_duration = _safe_duration(duration_ms)
    _emit(
        "memory.search.denied",
        level=LogLevel.WARNING,
        message="memory search denied",
        outcome="denied",
        reason=safe_reason,
        duration_ms=safe_duration,
        fields=_search_fields(
            scope_valid=False,
            scope_result="denied",
            candidate_count=candidate_count,
            result_count=result_count,
            index_version=index_version,
            reason=safe_reason,
            duration_ms=safe_duration,
        ),
    )


def emit_search_failed(
    *,
    scope_valid: bool = True,
    scope_result: str = "allowed",
    candidate_count: int = 0,
    result_count: int = 0,
    index_version: object = 0,
    reason: str = "search_failed",
    duration_ms: int = 0,
) -> None:
    """Emit a failed search event with ``outcome="failed"``."""

    safe_scope = _safe_code(scope_result, "invalid")
    if not scope_valid:
        safe_scope = "denied" if safe_scope == "denied" else "invalid"
    safe_reason = _safe_code(reason, "search_failed")
    safe_duration = _safe_duration(duration_ms)
    _emit(
        "memory.search.failed",
        level=LogLevel.WARNING,
        message="memory search failed",
        outcome="failed",
        reason=safe_reason,
        duration_ms=safe_duration,
        fields=_search_fields(
            scope_valid=scope_valid,
            scope_result=safe_scope,
            candidate_count=candidate_count,
            result_count=result_count,
            index_version=index_version,
            reason=safe_reason,
            duration_ms=safe_duration,
        ),
    )


def _index_fields(
    *,
    stage: str,
    item_count: int,
    outcome: str,
    reason: str,
    duration_ms: int,
    index_version: object,
    catch_up_passes: int | None = None,
) -> dict[str, object]:
    safe_count = _safe_count(item_count)
    safe_outcome = _safe_code(outcome, "failed")
    fields: dict[str, object] = {
        "stage": _safe_code(stage, "unknown"),
        "item_count": safe_count,
        "count": safe_count,
        "outcome": safe_outcome,
        "reason": _safe_code(reason, "unknown"),
        "duration_ms": _safe_duration(duration_ms),
        "index_version": safe_index_version(index_version),
    }
    if catch_up_passes is not None:
        fields["catch_up_passes"] = _safe_count(catch_up_passes)
    return fields


def _emit_index_event(
    event: str,
    *,
    message: str,
    stage: str,
    item_count: int,
    outcome: str,
    reason: str,
    duration_ms: int,
    index_version: object,
    catch_up_passes: int | None = None,
) -> None:
    safe_outcome = _safe_code(outcome, "failed")
    safe_reason = _safe_code(reason, "unknown")
    safe_duration = _safe_duration(duration_ms)
    _emit(
        event,
        level=LogLevel.INFO if safe_outcome == "ok" else LogLevel.WARNING,
        message=message,
        outcome=safe_outcome,
        reason=safe_reason,
        duration_ms=safe_duration,
        fields=_index_fields(
            stage=stage,
            item_count=item_count,
            outcome=safe_outcome,
            reason=safe_reason,
            duration_ms=safe_duration,
            index_version=index_version,
            catch_up_passes=catch_up_passes,
        ),
    )


def emit_index_updated(
    *,
    stage: str,
    item_count: int,
    outcome: str,
    reason: str,
    duration_ms: int,
    index_version: object,
    catch_up_passes: int | None = None,
) -> None:
    """Emit an index switch/update event."""

    _emit_index_event(
        "memory.index.updated",
        message="memory index updated",
        stage=stage,
        item_count=item_count,
        outcome=outcome,
        reason=reason,
        duration_ms=duration_ms,
        index_version=index_version,
        catch_up_passes=catch_up_passes,
    )


def emit_reindex_finished(
    *,
    stage: str,
    item_count: int,
    outcome: str,
    reason: str,
    duration_ms: int,
    index_version: object,
) -> None:
    """Emit the terminal reindex event."""

    _emit_index_event(
        "memory.reindex.finished",
        message="memory reindex finished",
        stage=stage,
        item_count=item_count,
        outcome=outcome,
        reason=reason,
        duration_ms=duration_ms,
        index_version=index_version,
    )


def emit_state_updated(
    *,
    stage: str,
    item_count: int,
    outcome: str,
    reason: str,
    duration_ms: int,
    index_version: object,
) -> None:
    """Emit an embedding-space state update event."""

    _emit_index_event(
        "memory.state.updated",
        message="memory state updated",
        stage=stage,
        item_count=item_count,
        outcome=outcome,
        reason=reason,
        duration_ms=duration_ms,
        index_version=index_version,
    )


_MEMORY_APPLY_ACTIONS = frozenset(
    {
        "created",
        "merged",
        "updated",
        "contradicts",
        "deleted",
        "pinned",
        "pending_review",
        "skipped",
    }
)
_DENIED_MEMORY_REASONS = frozenset(
    {
        "character_id_required",
        "owner_shared_must_not_bind_character",
        "character_memory_required",
        "inferred_cannot_be_core",
        "inferred_promotion_requires_user",
        "core_memory_requires_user",
        "trusted_origin_required",
        "origin_character_mismatch",
        "source_character_mismatch",
        "source_origin_mismatch",
    }
)


def emit_memory_apply_finished(
    *,
    action: str,
    applied: bool,
    reason: str | None = None,
    version: int = 0,
    revision: int = 0,
    conflict_count: int = 0,
    temporary: bool = False,
) -> None:
    """Emit a bounded memory apply outcome without raw proposal content.

    ``temporary`` conversations never carry raw content, identifiers or trace
    context; the event only contains stable action/reason codes and counts.
    """

    safe_action = action if action in _MEMORY_APPLY_ACTIONS else "skipped"
    default_reason = "ok" if applied else "skipped"
    safe_reason = _safe_code(reason, default_reason) if reason else default_reason
    safe_conflicts = 1 if _safe_count(conflict_count) > 0 else 0
    fields: dict[str, object] = {
        "action": safe_action,
        "outcome": safe_action,
        "reason": safe_reason,
        "version": _safe_count(version),
        "revision": _safe_count(revision),
        "conflict_count": safe_conflicts,
    }
    if applied:
        outcome = "ok"
    elif safe_reason in _DENIED_MEMORY_REASONS:
        outcome = "denied"
    else:
        outcome = "skipped"
    _emit(
        "memory.apply.finished",
        level=(
            LogLevel.INFO
            if outcome in ("ok", "skipped")
            else LogLevel.WARNING
        ),
        message="memory apply finished",
        outcome=outcome,
        reason=safe_reason,
        duration_ms=None,
        fields=fields,
        trace={} if temporary else None,
    )
