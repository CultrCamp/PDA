"""Canonical emotion registry and deterministic snapshot mapping (CSI-03)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from pda_emotion.model import EmotionSnapshot

EMOTION_REGISTRY_VERSION = "1.0"

CANONICAL_EMOTION_LABELS: tuple[str, ...] = (
    "neutral",
    "joy",
    "sadness",
    "anger",
    "fear",
    "surprise",
    "disgust",
    "affection",
    "relief",
    "embarrassment",
    "curiosity",
    "amusement",
    "gratitude",
    "concern",
    "anticipation",
    "calm",
    "pride",
    "shyness",
    "focus",
    "sleepiness",
)

CanonicalEmotionLabel = Literal[
    "neutral",
    "joy",
    "sadness",
    "anger",
    "fear",
    "surprise",
    "disgust",
    "affection",
    "relief",
    "embarrassment",
    "curiosity",
    "amusement",
    "gratitude",
    "concern",
    "anticipation",
    "calm",
    "pride",
    "shyness",
    "focus",
    "sleepiness",
]

_RoundedFloat = Annotated[float, AfterValidator(lambda value: round(value, 4))]

_PRIMARY_BY_EXPRESSION: dict[str, CanonicalEmotionLabel] = {
    "neutral": "neutral",
    "happy": "joy",
    "focused": "focus",
    "amused": "amusement",
    "sleepy": "sleepiness",
    "shy": "shyness",
    "surprised": "surprise",
    "smug": "pride",
}


class CanonicalEmotion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    registry_version: Literal["1.0"] = "1.0"
    primary: CanonicalEmotionLabel
    secondary: CanonicalEmotionLabel | None = None
    intensity: _RoundedFloat = Field(ge=0.0, le=1.0)
    valence: _RoundedFloat = Field(ge=-1.0, le=1.0)
    arousal: _RoundedFloat = Field(ge=0.0, le=1.0)
    dominance: _RoundedFloat = Field(ge=0.0, le=1.0)


def _secondary_label(
    expression: str,
    valence: float,
    arousal: float,
    affection: float,
) -> CanonicalEmotionLabel | None:
    if valence <= -0.35 and arousal >= 0.75:
        return "fear"
    if valence <= -0.35 and affection >= 0.5:
        return "concern"
    if valence <= -0.35:
        return "sadness"
    if valence >= 0.35 and affection >= 0.55:
        return "affection"
    if valence >= 0.35 and expression == "focused":
        return "relief"
    if valence >= 0.35:
        return "joy"
    if arousal >= 0.7:
        return "anticipation"
    return None


def canonical_emotion(snapshot: EmotionSnapshot) -> CanonicalEmotion:
    """Map a validated emotion snapshot to the canonical speech emotion shape.

    The mapping is pure and deterministic; the snapshot is never mutated.
    """
    expression = snapshot.expression.expression
    primary = _PRIMARY_BY_EXPRESSION.get(expression, "neutral")
    valence = snapshot.emotion.valence
    arousal = snapshot.emotion.arousal
    affection = snapshot.relationship.affection
    secondary = _secondary_label(expression, valence, arousal, affection)
    if secondary == primary:
        secondary = None
    intensity = min(1.0, max(0.0, snapshot.expression.intensity))
    return CanonicalEmotion(
        registry_version=EMOTION_REGISTRY_VERSION,
        primary=primary,
        secondary=secondary,
        intensity=intensity,
        valence=valence,
        arousal=arousal,
        dominance=snapshot.emotion.dominance,
    )
