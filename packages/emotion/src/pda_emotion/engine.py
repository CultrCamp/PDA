from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pda_emotion.events import (
    emit_apply_finished,
    emit_apply_skipped,
    flush_transition_logging,
    record_state_transition,
    transition_logging,
)
from pda_emotion.model import (
    EXPRESSION_IDS,
    IDLE_STYLES,
    MOTION_STATES,
    VOICE_STYLES,
    ApplyOutcome,
    EmotionDelta,
    EmotionEventRecord,
    EmotionLimits,
    EmotionProposal,
    EmotionSnapshot,
    EmotionSource,
    EmotionState,
    ExpressionHint,
    ExpressionPlan,
    GazeTarget,
    RelationshipState,
    RelationshipWindow,
    StoredEmotion,
)

DEFAULT_EXPRESSION_INTENSITY = 0.7

_GAZE_PRESETS: dict[str, tuple[float, float]] = {
    "center": (0.0, 0.0),
    "user": (0.0, 0.08),
    "up": (0.0, 0.35),
    "down": (0.0, -0.3),
    "left": (-0.35, 0.0),
    "right": (0.35, 0.0),
    "away": (-0.3, 0.15),
}

_SHORT_FIELDS = ("valence", "arousal", "dominance", "energy")
_LONG_FIELDS = ("affection", "familiarity")
_DOMAINS: dict[str, tuple[float, float]] = {
    "valence": (-1.0, 1.0),
    "arousal": (0.0, 1.0),
    "dominance": (0.0, 1.0),
    "energy": (0.0, 1.0),
    "affection": (0.0, 1.0),
    "familiarity": (0.0, 1.0),
}


def clamp(value: float, low: float, high: float) -> float:
    if not math.isfinite(value):
        return low
    return max(low, min(high, value))


def _finite(value: float) -> float:
    return value if math.isfinite(value) else 0.0


def clamp_expression_intensity(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError("expression intensity must be finite")
    return float(max(0.0, min(1.0, value)))


def decay_emotion(
    emotion: EmotionState,
    limits: EmotionLimits,
    elapsed_seconds: float,
) -> EmotionState:
    """Return the short-term state decayed toward baseline for the elapsed time."""
    elapsed = max(0.0, elapsed_seconds)
    baseline = limits.baseline
    values: dict[str, float] = {}
    for name in _SHORT_FIELDS:
        tau = limits.tau_seconds[name]
        factor = math.exp(-elapsed / tau) if tau > 0 else 0.0
        base = getattr(baseline, name)
        current = getattr(emotion, name)
        low, high = _DOMAINS[name]
        values[name] = clamp(base + (current - base) * factor, low, high)
    return EmotionState(**values)


def validate_hint(hint: ExpressionHint | None) -> ExpressionHint | None:
    """Keep only allowed mapping vocabulary; unknown hints are discarded."""
    if hint is None:
        return None
    normalized = ExpressionHint(
        expression=hint.expression if hint.expression in EXPRESSION_IDS else None,
        motion=hint.motion if hint.motion in MOTION_STATES else None,
        gaze=hint.gaze if hint.gaze in _GAZE_PRESETS else None,
        idle=hint.idle if hint.idle in IDLE_STYLES else None,
        voice_style=hint.voice_style if hint.voice_style in VOICE_STYLES else None,
    )
    if not any(
        value is not None
        for value in (
            normalized.expression,
            normalized.motion,
            normalized.gaze,
            normalized.idle,
            normalized.voice_style,
        )
    ):
        return None
    return normalized


def _derive_expression(emotion: EmotionState, relationship: RelationshipState) -> str:
    valence = emotion.valence
    arousal = emotion.arousal
    dominance = emotion.dominance
    energy = emotion.energy
    affection = relationship.affection
    if energy < 0.25:
        return "sleepy"
    if arousal >= 0.75 and abs(valence) < 0.3:
        return "surprised"
    if valence >= 0.45 and dominance >= 0.62:
        return "smug"
    if valence >= 0.35 and arousal >= 0.45:
        return "happy"
    if valence >= 0.2 and affection >= 0.55 and dominance < 0.5:
        return "shy"
    if valence >= 0.2 and affection >= 0.55:
        return "amused"
    if dominance >= 0.62 and valence <= 0.1:
        return "focused"
    if valence <= -0.35 and arousal >= 0.55:
        return "focused"
    return "neutral"


def _derive_voice_style(expression: str, emotion: EmotionState) -> str:
    if expression in {"happy", "amused", "smug"}:
        return "happy"
    if expression == "sleepy":
        return "tonedown"
    if expression == "shy":
        return "toneup"
    if emotion.valence <= -0.3:
        return "sad"
    if emotion.arousal >= 0.7 and emotion.valence < -0.1:
        return "angry"
    if expression == "focused":
        return "normal"
    return "normal"


def _derive_idle(emotion: EmotionState) -> str:
    if emotion.energy < 0.35:
        return "relaxed"
    if emotion.arousal >= 0.55:
        return "attentive"
    return "calm"


def _intensity(emotion: EmotionState, relationship: RelationshipState) -> float:
    raw = max(
        abs(emotion.valence),
        max(0.0, emotion.arousal - 0.4) * 1.5,
        max(0.0, emotion.energy - 0.5) * 1.2,
        max(0.0, relationship.affection - 0.4) * 0.8,
        max(0.0, relationship.familiarity - 0.3) * 0.5,
    )
    return clamp(raw, 0.0, 1.0)


def expression_plan(
    emotion: EmotionState,
    relationship: RelationshipState,
    hint: ExpressionHint | None,
    limits: EmotionLimits,
) -> ExpressionPlan:
    """Deterministically map validated state and hints to an allowed expression plan."""
    validated = validate_hint(hint)
    expression = (
        validated.expression
        if validated and validated.expression is not None
        else _derive_expression(emotion, relationship)
    )
    if expression == "neutral":
        intensity = 0.0
    else:
        intensity = min(
            limits.max_expression_intensity, _intensity(emotion, relationship)
        )
    motion = validated.motion if validated and validated.motion is not None else "idle"
    gaze_preset = (
        validated.gaze if validated and validated.gaze is not None else "center"
    )
    gaze_x, gaze_y = _GAZE_PRESETS[gaze_preset]
    idle = (
        validated.idle
        if validated and validated.idle is not None
        else _derive_idle(emotion)
    )
    voice_style = (
        validated.voice_style
        if validated and validated.voice_style is not None
        else _derive_voice_style(expression, emotion)
    )
    return ExpressionPlan(
        expression=expression,
        intensity=round(intensity, 4),
        motion=motion,
        gaze=GazeTarget(x=gaze_x, y=gaze_y),
        idle=idle,
        voice_style=voice_style,
    )


def build_snapshot(
    persona_id: UUID,
    stored: StoredEmotion,
    limits: EmotionLimits,
    *,
    now: datetime | None = None,
) -> EmotionSnapshot:
    emotion = stored.emotion
    if now is not None:
        emotion = decay_emotion(
            emotion, limits, (now - stored.updated_at).total_seconds()
        )
    return EmotionSnapshot(
        persona_id=persona_id,
        emotion=emotion,
        relationship=stored.relationship,
        expression=expression_plan(emotion, stored.relationship, stored.hint, limits),
        version=stored.version,
        updated_at=stored.updated_at,
    )


@dataclass(frozen=True, slots=True)
class Transition:
    stored: StoredEmotion
    validated_delta: dict[str, float]
    hint: ExpressionHint | None
    clamped: bool = False


def apply_emotion(
    previous: StoredEmotion,
    proposal: EmotionProposal,
    *,
    now: datetime,
    limits: EmotionLimits,
) -> Transition:
    """Validate and apply one proposal to a stored state (pure, deterministic)."""
    elapsed = (now - previous.updated_at).total_seconds()
    decayed = decay_emotion(previous.emotion, limits, elapsed)
    delta = proposal.delta
    validated_delta: dict[str, float] = {}
    clamped = False

    short_values: dict[str, float] = {}
    for name in _SHORT_FIELDS:
        raw_requested = float(getattr(delta, name))
        requested = _finite(raw_requested)
        step = limits.max_step[name]
        bounded = clamp(requested, -step, step)
        low, high = _DOMAINS[name]
        before = getattr(decayed, name)
        after = clamp(before + bounded, low, high)
        short_values[name] = after
        applied_delta = round(after - before, 6)
        validated_delta[name] = applied_delta
        if not math.isclose(applied_delta, raw_requested, abs_tol=1e-6):
            clamped = True

    new_emotion = EmotionState(**short_values)

    window = previous.window
    if (
        window.started_at is None
        or (now - window.started_at).total_seconds()
        >= limits.relationship_window_seconds
        or (now - window.started_at).total_seconds() < 0
    ):
        window = RelationshipWindow(started_at=now)
    affection_delta = window.affection_delta
    familiarity_delta = window.familiarity_delta
    long_values: dict[str, float] = {}
    for name in _LONG_FIELDS:
        raw_requested = float(getattr(delta, name))
        requested = _finite(raw_requested)
        step = limits.relationship_max_step[name]
        bounded = clamp(requested, -step, step)
        accumulated = affection_delta if name == "affection" else familiarity_delta
        remaining = max(0.0, limits.relationship_window_max[name] - accumulated)
        applied = clamp(bounded, -remaining, remaining)
        low, high = _DOMAINS[name]
        before = getattr(previous.relationship, name)
        after = clamp(before + applied, low, high)
        applied = after - before
        long_values[name] = after
        validated_delta[name] = round(applied, 6)
        if not math.isclose(applied, raw_requested, abs_tol=1e-6):
            clamped = True
        if name == "affection":
            affection_delta += applied
        else:
            familiarity_delta += applied

    new_relationship = RelationshipState(**long_values)
    new_window = RelationshipWindow(
        started_at=window.started_at,
        affection_delta=affection_delta,
        familiarity_delta=familiarity_delta,
    )
    hint = validate_hint(proposal.expression)
    stored = StoredEmotion(
        emotion=new_emotion,
        relationship=new_relationship,
        hint=hint,
        window=new_window,
        version=previous.version + 1,
        updated_at=now,
    )
    transition = Transition(
        stored=stored,
        validated_delta=validated_delta,
        hint=hint,
        clamped=clamped,
    )
    record_state_transition(previous, stored, clamped=clamped)
    return transition


class EmotionEngine:
    """Single-owner facade over an EmotionStore.

    Only the store transaction decides ownership and idempotency. The engine adds
    deterministic validation and the fixed instance identity used for fencing.
    """

    def __init__(
        self,
        store: Any,
        *,
        instance_id: UUID | None = None,
        limits: EmotionLimits | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store
        self.instance_id = instance_id or uuid4()
        self.limits = limits or getattr(store, "limits", None) or EmotionLimits()
        self._clock = clock or (lambda: datetime.now(UTC))

    async def apply(
        self,
        persona_id: UUID,
        event_id: UUID,
        proposal: EmotionProposal,
        *,
        source: EmotionSource = "emotion_role",
        context_ref: UUID | None = None,
        temporary: bool = False,
        now: datetime | None = None,
        trace_id: UUID | None = None,
    ) -> ApplyOutcome:
        boundary = "temporary" if temporary else "turn_commit"
        with transition_logging(trigger=source, temporary=temporary) as collector:
            outcome = await self.store.apply(
                persona_id,
                event_id,
                proposal,
                source=source,
                context_ref=context_ref,
                temporary=temporary,
                limits=self.limits,
                instance_id=self.instance_id,
                now=now or self._clock(),
                trace_id=trace_id,
            )
            if outcome.applied:
                changed_fields, clamped = flush_transition_logging(collector)
                if changed_fields == 0:
                    emit_apply_skipped(
                        reason="no_change",
                        trigger=source,
                        state_version=outcome.snapshot.version,
                        commit_boundary=boundary,
                    )
                elif clamped:
                    emit_apply_finished(
                        trigger=source,
                        state_version=outcome.snapshot.version,
                        commit_boundary=boundary,
                        clamped=True,
                    )
            else:
                emit_apply_skipped(
                    reason=outcome.reason,
                    trigger=source,
                    state_version=outcome.snapshot.version,
                    commit_boundary=boundary,
                    temporary=temporary,
                )
            return outcome

    async def snapshot(self, persona_id: UUID) -> EmotionSnapshot:
        return await self.store.snapshot(persona_id)

    async def snapshot_for_owner(self, owner_id: UUID) -> EmotionSnapshot:
        return await self.store.snapshot_for_owner(owner_id)

    async def history(
        self, persona_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]:
        return await self.store.history(persona_id, limit)

    async def history_for_owner(
        self, owner_id: UUID, limit: int = 20
    ) -> list[EmotionEventRecord]:
        return await self.store.history_for_owner(owner_id, limit)

    async def get_expression_intensity(self, owner_id: UUID) -> float:
        return await self.store.get_expression_intensity(owner_id)

    async def set_expression_intensity(self, owner_id: UUID, value: float) -> float:
        return await self.store.set_expression_intensity(
            owner_id, clamp_expression_intensity(value)
        )


def default_stored(now: datetime) -> StoredEmotion:
    return StoredEmotion(
        emotion=EmotionState(),
        relationship=RelationshipState(),
        hint=None,
        window=RelationshipWindow(),
        version=0,
        updated_at=now,
    )


def default_delta() -> EmotionDelta:
    return EmotionDelta()
