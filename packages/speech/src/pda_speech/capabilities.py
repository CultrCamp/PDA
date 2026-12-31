"""TTS capability manifest and provider templates (CSI-03)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Literal, cast

from pydantic import Field, field_validator

from pda_speech.base import SpeechModel
from pda_speech.profile import LANGUAGE_PATTERN, REGION_PATTERN
from pda_speech.templates import (
    TEMPLATE_BASIC,
    TEMPLATE_INSTRUCTION,
    TEMPLATE_PRESET,
    MappingTemplate,
)
from pda_speech.text import has_control_characters

CapabilityLevel = Literal["native", "approximate", "emulated", "unsupported", "unknown"]
StyleMode = Literal["none", "instruction", "preset"]
EvidenceStatus = Literal["documented", "measured", "unverified"]
DSP_GATED_FEATURES: tuple[str, ...] = ("rate", "pitch", "volume", "breathiness")

_LANGUAGE_RE = re.compile(LANGUAGE_PATTERN)


def _normalize_languages(value: object) -> tuple[str, ...]:
    if (
        isinstance(value, (str, bytes))
        or value is None
        or not isinstance(value, Iterable)
    ):
        raise ValueError("languages must be a sequence of language tags")
    normalized: list[str] = []
    for item in tuple(value):
        if not isinstance(item, str):
            raise ValueError("language tag must be a string")  # noqa: TRY004
        if not item or has_control_characters(item) or not _LANGUAGE_RE.fullmatch(item):
            raise ValueError("language tag is invalid")
        normalized.append(item)
    return tuple(normalized)


def _normalize_voices(value: object) -> tuple[str, ...]:
    if (
        isinstance(value, (str, bytes))
        or value is None
        or not isinstance(value, Iterable)
    ):
        raise ValueError("voices must be a sequence of voice identifiers")
    normalized: list[str] = []
    for item in tuple(value):
        if not isinstance(item, str):
            raise ValueError("voice identifier must be a string")  # noqa: TRY004
        stripped = item.strip()
        if not stripped or len(stripped) > 200 or has_control_characters(stripped):
            raise ValueError("voice identifier is invalid")
        normalized.append(stripped)
    return tuple(normalized)


_CAPABILITY_FIELDS: tuple[str, ...] = (
    "text",
    "voice",
    "language",
    "instruction",
    "emotion",
    "emotion_intensity",
    "segment_emotion",
    "rate",
    "pitch",
    "volume",
    "breathiness",
    "pause",
    "preset",
    "style",
    "vocalization_laughter",
    "vocalization_giggle",
    "vocalization_sigh",
    "vocalization_hesitation",
    "vocalization_dramatic_pause",
    "streaming",
)

_VOCALIZATION_FIELDS: tuple[str, ...] = (
    "vocalization_laughter",
    "vocalization_giggle",
    "vocalization_sigh",
    "vocalization_hesitation",
    "vocalization_dramatic_pause",
)


class CapabilityManifest(SpeechModel):
    provider: str = Field(min_length=1, max_length=128)
    model: str = Field(default="", max_length=128)
    verification_status: Literal["verified", "unverified", "failed"] = "unverified"
    region: str | None = Field(default=None, pattern=REGION_PATTERN)
    manifest_version: int = Field(default=1, ge=1)
    evidence: EvidenceStatus = "unverified"
    languages: tuple[str, ...] = ()
    voices: tuple[str, ...] = ()
    feature_evidence: dict[str, EvidenceStatus] = Field(default_factory=dict)
    verified_at: datetime | None = None

    text: CapabilityLevel = "unknown"
    voice: CapabilityLevel = "unknown"
    language: CapabilityLevel = "unknown"
    instruction: CapabilityLevel = "unknown"
    emotion: CapabilityLevel = "unknown"
    emotion_intensity: CapabilityLevel = "unknown"
    segment_emotion: CapabilityLevel = "unknown"
    rate: CapabilityLevel = "unknown"
    pitch: CapabilityLevel = "unknown"
    volume: CapabilityLevel = "unknown"
    breathiness: CapabilityLevel = "unknown"
    pause: CapabilityLevel = "unknown"
    preset: CapabilityLevel = "unknown"
    style: CapabilityLevel = "unknown"
    vocalization_laughter: CapabilityLevel = "unknown"
    vocalization_giggle: CapabilityLevel = "unknown"
    vocalization_sigh: CapabilityLevel = "unknown"
    vocalization_hesitation: CapabilityLevel = "unknown"
    vocalization_dramatic_pause: CapabilityLevel = "unknown"
    streaming: CapabilityLevel = "unknown"

    @field_validator("languages", mode="before")
    @classmethod
    def _validate_languages(cls, value: object) -> tuple[str, ...]:
        return _normalize_languages(value)

    @field_validator("voices", mode="before")
    @classmethod
    def _validate_voices(cls, value: object) -> tuple[str, ...]:
        return _normalize_voices(value)

    @field_validator("feature_evidence", mode="before")
    @classmethod
    def _validate_feature_evidence(cls, value: object) -> dict[str, object]:
        if not isinstance(value, Mapping):
            raise ValueError("feature_evidence must be a mapping")  # noqa: TRY004
        for key in value:
            if not isinstance(key, str) or key not in _CAPABILITY_FIELDS:
                raise ValueError(f"unknown capability field: {key!r}")
        return dict(value)


def unavailable_manifest(provider: str, model: str = "") -> CapabilityManifest:
    unsupported: dict[str, Any] = {
        field: cast(CapabilityLevel, "unsupported") for field in _CAPABILITY_FIELDS
    }
    return CapabilityManifest(
        provider=provider or "unknown",
        model=model,
        verification_status="unverified",
        **unsupported,
    )


def manifest_from_capabilities(
    provider: str,
    model: str = "",
    *,
    supports_language: bool = False,
    supports_style: bool = False,
    voices: Sequence[str] = (),
    supports_timing: bool = False,
    style_mode: StyleMode | None = None,
    region: str | None = None,
    evidence: EvidenceStatus = "unverified",
    languages: Sequence[str] = (),
    manifest_version: int = 1,
) -> CapabilityManifest:
    """Build a manifest from the runtime TTS capability contract.

    ``SpeechRequest`` carries text, voice, language and style only. Expression
    features (rate, pitch, volume, breathiness, vocalizations) cannot be sent,
    so they are always unsupported. Pauses are emulated with silence PCM by the
    preview synthesizer. Instruction-family features are approximate because
    they travel as a single style string; preset providers map emotion to a
    fixed preset instead of accepting free-form instructions.
    """
    del supports_timing
    if style_mode is None:
        if not supports_style:
            style_mode = "none"
        elif provider.strip().lower() == "typecast":
            style_mode = "preset"
        else:
            style_mode = "instruction"
    if style_mode == "preset":
        instruction: CapabilityLevel = "unsupported"
        preset: CapabilityLevel = "approximate"
        style_level: CapabilityLevel = "approximate"
    elif style_mode == "instruction":
        instruction = "approximate"
        preset = "unsupported"
        style_level = "approximate"
    else:
        instruction = "unsupported"
        preset = "unsupported"
        style_level = "unsupported"
    unsupported_vocalizations: dict[str, Any] = {
        field: cast(CapabilityLevel, "unsupported") for field in _VOCALIZATION_FIELDS
    }
    return CapabilityManifest(
        provider=provider or "unknown",
        model=model,
        verification_status="unverified",
        region=region,
        manifest_version=manifest_version,
        evidence=evidence,
        languages=tuple(languages),
        voices=tuple(voices),
        text="native",
        voice="native",
        language="native" if supports_language else "unsupported",
        instruction=instruction,
        emotion=style_level,
        emotion_intensity=style_level,
        segment_emotion=style_level,
        rate="unsupported",
        pitch="unsupported",
        volume="unsupported",
        breathiness="unsupported",
        pause="emulated",
        preset=preset,
        style=style_level,
        **unsupported_vocalizations,
        streaming="native",
    )


def manifest_for_provider(
    provider: str,
    model: str | None = None,
    *,
    supports_language: bool = False,
    supports_style: bool = False,
    voices: Sequence[str] = (),
    supports_timing: bool = False,
) -> CapabilityManifest:
    normalized = provider.strip().lower()
    if normalized in ("mock", "basic"):
        return manifest_from_capabilities(
            normalized,
            model or f"{normalized}-basic",
            supports_language=supports_language,
            supports_style=supports_style,
            voices=voices,
            supports_timing=supports_timing,
        )
    return unavailable_manifest(provider or "unknown", model or "unknown")


def template_for_manifest(manifest: CapabilityManifest) -> MappingTemplate:
    if manifest.instruction in ("native", "emulated", "approximate"):
        return TEMPLATE_INSTRUCTION
    if manifest.preset in ("native", "emulated", "approximate"):
        return TEMPLATE_PRESET
    return TEMPLATE_BASIC


def apply_dsp_policy(
    manifest: CapabilityManifest, *, dsp_allowed: bool
) -> CapabilityManifest:
    if not isinstance(manifest, CapabilityManifest):
        raise TypeError("manifest must be a CapabilityManifest")
    if dsp_allowed:
        return manifest
    demoted = {
        feature: cast(CapabilityLevel, "unsupported")
        for feature in DSP_GATED_FEATURES
        if getattr(manifest, feature) == "emulated"
    }
    if not demoted:
        return manifest.model_copy()
    return manifest.model_copy(update=demoted)
