"""Model-independent character speech profile (CSI-03)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Literal, cast
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from pda_emotion.canonical import CanonicalEmotionLabel
from pda_speech.base import RoundedFloat, SpeechModel
from pda_speech.text import has_control_characters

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
REGION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"

_LANGUAGE_RE = re.compile(LANGUAGE_PATTERN)
_REGION_RE = re.compile(REGION_PATTERN)

RequiredFeature = Literal[
    "language",
    "rate",
    "pitch",
    "volume",
    "breathiness",
    "pause",
    "vocalization",
    "emotion",
    "emotion_intensity",
    "style",
    "segment_emotion",
]

REQUIRED_FEATURES: tuple[RequiredFeature, ...] = (
    "language",
    "rate",
    "pitch",
    "volume",
    "breathiness",
    "pause",
    "vocalization",
    "emotion",
    "emotion_intensity",
    "style",
    "segment_emotion",
)

_REQUIRED_FEATURE_SET = frozenset(REQUIRED_FEATURES)

BindingRole = Literal["primary", "fallback"]
MAX_FALLBACK_BINDINGS = 4


def _normalize_model_id(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("model_id must be a string")  # noqa: TRY004
    stripped = value.strip()
    if has_control_characters(stripped):
        raise ValueError("model_id must not contain control characters")
    return stripped


def _normalize_optional_text(value: object, *, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or null")  # noqa: TRY004
    stripped = value.strip()
    if not stripped:
        return None
    if has_control_characters(stripped):
        raise ValueError(f"{field} must not contain control characters")
    return stripped


def _normalize_language(value: object) -> str | None:
    normalized = _normalize_optional_text(value, field="language")
    if normalized is not None and not _LANGUAGE_RE.fullmatch(normalized):
        raise ValueError("language must match BCP-47 pattern")
    return normalized


def _normalize_region(value: object) -> str | None:
    normalized = _normalize_optional_text(value, field="region")
    if normalized is not None and not _REGION_RE.fullmatch(normalized):
        raise ValueError("region must match region pattern")
    return normalized


def _normalize_required_features(value: object) -> tuple[RequiredFeature, ...]:
    if (
        isinstance(value, (str, bytes))
        or value is None
        or not isinstance(value, Iterable)
    ):
        raise ValueError("required_features must be a sequence of features")
    items = tuple(value)
    for item in items:
        if not isinstance(item, str) or item not in _REQUIRED_FEATURE_SET:
            raise ValueError(f"unknown required feature: {item!r}")
    return tuple(feature for feature in REQUIRED_FEATURES if feature in items)


def _fallback_binding_key(binding: SpeechBinding | SpeechBindingUpdate) -> tuple:
    return (
        binding.provider_id,
        binding.model_id,
        binding.voice,
        binding.language.lower() if binding.language is not None else None,
        binding.region.lower() if binding.region is not None else None,
    )


def _normalize_fallback_bindings(
    value: tuple[SpeechBinding, ...] | tuple[SpeechBindingUpdate, ...],
) -> tuple[SpeechBinding, ...] | tuple[SpeechBindingUpdate, ...]:
    if len(value) > MAX_FALLBACK_BINDINGS:
        raise ValueError(
            f"at most {MAX_FALLBACK_BINDINGS} fallback bindings are allowed"
        )
    seen: set[tuple] = set()
    for binding in value:
        if isinstance(binding, SpeechBinding) and binding.role != "fallback":
            raise ValueError("fallback bindings must use role='fallback'")
        key = _fallback_binding_key(binding)
        if key in seen:
            raise ValueError("fallback bindings must be unique")
        seen.add(key)
    return value


def _ensure_binding_sequence(value: object) -> object:
    if (
        isinstance(value, (str, bytes))
        or value is None
        or not isinstance(value, Iterable)
    ):
        raise ValueError("fallback_bindings must be a sequence of bindings")
    return tuple(value)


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


class SpeechBinding(SpeechModel):
    role: BindingRole = "fallback"
    provider_id: UUID | None = None
    model_id: str = Field(default="", max_length=128)
    voice: str | None = Field(default=None, max_length=200)
    language: str | None = None
    region: str | None = None
    configuration_version: int = Field(default=0, ge=0)

    @field_validator("model_id", mode="before")
    @classmethod
    def _validate_model_id(cls, value: object) -> str:
        return _normalize_model_id(value)

    @field_validator("voice", mode="before")
    @classmethod
    def _validate_voice(cls, value: object) -> str | None:
        return _normalize_optional_text(value, field="voice")

    @field_validator("language", mode="before")
    @classmethod
    def _validate_language(cls, value: object) -> str | None:
        return _normalize_language(value)

    @field_validator("region", mode="before")
    @classmethod
    def _validate_region(cls, value: object) -> str | None:
        return _normalize_region(value)

    @model_validator(mode="after")
    def _validate_fallback_requirements(self) -> SpeechBinding:
        if self.role == "fallback" and (self.provider_id is None or not self.model_id):
            raise ValueError("fallback binding requires provider_id and model_id")
        return self


class SpeechBindingUpdate(SpeechModel):
    provider_id: UUID
    model_id: str = Field(min_length=1, max_length=128)
    voice: str | None = Field(default=None, max_length=200)
    language: str | None = None
    region: str | None = None

    @field_validator("model_id", mode="before")
    @classmethod
    def _validate_model_id(cls, value: object) -> str:
        return _normalize_model_id(value)

    @field_validator("voice", mode="before")
    @classmethod
    def _validate_voice(cls, value: object) -> str | None:
        return _normalize_optional_text(value, field="voice")

    @field_validator("language", mode="before")
    @classmethod
    def _validate_language(cls, value: object) -> str | None:
        return _normalize_language(value)

    @field_validator("region", mode="before")
    @classmethod
    def _validate_region(cls, value: object) -> str | None:
        return _normalize_region(value)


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
    dsp_allowed: bool = False
    required_features: tuple[RequiredFeature, ...] = ()
    fallback_bindings: tuple[SpeechBinding, ...] = ()
    updated_at: datetime

    @field_validator("required_features", mode="before")
    @classmethod
    def _normalize_required(cls, value: object) -> tuple[RequiredFeature, ...]:
        return _normalize_required_features(value)

    @field_validator("fallback_bindings", mode="before")
    @classmethod
    def _ensure_fallback_sequence(cls, value: object) -> object:
        return _ensure_binding_sequence(value)

    @field_validator("fallback_bindings", mode="after")
    @classmethod
    def _normalize_fallback(
        cls, value: tuple[SpeechBinding, ...]
    ) -> tuple[SpeechBinding, ...]:
        return cast(tuple[SpeechBinding, ...], _normalize_fallback_bindings(value))


class SpeechProfileUpdate(SpeechModel):
    expected_version: int = Field(ge=0)
    expression: ExpressionProfile
    baseline: BaselineProsody
    habits: VocalHabits
    expression_policy: ExpressionPolicy
    emotion_overrides: dict[CanonicalEmotionLabel, EmotionOverride]
    disabled_vocalizations: tuple[VocalizationEvent, ...]
    dsp_allowed: bool = False
    required_features: tuple[RequiredFeature, ...] = ()
    fallback_bindings: tuple[SpeechBindingUpdate, ...] = ()

    @field_validator("disabled_vocalizations", mode="before")
    @classmethod
    def _normalize_disabled(cls, value: object) -> tuple[VocalizationEvent, ...]:
        return _normalize_disabled_vocalizations(value)

    @field_validator("required_features", mode="before")
    @classmethod
    def _normalize_required(cls, value: object) -> tuple[RequiredFeature, ...]:
        return _normalize_required_features(value)

    @field_validator("fallback_bindings", mode="before")
    @classmethod
    def _ensure_fallback_sequence(cls, value: object) -> object:
        return _ensure_binding_sequence(value)

    @field_validator("fallback_bindings", mode="after")
    @classmethod
    def _normalize_fallback(
        cls, value: tuple[SpeechBindingUpdate, ...]
    ) -> tuple[SpeechBindingUpdate, ...]:
        return cast(
            tuple[SpeechBindingUpdate, ...], _normalize_fallback_bindings(value)
        )
