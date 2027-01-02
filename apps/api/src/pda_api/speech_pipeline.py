"""Shared utterance speech pipeline for text and voice turns (CSI-06, issue #49).

The utterance snapshot fixes the active character, speech profile, emotion,
bindings and capabilities once per utterance. Phrases are validated by the
speech director before synthesis, synthesized through the shared capability
resolver with same-character fallback, and published as ephemeral events.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import aclosing, suppress
from dataclasses import dataclass, replace
from time import monotonic
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from pda_api.speech_usage import record_speech_usage
from pda_api.voice_providers import (
    SpeechProviderTarget,
    resolve_speech_binding_target,
    resolve_speech_target,
    speech_preferences,
)
from pda_emotion.canonical import CanonicalEmotion, canonical_emotion
from pda_logging.redaction import classify_exception
from pda_persistence.auth import AuthUnavailable
from pda_persistence.characters import CharacterBundle, CharacterConflict
from pda_persistence.chat import ChatMissing, ChatUnavailable
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
    TTSProvider,
)
from pda_providers.speech_text import SpeechTextFilter, strip_non_speech_text
from pda_speech import (
    BindingFailure,
    BindingRole,
    CapabilityResolver,
    CharacterSpeechProfile,
    CompilationResult,
    CompiledSpeech,
    CompiledSpeechSegment,
    LossReport,
    ResolutionResult,
    SpeechBinding,
    SpeechDirector,
    SpeechIR,
    SpeechPlan,
    STTRequestTracker,
    TTSRequestTracker,
    VocalizationEvent,
    VocalizationSegment,
    default_profile,
    has_control_characters,
    manifest_from_capabilities,
)
from pda_speech.capabilities import CapabilityManifest
from pda_speech.instrumentation import emit_expression_loss

logger = logging.getLogger(__name__)

SAMPLE_RATE = 24000
SUPPORTED_TTS_SAMPLE_RATES = frozenset({24000, 32000})
MAX_CHUNK_BYTES = 8192
MAX_AUDIO_BYTES = SAMPLE_RATE * 2 * 60
MAX_SENTENCE_CHARS = 300
MAX_PENDING_PHRASES = 8
MAX_PENDING_CHARS = 4000
TTS_PHRASE_TIMEOUT_SECONDS = 20.0
CHARACTER_WATCH_INTERVAL_SECONDS = 0.25
ALLOWED_PRESETS: frozenset[str] = frozenset(
    {"normal", "happy", "sad", "angry", "whisper", "toneup", "tonedown"}
)

_SENTENCE_BOUNDARY = re.compile(r"[.!?。！？](?:\s|$)")

type SynthesisResult = Literal["ok", "failed", "cancelled", "limited", "skipped"]
type CapabilityKey = tuple[UUID | None, str]

_NEUTRAL_EMOTION = CanonicalEmotion(
    primary="neutral",
    secondary=None,
    intensity=0.0,
    valence=0.0,
    arousal=0.35,
    dominance=0.5,
)


def split_sentences(pending: str) -> tuple[list[str], str]:
    """Split streamed text into sentences exactly as the voice path does."""
    sentences: list[str] = []
    while pending:
        match = _SENTENCE_BOUNDARY.search(pending)
        cut = (
            match.end()
            if match
            else MAX_SENTENCE_CHARS
            if len(pending) >= MAX_SENTENCE_CHARS
            else 0
        )
        if not cut:
            break
        sentences.append(pending[:cut])
        pending = pending[cut:]
    return sentences, pending


def error_code(exc: Exception) -> str:
    if isinstance(exc, SpeechProviderError):
        return exc.code
    if isinstance(exc, TimeoutError):
        return "timeout"
    return "provider_unavailable"


def record_request_failure(
    tracker: STTRequestTracker | TTSRequestTracker,
    exc: BaseException,
) -> None:
    """Record a failed speech request with a sanitized reason only."""
    if isinstance(exc, SpeechProviderError):
        tracker.failed(reason=exc.code)
        return
    tracker.failed(error=exc)


async def resolve_emotion_voice_style(app: FastAPI, owner_id: UUID) -> str | None:
    """Return the validated voice style for the current emotion expression, if strong enough."""
    service = getattr(app.state, "emotion", None)
    if service is None:
        return None
    try:
        snapshot = await service.snapshot_for_owner(owner_id)
        setting = await service.get_expression_intensity(owner_id)
    except Exception:  # noqa: BLE001 - speech must degrade cleanly.
        logger.debug("emotion_voice_style_unavailable", exc_info=False)
        return None
    plan = snapshot.expression
    if plan.voice_style == "normal":
        return None
    if plan.intensity * setting < 0.15:
        return None
    return plan.voice_style


class SpeechErrorReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    binding_index: int = Field(ge=0)
    role: BindingRole
    provider_id: UUID | None = None
    provider_key: str | None = None
    model_id: str = ""
    voice: str | None = None
    stage: Literal["resolve", "capabilities", "synthesize"]
    code: str = Field(min_length=1, max_length=128)


class _CallableCapabilityLookup(Mapping[CapabilityKey, CapabilityManifest]):
    """Mapping facade over a callable manifest injection point."""

    def __init__(
        self,
        injected: Callable[[CapabilityKey], CapabilityManifest | None],
        base: Mapping[CapabilityKey, CapabilityManifest],
    ) -> None:
        self._injected = injected
        self._base = base

    def __getitem__(self, key: CapabilityKey) -> CapabilityManifest:
        value = self._injected(key)
        if value is None:
            value = self._base.get(key)
        if value is None:
            raise KeyError(key)
        return value

    def __iter__(self) -> Iterator[CapabilityKey]:
        return iter(self._base)

    def __len__(self) -> int:
        return len(self._base)


def append_warnings(report: LossReport, warnings: Iterable[str]) -> LossReport:
    merged = list(report.warnings)
    for warning in warnings:
        if warning not in merged:
            merged.append(warning)
    return report.model_copy(update={"warnings": tuple(merged)})


_REQUIRED_FEATURE_PREFIX = "required_feature_unsatisfied:"


def _required_feature_failure(warnings: Iterable[str]) -> str | None:
    for warning in warnings:
        if isinstance(warning, str) and warning.startswith(_REQUIRED_FEATURE_PREFIX):
            return warning
    return None


def _loss_counts(loss: LossReport) -> dict[str, int]:
    counts = {"applied": 0, "approximate": 0, "omitted": 0}
    for status in loss.features.values():
        if status in counts:
            counts[status] += 1
    return counts


def _resolution_loss(
    resolution: ResolutionResult,
    phrase: SpeechPhrase,
    snapshot: UtteranceSnapshot,
) -> LossReport | None:
    """Merge the first available compilation with plan/snapshot/resolution warnings."""

    for evaluation in resolution.bindings:
        compilation = evaluation.compilation
        if compilation is None:
            continue
        loss = append_warnings(
            compilation.losses,
            phrase.plan.warnings if phrase.plan is not None else (),
        )
        loss = append_warnings(loss, snapshot.warnings)
        loss = append_warnings(loss, resolution.warnings)
        return loss
    return None


def _request_style(compiled: CompiledSpeech) -> str | None:
    if compiled.template_family == "instruction":
        return compiled.instruction
    if compiled.template_family == "preset":
        style = compiled.preset_style
        return style if style in ALLOWED_PRESETS else None
    return None


def _log_preview_failure(
    event: str,
    character_id: UUID | None,
    trace_id: UUID,
    exc: BaseException,
) -> None:
    logger.warning(
        "%s character_id=%s trace_id=%s error=%s",
        event,
        character_id if character_id is not None else "-",
        trace_id,
        type(exc).__name__,
    )


def _manifest_for_target(
    target: SpeechProviderTarget,
    capabilities: SpeechCapabilities,
) -> CapabilityManifest:
    return manifest_from_capabilities(
        target.adapter_type,
        target.model,
        supports_language=capabilities.supports_language,
        supports_style=capabilities.supports_style,
        voices=capabilities.voices,
        supports_timing=capabilities.supports_timing,
    )


@dataclass(slots=True)
class CandidateResolution:
    bindings: list[SpeechBinding]
    targets: list[SpeechProviderTarget | None]
    capabilities: list[SpeechCapabilities | None]
    manifests: dict[CapabilityKey, CapabilityManifest]
    errors: list[SpeechErrorReport]
    fallback_codes: list[str]
    resolution_codes: list[str | None]


async def _preview_candidates(
    app: FastAPI,
    owner_id: UUID,
    character: CharacterBundle | None,
    profile: CharacterSpeechProfile,
    trace_id: UUID,
) -> CandidateResolution:
    bindings: list[SpeechBinding] = []
    targets: list[SpeechProviderTarget | None] = []
    capability_results: list[SpeechCapabilities | None] = []
    manifests: dict[CapabilityKey, CapabilityManifest] = {}
    errors: list[SpeechErrorReport] = []
    fallback_codes: list[str] = []
    resolution_codes: list[str | None] = []
    character_id = character.id if character is not None else None

    primary_target: SpeechProviderTarget | None = None
    primary_caps: SpeechCapabilities | None = None
    primary_manifest: CapabilityManifest | None = None
    try:
        primary_target = await resolve_speech_target(
            app, owner_id, "tts", character=character
        )
        primary_caps = await cast(TTSProvider, primary_target.provider).capabilities()
        primary_manifest = _manifest_for_target(primary_target, primary_caps)
    except Exception as exc:  # noqa: BLE001 - speech degrades to fallback/text.
        _log_preview_failure(
            "speech_preview_tts_unavailable",
            character_id,
            trace_id,
            exc,
        )
        failed_provider_id = (
            primary_target.provider_id if primary_target is not None else None
        )
        failed_provider_key = (
            primary_target.provider_key if primary_target is not None else None
        )
        failed_model = primary_target.model if primary_target is not None else ""
        failed_voice = (
            primary_target.voice
            if primary_target is not None
            else character.voice.voice
            if character is not None
            else None
        )
        fallback_codes.append("tts_unavailable")
        resolution_codes.append(error_code(exc))
        errors.append(
            SpeechErrorReport(
                binding_index=0,
                role="primary",
                provider_id=failed_provider_id,
                provider_key=failed_provider_key,
                model_id=failed_model,
                voice=failed_voice,
                stage="resolve" if primary_target is None else "capabilities",
                code="tts_unavailable",
            )
        )
        primary_binding = SpeechBinding(
            role="primary",
            provider_id=failed_provider_id,
            model_id=failed_model,
            voice=failed_voice,
            language=profile.baseline.language,
            region=None,
            configuration_version=profile.version,
        )
        bindings.append(primary_binding)
        targets.append(None)
        capability_results.append(None)
        primary_target = None
        primary_caps = None
        primary_manifest = None
    else:
        resolution_codes.append(None)
        primary_binding = SpeechBinding(
            role="primary",
            provider_id=primary_target.provider_id,
            model_id=primary_target.model,
            voice=primary_target.voice,
            language=profile.baseline.language,
            region=None,
            configuration_version=profile.version,
        )
        bindings.append(primary_binding)
        targets.append(primary_target)
        capability_results.append(primary_caps)
        manifests[(primary_binding.provider_id, primary_binding.model_id)] = (
            primary_manifest
        )

    for fallback in profile.fallback_bindings:
        index = len(bindings)
        bindings.append(fallback)
        targets.append(None)
        capability_results.append(None)
        if fallback.provider_id is None:
            resolution_codes.append("tts_unavailable")
            continue
        try:
            fallback_target = await resolve_speech_binding_target(
                app,
                owner_id,
                provider_id=fallback.provider_id,
                model=fallback.model_id,
                voice=fallback.voice,
                character=character,
            )
            fallback_caps = await cast(
                TTSProvider, fallback_target.provider
            ).capabilities()
            fallback_manifest = _manifest_for_target(fallback_target, fallback_caps)
        except Exception as exc:  # noqa: BLE001 - resolver evaluates this binding.
            _log_preview_failure(
                "speech_preview_fallback_unavailable",
                character_id,
                trace_id,
                exc,
            )
            resolution_codes.append(error_code(exc))
        else:
            targets[index] = fallback_target
            capability_results[index] = fallback_caps
            manifests[(fallback.provider_id, fallback.model_id)] = fallback_manifest
            resolution_codes.append(None)

    return CandidateResolution(
        bindings=bindings,
        targets=targets,
        capabilities=capability_results,
        manifests=manifests,
        errors=errors,
        fallback_codes=fallback_codes,
        resolution_codes=resolution_codes,
    )


def _capability_lookup(
    manifests: Mapping[CapabilityKey, CapabilityManifest],
    injected: object,
) -> Mapping[CapabilityKey, CapabilityManifest]:
    if isinstance(injected, Mapping):
        merged: dict[CapabilityKey, CapabilityManifest] = dict(manifests)
        for key, value in injected.items():
            merged[key] = value
        return merged
    if callable(injected):
        injected_lookup = cast(
            Callable[[CapabilityKey], CapabilityManifest | None], injected
        )
        return _CallableCapabilityLookup(injected_lookup, manifests)
    return manifests


def _recent_vocalizations(
    app: FastAPI,
    owner_id: UUID,
    character_id: str,
) -> tuple[VocalizationEvent, ...]:
    histories = getattr(app.state, "speech_utterance_history", None)
    if not isinstance(histories, dict):
        return ()
    history: deque[VocalizationEvent] | None = histories.get((owner_id, character_id))
    if history is None:
        return ()
    return tuple(history)


def _record_vocalizations(
    app: FastAPI,
    owner_id: UUID,
    character_id: str,
    phrase: SpeechPhrase,
) -> None:
    if phrase.plan is None:
        return
    events = [
        segment.event
        for segment in phrase.plan.ir.segments
        if isinstance(segment, VocalizationSegment)
    ]
    if not events:
        return
    histories = getattr(app.state, "speech_utterance_history", None)
    if not isinstance(histories, dict):
        histories = {}
        app.state.speech_utterance_history = histories
    key = (owner_id, character_id)
    history: deque[VocalizationEvent] | None = histories.get(key)
    if history is None:
        history = deque(maxlen=3)
        histories[key] = history
    history.extend(events)


@dataclass(frozen=True, slots=True)
class UtteranceSnapshot:
    owner_id: UUID
    generation_id: UUID
    utterance_id: UUID
    character_id: str
    character_version: int
    profile: CharacterSpeechProfile
    emotion: CanonicalEmotion
    emotion_voice_style: str | None
    voice_style: str | None
    language: str
    candidates: tuple[SpeechBinding, ...]
    manifests: Mapping[CapabilityKey, CapabilityManifest]
    expression: str = "neutral"
    targets: tuple[SpeechProviderTarget | None, ...] = ()
    capabilities: tuple[SpeechCapabilities | None, ...] = ()
    resolution_codes: tuple[str | None, ...] = ()
    recent_vocalizations: tuple[VocalizationEvent, ...] = ()
    warnings: tuple[str, ...] = ()
    character_generation_id: UUID | None = None
    character_epoch: int | None = None


async def active_character_context(
    app: FastAPI, owner_id: UUID
) -> tuple[CharacterBundle | None, UUID | None, int | None]:
    """Read the active character plus its durable generation/epoch when available."""
    characters = getattr(app.state, "characters", None)
    if characters is None:
        return None, None, None
    active_state = getattr(characters, "active_state", None)
    if callable(active_state):
        try:
            state = await active_state(owner_id)
        except CharacterConflict as exc:
            if str(exc) != "character_mapping_required":
                exception_class, reason = classify_exception(exc)
                logger.debug(
                    "utterance_character_conflict exception_class=%s reason=%s",
                    exception_class,
                    reason,
                )
            return None, None, None
        except Exception:  # noqa: BLE001 - speech falls back to the default identity.
            logger.debug("utterance_character_state_unavailable", exc_info=False)
            return None, None, None
        return (
            state.character,
            state.active.generation_id,
            int(state.active.epoch),
        )
    try:
        character = await characters.active(owner_id)
    except Exception:  # noqa: BLE001 - speech falls back to the default identity.
        logger.debug("utterance_character_unavailable", exc_info=False)
        return None, None, None
    return character, None, None


def _character_event_fields(
    snapshot: UtteranceSnapshot,
) -> dict[str, Any]:
    if (
        snapshot.character_id == "pda.default"
        and snapshot.character_generation_id is None
    ):
        return {}
    return {
        "character_generation_id": (
            str(snapshot.character_generation_id)
            if snapshot.character_generation_id is not None
            else None
        ),
        "character_epoch": snapshot.character_epoch,
    }


async def snapshot_utterance(
    app: FastAPI,
    owner_id: UUID,
    *,
    generation_id: UUID,
) -> UtteranceSnapshot:
    """Fix character, profile, emotion, bindings and capabilities for one utterance."""
    utterance_id = uuid4()
    warnings: list[str] = []

    (
        character,
        character_generation_id,
        character_epoch,
    ) = await active_character_context(app, owner_id)

    profile: CharacterSpeechProfile | None = None
    profile_store = getattr(app.state, "speech_profiles", None)
    if character is not None and profile_store is not None:
        try:
            profile = await profile_store.get(owner_id, character.id)
        except Exception:  # noqa: BLE001 - speech falls back to the default profile.
            logger.debug("utterance_profile_unavailable", exc_info=False)
            profile = None
    if profile is None:
        profile = default_profile(character.id if character is not None else None)
        warnings.append("profile_default_fallback")
    elif profile.version == 0:
        warnings.append("profile_default_fallback")

    emotion = _NEUTRAL_EMOTION
    expression = "neutral"
    emotion_service = getattr(app.state, "emotion", None)
    if character is not None and emotion_service is not None:
        try:
            emotion_snapshot = await emotion_service.snapshot(character.persona_id)
            emotion = canonical_emotion(emotion_snapshot)
            expression = emotion_snapshot.expression.expression
        except Exception:  # noqa: BLE001 - speech degrades to neutral emotion.
            logger.debug("utterance_emotion_unavailable", exc_info=False)
            emotion = _NEUTRAL_EMOTION
            expression = "neutral"

    emotion_voice_style = await resolve_emotion_voice_style(app, owner_id)
    voice_style = character.voice.style if character is not None else None
    try:
        preferences = await speech_preferences(app, owner_id)
        language = preferences["language"] or "ko"
    except Exception:  # noqa: BLE001 - speech defaults to Korean language tag.
        language = "ko"

    resolution = await _preview_candidates(
        app,
        owner_id,
        character,
        profile,
        generation_id,
    )
    manifests = _capability_lookup(
        resolution.manifests,
        getattr(app.state, "speech_capability_manifests", None),
    )
    recent = _recent_vocalizations(app, owner_id, profile.character_id)

    return UtteranceSnapshot(
        owner_id=owner_id,
        generation_id=generation_id,
        utterance_id=utterance_id,
        character_id=str(character.id) if character is not None else "pda.default",
        character_version=character.version if character is not None else 0,
        profile=profile,
        emotion=emotion,
        expression=expression,
        emotion_voice_style=emotion_voice_style,
        voice_style=voice_style,
        language=language,
        candidates=tuple(resolution.bindings),
        manifests=manifests,
        targets=tuple(resolution.targets),
        capabilities=tuple(resolution.capabilities),
        resolution_codes=tuple(resolution.resolution_codes),
        recent_vocalizations=recent,
        warnings=tuple(warnings),
        character_generation_id=character_generation_id,
        character_epoch=character_epoch,
    )


@dataclass(frozen=True, slots=True)
class SpeechPhrase:
    index: int
    raw_text: str
    plan_text: str
    plan: SpeechPlan | None
    committed: bool = False
    warnings: tuple[str, ...] = ()

    @property
    def speakable(self) -> bool:
        return bool(self.plan_text) and self.plan is not None

    def mark_committed(self) -> SpeechPhrase:
        if self.committed:
            return self
        return replace(self, committed=True)


def plan_phrase(
    snapshot: UtteranceSnapshot,
    phrase: str | SpeechPhrase,
    proposal: Mapping[str, Any] | None = None,
    *,
    index: int | None = None,
) -> SpeechPhrase:
    """Validate one phrase through the speech director using the fixed snapshot."""
    if isinstance(phrase, SpeechPhrase):
        if phrase.committed:
            return phrase
        raw_text = phrase.raw_text
        resolved_index = phrase.index if index is None else index
    else:
        raw_text = phrase
        resolved_index = 0 if index is None else index

    spoken = strip_non_speech_text(raw_text)
    plan_text = spoken.strip()
    for control in "\r\n\t":
        plan_text = plan_text.replace(control, " ")
    if not plan_text:
        return SpeechPhrase(
            index=resolved_index,
            raw_text=raw_text,
            plan_text="",
            plan=None,
        )
    try:
        plan = SpeechDirector().plan(
            profile=snapshot.profile,
            emotion=snapshot.emotion,
            text=plan_text,
            character_version=snapshot.character_version,
            proposal=proposal,
            utterance_id=snapshot.utterance_id,
            generation_id=snapshot.generation_id,
            recent_vocalizations=snapshot.recent_vocalizations,
        )
    except ValueError, TypeError:
        return SpeechPhrase(
            index=resolved_index,
            raw_text=raw_text,
            plan_text="",
            plan=None,
        )
    return SpeechPhrase(
        index=resolved_index,
        raw_text=raw_text,
        plan_text=plan_text,
        plan=plan,
        warnings=plan.warnings,
    )


def sanitize_loss_warnings(
    warnings: Iterable[str],
    ir: SpeechIR,
) -> list[str]:
    """Redact warning entries that could leak speech text or unsafe values."""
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
    for warning in warnings:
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


def _estimate_duration_ms(text: str, rate: float) -> int:
    safe_rate = max(0.5, rate)
    return max(1, round(len(text) * 1000 / (5.0 * safe_rate)))


def _voice_plan_payload(
    snapshot: UtteranceSnapshot,
    phrase: SpeechPhrase,
    *,
    segment: CompiledSpeechSegment,
    segment_id: str,
    segment_index: int,
    binding: SpeechBinding,
    binding_index: int,
    compilation: CompilationResult,
    manifest: CapabilityManifest | None,
    sample_rate: int,
    resolution_warnings: tuple[str, ...] = (),
) -> dict[str, Any]:
    assert phrase.plan is not None
    ir = phrase.plan.ir
    loss = append_warnings(compilation.losses, phrase.plan.warnings)
    loss = append_warnings(loss, snapshot.warnings)
    loss = append_warnings(loss, resolution_warnings)
    warnings = sanitize_loss_warnings(loss.warnings, ir)
    ir_segment = next(
        (
            item
            for item in ir.segments
            if item.id == segment.id and item.type == "speech"
        ),
        None,
    )
    segment_emotion = (
        ir_segment.emotion
        if ir_segment is not None and ir_segment.type == "speech"
        else None
    )
    intensity = (
        segment_emotion.intensity
        if segment_emotion is not None
        else ir.emotion.intensity
    )
    provider = (
        manifest.provider if manifest is not None else compilation.speech.provider
    )
    return {
        "generation_id": str(snapshot.generation_id),
        "utterance_id": str(snapshot.utterance_id),
        "segment_id": segment_id,
        "segment_index": segment_index,
        "sentence_index": phrase.index,
        "character_id": snapshot.character_id,
        "character_version": snapshot.character_version,
        **_character_event_fields(snapshot),
        "speech_config_id": ir.speech_config_id,
        "profile_version": ir.profile_version,
        "mapping_version": ir.mapping_version,
        "voice_profile_id": ir.voice_profile_id,
        "binding": {
            "role": binding.role,
            "provider": provider,
            "model": binding.model_id or compilation.speech.model,
            "voice_id": binding.voice,
            "binding_index": binding_index,
            "provider_id": (
                str(binding.provider_id) if binding.provider_id is not None else None
            ),
        },
        "plan": {
            "kind": "speech",
            "segment_type": segment.type,
            "emotion": ir.emotion.primary,
            "expression": snapshot.expression,
            "motion": "speaking",
            "intensity": intensity,
            "style": list(ir.delivery.style),
            "duration_ms": _estimate_duration_ms(phrase.plan_text, ir.delivery.rate),
        },
        "loss_report": {
            "features": dict(loss.features),
            "warnings": warnings,
        },
        "timing_source": "estimated",
        "audio": {
            "encoding": "pcm_s16le",
            "format": "pcm_s16le",
            "sample_rate": sample_rate,
            "channels": 1,
        },
    }


def _chunk_payload(
    snapshot: UtteranceSnapshot,
    *,
    audio: bytes,
    sample_rate: int,
    segment_id: str,
    segment_index: int,
) -> dict[str, Any]:
    return {
        "audio": base64.b64encode(audio).decode(),
        "sample_rate": sample_rate,
        "format": "pcm_s16le",
        "encoding": "pcm_s16le",
        "channels": 1,
        "generation_id": str(snapshot.generation_id),
        "utterance_id": str(snapshot.utterance_id),
        "segment_id": segment_id,
        "segment_index": segment_index,
        "timing_source": "estimated",
        **_character_event_fields(snapshot),
    }


def _initial_failure_code(
    snapshot: UtteranceSnapshot,
    resolution: ResolutionResult,
) -> str:
    required = _required_feature_failure(resolution.warnings)
    if required is not None:
        return required
    for code in snapshot.resolution_codes:
        if code:
            return code
    return "tts_unavailable"


class PhraseSynthesizer:
    """Resolve, compile and synthesize one planned phrase with same-character fallback."""

    def __init__(
        self, snapshot: UtteranceSnapshot, *, app: FastAPI | None = None
    ) -> None:
        self._snapshot = snapshot
        self._app = app

    async def _record_usage(
        self,
        *,
        target: SpeechProviderTarget,
        request_id: UUID,
        sample_rate: int,
        emitted: int,
        started: float,
        first_chunk_ms: int | None,
        outcome: str,
        error_code: str | None,
    ) -> None:
        app = self._app
        if app is None or target.provider_id is None:
            return
        measured = emitted > 0
        audio_seconds = round(emitted / (sample_rate * 2), 6) if measured else 0.0
        await record_speech_usage(
            app,
            self._snapshot.owner_id,
            capability="tts",
            target=target,
            request_id=request_id,
            outcome=outcome,
            error_code=error_code,
            audio_seconds=audio_seconds,
            measured=measured,
            latency_ms=int((monotonic() - started) * 1000),
            ttft_ms=first_chunk_ms,
            model=target.model or None,
        )

    async def synthesize(
        self,
        phrase: SpeechPhrase,
        *,
        emit_plan: Callable[[dict[str, Any]], Awaitable[None]],
        emit_chunk: Callable[[dict[str, Any]], Awaitable[None]],
        emit_failure: Callable[[str], Awaitable[None]],
        authorize: Callable[[], Awaitable[None]] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> SynthesisResult:
        if cancelled is not None and cancelled():
            return "cancelled"
        if not phrase.speakable or phrase.plan is None:
            return "skipped"
        snapshot = self._snapshot
        ir = phrase.plan.ir
        resolver = CapabilityResolver()
        failures: list[BindingFailure] = []
        last_code: str | None = None
        audio_state = {"emitted": False}

        def emit_loss(
            resolution: ResolutionResult,
            *,
            required_feature_failed: str | None = None,
            fallback_reason: str | None = None,
        ) -> None:
            loss = _resolution_loss(resolution, phrase, snapshot)
            counts = (
                _loss_counts(loss)
                if loss is not None
                else {"applied": 0, "approximate": 0, "omitted": 0}
            )
            emit_expression_loss(
                applied=counts["applied"],
                approximate=counts["approximate"],
                omitted=counts["omitted"],
                required_feature_failed=required_feature_failed,
                fallback_reason=fallback_reason,
            )

        while True:
            resolution = resolver.resolve(
                ir,
                snapshot.profile,
                snapshot.candidates,
                snapshot.manifests,
                failures=tuple(failures),
            )
            selected = resolution.selected
            selected_index = resolution.selected_index
            compilation = resolution.compilation
            if selected is None or selected_index is None or compilation is None:
                required_failed = _required_feature_failure(resolution.warnings)
                final_code = last_code or _initial_failure_code(snapshot, resolution)
                emit_loss(
                    resolution,
                    required_feature_failed=required_failed,
                    fallback_reason=resolution.text_fallback_reason or final_code,
                )
                await emit_failure(final_code)
                if final_code == "audio_limit" and not audio_state["emitted"]:
                    return "limited"
                return "failed"

            target = (
                snapshot.targets[selected_index]
                if selected_index < len(snapshot.targets)
                else None
            )
            capabilities = (
                snapshot.capabilities[selected_index]
                if selected_index < len(snapshot.capabilities)
                else None
            )
            if target is None or capabilities is None:
                code = "tts_unavailable"
                if selected_index < len(snapshot.resolution_codes):
                    recorded = snapshot.resolution_codes[selected_index]
                    if recorded:
                        code = recorded
                last_code = code
                failures.append(
                    BindingFailure(
                        code=code,
                        binding_index=selected_index,
                        provider_id=selected.provider_id,
                        model_id=selected.model_id,
                        voice=selected.voice,
                    )
                )
                continue

            manifest = snapshot.manifests.get((selected.provider_id, selected.model_id))
            try:
                result = await self._synthesize_binding(
                    phrase,
                    target=target,
                    capabilities=capabilities,
                    binding=selected,
                    binding_index=selected_index,
                    compilation=compilation,
                    manifest=manifest,
                    resolution_warnings=resolution.warnings,
                    emit_plan=emit_plan,
                    emit_chunk=emit_chunk,
                    authorize=authorize,
                    cancelled=cancelled,
                    audio_state=audio_state,
                )
            except HTTPException, AuthUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001 - provider failures fall back.
                code = error_code(exc)
                if audio_state["emitted"]:
                    emit_loss(resolution, fallback_reason=code)
                    await emit_failure(code)
                    return "failed"
                last_code = code
                failures.append(
                    BindingFailure(
                        code=code,
                        binding_index=selected_index,
                        provider_id=selected.provider_id,
                        model_id=selected.model_id,
                        voice=selected.voice,
                    )
                )
                continue
            if result == "cancelled":
                return "cancelled"
            emit_loss(resolution)
            return "ok"

    async def _synthesize_binding(
        self,
        phrase: SpeechPhrase,
        *,
        target: SpeechProviderTarget,
        capabilities: SpeechCapabilities,
        binding: SpeechBinding,
        binding_index: int,
        compilation: CompilationResult,
        manifest: CapabilityManifest | None,
        resolution_warnings: tuple[str, ...] = (),
        emit_plan: Callable[[dict[str, Any]], Awaitable[None]],
        emit_chunk: Callable[[dict[str, Any]], Awaitable[None]],
        authorize: Callable[[], Awaitable[None]] | None,
        cancelled: Callable[[], bool] | None,
        audio_state: dict[str, bool],
    ) -> str:
        snapshot = self._snapshot
        spoken = strip_non_speech_text(phrase.raw_text)
        if not spoken.strip():
            return "skipped"
        if (
            capabilities.audio_format != "pcm_s16le"
            or capabilities.sample_rate not in SUPPORTED_TTS_SAMPLE_RATES
        ):
            raise SpeechProviderError("unsupported_format")
        voice = target.voice if target.voice is not None else binding.voice
        if voice is not None and voice not in capabilities.voices:
            raise SpeechProviderError("unsupported_option")
        style = (
            snapshot.emotion_voice_style or snapshot.voice_style
            if capabilities.supports_style
            else None
        )
        language = snapshot.language if capabilities.supports_language else None
        request = SpeechRequest(
            uuid4(),
            spoken,
            voice,
            language,
            style,
        )
        speech_segments = [
            segment
            for segment in compilation.speech.segments
            if segment.type == "speech" and segment.text
        ]
        if not speech_segments:
            raise SpeechProviderError("compile_failed")
        segment = speech_segments[0]
        segment_index = next(
            (
                index
                for index, item in enumerate(compilation.speech.segments)
                if item.id == segment.id
            ),
            0,
        )
        segment_id = f"{phrase.index}:{segment.id}"
        plan_payload = _voice_plan_payload(
            snapshot,
            phrase,
            segment=segment,
            segment_id=segment_id,
            segment_index=segment_index,
            binding=binding,
            binding_index=binding_index,
            compilation=compilation,
            manifest=manifest,
            sample_rate=capabilities.sample_rate,
            resolution_warnings=resolution_warnings,
        )
        max_audio_bytes = capabilities.sample_rate * 2 * 60
        emitted = 0
        plan_emitted = False
        started = monotonic()
        first_chunk_ms: int | None = None
        provider = cast(TTSProvider, target.provider)
        estimated_audio_duration_ms = int(plan_payload["plan"]["duration_ms"])
        tracker = TTSRequestTracker(
            audio_duration_ms=estimated_audio_duration_ms,
            provider=target.adapter_type,
            model=target.model or binding.model_id or None,
            config_version=snapshot.profile.version,
        )
        tracker.started()

        def actual_audio_duration_ms() -> int:
            if emitted > 0 and capabilities.audio_format == "pcm_s16le":
                return round(emitted / (capabilities.sample_rate * 2) * 1000)
            return estimated_audio_duration_ms

        async def attempt() -> str:
            nonlocal emitted, plan_emitted, first_chunk_ms
            async with aclosing(provider.synthesize(request)) as stream:
                async for audio in stream:
                    if cancelled is not None and cancelled():
                        return "cancelled"
                    if not audio or len(audio) % 2:
                        raise SpeechProviderError("invalid_audio")
                    if first_chunk_ms is None:
                        first_chunk_ms = int((monotonic() - started) * 1000)
                    emitted += len(audio)
                    if emitted > max_audio_bytes:
                        raise SpeechProviderError("audio_limit")
                    if authorize is not None:
                        await authorize()
                    for start in range(0, len(audio), MAX_CHUNK_BYTES):
                        if cancelled is not None and cancelled():
                            return "cancelled"
                        if not plan_emitted:
                            await emit_plan(plan_payload)
                            plan_emitted = True
                        audio_state["emitted"] = True
                        chunk = audio[start : start + MAX_CHUNK_BYTES]
                        await emit_chunk(
                            _chunk_payload(
                                snapshot,
                                audio=chunk,
                                sample_rate=capabilities.sample_rate,
                                segment_id=segment_id,
                                segment_index=segment_index,
                            )
                        )
                        tracker.record_chunk(chunk)
            if cancelled is not None and cancelled():
                return "cancelled"
            if not emitted:
                raise SpeechProviderError("empty_audio")
            return "ok"

        try:
            result = await asyncio.wait_for(
                attempt(), timeout=TTS_PHRASE_TIMEOUT_SECONDS
            )
        except asyncio.CancelledError:
            tracker.set_audio_duration_ms(actual_audio_duration_ms())
            tracker.failed(reason="cancelled")
            await self._record_usage(
                target=target,
                request_id=request.request_id,
                sample_rate=capabilities.sample_rate,
                emitted=emitted,
                started=started,
                first_chunk_ms=first_chunk_ms,
                outcome="cancelled",
                error_code=None,
            )
            raise
        except Exception as exc:
            tracker.set_audio_duration_ms(actual_audio_duration_ms())
            record_request_failure(tracker, exc)
            await self._record_usage(
                target=target,
                request_id=request.request_id,
                sample_rate=capabilities.sample_rate,
                emitted=emitted,
                started=started,
                first_chunk_ms=first_chunk_ms,
                outcome="timeout" if isinstance(exc, TimeoutError) else "failed",
                error_code=error_code(exc),
            )
            raise
        tracker.set_audio_duration_ms(actual_audio_duration_ms())
        if result == "ok":
            tracker.finished(
                speech_ir=phrase.plan.ir if phrase.plan is not None else None
            )
        else:
            tracker.failed(reason="cancelled")
        await self._record_usage(
            target=target,
            request_id=request.request_id,
            sample_rate=capabilities.sample_rate,
            emitted=emitted,
            started=started,
            first_chunk_ms=first_chunk_ms,
            outcome="succeeded" if result == "ok" else "cancelled",
            error_code=None,
        )
        return result


class TerminalGuard:
    """Guarantee one terminal speech event per utterance or generation."""

    def __init__(
        self,
        emit: Callable[[str, dict[str, Any]], Awaitable[None]],
        *,
        character_generation_id: UUID | None = None,
        character_epoch: int | None = None,
        has_character_context: bool = False,
    ) -> None:
        self._emit = emit
        self._terminal = False
        self._stopped_sent = False
        self._character_generation_id = character_generation_id
        self._character_epoch = character_epoch
        self._has_character_context = has_character_context

    @property
    def terminated(self) -> bool:
        return self._terminal

    def set_character_context(
        self,
        *,
        generation_id: UUID | None,
        epoch: int | None,
        present: bool,
    ) -> None:
        self._character_generation_id = generation_id
        self._character_epoch = epoch
        self._has_character_context = present

    def _fields(self) -> dict[str, Any]:
        if not self._has_character_context:
            return {}
        return {
            "character_generation_id": (
                str(self._character_generation_id)
                if self._character_generation_id is not None
                else None
            ),
            "character_epoch": self._character_epoch,
        }

    async def emit_plan(self, payload: dict[str, Any]) -> None:
        if self._terminal:
            return
        await self._emit("voice.plan", {**self._fields(), **payload})

    async def emit_chunk(self, payload: dict[str, Any]) -> None:
        if self._terminal:
            return
        await self._emit("speech.chunk", {**self._fields(), **payload})

    async def emit_tts_failed(self, code: str) -> None:
        if self._terminal:
            return
        await self._emit(
            "voice.failed", {"stage": "tts", "code": code, **self._fields()}
        )

    async def terminate_failed(self, stage: str, code: str) -> None:
        if stage == "tts":
            await self.emit_tts_failed(code)
            return
        if self._terminal:
            return
        self._terminal = True
        await self._emit(
            "voice.failed", {"stage": stage, "code": code, **self._fields()}
        )

    async def emit_speech_stopped(self) -> None:
        if self._terminal or self._stopped_sent:
            return
        self._stopped_sent = True
        await self._emit("speech.stopped", self._fields())

    async def terminate_stopped(self) -> None:
        if self._terminal:
            return
        self._terminal = True
        if not self._stopped_sent:
            self._stopped_sent = True
            await self._emit("speech.stopped", self._fields())

    async def terminate_completed(
        self,
        *,
        text_fallback: bool,
        skipped: bool = False,
    ) -> None:
        if self._terminal:
            return
        self._terminal = True
        payload: dict[str, Any] = {
            "text_fallback": text_fallback,
            **self._fields(),
        }
        if skipped:
            payload["skipped"] = True
        await self._emit("speech.completed", payload)


class _BoundedPhraseQueue:
    """Async phrase queue with phrase-count and character backpressure limits."""

    def __init__(
        self,
        max_phrases: int = MAX_PENDING_PHRASES,
        max_chars: int = MAX_PENDING_CHARS,
    ) -> None:
        self._max_phrases = max_phrases
        self._max_chars = max_chars
        self._items: deque[SpeechPhrase | None] = deque()
        self._chars = 0
        self._condition = asyncio.Condition()
        self._closed = False

    async def put(self, phrase: SpeechPhrase | None) -> None:
        async with self._condition:
            if phrase is None:
                self._items.append(None)
                self._condition.notify_all()
                return
            size = len(phrase.raw_text)
            while (
                not self._closed
                and self._items
                and (
                    len(self._items) >= self._max_phrases
                    or (self._chars > 0 and self._chars + size > self._max_chars)
                )
            ):
                await self._condition.wait()
            if self._closed:
                return
            self._items.append(phrase)
            self._chars += size
            self._condition.notify_all()

    async def get(self) -> SpeechPhrase | None:
        async with self._condition:
            while not self._items:
                if self._closed:
                    return None
                await self._condition.wait()
            item = self._items.popleft()
            if item is not None:
                self._chars -= len(item.raw_text)
            self._condition.notify_all()
            return item

    async def discard_pending(self) -> None:
        async with self._condition:
            self._items = deque(item for item in self._items if item is None)
            self._chars = 0
            self._condition.notify_all()

    async def clear(self) -> None:
        async with self._condition:
            self._items.clear()
            self._chars = 0
            self._condition.notify_all()

    async def close(self) -> None:
        async with self._condition:
            self._closed = True
            self._condition.notify_all()


@dataclass(slots=True)
class _RunnerState:
    audio_emitted: bool = False
    failure_seen: bool = False
    tts_failed: bool = False


class SpeechUtteranceRunner:
    """Poll chat events, plan phrases and synthesize them with bounded backpressure."""

    def __init__(
        self,
        app: FastAPI,
        owner_id: UUID,
        turn_id: UUID,
        *,
        generation_id: UUID,
        emit: Callable[[str, dict[str, Any]], Awaitable[None]],
        authorize: Callable[[], Awaitable[None]] | None = None,
        cancelled: Callable[[], bool] | None = None,
        speech_enabled: Callable[[], bool] | None = None,
        on_completed: Callable[[], None] | None = None,
        on_chat_ended: Callable[[], None] | None = None,
        snapshot: UtteranceSnapshot | None = None,
        poll_interval: float = 0.05,
        watch_interval: float = CHARACTER_WATCH_INTERVAL_SECONDS,
    ) -> None:
        self._app = app
        self._owner_id = owner_id
        self._turn_id = turn_id
        self._generation_id = generation_id
        self._authorize = authorize
        self._cancelled = cancelled
        self._speech_enabled = speech_enabled
        self._on_completed = on_completed
        self._on_chat_ended = on_chat_ended
        self._snapshot = snapshot
        self._poll_interval = poll_interval
        self._watch_interval = watch_interval
        self._expected_character_generation: UUID | None = (
            snapshot.character_generation_id if snapshot is not None else None
        )
        self._stale = False
        self.guard = TerminalGuard(emit)
        if snapshot is not None:
            self.guard.set_character_context(
                generation_id=snapshot.character_generation_id,
                epoch=snapshot.character_epoch,
                present=(
                    snapshot.character_id != "pda.default"
                    or snapshot.character_generation_id is not None
                ),
            )

    def _is_cancelled(self) -> bool:
        return self._cancelled() if self._cancelled is not None else False

    def _is_speech_enabled(self) -> bool:
        return self._speech_enabled() if self._speech_enabled is not None else True

    async def _character_stale(self) -> bool:
        expected = self._expected_character_generation
        if expected is None:
            return False
        characters = getattr(self._app.state, "characters", None)
        active_generation = getattr(characters, "active_generation_id", None)
        if callable(active_generation):
            try:
                generation = await active_generation(self._owner_id)
            except Exception:  # noqa: BLE001 - availability must not fake a switch.
                return False
            return generation != expected
        active_state = getattr(characters, "active_state", None)
        if not callable(active_state):
            return False
        try:
            state = await active_state(self._owner_id)
        except Exception:  # noqa: BLE001 - availability must not fake a switch.
            return False
        return state.active.generation_id != expected

    async def run(self) -> None:
        producer: asyncio.Task[str] | None = None
        consumer: asyncio.Task[None] | None = None
        watcher: asyncio.Task[None] | None = None
        queue: _BoundedPhraseQueue | None = None
        try:
            if getattr(self._app.state, "chat", None) is None:
                return
            snapshot = self._snapshot
            synthesizer: PhraseSynthesizer | None = None

            async def ensure_synthesizer() -> tuple[
                UtteranceSnapshot, PhraseSynthesizer
            ]:
                nonlocal snapshot, synthesizer
                if snapshot is None:
                    snapshot = await snapshot_utterance(
                        self._app,
                        self._owner_id,
                        generation_id=self._generation_id,
                    )
                    self._expected_character_generation = (
                        snapshot.character_generation_id
                    )
                    self.guard.set_character_context(
                        generation_id=snapshot.character_generation_id,
                        epoch=snapshot.character_epoch,
                        present=(
                            snapshot.character_id != "pda.default"
                            or snapshot.character_generation_id is not None
                        ),
                    )
                if synthesizer is None:
                    synthesizer = PhraseSynthesizer(snapshot, app=self._app)
                return snapshot, synthesizer

            if self._is_speech_enabled():
                await ensure_synthesizer()
            queue = _BoundedPhraseQueue()
            state = _RunnerState()

            async def emit_plan(payload: dict[str, Any]) -> None:
                await self.guard.emit_plan(payload)

            async def emit_chunk(payload: dict[str, Any]) -> None:
                state.audio_emitted = True
                await self.guard.emit_chunk(payload)

            async def emit_failure(code: str) -> None:
                state.failure_seen = True
                await self.guard.emit_tts_failed(code)

            async def produce() -> str:
                store = getattr(self._app.state, "chat", None)
                if store is None:
                    await queue.put(None)
                    return "completed"
                cursor = 0
                turn_start_cursor = getattr(store, "turn_start_cursor", None)
                if callable(turn_start_cursor):
                    try:
                        cursor = max(
                            0,
                            int(await turn_start_cursor(self._owner_id, self._turn_id)),
                        )
                    except ChatMissing, ChatUnavailable:
                        cursor = 0
                pending = ""
                speech_filter = SpeechTextFilter()
                sentence_index = 0
                saw_voice = False
                delta_text = ""
                assert queue is not None

                async def enqueue_sentence(sentence: str) -> None:
                    nonlocal sentence_index
                    if self._stale:
                        return
                    active_snapshot, _ = await ensure_synthesizer()
                    phrase = plan_phrase(
                        active_snapshot, sentence, index=sentence_index
                    )
                    sentence_index += 1
                    if phrase.speakable:
                        await queue.put(phrase)

                while True:
                    if self._is_cancelled() or self._stale:
                        await queue.clear()
                        await self.guard.terminate_stopped()
                        return "stopped"
                    batch = await store.events(self._owner_id, cursor, 100)
                    for event in batch:
                        cursor = event.seq
                        if event.stream_id != self._turn_id:
                            continue
                        if event.type == "chat.voice" and not state.tts_failed:
                            saw_voice = True
                            delta_text = ""
                            filtered = speech_filter.feed(event.payload.text)
                            if not self._is_speech_enabled():
                                pending = ""
                                continue
                            pending += filtered
                            sentences, pending = split_sentences(pending)
                            for sentence in sentences:
                                await enqueue_sentence(sentence)
                        elif event.type == "chat.delta":
                            if not saw_voice:
                                delta_text += event.payload.text
                        elif event.type in {"chat.failed", "chat.cancelled"}:
                            if self._on_chat_ended is not None:
                                self._on_chat_ended()
                            await queue.clear()
                            await self.guard.terminate_stopped()
                            return "stopped"
                        elif event.type == "chat.completed":
                            if not saw_voice and delta_text:
                                pending += speech_filter.feed(delta_text)
                            tail = speech_filter.finish()
                            if speech_filter.suppressed_bytes:
                                logging.getLogger("pda_api.speech_output").debug(
                                    "speech_text_filtered turn_id=%s suppressed_bytes=%d",
                                    self._turn_id,
                                    speech_filter.suppressed_bytes,
                                )
                            if not state.tts_failed and self._is_speech_enabled():
                                pending += tail
                                sentences, remainder = split_sentences(pending)
                                for sentence in sentences:
                                    await enqueue_sentence(sentence)
                                if remainder:
                                    await enqueue_sentence(remainder)
                            await queue.put(None)
                            return "completed"
                    if len(batch) < 100:
                        await asyncio.sleep(self._poll_interval)

            async def consume() -> None:
                assert queue is not None
                while True:
                    phrase = await queue.get()
                    if phrase is None:
                        return
                    if state.tts_failed:
                        continue
                    if self._is_cancelled() or self._stale:
                        await self.guard.terminate_stopped()
                        return
                    if not self._is_speech_enabled():
                        continue
                    phrase = phrase.mark_committed()
                    active_snapshot, active_synthesizer = await ensure_synthesizer()
                    _record_vocalizations(
                        self._app,
                        self._owner_id,
                        active_snapshot.profile.character_id,
                        phrase,
                    )
                    result = await active_synthesizer.synthesize(
                        phrase,
                        emit_plan=emit_plan,
                        emit_chunk=emit_chunk,
                        emit_failure=emit_failure,
                        authorize=self._authorize,
                        cancelled=lambda: (
                            self._is_cancelled()
                            or not self._is_speech_enabled()
                            or self._stale
                        ),
                    )
                    if result == "cancelled":
                        if self._is_cancelled() or self._stale:
                            await self.guard.terminate_stopped()
                            return
                        if not self._is_speech_enabled():
                            await queue.discard_pending()
                        continue
                    if result == "limited":
                        state.failure_seen = True
                        continue
                    if result == "failed":
                        state.failure_seen = True
                        state.tts_failed = True
                        await queue.discard_pending()
                        continue

            async def watch_character() -> None:
                while True:
                    if await self._character_stale():
                        self._stale = True
                        if queue is not None:
                            await queue.clear()
                        await self.guard.terminate_stopped()
                        return
                    await asyncio.sleep(self._watch_interval)

            async def stop_children() -> None:
                children = [
                    task for task in (producer, consumer, watcher) if task is not None
                ]
                for task in children:
                    if not task.done():
                        task.cancel()
                if children:
                    await asyncio.gather(*children, return_exceptions=True)

            producer = asyncio.create_task(produce())
            consumer = asyncio.create_task(consume())
            characters = getattr(self._app.state, "characters", None)
            watcher = (
                asyncio.create_task(watch_character())
                if callable(getattr(characters, "active_state", None))
                or callable(getattr(characters, "active_generation_id", None))
                else None
            )
            pending_tasks: set[asyncio.Task[Any]] = {producer, consumer}
            if watcher is not None:
                pending_tasks.add(watcher)
            completed_turn = False
            while pending_tasks:
                done, pending_tasks = await asyncio.wait(
                    pending_tasks,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in done:
                    exc = task.exception()
                    if exc is not None:
                        raise exc
                if watcher is not None and watcher in done:
                    await stop_children()
                    pending_tasks = set()
                    break
                if producer in done:
                    status = producer.result()
                    if status == "completed":
                        if watcher is not None:
                            drained, _ = await asyncio.wait(
                                {consumer, watcher},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if watcher in drained and consumer not in drained:
                                await stop_children()
                                pending_tasks = set()
                                break
                        completed_turn = True
                        await consumer
                    else:
                        consumer.cancel()
                        with suppress(asyncio.CancelledError):
                            await consumer
                    await stop_children()
                    pending_tasks = set()
                    break
                if consumer in done:
                    if producer in pending_tasks:
                        producer.cancel()
                        with suppress(asyncio.CancelledError):
                            await producer
                    await stop_children()
                    pending_tasks = set()
                    break
            if completed_turn and not self.guard.terminated:
                skipped = (
                    self._speech_enabled is not None and not self._is_speech_enabled()
                )
                if self._on_completed is not None:
                    self._on_completed()
                await self.guard.terminate_completed(
                    text_fallback=(
                        False
                        if skipped
                        else state.failure_seen and not state.audio_emitted
                    ),
                    skipped=skipped,
                )
            elif not self.guard.terminated:
                await self.guard.terminate_stopped()
        except asyncio.CancelledError:
            for task in (producer, consumer, watcher):
                if task is not None and not task.done():
                    task.cancel()
            children = [
                task for task in (producer, consumer, watcher) if task is not None
            ]
            if children:
                await asyncio.gather(*children, return_exceptions=True)
            if queue is not None:
                await queue.clear()
            await self.guard.terminate_stopped()
            raise
        except ChatUnavailable, ChatMissing:
            for task in (producer, consumer, watcher):
                if task is not None and not task.done():
                    task.cancel()
            children = [
                task for task in (producer, consumer, watcher) if task is not None
            ]
            if children:
                await asyncio.gather(*children, return_exceptions=True)
            await self.guard.terminate_failed("chat", "chat_unavailable")
        except HTTPException, AuthUnavailable:
            for task in (producer, consumer, watcher):
                if task is not None and not task.done():
                    task.cancel()
            children = [
                task for task in (producer, consumer, watcher) if task is not None
            ]
            if children:
                await asyncio.gather(*children, return_exceptions=True)
            raise
        except Exception as exc:  # noqa: BLE001 - follower errors must not escape.
            for task in (producer, consumer, watcher):
                if task is not None and not task.done():
                    task.cancel()
            children = [
                task for task in (producer, consumer, watcher) if task is not None
            ]
            if children:
                await asyncio.gather(*children, return_exceptions=True)
            logging.getLogger(__name__).warning(
                "speech_follow_failed error=%s", type(exc).__name__
            )
            await self.guard.terminate_stopped()
