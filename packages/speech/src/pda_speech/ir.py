"""Validated speech intermediate representation (CSI-03)."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from pda_emotion.canonical import CanonicalEmotion, CanonicalEmotionLabel
from pda_speech.base import RoundedFloat, SpeechModel
from pda_speech.profile import LANGUAGE_PATTERN, VocalizationEvent
from pda_speech.registry import IR_SCHEMA_VERSION, MAPPING_VERSION

INTENT_LABELS: tuple[str, ...] = (
    "neutral",
    "inform",
    "comfort",
    "warn",
    "play",
    "apologize",
    "ask",
    "celebrate",
    "encourage",
    "remind",
)

SITUATION_LABELS: tuple[str, ...] = (
    "normal",
    "warning",
    "sensitive",
    "celebration",
)

IntentLabel = Literal[
    "neutral",
    "inform",
    "comfort",
    "warn",
    "play",
    "apologize",
    "ask",
    "celebrate",
    "encourage",
    "remind",
]

SituationLabel = Literal["normal", "warning", "sensitive", "celebration"]

ALLOWED_STYLE_TAGS: tuple[str, ...] = (
    "warm",
    "expressive",
    "formal",
    "restrained",
    "firm",
    "playful",
    "gentle",
    "reassuring",
    "encouraging",
)


class Delivery(SpeechModel):
    style: tuple[str, ...] = ()
    rate: RoundedFloat = Field(default=1.0, ge=0.5, le=2.0)
    pitch_semitones: RoundedFloat = Field(default=0.0, ge=-12.0, le=12.0)
    gain_db: RoundedFloat = Field(default=0.0, ge=-24.0, le=12.0)
    breathiness: RoundedFloat = Field(default=0.0, ge=0.0, le=1.0)
    pitch_variation: RoundedFloat = Field(default=0.0, ge=0.0, le=1.0)
    transition_smoothing: RoundedFloat = Field(default=0.0, ge=0.0, le=1.0)
    preserve_voice_identity: bool = True


class SegmentEmotion(SpeechModel):
    primary: CanonicalEmotionLabel
    secondary: CanonicalEmotionLabel | None = None
    intensity: RoundedFloat = Field(ge=0.0, le=1.0)


class SpeechSegment(SpeechModel):
    id: str = Field(min_length=1, max_length=64)
    type: Literal["speech"] = "speech"
    text: str = Field(min_length=1)
    emotion: SegmentEmotion | None = None


class PauseSegment(SpeechModel):
    id: str = Field(min_length=1, max_length=64)
    type: Literal["pause"] = "pause"
    duration_ms: int = Field(ge=0, le=10000)


class VocalizationSegment(SpeechModel):
    id: str = Field(min_length=1, max_length=64)
    type: Literal["vocalization"] = "vocalization"
    event: VocalizationEvent
    intensity: RoundedFloat = Field(ge=0.0, le=1.0)


Segment = Annotated[
    SpeechSegment | PauseSegment | VocalizationSegment,
    Field(discriminator="type"),
]


class SpeechIR(SpeechModel):
    schema_version: Literal["1.0"] = IR_SCHEMA_VERSION
    utterance_id: UUID
    generation_id: UUID
    character_id: str = Field(min_length=1, max_length=128)
    character_version: int = Field(ge=0)
    speech_config_id: str = Field(min_length=1, max_length=128)
    profile_version: int = Field(ge=0)
    mapping_version: int = MAPPING_VERSION
    voice_profile_id: str = Field(min_length=1, max_length=128)
    language: str = Field(min_length=2, max_length=35, pattern=LANGUAGE_PATTERN)
    emotion: CanonicalEmotion
    intent: IntentLabel = "neutral"
    situation: SituationLabel = "normal"
    work_context: bool = False
    delivery: Delivery
    segments: tuple[Segment, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_segments(self) -> SpeechIR:
        ids = [segment.id for segment in self.segments]
        if len(ids) != len(set(ids)):
            raise ValueError("segment ids must be unique")
        if not any(segment.type == "speech" for segment in self.segments):
            raise ValueError("speech IR requires at least one speech segment")
        return self


class SpeechPlan(SpeechModel):
    ir: SpeechIR
    warnings: tuple[str, ...] = ()
