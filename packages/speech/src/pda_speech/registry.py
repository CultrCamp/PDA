"""Speech profile defaults, versioned references and emotion polarity (CSI-03)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from pda_emotion.canonical import CanonicalEmotionLabel
from pda_speech.base import SpeechModel
from pda_speech.profile import (
    BaselineProsody,
    CharacterSpeechProfile,
    EmotionOverride,
    ExpressionPolicy,
    ExpressionProfile,
    SpeechBinding,
    SpeechProfileUpdate,
    VocalHabits,
)

PROFILE_SCHEMA_VERSION = "1.0"
IR_SCHEMA_VERSION = "1.0"
MAPPING_VERSION = 1

DEFAULT_PROFILE_TIMESTAMP = datetime(2026, 1, 1, tzinfo=UTC)

Polarity = Literal["positive", "negative", "neutral"]

EMOTION_POLARITY: dict[CanonicalEmotionLabel, Polarity] = {
    "neutral": "neutral",
    "joy": "positive",
    "sadness": "negative",
    "anger": "negative",
    "fear": "negative",
    "surprise": "neutral",
    "disgust": "negative",
    "affection": "positive",
    "relief": "positive",
    "embarrassment": "negative",
    "curiosity": "positive",
    "amusement": "positive",
    "gratitude": "positive",
    "concern": "negative",
    "anticipation": "neutral",
    "calm": "positive",
    "pride": "positive",
    "shyness": "neutral",
    "focus": "neutral",
    "sleepiness": "neutral",
}

_DEFAULT_EMOTION_OVERRIDES: dict[CanonicalEmotionLabel, EmotionOverride] = {
    "joy": EmotionOverride(intensity_multiplier=0.85, speaking_rate_multiplier=1.08),
    "anger": EmotionOverride(intensity_multiplier=0.55, speaking_rate_multiplier=1.0),
    "affection": EmotionOverride(
        intensity_multiplier=1.10, speaking_rate_multiplier=0.92
    ),
}


class SpeechConfigReference(SpeechModel):
    schema_version: Literal["1.0"] = PROFILE_SCHEMA_VERSION
    speech_config_id: str = Field(min_length=1, max_length=128)
    profile_version: int = Field(ge=0)
    voice_profile_id: str = Field(min_length=1, max_length=128)
    mapping_version: int = MAPPING_VERSION


def default_profile(
    character_id: UUID | str | None = None,
    *,
    updated_at: datetime | None = None,
) -> CharacterSpeechProfile:
    resolved_id = "pda.default" if character_id is None else str(character_id)
    return CharacterSpeechProfile(
        schema_version=PROFILE_SCHEMA_VERSION,
        character_id=resolved_id,
        version=1,
        expression=ExpressionProfile(),
        baseline=BaselineProsody(),
        habits=VocalHabits(),
        expression_policy=ExpressionPolicy(),
        emotion_overrides={
            label: override.model_copy()
            for label, override in _DEFAULT_EMOTION_OVERRIDES.items()
        },
        disabled_vocalizations=(),
        dsp_allowed=False,
        required_features=(),
        fallback_bindings=(),
        updated_at=updated_at or DEFAULT_PROFILE_TIMESTAMP,
    )


def profile_from_update(
    profile: CharacterSpeechProfile,
    update: SpeechProfileUpdate,
    *,
    updated_at: datetime | None = None,
) -> CharacterSpeechProfile:
    if update.expected_version != profile.version:
        raise ValueError(
            f"profile version conflict: expected {update.expected_version}, "
            f"current {profile.version}"
        )
    new_version = profile.version + 1
    fallback_bindings = tuple(
        SpeechBinding(
            role="fallback",
            provider_id=binding.provider_id,
            model_id=binding.model_id,
            voice=binding.voice,
            language=binding.language,
            region=binding.region,
            configuration_version=new_version,
        )
        for binding in update.fallback_bindings
    )
    return CharacterSpeechProfile(
        schema_version=profile.schema_version,
        character_id=profile.character_id,
        speech_config_id=profile.speech_config_id,
        voice_profile_id=profile.voice_profile_id,
        version=new_version,
        expression=update.expression,
        baseline=update.baseline,
        habits=update.habits,
        expression_policy=update.expression_policy,
        emotion_overrides=update.emotion_overrides,
        disabled_vocalizations=update.disabled_vocalizations,
        dsp_allowed=update.dsp_allowed,
        required_features=update.required_features,
        fallback_bindings=fallback_bindings,
        updated_at=updated_at or datetime.now(UTC),
    )


def profile_payload(profile: CharacterSpeechProfile) -> dict[str, Any]:
    return profile.model_dump(mode="json")


def speech_config_reference(profile: CharacterSpeechProfile) -> SpeechConfigReference:
    return SpeechConfigReference(
        speech_config_id=profile.speech_config_id,
        profile_version=profile.version,
        voice_profile_id=profile.voice_profile_id,
        mapping_version=MAPPING_VERSION,
    )
