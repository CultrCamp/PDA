from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pda_api.main import create_app
from pda_persistence.characters import CharacterBundle, CharacterCreate, VoiceUpdate


def test_character_api_fails_closed_and_uses_typed_responses():
    owner_id = uuid4()

    async def authorize(request):
        return owner_id

    app = create_app(authorize=authorize, origin="http://testserver")
    with TestClient(app) as client:
        assert client.get("/api/v1/characters").status_code == 503
        assert (
            client.post(
                "/api/v1/characters", json={"name": "x", "model_id": "iruka"}
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/characters",
                headers={"Origin": "http://testserver"},
                json={"name": "x", "model_id": "iruka", "api_key": "secret"},
            ).status_code
            == 422
        )
    with TestClient(create_app()) as anonymous:
        assert anonymous.get("/api/v1/characters").status_code == 401


def test_bundle_rejects_components_owned_by_another_character():
    character_id = uuid4()
    data = {
        "id": str(character_id),
        "name": "Synthetic",
        "version": 1,
        "persona_id": str(uuid4()),
        "live2d": {
            "character_id": str(character_id),
            "model_id": "iruka",
            "rig_path": "/models/iruka/rig.json",
        },
        "personality": {
            "character_id": str(character_id),
            "core_version": 1,
            "tone": "kind",
        },
        "voice": {"character_id": str(uuid4()), "provider_id": None, "voice": None},
    }
    with pytest.raises(ValidationError, match="component owner"):
        CharacterBundle.model_validate(data)


def test_registration_never_accepts_provider_secrets():
    with pytest.raises(ValidationError):
        CharacterCreate.model_validate(
            {"name": "Synthetic", "model_id": "iruka", "api_key": "secret"}
        )


def test_character_registration_accepts_a_bounded_personality_base():
    prompt = "도서관에서 태어난 기록관.\n차분하고 호기심이 많다."
    character = CharacterCreate(name="기록관", model_id="iruka", system_prompt=prompt)
    assert character.system_prompt == prompt
    assert CharacterCreate(name="기존", model_id="iruka").system_prompt == ""
    with pytest.raises(ValidationError):
        CharacterCreate(name="초과", model_id="iruka", system_prompt="x" * 16001)


def test_character_voice_options_are_character_owned_and_bounded():
    character = CharacterCreate(
        name="음성 캐릭터",
        model_id="iruka",
        voice="nova",
        style="warm and calm",
    )
    assert character.voice == "nova"
    assert character.style == "warm and calm"
    assert CharacterCreate(name="기본", model_id="iruka").style is None
    update = VoiceUpdate(expected_version=1, voice="a" * 200, style="b" * 200)
    assert update.voice == "a" * 200 and update.style == "b" * 200
    for bad in ("", "x" * 201):
        with pytest.raises(ValidationError):
            CharacterCreate(name="초과", model_id="iruka", style=bad)
        with pytest.raises(ValidationError):
            VoiceUpdate(expected_version=1, style=bad)
