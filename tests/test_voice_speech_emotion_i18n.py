"""Speech, emotion, and generic API message localization (issue #236)."""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx2
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from pda_api.main import create_app
from pda_emotion import EmotionEngine, InMemoryEmotionStore
from pda_persistence.character_speech import InMemorySpeechProfiles
from pda_persistence.characters import CharacterBundle
from pda_persistence.chat import ChatCapacity, ChatMissing, ChatUnavailable
from pda_persistence.context_capture import (
    ContextCaptureConflict,
    ContextCaptureInvalid,
    ContextCaptureMissing,
    ContextCaptureUnavailable,
)
from pda_persistence.emotion import EmotionUnavailable
from pda_persistence.i18n import SERVER_MESSAGES, translate_server_message
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCapability,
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
LOCALES = ("ko", "ja", "zh-CN", "zh-TW", "en")

SPEECH_MESSAGES: dict[str, str] = {
    "speech.preview_in_progress": "미리 듣기가 진행 중입니다.",
    "speech.profile_version_conflict": (
        "표현 프로파일 버전이 변경되었습니다. "
        "최신 값을 불러온 뒤 다시 시도해 주세요."
    ),
    "speech.binding_provider_unavailable": (
        "설정한 대체 음성 Provider를 찾을 수 없습니다."
    ),
    "speech.binding_provider_disabled": (
        "비활성화된 Provider는 대체 음성으로 사용할 수 없습니다."
    ),
    "speech.binding_tts_unsupported": "이 Provider는 음성 합성을 지원하지 않습니다.",
    "speech.binding_model_mismatch": "Provider에 설정된 음성 모델과 일치하지 않습니다.",
    "speech.binding_voice_unavailable": "선택한 음성을 이 Provider에서 사용할 수 없습니다.",
}

EMOTION_MESSAGES: dict[str, str] = {
    "emotion.storage_unavailable": "감정 저장소에 연결할 수 없습니다.",
}

API_MESSAGES: dict[str, str] = {
    "api.invalid_request": "입력값을 확인해 주세요.",
    "api.auth_required": "인증된 소유자 세션이 필요합니다.",
    "api.origin_denied": "이 페이지에서 요청을 보낼 수 없습니다.",
    "api.not_found": "요청한 항목을 찾을 수 없습니다.",
    "api.request_error": "요청을 처리할 수 없습니다.",
    "api.queue_full": "대기 중인 메시지를 처리하고 있습니다.",
    "api.chat_storage_unavailable": "대화 저장소에 연결할 수 없습니다.",
    "api.context_capture_conflict": (
        "다른 곳에서 캡처 설정이 변경되었습니다. 다시 확인한 뒤 저장해 주세요."
    ),
    "api.context_capture_storage_unavailable": "진단 저장소를 사용할 수 없습니다.",
}


def test_voice_speech_emotion_messages_translate_all_locales() -> None:
    for messages in (SPEECH_MESSAGES, EMOTION_MESSAGES, API_MESSAGES):
        for key, korean in messages.items():
            assert SERVER_MESSAGES["ko"][key] == korean
            assert translate_server_message(key) == korean
            assert translate_server_message(key, "ko") == korean
            for locale in LOCALES:
                assert key in SERVER_MESSAGES[locale]
                expected = translate_server_message(key, locale)
                assert expected != key
                assert expected.strip()
                if locale != "ko":
                    assert expected != korean


class _BlockingTTS:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=())

    async def synthesize(self, request):
        del request
        self.started.set()
        await self.release.wait()
        yield b"\x00\x00" * 100


class _MemoryCharacters:
    def __init__(self, entries: dict[tuple[UUID, UUID], CharacterBundle]):
        self.entries = entries

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterBundle:
        character = self.entries.get((owner_id, character_id))
        if character is None:
            raise ChatMissing
        return character


def _character() -> CharacterBundle:
    character_id = uuid4()
    return CharacterBundle(
        id=character_id,
        name="Synthetic Speech",
        version=1,
        persona_id=uuid4(),
        live2d={
            "character_id": character_id,
            "model_id": "iruka",
            "rig_path": "/models/iruka/rig.json",
        },
        personality={"character_id": character_id, "tone": "kind"},
        voice={
            "character_id": character_id,
            "provider_id": None,
            "voice": None,
            "style": None,
        },
    )


def _speech_app(*, tts: object | None = None, emotion: bool = True):
    owner = uuid4()
    character = _character()

    async def authorize(_request: Request) -> UUID:
        return owner

    app = create_app(authorize=authorize, origin=ORIGIN)
    characters = _MemoryCharacters({(owner, character.id): character})
    app.state.characters = characters
    app.state.speech_profiles = InMemorySpeechProfiles(characters, clock=lambda: NOW)
    app.state.emotion = (
        EmotionEngine(
            InMemoryEmotionStore(persona_id=character.persona_id, clock=lambda: NOW),
            clock=lambda: NOW,
        )
        if emotion
        else None
    )
    if tts is not None:
        app.state.voice_tts = tts
    return app, owner, character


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


def _patch_speech(
    client: TestClient,
    character_id: UUID,
    expected_version: int = 0,
    **overrides: Any,
):
    return client.patch(
        f"/api/v1/characters/{character_id}/speech",
        json=_update_payload(expected_version, **overrides),
        headers={"Origin": ORIGIN},
    )


def _provider_store() -> InMemoryProviderStore:
    return InMemoryProviderStore(
        ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
    )


async def _add_provider(
    store: InMemoryProviderStore,
    owner: UUID,
    *,
    provider_key: str = "tts-main",
    capabilities: list[ProviderCapability] | None = None,
    capability_models: dict[ProviderCapability, str] | None = None,
    enabled: bool = True,
    voices: list[str] | None = None,
):
    created = await store.create_provider(
        owner,
        ProviderCreateRecord(
            provider_key=provider_key,
            adapter_type="openai_compatible",
            endpoint="https://example.com/v1",
            capabilities=capabilities if capabilities is not None else ["tts"],
            capability_models=(
                capability_models if capability_models is not None else {"tts": "tts-1"}
            ),
            api_key="secret-test",
            key_scope_hash=None,
            timeout_seconds=3,
            is_default=False,
            enabled=enabled,
            allow_fallback=False,
            fallback_order=0,
            usage_policy=UsagePolicyConfig(),
            speech_options=ProviderSpeechOptions(),
        ),
    )
    if voices is not None:
        await store.update_capability(
            owner, created.id, ProviderCapabilityView(voices=voices)
        )
        created = await store.get_provider(owner, created.id)
    return created


def _binding_payload(provider_id: UUID, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "provider_id": str(provider_id),
        "model_id": "tts-1",
        "voice": None,
        "language": "ko-KR",
        "region": None,
    }
    payload.update(overrides)
    return payload


def test_character_speech_validation_errors_follow_server_locale() -> None:
    for locale in LOCALES:
        app, owner, character = _speech_app(tts=MockTTSProvider())
        app.state.current_locale = lambda value=locale: value
        store = _provider_store()
        app.state.providers_store = store
        valid = asyncio.run(
            _add_provider(store, owner, provider_key="valid", voices=["voice-1"])
        )
        disabled = asyncio.run(
            _add_provider(
                store,
                owner,
                provider_key="disabled",
                enabled=False,
                voices=["voice-1"],
            )
        )
        non_tts = asyncio.run(
            _add_provider(
                store,
                owner,
                provider_key="llm-only",
                capabilities=["llm"],
                capability_models={"llm": "gpt-4o"},
            )
        )
        cases = [
            (
                uuid4(),
                "speech_binding_provider_unavailable",
                "speech.binding_provider_unavailable",
                {},
            ),
            (
                disabled.id,
                "speech_binding_provider_disabled",
                "speech.binding_provider_disabled",
                {},
            ),
            (
                non_tts.id,
                "speech_binding_tts_unsupported",
                "speech.binding_tts_unsupported",
                {},
            ),
            (
                valid.id,
                "speech_binding_model_mismatch",
                "speech.binding_model_mismatch",
                {"model_id": "other-model"},
            ),
            (
                valid.id,
                "speech_binding_voice_unavailable",
                "speech.binding_voice_unavailable",
                {"voice": "voice-2"},
            ),
        ]
        with TestClient(app, base_url=ORIGIN) as client:
            for provider_id, code, key, overrides in cases:
                response = _patch_speech(
                    client,
                    character.id,
                    0,
                    fallback_bindings=[_binding_payload(provider_id, **overrides)],
                )
                assert response.status_code == 422, response.text
                body = response.json()
                assert body["code"] == code
                assert body["message"] == translate_server_message(key, locale)


def test_character_speech_profile_conflict_follows_server_locale() -> None:
    for locale in LOCALES:
        app, _owner, character = _speech_app(tts=MockTTSProvider())
        app.state.current_locale = lambda value=locale: value
        with TestClient(app, base_url=ORIGIN) as client:
            saved = _patch_speech(client, character.id, 0)
            assert saved.status_code == 200, saved.text

            conflict = client.post(
                f"/api/v1/characters/{character.id}/speech/preview",
                json={"text": "안녕하세요.", "expected_profile_version": 0},
                headers={"Origin": ORIGIN},
            )
            assert conflict.status_code == 409, conflict.text
            body = conflict.json()
            assert body["code"] == "speech_profile_version_conflict"
            assert body["message"] == translate_server_message(
                "speech.profile_version_conflict", locale
            )


def test_character_speech_preview_in_progress_follows_server_locale() -> None:
    async def run() -> None:
        for locale in LOCALES:
            blocking = _BlockingTTS()
            app, _owner, character = _speech_app(tts=blocking)
            app.state.current_locale = lambda value=locale: value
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
                body = second.json()
                assert body["code"] == "preview_in_progress"
                assert body["message"] == translate_server_message(
                    "speech.preview_in_progress", locale
                )
                blocking.release.set()
                first = await asyncio.wait_for(first_task, timeout=2)
                assert first.status_code == 200, first.text

    asyncio.run(run())


def test_speech_preview_emotion_storage_error_follows_server_locale() -> None:
    for locale in LOCALES:
        app, _owner, character = _speech_app(tts=MockTTSProvider(), emotion=False)
        app.state.current_locale = lambda value=locale: value
        with TestClient(app, base_url=ORIGIN) as client:
            response = client.post(
                f"/api/v1/characters/{character.id}/speech/preview",
                json={"text": "안녕하세요."},
                headers={"Origin": ORIGIN},
            )
            assert response.status_code == 503, response.text
            body = response.json()
            assert body["code"] == "storage_unavailable"
            assert body["message"] == translate_server_message(
                "emotion.storage_unavailable", locale
            )


class _ValidationBody(BaseModel):
    value: int


def test_generic_and_emotion_api_errors_follow_server_locale() -> None:
    async def authorize(_request: Request) -> UUID:
        return uuid4()

    app = create_app(authorize=authorize, origin=ORIGIN)

    @app.get("/api/v1/test/auth-required")
    async def _auth_required() -> None:
        raise HTTPException(401)

    @app.get("/api/v1/test/origin-denied")
    async def _origin_denied() -> None:
        raise HTTPException(403)

    @app.get("/api/v1/test/not-found")
    async def _not_found() -> None:
        raise HTTPException(404)

    @app.get("/api/v1/test/invalid-http")
    async def _invalid_http() -> None:
        raise HTTPException(422)

    @app.get("/api/v1/test/request-error")
    async def _request_error() -> None:
        raise HTTPException(500)

    @app.get("/api/v1/test/chat-missing")
    async def _chat_missing() -> None:
        raise ChatMissing

    @app.get("/api/v1/test/queue-full")
    async def _queue_full() -> None:
        raise ChatCapacity

    @app.get("/api/v1/test/chat-unavailable")
    async def _chat_unavailable() -> None:
        raise ChatUnavailable

    @app.get("/api/v1/test/emotion-unavailable")
    async def _emotion_unavailable() -> None:
        raise EmotionUnavailable

    @app.get("/api/v1/test/context-missing")
    async def _context_missing() -> None:
        raise ContextCaptureMissing

    @app.get("/api/v1/test/context-conflict")
    async def _context_conflict() -> None:
        raise ContextCaptureConflict

    @app.get("/api/v1/test/context-invalid")
    async def _context_invalid() -> None:
        raise ContextCaptureInvalid

    @app.get("/api/v1/test/context-unavailable")
    async def _context_unavailable() -> None:
        raise ContextCaptureUnavailable("database_unavailable")

    @app.post("/api/v1/test/validation")
    async def _validation(body: _ValidationBody) -> dict[str, int]:
        return {"value": body.value}

    cases: list[tuple[str, str, dict[str, Any] | None, int, str, str]] = [
        (
            "get",
            "/api/v1/test/auth-required",
            None,
            401,
            "auth_required",
            "api.auth_required",
        ),
        (
            "get",
            "/api/v1/test/origin-denied",
            None,
            403,
            "origin_denied",
            "api.origin_denied",
        ),
        (
            "get",
            "/api/v1/test/not-found",
            None,
            404,
            "not_found",
            "api.not_found",
        ),
        (
            "get",
            "/api/v1/test/invalid-http",
            None,
            422,
            "invalid_request",
            "api.invalid_request",
        ),
        (
            "get",
            "/api/v1/test/request-error",
            None,
            500,
            "request_error",
            "api.request_error",
        ),
        (
            "get",
            "/api/v1/test/chat-missing",
            None,
            404,
            "not_found",
            "api.not_found",
        ),
        (
            "get",
            "/api/v1/test/queue-full",
            None,
            429,
            "queue_full",
            "api.queue_full",
        ),
        (
            "get",
            "/api/v1/test/chat-unavailable",
            None,
            503,
            "storage_unavailable",
            "api.chat_storage_unavailable",
        ),
        (
            "get",
            "/api/v1/test/emotion-unavailable",
            None,
            503,
            "storage_unavailable",
            "emotion.storage_unavailable",
        ),
        (
            "get",
            "/api/v1/test/context-missing",
            None,
            404,
            "not_found",
            "api.not_found",
        ),
        (
            "get",
            "/api/v1/test/context-conflict",
            None,
            409,
            "context_capture_version_conflict",
            "api.context_capture_conflict",
        ),
        (
            "get",
            "/api/v1/test/context-invalid",
            None,
            422,
            "invalid_request",
            "api.invalid_request",
        ),
        (
            "get",
            "/api/v1/test/context-unavailable",
            None,
            503,
            "storage_unavailable",
            "api.context_capture_storage_unavailable",
        ),
        (
            "post",
            "/api/v1/test/validation",
            {"value": "not-an-int"},
            422,
            "invalid_request",
            "api.invalid_request",
        ),
    ]

    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            for method, path, payload, status, code, key in cases:
                response = client.request(method, path, json=payload)
                assert response.status_code == status, (locale, path, response.text)
                body = response.json()
                assert body["code"] == code, (locale, path, body)
                assert body["message"] == translate_server_message(key, locale), (
                    locale,
                    path,
                )
