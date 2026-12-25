"""Character speech profile API and preview synthesis (CSI-03, issue #46)."""

import asyncio
import base64
import json
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from contextlib import aclosing
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from pda_api.voice_providers import SpeechProviderTarget, resolve_speech_target
from pda_emotion.canonical import CanonicalEmotion, canonical_emotion
from pda_persistence.chat import ChatUnavailable
from pda_persistence.emotion import EmotionUnavailable
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
    TTSProvider,
)
from pda_speech import (
    TEMPLATE_BASIC,
    TEMPLATE_INSTRUCTION,
    TEMPLATE_PRESET,
    CharacterSpeechProfile,
    CompiledSpeech,
    IntentLabel,
    LossReport,
    SituationLabel,
    SpeechCompiler,
    SpeechDirector,
    SpeechIR,
    SpeechProfileUpdate,
    VocalizationEvent,
    VocalizationSegment,
    manifest_from_capabilities,
    unavailable_manifest,
    validate_speech_text,
)
from pda_speech.capabilities import CapabilityManifest
from pda_speech.templates import MappingTemplate

logger = logging.getLogger(__name__)

PREVIEW_TIMEOUT_SECONDS = 20.0
PREVIEW_MAX_AUDIO_SECONDS = 30.0
PREVIEW_MAX_PROPOSAL_BYTES = 4096
ALLOWED_PRESETS: frozenset[str] = frozenset(
    {"normal", "happy", "sad", "angry", "whisper", "toneup", "tonedown"}
)


class SpeechPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=4000)
    intent: IntentLabel | None = None
    situation: SituationLabel = "normal"
    work_context: bool = False
    proposal: dict[str, Any] | None = None

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return validate_speech_text(value)

    @field_validator("proposal")
    @classmethod
    def _bounded_proposal(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        try:
            encoded = json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except TypeError, ValueError:
            raise ValueError("proposal must be JSON-serializable") from None
        if len(encoded) > PREVIEW_MAX_PROPOSAL_BYTES:
            raise ValueError("proposal exceeds the preview size limit")
        return value


class SpeechPreviewAudio(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["pcm_s16le"] = "pcm_s16le"
    sample_rate: int = Field(gt=0)
    duration_ms: int = Field(ge=0)
    data: str


class SpeechPreviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    character_id: UUID
    character_version: int = Field(ge=1)
    profile_version: int = Field(ge=0)
    mapping_version: int = Field(ge=1)
    emotion: CanonicalEmotion
    intent: IntentLabel
    situation: SituationLabel
    work_context: bool
    ir: SpeechIR
    compiled: CompiledSpeech
    loss_report: LossReport
    audio: SpeechPreviewAudio | None
    text_fallback: bool


class PreviewInProgress(Exception):
    """A speech preview is already running for this owner."""


def append_warnings(report: LossReport, warnings: Iterable[str]) -> LossReport:
    merged = list(report.warnings)
    for warning in warnings:
        if warning not in merged:
            merged.append(warning)
    return report.model_copy(update={"warnings": tuple(merged)})


def _preview_lock(app: FastAPI, owner_id: UUID) -> asyncio.Semaphore:
    locks = getattr(app.state, "speech_preview_locks", None)
    if not isinstance(locks, dict):
        locks = {}
        app.state.speech_preview_locks = locks
    lock = locks.get(owner_id)
    if lock is None:
        lock = asyncio.Semaphore(1)
        locks[owner_id] = lock
    return lock


def _preview_history(
    app: FastAPI,
    owner_id: UUID,
    character_id: UUID,
) -> deque[VocalizationEvent]:
    histories = getattr(app.state, "speech_preview_history", None)
    if not isinstance(histories, dict):
        histories = {}
        app.state.speech_preview_history = histories
    key = (owner_id, character_id)
    history: deque[VocalizationEvent] | None = histories.get(key)
    if history is None:
        history = deque(maxlen=3)
        histories[key] = history
    return history


def _log_preview_failure(
    event: str,
    character_id: UUID,
    trace_id: UUID,
    exc: BaseException,
) -> None:
    logger.warning(
        "%s character_id=%s trace_id=%s error=%s",
        event,
        character_id,
        trace_id,
        type(exc).__name__,
    )


def _template_for_manifest(manifest: CapabilityManifest) -> MappingTemplate:
    if manifest.instruction in ("native", "emulated", "approximate"):
        return TEMPLATE_INSTRUCTION
    if manifest.preset in ("native", "emulated", "approximate"):
        return TEMPLATE_PRESET
    return TEMPLATE_BASIC


def _request_style(compiled: CompiledSpeech) -> str | None:
    if compiled.template_family == "instruction":
        return compiled.instruction
    if compiled.template_family == "preset":
        style = compiled.preset_style
        return style if style in ALLOWED_PRESETS else None
    return None


def _fallback_code(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "tts_timeout"
    if isinstance(exc, SpeechProviderError):
        return {
            "audio_limit": "tts_audio_limit",
            "invalid_audio": "tts_invalid_audio",
            "empty_audio": "tts_invalid_audio",
            "unsupported_format": "tts_unsupported_format",
            "unsupported_option": "tts_unsupported_option",
            "not_configured": "tts_unavailable",
            "timeout": "tts_timeout",
        }.get(exc.code, "tts_failed")
    return "tts_failed"


async def _synthesize_preview(
    target: SpeechProviderTarget,
    compiled: CompiledSpeech,
    capabilities: SpeechCapabilities,
) -> tuple[int, bytes]:
    provider = cast(TTSProvider, target.provider)
    if capabilities.audio_format != "pcm_s16le" or capabilities.sample_rate <= 0:
        raise SpeechProviderError("unsupported_format")
    if target.voice is not None and target.voice not in capabilities.voices:
        raise SpeechProviderError("unsupported_option")
    language = compiled.language if capabilities.supports_language else None
    style = _request_style(compiled) if capabilities.supports_style else None
    max_bytes = int(capabilities.sample_rate * 2 * PREVIEW_MAX_AUDIO_SECONDS)
    pcm = bytearray()
    for segment in compiled.segments:
        if segment.type == "pause":
            samples = capabilities.sample_rate * (segment.duration_ms or 0) // 1000
            silence = b"\x00\x00" * samples
            if len(pcm) + len(silence) > max_bytes:
                raise SpeechProviderError("audio_limit")
            pcm.extend(silence)
            continue
        if segment.type != "speech" or not segment.text:
            continue
        request = SpeechRequest(
            uuid4(),
            segment.text,
            voice=target.voice,
            language=language,
            style=style,
        )
        async with aclosing(provider.synthesize(request)) as stream:
            async for chunk in stream:
                if not chunk or len(chunk) % 2:
                    raise SpeechProviderError("invalid_audio")
                if len(pcm) + len(chunk) > max_bytes:
                    raise SpeechProviderError("audio_limit")
                pcm.extend(chunk)
    if not pcm:
        raise SpeechProviderError("empty_audio")
    return capabilities.sample_rate, bytes(pcm)


def install_character_speech(
    app: FastAPI,
    authorize: Callable[[Request], Awaitable[UUID]],
) -> None:
    def character_store(request: Request):
        store = getattr(request.app.state, "characters", None)
        if store is None:
            raise ChatUnavailable
        return store

    def profile_store(request: Request):
        store = getattr(request.app.state, "speech_profiles", None)
        if store is None:
            raise ChatUnavailable
        return store

    def trace_id(request: Request) -> UUID:
        value = getattr(request.state, "trace_id", None)
        return value if isinstance(value, UUID) else uuid4()

    @app.exception_handler(PreviewInProgress)
    async def preview_in_progress(request: Request, _exc: PreviewInProgress):
        return JSONResponse(
            status_code=409,
            content={
                "code": "preview_in_progress",
                "message": "미리 듣기가 진행 중입니다.",
                "trace_id": str(trace_id(request)),
            },
        )

    @app.get("/api/v1/characters/{character_id}/speech")
    async def get_speech(
        request: Request,
        character_id: UUID,
        owner: Annotated[UUID, Depends(authorize)],
    ) -> CharacterSpeechProfile:
        await character_store(request).get(owner, character_id)
        return await profile_store(request).get(owner, character_id)

    @app.patch("/api/v1/characters/{character_id}/speech")
    async def update_speech(
        request: Request,
        character_id: UUID,
        body: SpeechProfileUpdate,
        owner: Annotated[UUID, Depends(authorize)],
    ) -> CharacterSpeechProfile:
        await character_store(request).get(owner, character_id)
        return await profile_store(request).update(
            owner,
            character_id,
            body,
            trace_id=trace_id(request),
        )

    @app.post("/api/v1/characters/{character_id}/speech/preview")
    async def preview_speech(
        request: Request,
        character_id: UUID,
        body: SpeechPreviewRequest,
        owner: Annotated[UUID, Depends(authorize)],
    ) -> SpeechPreviewResponse:
        request_trace_id = trace_id(request)
        character = await character_store(request).get(owner, character_id)
        profile = await profile_store(request).get(owner, character_id)
        emotion_engine = getattr(request.app.state, "emotion", None)
        if emotion_engine is None:
            raise EmotionUnavailable
        snapshot = await emotion_engine.snapshot(character.persona_id)
        emotion = canonical_emotion(snapshot)
        history = _preview_history(app, owner, character_id)
        plan = SpeechDirector().plan(
            profile=profile,
            emotion=emotion,
            text=body.text,
            character_version=character.version,
            character_id=character.id,
            intent=body.intent,
            situation=body.situation,
            work_context=body.work_context,
            proposal=body.proposal,
            recent_vocalizations=tuple(history),
        )

        lock = _preview_lock(app, owner)
        if lock.locked():
            raise PreviewInProgress
        await lock.acquire()
        try:
            history.extend(
                segment.event
                for segment in plan.ir.segments
                if isinstance(segment, VocalizationSegment)
            )
            target: SpeechProviderTarget | None = None
            fallback_codes: list[str] = []
            try:
                target = await resolve_speech_target(
                    app, owner, "tts", character=character
                )
            except Exception as exc:  # noqa: BLE001 - preview degrades to text.
                _log_preview_failure(
                    "speech_preview_tts_unavailable",
                    character.id,
                    request_trace_id,
                    exc,
                )
                fallback_codes.extend(("tts_unavailable", "tts_fallback"))

            speech_capabilities: SpeechCapabilities | None = None
            if target is not None:
                try:
                    speech_capabilities = await cast(
                        TTSProvider, target.provider
                    ).capabilities()
                except Exception as exc:  # noqa: BLE001 - preview degrades to text.
                    _log_preview_failure(
                        "speech_preview_tts_unavailable",
                        character.id,
                        request_trace_id,
                        exc,
                    )
                    fallback_codes.extend(("tts_unavailable", "tts_fallback"))
                    target = None

            compile_failed = False
            if target is not None and speech_capabilities is not None:
                manifest = manifest_from_capabilities(
                    target.adapter_type,
                    target.model,
                    supports_language=speech_capabilities.supports_language,
                    supports_style=speech_capabilities.supports_style,
                    voices=speech_capabilities.voices,
                    supports_timing=speech_capabilities.supports_timing,
                )
                template = _template_for_manifest(manifest)
                voice = target.voice
            else:
                manifest = unavailable_manifest("unavailable")
                template = TEMPLATE_BASIC
                voice = None
            try:
                compilation = SpeechCompiler().compile(
                    plan.ir,
                    capabilities=manifest,
                    template=template,
                    voice=voice,
                )
            except Exception as exc:  # noqa: BLE001 - never expose provider/voice errors.
                compile_failed = True
                _log_preview_failure(
                    "speech_preview_compile_failed",
                    character.id,
                    request_trace_id,
                    exc,
                )
                fallback_codes.append("tts_fallback")
                compilation = SpeechCompiler().compile(
                    plan.ir,
                    capabilities=unavailable_manifest("unavailable"),
                    template=TEMPLATE_BASIC,
                    voice=None,
                )

            loss_report = append_warnings(compilation.losses, plan.warnings)
            audio: SpeechPreviewAudio | None = None
            text_fallback = False
            if (
                target is not None
                and speech_capabilities is not None
                and not compile_failed
            ):
                try:
                    sample_rate, pcm = await asyncio.wait_for(
                        _synthesize_preview(
                            target, compilation.speech, speech_capabilities
                        ),
                        timeout=PREVIEW_TIMEOUT_SECONDS,
                    )
                except Exception as exc:  # noqa: BLE001 - preview degrades to text.
                    _log_preview_failure(
                        "speech_preview_tts_failed",
                        character.id,
                        request_trace_id,
                        exc,
                    )
                    fallback_codes.extend((_fallback_code(exc), "tts_fallback"))
                else:
                    audio = SpeechPreviewAudio(
                        format="pcm_s16le",
                        sample_rate=sample_rate,
                        duration_ms=len(pcm) * 1000 // (sample_rate * 2),
                        data=base64.b64encode(pcm).decode("ascii"),
                    )
            if audio is None:
                text_fallback = True
                if not fallback_codes:
                    fallback_codes.append("tts_fallback")
            loss_report = append_warnings(loss_report, fallback_codes)
            return SpeechPreviewResponse(
                character_id=character.id,
                character_version=character.version,
                profile_version=profile.version,
                mapping_version=plan.ir.mapping_version,
                emotion=plan.ir.emotion,
                intent=plan.ir.intent,
                situation=plan.ir.situation,
                work_context=plan.ir.work_context,
                ir=plan.ir,
                compiled=compilation.speech,
                loss_report=loss_report,
                audio=audio,
                text_fallback=text_fallback,
            )
        finally:
            lock.release()
