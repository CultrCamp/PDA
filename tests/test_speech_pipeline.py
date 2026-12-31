"""Shared utterance speech pipeline contracts (CSI-06, issue #49)."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI

from pda_api import speech_pipeline
from pda_api.speech_pipeline import (
    MAX_AUDIO_BYTES,
    MAX_CHUNK_BYTES,
    MAX_PENDING_CHARS,
    MAX_PENDING_PHRASES,
    TerminalGuard,
    UtteranceSnapshot,
    _BoundedPhraseQueue,
    plan_phrase,
    sanitize_loss_warnings,
    snapshot_utterance,
)
from pda_emotion import (
    EmotionDelta,
    EmotionEngine,
    EmotionProposal,
    ExpressionHint,
    InMemoryEmotionStore,
)
from pda_emotion.canonical import CanonicalEmotion
from pda_persistence.character_speech import InMemorySpeechProfiles
from pda_persistence.characters import (
    ActiveCharacterMeta,
    ActiveCharacterState,
    CharacterBundle,
)
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
)
from pda_speech import (
    CharacterSpeechProfile,
    SpeechBinding,
    VocalHabits,
    default_profile,
    manifest_from_capabilities,
)
from pda_speech.capabilities import CapabilityManifest

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
OWNER_ID = UUID("00000000-0000-0000-0000-000000000049")
GENERATION_ID = UUID("22222222-2222-2222-2222-222222222222")
CHARACTER_ID = UUID("00000000-0000-0000-0000-000000000046")
FALLBACK_PROVIDER_ID = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
QUIET_HABITS = VocalHabits(
    nonverbal_hesitation=0.0,
    laughter=0.0,
    sigh=0.0,
    dramatic_pauses=0.0,
)


class RecordingTTS:
    def __init__(
        self,
        *,
        failure: str | None = None,
        chunks: int = 1,
        delay_seconds: float = 0.0,
        supports_style: bool = False,
        supports_language: bool = False,
        voices: tuple[str, ...] = ("alloy",),
        sample_rate: int = 24000,
        audio_format: str = "pcm_s16le",
    ) -> None:
        self.failure = failure
        self.chunks = chunks
        self.delay_seconds = delay_seconds
        self.supports_style = supports_style
        self.supports_language = supports_language
        self.voices = voices
        self.sample_rate = sample_rate
        self.audio_format = audio_format
        self.requests: list[SpeechRequest] = []

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(
            voices=self.voices,
            supports_style=self.supports_style,
            supports_language=self.supports_language,
            sample_rate=self.sample_rate,
            audio_format=self.audio_format,
        )

    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        self.requests.append(request)
        if self.failure is not None:
            raise SpeechProviderError(self.failure)
        for _ in range(self.chunks):
            if self.delay_seconds:
                await asyncio.sleep(self.delay_seconds)
            yield b"\x01\x00" * 100


class PartialFailureTTS(RecordingTTS):
    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        self.requests.append(request)
        yield b"\x01\x00" * 100
        raise SpeechProviderError("invalid_request")


class OversizedTTS(RecordingTTS):
    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        self.requests.append(request)
        yield b"\x01\x00" * (MAX_AUDIO_BYTES // 2 + 1)


class SlowTTS(RecordingTTS):
    def __init__(self) -> None:
        super().__init__()
        self.closed = False

    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        self.requests.append(request)
        try:
            await asyncio.sleep(5)
            yield b"\x01\x00"
        finally:
            self.closed = True


class BlockingTTS(RecordingTTS):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def synthesize(self, request: SpeechRequest) -> AsyncGenerator[bytes]:
        self.requests.append(request)
        self.started.set()
        await self.release.wait()
        yield b"\x01\x00" * 100


class _Characters:
    def __init__(self, character: CharacterBundle) -> None:
        self.character = character

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterBundle:
        assert owner_id == OWNER_ID
        assert character_id == self.character.id
        return self.character

    async def active(self, owner_id: UUID) -> CharacterBundle:
        assert owner_id == OWNER_ID
        return self.character


def _character(
    *, voice: str | None = None, style: str | None = None
) -> CharacterBundle:
    return CharacterBundle(
        id=CHARACTER_ID,
        name="Synthetic",
        version=3,
        persona_id=uuid4(),
        live2d={
            "character_id": CHARACTER_ID,
            "model_id": "iruka",
            "rig_path": "/models/iruka/rig.json",
        },
        personality={"character_id": CHARACTER_ID, "tone": "kind"},
        voice={
            "character_id": CHARACTER_ID,
            "provider_id": None,
            "voice": voice,
            "style": style,
        },
    )


def _profile(
    *,
    character_id: str = "pda.default",
    version: int = 1,
    fallbacks: tuple[SpeechBinding, ...] = (),
) -> CharacterSpeechProfile:
    base = default_profile(character_id, updated_at=NOW)
    return base.model_copy(
        update={
            "version": version,
            "habits": QUIET_HABITS,
            "emotion_overrides": {},
            "fallback_bindings": fallbacks,
        }
    )


def _make_emotion_engine(chat_persona_id: UUID, owner_id: UUID) -> EmotionEngine:
    store = InMemoryEmotionStore(persona_id=chat_persona_id, clock=lambda: NOW)
    engine = EmotionEngine(store, clock=lambda: NOW)
    asyncio.run(
        engine.apply(
            chat_persona_id,
            uuid4(),
            EmotionProposal(
                delta=EmotionDelta(valence=0.25),
                expression=ExpressionHint(expression="happy", voice_style="happy"),
                reason="synthetic-positive",
            ),
            now=NOW,
        )
    )
    asyncio.run(engine.set_expression_intensity(owner_id, 1.0))
    return engine


def _app_with_tts(tts: object) -> FastAPI:
    app = FastAPI()
    app.state.voice_tts = tts
    return app


def _sync_capabilities(tts: object) -> SpeechCapabilities:
    return SpeechCapabilities(
        voices=tuple(getattr(tts, "voices", ("alloy",))),
        supports_style=bool(getattr(tts, "supports_style", False)),
        supports_language=bool(getattr(tts, "supports_language", False)),
        sample_rate=int(getattr(tts, "sample_rate", 24000)),
        audio_format=str(getattr(tts, "audio_format", "pcm_s16le")),
    )


def _manual_snapshot(
    tts: object,
    *,
    fallbacks: tuple[SpeechBinding, ...] = (),
    fallback_tts: object | None = None,
    fallback_manifest: CapabilityManifest | None = None,
    primary_manifest: CapabilityManifest | None = None,
    profile_version: int = 1,
    emotion: CanonicalEmotion | None = None,
) -> UtteranceSnapshot:
    profile = _profile(
        character_id=str(CHARACTER_ID),
        version=profile_version,
        fallbacks=fallbacks,
    )
    caps = _sync_capabilities(tts)
    primary_manifest = primary_manifest or manifest_from_capabilities(
        "injected",
        "",
        supports_language=caps.supports_language,
        supports_style=caps.supports_style,
        voices=caps.voices,
    )
    from pda_api.voice_providers import SpeechProviderTarget

    targets: list[SpeechProviderTarget | None] = [
        SpeechProviderTarget(
            provider=tts,  # type: ignore
            adapter_type="injected",
            model="",
            voice=None,
            character=None,
            provider_id=None,
            provider_key="injected",
        )
    ]
    capabilities: list[SpeechCapabilities | None] = [caps]
    bindings: list[SpeechBinding] = [
        SpeechBinding(
            role="primary",
            provider_id=None,
            model_id="",
            voice=None,
            language=profile.baseline.language,
            region=None,
            configuration_version=profile_version,
        )
    ]
    manifests: dict[tuple[UUID | None, str], CapabilityManifest] = {
        (None, ""): primary_manifest
    }
    resolution_codes: list[str | None] = [None]
    if fallbacks:
        fallback = fallbacks[0]
        bindings.append(fallback)
        if fallback_tts is not None:
            fallback_caps = _sync_capabilities(fallback_tts)
            targets.append(
                SpeechProviderTarget(
                    provider=fallback_tts,  # type: ignore
                    adapter_type="injected",
                    model=fallback.model_id,
                    voice=fallback.voice,
                    character=None,
                    provider_id=fallback.provider_id,
                    provider_key="fallback",
                )
            )
            capabilities.append(fallback_caps)
            manifests[(fallback.provider_id, fallback.model_id)] = (
                fallback_manifest
                or manifest_from_capabilities(
                    "injected",
                    fallback.model_id,
                    supports_language=fallback_caps.supports_language,
                    supports_style=fallback_caps.supports_style,
                    voices=fallback_caps.voices,
                )
            )
            resolution_codes.append(None)
        else:
            targets.append(None)
            capabilities.append(None)
            resolution_codes.append("not_configured")
    return UtteranceSnapshot(
        owner_id=OWNER_ID,
        generation_id=GENERATION_ID,
        utterance_id=uuid4(),
        character_id=str(CHARACTER_ID),
        character_version=3,
        profile=profile,
        emotion=emotion
        or CanonicalEmotion(
            primary="neutral",
            secondary=None,
            intensity=0.4,
            valence=0.0,
            arousal=0.35,
            dominance=0.5,
        ),
        emotion_voice_style=None,
        voice_style=None,
        language="ko",
        candidates=tuple(bindings),
        manifests=manifests,
        targets=tuple(targets),
        capabilities=tuple(capabilities),
        resolution_codes=tuple(resolution_codes),
        recent_vocalizations=(),
        warnings=(),
    )


def _fallback_binding(
    *, voice: str | None = None, configuration_version: int = 1
) -> SpeechBinding:
    return SpeechBinding(
        role="fallback",
        provider_id=FALLBACK_PROVIDER_ID,
        model_id="fallback-model",
        voice=voice,
        language=None,
        region=None,
        configuration_version=configuration_version,
    )


# Seam 1: snapshot_utterance and plan_phrase


def test_snapshot_utterance_defaults_without_character_or_profile() -> None:
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    snapshot = asyncio.run(
        snapshot_utterance(app, OWNER_ID, generation_id=GENERATION_ID)
    )
    assert snapshot.owner_id == OWNER_ID
    assert snapshot.generation_id == GENERATION_ID
    assert snapshot.character_id == "pda.default"
    assert snapshot.character_version == 0
    assert snapshot.profile.character_id == "pda.default"
    assert "profile_default_fallback" in snapshot.warnings
    assert snapshot.emotion.primary == "neutral"
    assert snapshot.emotion_voice_style is None
    assert snapshot.voice_style is None
    assert [binding.role for binding in snapshot.candidates] == ["primary"]
    assert snapshot.candidates[0].configuration_version == snapshot.profile.version
    assert (None, "") in snapshot.manifests
    assert snapshot.targets[0] is not None


def test_snapshot_utterance_fixes_character_profile_emotion_and_fallbacks() -> None:
    character = _character(voice="echo", style="warm")
    characters = _Characters(character)
    profiles = InMemorySpeechProfiles(characters, clock=lambda: NOW)
    fallback = _fallback_binding(configuration_version=2)
    profiles.profiles[(OWNER_ID, CHARACTER_ID)] = _profile(
        character_id=str(CHARACTER_ID), version=2, fallbacks=(fallback,)
    )
    other_character_id = uuid4()
    profiles.profiles[(OWNER_ID, other_character_id)] = _profile(
        character_id=str(other_character_id),
        version=1,
        fallbacks=(
            SpeechBinding(
                role="fallback",
                provider_id=uuid4(),
                model_id="other-model",
                configuration_version=1,
            ),
        ),
    )
    tts = RecordingTTS(voices=("echo",), supports_style=True)
    app = _app_with_tts(tts)
    app.state.characters = characters
    app.state.speech_profiles = profiles
    app.state.emotion = _make_emotion_engine(character.persona_id, OWNER_ID)

    snapshot = asyncio.run(
        snapshot_utterance(app, OWNER_ID, generation_id=GENERATION_ID)
    )
    assert snapshot.character_id == str(CHARACTER_ID)
    assert snapshot.character_version == 3
    assert snapshot.profile.version == 2
    assert snapshot.emotion.primary == "joy"
    assert snapshot.emotion_voice_style == "happy"
    assert snapshot.voice_style == "warm"
    assert snapshot.language == "ko"
    assert [binding.role for binding in snapshot.candidates] == [
        "primary",
        "fallback",
    ]
    assert snapshot.candidates[1].provider_id == FALLBACK_PROVIDER_ID
    assert all(
        binding.provider_id
        != profiles.profiles[(OWNER_ID, other_character_id)]
        .fallback_bindings[0]
        .provider_id
        for binding in snapshot.candidates
    )

    # A profile edit after the snapshot applies only to the next utterance.
    profiles.profiles[(OWNER_ID, CHARACTER_ID)] = _profile(
        character_id=str(CHARACTER_ID), version=3
    )
    phrase = plan_phrase(snapshot, "안녕하세요.")
    assert phrase.plan is not None
    assert phrase.plan.ir.profile_version == 2
    assert phrase.plan.ir.character_version == 3
    assert phrase.plan.ir.character_id == str(CHARACTER_ID)
    assert phrase.plan.ir.utterance_id == snapshot.utterance_id
    assert phrase.plan.ir.generation_id == GENERATION_ID


def test_snapshot_utterance_degrades_emotion_engine_failure_to_neutral() -> None:
    character = _character()

    class BrokenEmotion:
        async def snapshot(self, persona_id: UUID) -> Any:
            del persona_id
            raise RuntimeError("emotion down")

        async def snapshot_for_owner(self, owner_id: UUID) -> Any:
            del owner_id
            raise RuntimeError("emotion down")

        async def get_expression_intensity(self, owner_id: UUID) -> float:
            del owner_id
            raise RuntimeError("emotion down")

    app = _app_with_tts(RecordingTTS())
    app.state.characters = _Characters(character)
    app.state.emotion = BrokenEmotion()
    snapshot = asyncio.run(
        snapshot_utterance(app, OWNER_ID, generation_id=GENERATION_ID)
    )
    assert snapshot.emotion.primary == "neutral"
    assert snapshot.emotion_voice_style is None


def test_plan_phrase_preserves_raw_text_and_normalizes_plan_text() -> None:
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    snapshot = asyncio.run(
        snapshot_utterance(app, OWNER_ID, generation_id=GENERATION_ID)
    )
    raw = "  안녕하세요.\n반갑습니다!  "
    phrase = plan_phrase(snapshot, raw, proposal={"unknown": 1})
    assert phrase.raw_text == raw
    assert phrase.plan_text == "안녕하세요. 반갑습니다!"
    assert phrase.plan is not None
    assert phrase.plan.ir.character_version == snapshot.character_version
    assert phrase.plan.ir.profile_version == snapshot.profile.version
    assert phrase.plan.ir.utterance_id == snapshot.utterance_id
    assert phrase.plan.ir.generation_id == snapshot.generation_id
    assert "proposal_ignored_fields" in phrase.warnings
    assert phrase.committed is False


def test_plan_phrase_skips_empty_and_emoji_only_phrases() -> None:
    snapshot = asyncio.run(
        snapshot_utterance(
            _app_with_tts(RecordingTTS()), OWNER_ID, generation_id=GENERATION_ID
        )
    )
    for raw in ("", "   ", "🌙", "🌙✨"):
        phrase = plan_phrase(snapshot, raw)
        assert phrase.raw_text == raw
        assert phrase.plan_text == ""
        assert phrase.plan is None
        assert phrase.speakable is False


def test_plan_phrase_validates_proposals_through_director() -> None:
    snapshot = asyncio.run(
        snapshot_utterance(
            _app_with_tts(RecordingTTS()), OWNER_ID, generation_id=GENERATION_ID
        )
    )
    invalid = plan_phrase(snapshot, "안녕하세요.", proposal={"emotion_label": "bogus"})
    assert invalid.plan is not None
    assert "proposal_invalid:emotion_label" in invalid.warnings

    intent = plan_phrase(snapshot, "안녕하세요.", proposal={"intent": "warn"})
    assert intent.plan is not None
    assert intent.plan.ir.intent == "warn"


def test_plan_phrase_committed_phrase_ignores_late_proposals() -> None:
    snapshot = asyncio.run(
        snapshot_utterance(
            _app_with_tts(RecordingTTS()), OWNER_ID, generation_id=GENERATION_ID
        )
    )
    phrase = plan_phrase(snapshot, "안녕하세요.", proposal={"intent": "warn"})
    assert phrase.plan is not None
    committed = phrase.mark_committed()
    assert committed.committed is True
    replanned = plan_phrase(
        snapshot, committed, proposal={"intent": "celebrate"}, index=5
    )
    assert replanned is committed
    assert replanned.index == phrase.index
    assert replanned.plan is not None
    assert replanned.plan.ir.intent == "warn"


def test_sanitize_loss_warnings_redacts_speech_text_and_unsafe_codes() -> None:
    snapshot = asyncio.run(
        snapshot_utterance(
            _app_with_tts(RecordingTTS()), OWNER_ID, generation_id=GENERATION_ID
        )
    )
    phrase = plan_phrase(snapshot, "안녕하세요. 비밀 문장입니다.")
    assert phrase.plan is not None
    sanitized = sanitize_loss_warnings(
        (
            "feature_omitted:language",
            "안녕하세요. 비밀 문장입니다.",
            "비밀 문장입니다",
            "x" * 300,
            "bad\ncode",
        ),
        phrase.plan.ir,
    )
    assert sanitized[0] == "feature_omitted:language"
    assert sanitized[1:] == [
        "warning_redacted",
        "warning_redacted",
        "warning_redacted",
        "warning_redacted",
    ]


# Seam 2: TerminalGuard, PhraseSynthesizer, SpeechUtteranceRunner


def test_terminal_guard_emits_terminal_once_and_keeps_tts_failure_non_terminal() -> (
    None
):
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    async def run() -> None:
        guard = TerminalGuard(emit)
        await guard.emit_tts_failed("audio_limit")
        await guard.emit_tts_failed("audio_limit")
        assert [kind for kind, _ in events] == ["voice.failed", "voice.failed"]
        await guard.terminate_completed(text_fallback=True)
        await guard.terminate_completed(text_fallback=False)
        await guard.terminate_stopped()
        await guard.terminate_failed("chat", "chat_unavailable")
        await guard.emit_chunk({"late": True})

    asyncio.run(run())
    assert events == [
        ("voice.failed", {"stage": "tts", "code": "audio_limit"}),
        ("voice.failed", {"stage": "tts", "code": "audio_limit"}),
        ("speech.completed", {"text_fallback": True}),
    ]


def test_terminal_guard_allows_completed_skipped_after_stop_signal_once() -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    async def run() -> None:
        guard = TerminalGuard(emit)
        await guard.emit_speech_stopped()
        await guard.emit_speech_stopped()
        await guard.terminate_completed(text_fallback=False, skipped=True)
        await guard.emit_plan({"late": True})

    asyncio.run(run())
    assert events == [
        ("speech.stopped", {}),
        ("speech.completed", {"text_fallback": False, "skipped": True}),
    ]


def test_terminal_guard_stopped_prevents_later_completion() -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    async def run() -> None:
        guard = TerminalGuard(emit)
        await guard.terminate_stopped()
        await guard.emit_speech_stopped()
        await guard.terminate_completed(text_fallback=False)
        await guard.terminate_failed("chat", "chat_unavailable")

    asyncio.run(run())
    assert events == [("speech.stopped", {})]


def _run_synthesizer(
    snapshot: UtteranceSnapshot,
    phrase: Any,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    from pda_api.speech_pipeline import PhraseSynthesizer

    plans: list[dict[str, Any]] = []
    chunks: list[dict[str, Any]] = []
    failures: list[str] = []

    async def emit_plan(payload: dict[str, Any]) -> None:
        plans.append(payload)

    async def emit_chunk(payload: dict[str, Any]) -> None:
        chunks.append(payload)

    async def emit_failure(code: str) -> None:
        failures.append(code)

    synthesizer = PhraseSynthesizer(snapshot)
    result = asyncio.run(
        synthesizer.synthesize(
            phrase,
            emit_plan=emit_plan,
            emit_chunk=emit_chunk,
            emit_failure=emit_failure,
        )
    )
    return result, plans, chunks, failures


def test_phrase_synthesizer_emits_plan_before_first_chunk_and_full_contract() -> None:
    tts = RecordingTTS(supports_style=True)
    snapshot = asyncio.run(
        snapshot_utterance(_app_with_tts(tts), OWNER_ID, generation_id=GENERATION_ID)
    )
    phrase = plan_phrase(snapshot, "안녕하세요. ")
    result, plans, chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "ok"
    assert failures == []
    assert [request.text for request in tts.requests] == ["안녕하세요. "]
    assert len(plans) == 1
    assert len(chunks) == 1
    plan = plans[0]
    assert plan["generation_id"] == str(GENERATION_ID)
    assert plan["utterance_id"] == str(snapshot.utterance_id)
    assert plan["segment_id"] == "0:seg_1"
    assert plan["segment_index"] == 0
    assert plan["sentence_index"] == 0
    assert plan["character_id"] == "pda.default"
    assert plan["character_version"] == 0
    assert plan["speech_config_id"] == snapshot.profile.speech_config_id
    assert plan["profile_version"] == snapshot.profile.version
    assert plan["mapping_version"] == 1
    assert plan["voice_profile_id"] == snapshot.profile.voice_profile_id
    assert plan["binding"] == {
        "role": "primary",
        "provider": "injected",
        "model": "",
        "voice_id": None,
        "binding_index": 0,
        "provider_id": None,
    }
    assert plan["plan"]["kind"] == "speech"
    assert plan["plan"]["segment_type"] == "speech"
    assert plan["plan"]["emotion"] == "neutral"
    assert plan["plan"]["expression"] == "neutral"
    assert plan["plan"]["motion"] == "speaking"
    assert 0.0 <= plan["plan"]["intensity"] <= 1.0
    assert isinstance(plan["plan"]["style"], list)
    assert plan["plan"]["duration_ms"] > 0
    assert plan["loss_report"]["features"]["text"] == "applied"
    assert isinstance(plan["loss_report"]["warnings"], list)
    assert plan["timing_source"] == "estimated"
    assert plan["audio"] == {
        "encoding": "pcm_s16le",
        "format": "pcm_s16le",
        "sample_rate": 24000,
        "channels": 1,
    }
    chunk = chunks[0]
    assert chunk["audio"]
    assert base64.b64decode(chunk["audio"])
    assert chunk["sample_rate"] == 24000
    assert chunk["format"] == "pcm_s16le"
    assert chunk["encoding"] == "pcm_s16le"
    assert chunk["channels"] == 1
    assert chunk["generation_id"] == str(GENERATION_ID)
    assert chunk["utterance_id"] == str(snapshot.utterance_id)
    assert chunk["segment_id"] == "0:seg_1"
    assert chunk["segment_index"] == 0
    assert chunk["timing_source"] == "estimated"
    assert len(base64.b64decode(chunk["audio"])) <= MAX_CHUNK_BYTES


def test_phrase_synthesizer_skips_empty_phrase_without_provider_or_failure() -> None:
    tts = RecordingTTS()
    snapshot = asyncio.run(
        snapshot_utterance(_app_with_tts(tts), OWNER_ID, generation_id=GENERATION_ID)
    )
    phrase = plan_phrase(snapshot, "🌙")
    result, plans, chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "skipped"
    assert tts.requests == []
    assert plans == []
    assert chunks == []
    assert failures == []


def test_phrase_synthesizer_tries_same_character_fallback_before_text_fallback() -> (
    None
):
    primary = RecordingTTS(failure="timeout")
    fallback = RecordingTTS()
    binding = _fallback_binding()
    snapshot = _manual_snapshot(
        primary,
        fallbacks=(binding,),
        fallback_tts=fallback,
    )
    phrase = plan_phrase(snapshot, "안녕하세요.")
    result, plans, chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "ok"
    assert failures == []
    assert [request.text for request in primary.requests] == ["안녕하세요."]
    assert [request.text for request in fallback.requests] == ["안녕하세요."]
    assert len(plans) == 1
    assert plans[0]["binding"]["role"] == "fallback"
    assert plans[0]["binding"]["binding_index"] == 1
    assert plans[0]["binding"]["provider_id"] == str(FALLBACK_PROVIDER_ID)
    assert plans[0]["binding"]["model"] == "fallback-model"
    assert len(chunks) == 1


def test_phrase_synthesizer_emits_one_failure_when_all_bindings_fail() -> None:
    primary = RecordingTTS(failure="timeout")
    snapshot = _manual_snapshot(primary)
    phrase = plan_phrase(snapshot, "안녕하세요.")
    result, plans, chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "failed"
    assert failures == ["timeout"]
    assert plans == []
    assert chunks == []


def test_phrase_synthesizer_reports_not_configured_from_candidate_resolution() -> None:
    app = FastAPI()
    snapshot = asyncio.run(
        snapshot_utterance(app, OWNER_ID, generation_id=GENERATION_ID)
    )
    phrase = plan_phrase(snapshot, "안녕하세요.")
    result, plans, chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "failed"
    assert failures == ["not_configured"]
    assert plans == []
    assert chunks == []


def test_phrase_synthesizer_audio_limit_returns_limited_without_chunks() -> None:
    tts = OversizedTTS()
    snapshot = asyncio.run(
        snapshot_utterance(_app_with_tts(tts), OWNER_ID, generation_id=GENERATION_ID)
    )
    phrase = plan_phrase(snapshot, "긴 문장.")
    result, plans, chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "limited"
    assert failures == ["audio_limit"]
    assert plans == []
    assert chunks == []


def test_phrase_synthesizer_partial_audio_failure_never_retries_or_falls_back() -> None:
    primary = PartialFailureTTS()
    fallback = RecordingTTS()
    snapshot = _manual_snapshot(
        primary,
        fallbacks=(_fallback_binding(),),
        fallback_tts=fallback,
    )
    phrase = plan_phrase(snapshot, "안녕하세요.")
    result, plans, chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "failed"
    assert failures == ["invalid_request"]
    assert len(plans) == 1
    assert len(chunks) == 1
    assert fallback.requests == []


def test_phrase_synthesizer_timeout_cancels_provider_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(speech_pipeline, "TTS_PHRASE_TIMEOUT_SECONDS", 0.05)
    tts = SlowTTS()
    snapshot = asyncio.run(
        snapshot_utterance(_app_with_tts(tts), OWNER_ID, generation_id=GENERATION_ID)
    )
    phrase = plan_phrase(snapshot, "느린 문장.")
    result, plans, chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "failed"
    assert failures == ["timeout"]
    assert plans == []
    assert chunks == []
    assert tts.closed is True


def test_voice_plan_uses_snapshot_expression_for_non_neutral_emotion() -> None:
    character = _character()
    tts = RecordingTTS(supports_style=True)
    app = _app_with_tts(tts)
    app.state.characters = _Characters(character)
    app.state.emotion = _make_emotion_engine(character.persona_id, OWNER_ID)
    snapshot = asyncio.run(
        snapshot_utterance(app, OWNER_ID, generation_id=GENERATION_ID)
    )
    assert snapshot.emotion.primary == "joy"
    assert snapshot.expression == "happy"
    phrase = plan_phrase(snapshot, "안녕하세요.")
    result, plans, _chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "ok"
    assert failures == []
    assert plans[0]["plan"]["expression"] == "happy"

    overridden = replace(snapshot, expression="surprised")
    override_phrase = plan_phrase(overridden, "반갑습니다.")
    result, plans, _chunks, failures = _run_synthesizer(overridden, override_phrase)
    assert result == "ok"
    assert failures == []
    assert plans[0]["plan"]["expression"] == "surprised"


def test_phrase_synthesizer_uses_emotion_style_priority_when_supported() -> None:
    tts = RecordingTTS(supports_style=True)
    snapshot = asyncio.run(
        snapshot_utterance(_app_with_tts(tts), OWNER_ID, generation_id=GENERATION_ID)
    )
    snapshot = replace(
        snapshot,
        emotion_voice_style="happy",
        voice_style="warm",
    )
    phrase = plan_phrase(snapshot, "안녕하세요.")
    result, _plans, _chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "ok"
    assert failures == []
    assert tts.requests[0].style == "happy"


def test_phrase_synthesizer_omits_style_and_language_when_unsupported() -> None:
    tts = RecordingTTS(supports_style=False, supports_language=False)
    snapshot = asyncio.run(
        snapshot_utterance(_app_with_tts(tts), OWNER_ID, generation_id=GENERATION_ID)
    )
    snapshot = replace(
        snapshot,
        emotion_voice_style="happy",
        voice_style="warm",
    )
    phrase = plan_phrase(snapshot, "안녕하세요.")
    result, _plans, _chunks, failures = _run_synthesizer(snapshot, phrase)
    assert result == "ok"
    assert failures == []
    assert tts.requests[0].style is None
    assert tts.requests[0].language is None


@dataclass
class _Event:
    seq: int
    stream_id: UUID
    type: str
    payload: SimpleNamespace


class FakeChat:
    def __init__(
        self,
        events: list[_Event],
        *,
        page_size: int = 100,
    ) -> None:
        self._events = events
        self._page_size = page_size

    async def turn_start_cursor(self, owner_id: UUID, turn_id: UUID) -> int:
        del owner_id
        sequences = [event.seq for event in self._events if event.stream_id == turn_id]
        return max(0, min(sequences) - 1) if sequences else 0

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[_Event]:
        del owner_id
        available = [event for event in self._events if event.seq > after]
        return available[: min(limit, self._page_size)]


class _NoCursorChat:
    def __init__(self, events: list[_Event]) -> None:
        self._inner = FakeChat(events)

    async def events(self, owner_id: UUID, after: int, limit: int) -> list[_Event]:
        return await self._inner.events(owner_id, after, limit)


def _chat_event(
    seq: int,
    kind: str,
    *,
    text: str | None = None,
    stream_id: UUID = GENERATION_ID,
) -> _Event:
    payload = SimpleNamespace(text=text) if text is not None else SimpleNamespace()
    return _Event(seq, stream_id, kind, payload)


def _run_runner(
    app: FastAPI,
    *,
    speech_enabled: Any = None,
    cancelled: Any = None,
) -> list[tuple[str, dict[str, Any]]]:
    from pda_api.speech_pipeline import SpeechUtteranceRunner

    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    runner = SpeechUtteranceRunner(
        app,
        OWNER_ID,
        GENERATION_ID,
        generation_id=GENERATION_ID,
        emit=emit,
        speech_enabled=speech_enabled,
        cancelled=cancelled,
        poll_interval=0.005,
    )
    asyncio.run(runner.run())
    return events


def test_runner_streams_validated_phrases_and_emits_single_completion() -> None:
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.voice", text="안녕하세요. "),
            _chat_event(2, "chat.voice", text="반갑습니다."),
            _chat_event(3, "chat.completed"),
        ]
    )
    events = _run_runner(app)
    assert [request.text for request in tts.requests] == ["안녕하세요. ", "반갑습니다."]
    kinds = [kind for kind, _ in events]
    assert kinds == [
        "voice.plan",
        "speech.chunk",
        "voice.plan",
        "speech.chunk",
        "speech.completed",
    ]
    assert events[-1] == ("speech.completed", {"text_fallback": False})
    assert [
        payload["sentence_index"] for kind, payload in events if kind == "voice.plan"
    ] == [
        0,
        1,
    ]
    assert [
        payload["segment_id"] for kind, payload in events if kind == "voice.plan"
    ] == [
        "0:seg_1",
        "1:seg_1",
    ]
    assert all(
        payload["generation_id"] == str(GENERATION_ID) and payload["utterance_id"]
        for kind, payload in events
        if kind in {"voice.plan", "speech.chunk"}
    )


def test_runner_starts_from_turn_start_cursor_and_skips_earlier_events() -> None:
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    previous_turn = uuid4()
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.voice", text="이전 문장. ", stream_id=previous_turn),
            _chat_event(2, "chat.voice", text="건너뛸 문장. ", stream_id=previous_turn),
            _chat_event(3, "chat.voice", text="새 문장. "),
            _chat_event(4, "chat.completed"),
        ]
    )
    events = _run_runner(app)
    assert [request.text for request in tts.requests] == ["새 문장. "]
    assert events[-1] == ("speech.completed", {"text_fallback": False})


@pytest.mark.parametrize("kind", ["chat.voice", "chat.delta"])
def test_runner_receives_first_turn_event_when_chat_queued_is_absent(
    kind: str,
) -> None:
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    previous_turn = uuid4()
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.queued", stream_id=previous_turn),
            _chat_event(2, kind, text="첫 문장. "),
            _chat_event(3, "chat.completed"),
        ]
    )
    events = _run_runner(app)
    assert [request.text for request in tts.requests] == ["첫 문장. "]
    assert events[-1] == ("speech.completed", {"text_fallback": False})


def test_runner_falls_back_to_zero_cursor_without_turn_start_cursor() -> None:
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    app.state.chat = _NoCursorChat(
        [
            _chat_event(1, "chat.voice", text="안녕하세요. "),
            _chat_event(2, "chat.completed"),
        ]
    )
    events = _run_runner(app)
    assert [request.text for request in tts.requests] == ["안녕하세요. "]
    assert events[-1] == ("speech.completed", {"text_fallback": False})


def test_runner_falls_back_to_accumulated_delta_text_when_voice_stream_is_absent() -> (
    None
):
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.delta", text="안녕하세요. "),
            _chat_event(2, "chat.delta", text="반갑습니다. 🌙"),
            _chat_event(3, "chat.completed"),
        ]
    )
    events = _run_runner(app)
    assert [request.text for request in tts.requests] == [
        "안녕하세요. ",
        "반갑습니다. ",
    ]
    assert events[-1] == ("speech.completed", {"text_fallback": False})
    assert sum(1 for kind, _ in events if kind == "speech.completed") == 1


def test_runner_chat_failed_discards_queue_and_stops_once() -> None:
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.voice", text="안녕하세요. "),
            _chat_event(2, "chat.failed"),
            _chat_event(3, "chat.cancelled"),
        ]
    )
    events = _run_runner(app)
    stopped = [kind for kind, _ in events if kind == "speech.stopped"]
    assert len(stopped) == 1
    assert not any(kind == "speech.completed" for kind, _ in events)


def test_runner_external_cancellation_emits_stopped_once() -> None:
    from pda_api.speech_pipeline import SpeechUtteranceRunner

    tts = RecordingTTS()
    app = _app_with_tts(tts)
    app.state.chat = FakeChat([])
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(kind: str, payload: dict[str, Any]) -> None:
        events.append((kind, payload))

    async def run() -> None:
        runner = SpeechUtteranceRunner(
            app,
            OWNER_ID,
            GENERATION_ID,
            generation_id=GENERATION_ID,
            emit=emit,
            poll_interval=0.005,
        )
        task = asyncio.create_task(runner.run())
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert events == [("speech.stopped", {})]


def test_runner_speech_disabled_skips_tts_and_completes_skipped() -> None:
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.voice", text="안녕하세요. "),
            _chat_event(2, "chat.completed"),
        ]
    )
    events = _run_runner(app, speech_enabled=lambda: False)
    assert tts.requests == []
    assert not any(kind in {"voice.plan", "speech.chunk"} for kind, _ in events)
    assert events == [
        ("speech.completed", {"text_fallback": False, "skipped": True}),
    ]


def test_runner_failure_after_audio_stops_remaining_phrases() -> None:
    tts = PartialFailureTTS()
    app = _app_with_tts(tts)
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.voice", text="안녕하세요. "),
            _chat_event(2, "chat.completed"),
        ]
    )
    events = _run_runner(app)
    assert [request.text for request in tts.requests] == ["안녕하세요. "]
    failures = [payload for kind, payload in events if kind == "voice.failed"]
    assert failures == [{"stage": "tts", "code": "invalid_request"}]
    assert events[-1] == ("speech.completed", {"text_fallback": False})


def test_bounded_phrase_queue_applies_phrase_and_char_limits() -> None:
    assert MAX_PENDING_PHRASES == 8
    assert MAX_PENDING_CHARS == 4000

    async def run() -> None:
        queue = _BoundedPhraseQueue(max_phrases=2, max_chars=100)
        snapshot = _manual_snapshot(RecordingTTS())
        first = plan_phrase(snapshot, "첫 문장.", index=0)
        second = plan_phrase(snapshot, "둘째 문장.", index=1)
        third = plan_phrase(snapshot, "셋째 문장.", index=2)
        await queue.put(first)
        await queue.put(second)
        blocked = asyncio.create_task(queue.put(third))
        await asyncio.sleep(0)
        assert not blocked.done()
        assert (await queue.get()) is first
        await asyncio.wait_for(blocked, timeout=1)
        assert (await queue.get()) is second
        assert (await queue.get()) is third
        await queue.put(None)
        assert (await queue.get()) is None

        char_queue = _BoundedPhraseQueue(max_phrases=10, max_chars=8)
        short = plan_phrase(snapshot, "12345", index=0)
        longer = plan_phrase(snapshot, "67890", index=1)
        await char_queue.put(short)
        blocked_char = asyncio.create_task(char_queue.put(longer))
        await asyncio.sleep(0)
        assert not blocked_char.done()
        assert (await char_queue.get()) is short
        await asyncio.wait_for(blocked_char, timeout=1)
        assert (await char_queue.get()) is longer

    asyncio.run(run())


def test_runner_blocks_backpressure_while_provider_is_slow() -> None:
    tts = BlockingTTS()
    app = _app_with_tts(tts)
    events = [
        _chat_event(index + 1, "chat.voice", text=f"{index}번 문장. ")
        for index in range(12)
    ]
    events.append(_chat_event(len(events) + 1, "chat.completed"))
    app.state.chat = FakeChat(events, page_size=1)

    async def run() -> None:
        from pda_api.speech_pipeline import SpeechUtteranceRunner

        emitted: list[tuple[str, dict[str, Any]]] = []

        async def emit(kind: str, payload: dict[str, Any]) -> None:
            emitted.append((kind, payload))

        runner = SpeechUtteranceRunner(
            app,
            OWNER_ID,
            GENERATION_ID,
            generation_id=GENERATION_ID,
            emit=emit,
            poll_interval=0.001,
        )
        task = asyncio.create_task(runner.run())
        await asyncio.wait_for(tts.started.wait(), timeout=2)
        await asyncio.sleep(0.05)
        # Producer must stop reading events once the bounded queue is full.
        assert sum(1 for kind, _ in emitted if kind == "voice.plan") == 0
        tts.release.set()
        await asyncio.wait_for(task, timeout=3)
        assert sum(1 for kind, _ in emitted if kind == "speech.completed") == 1

    asyncio.run(run())


class _ActiveStateCharacters:
    def __init__(self, character: CharacterBundle, generation: UUID, epoch: int = 2):
        self.character = character
        self.generation = generation
        self.epoch = epoch

    async def active_state(self, owner_id: UUID) -> ActiveCharacterState:
        assert owner_id == OWNER_ID
        return ActiveCharacterState(
            character=self.character,
            active=ActiveCharacterMeta(
                character_id=self.character.id,
                bundle_version=self.character.version,
                generation_id=self.generation,
                epoch=self.epoch,
                version=1,
                updated_at=NOW,
            ),
        )

    async def active(self, owner_id: UUID) -> CharacterBundle:
        assert owner_id == OWNER_ID
        return self.character


def test_snapshot_and_payloads_include_character_generation_and_epoch() -> None:
    character = _character()
    generation = uuid4()
    tts = RecordingTTS()
    app = _app_with_tts(tts)
    app.state.characters = _ActiveStateCharacters(character, generation, epoch=3)
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.voice", text="안녕하세요. "),
            _chat_event(2, "chat.completed"),
        ]
    )
    snapshot = asyncio.run(
        snapshot_utterance(app, OWNER_ID, generation_id=GENERATION_ID)
    )
    assert snapshot.character_generation_id == generation
    assert snapshot.character_epoch == 3
    events = _run_runner(app)
    assert all(
        payload["character_generation_id"] == str(generation)
        and payload["character_epoch"] == 3
        for kind, payload in events
        if kind
        in {
            "voice.plan",
            "speech.chunk",
            "speech.completed",
            "speech.stopped",
            "voice.failed",
        }
    )


def test_runner_stops_when_active_character_generation_changes_mid_synthesis() -> None:
    from pda_api.speech_pipeline import SpeechUtteranceRunner

    tts = BlockingTTS()
    character = _character()
    generation = uuid4()
    characters = _ActiveStateCharacters(character, generation)
    app = _app_with_tts(tts)
    app.state.characters = characters
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.voice", text="안녕하세요. "),
            _chat_event(2, "chat.completed"),
        ]
    )

    async def run() -> None:
        emitted: list[tuple[str, dict[str, Any]]] = []

        async def emit(kind: str, payload: dict[str, Any]) -> None:
            emitted.append((kind, payload))

        runner = SpeechUtteranceRunner(
            app,
            OWNER_ID,
            GENERATION_ID,
            generation_id=GENERATION_ID,
            emit=emit,
            poll_interval=0.005,
        )
        task = asyncio.create_task(runner.run())
        await asyncio.wait_for(tts.started.wait(), timeout=2)
        characters.generation = uuid4()
        await asyncio.wait_for(task, timeout=2)
        assert [kind for kind, _ in emitted].count("speech.stopped") == 1
        assert not any(kind == "speech.completed" for kind, _ in emitted)
        assert any(
            payload.get("character_generation_id") == str(generation)
            for kind, payload in emitted
            if kind == "speech.stopped"
        )

    asyncio.run(run())


def test_voice_failure_payloads_include_character_context_when_present() -> None:
    tts = RecordingTTS(failure="invalid_request")
    character = _character()
    generation = uuid4()
    app = _app_with_tts(tts)
    app.state.characters = _ActiveStateCharacters(character, generation, epoch=4)
    app.state.chat = FakeChat(
        [
            _chat_event(1, "chat.voice", text="안녕하세요. "),
            _chat_event(2, "chat.completed"),
        ]
    )
    events = _run_runner(app)
    failures = [payload for kind, payload in events if kind == "voice.failed"]
    assert failures == [
        {
            "stage": "tts",
            "code": "invalid_request",
            "character_generation_id": str(generation),
            "character_epoch": 4,
        }
    ]


class _GenerationOnlyCharacters:
    def __init__(self, generation: UUID) -> None:
        self.generation = generation
        self.generation_calls = 0
        self.active_state_calls = 0

    async def active_generation_id(self, owner_id: UUID) -> UUID | None:
        assert owner_id == OWNER_ID
        self.generation_calls += 1
        return self.generation

    async def active_state(self, owner_id: UUID) -> ActiveCharacterState:
        assert owner_id == OWNER_ID
        self.active_state_calls += 1
        raise AssertionError("active_state must not be polled for staleness")


def test_character_staleness_prefers_lightweight_active_generation_lookup() -> None:
    from pda_api.speech_pipeline import (
        CHARACTER_WATCH_INTERVAL_SECONDS,
        SpeechUtteranceRunner,
    )

    assert CHARACTER_WATCH_INTERVAL_SECONDS == 0.25
    character = _character()
    generation = uuid4()

    async def run() -> None:
        app = _app_with_tts(RecordingTTS())
        app.state.characters = _ActiveStateCharacters(character, generation)
        snapshot = await snapshot_utterance(app, OWNER_ID, generation_id=GENERATION_ID)
        watcher = _GenerationOnlyCharacters(generation)
        app.state.characters = watcher

        async def emit(kind: str, payload: dict[str, Any]) -> None:
            del kind, payload

        runner = SpeechUtteranceRunner(
            app,
            OWNER_ID,
            GENERATION_ID,
            generation_id=GENERATION_ID,
            emit=emit,
            snapshot=snapshot,
        )
        assert runner._watch_interval == CHARACTER_WATCH_INTERVAL_SECONDS
        assert await runner._character_stale() is False
        watcher.generation = uuid4()
        assert await runner._character_stale() is True
        assert watcher.generation_calls == 2
        assert watcher.active_state_calls == 0

    asyncio.run(run())
