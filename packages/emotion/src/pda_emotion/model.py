from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

EmotionSource = Literal["emotion_role", "neutral_calibration"]

EXPRESSION_IDS: tuple[str, ...] = (
    "neutral",
    "happy",
    "focused",
    "amused",
    "sleepy",
    "shy",
    "surprised",
    "smug",
)
MOTION_STATES: tuple[str, ...] = (
    "idle",
    "listening",
    "thinking",
    "speaking",
    "working",
    "error",
)
IDLE_STYLES: tuple[str, ...] = ("calm", "attentive", "relaxed")
# These match the verified preset vocabulary shared by the speech providers.
VOICE_STYLES: tuple[str, ...] = (
    "normal",
    "happy",
    "sad",
    "angry",
    "whisper",
    "toneup",
    "tonedown",
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class EmotionState(_Model):
    valence: float = Field(default=0.0, ge=-1.0, le=1.0)
    arousal: float = Field(default=0.35, ge=0.0, le=1.0)
    dominance: float = Field(default=0.5, ge=0.0, le=1.0)
    energy: float = Field(default=0.5, ge=0.0, le=1.0)


class RelationshipState(_Model):
    affection: float = Field(default=0.4, ge=0.0, le=1.0)
    familiarity: float = Field(default=0.25, ge=0.0, le=1.0)


class EmotionDelta(_Model):
    valence: float = 0.0
    arousal: float = 0.0
    dominance: float = 0.0
    energy: float = 0.0
    affection: float = 0.0
    familiarity: float = 0.0


class ExpressionHint(_Model):
    expression: str | None = None
    motion: str | None = None
    gaze: str | None = None
    idle: str | None = None
    voice_style: str | None = None


class EmotionProposal(_Model):
    delta: EmotionDelta = Field(default_factory=EmotionDelta)
    expression: ExpressionHint | None = None
    reason: str = Field(default="", max_length=200)


class GazeTarget(_Model):
    x: float = Field(ge=-1.0, le=1.0)
    y: float = Field(ge=-1.0, le=1.0)


class ExpressionPlan(_Model):
    expression: str
    intensity: float = Field(ge=0.0, le=1.0)
    motion: str
    gaze: GazeTarget
    idle: str
    voice_style: str


class EmotionSnapshot(_Model):
    persona_id: UUID
    emotion: EmotionState
    relationship: RelationshipState
    expression: ExpressionPlan
    version: int = Field(ge=0)
    updated_at: datetime


class EmotionEventRecord(_Model):
    event_id: UUID
    persona_id: UUID
    source: EmotionSource
    context_ref: UUID | None = None
    validated_delta: dict[str, float]
    expression: ExpressionHint | None = None
    reason: str
    occurred_at: datetime
    owner_epoch: int = Field(ge=0)


@dataclass(frozen=True, slots=True)
class EmotionLimits:
    baseline: EmotionState = field(default_factory=EmotionState)
    tau_seconds: dict[str, float] = field(
        default_factory=lambda: {
            "valence": 1800.0,
            "arousal": 900.0,
            "dominance": 1800.0,
            "energy": 1200.0,
        }
    )
    max_step: dict[str, float] = field(
        default_factory=lambda: {
            "valence": 0.25,
            "arousal": 0.20,
            "dominance": 0.15,
            "energy": 0.15,
        }
    )
    relationship_max_step: dict[str, float] = field(
        default_factory=lambda: {"affection": 0.05, "familiarity": 0.04}
    )
    relationship_window_seconds: float = 600.0
    relationship_window_max: dict[str, float] = field(
        default_factory=lambda: {"affection": 0.08, "familiarity": 0.06}
    )
    max_expression_intensity: float = 0.85
    owner_lease_seconds: float = 10.0

    def __post_init__(self) -> None:
        if any(value <= 0 for value in self.tau_seconds.values()):
            raise ValueError("Decay constants must be positive")
        if any(value < 0 for value in self.max_step.values()):
            raise ValueError("Max step values must be non-negative")
        if any(value < 0 for value in self.relationship_max_step.values()):
            raise ValueError("Relationship max step values must be non-negative")
        if self.relationship_window_seconds <= 0:
            raise ValueError("Relationship window must be positive")
        if self.owner_lease_seconds <= 0:
            raise ValueError("Owner lease must be positive")
        if not 0.0 <= self.max_expression_intensity <= 1.0:
            raise ValueError("Max expression intensity must be within [0, 1]")


@dataclass(frozen=True, slots=True)
class RelationshipWindow:
    started_at: datetime | None = None
    affection_delta: float = 0.0
    familiarity_delta: float = 0.0


@dataclass(frozen=True, slots=True)
class StoredEmotion:
    emotion: EmotionState
    relationship: RelationshipState
    hint: ExpressionHint | None
    window: RelationshipWindow
    version: int
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ApplyOutcome:
    applied: bool
    reason: Literal["applied", "duplicate", "not_owner", "temporary"]
    snapshot: EmotionSnapshot
