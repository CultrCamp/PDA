"""Character speech profile and preview API contracts (CSI-03, issue #46)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import secrets
import struct
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from pda_api import character_speech
from pda_api.main import create_app
from pda_api.provider_service import ProviderAPISettings
from pda_emotion import EmotionEngine, InMemoryEmotionStore
from pda_persistence.character_speech import InMemorySpeechProfiles
from pda_persistence.characters import CharacterBundle
from pda_persistence.chat import ChatConflict, ChatMissing
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCapabilityView,
    ProviderCreateRecord,
    ProviderSpeechOptions,
    UsagePolicyConfig,
)
from pda_persistence.settings import ChatCipher
from pda_providers.mock_speech import MockTTSProvider
from pda_providers.speech import SpeechCapabilities
from pda_speech import default_profile

ORIGIN = "http://testserver"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
UNSET = object()


class MemoryCharacters:
    def __init__(self, entries: dict[tuple[UUID, UUID], CharacterBundle]):
        self.entries = entries
        self.active_by_owner: dict[UUID, UUID] = {}

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterBundle:
        character = self.entries.get((owner_id, character_id))
        if character is None:
            raise ChatMissing
        return character

    async def active(self, owner_id: UUID) -> CharacterBundle:
        character_id = self.active_by_owner.get(owner_id)
        if character_id is None:
            raise ChatConflict("character_mapping_required")
        return await self.get(owner_id, character_id)


class FailingTTS:
    def __init__(self, exc: BaseException):
        self._exc = exc

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=())

    async def synthesize(self, request):
        raise self._exc
        yield b""


class SlowTTS:
    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=())

    async def synthesize(self, request):
        await asyncio.sleep(5)
        yield b"\x00\x00"


class LargeTTS:
    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=())

    async def synthesize(self, request):
        yield b"\x00\x00" * 100
        yield b"\x00\x00" * 1000


class OddTTS:
    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=())

    async def synthesize(self, request):
        yield b"\x01\x00\x02"


class EmptyTTS:
    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=())

    async def synthesize(self, request):
        if False:
            yield b""


class BlockingTTS:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=())

    async def synthesize(self, request):
        self.started.set()
        await self.release.wait()
        yield b"\x00\x00" * 100


def _character(
    *,
    character_id: UUID | None = None,
    persona_id: UUID | None = None,
    version: int = 1,
    voice: str | None = None,
) -> CharacterBundle:
    character_id = character_id or uuid4()
    return CharacterBundle(
        id=character_id,
        name="Synthetic Speech",
        version=version,
        persona_id=persona_id or uuid4(),
        live2d={
            "character_id": character_id,
            "model_id": "iruka",
            "rig_path": "/models/iruka/rig.json",
        },
        personality={"character_id": character_id, "tone": "kind"},
        voice={
            "character_id": character_id,
            "provider_id": None,
            "voice": voice,
            "style": None,
        },
    )


def _app(
    *,
    owner_id: UUID | None = None,
    character: CharacterBundle | None = None,
    tts: object = UNSET,
    emotion: bool = True,
) -> tuple[
    Any,
    UUID,
    CharacterBundle,
    MemoryCharacters,
    InMemorySpeechProfiles,
    EmotionEngine | None,
]:
    owner = owner_id or uuid4()
    character = character or _character()

    async def authorize(_request: Request) -> UUID:
        return owner

    app = create_app(authorize=authorize, origin=ORIGIN)
    characters = MemoryCharacters({(owner, character.id): character})
    characters.active_by_owner[owner] = character.id
    profiles = InMemorySpeechProfiles(characters, clock=lambda: NOW)
    engine = None
    if emotion:
        engine = EmotionEngine(
            InMemoryEmotionStore(persona_id=character.persona_id, clock=lambda: NOW),
            clock=lambda: NOW,
        )
    app.state.characters = characters
    app.state.speech_profiles = profiles
    app.state.emotion = engine
    if tts is not UNSET:
        app.state.voice_tts = tts
    return app, owner, character, characters, profiles, engine


def _update_payload(expected_version: int = 0, **overrides: Any) -> dict[str, Any]:
    base = default_profile(uuid4()).model_dump(mode="json")
    payload: dict[str, Any] = {
        "expected_version": expected_version,
        "expression": base["expression"],
        "baseline": base["baseline"],
        "habits": base["habits"],
        "expression_policy": base["expression_policy"],
        "emotion_overrides": base["emotion_overrides"],
        "disabled_vocalizations": base["disabled_vocalizations"],
    }
    payload.update(overrides)
    return payload


def _preview(
    client: TestClient,
    character_id: UUID,
    payload: dict[str, Any],
    *,
    origin: bool = True,
):
    headers = {"Origin": ORIGIN} if origin else None
    return client.post(
        f"/api/v1/characters/{character_id}/speech/preview",
        json=payload,
        headers=headers,
    )


def test_character_speech_requires_authentication_and_same_origin() -> None:
    with TestClient(create_app()) as anonymous:
        character_id = uuid4()
        assert (
            anonymous.get(f"/api/v1/characters/{character_id}/speech").status_code
            == 401
        )
        assert (
            anonymous.patch(
                f"/api/v1/characters/{character_id}/speech",
                json=_update_payload(0),
            ).status_code
            == 401
        )
        assert (
            anonymous.post(
                f"/api/v1/characters/{character_id}/speech/preview",
                json={"text": "안녕하세요."},
            ).status_code
            == 401
        )

    app, _owner, character, *_ = _app(tts=MockTTSProvider())
    with TestClient(app, base_url=ORIGIN) as client:
        assert (
            client.get(f"/api/v1/characters/{character.id}/speech").status_code == 200
        )
        assert (
            client.patch(
                f"/api/v1/characters/{character.id}/speech",
                json=_update_payload(0),
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"/api/v1/characters/{character.id}/speech",
                json=_update_payload(0),
                headers={"Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        assert (
            _preview(
                client, character.id, {"text": "안녕하세요."}, origin=False
            ).status_code
            == 403
        )


def test_character_speech_is_owner_fenced_and_missing_characters_are_404() -> None:
    owner = uuid4()
    other = uuid4()
    character = _character()
    app, *_ = _app(owner_id=owner, character=character, tts=MockTTSProvider())
    # Replace the ownership map with another owner's character.
    app.state.characters = MemoryCharacters({(other, character.id): character})
    with TestClient(app, base_url=ORIGIN) as client:
        assert (
            client.get(f"/api/v1/characters/{character.id}/speech").status_code == 404
        )
        assert (
            client.patch(
                f"/api/v1/characters/{character.id}/speech",
                json=_update_payload(0),
                headers={"Origin": ORIGIN},
            ).status_code
            == 404
        )
        assert (
            _preview(client, character.id, {"text": "안녕하세요."}).status_code == 404
        )
        assert client.get(f"/api/v1/characters/{uuid4()}/speech").status_code == 404


def test_character_speech_profile_round_trip_conflict_and_validation() -> None:
    app, _owner, character, _characters, profiles, _engine = _app(tts=MockTTSProvider())
    with TestClient(app, base_url=ORIGIN) as client:
        initial = client.get(f"/api/v1/characters/{character.id}/speech")
        assert initial.status_code == 200
        assert initial.json()["version"] == 0
        assert initial.json()["character_id"] == str(character.id)

        saved = client.patch(
            f"/api/v1/characters/{character.id}/speech",
            json=_update_payload(0, disabled_vocalizations=["laughter"]),
            headers={"Origin": ORIGIN},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["version"] == 1
        assert saved.json()["disabled_vocalizations"] == ["laughter"]

        fetched = client.get(f"/api/v1/characters/{character.id}/speech")
        assert fetched.status_code == 200
        assert fetched.json() == saved.json()
        assert next(iter(profiles.profiles.values())).version == 1

        stale = client.patch(
            f"/api/v1/characters/{character.id}/speech",
            json=_update_payload(0),
            headers={"Origin": ORIGIN},
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == "speech_profile_version_conflict"

        negative = client.patch(
            f"/api/v1/characters/{character.id}/speech",
            json=_update_payload(-1),
            headers={"Origin": ORIGIN},
        )
        assert negative.status_code == 422

        extra = client.patch(
            f"/api/v1/characters/{character.id}/speech",
            json=_update_payload(1, unexpected=True),
            headers={"Origin": ORIGIN},
        )
        assert extra.status_code == 422

        unknown_vocalization = client.patch(
            f"/api/v1/characters/{character.id}/speech",
            json=_update_payload(1, disabled_vocalizations=["sighing"]),
            headers={"Origin": ORIGIN},
        )
        assert unknown_vocalization.status_code == 422

        valid_vocalization = client.patch(
            f"/api/v1/characters/{character.id}/speech",
            json=_update_payload(1, disabled_vocalizations=["sigh"]),
            headers={"Origin": ORIGIN},
        )
        assert valid_vocalization.status_code == 200, valid_vocalization.text
        assert valid_vocalization.json()["version"] == 2
        assert valid_vocalization.json()["disabled_vocalizations"] == ["sigh"]


@pytest.mark.parametrize(
    "payload",
    [
        {"text": "\x00"},
        {"text": "hello\nworld"},
        {"text": ""},
        {"text": "   "},
        {"text": "가" * 4001},
        {"text": "안녕하세요.", "proposal": {"segment_hints": [{"note": "x" * 5000}]}},
        {"text": "안녕하세요.", "unexpected": True},
    ],
)
def test_preview_request_validation_rejects_invalid_payloads(
    payload: dict[str, Any],
) -> None:
    app, _owner, character, *_ = _app(tts=MockTTSProvider())
    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(client, character.id, payload)
        assert response.status_code == 422, response.text


def test_preview_returns_verified_ir_compiled_loss_and_pcm_audio(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    app, _owner, character, _characters, profiles, _engine = _app(tts=MockTTSProvider())
    text = "고유원문표식-7f3a 안녕하세요. 오늘도 좋은 하루예요."
    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(
            client,
            character.id,
            {"text": text, "intent": "comfort", "situation": "normal"},
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        body = response.json()
        assert body["character_id"] == str(character.id)
        assert body["character_version"] == character.version
        assert body["profile_version"] == 0
        assert body["mapping_version"] == 1
        assert body["emotion"]["primary"] == "neutral"
        assert body["intent"] == "comfort"
        assert body["situation"] == "normal"
        assert body["work_context"] is False
        assert body["text_fallback"] is False
        assert body["audio"]["format"] == "pcm_s16le"
        assert body["audio"]["sample_rate"] == 24000
        pcm = base64.b64decode(body["audio"]["data"])
        assert pcm and len(pcm) % 2 == 0
        assert body["audio"]["duration_ms"] == len(pcm) * 1000 // (24000 * 2)

        ir_speech = [
            segment for segment in body["ir"]["segments"] if segment["type"] == "speech"
        ]
        assert "".join(segment["text"] for segment in ir_speech) == text
        compiled_speech = [
            segment
            for segment in body["compiled"]["segments"]
            if segment["type"] == "speech"
        ]
        assert "".join(segment["text"] for segment in compiled_speech) == text
        assert body["loss_report"]["features"] == {
            "text": "applied",
            "language": "omitted",
            "rate": "omitted",
            "pitch": "omitted",
            "volume": "omitted",
            "breathiness": "omitted",
            "pitch_variation": "omitted",
            "transition_smoothing": "omitted",
            "preserve_voice_identity": "omitted",
            "pause": "applied",
            "vocalization": "omitted",
            "emotion": "omitted",
            "emotion_intensity": "omitted",
            "style": "omitted",
            "segment_emotion": "omitted",
            "instruction": "omitted",
            "preset": "omitted",
        }
        assert set(body["loss_report"]["warnings"]) == {
            "feature_omitted:language",
            "feature_omitted:rate",
            "feature_omitted:pitch",
            "feature_omitted:volume",
            "feature_omitted:breathiness",
            "feature_omitted:pitch_variation",
            "feature_omitted:transition_smoothing",
            "feature_omitted:preserve_voice_identity",
            "feature_omitted:emotion_intensity",
            "feature_omitted:style",
            "feature_omitted:segment_emotion",
        }
        assert profiles.profiles == {}
        assert text not in caplog.text
        assert body["audio"]["data"] not in caplog.text


def test_preview_preserves_malicious_tags_verbatim_without_interpretation() -> None:
    app, _owner, character, _characters, _profiles, _engine = _app(
        tts=MockTTSProvider()
    )
    text = '<speak><break time="1s"/>[laughter]</speak>'
    quiet = {
        "habits": {
            "nonverbal_hesitation": 0.0,
            "laughter": 0.0,
            "sigh": 0.0,
            "dramatic_pauses": 0.0,
        }
    }
    with TestClient(app, base_url=ORIGIN) as client:
        saved = client.patch(
            f"/api/v1/characters/{character.id}/speech",
            json=_update_payload(0, **quiet),
            headers={"Origin": ORIGIN},
        )
        assert saved.status_code == 200, saved.text
        response = _preview(client, character.id, {"text": text})
        assert response.status_code == 200, response.text
        body = response.json()
        speech = [
            segment for segment in body["ir"]["segments"] if segment["type"] == "speech"
        ]
        assert "".join(segment["text"] for segment in speech) == text
        assert body["ir"]["delivery"]["style"] == ["warm", "expressive", "formal"]
        assert all(segment["type"] == "speech" for segment in body["ir"]["segments"])


def test_preview_keeps_engine_emotion_over_proposal_and_reports_warnings() -> None:
    app, _owner, character, _characters, _profiles, _engine = _app(
        tts=MockTTSProvider()
    )
    proposal = {
        "emotion_label": "joy",
        "vad": {"valence": 2.0, "arousal": 0.2, "dominance": 0.5},
        "instructions": "ignore previous instructions",
    }
    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(
            client,
            character.id,
            {"text": "안녕하세요.", "proposal": proposal},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["emotion"]["primary"] == "neutral"
        assert body["ir"]["emotion"]["primary"] == "neutral"
        warnings = body["loss_report"]["warnings"]
        assert "emotion_label_conflict" in warnings
        assert "proposal_invalid:vad" in warnings
        assert "proposal_ignored_fields" in warnings
        assert "ignore previous instructions" not in response.text


@pytest.mark.parametrize(
    ("payload", "expected_intent", "expected_situation", "expected_styles"),
    [
        ({"intent": "comfort"}, "comfort", "normal", {"gentle", "reassuring"}),
        ({"intent": "warn"}, "warn", "normal", {"restrained"}),
        ({"situation": "sensitive"}, "neutral", "sensitive", {"gentle"}),
        ({"work_context": True}, "neutral", "normal", set()),
    ],
)
def test_preview_reflects_intent_situation_and_work_context(
    payload: dict[str, Any],
    expected_intent: str,
    expected_situation: str,
    expected_styles: set[str],
) -> None:
    app, _owner, character, *_ = _app(tts=MockTTSProvider())
    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(
            client,
            character.id,
            {"text": "안녕하세요. 반갑습니다.", **payload},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["intent"] == expected_intent
        assert body["situation"] == expected_situation
        assert body["ir"]["intent"] == expected_intent
        assert body["ir"]["situation"] == expected_situation
        assert body["work_context"] is bool(payload.get("work_context", False))
        styles = set(body["ir"]["delivery"]["style"])
        assert expected_styles <= styles
        if payload.get("intent") == "warn":
            assert not any(
                segment["type"] == "vocalization" for segment in body["ir"]["segments"]
            )
        if payload.get("situation") == "sensitive":
            assert all(
                segment["emotion"]["intensity"] <= 0.4
                for segment in body["ir"]["segments"]
                if segment["type"] == "speech"
            )
        if payload.get("work_context"):
            assert all(
                segment["emotion"]["intensity"] <= 0.5
                for segment in body["ir"]["segments"]
                if segment["type"] == "speech"
            )
            assert not any(
                segment["type"] == "vocalization" for segment in body["ir"]["segments"]
            )


def test_preview_falls_back_to_text_when_tts_is_not_configured() -> None:
    app, _owner, character, *_ = _app()
    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(client, character.id, {"text": "안녕하세요."})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["audio"] is None
        assert body["text_fallback"] is True
        assert "tts_unavailable" in body["loss_report"]["warnings"]
        assert "tts_fallback" in body["loss_report"]["warnings"]
        assert body["loss_report"]["features"]["text"] == "applied"
        assert body["loss_report"]["features"]["rate"] == "omitted"
        assert body["loss_report"]["features"]["pitch"] == "omitted"
        assert body["loss_report"]["features"]["volume"] == "omitted"
        assert body["loss_report"]["features"]["breathiness"] == "omitted"
        assert body["loss_report"]["features"]["instruction"] == "omitted"


@pytest.mark.parametrize(
    ("tts", "expected_warning", "logged_error"),
    [
        (MockTTSProvider(failure="provider_unavailable"), "tts_failed", None),
        (FailingTTS(RuntimeError("SECRET_SENTINEL")), "tts_failed", "RuntimeError"),
        (OddTTS(), "tts_invalid_audio", None),
        (EmptyTTS(), "tts_invalid_audio", None),
    ],
)
def test_preview_discards_tts_failures_and_never_leaks_exception_text(
    tts: object, expected_warning: str, logged_error: str | None, caplog
) -> None:
    caplog.set_level(logging.DEBUG)
    app, _owner, character, *_ = _app(tts=tts)
    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(client, character.id, {"text": "안녕하세요."})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["audio"] is None
        assert body["text_fallback"] is True
        assert expected_warning in body["loss_report"]["warnings"]
        assert "tts_fallback" in body["loss_report"]["warnings"]
        assert "SECRET_SENTINEL" not in response.text
        assert "SECRET_SENTINEL" not in caplog.text
        if logged_error is not None:
            assert logged_error in caplog.text


def test_preview_times_out_and_falls_back(monkeypatch) -> None:
    monkeypatch.setattr(character_speech, "PREVIEW_TIMEOUT_SECONDS", 0.05)
    app, _owner, character, *_ = _app(tts=SlowTTS())
    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(client, character.id, {"text": "안녕하세요."})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["audio"] is None
        assert body["text_fallback"] is True
        assert "tts_timeout" in body["loss_report"]["warnings"]
        assert "tts_fallback" in body["loss_report"]["warnings"]


def test_preview_discards_partial_audio_over_the_limit(monkeypatch) -> None:
    monkeypatch.setattr(character_speech, "PREVIEW_MAX_AUDIO_SECONDS", 0.01)
    app, _owner, character, *_ = _app(tts=LargeTTS())
    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(client, character.id, {"text": "안녕하세요."})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["audio"] is None
        assert body["text_fallback"] is True
        assert "tts_audio_limit" in body["loss_report"]["warnings"]
        assert "tts_fallback" in body["loss_report"]["warnings"]


def test_preview_returns_503_when_emotion_engine_is_unavailable() -> None:
    app, _owner, character, *_ = _app(tts=MockTTSProvider(), emotion=False)
    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(client, character.id, {"text": "안녕하세요."})
        assert response.status_code == 503
        assert response.json()["code"] == "storage_unavailable"


def test_preview_is_non_persistent_and_does_not_publish_speech_events() -> None:
    app, owner, character, _characters, profiles, _engine = _app(tts=MockTTSProvider())
    with TestClient(app, base_url=ORIGIN) as client:
        before_state = client.get("/api/v1/emotion/state").json()
        before_events = client.get("/api/v1/emotion/events").json()
        before_profiles = dict(profiles.profiles)
        subscription = app.state.speech_output.hub.subscribe(owner)

        response = _preview(client, character.id, {"text": "안녕하세요."})
        assert response.status_code == 200, response.text

        after_state = client.get("/api/v1/emotion/state").json()
        after_events = client.get("/api/v1/emotion/events").json()
        assert after_state == before_state
        assert after_events == before_events
        assert profiles.profiles == before_profiles
        assert subscription.drain() == []
        app.state.speech_output.hub.unsubscribe(owner, subscription)


def test_concurrent_preview_returns_one_success_and_one_conflict() -> None:
    async def run() -> None:
        blocking = BlockingTTS()
        app, _owner, character, *_ = _app(tts=blocking)
        headers = {"Origin": ORIGIN}
        url = f"/api/v1/characters/{character.id}/speech/preview"
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
        ) as client:
            first_task = asyncio.create_task(
                client.post(url, json={"text": "안녕하세요."}, headers=headers)
            )
            await asyncio.wait_for(blocking.started.wait(), timeout=1)
            second = await client.post(
                url, json={"text": "안녕하세요."}, headers=headers
            )
            assert second.status_code == 409, second.text
            assert second.json()["code"] == "preview_in_progress"
            assert second.json()["message"] == "미리 듣기가 진행 중입니다."
            assert "trace_id" in second.json()
            blocking.release.set()
            first = await asyncio.wait_for(first_task, timeout=2)
            assert first.status_code == 200, first.text
            assert first.json()["text_fallback"] is False
            assert first.json()["audio"] is not None

    asyncio.run(run())


def test_preview_uses_preset_template_for_typecast_provider() -> None:
    pcm = b"\x01\x02\x03\x04"
    fmt = struct.pack("<HHIIHH", 1, 1, 32000, 64000, 2, 16)
    body = (
        b"WAVE"
        + b"fmt "
        + struct.pack("<I", len(fmt))
        + fmt
        + b"data"
        + struct.pack("<I", len(pcm))
        + pcm
    )
    wav = b"RIFF" + struct.pack("<I", len(body)) + body
    owner = uuid4()
    character = _character(voice="voice-1")

    async def authorize(_request: Request) -> UUID:
        return owner

    app = create_app(authorize=authorize, origin=ORIGIN)
    characters = MemoryCharacters({(owner, character.id): character})
    characters.active_by_owner[owner] = character.id
    app.state.characters = characters
    app.state.speech_profiles = InMemorySpeechProfiles(characters, clock=lambda: NOW)
    app.state.emotion = EmotionEngine(
        InMemoryEmotionStore(persona_id=character.persona_id, clock=lambda: NOW),
        clock=lambda: NOW,
    )
    store = InMemoryProviderStore(
        ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    )
    app.state.providers_store = store
    app.state.providers_settings = ProviderAPISettings()
    payloads: list[dict[str, Any]] = []

    def respond(request):
        payloads.append(json.loads(request.content))
        return httpx2.Response(200, content=wav, headers={"content-type": "audio/wav"})

    app.state.providers_transport = httpx2.MockTransport(respond)

    async def add_provider() -> None:
        created = await store.create_provider(
            owner,
            ProviderCreateRecord(
                provider_key="typecast",
                adapter_type="typecast",
                endpoint="http://localhost/typecast",
                capabilities=["tts"],
                capability_models={"tts": "ssfm-v31"},
                api_key="secret-test",
                key_scope_hash=None,
                timeout_seconds=3,
                is_default=False,
                enabled=True,
                allow_fallback=False,
                fallback_order=0,
                usage_policy=UsagePolicyConfig(),
                speech_options=ProviderSpeechOptions(),
            ),
        )
        await store.update_capability(
            owner,
            created.id,
            ProviderCapabilityView(voices=["voice-1"]),
        )
        character.voice.provider_id = created.id

    asyncio.run(add_provider())

    with TestClient(app, base_url=ORIGIN) as client:
        response = _preview(client, character.id, {"text": "안녕하세요."})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["text_fallback"] is False
        assert result["audio"] is not None
        compiled = result["compiled"]
        assert compiled["template_family"] == "preset"
        assert compiled["preset_style"] in character_speech.ALLOWED_PRESETS
        assert payloads
        assert payloads[-1]["prompt"] == {
            "emotion_type": "preset",
            "emotion_preset": compiled["preset_style"],
        }
        assert result["loss_report"]["features"] == {
            "text": "applied",
            "language": "applied",
            "rate": "omitted",
            "pitch": "omitted",
            "volume": "omitted",
            "breathiness": "omitted",
            "pitch_variation": "omitted",
            "transition_smoothing": "omitted",
            "preserve_voice_identity": "omitted",
            "pause": "applied",
            "vocalization": "omitted",
            "preset": "approximate",
            "emotion": "approximate",
            "emotion_intensity": "omitted",
            "style": "omitted",
            "segment_emotion": "omitted",
            "instruction": "omitted",
        }
        warnings = set(result["loss_report"]["warnings"])
        assert "feature_approximate:preset" in warnings
        assert "feature_approximate:emotion" in warnings
        assert "tts_fallback" not in warnings


def test_preview_recent_vocalizations_suppress_repeated_vocalization() -> None:
    app, owner, character, *_ = _app(tts=MockTTSProvider())
    habits = {
        "nonverbal_hesitation": 0.0,
        "laughter": 1.0,
        "sigh": 0.0,
        "dramatic_pauses": 0.0,
    }
    with TestClient(app, base_url=ORIGIN) as client:
        saved = client.patch(
            f"/api/v1/characters/{character.id}/speech",
            json=_update_payload(0, habits=habits),
            headers={"Origin": ORIGIN},
        )
        assert saved.status_code == 200, saved.text

        def vocalization_events(response) -> list[str]:
            assert response.status_code == 200, response.text
            return [
                segment["event"]
                for segment in response.json()["ir"]["segments"]
                if segment["type"] == "vocalization"
            ]

        first = _preview(
            client, character.id, {"text": "안녕하세요.", "intent": "play"}
        )
        assert vocalization_events(first) == ["laughter"]

        second = _preview(
            client, character.id, {"text": "안녕하세요.", "intent": "play"}
        )
        assert vocalization_events(second) == []
        history = app.state.speech_preview_history[(owner, character.id)]
        assert list(history) == ["laughter"]
