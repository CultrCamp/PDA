"""Delta-only structured logging for emotion state transitions (LOG-38).

State changes emit one ``emotion.state.changed`` event carrying only the
changed fields' previous and new safe values, the changed field count, the
trigger kind, the state version, and the commit boundary. No-op transitions
(``changed_field_count == 0``) are suppressed at ``info`` and only emitted at
``debug`` with ``outcome="noop"`` and ``reason="no_state_change"``.

Conversation text, memory text, proposal reasons, and other raw suggestion
text are never accepted by this module or written to log fields.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from pda_emotion.model import EmotionSource, StoredEmotion
from pda_logging import LogLevel, get_logger

EmotionCommitBoundary = str

STATE_CHANGE_EVENT = "emotion.state.changed"
APPLY_SKIPPED_EVENT = "emotion.apply.skipped"
APPLY_FINISHED_EVENT = "emotion.apply.finished"
STATE_FIELDS: tuple[str, ...] = (
    "valence",
    "arousal",
    "dominance",
    "energy",
    "affection",
    "familiarity",
)
_SAFE_TRIGGERS = frozenset({"emotion_role", "neutral_calibration", "unknown"})
_SAFE_APPLY_REASONS = frozenset(
    {"not_owner", "duplicate", "temporary", "no_change", "clamped", "unknown"}
)
_SAFE_COMMIT_BOUNDARIES = frozenset({"turn_commit", "temporary", "unknown"})
_TRANSITION_LOGGER = get_logger("emotion")


@dataclass(slots=True)
class _TransitionCollector:
    trigger: EmotionSource
    commit_boundary: EmotionCommitBoundary
    enabled: bool
    transitions: list[tuple[StoredEmotion, StoredEmotion, bool]] = field(
        default_factory=list
    )


_TRANSITION_COLLECTOR: ContextVar[_TransitionCollector | None] = ContextVar(
    "pda_emotion_transition_collector",
    default=None,
)


def _state_value(stored: StoredEmotion, name: str) -> float:
    if name in ("affection", "familiarity"):
        return round(float(getattr(stored.relationship, name)), 6)
    return round(float(getattr(stored.emotion, name)), 6)


def state_delta(
    previous: StoredEmotion,
    current: StoredEmotion,
) -> tuple[dict[str, float], dict[str, float]]:
    """Return ``(previous_values, new_values)`` for changed state fields only."""
    previous_values: dict[str, float] = {}
    new_values: dict[str, float] = {}
    for name in STATE_FIELDS:
        before = _state_value(previous, name)
        after = _state_value(current, name)
        if before == after:
            continue
        previous_values[name] = before
        new_values[name] = after
    return previous_values, new_values


def _emit_state_transition(
    previous: StoredEmotion,
    current: StoredEmotion,
    *,
    trigger: EmotionSource,
    commit_boundary: EmotionCommitBoundary,
    clamped: bool = False,
) -> None:
    previous_values, new_values = state_delta(previous, current)
    changed_field_count = len(previous_values)
    fields = {
        "previous_values": previous_values,
        "new_values": new_values,
        "changed_field_count": changed_field_count,
        "trigger": trigger,
        "state_version": current.version,
        "commit_boundary": commit_boundary,
        "clamped": bool(clamped),
    }
    if changed_field_count > 0:
        _TRANSITION_LOGGER.emit(
            STATE_CHANGE_EVENT,
            level=LogLevel.INFO,
            message="emotion state changed",
            outcome="ok",
            fields=fields,
        )
        return
    _TRANSITION_LOGGER.emit(
        STATE_CHANGE_EVENT,
        level=LogLevel.DEBUG,
        message="emotion state unchanged",
        outcome="noop",
        reason="no_state_change",
        fields=fields,
    )


def emit_apply_skipped(
    *,
    reason: str,
    trigger: EmotionSource,
    state_version: int,
    commit_boundary: EmotionCommitBoundary = "turn_commit",
    temporary: bool = False,
) -> None:
    """Emit a bounded skip/denied apply outcome without raw proposal text."""

    safe_reason = reason if reason in _SAFE_APPLY_REASONS else "unknown"
    safe_trigger = trigger if trigger in _SAFE_TRIGGERS else "unknown"
    safe_boundary = (
        commit_boundary
        if commit_boundary in _SAFE_COMMIT_BOUNDARIES
        else "unknown"
    )
    outcome = "denied" if safe_reason == "not_owner" else "skipped"
    if outcome == "denied":
        level = LogLevel.WARNING
    elif safe_reason in {"temporary", "no_change"}:
        level = LogLevel.TRACE
    else:
        level = LogLevel.INFO
    fields = {
        "reason": safe_reason,
        "trigger": safe_trigger,
        "state_version": max(0, int(state_version)),
        "commit_boundary": safe_boundary,
        "clamped": safe_reason == "clamped",
    }
    try:
        _TRANSITION_LOGGER.emit(
            APPLY_SKIPPED_EVENT,
            level=level,
            message="emotion apply skipped",
            outcome=outcome,
            reason=safe_reason,
            fields=fields,
            trace={} if temporary else None,
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break emotion paths
        return


def emit_apply_finished(
    *,
    trigger: EmotionSource,
    state_version: int,
    commit_boundary: EmotionCommitBoundary = "turn_commit",
    clamped: bool = False,
) -> None:
    """Emit a bounded applied outcome; records only the clamp flag."""

    safe_trigger = trigger if trigger in _SAFE_TRIGGERS else "unknown"
    safe_boundary = (
        commit_boundary
        if commit_boundary in _SAFE_COMMIT_BOUNDARIES
        else "unknown"
    )
    fields = {
        "trigger": safe_trigger,
        "state_version": max(0, int(state_version)),
        "commit_boundary": safe_boundary,
        "clamped": bool(clamped),
    }
    try:
        _TRANSITION_LOGGER.emit(
            APPLY_FINISHED_EVENT,
            level=LogLevel.INFO,
            message="emotion apply finished",
            outcome="ok",
            reason="clamped" if clamped else "applied",
            fields=fields,
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break emotion paths
        return


@contextmanager
def transition_logging(
    *,
    trigger: EmotionSource,
    temporary: bool,
) -> Generator[_TransitionCollector]:
    """Collect transitions for one store apply and emit after it returns.

    Temporary attempts never emit state change events because they are not
    committed to durable state. The collector is reset on exceptions so an
    uncommitted transition is not logged.
    """
    collector = _TransitionCollector(
        trigger=trigger,
        commit_boundary="temporary" if temporary else "turn_commit",
        enabled=not temporary,
    )
    token = _TRANSITION_COLLECTOR.set(collector)
    try:
        yield collector
    finally:
        _TRANSITION_COLLECTOR.reset(token)


def flush_transition_logging(collector: _TransitionCollector) -> tuple[int, bool]:
    """Emit collected transitions and return ``(changed_fields, clamped)``."""
    changed_fields = 0
    clamped_any = False
    try:
        if not collector.enabled:
            return 0, False
        for previous, current, clamped in collector.transitions:
            previous_values, _ = state_delta(previous, current)
            changed_fields += len(previous_values)
            clamped_any = clamped_any or clamped
            _emit_state_transition(
                previous,
                current,
                trigger=collector.trigger,
                commit_boundary=collector.commit_boundary,
                clamped=clamped,
            )
        return changed_fields, clamped_any
    finally:
        collector.transitions.clear()


def record_state_transition(
    previous: StoredEmotion,
    current: StoredEmotion,
    *,
    clamped: bool = False,
) -> None:
    """Record one computed transition for the active apply boundary."""
    collector = _TRANSITION_COLLECTOR.get()
    if collector is None:
        _emit_state_transition(
            previous,
            current,
            trigger="emotion_role",
            commit_boundary="turn_commit",
            clamped=clamped,
        )
        return
    if collector.enabled:
        collector.transitions.append((previous, current, clamped))
