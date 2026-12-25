"""Contract tests for character speech profiles and registry helpers (CSI-03)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import ValidationError

from pda_emotion.canonical import CANONICAL_EMOTION_LABELS
from pda_speech import (
    BaselineProsody,
    CharacterSpeechProfile,
    EmotionOverride,
    ExpressionPolicy,
    ExpressionProfile,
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
