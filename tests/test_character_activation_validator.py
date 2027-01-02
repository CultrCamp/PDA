"""Preflight validation contracts for atomic character activation (CSI-07)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from pda_api.character_activation import (
    MAX_RIG_BYTES,
    CharacterActivationValidator,
    CharacterValidationUnavailable,
)
from pda_persistence.characters import CharacterBundle, CharacterBundleInvalid

OWNER_ID = UUID("00000000-0000-0000-0000-000000000050")
PROVIDER_ID = UUID("11111111-1111-1111-1111-111111111111")


def _bundle(
    *,
    rig_path: str = "/models/synthetic/rig.json",
    provider_id: UUID | None = None,
    voice: str | None = None,
    style: str | None = None,
    voice_style_description: str | None = None,
) -> CharacterBundle:
    character_id = uuid4()
    return CharacterBundle(
        id=character_id,
        name="Synthetic",
        version=1,
        persona_id=uuid4(),
        live2d={
            "character_id": character_id,
            "model_id": "synthetic",
            "rig_path": rig_path,
        },
        personality={"character_id": character_id, "tone": "kind"},
        voice={
            "character_id": character_id,
            "provider_id": provider_id,
            "voice": voice,
            "style": style,
            "voice_style_description": voice_style_description,
        },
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
    def __init__(self, provider=None) -> None:
        self.provider = provider

    async def get_provider(self, owner_id: UUID, provider_id: UUID):
        assert owner_id == OWNER_ID
        if self.provider is None or self.provider.id != provider_id:
            from pda_persistence.providers import ProviderNotFound

            raise ProviderNotFound
        return self.provider


def _provider(
    *,
    enabled: bool = True,
    capabilities: tuple[str, ...] = ("tts",),
    model: str = "tts-model",
    voices: tuple[str, ...] = (),
):
    return SimpleNamespace(
        id=PROVIDER_ID,
        enabled=enabled,
        capabilities=list(capabilities),
        capability_models={"tts": model} if model else {},
        capability=SimpleNamespace(voices=list(voices)),
    )


class _Profiles:
    def __init__(self, profile) -> None:
        self.profile = profile

    async def get(self, owner_id: UUID, character_id: UUID):
        assert owner_id == OWNER_ID
        assert str(character_id) == self.profile.character_id
        return self.profile


def _profiles(character_id: UUID, fallbacks=()):
    return _Profiles(
        SimpleNamespace(character_id=str(character_id), fallback_bindings=fallbacks)
    )


def _validator(
    models_path: Path | None,
    *,
    target: CharacterBundle,
    provider=None,
    fallbacks=(),
) -> CharacterActivationValidator:
    return CharacterActivationValidator(
        models_path=models_path,
        characters=None,
        speech_profiles=_profiles(target.id, fallbacks),
        providers_store=_Providers(provider),
    )


def test_validator_accepts_a_valid_bundle(tmp_path: Path) -> None:
    target = _bundle(provider_id=PROVIDER_ID, voice="voice-a")
    validator = _validator(
        _models(tmp_path),
        target=target,
        provider=_provider(voices=("voice-a",)),
    )
    import asyncio

    asyncio.run(validator.validate(OWNER_ID, target))


def test_validator_accepts_voice_style_description_without_provider(
    tmp_path: Path,
) -> None:
    import asyncio

    target = _bundle(
        voice_style_description="A calm, low voice with a steady pace.",
    )
    validator = _validator(_models(tmp_path), target=target)
    asyncio.run(validator.validate(OWNER_ID, target))


def test_validator_fails_closed_without_models_path_or_stores(tmp_path: Path) -> None:
    import asyncio

    target = _bundle()
    with pytest.raises(CharacterValidationUnavailable):
        asyncio.run(_validator(None, target=target).validate(OWNER_ID, target))
    with pytest.raises(CharacterValidationUnavailable):
        asyncio.run(
            _validator(tmp_path / "missing", target=target).validate(OWNER_ID, target)
        )
    validator = CharacterActivationValidator(
        models_path=_models(tmp_path),
        characters=None,
        speech_profiles=None,
        providers_store=_Providers(),
    )
    with pytest.raises(CharacterValidationUnavailable):
        asyncio.run(validator.validate(OWNER_ID, target))


def test_validator_rejects_missing_rig_and_parts(tmp_path: Path) -> None:
    import asyncio

    root = _models(tmp_path)
    missing_part = _bundle(rig_path="/models/synthetic/missing.json")
    with pytest.raises(CharacterBundleInvalid) as exc:
        asyncio.run(
            _validator(root, target=missing_part).validate(OWNER_ID, missing_part)
        )
    assert exc.value.code == "live2d_asset_unavailable"

    (root / "synthetic" / "parts" / "body.png").unlink()
    target = _bundle()
    with pytest.raises(CharacterBundleInvalid) as exc:
        asyncio.run(_validator(root, target=target).validate(OWNER_ID, target))
    assert exc.value.code == "live2d_asset_unavailable"


def test_validator_rejects_malformed_and_oversized_rig(tmp_path: Path) -> None:
    import asyncio

    root = _models(tmp_path)
    rig = root / "synthetic" / "rig.json"
    rig.write_text("{not json", encoding="utf-8")
    target = _bundle()
    with pytest.raises(CharacterBundleInvalid) as exc:
        asyncio.run(_validator(root, target=target).validate(OWNER_ID, target))
    assert exc.value.code == "live2d_asset_unavailable"

    rig.write_bytes(b" " * (MAX_RIG_BYTES + 1))
    with pytest.raises(CharacterBundleInvalid) as exc:
        asyncio.run(_validator(root, target=target).validate(OWNER_ID, target))
    assert exc.value.code == "live2d_asset_unavailable"


def test_validator_rejects_escaping_part_paths_and_symlinks(tmp_path: Path) -> None:
    import asyncio

    root = _models(tmp_path)
    rig = root / "synthetic" / "rig.json"
    rig.write_text(
        json.dumps(
            {
                "schema": 2,
                "modelName": "synthetic",
                "parts": [{"id": "body", "src": "../outside.png"}],
            }
        ),
        encoding="utf-8",
    )
    (root / "outside.png").write_bytes(b"x")
    target = _bundle()
    with pytest.raises(CharacterBundleInvalid) as exc:
        asyncio.run(_validator(root, target=target).validate(OWNER_ID, target))
    assert exc.value.code == "live2d_asset_unavailable"

    rig.write_text(
        json.dumps(
            {
                "schema": 2,
                "modelName": "synthetic",
                "parts": [{"id": "body", "src": "parts/link.png"}],
            }
        ),
        encoding="utf-8",
    )
    link = root / "synthetic" / "parts" / "link.png"
    try:
        link.symlink_to(root / "synthetic" / "parts" / "body.png")
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(CharacterBundleInvalid) as exc:
        asyncio.run(_validator(root, target=target).validate(OWNER_ID, target))
    assert exc.value.code == "live2d_asset_unavailable"


def test_validator_rejects_unusable_voice_source(tmp_path: Path) -> None:
    import asyncio

    root = _models(tmp_path)
    target = _bundle(provider_id=PROVIDER_ID, voice="missing-voice")
    for provider in (
        None,
        _provider(enabled=False),
        _provider(capabilities=("stt",)),
        _provider(model=""),
        _provider(voices=("other-voice",)),
    ):
        with pytest.raises(CharacterBundleInvalid) as exc:
            asyncio.run(
                _validator(root, target=target, provider=provider).validate(
                    OWNER_ID, target
                )
            )
        assert exc.value.code == "voice_source_unavailable"


def test_validator_rejects_invalid_speech_profile_fallbacks(tmp_path: Path) -> None:
    import asyncio

    root = _models(tmp_path)
    target = _bundle()
    bad_binding = SimpleNamespace(
        provider_id=PROVIDER_ID, model_id="tts-model", voice="missing-voice"
    )
    with pytest.raises(CharacterBundleInvalid) as exc:
        asyncio.run(
            _validator(
                root,
                target=target,
                provider=_provider(voices=("voice-a",)),
                fallbacks=(bad_binding,),
            ).validate(OWNER_ID, target)
        )
    assert exc.value.code == "speech_profile_invalid"

    class WrongOwner:
        async def get(self, owner_id: UUID, character_id: UUID):
            del owner_id, character_id
            return SimpleNamespace(character_id=str(uuid4()), fallback_bindings=())

    wrong_owner = WrongOwner()
    validator = CharacterActivationValidator(
        models_path=root,
        characters=None,
        speech_profiles=wrong_owner,
        providers_store=_Providers(),
    )
    with pytest.raises(CharacterBundleInvalid) as exc:
        asyncio.run(validator.validate(OWNER_ID, target))
    assert exc.value.code == "speech_profile_invalid"


def test_validator_rejects_unsupported_personality_bounds(tmp_path: Path) -> None:
    import asyncio

    root = _models(tmp_path)
    target = _bundle()
    broken = target.model_copy(
        update={
            "personality": target.personality.model_copy(update={"core_version": 2})
        }
    )
    with pytest.raises(CharacterBundleInvalid) as exc:
        asyncio.run(_validator(root, target=broken).validate(OWNER_ID, broken))
    assert exc.value.code == "character_bundle_invalid"
