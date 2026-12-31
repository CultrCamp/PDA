"""Deterministic expression compiler with capability loss reporting (CSI-03)."""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import Field

from pda_emotion.canonical import CanonicalEmotionLabel
from pda_speech.base import RoundedFloat, SpeechModel
from pda_speech.capabilities import CapabilityLevel, CapabilityManifest
from pda_speech.ir import ALLOWED_STYLE_TAGS, Delivery, SegmentEmotion, SpeechIR
from pda_speech.profile import VocalizationEvent
from pda_speech.templates import MappingTemplate, TemplateFamily, get_template
from pda_speech.text import has_control_characters

FeatureStatus = Literal["applied", "approximate", "omitted"]

PRESET_BY_EMOTION: dict[CanonicalEmotionLabel, str] = {
    "neutral": "normal",
    "joy": "happy",
    "sadness": "sad",
    "anger": "angry",
    "fear": "sad",
    "surprise": "toneup",
    "disgust": "angry",
    "affection": "happy",
    "relief": "normal",
    "embarrassment": "tonedown",
    "curiosity": "toneup",
    "amusement": "happy",
    "gratitude": "happy",
    "concern": "sad",
    "anticipation": "toneup",
    "calm": "normal",
    "pride": "happy",
    "shyness": "tonedown",
    "focus": "normal",
    "sleepiness": "tonedown",
}


class CompiledSpeechSegment(SpeechModel):
    id: str = Field(min_length=1, max_length=64)
    type: Literal["speech", "pause", "vocalization"]
    text: str | None = None
    duration_ms: int | None = Field(default=None, ge=0, le=10000)
    event: VocalizationEvent | None = None
    intensity: RoundedFloat | None = Field(default=None, ge=0.0, le=1.0)
    style: tuple[str, ...] = ()
    emotion: SegmentEmotion | None = None


class CompiledSpeech(SpeechModel):
    schema_version: Literal["1.0"] = "1.0"
    template_id: str
    template_family: TemplateFamily
    provider: str
    model: str
    voice: str | None = None
    ir_digest: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    language: str
    delivery: Delivery
    instruction: str | None = None
    preset_style: str | None = None
    segments: tuple[CompiledSpeechSegment, ...]


class LossReport(SpeechModel):
    features: dict[str, FeatureStatus] = Field(default_factory=dict)
    warnings: tuple[str, ...] = ()


class CompilationResult(SpeechModel):
    speech: CompiledSpeech
    losses: LossReport

    @property
    def compiled(self) -> CompiledSpeech:
        return self.speech

    @property
    def warnings(self) -> tuple[str, ...]:
        return self.losses.warnings


def _capability_status(level: CapabilityLevel) -> FeatureStatus:
    if level in ("native", "emulated"):
        return "applied"
    if level == "approximate":
        return "approximate"
    return "omitted"


def _instruction_status(level: CapabilityLevel) -> FeatureStatus:
    """Instruction-family output is always approximate, never truly applied."""
    if level in ("native", "emulated", "approximate"):
        return "approximate"
    return "omitted"


def _digest_ir(ir: SpeechIR) -> str:
    payload = json.dumps(
        ir.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _validate_voice(voice: str | None) -> str | None:
    if voice is None:
        return None
    if not isinstance(voice, str):
        raise TypeError("voice identifier must be a string")
    stripped = voice.strip()
    if not stripped or len(stripped) > 200 or has_control_characters(stripped):
        raise ValueError("voice identifier is invalid")
    return stripped


def _sanitize_extra_warnings(
    extra_warnings: tuple[str, ...],
    ir: SpeechIR,
) -> list[str]:
    speech_texts = tuple(
        segment.text for segment in ir.segments if segment.type == "speech"
    )
    forbidden: set[str] = set()
    for text in speech_texts:
        forbidden.add(text)
        for token in text.split():
            cleaned = token.strip(".,!?;:'\"()[]{}。！？")
            if len(cleaned) >= 4:
                forbidden.add(cleaned)
    joined = "".join(speech_texts)
    if joined:
        forbidden.add(joined)

    sanitized: list[str] = []
    for warning in extra_warnings:
        if not isinstance(warning, str):
            sanitized.append("warning_redacted")
            continue
        candidate = warning.strip()
        if not candidate or len(candidate) > 200 or has_control_characters(candidate):
            sanitized.append("warning_redacted")
            continue
        if any(item and item in candidate for item in forbidden):
            sanitized.append("warning_redacted")
            continue
        sanitized.append(candidate)
    return sanitized


class SpeechCompiler:
    """Compile a validated SpeechIR using only verified templates and capabilities."""

    def compile(
        self,
        ir: SpeechIR,
        *,
        capabilities: CapabilityManifest,
        template: MappingTemplate | str,
        voice: str | None = None,
        extra_warnings: tuple[str, ...] = (),
    ) -> CompilationResult:
        if not isinstance(ir, SpeechIR):
            raise TypeError("ir must be a SpeechIR")
        if not isinstance(capabilities, CapabilityManifest):
            raise TypeError("capabilities must be a CapabilityManifest")
        resolved_template = (
            get_template(template) if isinstance(template, str) else template
        )
        if not isinstance(resolved_template, MappingTemplate):
            raise TypeError("template must be a MappingTemplate")
        validated_voice = _validate_voice(voice)

        features: dict[str, FeatureStatus] = {}
        generated_warnings: list[str] = []

        def add_warning(code: str) -> None:
            if code not in generated_warnings:
                generated_warnings.append(code)

        def record(name: str, status: FeatureStatus, requested: bool) -> None:
            features[name] = status
            if requested and status != "applied":
                add_warning(f"feature_{status}:{name}")

        unknown_styles = [
            tag for tag in ir.delivery.style if tag not in ALLOWED_STYLE_TAGS
        ]
        if unknown_styles:
            add_warning("style_ignored:unknown")
        requested_styles = tuple(
            dict.fromkeys(tag for tag in ir.delivery.style if tag in ALLOWED_STYLE_TAGS)
        )

        has_pause = any(segment.type == "pause" for segment in ir.segments)
        vocal_events = [
            segment.event for segment in ir.segments if segment.type == "vocalization"
        ]
        has_vocalization = bool(vocal_events)
        has_speech_emotion = any(
            segment.type == "speech" and segment.emotion is not None
            for segment in ir.segments
        )
        style_requested = bool(ir.delivery.style)

        record("text", "applied", False)
        record("language", _capability_status(capabilities.language), True)
        # SpeechRequest only carries text, voice, language and style. Expression
        # parameters cannot be transmitted, so they are never reported applied.
        record("rate", "omitted", True)
        record("pitch", "omitted", True)
        record("volume", "omitted", True)
        record("breathiness", "omitted", ir.delivery.breathiness > 0.0)
        record("pitch_variation", "omitted", True)
        record("transition_smoothing", "omitted", True)
        record("preserve_voice_identity", "omitted", True)
        record("pause", _capability_status(capabilities.pause), has_pause)
        record("vocalization", "omitted", has_vocalization)

        if resolved_template.family == "basic":
            record(
                "emotion",
                "omitted",
                ir.emotion.primary != "neutral" or ir.emotion.secondary is not None,
            )
            record("emotion_intensity", "omitted", True)
            record("style", "omitted", style_requested)
            record("segment_emotion", "omitted", has_speech_emotion)
            record("instruction", "omitted", False)
            record("preset", "omitted", False)
        elif resolved_template.family == "instruction":
            record("emotion", _instruction_status(capabilities.emotion), True)
            record(
                "emotion_intensity",
                _instruction_status(capabilities.emotion_intensity),
                True,
            )
            record(
                "style",
                _instruction_status(capabilities.instruction),
                style_requested,
            )
            record(
                "segment_emotion",
                _instruction_status(capabilities.segment_emotion),
                has_speech_emotion,
            )
            record(
                "instruction",
                _instruction_status(capabilities.instruction),
                True,
            )
            record("preset", "omitted", False)
        else:
            preset_status = _capability_status(capabilities.preset)
            record("preset", preset_status, True)
            record(
                "emotion",
                "approximate" if preset_status != "omitted" else "omitted",
                True,
            )
            record("emotion_intensity", "omitted", True)
            record("style", "omitted", style_requested)
            record("segment_emotion", "omitted", has_speech_emotion)
            record("instruction", "omitted", False)

        instruction_allowed = resolved_template.family == "instruction"
        style_applied = instruction_allowed and features["style"] in (
            "applied",
            "approximate",
        )
        segment_emotion_applied = instruction_allowed and features[
            "segment_emotion"
        ] in ("applied", "approximate")

        compiled_segments: list[CompiledSpeechSegment] = []
        for segment in ir.segments:
            if segment.type == "speech":
                compiled_segments.append(
                    CompiledSpeechSegment(
                        id=segment.id,
                        type="speech",
                        text=segment.text,
                        style=requested_styles if style_applied else (),
                        emotion=segment.emotion if segment_emotion_applied else None,
                    )
                )
            elif segment.type == "pause" and features["pause"] != "omitted":
                compiled_segments.append(
                    CompiledSpeechSegment(
                        id=segment.id,
                        type="pause",
                        duration_ms=segment.duration_ms,
                    )
                )
        instruction: str | None = None
        if (
            resolved_template.family == "instruction"
            and features["instruction"] != "omitted"
        ):
            effective_intensity = ir.emotion.intensity
            for segment in ir.segments:
                if segment.type == "speech" and segment.emotion is not None:
                    effective_intensity = segment.emotion.intensity
                    break
            parts = [
                f"language={ir.language}",
                f"emotion={ir.emotion.primary}",
            ]
            if ir.emotion.secondary is not None:
                parts.append(f"secondary={ir.emotion.secondary}")
            parts.append(f"intensity={effective_intensity:.2f}")
            if requested_styles:
                parts.append(f"style={','.join(requested_styles)}")
            if ir.intent != "neutral":
                parts.append(f"intent={ir.intent}")
            instruction = "; ".join(parts)

        preset_style: str | None = None
        if resolved_template.family == "preset" and features["preset"] != "omitted":
            preset_style = PRESET_BY_EMOTION[ir.emotion.primary]

        combined_warnings: list[str] = []
        for code in [
            *generated_warnings,
            *_sanitize_extra_warnings(extra_warnings, ir),
        ]:
            if code not in combined_warnings:
                combined_warnings.append(code)

        compiled = CompiledSpeech(
            template_id=resolved_template.template_id,
            template_family=resolved_template.family,
            provider=capabilities.provider,
            model=capabilities.model,
            voice=validated_voice,
            ir_digest=_digest_ir(ir),
            language=ir.language,
            delivery=ir.delivery,
            instruction=instruction,
            preset_style=preset_style,
            segments=tuple(compiled_segments),
        )
        losses = LossReport(
            features=features,
            warnings=tuple(combined_warnings),
        )
        return CompilationResult(speech=compiled, losses=losses)
