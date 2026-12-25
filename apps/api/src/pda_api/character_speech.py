"""Character speech profile API and preview synthesis (CSI-03/05, issue #46/#48)."""

import asyncio
import base64
import json
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from pda_api.voice_providers import (
    SpeechProviderTarget,
    resolve_speech_binding_target,
    resolve_speech_target,
)
from pda_emotion.canonical import CanonicalEmotion, canonical_emotion
from pda_persistence.character_speech import SpeechProfileConflict
from pda_persistence.characters import CharacterBundle
from pda_persistence.chat import ChatUnavailable
from pda_persistence.emotion import EmotionUnavailable
from pda_persistence.providers import ProviderNotFound, ProviderUnavailable
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
    TTSProvider,
)
from pda_speech import (
    TEMPLATE_BASIC,
    BindingFailure,
    BindingRole,
    CapabilityResolver,
    CharacterSpeechProfile,
    CompilationResult,
    CompiledSpeech,
    IntentLabel,
    LossReport,
    ResolutionResult,
    SituationLabel,
    SpeechBinding,
    SpeechBindingUpdate,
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

logger = logging.getLogger(__name__)

PREVIEW_TIMEOUT_SECONDS = 20.0
PREVIEW_MAX_AUDIO_SECONDS = 30.0
PREVIEW_MAX_PROPOSAL_BYTES = 4096
ALLOWED_PRESETS: frozenset[str] = frozenset(
    {"normal", "happy", "sad", "angry", "whisper", "toneup", "tonedown"}
)

type CapabilityKey = tuple[UUID | None, str]


class SpeechProfileVersionConflict(Exception):
    """The speech profile changed before the request could be applied."""


class SpeechProfileValidationError(Exception):
    """A speech profile update references an unusable binding."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class SpeechPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=4000)
    intent: IntentLabel | None = None
    situation: SituationLabel = "normal"
    work_context: bool = False
    proposal: dict[str, Any] | None = None
    expected_profile_version: int | None = Field(default=None, ge=0)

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


class SpeechUsageReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempts: int = 0
    recorded: int = 0
    unrecorded: int = 0
    provider_id: UUID | None = None
    provider_key: str | None = None
    model: str | None = None
    outcome: Literal["succeeded", "failed", "text_fallback"] = "text_fallback"
    error_code: str | None = None
    latency_ms: int = 0
    measured: bool = False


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
    resolution: ResolutionResult
    usage: SpeechUsageReport
    errors: tuple[SpeechErrorReport, ...] = ()


class PreviewInProgress(Exception):
    """A speech preview is already running for this owner."""


@dataclass(frozen=True, slots=True)
class PreviewUsageRecord:
    provider_id: UUID
    provider_key: str
    request_id: UUID
    model: str
    outcome: str
    error_code: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    measured: bool
    latency_ms: int
    ttft_ms: int | None
    estimated_cost: float | None
    currency: str
    soft_limit_warning: bool
    occurred_at: datetime


@dataclass
class _UsageState:
    attempts: int = 0
    recorded: int = 0
    unrecorded: int = 0
    provider_id: UUID | None = None
    provider_key: str | None = None
    model: str | None = None
    outcome: Literal["succeeded", "failed", "text_fallback"] = "text_fallback"
    error_code: str | None = None
    latency_ms: int = 0
    measured: bool = False

    def report(self) -> SpeechUsageReport:
        return SpeechUsageReport(
            attempts=self.attempts,
            recorded=self.recorded,
            unrecorded=self.unrecorded,
            provider_id=self.provider_id,
            provider_key=self.provider_key,
            model=self.model,
            outcome=self.outcome,
            error_code=self.error_code,
            latency_ms=self.latency_ms,
            measured=self.measured,
        )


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


async def _record_preview_usage(
    app: FastAPI,
    owner_id: UUID,
    target: SpeechProviderTarget,
    binding: SpeechBinding,
    usage: _UsageState,
    *,
    outcome: Literal["succeeded", "failed", "timeout"],
    error_code: str | None,
    latency_ms: int,
    character_id: UUID,
    trace_id: UUID,
) -> None:
    usage.attempts += 1
    usage.provider_id = target.provider_id
    usage.provider_key = target.provider_key
    usage.model = target.model
    usage.outcome = "succeeded" if outcome == "succeeded" else "failed"
    usage.error_code = error_code
    usage.latency_ms = latency_ms
    usage.measured = False
    if target.provider_id is None:
        return
    store = getattr(app.state, "providers_store", None)
    record_usage = getattr(store, "record_usage", None)
    if not callable(record_usage):
        return
    record = PreviewUsageRecord(
        provider_id=target.provider_id,
        provider_key=target.provider_key or "unknown",
        request_id=uuid4(),
        model=binding.model_id or target.model,
        outcome=outcome,
        error_code=error_code,
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        measured=False,
        latency_ms=latency_ms,
        ttft_ms=None,
        estimated_cost=None,
        currency="USD",
        soft_limit_warning=False,
        occurred_at=datetime.now(UTC),
    )
    try:
        await record_usage(owner_id, record)
    except Exception as exc:  # noqa: BLE001 - usage recording must not fail preview.
        usage.unrecorded += 1
        logger.warning(
            "speech_preview_usage_unrecorded character_id=%s trace_id=%s error=%s",
            character_id,
            trace_id,
            type(exc).__name__,
        )
    else:
        usage.recorded += 1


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


async def _preview_candidates(
    app: FastAPI,
    owner_id: UUID,
    character: CharacterBundle,
    profile: CharacterSpeechProfile,
    trace_id: UUID,
) -> tuple[
    list[SpeechBinding],
    list[SpeechProviderTarget | None],
    list[SpeechCapabilities | None],
    dict[CapabilityKey, CapabilityManifest],
    list[SpeechErrorReport],
    list[str],
]:
    bindings: list[SpeechBinding] = []
    targets: list[SpeechProviderTarget | None] = []
    capability_results: list[SpeechCapabilities | None] = []
    manifests: dict[CapabilityKey, CapabilityManifest] = {}
    errors: list[SpeechErrorReport] = []
    fallback_codes: list[str] = []

    primary_target: SpeechProviderTarget | None = None
    primary_caps: SpeechCapabilities | None = None
    primary_manifest: CapabilityManifest | None = None
    try:
        primary_target = await resolve_speech_target(
            app, owner_id, "tts", character=character
        )
        primary_caps = await cast(TTSProvider, primary_target.provider).capabilities()
        primary_manifest = _manifest_for_target(primary_target, primary_caps)
    except Exception as exc:  # noqa: BLE001 - preview degrades to fallback/text.
        _log_preview_failure(
            "speech_preview_tts_unavailable",
            character.id,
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
        )
        fallback_codes.append("tts_unavailable")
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
                character.id,
                trace_id,
                exc,
            )
        else:
            targets[index] = fallback_target
            capability_results[index] = fallback_caps
            manifests[(fallback.provider_id, fallback.model_id)] = fallback_manifest

    return bindings, targets, capability_results, manifests, errors, fallback_codes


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


async def _validate_fallback_bindings(
    request: Request,
    owner_id: UUID,
    bindings: Iterable[SpeechBindingUpdate],
) -> None:
    items = tuple(bindings)
    if not items:
        return
    store = getattr(request.app.state, "providers_store", None)
    if store is None:
        raise ChatUnavailable
    for binding in items:
        try:
            provider = await store.get_provider(owner_id, binding.provider_id)
        except ProviderNotFound:
            raise SpeechProfileValidationError(
                "speech_binding_provider_unavailable",
                "설정한 대체 음성 Provider를 찾을 수 없습니다.",
            ) from None
        except ProviderUnavailable:
            raise ChatUnavailable from None
        if not provider.enabled:
            raise SpeechProfileValidationError(
                "speech_binding_provider_disabled",
                "비활성화된 Provider는 대체 음성으로 사용할 수 없습니다.",
            )
        if "tts" not in provider.capabilities:
            raise SpeechProfileValidationError(
                "speech_binding_tts_unsupported",
                "이 Provider는 음성 합성을 지원하지 않습니다.",
            )
        if provider.capability_models.get("tts") != binding.model_id:
            raise SpeechProfileValidationError(
                "speech_binding_model_mismatch",
                "Provider에 설정된 음성 모델과 일치하지 않습니다.",
            )
        if (
            binding.voice is not None
            and provider.capability.voices
            and binding.voice not in provider.capability.voices
        ):
            raise SpeechProfileValidationError(
                "speech_binding_voice_unavailable",
                "선택한 음성을 이 Provider에서 사용할 수 없습니다.",
            )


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

    @app.exception_handler(SpeechProfileVersionConflict)
    async def speech_profile_version_conflict(
        request: Request, _exc: SpeechProfileVersionConflict
    ):
        return JSONResponse(
            status_code=409,
            content={
                "code": "speech_profile_version_conflict",
                "message": "표현 프로파일 버전이 변경되었습니다. 최신 값을 불러온 뒤 다시 시도해 주세요.",
                "trace_id": str(trace_id(request)),
            },
        )

    @app.exception_handler(SpeechProfileValidationError)
    async def speech_profile_validation_error(
        request: Request, exc: SpeechProfileValidationError
    ):
        return JSONResponse(
            status_code=422,
            content={
                "code": exc.code,
                "message": exc.message,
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
        await _validate_fallback_bindings(request, owner, body.fallback_bindings)
        try:
            return await profile_store(request).update(
                owner,
                character_id,
                body,
                trace_id=trace_id(request),
            )
        except SpeechProfileConflict:
            raise SpeechProfileVersionConflict from None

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
        if (
            body.expected_profile_version is not None
            and body.expected_profile_version != profile.version
        ):
            raise SpeechProfileVersionConflict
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
            (
                candidates,
                targets,
                capability_results,
                manifests,
                errors,
                fallback_codes,
            ) = await _preview_candidates(
                app,
                owner,
                character,
                profile,
                request_trace_id,
            )
            injected_manifests = getattr(app.state, "speech_capability_manifests", None)
            lookup = _capability_lookup(manifests, injected_manifests)
            resolver = CapabilityResolver()
            resolution = resolver.resolve(plan.ir, profile, candidates, lookup)
            deadline = asyncio.get_running_loop().time() + PREVIEW_TIMEOUT_SECONDS
            failures: list[BindingFailure] = []
            usage = _UsageState()
            audio: SpeechPreviewAudio | None = None
            final_compilation: CompilationResult | None = None

            while True:
                selected = resolution.selected
                selected_index = resolution.selected_index
                if selected is None or selected_index is None:
                    break
                target = targets[selected_index]
                capabilities = capability_results[selected_index]
                compilation = resolution.compilation
                if target is None or capabilities is None or compilation is None:
                    code = "tts_unavailable"
                    failures.append(
                        BindingFailure(
                            code=code,
                            binding_index=selected_index,
                            provider_id=selected.provider_id,
                            model_id=selected.model_id,
                            voice=selected.voice,
                        )
                    )
                    errors.append(
                        SpeechErrorReport(
                            binding_index=selected_index,
                            role=selected.role,
                            provider_id=selected.provider_id,
                            provider_key=(
                                target.provider_key if target is not None else None
                            ),
                            model_id=selected.model_id,
                            voice=selected.voice,
                            stage="resolve",
                            code=code,
                        )
                    )
                    fallback_codes.append(code)
                    resolution = resolver.resolve(
                        plan.ir,
                        profile,
                        candidates,
                        lookup,
                        failures=tuple(failures),
                    )
                    continue

                remaining = deadline - asyncio.get_running_loop().time()
                started = monotonic()
                if remaining <= 0:
                    timeout_error = TimeoutError()
                    code = "tts_timeout"
                    _log_preview_failure(
                        "speech_preview_tts_failed",
                        character.id,
                        request_trace_id,
                        timeout_error,
                    )
                    failures.append(
                        BindingFailure(
                            code=code,
                            binding_index=selected_index,
                            provider_id=selected.provider_id,
                            model_id=selected.model_id,
                            voice=selected.voice,
                        )
                    )
                    errors.append(
                        SpeechErrorReport(
                            binding_index=selected_index,
                            role=selected.role,
                            provider_id=target.provider_id,
                            provider_key=target.provider_key,
                            model_id=selected.model_id,
                            voice=selected.voice,
                            stage="synthesize",
                            code=code,
                        )
                    )
                    fallback_codes.append(code)
                    resolution = resolver.resolve(
                        plan.ir,
                        profile,
                        candidates,
                        lookup,
                        failures=tuple(failures),
                    )
                    continue

                try:
                    sample_rate, pcm = await asyncio.wait_for(
                        _synthesize_preview(target, compilation.speech, capabilities),
                        timeout=remaining,
                    )
                except Exception as exc:  # noqa: BLE001 - preview degrades.
                    code = _fallback_code(exc)
                    latency_ms = int((monotonic() - started) * 1000)
                    _log_preview_failure(
                        "speech_preview_tts_failed",
                        character.id,
                        request_trace_id,
                        exc,
                    )
                    ledger_outcome: Literal["failed", "timeout"] = (
                        "timeout" if isinstance(exc, TimeoutError) else "failed"
                    )
                    await _record_preview_usage(
                        app,
                        owner,
                        target,
                        selected,
                        usage,
                        outcome=ledger_outcome,
                        error_code=code,
                        latency_ms=latency_ms,
                        character_id=character.id,
                        trace_id=request_trace_id,
                    )
                    failures.append(
                        BindingFailure(
                            code=code,
                            binding_index=selected_index,
                            provider_id=selected.provider_id,
                            model_id=selected.model_id,
                            voice=selected.voice,
                        )
                    )
                    errors.append(
                        SpeechErrorReport(
                            binding_index=selected_index,
                            role=selected.role,
                            provider_id=target.provider_id,
                            provider_key=target.provider_key,
                            model_id=selected.model_id,
                            voice=selected.voice,
                            stage="synthesize",
                            code=code,
                        )
                    )
                    fallback_codes.append(code)
                    resolution = resolver.resolve(
                        plan.ir,
                        profile,
                        candidates,
                        lookup,
                        failures=tuple(failures),
                    )
                    continue

                latency_ms = int((monotonic() - started) * 1000)
                await _record_preview_usage(
                    app,
                    owner,
                    target,
                    selected,
                    usage,
                    outcome="succeeded",
                    error_code=None,
                    latency_ms=latency_ms,
                    character_id=character.id,
                    trace_id=request_trace_id,
                )
                final_compilation = compilation
                audio = SpeechPreviewAudio(
                    format="pcm_s16le",
                    sample_rate=sample_rate,
                    duration_ms=len(pcm) * 1000 // (sample_rate * 2),
                    data=base64.b64encode(pcm).decode("ascii"),
                )
                break

            text_fallback = audio is None
            if text_fallback:
                fallback_codes.append("tts_fallback")
                if final_compilation is None:
                    final_compilation = SpeechCompiler().compile(
                        plan.ir,
                        capabilities=unavailable_manifest("unavailable"),
                        template=TEMPLATE_BASIC,
                        voice=None,
                    )
            assert final_compilation is not None
            loss_report = append_warnings(final_compilation.losses, plan.warnings)
            loss_report = append_warnings(loss_report, resolution.warnings)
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
                compiled=final_compilation.speech,
                loss_report=loss_report,
                audio=audio,
                text_fallback=text_fallback,
                resolution=resolution,
                usage=usage.report(),
                errors=tuple(errors),
            )
        finally:
            lock.release()
