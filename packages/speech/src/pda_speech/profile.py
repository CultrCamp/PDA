"""Model-independent character speech profile (CSI-03)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator

from pda_emotion.canonical import CanonicalEmotionLabel
from pda_speech.base import RoundedFloat, SpeechModel

VocalizationEvent = Literal[
    "laughter",
    "giggle",
    "sigh",
    "hesitation",
    "dramatic_pause",
]

VOCALIZATION_EVENTS: tuple[VocalizationEvent, ...] = (
    "laughter",
    "giggle",
    "sigh",
    "hesitation",
    "dramatic_pause",
)

LANGUAGE_PATTERN = r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*$"


class ExpressionProfile(SpeechModel):
    expressiveness: RoundedFloat = Field(default=0.65, ge=0.0, le=1.0)
    warmth: RoundedFloat = Field(default=0.85, ge=0.0, le=1.0)
    playfulness: RoundedFloat = Field(default=0.40, ge=0.0, le=1.0)
    assertiveness: RoundedFloat = Field(default=0.35, ge=0.0, le=1.0)
    formality: RoundedFloat = Field(default=0.70, ge=0.0, le=1.0)
    emotional_restraint: RoundedFloat = Field(default=0.45, ge=0.0, le=1.0)


class BaselineProsody(SpeechModel):
    language: str = Field(
        default="ko-KR",
        min_length=2,
        max_length=35,
        pattern=LANGUAGE_PATTERN,
    )
    speaking_rate: RoundedFloat = Field(default=0.95, ge=0.5, le=2.0)
    pitch_offset_semitones: RoundedFloat = Field(default=0.0, ge=-12.0, le=12.0)
    pitch_variation: RoundedFloat = Field(default=0.35, ge=0.0, le=1.0)
    volume_gain_db: RoundedFloat = Field(default=0.0, ge=-24.0, le=12.0)
    breathiness: RoundedFloat = Field(default=0.20, ge=0.0, le=1.0)


class VocalHabits(SpeechModel):
    nonverbal_hesitation: RoundedFloat = Field(default=0.15, ge=0.0, le=1.0)
    laughter: RoundedFloat = Field(default=0.25, ge=0.0, le=1.0)
    sigh: RoundedFloat = Field(default=0.10, ge=0.0, le=1.0)
    dramatic_pauses: RoundedFloat = Field(default=0.20, ge=0.0, le=1.0)


class ExpressionPolicy(SpeechModel):
    max_intensity: RoundedFloat = Field(default=0.85, ge=0.0, le=1.0)
    transition_smoothing: RoundedFloat = Field(default=0.65, ge=0.0, le=1.0)
    preserve_voice_identity: bool = True


class EmotionOverride(SpeechModel):
    intensity_multiplier: RoundedFloat = Field(default=1.0, ge=0.0, le=2.0)
    speaking_rate_multiplier: RoundedFloat = Field(default=1.0, ge=0.5, le=2.0)


def _normalize_disabled_vocalizations(value: object) -> tuple[VocalizationEvent, ...]:
    if (
        isinstance(value, (str, bytes))
        or value is None
        or not isinstance(value, Iterable)
    ):
        raise ValueError("disabled_vocalizations must be a sequence of events")
    items = tuple(value)
    for item in items:
        if not isinstance(item, str) or item not in VOCALIZATION_EVENTS:
            raise ValueError(f"unknown vocalization event: {item!r}")
    return tuple(event for event in VOCALIZATION_EVENTS if event in items)


class CharacterSpeechProfile(SpeechModel):
    schema_version: Literal["1.0"] = "1.0"
    character_id: str = Field(min_length=1, max_length=128)
    speech_config_id: str = Field(
        default="pda.default.speech", min_length=1, max_length=128
    )
    voice_profile_id: str = Field(
        default="pda.default.voice", min_length=1, max_length=128
    )
    version: int = Field(default=1, ge=0)
    expression: ExpressionProfile = Field(default_factory=ExpressionProfile)
    baseline: BaselineProsody = Field(default_factory=BaselineProsody)
    habits: VocalHabits = Field(default_factory=VocalHabits)
    expression_policy: ExpressionPolicy = Field(default_factory=ExpressionPolicy)
    emotion_overrides: dict[CanonicalEmotionLabel, EmotionOverride] = Field(
        default_factory=dict
    )
    disabled_vocalizations: tuple[VocalizationEvent, ...] = ()
    updated_at: datetime


class SpeechProfileUpdate(SpeechModel):
    expected_version: int = Field(ge=0)
    expression: ExpressionProfile
    baseline: BaselineProsody
    habits: VocalHabits
    expression_policy: ExpressionPolicy
    emotion_overrides: dict[CanonicalEmotionLabel, EmotionOverride]
    disabled_vocalizations: tuple[VocalizationEvent, ...]

    @field_validator("disabled_vocalizations", mode="before")
    @classmethod
    def _normalize_disabled(cls, value: object) -> tuple[VocalizationEvent, ...]:
        return _normalize_disabled_vocalizations(value)
