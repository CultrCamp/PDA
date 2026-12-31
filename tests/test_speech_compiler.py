"""Contract tests for capability negotiation and the expression compiler (CSI-03)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import ValidationError

from pda_emotion.canonical import CanonicalEmotion
from pda_speech import (
    DSP_GATED_FEATURES,
    REGION_PATTERN,
    TEMPLATE_BASIC,
    TEMPLATE_INSTRUCTION,
    TEMPLATE_PRESET,
    CapabilityManifest,
    CharacterSpeechProfile,
    IntentLabel,
    SpeechCompiler,
    SpeechDirector,
    SpeechIR,
    VocalHabits,
    apply_dsp_policy,
    default_profile,
    get_template,
    manifest_for_provider,
    manifest_from_capabilities,
    template_family,
    template_for_manifest,
    unavailable_manifest,
)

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


def _profile(**updates: object) -> CharacterSpeechProfile:
    base = default_profile(CHARACTER_ID, updated_at=NOW).model_copy(
        update={"habits": QUIET_HABITS, "emotion_overrides": {}}
    )
    return base.model_copy(update=updates) if updates else base


def _ir(
    *,
    text: str = "안녕하세요.",
    emotion: CanonicalEmotion | None = None,
    intent: IntentLabel | None = None,
    profile: CharacterSpeechProfile | None = None,
) -> SpeechIR:
    return SpeechDirector().direct(
        profile or _profile(),
        emotion
        or CanonicalEmotion(
            primary="joy",
            secondary=None,
            intensity=0.6,
            valence=0.6,
            arousal=0.4,
            dominance=0.5,
        ),
        text,
        1,
        character_id=CHARACTER_ID,
        intent=intent,
        utterance_id=UTTERANCE_ID,
        generation_id=GENERATION_ID,
    )


def _digest(ir: SpeechIR) -> str:
    payload = json.dumps(
        ir.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def test_capability_manifests_for_mock_basic_and_unknown_providers() -> None:
    mock = manifest_for_provider("mock")
    assert mock.provider == "mock"
    assert mock.verification_status == "unverified"
    assert mock.text == "native"
    assert mock.voice == "native"
    assert mock.rate == "unsupported"
    assert mock.pitch == "unsupported"
    assert mock.volume == "unsupported"
    assert mock.breathiness == "unsupported"
    assert mock.pause == "emulated"
    assert mock.instruction == "unsupported"
    assert mock.emotion == "unsupported"
    assert mock.preset == "unsupported"
    assert mock.vocalization_laughter == "unsupported"
    assert mock.vocalization_giggle == "unsupported"
    assert mock.vocalization_sigh == "unsupported"
    assert mock.vocalization_hesitation == "unsupported"
    assert mock.vocalization_dramatic_pause == "unsupported"

    basic = manifest_for_provider("basic")
    assert basic.provider == "basic"
    assert basic.verification_status == "unverified"
    assert basic.text == "native"
    assert basic.voice == "native"
    assert basic.rate == "unsupported"
    assert basic.pause == "emulated"
    assert basic.emotion == "unsupported"
    assert basic.instruction == "unsupported"
    assert basic.vocalization_laughter == "unsupported"

    unknown = manifest_for_provider("totally-unknown", "model-x")
    assert unknown.provider == "totally-unknown"
    assert unknown.model == "model-x"
    assert unknown.rate == "unsupported"
    assert unknown.emotion == "unsupported"

    unavailable = unavailable_manifest("offline", "none")
    assert unavailable.rate == "unsupported"
    assert unavailable.emotion == "unsupported"
    assert unavailable.instruction == "unsupported"
    assert unavailable.preset == "unsupported"
    assert unavailable.text == "unsupported"
    assert unavailable.voice == "unsupported"


def test_manifest_from_capabilities_reflects_runtime_speech_contract() -> None:
    styled = manifest_from_capabilities(
        "openai",
        "tts-1",
        supports_language=True,
        supports_style=True,
        voices=("alloy",),
        supports_timing=False,
    )
    assert styled.verification_status == "unverified"
    assert styled.text == "native"
    assert styled.voice == "native"
    assert styled.language == "native"
    assert styled.instruction == "approximate"
    assert styled.emotion == "approximate"
    assert styled.emotion_intensity == "approximate"
    assert styled.segment_emotion == "approximate"
    assert styled.preset == "unsupported"
    assert styled.style == "approximate"
    assert styled.rate == "unsupported"
    assert styled.pitch == "unsupported"
    assert styled.volume == "unsupported"
    assert styled.breathiness == "unsupported"
    assert styled.pause == "emulated"
    assert styled.vocalization_laughter == "unsupported"
    assert styled.vocalization_dramatic_pause == "unsupported"

    preset = manifest_from_capabilities(
        "typecast",
        "ssfm-v31",
        supports_language=True,
        supports_style=True,
    )
    assert preset.preset == "approximate"
    assert preset.instruction == "unsupported"
    assert preset.style == "approximate"
    assert preset.emotion == "approximate"
    assert preset.emotion_intensity == "approximate"
    assert preset.segment_emotion == "approximate"
    assert preset.language == "native"

    explicit_preset = manifest_from_capabilities(
        "openai",
        "tts-1",
        supports_style=True,
        style_mode="preset",
    )
    assert explicit_preset.preset == "approximate"
    assert explicit_preset.instruction == "unsupported"
    assert explicit_preset.style == "approximate"
    assert (
        manifest_from_capabilities("typecast", "ssfm-v31", supports_style=False).style
        == "unsupported"
    )

    plain = manifest_from_capabilities(
        "plain",
        "",
        supports_language=False,
        supports_style=False,
        voices=(),
    )
    assert plain.language == "unsupported"
    assert plain.instruction == "unsupported"
    assert plain.style == "unsupported"
    assert plain.emotion == "unsupported"
    assert plain.emotion_intensity == "unsupported"
    assert plain.segment_emotion == "unsupported"
    assert plain.preset == "unsupported"
    assert plain.pause == "emulated"
    mock_styled = manifest_for_provider("mock", supports_style=True)
    assert mock_styled.instruction == "approximate"
    assert mock_styled.preset == "unsupported"
    assert mock_styled.style == "approximate"


def test_template_registry_exposes_three_immutable_templates() -> None:
    assert template_family(TEMPLATE_BASIC) == "basic"
    assert template_family(TEMPLATE_INSTRUCTION) == "instruction"
    assert template_family(TEMPLATE_PRESET) == "preset"
    assert template_family("instruction") == "instruction"
    assert get_template("basic") == TEMPLATE_BASIC
    assert get_template("instruction") == TEMPLATE_INSTRUCTION
    assert get_template("preset") == TEMPLATE_PRESET
    with pytest.raises(ValueError):
        get_template("free-form")
    with pytest.raises(ValueError):
        template_family("free-form")
    with pytest.raises(ValidationError):
        cast(Any, TEMPLATE_BASIC).family = "preset"


def test_instruction_template_compiles_with_digest_and_is_deterministic() -> None:
    ir = _ir(intent="comfort")
    compiler = SpeechCompiler()
    capabilities = manifest_from_capabilities(
        "mock",
        "mock-basic",
        supports_style=True,
        voices=("alloy",),
    )

    first = compiler.compile(
        ir,
        capabilities=capabilities,
        template=TEMPLATE_INSTRUCTION,
        voice="voice-1",
    )
    second = compiler.compile(
        ir,
        capabilities=capabilities,
        template=TEMPLATE_INSTRUCTION,
        voice="voice-1",
    )

    assert first.model_dump_json() == second.model_dump_json()
    assert first.compiled == first.speech
    assert first.warnings == first.losses.warnings
    assert first.speech.provider == "mock"
    assert first.speech.voice == "voice-1"
    assert first.speech.template_id == TEMPLATE_INSTRUCTION.template_id
    assert first.speech.template_family == "instruction"
    assert first.speech.ir_digest == _digest(ir)
    assert len(first.speech.ir_digest) == 64
    assert first.losses.features["text"] == "applied"
    assert first.losses.features["language"] == "omitted"
    assert first.losses.features["rate"] == "omitted"
    assert first.losses.features["pitch"] == "omitted"
    assert first.losses.features["volume"] == "omitted"
    assert first.losses.features["breathiness"] == "omitted"
    assert first.losses.features["pitch_variation"] == "omitted"
    assert first.losses.features["transition_smoothing"] == "omitted"
    assert first.losses.features["preserve_voice_identity"] == "omitted"
    assert first.losses.features["vocalization"] == "omitted"
    assert first.losses.features["emotion"] == "approximate"
    assert first.losses.features["instruction"] == "approximate"
    assert first.losses.features["style"] == "approximate"
    assert first.speech.instruction is not None
    assert "joy" in first.speech.instruction
    assert "gentle" in first.speech.instruction
    assert "reassuring" in first.speech.instruction
    assert "안녕하세요" not in first.speech.instruction
    speech_segment = next(s for s in ir.segments if s.type == "speech")
    assert speech_segment.emotion is not None
    assert (
        f"intensity={speech_segment.emotion.intensity:.2f}" in first.speech.instruction
    )
    assert f"intensity={ir.emotion.intensity:.2f}" not in first.speech.instruction
    compiled_text = "".join(
        segment.text or ""
        for segment in first.speech.segments
        if segment.type == "speech"
    )
    assert compiled_text == "안녕하세요."


def test_basic_template_reports_omitted_expression_features() -> None:
    ir = _ir(intent="comfort")
    result = SpeechCompiler().compile(
        ir,
        capabilities=manifest_for_provider("mock"),
        template=TEMPLATE_BASIC,
    )

    assert result.speech.template_family == "basic"
    assert result.speech.instruction is None
    assert result.speech.preset_style is None
    assert result.losses.features["text"] == "applied"
    assert result.losses.features["language"] == "omitted"
    assert result.losses.features["rate"] == "omitted"
    assert result.losses.features["pitch"] == "omitted"
    assert result.losses.features["volume"] == "omitted"
    assert result.losses.features["breathiness"] == "omitted"
    assert result.losses.features["pitch_variation"] == "omitted"
    assert result.losses.features["transition_smoothing"] == "omitted"
    assert result.losses.features["preserve_voice_identity"] == "omitted"
    assert result.losses.features["pause"] == "applied"
    assert result.losses.features["vocalization"] == "omitted"
    assert result.losses.features["emotion"] == "omitted"
    assert result.losses.features["emotion_intensity"] == "omitted"
    assert result.losses.features["style"] == "omitted"
    assert result.losses.features["instruction"] == "omitted"
    assert "feature_omitted:emotion" in result.losses.warnings
    assert "feature_omitted:style" in result.losses.warnings
    assert "feature_omitted:rate" in result.losses.warnings
    assert all(segment.style == () for segment in result.speech.segments)
    compiled_text = "".join(
        segment.text or ""
        for segment in result.speech.segments
        if segment.type == "speech"
    )
    assert compiled_text == "안녕하세요."


def test_preset_template_maps_emotion_to_verified_preset() -> None:
    ir = _ir()
    styled = manifest_from_capabilities(
        "typecast",
        "ssfm-v31",
        supports_language=True,
        supports_style=True,
        voices=("alloy",),
    )
    result = SpeechCompiler().compile(
        ir,
        capabilities=styled,
        template=TEMPLATE_PRESET,
    )
    assert result.speech.template_family == "preset"
    assert result.speech.preset_style == "happy"
    assert result.speech.instruction is None
    assert result.losses.features == {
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
    assert "feature_approximate:preset" in result.losses.warnings
    assert "feature_approximate:emotion" in result.losses.warnings

    instruction_only = manifest_from_capabilities(
        "mock",
        "mock-basic",
        supports_style=True,
        voices=("alloy",),
    )
    instruction_result = SpeechCompiler().compile(
        ir,
        capabilities=instruction_only,
        template=TEMPLATE_PRESET,
    )
    assert instruction_result.speech.preset_style is None
    assert instruction_result.losses.features["preset"] == "omitted"

    unsupported = SpeechCompiler().compile(
        ir,
        capabilities=manifest_for_provider("mock"),
        template=TEMPLATE_PRESET,
    )
    assert unsupported.speech.preset_style is None
    assert unsupported.losses.features["preset"] == "omitted"


def test_unavailable_capabilities_drop_optional_segments_and_report_losses() -> None:
    loud_profile = _profile(
        habits=VocalHabits(
            nonverbal_hesitation=0.0,
            laughter=1.0,
            sigh=0.0,
            dramatic_pauses=1.0,
        )
    )
    text = "첫 문장입니다. 두 번째 문장입니다."
    ir = _ir(profile=loud_profile, text=text)
    assert any(segment.type == "vocalization" for segment in ir.segments)
    assert any(segment.type == "pause" for segment in ir.segments)

    result = SpeechCompiler().compile(
        ir,
        capabilities=unavailable_manifest("offline", "none"),
        template=TEMPLATE_INSTRUCTION,
    )

    assert all(segment.type == "speech" for segment in result.speech.segments)
    assert set(result.losses.features.values()) <= {"applied", "approximate", "omitted"}
    assert result.losses.features["pause"] == "omitted"
    assert result.losses.features["vocalization"] == "omitted"
    assert result.losses.features["rate"] == "omitted"
    assert result.losses.features["pitch"] == "omitted"
    assert result.losses.features["volume"] == "omitted"
    assert result.losses.features["breathiness"] == "omitted"
    assert result.losses.features["instruction"] == "omitted"
    assert "feature_omitted:pause" in result.losses.warnings
    assert "feature_omitted:vocalization" in result.losses.warnings
    compiled_text = "".join(
        segment.text or ""
        for segment in result.speech.segments
        if segment.type == "speech"
    )
    assert compiled_text == text


def test_loss_report_never_contains_user_text_and_redacts_leaky_warnings() -> None:
    secret = "SECRET_USER_TEXT_123"
    ir = _ir(text=f"{secret} 안녕하세요.")
    result = SpeechCompiler().compile(
        ir,
        capabilities=unavailable_manifest("offline", "none"),
        template=TEMPLATE_BASIC,
        extra_warnings=(f"{secret} leaked", "profile_default_fallback"),
    )

    dumped = result.losses.model_dump_json()
    assert secret not in dumped
    assert "profile_default_fallback" in result.losses.warnings
    assert "warning_redacted" in result.losses.warnings


def test_malicious_tags_stay_verbatim_and_are_not_interpreted_as_control() -> None:
    text = "<speak><prosody rate='2'>[laughter]</prosody></speak>"
    ir = _ir(text=text, intent="comfort")
    result = SpeechCompiler().compile(
        ir,
        capabilities=manifest_from_capabilities(
            "mock",
            "mock-basic",
            supports_style=True,
            voices=("alloy",),
        ),
        template=TEMPLATE_INSTRUCTION,
    )

    speech_segments = [s for s in result.speech.segments if s.type == "speech"]
    assert len(speech_segments) == 1
    assert speech_segments[0].text == text
    assert speech_segments[0].style == (
        "warm",
        "expressive",
        "formal",
        "gentle",
        "reassuring",
    )
    assert not any(segment.type == "vocalization" for segment in result.speech.segments)
    assert result.speech.instruction is not None
    assert "<speak>" not in result.speech.instruction
    assert "[laughter]" not in result.speech.instruction


def test_non_transmittable_features_are_never_reported_applied() -> None:
    capabilities = CapabilityManifest(
        provider="claiming",
        model="m",
        verification_status="unverified",
        text="native",
        voice="native",
        rate="native",
        pitch="native",
        volume="native",
        breathiness="native",
        vocalization_laughter="native",
        pause="emulated",
        instruction="native",
        emotion="native",
        emotion_intensity="native",
        segment_emotion="native",
        preset="native",
    )
    loud = _profile(
        habits=VocalHabits(
            nonverbal_hesitation=0.0,
            laughter=1.0,
            sigh=0.0,
            dramatic_pauses=1.0,
        )
    )
    ir = _ir(
        profile=loud,
        text="첫 문장입니다. 두 번째 문장입니다.",
    )
    result = SpeechCompiler().compile(
        ir,
        capabilities=capabilities,
        template=TEMPLATE_INSTRUCTION,
    )
    for feature in (
        "rate",
        "pitch",
        "volume",
        "breathiness",
        "vocalization",
        "pitch_variation",
        "transition_smoothing",
        "preserve_voice_identity",
    ):
        assert result.losses.features[feature] == "omitted", feature
    assert result.losses.features["language"] == "omitted"
    for feature in (
        "emotion",
        "emotion_intensity",
        "style",
        "segment_emotion",
        "instruction",
    ):
        assert result.losses.features[feature] == "approximate", feature
    assert not any(segment.type == "vocalization" for segment in result.speech.segments)


def test_digest_changes_when_ir_changes() -> None:
    first = _ir(text="안녕하세요.")
    second = _ir(text="반갑습니다.")
    compiler = SpeechCompiler()
    mock = manifest_for_provider("mock")
    a = compiler.compile(first, capabilities=mock, template=TEMPLATE_BASIC)
    b = compiler.compile(second, capabilities=mock, template=TEMPLATE_BASIC)
    assert a.speech.ir_digest != b.speech.ir_digest
    assert a.speech.ir_digest == _digest(first)
    assert b.speech.ir_digest == _digest(second)


def test_voice_is_validated_and_copied() -> None:
    ir = _ir()
    compiler = SpeechCompiler()
    mock = manifest_for_provider("mock")
    result = compiler.compile(
        ir, capabilities=mock, template=TEMPLATE_BASIC, voice="  voice-1  "
    )
    assert result.speech.voice == "voice-1"
    for bad in ("", "   ", "bad\nvoice", "v" * 201):
        with pytest.raises(ValueError):
            compiler.compile(ir, capabilities=mock, template=TEMPLATE_BASIC, voice=bad)


def test_manifest_extension_fields_defaults_and_validation() -> None:
    manifest = CapabilityManifest(provider="p", model="m")
    assert manifest.region is None
    assert manifest.manifest_version == 1
    assert manifest.evidence == "unverified"
    assert manifest.languages == ()
    assert manifest.voices == ()
    assert manifest.feature_evidence == {}
    assert manifest.verified_at is None

    extended = CapabilityManifest(
        provider="p",
        model="m",
        region="us-east-1",
        manifest_version=2,
        evidence="measured",
        languages=("ko-KR", "en-US"),
        voices=("  alloy  ", "nova"),
        feature_evidence={"text": "documented", "rate": "measured"},
        verified_at=NOW,
    )
    assert extended.region == "us-east-1"
    assert extended.manifest_version == 2
    assert extended.evidence == "measured"
    assert extended.languages == ("ko-KR", "en-US")
    assert extended.voices == ("alloy", "nova")
    assert extended.feature_evidence == {"text": "documented", "rate": "measured"}
    assert extended.verified_at == NOW

    assert REGION_PATTERN.startswith("^")
    for bad_region in ("", "bad region", "-leading", "a" * 65, "한국"):
        with pytest.raises(ValidationError):
            CapabilityManifest(provider="p", region=bad_region)
    with pytest.raises(ValidationError):
        CapabilityManifest(provider="p", manifest_version=0)
    with pytest.raises(ValidationError):
        CapabilityManifest.model_validate({"provider": "p", "evidence": "guessed"})
    for bad_language in ("", "ko_KR", "k", "ko-KR\n"):
        with pytest.raises(ValidationError):
            CapabilityManifest(provider="p", languages=(bad_language,))
    for bad_voice in ("", "   ", "v" * 201, "bad\nvoice"):
        with pytest.raises(ValidationError):
            CapabilityManifest(provider="p", voices=(bad_voice,))
    with pytest.raises(ValidationError):
        CapabilityManifest(provider="p", feature_evidence={"unknown": "measured"})
    with pytest.raises(ValidationError):
        CapabilityManifest(provider="p", feature_evidence={"text": "guessed"})


def test_manifest_from_capabilities_preserves_voices_and_accepts_extensions() -> None:
    manifest = manifest_from_capabilities(
        "openai",
        "tts-1",
        supports_language=True,
        supports_style=True,
        voices=("alloy", "nova"),
        region="us-east-1",
        evidence="documented",
        languages=("en-US", "ko-KR"),
        manifest_version=3,
    )
    assert manifest.voices == ("alloy", "nova")
    assert manifest.region == "us-east-1"
    assert manifest.evidence == "documented"
    assert manifest.languages == ("en-US", "ko-KR")
    assert manifest.manifest_version == 3
    assert manifest.instruction == "approximate"
    assert manifest.pause == "emulated"

    defaults = manifest_from_capabilities("mock", "mock-basic", voices=("alloy",))
    assert defaults.voices == ("alloy",)
    assert defaults.region is None
    assert defaults.evidence == "unverified"
    assert defaults.languages == ()
    assert defaults.manifest_version == 1


def test_template_for_manifest_selects_instruction_preset_or_basic() -> None:
    for level in ("native", "emulated", "approximate"):
        assert (
            template_for_manifest(
                CapabilityManifest(
                    provider="p", instruction=level, preset="approximate"
                )
            )
            == TEMPLATE_INSTRUCTION
        )
    for level in ("native", "emulated", "approximate"):
        assert (
            template_for_manifest(
                CapabilityManifest(
                    provider="p", instruction="unsupported", preset=level
                )
            )
            == TEMPLATE_PRESET
        )
    assert (
        template_for_manifest(
            CapabilityManifest(
                provider="p",
                instruction="unknown",
                preset="unsupported",
            )
        )
        == TEMPLATE_BASIC
    )
    assert template_for_manifest(CapabilityManifest(provider="p")) == TEMPLATE_BASIC


def test_apply_dsp_policy_demotes_only_emulated_gated_features() -> None:
    assert DSP_GATED_FEATURES == ("rate", "pitch", "volume", "breathiness")
    manifest = CapabilityManifest(
        provider="p",
        model="m",
        rate="emulated",
        pitch="native",
        volume="approximate",
        breathiness="emulated",
        pause="emulated",
    )
    assert apply_dsp_policy(manifest, dsp_allowed=True) is manifest

    gated = apply_dsp_policy(manifest, dsp_allowed=False)
    assert gated is not manifest
    assert gated.rate == "unsupported"
    assert gated.pitch == "native"
    assert gated.volume == "approximate"
    assert gated.breathiness == "unsupported"
    assert gated.pause == "emulated"
    assert manifest.rate == "emulated"
    assert manifest.breathiness == "emulated"

    with pytest.raises(TypeError):
        apply_dsp_policy(cast(Any, "not-a-manifest"), dsp_allowed=False)
