"""TTS capability manifest and provider templates (CSI-03)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, cast

from pydantic import Field

from pda_speech.base import SpeechModel

CapabilityLevel = Literal["native", "approximate", "emulated", "unsupported", "unknown"]
StyleMode = Literal["none", "instruction", "preset"]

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


def unavailable_manifest(provider: str, model: str = "") -> CapabilityManifest:
    return CapabilityManifest(
        provider=provider or "unknown",
        model=model,
        verification_status="unverified",
        **{field: cast(CapabilityLevel, "unsupported") for field in _CAPABILITY_FIELDS},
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
) -> CapabilityManifest:
    """Build a manifest from the runtime TTS capability contract.

    ``SpeechRequest`` carries text, voice, language and style only. Expression
    features (rate, pitch, volume, breathiness, vocalizations) cannot be sent,
    so they are always unsupported. Pauses are emulated with silence PCM by the
    preview synthesizer. Instruction-family features are approximate because
    they travel as a single style string; preset providers map emotion to a
    fixed preset instead of accepting free-form instructions.
    """
    del voices, supports_timing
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
    return CapabilityManifest(
        provider=provider or "unknown",
        model=model,
        verification_status="unverified",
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
        **{
            field: cast(CapabilityLevel, "unsupported")
            for field in _VOCALIZATION_FIELDS
        },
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
