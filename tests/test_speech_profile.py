"""Contract tests for character speech profiles and registry helpers (CSI-03)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from pda_emotion.canonical import CANONICAL_EMOTION_LABELS
from pda_speech import (
    MAX_FALLBACK_BINDINGS,
    REQUIRED_FEATURES,
    BaselineProsody,
    CharacterSpeechProfile,
    EmotionOverride,
    ExpressionPolicy,
    ExpressionProfile,
    SpeechBinding,
    SpeechBindingUpdate,
    VocalHabits,
    default_profile,
    profile_from_update,
    profile_payload,
    speech_config_reference,
)
from pda_speech.profile import VOCALIZATION_EVENTS, SpeechProfileUpdate
from pda_speech.registry import (
    EMOTION_POLARITY,
    IR_SCHEMA_VERSION,
    MAPPING_VERSION,
    PROFILE_SCHEMA_VERSION,
)

NOW = datetime(2026, 12, 25, tzinfo=UTC)
CHARACTER_ID = UUID("00000000-0000-0000-0000-000000000046")


def test_vocalization_events_exclude_legacy_sighing_name() -> None:
    assert VOCALIZATION_EVENTS == (
        "laughter",
        "giggle",
        "sigh",
        "hesitation",
        "dramatic_pause",
    )
    assert "sighing" not in VOCALIZATION_EVENTS


def test_default_profile_initial_values_are_warm_and_restrained() -> None:
    profile = default_profile(CHARACTER_ID, updated_at=NOW)

    assert profile.schema_version == "1.0"
    assert profile.character_id == str(CHARACTER_ID)
    assert profile.speech_config_id == "pda.default.speech"
    assert profile.voice_profile_id == "pda.default.voice"
    assert profile.version == 1
    assert profile.updated_at == NOW
    assert profile.expression == ExpressionProfile(
        expressiveness=0.65,
        warmth=0.85,
        playfulness=0.40,
        assertiveness=0.35,
        formality=0.70,
        emotional_restraint=0.45,
    )
    assert profile.baseline == BaselineProsody(
        language="ko-KR",
        speaking_rate=0.95,
        pitch_offset_semitones=0.0,
        pitch_variation=0.35,
        volume_gain_db=0.0,
        breathiness=0.20,
    )
    assert profile.habits == VocalHabits(
        nonverbal_hesitation=0.15,
        laughter=0.25,
        sigh=0.10,
        dramatic_pauses=0.20,
    )
    assert profile.expression_policy == ExpressionPolicy(
        max_intensity=0.85,
        transition_smoothing=0.65,
        preserve_voice_identity=True,
    )
    assert profile.disabled_vocalizations == ()
    assert set(profile.emotion_overrides) == {"joy", "anger", "affection"}
    assert profile.emotion_overrides["joy"] == EmotionOverride(
        intensity_multiplier=0.85,
        speaking_rate_multiplier=1.08,
    )
    assert profile.emotion_overrides["anger"].intensity_multiplier == 0.55
    assert profile.emotion_overrides["affection"] == EmotionOverride(
        intensity_multiplier=1.10,
        speaking_rate_multiplier=0.92,
    )


def test_default_profile_is_deterministic() -> None:
    first = default_profile(CHARACTER_ID, updated_at=NOW)
    second = default_profile(CHARACTER_ID, updated_at=NOW)
    assert first == second
    assert default_profile().character_id == "pda.default"


@pytest.mark.parametrize(
    "field",
    [
        "expressiveness",
        "warmth",
        "playfulness",
        "assertiveness",
        "formality",
        "emotional_restraint",
    ],
)
def test_expression_profile_rejects_out_of_range_values(field: str) -> None:
    with pytest.raises(ValidationError):
        ExpressionProfile(**{field: 1.2})
    with pytest.raises(ValidationError):
        ExpressionProfile(**{field: -0.1})


def test_baseline_prosody_validates_language_and_ranges() -> None:
    assert BaselineProsody(language="ko").language == "ko"
    assert BaselineProsody(language="en-US").language == "en-US"
    for bad_language in ("", "k", "ko_KR", "ko-KR!", "toolonglanguage"):
        with pytest.raises(ValidationError):
            BaselineProsody(language=bad_language)
    with pytest.raises(ValidationError):
        BaselineProsody(speaking_rate=0.4)
    with pytest.raises(ValidationError):
        BaselineProsody(speaking_rate=2.1)
    with pytest.raises(ValidationError):
        BaselineProsody(pitch_offset_semitones=13)
    with pytest.raises(ValidationError):
        BaselineProsody(pitch_variation=-0.1)
    with pytest.raises(ValidationError):
        BaselineProsody(volume_gain_db=-25)
    with pytest.raises(ValidationError):
        BaselineProsody(breathiness=1.1)


def test_emotion_override_ranges() -> None:
    with pytest.raises(ValidationError):
        EmotionOverride(intensity_multiplier=2.1)
    with pytest.raises(ValidationError):
        EmotionOverride(speaking_rate_multiplier=0.4)
    with pytest.raises(ValidationError):
        EmotionOverride(speaking_rate_multiplier=2.1)


def test_profile_is_frozen_and_forbids_extra_fields() -> None:
    profile = default_profile(CHARACTER_ID, updated_at=NOW)
    with pytest.raises(ValidationError):
        cast(Any, profile).version = 2
    with pytest.raises(ValidationError):
        CharacterSpeechProfile.model_validate(
            cast(
                Any,
                {
                    "character_id": "x",
                    "updated_at": NOW,
                    "unexpected": True,
                },
            )
        )


def test_update_requires_all_fields_and_normalizes_disabled_vocalizations() -> None:
    update = SpeechProfileUpdate(
        expected_version=1,
        expression=ExpressionProfile(),
        baseline=BaselineProsody(),
        habits=VocalHabits(),
        expression_policy=ExpressionPolicy(),
        emotion_overrides={},
        disabled_vocalizations=("sigh", "laughter", "sigh", "dramatic_pause"),
    )
    assert update.disabled_vocalizations == ("laughter", "sigh", "dramatic_pause")

    with pytest.raises(ValidationError):
        SpeechProfileUpdate.model_validate(
            cast(
                Any,
                {
                    "expected_version": 1,
                    "expression": ExpressionProfile(),
                    "baseline": BaselineProsody(),
                    "habits": VocalHabits(),
                    "expression_policy": ExpressionPolicy(),
                    "emotion_overrides": {},
                },
            )
        )
    with pytest.raises(ValidationError):
        SpeechProfileUpdate(
            expected_version=-1,
            expression=ExpressionProfile(),
            baseline=BaselineProsody(),
            habits=VocalHabits(),
            expression_policy=ExpressionPolicy(),
            emotion_overrides={},
            disabled_vocalizations=(),
        )
    with pytest.raises(ValidationError):
        SpeechProfileUpdate(
            expected_version=1,
            expression=ExpressionProfile(),
            baseline=BaselineProsody(),
            habits=VocalHabits(),
            expression_policy=ExpressionPolicy(),
            emotion_overrides={},
            disabled_vocalizations=("sighing",),
        )


def test_profile_from_update_increments_version_and_checks_expected_version() -> None:
    profile = default_profile(CHARACTER_ID, updated_at=NOW)
    update = SpeechProfileUpdate(
        expected_version=1,
        expression=ExpressionProfile(warmth=0.9),
        baseline=BaselineProsody(speaking_rate=1.0),
        habits=VocalHabits(laughter=0.1),
        expression_policy=ExpressionPolicy(max_intensity=0.8),
        emotion_overrides={},
        disabled_vocalizations=("sigh", "laughter"),
    )
    updated = profile_from_update(profile, update, updated_at=NOW)

    assert updated.version == 2
    assert updated.character_id == profile.character_id
    assert updated.speech_config_id == profile.speech_config_id
    assert updated.voice_profile_id == profile.voice_profile_id
    assert updated.expression.warmth == 0.9
    assert updated.baseline.speaking_rate == 1.0
    assert updated.habits.laughter == 0.1
    assert updated.expression_policy.max_intensity == 0.8
    assert updated.emotion_overrides == {}
    assert updated.disabled_vocalizations == ("laughter", "sigh")

    with pytest.raises(ValueError):
        profile_from_update(updated, update, updated_at=NOW)


def test_registry_constants_and_payload_and_reference() -> None:
    assert PROFILE_SCHEMA_VERSION == "1.0"
    assert IR_SCHEMA_VERSION == "1.0"
    assert MAPPING_VERSION == 1
    assert set(EMOTION_POLARITY) == set(CANONICAL_EMOTION_LABELS)
    assert set(EMOTION_POLARITY.values()) <= {"positive", "negative", "neutral"}
    assert EMOTION_POLARITY["joy"] == "positive"
    assert EMOTION_POLARITY["sadness"] == "negative"
    assert EMOTION_POLARITY["neutral"] == "neutral"

    profile = default_profile(CHARACTER_ID, updated_at=NOW)
    payload = profile_payload(profile)
    assert payload["character_id"] == str(CHARACTER_ID)
    assert payload["baseline"]["language"] == "ko-KR"
    assert datetime.fromisoformat(payload["updated_at"]) == NOW

    reference = speech_config_reference(profile)
    assert reference.speech_config_id == "pda.default.speech"
    assert reference.profile_version == 1
    assert reference.voice_profile_id == "pda.default.voice"
    assert reference.mapping_version == MAPPING_VERSION


def _profile_payload(**overrides: object) -> dict[str, Any]:
    payload = default_profile(CHARACTER_ID, updated_at=NOW).model_dump(mode="json")
    payload.update(overrides)
    return payload


def _profile_update(**overrides: object) -> SpeechProfileUpdate:
    fields: dict[str, Any] = {
        "expected_version": 1,
        "expression": ExpressionProfile(),
        "baseline": BaselineProsody(),
        "habits": VocalHabits(),
        "expression_policy": ExpressionPolicy(),
        "emotion_overrides": {},
        "disabled_vocalizations": (),
    }
    fields.update(overrides)
    return SpeechProfileUpdate.model_validate(cast(Any, fields))


def test_default_profile_extension_defaults() -> None:
    profile = default_profile(CHARACTER_ID, updated_at=NOW)
    assert profile.dsp_allowed is False
    assert profile.required_features == ()
    assert profile.fallback_bindings == ()
    assert REQUIRED_FEATURES == (
        "language",
        "rate",
        "pitch",
        "volume",
        "breathiness",
        "pause",
        "vocalization",
        "emotion",
        "emotion_intensity",
        "style",
        "segment_emotion",
    )
    assert MAX_FALLBACK_BINDINGS == 4


def test_speech_binding_validation_and_normalization() -> None:
    provider_id = uuid4()
    binding = SpeechBinding(
        provider_id=provider_id,
        model_id="  model-a  ",
        voice="  voice-1  ",
        language=" ko-KR ",
        region=" us-east-1 ",
        configuration_version=3,
    )
    assert binding.role == "fallback"
    assert binding.provider_id == provider_id
    assert binding.model_id == "model-a"
    assert binding.voice == "voice-1"
    assert binding.language == "ko-KR"
    assert binding.region == "us-east-1"
    assert binding.configuration_version == 3

    cleared = SpeechBinding(
        provider_id=provider_id,
        model_id="m",
        voice="   ",
        language="",
        region="  ",
    )
    assert cleared.voice is None
    assert cleared.language is None
    assert cleared.region is None

    primary = SpeechBinding(role="primary")
    assert primary.provider_id is None
    assert primary.model_id == ""
    assert primary.configuration_version == 0

    with pytest.raises(ValidationError):
        SpeechBinding(model_id="m")
    with pytest.raises(ValidationError):
        SpeechBinding(provider_id=provider_id, model_id="   ")
    with pytest.raises(ValidationError):
        SpeechBinding(provider_id=provider_id, model_id="bad\nmodel")
    with pytest.raises(ValidationError):
        SpeechBinding(provider_id=provider_id, model_id="m", voice="bad\nvoice")
    with pytest.raises(ValidationError):
        SpeechBinding(provider_id=provider_id, model_id="m", language="ko_KR")
    with pytest.raises(ValidationError):
        SpeechBinding(provider_id=provider_id, model_id="m", region="-bad")
    with pytest.raises(ValidationError):
        SpeechBinding(provider_id=provider_id, model_id="m", configuration_version=-1)
    with pytest.raises(ValidationError):
        SpeechBinding.model_validate(
            cast(
                Any,
                {
                    "role": "fallback",
                    "provider_id": str(provider_id),
                    "model_id": "m",
                    "unexpected": True,
                },
            )
        )


def test_speech_binding_update_forbids_role_and_configuration_version() -> None:
    provider_id = uuid4()
    update = SpeechBindingUpdate(
        provider_id=provider_id,
        model_id="  model-a ",
        voice="  ",
        language="",
        region="  ",
    )
    assert update.provider_id == provider_id
    assert update.model_id == "model-a"
    assert update.voice is None
    assert update.language is None
    assert update.region is None

    with pytest.raises(ValidationError):
        SpeechBindingUpdate(provider_id=provider_id, model_id="   ")
    with pytest.raises(ValidationError):
        SpeechBindingUpdate(provider_id=provider_id, model_id="bad\nmodel")
    with pytest.raises(ValidationError):
        SpeechBindingUpdate(provider_id=provider_id, model_id="m", voice="bad\nvoice")
    with pytest.raises(ValidationError):
        SpeechBindingUpdate(provider_id=provider_id, model_id="m", language="ko_KR")
    with pytest.raises(ValidationError):
        SpeechBindingUpdate(provider_id=provider_id, model_id="m", region="-bad")
    with pytest.raises(ValidationError):
        SpeechBindingUpdate.model_validate(
            cast(
                Any,
                {
                    "provider_id": str(provider_id),
                    "model_id": "m",
                    "role": "fallback",
                },
            )
        )
    with pytest.raises(ValidationError):
        SpeechBindingUpdate.model_validate(
            cast(
                Any,
                {
                    "provider_id": str(provider_id),
                    "model_id": "m",
                    "configuration_version": 2,
                },
            )
        )
    with pytest.raises(ValidationError):
        SpeechBindingUpdate.model_validate(cast(Any, {"model_id": "m"}))


def test_required_features_are_canonical_deduplicated_and_validated() -> None:
    profile = CharacterSpeechProfile.model_validate(
        _profile_payload(
            required_features=["style", "language", "style", "emotion", "language"]
        )
    )
    assert profile.required_features == ("language", "emotion", "style")

    update = _profile_update(
        required_features=("segment_emotion", "rate", "rate", "language")
    )
    assert update.required_features == ("language", "rate", "segment_emotion")

    for bad in ("language", b"language", None, 123, ["unknown"]):
        with pytest.raises(ValidationError):
            CharacterSpeechProfile.model_validate(
                _profile_payload(required_features=bad)
            )
        with pytest.raises(ValidationError):
            _profile_update(required_features=bad)


def test_fallback_bindings_limit_role_and_duplicate_detection() -> None:
    provider_id = uuid4()
    first = SpeechBindingUpdate(
        provider_id=provider_id,
        model_id="model-a",
        voice="voice-1",
        language="ko-KR",
        region="us-east-1",
    )
    duplicate = SpeechBindingUpdate(
        provider_id=provider_id,
        model_id="model-a",
        voice="voice-1",
        language="ko-kr",
        region="US-EAST-1",
    )
    with pytest.raises(ValidationError):
        _profile_update(fallback_bindings=(first, duplicate))

    distinct = tuple(
        SpeechBindingUpdate(provider_id=provider_id, model_id=f"model-{index}")
        for index in range(MAX_FALLBACK_BINDINGS)
    )
    update = _profile_update(fallback_bindings=distinct)
    assert len(update.fallback_bindings) == MAX_FALLBACK_BINDINGS

    too_many = (
        *distinct,
        SpeechBindingUpdate(provider_id=provider_id, model_id="model-extra"),
    )
    with pytest.raises(ValidationError):
        _profile_update(fallback_bindings=too_many)

    profile_bindings = tuple(
        SpeechBinding(
            provider_id=provider_id,
            model_id=binding.model_id,
            configuration_version=2,
        )
        for binding in distinct
    )
    profile = CharacterSpeechProfile.model_validate(
        _profile_payload(
            fallback_bindings=[
                binding.model_dump(mode="json") for binding in profile_bindings
            ]
        )
    )
    assert len(profile.fallback_bindings) == MAX_FALLBACK_BINDINGS

    primary = SpeechBinding(role="primary")
    with pytest.raises(ValidationError):
        CharacterSpeechProfile.model_validate(
            _profile_payload(fallback_bindings=[primary.model_dump(mode="json")])
        )
    with pytest.raises(ValidationError):
        CharacterSpeechProfile.model_validate(
            _profile_payload(
                fallback_bindings=[
                    binding.model_dump(mode="json")
                    for binding in (*profile_bindings, primary)
                ]
            )
        )


def test_profile_from_update_stamps_fallback_configuration_version() -> None:
    provider_id = uuid4()
    profile = default_profile(CHARACTER_ID, updated_at=NOW)
    update = _profile_update(
        expected_version=1,
        dsp_allowed=True,
        required_features=("style", "language"),
        fallback_bindings=(
            SpeechBindingUpdate(
                provider_id=provider_id,
                model_id="fallback-model",
                voice="fallback-voice",
                language="ko-KR",
                region="us-east-1",
            ),
        ),
    )
    updated = profile_from_update(profile, update, updated_at=NOW)
    assert updated.version == 2
    assert updated.dsp_allowed is True
    assert updated.required_features == ("language", "style")
    assert len(updated.fallback_bindings) == 1
    binding = updated.fallback_bindings[0]
    assert binding.role == "fallback"
    assert binding.provider_id == provider_id
    assert binding.model_id == "fallback-model"
    assert binding.voice == "fallback-voice"
    assert binding.language == "ko-KR"
    assert binding.region == "us-east-1"
    assert binding.configuration_version == 2

    payload = profile_payload(updated)
    assert payload["dsp_allowed"] is True
    assert payload["required_features"] == ["language", "style"]
    assert payload["fallback_bindings"][0]["configuration_version"] == 2
    assert PROFILE_SCHEMA_VERSION == "1.0"
    assert MAPPING_VERSION == 1
