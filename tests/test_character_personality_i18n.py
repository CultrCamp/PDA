"""Character, personality, card-fill, and activation localization (issue #235)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from pda_agent_runtime.provider_router import compute_key_scope_hash
from pda_api.character_activation import (
    CharacterActivationService,
    CharacterActivationValidator,
    CharacterValidationUnavailable,
)
from pda_api.character_card import CharacterCardService, CharacterCardServiceError
from pda_api.main import create_app
from pda_emotion import EmotionEngine, InMemoryEmotionStore
from pda_memory import (
    InMemoryPersonalityStore,
    NeutralCalibrationRequest,
    PersonalityEngine,
    PersonalityTraits,
)
from pda_persistence.characters import (
    ActiveCharacterMeta,
    ActiveCharacterState,
    CharacterBundle,
    CharacterBundleInvalid,
    CharacterConflict,
)
from pda_persistence.i18n import SERVER_MESSAGES, translate_server_message
from pda_persistence.providers import (
    InMemoryProviderStore,
    ProviderCreateRecord,
    ProviderNotFound,
    UsagePolicyConfig,
)
from pda_persistence.settings import ChatCipher

ORIGIN = "http://testserver"
LOCALES = ("ko", "ja", "zh-CN", "zh-TW", "en")
OWNER_ID = UUID("00000000-0000-0000-0000-000000000235")

CHARACTER_MESSAGES: dict[str, str] = {
    "character.conflict": "구성 연결·버전 또는 처리 중인 대화를 확인해 주세요.",
    "character.bundle_invalid": "캐릭터 묶음을 활성화할 수 없습니다.",
    "character_activation.validation_unavailable": "캐릭터 묶음을 미리 검증할 수 없습니다.",
    "character_activation.core_version_unsupported": (
        "캐릭터 성격 코어 버전을 지원할 수 없습니다."
    ),
    "character_activation.tone_invalid": "성격 말투 범위가 올바르지 않습니다.",
    "character_activation.system_prompt_too_long": "System prompt 길이가 제한을 초과했습니다.",
    "character_activation.name_invalid": "캐릭터 이름 범위가 올바르지 않습니다.",
    "character_activation.live2d_path_invalid": "Live2D 경로가 올바르지 않습니다.",
    "character_activation.live2d_path_escape": "Live2D 경로가 모델 디렉터리를 벗어났습니다.",
    "character_activation.live2d_symlink": "Live2D 심볼릭 링크는 사용할 수 없습니다.",
    "character_activation.live2d_rig_missing": "Live2D rig 파일을 찾을 수 없습니다.",
    "character_activation.live2d_rig_size_invalid": (
        "Live2D rig 파일 크기가 올바르지 않습니다."
    ),
    "character_activation.live2d_rig_unreadable": "Live2D rig 파일을 읽을 수 없습니다.",
    "character_activation.live2d_rig_invalid": "Live2D rig 형식이 올바르지 않습니다.",
    "character_activation.live2d_part_invalid": "Live2D part 형식이 올바르지 않습니다.",
    "character_activation.live2d_part_missing": "Live2D part 파일을 찾을 수 없습니다.",
    "character_activation.live2d_part_size_invalid": (
        "Live2D part 파일 크기가 올바르지 않습니다."
    ),
    "character_activation.live2d_bundle_too_large": (
        "Live2D 묶음 용량이 제한을 초과했습니다."
    ),
    "character_activation.voice_provider_unset": "음성 Provider가 설정되지 않았습니다.",
    "character_activation.tts_provider_unavailable": (
        "활성화된 TTS Provider를 사용할 수 없습니다."
    ),
    "character_activation.voice_unavailable": (
        "선택한 음성을 Provider에서 사용할 수 없습니다."
    ),
    "character_activation.speech_profile_missing": (
        "저장된 음성 프로파일을 찾을 수 없습니다."
    ),
    "character_activation.speech_profile_owner_mismatch": (
        "음성 프로파일 소유 캐릭터가 일치하지 않습니다."
    ),
    "character_activation.fallback_binding_invalid": "대체 음성 바인딩이 올바르지 않습니다.",
    "character_activation.fallback_provider_unavailable": (
        "대체 음성 Provider를 사용할 수 없습니다."
    ),
    "character_activation.fallback_voice_unavailable": (
        "대체 음성 바인딩의 음성을 사용할 수 없습니다."
    ),
}

PERSONALITY_MESSAGES: dict[str, str] = {
    "personality.calibration_in_progress": "보정이 진행 중입니다.",
    "personality.calibration_failed": "보정에 실패해 기존 설정을 유지했습니다.",
    "personality.conflict": "성격 버전 또는 처리 중인 대화를 확인해 주세요.",
    "personality.storage_unavailable": "성격 저장소를 사용할 수 없습니다.",
}

CARD_FILL_MESSAGES: dict[str, str] = {
    "card_fill.provider_unconfigured": (
        "채울 모델로 사용할 등록 LLM Provider가 없습니다."
    ),
    "card_fill.invalid_model_output": (
        "모델 응답을 성격 말투로 해석하지 못했습니다."
    ),
    "card_fill.provider_busy": (
        "다른 LLM 요청을 처리 중입니다. 잠시 후 다시 시도해 주세요."
    ),
    "card_fill.quota_exceeded": "LLM 사용 한도에 도달해 채우지 못했습니다.",
    "card_fill.provider_error": "중립 모델 호출에 실패해 채우지 못했습니다.",
}


def test_character_personality_card_fill_messages_translate_all_locales() -> None:
    for messages in (CHARACTER_MESSAGES, PERSONALITY_MESSAGES, CARD_FILL_MESSAGES):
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


def test_character_api_error_messages_follow_server_locale() -> None:
    async def authorize(_request: Request) -> UUID:
        return OWNER_ID

    app = create_app(authorize=authorize, origin=ORIGIN)

    @app.get("/api/v1/test/character-conflict")
    async def _conflict() -> None:
        raise CharacterConflict("character_version_conflict")

    @app.get("/api/v1/test/character-bundle-invalid")
    async def _bundle_invalid() -> None:
        raise CharacterBundleInvalid("live2d_asset_unavailable")

    @app.get("/api/v1/test/character-validation-unavailable")
    async def _validation_unavailable() -> None:
        raise CharacterValidationUnavailable()

    headers = {"Origin": ORIGIN}
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value

            conflict = client.get("/api/v1/test/character-conflict", headers=headers)
            assert conflict.status_code == 409
            assert conflict.json()["code"] == "character_version_conflict"
            assert conflict.json()["message"] == translate_server_message(
                "character.conflict", locale
            )

            invalid = client.get(
                "/api/v1/test/character-bundle-invalid", headers=headers
            )
            assert invalid.status_code == 400
            assert invalid.json()["code"] == "live2d_asset_unavailable"
            assert invalid.json()["message"] == translate_server_message(
                "character.bundle_invalid", locale
            )

            unavailable = client.get(
                "/api/v1/test/character-validation-unavailable", headers=headers
            )
            assert unavailable.status_code == 503
            assert unavailable.json()["code"] == "character_validation_unavailable"
            assert unavailable.json()["message"] == translate_server_message(
                "character_activation.validation_unavailable", locale
            )


def _personality_app(*, neutral_output: str | None = None):
    owner_id = uuid4()
    character_id = uuid4()
    persona_id = uuid4()

    async def authorize(_request: Request) -> UUID:
        return owner_id

    store = InMemoryPersonalityStore(
        persona_id=persona_id,
        base_tone="concise and kind",
        base_system_prompt="initial base",
    )
    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.personality = PersonalityEngine(store)
    app.state.emotion = EmotionEngine(InMemoryEmotionStore(persona_id=persona_id))

    async def neutral_caller(prompt: str) -> str:
        del prompt
        if neutral_output is None:
            return json.dumps(
                {
                    "tone": "warm and concise",
                    "system_prompt": "A calm archivist who collects stories.",
                }
            )
        return neutral_output

    app.state.neutral_caller = neutral_caller
    return app, owner_id, character_id, store


def test_personality_api_error_messages_follow_server_locale() -> None:
    headers = {"Origin": ORIGIN}
    traits = PersonalityTraits().model_dump()
    for locale in LOCALES:
        app, _owner_id, character_id, _store = _personality_app(
            neutral_output="not json"
        )
        app.state.current_locale = lambda value=locale: value
        with TestClient(app, base_url=ORIGIN) as client:
            stale = client.patch(
                f"/api/v1/characters/{character_id}/personality/traits",
                headers=headers,
                json={"expected_version": 2, "traits": traits},
            )
            assert stale.status_code == 409
            assert stale.json()["code"] == "personality_version_conflict"
            assert stale.json()["message"] == translate_server_message(
                "personality.conflict", locale
            )

            failed = client.post(
                f"/api/v1/characters/{character_id}/personality/calibrate",
                headers={**headers, "Idempotency-Key": str(uuid4())},
                json={
                    "expected_version": 1,
                    "tone": "warm",
                    "system_prompt": "base",
                },
            )
            assert failed.status_code == 409
            assert failed.json()["code"] == "invalid_calibration_output"
            assert failed.json()["message"] == translate_server_message(
                "personality.calibration_failed", locale
            )

            app.state.personality = None
            unavailable = client.get(
                f"/api/v1/characters/{character_id}/personality/traits"
            )
            assert unavailable.status_code == 503
            assert unavailable.json()["code"] == "personality_storage_unavailable"
            assert unavailable.json()["message"] == translate_server_message(
                "personality.storage_unavailable", locale
            )


def test_personality_calibration_in_progress_message_follows_server_locale() -> None:
    headers = {"Origin": ORIGIN}
    body = {"expected_version": 1, "tone": "warm", "system_prompt": "base"}
    for locale in LOCALES:
        app, owner_id, character_id, store = _personality_app()
        app.state.current_locale = lambda value=locale: value
        key = uuid4()
        request = NeutralCalibrationRequest.model_validate(body)
        request_hash = hashlib.sha256(request.model_dump_json().encode()).digest()
        asyncio.run(
            store.begin_calibration(
                owner_id,
                character_id,
                key,
                request_hash,
                request,
                now=datetime.now(UTC),
            )
        )
        with TestClient(app, base_url=ORIGIN) as client:
            running = client.post(
                f"/api/v1/characters/{character_id}/personality/calibrate",
                headers={**headers, "Idempotency-Key": str(key)},
                json=body,
            )
            assert running.status_code == 409
            assert running.json()["code"] == "calibration_in_progress"
            assert running.json()["message"] == translate_server_message(
                "personality.calibration_in_progress", locale
            )


def _cipher() -> ChatCipher:
    return ChatCipher({1: secrets.token_bytes(32)}, active_version=1)


async def _create_provider(store: InMemoryProviderStore, owner_id: UUID) -> UUID:
    endpoint = "https://llm.example.test/v1"
    secret = "sk-neutral-secret"
    created = await store.create_provider(
        owner_id,
        ProviderCreateRecord(
            provider_key="neutral-llm",
            adapter_type="openai_compatible",
            endpoint=endpoint,
            capabilities=["llm"],
            capability_models={"llm": "neutral-model"},
            api_key=secret,
            key_scope_hash=compute_key_scope_hash(endpoint, secret),
            timeout_seconds=10.0,
            is_default=True,
            enabled=True,
            allow_fallback=False,
            fallback_order=0,
            usage_policy=UsagePolicyConfig(),
        ),
    )
    return created.id


def _sse(content: str) -> httpx2.Response:
    payload = json.dumps(
        {"choices": [{"delta": {"content": content}}]}, ensure_ascii=False
    )
    return httpx2.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content=f"data: {payload}\n\ndata: [DONE]\n\n",
    )


def _card_app(
    tmp_path: Path,
    owner_id: UUID,
    store: InMemoryProviderStore,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
):
    async def authorize(request: Request) -> UUID:
        if request.headers.get("x-test-auth") != "owner":
            from starlette.exceptions import HTTPException

            raise HTTPException(401)
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    slot_root = tmp_path / "slots"
    slot_root.mkdir(parents=True)
    app.state.character_card_service = CharacterCardService(
        store, slot_root=slot_root, transport=transport
    )
    return app


def test_character_card_service_localizes_errors(tmp_path: Path) -> None:
    slot_root = tmp_path / "slots"
    slot_root.mkdir()

    async def run() -> None:
        owner_id = uuid4()
        for locale in LOCALES:
            service = CharacterCardService(
                InMemoryProviderStore(_cipher()), slot_root=slot_root
            )
            with pytest.raises(CharacterCardServiceError) as exc:
                await service.fill(owner_id, "기록관", locale=locale)
            assert exc.value.code == "provider_unconfigured"
            assert exc.value.message == translate_server_message(
                "card_fill.provider_unconfigured", locale
            )

        service = CharacterCardService(
            InMemoryProviderStore(_cipher()), slot_root=slot_root
        )
        with pytest.raises(CharacterCardServiceError) as exc:
            await service.fill(owner_id, "기록관")
        assert exc.value.message == "채울 모델로 사용할 등록 LLM Provider가 없습니다."

    asyncio.run(run())


def test_character_card_fill_api_error_messages_follow_server_locale(
    tmp_path: Path,
) -> None:
    async def run() -> None:
        headers = {"x-test-auth": "owner", "origin": ORIGIN}
        for locale in LOCALES:
            owner_id = uuid4()
            store = InMemoryProviderStore(_cipher())
            app = _card_app(tmp_path / f"missing-{locale}", owner_id, store)
            app.state.current_locale = lambda value=locale: value
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
            ) as client:
                missing = await client.post(
                    "/api/v1/characters/card-fill",
                    headers=headers,
                    json={"character_card": "기록관"},
                )
                assert missing.status_code == 409
                assert missing.json()["code"] == "provider_unconfigured"
                assert missing.json()["message"] == translate_server_message(
                    "card_fill.provider_unconfigured", locale
                )

            owner_id = uuid4()
            store = InMemoryProviderStore(_cipher())
            await _create_provider(store, owner_id)

            def invalid_upstream(_request: httpx2.Request) -> httpx2.Response:
                return _sse("not-json")

            app = _card_app(
                tmp_path / f"invalid-{locale}",
                owner_id,
                store,
                transport=httpx2.MockTransport(invalid_upstream),
            )
            app.state.current_locale = lambda value=locale: value
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=ORIGIN
            ) as client:
                invalid = await client.post(
                    "/api/v1/characters/card-fill",
                    headers=headers,
                    json={"character_card": "기록관"},
                )
                assert invalid.status_code == 502
                assert invalid.json()["code"] == "invalid_model_output"
                assert invalid.json()["message"] == translate_server_message(
                    "card_fill.invalid_model_output", locale
                )

    asyncio.run(run())


def _bundle() -> CharacterBundle:
    character_id = uuid4()
    return CharacterBundle(
        id=character_id,
        name="Synthetic",
        version=1,
        persona_id=uuid4(),
        live2d={
            "character_id": character_id,
            "model_id": "synthetic",
            "rig_path": "/models/synthetic/rig.json",
        },
        personality={"character_id": character_id, "tone": "kind"},
        voice={"character_id": character_id, "provider_id": None, "voice": None},
    )


def _models(tmp_path: Path) -> Path:
    root = tmp_path / "models"
    pack = root / "synthetic"
    parts = pack / "parts"
    parts.mkdir(parents=True)
    (parts / "body.png").write_bytes(b"\x89PNG\r\n\x1a\nsynthetic")
    (pack / "rig.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "modelName": "synthetic",
                "parts": [{"id": "body", "src": "parts/body.png"}],
            }
        ),
        encoding="utf-8",
    )
    return root


class _Providers:
    async def get_provider(self, owner_id: UUID, provider_id: UUID):
        del owner_id, provider_id
        raise ProviderNotFound


class _Profiles:
    def __init__(self, character_id: UUID) -> None:
        self._character_id = character_id

    async def get(self, owner_id: UUID, character_id: UUID):
        del owner_id, character_id
        return SimpleNamespace(
            character_id=str(self._character_id), fallback_bindings=()
        )


def test_character_activation_validator_messages_follow_locale(
    tmp_path: Path,
) -> None:
    models = _models(tmp_path)
    target = _bundle()
    broken = target.model_copy(
        update={
            "personality": target.personality.model_copy(update={"core_version": 2})
        }
    )
    validator = CharacterActivationValidator(
        models_path=models,
        characters=None,
        speech_profiles=_Profiles(broken.id),
        providers_store=_Providers(),
    )

    async def run() -> None:
        with pytest.raises(CharacterBundleInvalid) as exc:
            await validator.validate(OWNER_ID, broken)
        assert exc.value.message == "캐릭터 성격 코어 버전을 지원할 수 없습니다."
        for locale in LOCALES:
            with pytest.raises(CharacterBundleInvalid) as exc:
                await validator.validate(OWNER_ID, broken, locale=locale)
            assert exc.value.message == translate_server_message(
                "character_activation.core_version_unsupported", locale
            )

        missing = CharacterActivationValidator(
            models_path=None,
            characters=None,
            speech_profiles=_Profiles(broken.id),
            providers_store=_Providers(),
        )
        for locale in LOCALES:
            with pytest.raises(CharacterValidationUnavailable) as exc:
                await missing.validate(OWNER_ID, target, locale=locale)
            assert exc.value.message == translate_server_message(
                "character_activation.validation_unavailable", locale
            )

    asyncio.run(run())


class _ActivationStore:
    def __init__(self, target: CharacterBundle) -> None:
        self.target = target
        self.state = ActiveCharacterState(
            character=target,
            active=ActiveCharacterMeta(
                character_id=target.id,
                bundle_version=target.version,
                generation_id=uuid4(),
                epoch=1,
                version=1,
                updated_at=datetime.now(UTC),
            ),
        )

    async def active_state(self, owner_id: UUID) -> ActiveCharacterState:
        del owner_id
        return self.state

    async def get(self, owner_id: UUID, character_id: UUID) -> CharacterBundle:
        del owner_id
        assert character_id == self.target.id
        return self.target

    async def replay_activation(
        self, owner_id: UUID, idempotency_key: UUID, request_hash: bytes
    ) -> None:
        del owner_id, idempotency_key, request_hash

    async def activate(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("activate should not be called")


class _Stopper:
    async def stop_owner(self, owner_id: UUID, reason: str = "") -> None:
        del owner_id, reason


def test_character_activation_api_error_messages_follow_server_locale(
    tmp_path: Path,
) -> None:
    target = _bundle()
    broken = target.model_copy(
        update={
            "personality": target.personality.model_copy(update={"core_version": 2})
        }
    )
    models = _models(tmp_path)
    store = _ActivationStore(broken)
    validator = CharacterActivationValidator(
        models_path=models,
        characters=None,
        speech_profiles=_Profiles(broken.id),
        providers_store=_Providers(),
    )

    async def authorize(_request: Request) -> UUID:
        return OWNER_ID

    app = create_app(authorize=authorize, origin=ORIGIN)
    app.state.characters = store
    app.state.character_activation_service = CharacterActivationService(
        app=app,
        characters=store,
        validator=validator,
        speech_output=_Stopper(),
        voice_sessions=_Stopper(),
    )
    headers = {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())}
    with TestClient(app, base_url=ORIGIN) as client:
        for locale in LOCALES:
            app.state.current_locale = lambda value=locale: value
            response = client.post(
                f"/api/v1/characters/{broken.id}/activate",
                headers=headers,
                json={"expected_version": 1, "expected_epoch": 1},
            )
            assert response.status_code == 400
            assert response.json()["code"] == "character_bundle_invalid"
            assert response.json()["message"] == translate_server_message(
                "character_activation.core_version_unsupported", locale
            )
