"""Deterministic capability resolver with binding and text fallback (CSI-05)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal
from uuid import UUID

from pydantic import Field

from pda_speech.base import SpeechModel
from pda_speech.capabilities import (
    DSP_GATED_FEATURES,
    CapabilityManifest,
    EvidenceStatus,
    apply_dsp_policy,
    template_for_manifest,
)
from pda_speech.compiler import CompilationResult, FeatureStatus, SpeechCompiler
from pda_speech.ir import SpeechIR
from pda_speech.profile import CharacterSpeechProfile, SpeechBinding

CapabilityKey = tuple[UUID | None, str]
CapabilityLookup = Mapping[CapabilityKey, CapabilityManifest]
BindingStatus = Literal["eligible", "ineligible", "failed"]
CombinationComponentName = Literal["provider", "model", "voice", "language", "region"]
CombinationStatus = Literal[
    "matched", "unknown", "mismatch", "unsupported", "unavailable"
]

_EVIDENCE_RANK: dict[EvidenceStatus, int] = {
    "measured": 0,
    "documented": 1,
    "unverified": 2,
}


class ResolutionFeature(SpeechModel):
    feature: str = Field(min_length=1, max_length=64)
    status: FeatureStatus
    required: bool = False


class CombinationComponent(SpeechModel):
    component: CombinationComponentName
    status: CombinationStatus
    code: str | None = None


class CombinationEvaluation(SpeechModel):
    compatible: bool
    evidence: EvidenceStatus = "unverified"
    components: tuple[CombinationComponent, ...] = ()
    failure: str | None = None


class BindingFailure(SpeechModel):
    code: str = Field(min_length=1, max_length=128)
    binding_index: int | None = Field(default=None, ge=0)
    provider_id: UUID | None = None
    model_id: str | None = None
    voice: str | None = None


class BindingEvaluation(SpeechModel):
    index: int = Field(ge=0)
    binding: SpeechBinding
    status: BindingStatus
    failure: str | None = None
    warnings: tuple[str, ...] = ()
    combination: CombinationEvaluation | None = None
    features: tuple[ResolutionFeature, ...] = ()
    compilation: CompilationResult | None = None

    @property
    def binding_index(self) -> int:
        return self.index


class ResolutionResult(SpeechModel):
    mapping_version: int = Field(ge=1)
    profile_version: int = Field(ge=0)
    character_id: str = Field(min_length=1, max_length=128)
    version_mismatch: bool = False
    selected_index: int | None = Field(default=None, ge=0)
    selected: SpeechBinding | None = None
    compilation: CompilationResult | None = None
    text_fallback: bool = False
    text_fallback_reason: str | None = None
    bindings: tuple[BindingEvaluation, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def evaluations(self) -> tuple[BindingEvaluation, ...]:
        return self.bindings

    @property
    def selected_binding(self) -> SpeechBinding | None:
        return self.selected

    @property
    def features(self) -> tuple[ResolutionFeature, ...]:
        if self.selected_index is None:
            return ()
        if not 0 <= self.selected_index < len(self.bindings):
            return ()
        return self.bindings[self.selected_index].features


def _worst_evidence(manifest: CapabilityManifest) -> EvidenceStatus:
    values: list[EvidenceStatus] = [
        manifest.evidence,
        *manifest.feature_evidence.values(),
    ]
    return max(values, key=lambda item: _EVIDENCE_RANK[item])


def _evaluate_combination(
    ir: SpeechIR,
    binding: SpeechBinding,
    manifest: CapabilityManifest,
) -> CombinationEvaluation:
    components: list[CombinationComponent] = []

    if manifest.text not in ("native", "emulated"):
        components.append(
            CombinationComponent(
                component="provider",
                status="unsupported",
                code="text_unsupported",
            )
        )
    else:
        components.append(CombinationComponent(component="provider", status="matched"))

    if binding.model_id and manifest.model and binding.model_id != manifest.model:
        components.append(
            CombinationComponent(
                component="model",
                status="mismatch",
                code="model_mismatch",
            )
        )
    else:
        components.append(CombinationComponent(component="model", status="matched"))

    if manifest.voice == "unknown":
        components.append(
            CombinationComponent(
                component="voice",
                status="unknown",
                code="combination_unknown:voice",
            )
        )
    elif binding.voice is not None and manifest.voice == "unsupported":
        components.append(
            CombinationComponent(
                component="voice",
                status="unsupported",
                code="voice_unsupported",
            )
        )
    elif (
        binding.voice is not None
        and manifest.voices
        and binding.voice not in manifest.voices
    ):
        components.append(
            CombinationComponent(
                component="voice",
                status="unavailable",
                code="voice_not_available",
            )
        )
    else:
        components.append(CombinationComponent(component="voice", status="matched"))

    if manifest.language == "unknown":
        components.append(
            CombinationComponent(
                component="language",
                status="unknown",
                code="combination_unknown:language",
            )
        )
    elif (
        binding.language is not None and binding.language.lower() != ir.language.lower()
    ):
        components.append(
            CombinationComponent(
                component="language",
                status="mismatch",
                code="language_mismatch",
            )
        )
    else:
        effective_language = (
            binding.language if binding.language is not None else ir.language
        )
        if manifest.languages and effective_language.lower() not in {
            listed.lower() for listed in manifest.languages
        }:
            components.append(
                CombinationComponent(
                    component="language",
                    status="unavailable",
                    code="language_not_listed",
                )
            )
        else:
            components.append(
                CombinationComponent(component="language", status="matched")
            )

    if binding.region is not None and manifest.region is None:
        components.append(
            CombinationComponent(
                component="region",
                status="unknown",
                code="combination_unknown:region",
            )
        )
    elif (
        binding.region is not None
        and manifest.region is not None
        and binding.region != manifest.region
    ):
        components.append(
            CombinationComponent(
                component="region",
                status="mismatch",
                code="region_mismatch",
            )
        )
    else:
        components.append(CombinationComponent(component="region", status="matched"))

    failure = next(
        (component.code for component in components if component.status != "matched"),
        None,
    )
    return CombinationEvaluation(
        compatible=failure is None,
        evidence=_worst_evidence(manifest),
        components=tuple(components),
        failure=failure,
    )


def _match_failure(
    binding: SpeechBinding,
    index: int,
    failures: tuple[BindingFailure, ...],
) -> BindingFailure | None:
    for failure in failures:
        if failure.binding_index is not None:
            if failure.binding_index == index:
                return failure
            continue
        failure_model = failure.model_id if failure.model_id is not None else ""
        if (
            binding.provider_id == failure.provider_id
            and binding.model_id == failure_model
            and binding.voice == failure.voice
        ):
            return failure
    return None


class CapabilityResolver:
    """Resolve an IR against character bindings, capabilities and failures."""

    def __init__(self, compiler: SpeechCompiler | None = None) -> None:
        self._compiler = compiler or SpeechCompiler()

    def _evaluate_binding(
        self,
        index: int,
        binding: SpeechBinding,
        ir: SpeechIR,
        profile: CharacterSpeechProfile,
        capabilities: CapabilityLookup,
        failures: tuple[BindingFailure, ...],
    ) -> BindingEvaluation:
        if binding.configuration_version != profile.version:
            return BindingEvaluation(
                index=index,
                binding=binding,
                status="ineligible",
                failure="binding_configuration_version_mismatch",
            )
        manifest = capabilities.get((binding.provider_id, binding.model_id))
        if manifest is None:
            return BindingEvaluation(
                index=index,
                binding=binding,
                status="ineligible",
                failure="manifest_missing",
            )
        if not isinstance(manifest, CapabilityManifest):
            raise TypeError("capabilities must map to CapabilityManifest")
        combination = _evaluate_combination(ir, binding, manifest)
        if not combination.compatible:
            return BindingEvaluation(
                index=index,
                binding=binding,
                status="ineligible",
                failure=combination.failure,
                combination=combination,
            )

        policy = apply_dsp_policy(manifest, dsp_allowed=profile.dsp_allowed)
        dsp_warnings: list[str] = []
        if not profile.dsp_allowed:
            for feature in DSP_GATED_FEATURES:
                if getattr(manifest, feature) == "emulated":
                    dsp_warnings.append(f"dsp_disabled:{feature}")
        template = template_for_manifest(policy)
        try:
            compilation = self._compiler.compile(
                ir,
                capabilities=policy,
                template=template,
                voice=binding.voice,
                extra_warnings=tuple(dsp_warnings),
            )
        except ValueError, TypeError:
            return BindingEvaluation(
                index=index,
                binding=binding,
                status="ineligible",
                failure="compile_failed",
                warnings=tuple(dsp_warnings),
                combination=combination,
            )

        required = set(profile.required_features)
        features = tuple(
            ResolutionFeature(
                feature=name,
                status=status,
                required=name in required,
            )
            for name, status in compilation.losses.features.items()
        )
        warnings = list(dsp_warnings)
        missing = [
            feature
            for feature in profile.required_features
            if compilation.losses.features.get(feature, "omitted") != "applied"
        ]
        for feature in missing:
            warnings.append(f"required_feature_unsatisfied:{feature}")
        if missing:
            return BindingEvaluation(
                index=index,
                binding=binding,
                status="ineligible",
                failure=f"required_feature_unsatisfied:{missing[0]}",
                warnings=tuple(warnings),
                combination=combination,
                features=features,
                compilation=compilation,
            )

        matched_failure = _match_failure(binding, index, failures)
        if matched_failure is not None:
            warnings.append(f"binding_failed:{matched_failure.code}")
            return BindingEvaluation(
                index=index,
                binding=binding,
                status="failed",
                failure=f"synthesis_failed:{matched_failure.code}",
                warnings=tuple(warnings),
                combination=combination,
                features=features,
                compilation=compilation,
            )

        return BindingEvaluation(
            index=index,
            binding=binding,
            status="eligible",
            warnings=tuple(warnings),
            combination=combination,
            features=features,
            compilation=compilation,
        )

    def resolve(
        self,
        ir: SpeechIR,
        profile: CharacterSpeechProfile,
        bindings: Sequence[SpeechBinding],
        capabilities: CapabilityLookup,
        *,
        failures: Sequence[BindingFailure] = (),
    ) -> ResolutionResult:
        if not isinstance(ir, SpeechIR):
            raise TypeError("ir must be a SpeechIR")
        if not isinstance(profile, CharacterSpeechProfile):
            raise TypeError("profile must be a CharacterSpeechProfile")
        if isinstance(bindings, (str, bytes)) or not isinstance(bindings, Sequence):
            raise TypeError("bindings must be a sequence of SpeechBinding")
        if not isinstance(capabilities, Mapping):
            raise TypeError("capabilities must be a capability lookup mapping")
        if isinstance(failures, (str, bytes)) or not isinstance(failures, Sequence):
            raise TypeError("failures must be a sequence of BindingFailure")
        if profile.character_id != ir.character_id:
            raise ValueError("profile character_id does not match speech IR")

        binding_tuple = tuple(bindings)
        failure_tuple = tuple(failures)
        for binding in binding_tuple:
            if not isinstance(binding, SpeechBinding):
                raise TypeError("bindings must contain SpeechBinding entries")
        for failure in failure_tuple:
            if not isinstance(failure, BindingFailure):
                raise TypeError("failures must contain BindingFailure entries")

        version_mismatch = profile.version != ir.profile_version
        evaluations = tuple(
            self._evaluate_binding(
                index,
                binding,
                ir,
                profile,
                capabilities,
                failure_tuple,
            )
            for index, binding in enumerate(binding_tuple)
        )

        selected_evaluation: BindingEvaluation | None = None
        if not version_mismatch:
            for evaluation in evaluations:
                if evaluation.status == "eligible":
                    selected_evaluation = evaluation
                    break

        if selected_evaluation is not None:
            selected_index: int | None = selected_evaluation.index
            selected: SpeechBinding | None = selected_evaluation.binding
            compilation: CompilationResult | None = selected_evaluation.compilation
            text_fallback = False
            text_fallback_reason: str | None = None
            warnings: tuple[str, ...] = ()
        elif version_mismatch:
            selected_index = None
            selected = None
            compilation = None
            text_fallback = True
            text_fallback_reason = "profile_version_mismatch"
            warnings = ("profile_version_mismatch",)
        else:
            selected_index = None
            selected = None
            compilation = None
            text_fallback = True
            if not binding_tuple:
                text_fallback_reason = "no_bindings"
            elif evaluations and all(
                evaluation.status == "failed" for evaluation in evaluations
            ):
                text_fallback_reason = "all_bindings_failed"
            else:
                text_fallback_reason = "no_eligible_binding"
            collected: list[str] = []
            for evaluation in evaluations:
                for warning in evaluation.warnings:
                    if warning not in collected:
                        collected.append(warning)
            warnings = tuple(collected)

        return ResolutionResult(
            mapping_version=ir.mapping_version,
            profile_version=profile.version,
            character_id=profile.character_id,
            version_mismatch=version_mismatch,
            selected_index=selected_index,
            selected=selected,
            compilation=compilation,
            text_fallback=text_fallback,
            text_fallback_reason=text_fallback_reason,
            bindings=evaluations,
            warnings=warnings,
        )
