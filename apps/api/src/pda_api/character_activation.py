"""Preflight validation and service for atomic global character activation (CSI-07)."""

from __future__ import annotations

import json
import logging
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from fastapi import FastAPI

from pda_persistence.characters import (
    ActiveCharacterState,
    CharacterActivate,
    CharacterBundle,
    CharacterBundleInvalid,
    CharacterConflict,
    activation_request_hash,
)
from pda_persistence.chat import ChatMissing, ChatUnavailable
from pda_persistence.providers import ProviderNotFound, ProviderUnavailable

logger = logging.getLogger(__name__)

MAX_RIG_BYTES = 2 * 1024 * 1024
MAX_PART_BYTES = 16 * 1024 * 1024
MAX_RIG_PARTS = 512
MAX_RIG_PARTS_BYTES = 64 * 1024 * 1024


class CharacterValidationUnavailable(Exception):
    """Required preflight validation dependencies are unavailable (fail closed)."""

    def __init__(
        self,
        code: str = "character_validation_unavailable",
        message: str = "캐릭터 묶음을 미리 검증할 수 없습니다.",
    ) -> None:
        self.code = code
        self.message = message
        super().__init__(code)


def _invalid(code: str, message: str) -> CharacterBundleInvalid:
    return CharacterBundleInvalid(code, message)


class CharacterActivationValidator:
    """Validate a target Live2D rig, personality bounds, voice and speech profile."""

    def __init__(
        self,
        models_path: Path | FastAPI | None = None,
        characters: Any = None,
        speech_profiles: Any = None,
        providers_store: Any = None,
        *,
        app: FastAPI | None = None,
    ) -> None:
        if isinstance(models_path, FastAPI):
            app = models_path
            models_path = getattr(app.state, "models_path", None)
        self._app = app
        self._models_path = Path(models_path) if models_path is not None else None
        self._characters = characters
        self._speech_profiles = speech_profiles
        self._providers_store = providers_store

    def _resolve_stores(self) -> None:
        if self._app is None:
            return
        if self._models_path is None:
            value = getattr(self._app.state, "models_path", None)
            if value is not None:
                self._models_path = Path(value)
        if self._characters is None:
            self._characters = getattr(self._app.state, "characters", None)
        if self._speech_profiles is None:
            self._speech_profiles = getattr(self._app.state, "speech_profiles", None)
        if self._providers_store is None:
            self._providers_store = getattr(self._app.state, "providers_store", None)

    async def validate(self, owner_id: UUID, target: CharacterBundle) -> None:
        self._resolve_stores()
        if (
            self._models_path is None
            or not self._models_path.exists()
            or not self._models_path.is_dir()
            or self._models_path.is_symlink()
        ):
            raise CharacterValidationUnavailable()
        if self._speech_profiles is None or self._providers_store is None:
            raise CharacterValidationUnavailable()
        self._validate_personality(target)
        self._validate_live2d(target)
        await self._validate_voice(owner_id, target)
        await self._validate_speech_profile(owner_id, target)

    def _validate_personality(self, target: CharacterBundle) -> None:
        if target.personality.core_version != 1:
            raise _invalid(
                "character_bundle_invalid",
                "캐릭터 성격 코어 버전을 지원할 수 없습니다.",
            )
        tone = target.personality.tone.strip()
        if not 1 <= len(tone) <= 500:
            raise _invalid(
                "character_bundle_invalid", "성격 말투 범위가 올바르지 않습니다."
            )
        if len(target.personality.system_prompt) > 16000:
            raise _invalid(
                "character_bundle_invalid", "System prompt 길이가 제한을 초과했습니다."
            )
        if not 1 <= len(target.name.strip()) <= 128:
            raise _invalid(
                "character_bundle_invalid", "캐릭터 이름 범위가 올바르지 않습니다."
            )

    def _safe_child(self, root: Path, relative: PurePosixPath) -> Path:
        text = relative.as_posix()
        if (
            relative.is_absolute()
            or "\\" in text
            or not relative.parts
            or any(part in ("", ".", "..") for part in relative.parts)
        ):
            raise _invalid(
                "live2d_asset_unavailable", "Live2D 경로가 올바르지 않습니다."
            )
        resolved_root = root.resolve()
        candidate = root.joinpath(*relative.parts)
        try:
            candidate.resolve(strict=False).relative_to(resolved_root)
        except ValueError:
            raise _invalid(
                "live2d_asset_unavailable",
                "Live2D 경로가 모델 디렉터리를 벗어났습니다.",
            ) from None
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise _invalid(
                    "live2d_asset_unavailable",
                    "Live2D 심볼릭 링크는 사용할 수 없습니다.",
                )
        return candidate

    def _validate_live2d(self, target: CharacterBundle) -> None:
        assert self._models_path is not None
        rig_path = target.live2d.rig_path
        if not rig_path.startswith("/models/"):
            raise _invalid(
                "live2d_asset_unavailable", "Live2D 경로가 올바르지 않습니다."
            )
        relative = PurePosixPath(rig_path[len("/models/") :])
        if len(relative.parts) != 2:
            raise _invalid(
                "live2d_asset_unavailable", "Live2D 경로가 올바르지 않습니다."
            )
        rig_file = self._safe_child(self._models_path, relative)
        pack_dir = rig_file.parent
        try:
            stat = rig_file.stat()
        except OSError:
            raise _invalid(
                "live2d_asset_unavailable", "Live2D rig 파일을 찾을 수 없습니다."
            ) from None
        if not rig_file.is_file() or stat.st_size <= 0 or stat.st_size > MAX_RIG_BYTES:
            raise _invalid(
                "live2d_asset_unavailable", "Live2D rig 파일 크기가 올바르지 않습니다."
            )
        try:
            rig = json.loads(rig_file.read_text(encoding="utf-8"))
        except OSError, UnicodeError, json.JSONDecodeError:
            raise _invalid(
                "live2d_asset_unavailable", "Live2D rig 파일을 읽을 수 없습니다."
            ) from None
        if not isinstance(rig, dict):
            raise _invalid(
                "live2d_asset_unavailable", "Live2D rig 형식이 올바르지 않습니다."
            )
        schema = rig.get("schema")
        model_name = rig.get("modelName")
        parts = rig.get("parts")
        if (
            not isinstance(schema, int)
            or isinstance(schema, bool)
            or schema not in (1, 2)
            or not isinstance(model_name, str)
            or not model_name.strip()
            or not isinstance(parts, list)
            or not parts
            or len(parts) > MAX_RIG_PARTS
        ):
            raise _invalid(
                "live2d_asset_unavailable", "Live2D rig 형식이 올바르지 않습니다."
            )
        seen_ids: set[str] = set()
        total_bytes = 0
        for part in parts:
            if not isinstance(part, dict):
                raise _invalid(
                    "live2d_asset_unavailable", "Live2D part 형식이 올바르지 않습니다."
                )
            part_id = part.get("id")
            src = part.get("src")
            if (
                not isinstance(part_id, str)
                or not part_id.strip()
                or part_id in seen_ids
                or not isinstance(src, str)
                or not src.strip()
            ):
                raise _invalid(
                    "live2d_asset_unavailable", "Live2D part 형식이 올바르지 않습니다."
                )
            seen_ids.add(part_id)
            part_file = self._safe_child(pack_dir, PurePosixPath(src))
            try:
                part_stat = part_file.stat()
            except OSError:
                raise _invalid(
                    "live2d_asset_unavailable", "Live2D part 파일을 찾을 수 없습니다."
                ) from None
            if (
                not part_file.is_file()
                or part_stat.st_size <= 0
                or part_stat.st_size > MAX_PART_BYTES
            ):
                raise _invalid(
                    "live2d_asset_unavailable",
                    "Live2D part 파일 크기가 올바르지 않습니다.",
                )
            total_bytes += int(part_stat.st_size)
            if total_bytes > MAX_RIG_PARTS_BYTES:
                raise _invalid(
                    "live2d_asset_unavailable",
                    "Live2D 묶음 용량이 제한을 초과했습니다.",
                )

    async def _provider(self, owner_id: UUID, provider_id: UUID):
        assert self._providers_store is not None
        try:
            return await self._providers_store.get_provider(owner_id, provider_id)
        except ProviderNotFound:
            return None
        except ProviderUnavailable:
            raise CharacterValidationUnavailable() from None
        except Exception:  # noqa: BLE001 - store failures must fail closed.
            raise CharacterValidationUnavailable() from None

    async def _validate_voice(self, owner_id: UUID, target: CharacterBundle) -> None:
        provider_id = target.voice.provider_id
        if provider_id is None:
            if target.voice.voice is not None or target.voice.style is not None:
                raise _invalid(
                    "voice_source_unavailable", "음성 Provider가 설정되지 않았습니다."
                )
            return
        provider = await self._provider(owner_id, provider_id)
        if (
            provider is None
            or not provider.enabled
            or "tts" not in provider.capabilities
            or not provider.capability_models.get("tts")
        ):
            raise _invalid(
                "voice_source_unavailable",
                "활성화된 TTS Provider를 사용할 수 없습니다.",
            )
        voice = target.voice.voice
        if (
            voice is not None
            and provider.capability.voices
            and voice not in provider.capability.voices
        ):
            raise _invalid(
                "voice_source_unavailable",
                "선택한 음성을 Provider에서 사용할 수 없습니다.",
            )

    async def _validate_speech_profile(
        self, owner_id: UUID, target: CharacterBundle
    ) -> None:
        assert self._speech_profiles is not None
        try:
            profile = await self._speech_profiles.get(owner_id, target.id)
        except ChatMissing:
            raise _invalid(
                "speech_profile_invalid", "저장된 음성 프로파일을 찾을 수 없습니다."
            ) from None
        except ChatUnavailable:
            raise CharacterValidationUnavailable() from None
        except Exception:  # noqa: BLE001 - store failures must fail closed.
            raise CharacterValidationUnavailable() from None
        if profile.character_id != str(target.id):
            raise _invalid(
                "speech_profile_invalid",
                "음성 프로파일 소유 캐릭터가 일치하지 않습니다.",
            )
        for binding in profile.fallback_bindings:
            provider_id = binding.provider_id
            if provider_id is None or not binding.model_id:
                raise _invalid(
                    "speech_profile_invalid", "대체 음성 바인딩이 올바르지 않습니다."
                )
            provider = await self._provider(owner_id, provider_id)
            if (
                provider is None
                or not provider.enabled
                or "tts" not in provider.capabilities
                or provider.capability_models.get("tts") != binding.model_id
            ):
                raise _invalid(
                    "speech_profile_invalid", "대체 음성 Provider를 사용할 수 없습니다."
                )
            if (
                binding.voice is not None
                and provider.capability.voices
                and binding.voice not in provider.capability.voices
            ):
                raise _invalid(
                    "speech_profile_invalid",
                    "대체 음성 바인딩의 음성을 사용할 수 없습니다.",
                )


class CharacterActivationService:
    """Preflight, atomically activate, then stop previous-generation output."""

    def __init__(
        self,
        app: FastAPI | None = None,
        characters: Any = None,
        validator: Any = None,
        speech_output: Any = None,
        voice_sessions: Any = None,
    ) -> None:
        if app is not None and not hasattr(app, "state"):
            if validator is None and characters is None and hasattr(app, "validate"):
                validator = app
                app = None
            elif characters is None:
                characters = app
                app = None
            else:
                app = None
        if (
            characters is not None
            and validator is None
            and hasattr(characters, "validate")
        ):
            validator = characters
            characters = None
        self._app = app
        self._characters = characters
        self._validator = validator
        self._speech_output = speech_output
        self._voice_sessions = voice_sessions

    def _characters_store(self) -> Any:
        store = self._characters
        if store is None and self._app is not None:
            store = getattr(self._app.state, "characters", None)
        if store is None:
            raise ChatUnavailable
        return store

    def _validation(self) -> CharacterActivationValidator:
        if self._validator is not None:
            return self._validator
        if self._app is None:
            raise CharacterValidationUnavailable()
        configured = getattr(self._app.state, "character_activation_validator", None)
        if configured is not None and hasattr(configured, "validate"):
            return configured
        models_path = getattr(self._app.state, "models_path", None)
        speech_profiles = getattr(self._app.state, "speech_profiles", None)
        providers_store = getattr(self._app.state, "providers_store", None)
        if models_path is None or speech_profiles is None or providers_store is None:
            raise CharacterValidationUnavailable()
        return CharacterActivationValidator(
            models_path=models_path,
            characters=getattr(self._app.state, "characters", None),
            speech_profiles=speech_profiles,
            providers_store=providers_store,
        )

    async def activate(
        self,
        owner_id: UUID,
        character_id: UUID,
        body: CharacterActivate,
        *,
        idempotency_key: UUID,
        trace_id: UUID | None = None,
    ) -> ActiveCharacterState:
        characters = self._characters_store()
        request_hash = activation_request_hash(character_id, body)
        replay = await characters.replay_activation(
            owner_id, idempotency_key, request_hash
        )
        if replay is not None:
            return replay
        try:
            current = await characters.active_state(owner_id)
        except CharacterConflict as exc:
            if str(exc) != "character_mapping_required":
                raise
            # Legacy unmapped owners have no active_character row yet; the
            # first activation binds it from version/epoch 1.
            if body.expected_version != 1 or body.expected_epoch != 1:
                raise CharacterConflict("active_character_conflict") from None
            current_generation: UUID | None = None
        else:
            if (
                current.active.version != body.expected_version
                or current.active.epoch != body.expected_epoch
            ):
                raise CharacterConflict("active_character_conflict")
            current_generation = current.active.generation_id
        target = await characters.get(owner_id, character_id)
        if (
            body.expected_bundle_version is not None
            and target.version != body.expected_bundle_version
        ):
            raise CharacterConflict("character_version_conflict")
        await self._validation().validate(owner_id, target)
        state = await characters.activate(
            owner_id,
            character_id,
            body,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
            prevalidated_bundle_version=target.version,
        )
        if state.active.generation_id != current_generation:
            await self._stop_previous(owner_id)
        return state

    async def _stop_previous(self, owner_id: UUID) -> None:
        speech_output = self._speech_output
        if speech_output is None and self._app is not None:
            speech_output = getattr(self._app.state, "speech_output", None)
        if speech_output is not None and hasattr(speech_output, "stop_owner"):
            try:
                await speech_output.stop_owner(owner_id, "character_switched")
            except Exception:  # noqa: BLE001 - activation already committed.
                logger.warning(
                    "character_switch_speech_stop_failed owner_id=%s", owner_id
                )
        voice_sessions = self._voice_sessions
        if voice_sessions is None and self._app is not None:
            voice_sessions = getattr(self._app.state, "voice_sessions", None)
        if voice_sessions is not None and hasattr(voice_sessions, "stop_owner"):
            try:
                await voice_sessions.stop_owner(owner_id)
            except Exception:  # noqa: BLE001 - activation already committed.
                logger.warning(
                    "character_switch_voice_stop_failed owner_id=%s", owner_id
                )
        if self._app is not None:
            from pda_api.voice_providers import invalidate_speech_providers

            invalidate_speech_providers(self._app)
