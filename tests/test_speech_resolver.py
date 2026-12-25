"""Contract tests for capability resolution, fallback and text fallback (CSI-05)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from pda_emotion.canonical import CanonicalEmotion
from pda_speech import (
    BindingFailure,
    CapabilityManifest,
    CapabilityResolver,
    CharacterSpeechProfile,
    SpeechBinding,
    SpeechDirector,
    SpeechIR,
    VocalHabits,
    default_profile,
    manifest_for_provider,
)

NOW = datetime(2026, 12, 26, tzinfo=UTC)
CHARACTER_ID = UUID("00000000-0000-0000-0000-000000000048")
OTHER_CHARACTER_ID = UUID("00000000-0000-0000-0000-000000000049")
PROVIDER_ID = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
FALLBACK_PROVIDER_ID = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
UTTERANCE_ID = UUID("11111111-1111-1111-1111-111111111111")
GENERATION_ID = UUID("22222222-2222-2222-2222-222222222222")
QUIET_HABITS = VocalHabits(
    nonverbal_hesitation=0.0,
    laughter=0.0,
    sigh=0.0,
    dramatic_pauses=0.0,
)


def _profile(
    *,
    character_id: UUID = CHARACTER_ID,
    version: int = 1,
    **updates: object,
) -> CharacterSpeechProfile:
    base = default_profile(character_id, updated_at=NOW).model_copy(
        update={
            "version": version,
            "habits": QUIET_HABITS,
            "emotion_overrides": {},
        }
    )
    if not updates:
        return base
    payload = base.model_dump(mode="json")
    payload.update(updates)
    return CharacterSpeechProfile.model_validate(payload)


def _ir(
    *,
    profile: CharacterSpeechProfile | None = None,
    character_id: UUID = CHARACTER_ID,
    text: str = "안녕하세요.",
) -> SpeechIR:
    return SpeechDirector().direct(
        profile or _profile(),
        CanonicalEmotion(
            primary="joy",
            secondary=None,
            intensity=0.6,
            valence=0.6,
            arousal=0.4,
            dominance=0.5,
        ),
        text,
        1,
        character_id=character_id,
        utterance_id=UTTERANCE_ID,
        generation_id=GENERATION_ID,
    )


def _binding(
    *,
    role: str = "primary",
    provider_id: UUID | None = PROVIDER_ID,
    model_id: str = "mock-basic",
    voice: str | None = None,
    language: str | None = None,
    region: str | None = None,
    configuration_version: int = 1,
) -> SpeechBinding:
    return SpeechBinding.model_validate(
        {
            "role": role,
            "provider_id": provider_id,
            "model_id": model_id,
            "voice": voice,
            "language": language,
            "region": region,
            "configuration_version": configuration_version,
        }
    )


def _manifest(**updates: object) -> CapabilityManifest:
    base = manifest_for_provider("mock", "mock-basic")
    return base.model_copy(update=updates) if updates else base


def _capabilities(
    *,
    provider_id: UUID | None = PROVIDER_ID,
    model_id: str = "mock-basic",
    manifest: CapabilityManifest | None = None,
) -> dict[tuple[UUID | None, str], CapabilityManifest]:
    return {(provider_id, model_id): manifest or _manifest()}


def _resolve(
    *,
    ir: SpeechIR | None = None,
    profile: CharacterSpeechProfile | None = None,
    bindings: tuple[SpeechBinding, ...] | None = None,
    capabilities: dict[tuple[UUID | None, str], CapabilityManifest] | None = None,
    failures: tuple[BindingFailure, ...] = (),
    compiler: Any = None,
):
    return CapabilityResolver(compiler=compiler).resolve(
        ir or _ir(),
        profile or _profile(),
        (_binding(),) if bindings is None else bindings,
        _capabilities() if capabilities is None else capabilities,
        failures=failures,
    )


def test_resolver_selects_first_eligible_binding_without_warnings() -> None:
    binding = _binding()
    result = _resolve(bindings=(binding,))

    assert result.selected_index == 0
    assert result.selected == binding
    assert result.compilation is not None
    assert result.compilation.speech.provider == "mock"
    assert result.compilation.speech.model == "mock-basic"
    assert result.compilation.speech.template_family == "basic"
    assert result.text_fallback is False
    assert result.text_fallback_reason is None
    assert result.version_mismatch is False
    assert result.mapping_version == 1
    assert result.warnings == ()
    assert len(result.bindings) == 1
    evaluation = result.bindings[0]
    assert evaluation.status == "eligible"
    assert evaluation.failure is None
    assert evaluation.compilation == result.compilation
    assert evaluation.combination is not None
    assert evaluation.combination.compatible is True
    assert evaluation.combination.evidence == "unverified"


def test_resolver_rejects_character_mismatch() -> None:
    ir = _ir(profile=_profile(character_id=OTHER_CHARACTER_ID))
    with pytest.raises(ValueError):
        _resolve(ir=ir, profile=_profile(character_id=CHARACTER_ID))


def test_version_mismatch_forces_text_fallback_but_evaluates_candidates() -> None:
    ir = _ir(profile=_profile(version=1))
    profile = _profile(version=2)
    binding = _binding(configuration_version=2)
    result = _resolve(ir=ir, profile=profile, bindings=(binding,))

    assert result.version_mismatch is True
    assert result.text_fallback is True
    assert result.text_fallback_reason == "profile_version_mismatch"
    assert result.selected_index is None
    assert result.selected is None
    assert result.compilation is None
    assert "profile_version_mismatch" in result.warnings
    assert len(result.bindings) == 1
    assert result.bindings[0].status == "eligible"
    assert result.bindings[0].compilation is not None


def test_binding_configuration_version_mismatch_is_ineligible() -> None:
    result = _resolve(bindings=(_binding(configuration_version=0),))
    evaluation = result.bindings[0]
    assert evaluation.status == "ineligible"
    assert evaluation.failure == "binding_configuration_version_mismatch"
    assert evaluation.combination is None
    assert result.text_fallback is True
    assert result.text_fallback_reason == "no_eligible_binding"


def test_missing_manifest_is_ineligible() -> None:
    result = _resolve(capabilities={})
    evaluation = result.bindings[0]
    assert evaluation.status == "ineligible"
    assert evaluation.failure == "manifest_missing"
    assert result.selected is None
    assert result.text_fallback is True


@pytest.mark.parametrize("text_level", ["unknown", "unsupported", "approximate"])
def test_combination_text_must_be_native_or_emulated(text_level: str) -> None:
    result = _resolve(capabilities=_capabilities(manifest=_manifest(text=text_level)))
    evaluation = result.bindings[0]
    assert evaluation.status == "ineligible"
    assert evaluation.failure == "text_unsupported"
    assert evaluation.combination is not None
    provider = evaluation.combination.components[0]
    assert provider.component == "provider"
    assert provider.code == "text_unsupported"


def test_combination_model_mismatch_only_when_both_non_empty() -> None:
    mismatch = _resolve(
        bindings=(_binding(model_id="mock-basic"),),
        capabilities=_capabilities(
            model_id="mock-basic", manifest=_manifest(model="other-model")
        ),
    )
    assert mismatch.bindings[0].status == "ineligible"
    assert mismatch.bindings[0].failure == "model_mismatch"
    component = mismatch.bindings[0].combination
    assert component is not None
    model = next(item for item in component.components if item.component == "model")
    assert model.status == "mismatch"
    assert model.code == "model_mismatch"

    blank_manifest = _resolve(
        bindings=(_binding(model_id="mock-basic"),),
        capabilities=_capabilities(model_id="mock-basic", manifest=_manifest(model="")),
    )
    assert blank_manifest.bindings[0].status == "eligible"


def test_combination_unknown_voice_is_not_supported() -> None:
    result = _resolve(capabilities=_capabilities(manifest=_manifest(voice="unknown")))
    assert result.bindings[0].status == "ineligible"
    assert result.bindings[0].failure == "combination_unknown:voice"


def test_combination_voice_unsupported_and_not_available() -> None:
    unsupported = _resolve(
        bindings=(_binding(voice="voice-1"),),
        capabilities=_capabilities(manifest=_manifest(voice="unsupported")),
    )
    assert unsupported.bindings[0].failure == "voice_unsupported"

    not_listed = _resolve(
        bindings=(_binding(voice="voice-2"),),
        capabilities=_capabilities(
            manifest=_manifest(voice="native", voices=("voice-1",))
        ),
    )
    assert not_listed.bindings[0].failure == "voice_not_available"

    unspecified = _resolve(
        bindings=(_binding(voice=None),),
        capabilities=_capabilities(
            manifest=_manifest(voice="native", voices=("voice-1",))
        ),
    )
    assert unspecified.bindings[0].status == "eligible"


def test_combination_language_unknown_rejected_but_unsupported_allowed() -> None:
    unknown = _resolve(
        capabilities=_capabilities(manifest=_manifest(language="unknown"))
    )
    assert unknown.bindings[0].status == "ineligible"
    assert unknown.bindings[0].failure == "combination_unknown:language"

    unsupported = _resolve(
        capabilities=_capabilities(manifest=_manifest(language="unsupported"))
    )
    assert unsupported.bindings[0].status == "eligible"


def test_combination_language_mismatch_and_listing() -> None:
    mismatch = _resolve(
        bindings=(_binding(language="en-US"),),
        capabilities=_capabilities(manifest=_manifest(language="native")),
    )
    assert mismatch.bindings[0].failure == "language_mismatch"

    not_listed = _resolve(
        bindings=(_binding(language="ko-KR"),),
        capabilities=_capabilities(
            manifest=_manifest(language="native", languages=("en-US",))
        ),
    )
    assert not_listed.bindings[0].failure == "language_not_listed"

    case_insensitive = _resolve(
        bindings=(_binding(language="KO-kr"),),
        capabilities=_capabilities(
            manifest=_manifest(language="native", languages=("ko-KR",))
        ),
    )
    assert case_insensitive.bindings[0].status == "eligible"

    ir_language = _resolve(
        bindings=(_binding(language=None),),
        capabilities=_capabilities(
            manifest=_manifest(language="native", languages=("ko-kr",))
        ),
    )
    assert ir_language.bindings[0].status == "eligible"


def test_combination_region_unknown_mismatch_and_unconstrained() -> None:
    unknown = _resolve(
        bindings=(_binding(region="us-east-1"),),
        capabilities=_capabilities(manifest=_manifest(region=None)),
    )
    assert unknown.bindings[0].failure == "combination_unknown:region"

    mismatch = _resolve(
        bindings=(_binding(region="us-east-1"),),
        capabilities=_capabilities(manifest=_manifest(region="eu-west-1")),
    )
    assert mismatch.bindings[0].failure == "region_mismatch"

    unconstrained = _resolve(
        bindings=(_binding(region=None),),
        capabilities=_capabilities(manifest=_manifest(region="eu-west-1")),
    )
    assert unconstrained.bindings[0].status == "eligible"

    matched = _resolve(
        bindings=(_binding(region="us-east-1"),),
        capabilities=_capabilities(manifest=_manifest(region="us-east-1")),
    )
    assert matched.bindings[0].status == "eligible"


def test_combination_components_order_and_worst_evidence() -> None:
    manifest = _manifest(
        evidence="measured",
        feature_evidence={"text": "documented", "voice": "unverified"},
    )
    result = _resolve(capabilities=_capabilities(manifest=manifest))
    evaluation = result.bindings[0]
    assert evaluation.combination is not None
    assert tuple(
        component.component for component in evaluation.combination.components
    ) == ("provider", "model", "voice", "language", "region")
    assert evaluation.combination.evidence == "unverified"

    documented = _resolve(
        capabilities=_capabilities(
            manifest=_manifest(
                evidence="measured",
                feature_evidence={"text": "documented"},
            )
        )
    )
    assert documented.bindings[0].combination is not None
    assert documented.bindings[0].combination.evidence == "documented"

    measured = _resolve(
        capabilities=_capabilities(
            manifest=_manifest(
                evidence="measured",
                feature_evidence={"text": "measured"},
            )
        )
    )
    assert measured.bindings[0].combination is not None
    assert measured.bindings[0].combination.evidence == "measured"


def test_dsp_policy_warnings_when_disabled_and_silent_when_allowed() -> None:
    manifest = _manifest(rate="emulated", breathiness="emulated", pause="emulated")
    disabled = _resolve(
        capabilities=_capabilities(manifest=manifest),
    )
    assert disabled.selected is not None
    assert disabled.compilation is not None
    assert "dsp_disabled:rate" in disabled.compilation.warnings
    assert "dsp_disabled:breathiness" in disabled.compilation.warnings
    assert "dsp_disabled:pause" not in disabled.compilation.warnings
    assert disabled.compilation.losses.features["pause"] == "applied"

    allowed = _resolve(
        profile=_profile(dsp_allowed=True),
        capabilities=_capabilities(manifest=manifest),
    )
    assert allowed.compilation is not None
    assert not any(
        warning.startswith("dsp_disabled:") for warning in allowed.compilation.warnings
    )


def test_required_features_require_exact_applied_status() -> None:
    satisfied = _resolve(
        profile=_profile(required_features=("language",)),
        capabilities=_capabilities(manifest=_manifest(language="native")),
    )
    assert satisfied.bindings[0].status == "eligible"
    assert satisfied.text_fallback is False

    omitted = _resolve(
        profile=_profile(required_features=("emotion",)),
    )
    evaluation = omitted.bindings[0]
    assert evaluation.status == "ineligible"
    assert evaluation.failure == "required_feature_unsatisfied:emotion"
    assert "required_feature_unsatisfied:emotion" in evaluation.warnings
    assert omitted.text_fallback is True

    approximate = _resolve(
        profile=_profile(required_features=("emotion",)),
        capabilities=_capabilities(manifest=_manifest(instruction="approximate")),
    )
    assert approximate.bindings[0].status == "ineligible"
    assert approximate.bindings[0].failure == "required_feature_unsatisfied:emotion"

    multiple = _resolve(
        profile=_profile(required_features=("style", "language", "emotion")),
    )
    assert multiple.bindings[0].failure == ("required_feature_unsatisfied:language")
    assert multiple.bindings[0].warnings == (
        "required_feature_unsatisfied:language",
        "required_feature_unsatisfied:emotion",
        "required_feature_unsatisfied:style",
    )


@pytest.mark.parametrize("error", [ValueError("boom"), TypeError("boom")])
def test_compile_failure_marks_binding_ineligible(error: Exception) -> None:
    class FailingCompiler:
        def compile(self, *args: object, **kwargs: object) -> object:
            raise error

    result = _resolve(compiler=FailingCompiler())
    evaluation = result.bindings[0]
    assert evaluation.status == "ineligible"
    assert evaluation.failure == "compile_failed"
    assert evaluation.compilation is None
    assert result.text_fallback is True
    assert result.text_fallback_reason == "no_eligible_binding"


def test_failure_by_index_and_tuple_selects_fallback_binding() -> None:
    primary = _binding(provider_id=PROVIDER_ID, voice="voice-1")
    fallback = _binding(
        role="fallback",
        provider_id=FALLBACK_PROVIDER_ID,
        voice="voice-2",
    )
    capabilities = {
        **(_capabilities()),
        **(_capabilities(provider_id=FALLBACK_PROVIDER_ID)),
    }

    by_index = _resolve(
        bindings=(primary, fallback),
        capabilities=capabilities,
        failures=(BindingFailure(code="tts_timeout", binding_index=0),),
    )
    assert by_index.bindings[0].status == "failed"
    assert by_index.bindings[0].failure == "synthesis_failed:tts_timeout"
    assert "binding_failed:tts_timeout" in by_index.bindings[0].warnings
    assert by_index.bindings[1].status == "eligible"
    assert by_index.selected_index == 1
    assert by_index.selected == fallback
    assert by_index.text_fallback is False
    assert by_index.warnings == ()

    by_tuple = _resolve(
        bindings=(primary, fallback),
        capabilities=capabilities,
        failures=(
            BindingFailure(
                code="tts_network",
                provider_id=FALLBACK_PROVIDER_ID,
                model_id="mock-basic",
                voice="voice-2",
            ),
        ),
    )
    assert by_tuple.bindings[0].status == "eligible"
    assert by_tuple.bindings[1].status == "failed"
    assert by_tuple.bindings[1].failure == "synthesis_failed:tts_network"
    assert by_tuple.selected_index == 0

    index_priority = _resolve(
        bindings=(primary, fallback),
        capabilities=capabilities,
        failures=(
            BindingFailure(
                code="tts_network",
                binding_index=1,
                provider_id=PROVIDER_ID,
                model_id="mock-basic",
                voice="voice-1",
            ),
        ),
    )
    assert index_priority.bindings[0].status == "eligible"
    assert index_priority.bindings[1].status == "failed"

    all_failed = _resolve(
        bindings=(primary, fallback),
        capabilities=capabilities,
        failures=(
            BindingFailure(code="tts_timeout", binding_index=0),
            BindingFailure(code="tts_network", binding_index=1),
        ),
    )
    assert all_failed.text_fallback is True
    assert all_failed.text_fallback_reason == "all_bindings_failed"
    assert all_failed.selected is None
    assert all_failed.compilation is None
    assert "binding_failed:tts_timeout" in all_failed.warnings
    assert "binding_failed:tts_network" in all_failed.warnings


def test_text_fallback_reasons_for_empty_ineligible_and_mixed_bindings() -> None:
    empty = _resolve(bindings=())
    assert empty.text_fallback is True
    assert empty.text_fallback_reason == "no_bindings"
    assert empty.selected is None
    assert empty.warnings == ()

    ineligible = _resolve(bindings=(_binding(configuration_version=0),))
    assert ineligible.text_fallback_reason == "no_eligible_binding"

    mixed = _resolve(
        bindings=(
            _binding(configuration_version=0),
            _binding(role="fallback", provider_id=FALLBACK_PROVIDER_ID),
        ),
        capabilities={
            **(_capabilities()),
            **(_capabilities(provider_id=FALLBACK_PROVIDER_ID)),
        },
        failures=(BindingFailure(code="tts_timeout", binding_index=1),),
    )
    assert mixed.bindings[0].status == "ineligible"
    assert mixed.bindings[1].status == "failed"
    assert mixed.text_fallback is True
    assert mixed.text_fallback_reason == "no_eligible_binding"


def test_template_follows_manifest_and_mapping_version_is_reported() -> None:
    instruction = _resolve(
        capabilities=_capabilities(manifest=_manifest(instruction="approximate"))
    )
    assert instruction.compilation is not None
    assert instruction.compilation.speech.template_family == "instruction"

    preset = _resolve(
        capabilities=_capabilities(
            manifest=_manifest(instruction="unsupported", preset="approximate")
        )
    )
    assert preset.compilation is not None
    assert preset.compilation.speech.template_family == "preset"

    ir = _ir().model_copy(update={"mapping_version": 7})
    assert _resolve(ir=ir).mapping_version == 7


def test_primary_binding_without_provider_uses_none_capability_key() -> None:
    primary = _binding(role="primary", provider_id=None, model_id="")
    capabilities = {
        (None, ""): _manifest(model="", provider="mock"),
    }
    result = _resolve(bindings=(primary,), capabilities=capabilities)
    assert result.selected == primary
    assert result.bindings[0].status == "eligible"
    assert result.mapping_version == 1
