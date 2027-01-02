from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from pda_api.main import create_app
from pda_persistence.characters import (
    CharacterBundle,
    CharacterCreate,
    ModelUpdate,
    PersonalityUpdate,
    VoiceConfiguration,
    VoiceUpdate,
    bundle_from_row,
)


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
        assert (
            client.post(
                f"/api/v1/characters/{uuid4()}/activate",
                headers={
                    "Origin": "http://testserver",
                    "Idempotency-Key": str(uuid4()),
                },
                json={"expected_version": 1, "expected_epoch": 1},
            ).status_code
            == 503
        )
    with TestClient(create_app()) as anonymous:
        assert anonymous.get("/api/v1/characters").status_code == 401
        assert (
            anonymous.post(
                f"/api/v1/characters/{uuid4()}/activate",
                headers={"Idempotency-Key": str(uuid4())},
                json={"expected_version": 1, "expected_epoch": 1},
            ).status_code
            == 401
        )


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


def test_character_voice_style_description_is_optional_and_bounded():
    description = "  A calm, mature voice with a warm timbre and steady pace.  "
    character = CharacterCreate(
        name="음성 캐릭터",
        model_id="iruka",
        voice_style_description=description,
    )
    assert character.voice_style_description == description.strip()
    assert (
        CharacterCreate(name="기본", model_id="iruka").voice_style_description is None
    )

    omitted = PersonalityUpdate(expected_version=1, tone="kind", system_prompt="")
    assert omitted.voice_style_description is None
    assert "voice_style_description" not in omitted.model_fields_set
    updated = PersonalityUpdate(
        expected_version=1,
        tone="kind",
        system_prompt="",
        voice_style_description=description,
    )
    assert updated.voice_style_description == description.strip()
    assert "voice_style_description" in updated.model_fields_set
    cleared = PersonalityUpdate(
        expected_version=1,
        tone="kind",
        system_prompt="",
        voice_style_description=None,
    )
    assert "voice_style_description" in cleared.model_fields_set
    assert cleared.voice_style_description is None

    voice = VoiceUpdate(
        expected_version=1, voice_style_description="A soft, clear voice."
    )
    assert voice.voice_style_description == "A soft, clear voice."
    assert VoiceUpdate(expected_version=1).voice_style_description is None

    for bad in ("", "   ", "x" * 2001):
        with pytest.raises(ValidationError):
            CharacterCreate(name="초과", model_id="iruka", voice_style_description=bad)
        with pytest.raises(ValidationError):
            PersonalityUpdate(
                expected_version=1,
                tone="kind",
                system_prompt="",
                voice_style_description=bad,
            )
        with pytest.raises(ValidationError):
            VoiceUpdate(expected_version=1, voice_style_description=bad)
        with pytest.raises(ValidationError):
            VoiceConfiguration(character_id=uuid4(), voice_style_description=bad)


def test_bundle_from_row_reads_optional_voice_style_description():
    character_id = uuid4()
    row = {
        "id": character_id,
        "name": "Synthetic",
        "version": 1,
        "persona_id": uuid4(),
        "model_id": "iruka",
        "rig_path": "/models/iruka/rig.json",
        "provider_id": None,
        "voice": None,
        "voice_style": None,
        "core_version": 1,
        "tone": "kind",
    }
    assert bundle_from_row(row).voice.voice_style_description is None
    assert (
        bundle_from_row(
            {**row, "voice_style_description": "A calm, low voice."}
        ).voice.voice_style_description
        == "A calm, low voice."
    )


@pytest.mark.parametrize(
    "model_id", ["hanaka-haru", "iruka", "baek-sundeok", "custom-pack-01"]
)
def test_character_model_id_accepts_bundled_and_custom_packs(model_id):
    character = CharacterCreate(name="캐릭터", model_id=model_id)
    assert character.model_id == model_id
    assert character.rig_path is None


def test_character_optional_rig_path_is_validated():
    character = CharacterCreate(
        name="커스텀",
        model_id="custom-pack-01",
        rig_path="/models/custom-pack-01/rig.json",
    )
    assert character.rig_path == "/models/custom-pack-01/rig.json"
    for bad in (
        "/models/custom-pack-01/rig.txt",
        "/models/../escape/rig.json",
        "/other/custom-pack-01/rig.json",
        "/models/custom-pack-01/sub/rig.json",
    ):
        with pytest.raises(ValidationError):
            CharacterCreate(name="커스텀", model_id="custom-pack-01", rig_path=bad)


@pytest.mark.parametrize("bad", ["../escape", "UPPER", "with space", "-lead", ""])
def test_character_model_id_rejects_unsafe_values(bad):
    with pytest.raises(ValidationError):
        CharacterCreate(name="불량", model_id=bad)
    with pytest.raises(ValidationError):
        ModelUpdate(
            expected_version=1,
            model_id=bad,
            rig_path="/models/iruka/rig.json",
        )


def test_model_update_accepts_custom_pack_and_validates_rig_path():
    update = ModelUpdate(
        expected_version=1,
        model_id="custom-pack-01",
        rig_path="/models/custom-pack-01/rig.json",
    )
    assert update.model_id == "custom-pack-01"
    with pytest.raises(ValidationError):
        ModelUpdate(
            expected_version=1,
            model_id="custom-pack-01",
            rig_path="/models/../escape/rig.json",
        )
