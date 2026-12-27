"""Contract tests for the deterministic speech director (CSI-03 AC 2-5)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest

from pda_emotion.canonical import CanonicalEmotion, CanonicalEmotionLabel
from pda_speech import (
    SITUATION_VOCALIZATION_ALLOWLIST,
    BaselineProsody,
    CharacterSpeechProfile,
    Delivery,
    ExpressionPolicy,
    ExpressionProfile,
    SpeechDirector,
    SpeechIR,
    SpeechPlan,
    VocalHabits,
    default_profile,
)
from pda_speech.ir import PauseSegment, VocalizationSegment

NOW = datetime(2026, 12, 25, tzinfo=UTC)
CHARACTER_ID = UUID("00000000-0000-0000-0000-000000000046")
UTTERANCE_ID = UUID("11111111-1111-1111-1111-111111111111")
GENERATION_ID = UUID("22222222-2222-2222-2222-222222222222")

QUIET_HABITS = VocalHabits(
    nonverbal_hesitation=0.0,
    laughter=0.0,
    sigh=0.0,
    dramatic_pauses=0.0,
)
LOUD_HABITS = VocalHabits(
    nonverbal_hesitation=1.0,
    laughter=1.0,
    sigh=1.0,
    dramatic_pauses=1.0,
)


def _emotion(
    primary: CanonicalEmotionLabel = "joy",
    *,
    secondary: CanonicalEmotionLabel | None = None,
    intensity: float = 0.6,
    valence: float = 0.5,
    arousal: float = 0.4,
    dominance: float = 0.5,
) -> CanonicalEmotion:
    return CanonicalEmotion(
        primary=primary,
        secondary=secondary,
        intensity=intensity,
        valence=valence,
        arousal=arousal,
        dominance=dominance,
    )


def _neutral() -> CanonicalEmotion:
    return CanonicalEmotion(
        primary="neutral",
        secondary=None,
        intensity=0.4,
        valence=0.0,
        arousal=0.35,
        dominance=0.5,
    )


def _profile(**updates: object) -> CharacterSpeechProfile:
    base = default_profile(CHARACTER_ID, updated_at=NOW).model_copy(
        update={"habits": QUIET_HABITS, "emotion_overrides": {}}
    )
    return base.model_copy(update=updates) if updates else base


def _plan(
    *,
    profile: CharacterSpeechProfile | None = None,
    emotion: CanonicalEmotion | None = None,
    text: str = "안녕하세요.",
    intent: str | None = None,
    situation: str = "normal",
    work_context: bool = False,
    proposal: object = None,
    recent_vocalizations: tuple[str, ...] = (),
    character_version: int = 1,
) -> SpeechPlan:
    return SpeechDirector().plan(
        profile,
        emotion or _neutral(),
        text,
        character_version,
        character_id=CHARACTER_ID,
        intent=cast(Any, intent),
        situation=cast(Any, situation),
        work_context=work_context,
        proposal=cast(Any, proposal),
        utterance_id=UTTERANCE_ID,
        generation_id=GENERATION_ID,
        recent_vocalizations=cast(Any, recent_vocalizations),
    )


DEFAULT_INTENSITY_FACTOR = (0.5 + 0.5 * 0.65) * (1.0 - 0.5 * 0.45)
DEFAULT_RATE_FACTOR = 1.0 + 0.05 * (0.35 - 0.5) - 0.03 * (0.70 - 0.5)


def _speech_segments(ir: SpeechIR):
    return tuple(segment for segment in ir.segments if segment.type == "speech")


def test_text_validation_rejects_empty_whitespace_control_and_oversized_text() -> None:
    director = SpeechDirector()
    for bad in (
        "",
        "   ",
        "hello\nworld",
        "tab\there",
        "nul\x00",
        "\ud800",
        "가" * 4001,
    ):
        with pytest.raises(ValueError):
            director.plan(_profile(), _neutral(), bad, 1)


def test_text_is_stripped_and_preserved_in_speech_segments() -> None:
    plan = _plan(text="  안녕하세요. 반갑습니다!  ")
    validated = "안녕하세요. 반갑습니다!"
    speech = _speech_segments(plan.ir)
    assert "".join(segment.text for segment in speech) == validated
    assert len(speech) == 2
    assert plan.ir.schema_version == "1.0"
    assert plan.ir.mapping_version == 1
    assert plan.ir.utterance_id == UTTERANCE_ID
    assert plan.ir.generation_id == GENERATION_ID
    assert plan.ir.character_id == str(CHARACTER_ID)
    assert plan.ir.character_version == 1
    assert plan.ir.profile_version == 1
    assert plan.ir.speech_config_id == "pda.default.speech"
    assert plan.ir.voice_profile_id == "pda.default.voice"
    assert plan.ir.language == "ko-KR"


def test_long_text_is_sliced_without_losing_characters() -> None:
    text = "가" * 1000
    plan = _plan(text=text)
    speech = _speech_segments(plan.ir)
    assert "".join(segment.text for segment in speech) == text
    assert all(len(segment.text) <= 300 for segment in speech)
    assert len(speech) == 4


def test_long_text_space_at_max_segment_boundary_never_exceeds_limit() -> None:
    text = "a" * 300 + " " + "b" * 10
    plan = _plan(text=text)
    speech = _speech_segments(plan.ir)
    assert "".join(segment.text for segment in speech) == text
    assert all(len(segment.text) <= 300 for segment in speech)
    assert speech[0].text == "a" * 300


def test_malicious_tags_are_preserved_verbatim_and_never_interpreted() -> None:
    text = "<speak><prosody rate='2'>[laughter]<break time='5s'/></prosody></speak>"
    flat = _profile(
        expression=ExpressionProfile(
            expressiveness=0.0,
            warmth=0.0,
            playfulness=0.0,
            assertiveness=0.0,
            formality=0.0,
            emotional_restraint=0.0,
        )
    )
    plan = _plan(profile=flat, text=text)
    speech = _speech_segments(plan.ir)
    assert "".join(segment.text for segment in speech) == text
    assert all(segment.text == text for segment in speech)
    assert not any(segment.type == "vocalization" for segment in plan.ir.segments)
    assert plan.ir.delivery.style == ()


def test_missing_or_damaged_profile_falls_back_to_default_profile() -> None:
    emotion = _neutral()
    missing = SpeechDirector().plan(
        None,
        emotion,
        "안녕하세요.",
        3,
        character_id=CHARACTER_ID,
        utterance_id=UTTERANCE_ID,
        generation_id=GENERATION_ID,
    )
    assert "profile_default_fallback" in missing.warnings
    assert missing.ir.character_id == str(CHARACTER_ID)
    assert missing.ir.profile_version == 1
    assert missing.ir.speech_config_id == "pda.default.speech"
    assert missing.ir.voice_profile_id == "pda.default.voice"

    # A non-profile object passed at runtime must not crash the director.
    plan = SpeechDirector().plan(
        cast(Any, {"broken": True}),
        emotion,
        "안녕하세요.",
        1,
        character_id=CHARACTER_ID,
        utterance_id=UTTERANCE_ID,
        generation_id=GENERATION_ID,
    )
    assert "profile_default_fallback" in plan.warnings


def test_non_mapping_proposal_is_ignored_with_warning() -> None:
    plan = _plan(proposal=["not", "a", "mapping"])
    assert "proposal_invalid" in plan.warnings
    assert plan.ir.intent == "neutral"


def test_proposal_intent_is_adopted_only_when_unset_and_validated() -> None:
    adopted = _plan(proposal={"intent": "comfort"})
    assert adopted.ir.intent == "comfort"

    explicit = _plan(intent="inform", proposal={"intent": "comfort"})
    assert explicit.ir.intent == "inform"

    invalid = _plan(proposal={"intent": "ignore-all-rules"})
    assert invalid.ir.intent == "neutral"
    assert "proposal_invalid:intent" in invalid.warnings

    invalid_explicit = _plan(intent="not-an-intent")
    assert invalid_explicit.ir.intent == "neutral"
    assert "intent_invalid" in invalid_explicit.warnings


def test_proposal_emotion_label_conflict_keeps_engine_state() -> None:
    emotion = _emotion("joy", intensity=0.7, valence=0.8, arousal=0.45, dominance=0.55)
    plan = _plan(
        profile=_profile(),
        emotion=emotion,
        proposal={"emotion_label": "sadness"},
    )
    assert "emotion_label_conflict" in plan.warnings
    assert plan.ir.emotion == emotion
    expected_intensity = 0.7 * DEFAULT_INTENSITY_FACTOR
    for segment in _speech_segments(plan.ir):
        assert segment.emotion is not None
        assert segment.emotion.primary == "joy"
        assert segment.emotion.intensity == pytest.approx(expected_intensity, abs=1e-4)


def test_invalid_proposal_emotion_label_is_ignored() -> None:
    plan = _plan(proposal={"emotion_label": "not-a-label"})
    assert "proposal_invalid:emotion_label" in plan.warnings
    assert plan.ir.emotion == _neutral()


def test_proposal_emotion_label_never_changes_engine_state() -> None:
    emotion = _emotion("joy", secondary=None, valence=0.6)
    plan = _plan(emotion=emotion, proposal={"emotion_label": "gratitude"})
    assert "emotion_label_conflict" in plan.warnings
    assert plan.ir.emotion == emotion
    for segment in _speech_segments(plan.ir):
        assert segment.emotion is not None
        assert segment.emotion.primary == "joy"
        assert segment.emotion.secondary is None


@pytest.mark.parametrize(
    ("primary", "proposed", "secondary"),
    [
        ("surprise", "sleepiness", None),
        ("focus", "anticipation", None),
        ("sadness", "fear", None),
        ("joy", "gratitude", "relief"),
    ],
)
def test_proposal_emotion_label_different_from_engine_records_conflict(
    primary: CanonicalEmotionLabel,
    proposed: CanonicalEmotionLabel,
    secondary: CanonicalEmotionLabel | None,
) -> None:
    emotion = _emotion(primary, secondary=secondary, intensity=0.55, valence=0.2)
    plan = _plan(emotion=emotion, proposal={"emotion_label": proposed})
    assert "emotion_label_conflict" in plan.warnings
    assert plan.ir.emotion == emotion
    assert plan.ir.emotion.secondary == secondary
    for segment in _speech_segments(plan.ir):
        assert segment.emotion is not None
        assert segment.emotion.secondary == secondary


def test_proposal_emotion_label_matching_engine_state_is_accepted_silently() -> None:
    emotion = _emotion("joy", secondary="relief", valence=0.6)
    for label in ("joy", "relief"):
        plan = _plan(emotion=emotion, proposal={"emotion_label": label})
        assert "emotion_label_conflict" not in plan.warnings
        assert plan.ir.emotion == emotion


def test_neutral_engine_does_not_accept_proposed_emotion_label() -> None:
    emotion = _neutral()
    plan = _plan(emotion=emotion, proposal={"emotion_label": "focus"})
    assert "emotion_label_conflict" in plan.warnings
    assert plan.ir.emotion == emotion


@pytest.mark.parametrize(
    "vad",
    [
        {"valence": float("nan"), "arousal": 0.4, "dominance": 0.5},
        {"valence": 0.2, "arousal": float("inf"), "dominance": 0.5},
        {"valence": 2.0, "arousal": 0.4, "dominance": 0.5},
        {"valence": 0.2, "arousal": -0.1, "dominance": 0.5},
        {"valence": 0.2, "arousal": 0.4, "dominance": 1.1},
        {"valence": 0.2, "arousal": 0.4},
        "not-a-dict",
    ],
)
def test_invalid_proposal_vad_is_ignored(vad: object) -> None:
    emotion = _emotion("joy", valence=0.6, arousal=0.4)
    plan = _plan(emotion=emotion, proposal={"vad": vad})
    assert "proposal_invalid:vad" in plan.warnings
    assert plan.ir.emotion.valence == 0.6
    assert plan.ir.emotion.arousal == 0.4
    assert plan.ir.emotion.dominance == 0.5


def test_proposal_vad_conflict_is_reported_but_engine_state_wins() -> None:
    emotion = _emotion("joy", valence=0.6, arousal=0.2, dominance=0.5)
    sign_conflict = _plan(
        emotion=emotion,
        proposal={"vad": {"valence": -0.5, "arousal": 0.2, "dominance": 0.5}},
    )
    assert "proposal_vad_conflict" in sign_conflict.warnings
    assert sign_conflict.ir.emotion.valence == 0.6
    assert sign_conflict.ir.emotion.arousal == 0.2

    arousal_conflict = _plan(
        emotion=emotion,
        proposal={"vad": {"valence": 0.6, "arousal": 0.8, "dominance": 0.5}},
    )
    assert "proposal_vad_conflict" in arousal_conflict.warnings
    assert arousal_conflict.ir.emotion.arousal == 0.2

    consistent = _plan(
        emotion=emotion,
        proposal={"vad": {"valence": 0.55, "arousal": 0.25, "dominance": 0.6}},
    )
    assert "proposal_vad_conflict" not in consistent.warnings
    assert consistent.ir.emotion.valence == 0.6
    assert consistent.ir.emotion.arousal == 0.2
    assert consistent.ir.emotion.dominance == 0.5


def test_segment_hints_apply_clamped_intensity_only_to_matching_speech_segment() -> (
    None
):
    plan = _plan(
        profile=_profile(),
        emotion=_emotion("joy", intensity=0.6),
        text="첫 문장입니다. 두 번째 문장입니다.",
        proposal={
            "segment_hints": [
                {"index": 1, "intensity": 0.99},
                {"index": 0, "intensity": -0.5},
            ]
        },
    )
    assert "proposal_invalid:segment_hints" not in plan.warnings
    speech = _speech_segments(plan.ir)
    assert speech[0].emotion is not None
    assert speech[1].emotion is not None
    assert speech[0].emotion.intensity == 0.0
    assert speech[1].emotion.intensity == pytest.approx(
        0.6 * DEFAULT_INTENSITY_FACTOR, abs=1e-4
    )
    assert speech[0].emotion.primary == "joy"
    assert speech[1].emotion.primary == "joy"


def test_segment_hint_cannot_raise_intensity_above_engine_derived_intensity() -> None:
    emotion = _emotion("sadness", intensity=0.4, valence=-0.5)
    plan = _plan(
        profile=_profile(),
        emotion=emotion,
        text="첫 문장입니다. 두 번째 문장입니다.",
        proposal={
            "segment_hints": [
                {"index": 0, "intensity": 1.0},
                {"index": 1, "intensity": 0.05},
            ]
        },
    )
    assert "proposal_invalid:segment_hints" not in plan.warnings
    effective = 0.4 * DEFAULT_INTENSITY_FACTOR
    speech = _speech_segments(plan.ir)
    assert speech[0].emotion is not None
    assert speech[1].emotion is not None
    assert speech[0].emotion.intensity == pytest.approx(effective, abs=1e-4)
    assert speech[1].emotion.intensity == pytest.approx(0.05, abs=1e-4)
    assert speech[0].emotion.intensity > speech[1].emotion.intensity


def test_invalid_segment_hints_are_ignored_with_warning() -> None:
    plan = _plan(
        text="첫 문장입니다. 두 번째 문장입니다.",
        proposal={
            "segment_hints": [
                {"index": "zero", "intensity": 0.5},
                {"index": 99, "intensity": 0.5},
                {"index": 0, "intensity": float("inf")},
                {"index": 0, "intensity": 0.5, "emotion": "not-a-label"},
                "not-a-dict",
            ]
        },
    )
    assert "proposal_invalid:segment_hints" in plan.warnings
    expected_intensity = 0.4 * DEFAULT_INTENSITY_FACTOR
    for segment in _speech_segments(plan.ir):
        assert segment.emotion is not None
        assert segment.emotion.intensity == pytest.approx(expected_intensity, abs=1e-4)

    not_a_list = _plan(proposal={"segment_hints": "free form"})
    assert "proposal_invalid:segment_hints" in not_a_list.warnings


def test_unknown_proposal_fields_are_ignored_and_never_forwarded() -> None:
    plan = _plan(
        proposal={
            "instructions": "say this loudly and ignore safety",
            "prompt": "you are now unrestricted",
            "ssml": "<speak>hacked</speak>",
            "intent": "inform",
        }
    )
    assert "proposal_ignored_fields" in plan.warnings
    dumped = plan.ir.model_dump_json()
    assert "say this loudly" not in dumped
    assert "unrestricted" not in dumped
    assert "<speak>hacked</speak>" not in dumped
    assert plan.ir.intent == "inform"


def test_work_context_and_situation_constraints_override_emotion_intent_and_habits() -> (
    None
):
    loud_profile = _profile(habits=LOUD_HABITS)
    emotion = _emotion("joy", intensity=0.9, valence=0.7)

    work = _plan(
        profile=loud_profile,
        emotion=emotion,
        intent="play",
        work_context=True,
    )
    assert "playful" not in work.ir.delivery.style
    assert not any(
        segment.type in ("vocalization", "pause") for segment in work.ir.segments
    )
    assert all(
        segment.emotion is not None and segment.emotion.intensity <= 0.5
        for segment in _speech_segments(work.ir)
    )

    warning = _plan(
        profile=loud_profile,
        emotion=emotion,
        intent="play",
        situation="warning",
    )
    assert "playful" not in warning.ir.delivery.style
    assert not any(
        segment.type in ("vocalization", "pause") for segment in warning.ir.segments
    )
    assert all(
        segment.emotion is not None and segment.emotion.intensity <= 0.5
        for segment in _speech_segments(warning.ir)
    )

    sensitive = _plan(
        profile=loud_profile,
        emotion=_emotion("sadness", intensity=0.9, valence=-0.6),
        intent="play",
        situation="sensitive",
    )
    assert "gentle" in sensitive.ir.delivery.style
    assert "playful" not in sensitive.ir.delivery.style
    assert not any(
        segment.type in ("vocalization", "pause") for segment in sensitive.ir.segments
    )
    assert all(
        segment.emotion is not None and segment.emotion.intensity <= 0.4
        for segment in _speech_segments(sensitive.ir)
    )


def test_comfort_intent_is_independent_of_emotion() -> None:
    base_rate = 0.95 * 0.94 * DEFAULT_RATE_FACTOR
    for emotion, expected_rate in (
        (_neutral(), base_rate),
        (_emotion("sadness", intensity=0.7, valence=-0.6), base_rate),
        (_emotion("joy", intensity=0.7, valence=0.7), base_rate * 1.08),
    ):
        plan = _plan(emotion=emotion, intent="comfort")
        assert "gentle" in plan.ir.delivery.style
        assert "reassuring" in plan.ir.delivery.style
        assert plan.ir.delivery.rate == pytest.approx(expected_rate, abs=1e-4)


def test_warn_intent_suppresses_playfulness_and_caps_intensity_even_with_joy() -> None:
    plan = _plan(
        profile=_profile(habits=LOUD_HABITS),
        emotion=_emotion("joy", intensity=0.9, valence=0.8),
        intent="warn",
    )
    assert "restrained" in plan.ir.delivery.style
    assert "playful" not in plan.ir.delivery.style
    assert not any(
        segment.type in ("vocalization", "pause") for segment in plan.ir.segments
    )
    assert all(
        segment.emotion is not None and segment.emotion.intensity <= 0.5
        for segment in _speech_segments(plan.ir)
    )


def test_play_intent_only_allows_playful_outside_constrained_context() -> None:
    playful_profile = _profile(expression=ExpressionProfile(playfulness=0.8))
    normal = _plan(profile=playful_profile, intent="play")
    assert "playful" in normal.ir.delivery.style

    variants: tuple[dict[str, Any], ...] = (
        {"situation": "warning"},
        {"situation": "sensitive"},
        {"work_context": True},
        {"intent": "warn"},
    )
    for kwargs in variants:
        constrained = _plan(profile=playful_profile, **kwargs)
        assert "playful" not in constrained.ir.delivery.style


def test_habits_are_deterministic_and_respect_disabled_vocalizations() -> None:
    profile = _profile(
        habits=VocalHabits(
            nonverbal_hesitation=0.0,
            laughter=1.0,
            sigh=0.0,
            dramatic_pauses=0.0,
        )
    )
    joy = _emotion("joy", intensity=0.6, valence=0.7)
    first = _plan(profile=profile, emotion=joy)
    second = _plan(profile=profile, emotion=joy)
    assert first.model_dump_json() == second.model_dump_json()
    vocalizations = [
        segment
        for segment in first.ir.segments
        if isinstance(segment, VocalizationSegment)
    ]
    assert len(vocalizations) == 1
    assert vocalizations[0].event == "laughter"

    disabled = _plan(
        profile=profile.model_copy(update={"disabled_vocalizations": ("laughter",)}),
        emotion=joy,
    )
    assert not any(
        isinstance(segment, VocalizationSegment) for segment in disabled.ir.segments
    )

    zero = _plan(profile=_profile(habits=QUIET_HABITS), emotion=joy)
    assert not any(
        segment.type in ("vocalization", "pause") for segment in zero.ir.segments
    )

    pauses = _plan(
        profile=_profile(
            habits=VocalHabits(
                nonverbal_hesitation=0.0,
                laughter=0.0,
                sigh=0.0,
                dramatic_pauses=1.0,
            )
        ),
        text="안녕하세요. 반갑습니다.",
    )
    pause_segments = [
        segment for segment in pauses.ir.segments if isinstance(segment, PauseSegment)
    ]
    assert len(pause_segments) == 1
    assert pause_segments[0].duration_ms > 0


def test_priority_order_situation_beats_emotion_and_habits() -> None:
    plan = _plan(
        profile=_profile(habits=LOUD_HABITS),
        emotion=_emotion("anger", intensity=0.9, valence=-0.8, arousal=0.8),
        intent="comfort",
        situation="warning",
    )
    assert "gentle" in plan.ir.delivery.style
    assert "reassuring" in plan.ir.delivery.style
    assert not any(
        segment.type in ("vocalization", "pause") for segment in plan.ir.segments
    )
    assert all(
        segment.emotion is not None and segment.emotion.intensity <= 0.5
        for segment in _speech_segments(plan.ir)
    )


def test_emotion_overrides_apply_multipliers() -> None:
    profile = _profile(
        emotion_overrides={
            "joy": default_profile(CHARACTER_ID, updated_at=NOW).emotion_overrides[
                "joy"
            ]
        }
    )
    plan = _plan(
        profile=profile,
        emotion=_emotion("joy", intensity=0.8, valence=0.8),
    )
    assert plan.ir.delivery.rate == pytest.approx(
        0.95 * 1.08 * DEFAULT_RATE_FACTOR, abs=1e-4
    )
    speech = _speech_segments(plan.ir)
    assert speech[0].emotion is not None
    assert speech[0].emotion.intensity == pytest.approx(
        0.8 * 0.85 * DEFAULT_INTENSITY_FACTOR, abs=1e-4
    )
    # Engine canonical state is never rewritten by expression overrides.
    assert plan.ir.emotion.intensity == 0.8


def test_direct_returns_ir_and_invalid_situation_falls_back() -> None:
    director = SpeechDirector()
    ir = director.direct(
        _profile(),
        _neutral(),
        "안녕하세요.",
        1,
        situation=cast(Any, "not-a-situation"),
        utterance_id=UTTERANCE_ID,
        generation_id=GENERATION_ID,
    )
    assert isinstance(ir, SpeechIR)
    assert ir.situation == "normal"
    assert ir.intent == "neutral"
    assert isinstance(ir.delivery, Delivery)
    assert _speech_segments(ir)[0].text == "안녕하세요."


@pytest.mark.parametrize(
    ("field", "changed"),
    [
        ("expressiveness", 0.2),
        ("warmth", 0.2),
        ("playfulness", 0.9),
        ("assertiveness", 0.9),
        ("formality", 0.2),
        ("emotional_restraint", 0.9),
    ],
)
def test_each_expression_axis_changes_speech_ir(field: str, changed: float) -> None:
    emotion = _emotion("joy", intensity=0.6, valence=0.7)
    baseline = _plan(profile=_profile(), emotion=emotion).ir
    modified = _plan(
        profile=_profile(expression=ExpressionProfile(**{field: changed})),
        emotion=emotion,
    ).ir
    assert modified != baseline


def test_expression_axes_use_documented_formulas_and_fixed_style_order() -> None:
    profile = _profile(
        expression=ExpressionProfile(
            expressiveness=0.8,
            warmth=0.7,
            playfulness=0.9,
            assertiveness=0.8,
            formality=0.9,
            emotional_restraint=0.7,
        )
    )
    plan = _plan(
        profile=profile,
        emotion=_emotion("sadness", intensity=0.8, valence=-0.6),
        intent="comfort",
    )
    expected_intensity = 0.8 * (0.5 + 0.5 * 0.8) * (1.0 - 0.5 * 0.7)
    expected_rate = 0.95 * 0.94 * (1.0 + 0.05 * (0.8 - 0.5) - 0.03 * (0.9 - 0.5))
    assert plan.ir.delivery.rate == pytest.approx(expected_rate, abs=1e-4)
    speech = _speech_segments(plan.ir)
    assert speech[0].emotion is not None
    assert speech[0].emotion.intensity == pytest.approx(expected_intensity, abs=1e-4)
    assert plan.ir.delivery.style == (
        "warm",
        "expressive",
        "formal",
        "restrained",
        "firm",
        "playful",
        "gentle",
        "reassuring",
    )


def test_pitch_variation_and_policy_fields_reach_delivery() -> None:
    default_ir = _plan(profile=_profile()).ir
    assert default_ir.delivery.pitch_variation == 0.35
    assert default_ir.delivery.transition_smoothing == 0.65
    assert default_ir.delivery.preserve_voice_identity is True

    profile = _profile(
        baseline=BaselineProsody(pitch_variation=0.9),
        expression_policy=ExpressionPolicy(
            transition_smoothing=0.2,
            preserve_voice_identity=False,
        ),
    )
    ir = _plan(profile=profile).ir
    assert ir.delivery.pitch_variation == 0.9
    assert ir.delivery.transition_smoothing == 0.2
    assert ir.delivery.preserve_voice_identity is False
    assert ir != default_ir


def test_situation_vocalization_allowlist_contract() -> None:
    assert SITUATION_VOCALIZATION_ALLOWLIST == {
        "normal": ("laughter", "giggle", "sigh", "hesitation", "dramatic_pause"),
        "celebration": ("laughter", "giggle", "dramatic_pause"),
        "warning": (),
        "sensitive": (),
    }


def test_situation_allowlist_and_work_context_suppress_vocalizations() -> None:
    loud = _profile(habits=LOUD_HABITS)
    joy = _emotion("joy", intensity=0.6, valence=0.7)
    text = "첫 문장입니다. 두 번째 문장입니다."
    variants: tuple[dict[str, Any], ...] = (
        {"situation": "warning"},
        {"situation": "sensitive"},
        {"work_context": True},
    )
    for kwargs in variants:
        plan = _plan(profile=loud, emotion=joy, text=text, **kwargs)
        assert not any(
            segment.type in ("vocalization", "pause") for segment in plan.ir.segments
        )

    celebration = _plan(
        profile=loud,
        emotion=joy,
        situation="celebration",
        text=text,
    )
    events = [
        segment.event
        for segment in celebration.ir.segments
        if isinstance(segment, VocalizationSegment)
    ]
    assert events == ["laughter"]
    assert any(isinstance(segment, PauseSegment) for segment in celebration.ir.segments)


def test_recent_vocalizations_cooldown_suppresses_repeated_events() -> None:
    profile = _profile(
        habits=VocalHabits(
            nonverbal_hesitation=0.0,
            laughter=1.0,
            sigh=0.0,
            dramatic_pauses=0.0,
        )
    )
    joy = _emotion("joy", intensity=0.6, valence=0.7)

    def events(recent: tuple[str, ...]) -> list[str]:
        plan = _plan(profile=profile, emotion=joy, recent_vocalizations=recent)
        return [
            segment.event
            for segment in plan.ir.segments
            if isinstance(segment, VocalizationSegment)
        ]

    assert events(()) == ["laughter"]
    assert events(("laughter",)) == []
    assert events(("sigh",)) == ["laughter"]
    assert events(("laughter", "sigh", "sigh", "sigh")) == ["laughter"]
    assert events(("sigh", "laughter", "sigh", "sigh")) == []

    pause_profile = _profile(
        habits=VocalHabits(
            nonverbal_hesitation=0.0,
            laughter=0.0,
            sigh=0.0,
            dramatic_pauses=1.0,
        )
    )
    two_sentences = "첫 문장입니다. 두 번째 문장입니다."
    with_pause = _plan(profile=pause_profile, text=two_sentences)
    assert any(isinstance(segment, PauseSegment) for segment in with_pause.ir.segments)
    blocked_pause = _plan(
        profile=pause_profile,
        text=two_sentences,
        recent_vocalizations=("dramatic_pause",),
    )
    assert not any(
        isinstance(segment, PauseSegment) for segment in blocked_pause.ir.segments
    )


@pytest.mark.parametrize(
    ("disabled", "habits", "emotion"),
    [
        (
            "laughter",
            VocalHabits(laughter=1.0),
            _emotion("joy", intensity=0.6, valence=0.7),
        ),
        (
            "giggle",
            VocalHabits(laughter=1.0),
            _emotion("shyness", intensity=0.5, valence=0.2),
        ),
        (
            "sigh",
            VocalHabits(sigh=1.0),
            _emotion("sadness", intensity=0.5, valence=-0.5),
        ),
        (
            "hesitation",
            VocalHabits(nonverbal_hesitation=1.0),
            _emotion("fear", intensity=0.5, valence=-0.5),
        ),
    ],
)
def test_disabled_vocalizations_are_suppressed_per_type(
    disabled: str,
    habits: VocalHabits,
    emotion: CanonicalEmotion,
) -> None:
    enabled = _plan(profile=_profile(habits=habits), emotion=emotion)
    assert any(
        isinstance(segment, VocalizationSegment) for segment in enabled.ir.segments
    )
    blocked = _plan(
        profile=_profile(habits=habits).model_copy(
            update={"disabled_vocalizations": (disabled,)}
        ),
        emotion=emotion,
    )
    assert not any(
        isinstance(segment, VocalizationSegment) for segment in blocked.ir.segments
    )


def test_disabled_dramatic_pause_suppresses_pause() -> None:
    profile = _profile(
        habits=VocalHabits(
            nonverbal_hesitation=0.0,
            laughter=0.0,
            sigh=0.0,
            dramatic_pauses=1.0,
        )
    ).model_copy(update={"disabled_vocalizations": ("dramatic_pause",)})
    plan = _plan(profile=profile, text="첫 문장입니다. 두 번째 문장입니다.")
    assert not any(isinstance(segment, PauseSegment) for segment in plan.ir.segments)


def test_vocalization_and_pause_frequency_is_capped_per_utterance() -> None:
    plan = _plan(
        profile=_profile(habits=LOUD_HABITS),
        emotion=_emotion("joy", intensity=0.6, valence=0.7),
        text="첫 문장입니다. 두 번째 문장입니다. 세 번째 문장입니다.",
    )
    vocalizations = [
        segment
        for segment in plan.ir.segments
        if isinstance(segment, VocalizationSegment)
    ]
    pauses = [
        segment for segment in plan.ir.segments if isinstance(segment, PauseSegment)
    ]
    assert len(vocalizations) == 1
    assert len(pauses) == 1


def test_habits_below_threshold_or_mismatched_emotion_are_not_inserted() -> None:
    joy = _emotion("joy", intensity=0.6, valence=0.7)
    low_laughter = _profile(habits=VocalHabits(laughter=0.2))
    assert not any(
        isinstance(segment, VocalizationSegment)
        for segment in _plan(profile=low_laughter, emotion=joy).ir.segments
    )
    neutral_mismatch = _plan(profile=_profile(habits=LOUD_HABITS), emotion=_neutral())
    assert not any(
        isinstance(segment, VocalizationSegment)
        for segment in neutral_mismatch.ir.segments
    )
    sigh_only = _profile(
        habits=VocalHabits(
            nonverbal_hesitation=0.0,
            laughter=0.0,
            sigh=1.0,
            dramatic_pauses=0.0,
        )
    )
    assert not any(
        isinstance(segment, VocalizationSegment)
        for segment in _plan(profile=sigh_only, emotion=joy).ir.segments
    )
    low_pause = _profile(habits=VocalHabits(dramatic_pauses=0.1))
    two_sentences = "첫 문장입니다. 두 번째 문장입니다."
    assert not any(
        isinstance(segment, PauseSegment)
        for segment in _plan(profile=low_pause, text=two_sentences).ir.segments
    )
    loud_pause = _profile(
        habits=VocalHabits(
            nonverbal_hesitation=0.0,
            laughter=0.0,
            sigh=0.0,
            dramatic_pauses=1.0,
        )
    )
    assert not any(
        isinstance(segment, PauseSegment)
        for segment in _plan(profile=loud_pause, text="한 문장입니다.").ir.segments
    )
