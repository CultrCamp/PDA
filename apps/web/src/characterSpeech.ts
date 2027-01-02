/**
 * Character speech profile and preview API (CSI-03, issue #46).
 * Types mirror the backend pydantic models 1:1.
 */

import { t } from "./i18n/store.ts";

export const DISABLED_VOCALIZATIONS = [
  "laughter",
  "giggle",
  "sigh",
  "hesitation",
  "dramatic_pause",
] as const;

export type VocalizationEvent = (typeof DISABLED_VOCALIZATIONS)[number];

export const VOCALIZATION_LABELS: Record<VocalizationEvent, string> = {
  get laughter() {
    return t("speech.vocalization.laughter");
  },
  get giggle() {
    return t("speech.vocalization.giggle");
  },
  get sigh() {
    return t("speech.vocalization.sigh");
  },
  get hesitation() {
    return t("speech.vocalization.hesitation");
  },
  get dramatic_pause() {
    return t("speech.vocalization.dramatic_pause");
  },
};

export const CANONICAL_EMOTION_LABELS = {
  get neutral() {
    return t("emotion.label.neutral");
  },
  get joy() {
    return t("emotion.label.joy");
  },
  get sadness() {
    return t("emotion.label.sadness");
  },
  get anger() {
    return t("emotion.label.anger");
  },
  get fear() {
    return t("emotion.label.fear");
  },
  get surprise() {
    return t("emotion.label.surprise");
  },
  get disgust() {
    return t("emotion.label.disgust");
  },
  get affection() {
    return t("emotion.label.affection");
  },
  get relief() {
    return t("emotion.label.relief");
  },
  get embarrassment() {
    return t("emotion.label.embarrassment");
  },
  get curiosity() {
    return t("emotion.label.curiosity");
  },
  get amusement() {
    return t("emotion.label.amusement");
  },
  get gratitude() {
    return t("emotion.label.gratitude");
  },
  get concern() {
    return t("emotion.label.concern");
  },
  get anticipation() {
    return t("emotion.label.anticipation");
  },
  get calm() {
    return t("emotion.label.calm");
  },
  get pride() {
    return t("emotion.label.pride");
  },
  get shyness() {
    return t("emotion.label.shyness");
  },
  get focus() {
    return t("emotion.label.focus");
  },
  get sleepiness() {
    return t("emotion.label.sleepiness");
  },
};

export type CanonicalEmotionLabel = keyof typeof CANONICAL_EMOTION_LABELS;

export const CANONICAL_EMOTION_KEYS = Object.keys(
  CANONICAL_EMOTION_LABELS,
) as CanonicalEmotionLabel[];

export const INTENT_LABELS = {
  get neutral() {
    return t("speech.intent.neutral");
  },
  get inform() {
    return t("speech.intent.inform");
  },
  get comfort() {
    return t("speech.intent.comfort");
  },
  get warn() {
    return t("speech.intent.warn");
  },
  get play() {
    return t("speech.intent.play");
  },
  get apologize() {
    return t("speech.intent.apologize");
  },
  get ask() {
    return t("speech.intent.ask");
  },
  get celebrate() {
    return t("speech.intent.celebrate");
  },
  get encourage() {
    return t("speech.intent.encourage");
  },
  get remind() {
    return t("speech.intent.remind");
  },
};

export type IntentLabel = keyof typeof INTENT_LABELS;

export const INTENT_KEYS = Object.keys(INTENT_LABELS) as IntentLabel[];

export const SITUATION_LABELS = {
  get normal() {
    return t("speech.situation.normal");
  },
  get warning() {
    return t("speech.situation.warning");
  },
  get sensitive() {
    return t("speech.situation.sensitive");
  },
  get celebration() {
    return t("speech.situation.celebration");
  },
};

export type SituationLabel = keyof typeof SITUATION_LABELS;

export const SITUATION_KEYS = Object.keys(SITUATION_LABELS) as SituationLabel[];

export const PREVIEW_CHUNK_BYTES = 8192;

export const EVIDENCE_STATUSES = [
  "documented",
  "measured",
  "unverified",
] as const;

export type EvidenceStatus = (typeof EVIDENCE_STATUSES)[number];

export const REQUIRED_FEATURES = [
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
] as const;

export type RequiredFeature = (typeof REQUIRED_FEATURES)[number];

export const REQUIRED_FEATURE_LABELS: Record<RequiredFeature, string> = {
  get language() {
    return t("speech.feature.language");
  },
  get rate() {
    return t("speech.feature.rate");
  },
  get pitch() {
    return t("speech.feature.pitch");
  },
  get volume() {
    return t("speech.feature.volume");
  },
  get breathiness() {
    return t("speech.feature.breathiness");
  },
  get pause() {
    return t("speech.feature.pause");
  },
  get vocalization() {
    return t("speech.feature.vocalization");
  },
  get emotion() {
    return t("speech.feature.emotion");
  },
  get emotion_intensity() {
    return t("speech.feature.emotion_intensity");
  },
  get style() {
    return t("speech.feature.style");
  },
  get segment_emotion() {
    return t("speech.feature.segment_emotion");
  },
};

export const SPEECH_FEATURE_LABELS: Record<string, string> = {
  get language() {
    return t("speech.feature.language");
  },
  get rate() {
    return t("speech.feature.rate");
  },
  get pitch() {
    return t("speech.feature.pitch");
  },
  get volume() {
    return t("speech.feature.volume");
  },
  get breathiness() {
    return t("speech.feature.breathiness");
  },
  get pause() {
    return t("speech.feature.pause");
  },
  get vocalization() {
    return t("speech.feature.vocalization");
  },
  get emotion() {
    return t("speech.feature.emotion");
  },
  get emotion_intensity() {
    return t("speech.feature.emotion_intensity");
  },
  get style() {
    return t("speech.feature.style");
  },
  get segment_emotion() {
    return t("speech.feature.segment_emotion");
  },
  get text() {
    return t("speech.feature.text");
  },
  get instruction() {
    return t("speech.feature.instruction");
  },
  get preset() {
    return t("speech.feature.preset");
  },
  get pitch_variation() {
    return t("speech.feature.pitch_variation");
  },
  get transition_smoothing() {
    return t("speech.feature.transition_smoothing");
  },
  get preserve_voice_identity() {
    return t("speech.feature.preserve_voice_identity");
  },
};

export function featureNameLabel(feature: string): string {
  return SPEECH_FEATURE_LABELS[feature] ?? t("speech.feature.fallback");
}

export type BindingRole = "primary" | "fallback";

export type CapabilityLevel =
  | "native"
  | "approximate"
  | "emulated"
  | "unsupported"
  | "unknown";

export type BindingStatus = "eligible" | "ineligible" | "failed";

export type CombinationStatus =
  | "matched"
  | "unknown"
  | "mismatch"
  | "unsupported"
  | "unavailable";

export type CombinationComponentName =
  | "provider"
  | "model"
  | "voice"
  | "language"
  | "region";

export type SpeechBinding = {
  role: BindingRole;
  provider_id: string | null;
  model_id: string;
  voice: string | null;
  language: string | null;
  region: string | null;
  configuration_version: number;
};

export type SpeechBindingUpdate = {
  provider_id: string;
  model_id: string;
  voice: string | null;
  language: string | null;
  region: string | null;
};

export type ResolutionFeature = {
  feature: string;
  status: FeatureStatus;
  required: boolean;
};

export type CombinationComponent = {
  component: CombinationComponentName;
  status: CombinationStatus;
  code: string | null;
};

export type CombinationEvaluation = {
  compatible: boolean;
  evidence: EvidenceStatus;
  components: CombinationComponent[];
  failure: string | null;
};

export type BindingFailure = {
  code: string;
  binding_index: number | null;
  provider_id: string | null;
  model_id: string | null;
  voice: string | null;
};

export type CompilationResult = {
  speech: CompiledSpeech;
  losses: LossReport;
};

export type BindingEvaluation = {
  index: number;
  binding: SpeechBinding;
  status: BindingStatus;
  failure: string | null;
  warnings: string[];
  combination: CombinationEvaluation | null;
  features: ResolutionFeature[];
  compilation: CompilationResult | null;
};

export type ResolutionResult = {
  mapping_version: number;
  profile_version: number;
  character_id: string;
  version_mismatch: boolean;
  selected_index: number | null;
  selected: SpeechBinding | null;
  compilation: CompilationResult | null;
  text_fallback: boolean;
  text_fallback_reason: string | null;
  bindings: BindingEvaluation[];
  warnings: string[];
};

export type SpeechUsageReport = {
  attempts: number;
  recorded: number;
  unrecorded: number;
  provider_id: string | null;
  provider_key: string | null;
  model: string | null;
  outcome: "succeeded" | "failed" | "text_fallback";
  error_code: string | null;
  latency_ms: number;
  measured: boolean;
};

export type SpeechErrorReport = {
  binding_index: number;
  role: BindingRole;
  provider_id: string | null;
  provider_key: string | null;
  model_id: string;
  voice: string | null;
  stage: "resolve" | "capabilities" | "synthesize";
  code: string;
};

export type ExpressionProfile = {
  expressiveness: number;
  warmth: number;
  playfulness: number;
  assertiveness: number;
  formality: number;
  emotional_restraint: number;
};

export type BaselineProsody = {
  language: string;
  speaking_rate: number;
  pitch_offset_semitones: number;
  pitch_variation: number;
  volume_gain_db: number;
  breathiness: number;
};

export type VocalHabits = {
  nonverbal_hesitation: number;
  laughter: number;
  sigh: number;
  dramatic_pauses: number;
};

export type ExpressionPolicy = {
  max_intensity: number;
  transition_smoothing: number;
  preserve_voice_identity: boolean;
};

export type EmotionOverride = {
  intensity_multiplier: number;
  speaking_rate_multiplier: number;
};

export type EmotionOverrides = Partial<
  Record<CanonicalEmotionLabel, EmotionOverride>
>;

export type CharacterSpeechProfile = {
  schema_version: "1.0";
  character_id: string;
  speech_config_id: string;
  voice_profile_id: string;
  version: number;
  expression: ExpressionProfile;
  baseline: BaselineProsody;
  habits: VocalHabits;
  expression_policy: ExpressionPolicy;
  emotion_overrides: EmotionOverrides;
  disabled_vocalizations: VocalizationEvent[];
  dsp_allowed: boolean;
  required_features: RequiredFeature[];
  fallback_bindings: SpeechBinding[];
  updated_at: string;
};

export type SpeechProfileUpdate = {
  expected_version: number;
  expression: ExpressionProfile;
  baseline: BaselineProsody;
  habits: VocalHabits;
  expression_policy: ExpressionPolicy;
  emotion_overrides: EmotionOverrides;
  disabled_vocalizations: VocalizationEvent[];
  dsp_allowed: boolean;
  required_features: RequiredFeature[];
  fallback_bindings: SpeechBindingUpdate[];
};

export type CanonicalEmotion = {
  registry_version: "1.0";
  primary: CanonicalEmotionLabel;
  secondary: CanonicalEmotionLabel | null;
  intensity: number;
  valence: number;
  arousal: number;
  dominance: number;
};

export type Delivery = {
  style: string[];
  rate: number;
  pitch_semitones: number;
  gain_db: number;
  breathiness: number;
  pitch_variation: number;
  transition_smoothing: number;
  preserve_voice_identity: boolean;
};

export type SegmentEmotion = {
  primary: CanonicalEmotionLabel;
  secondary: CanonicalEmotionLabel | null;
  intensity: number;
};

export type SpeechSegment = {
  id: string;
  type: "speech";
  text: string;
  emotion: SegmentEmotion | null;
};

export type PauseSegment = {
  id: string;
  type: "pause";
  duration_ms: number;
};

export type VocalizationSegment = {
  id: string;
  type: "vocalization";
  event: VocalizationEvent;
  intensity: number;
};

export type Segment = SpeechSegment | PauseSegment | VocalizationSegment;

export type SpeechIR = {
  schema_version: "1.0";
  utterance_id: string;
  generation_id: string;
  character_id: string;
  character_version: number;
  speech_config_id: string;
  profile_version: number;
  mapping_version: number;
  voice_profile_id: string;
  language: string;
  emotion: CanonicalEmotion;
  intent: IntentLabel;
  situation: SituationLabel;
  work_context: boolean;
  delivery: Delivery;
  segments: Segment[];
};

export type TemplateFamily = "basic" | "instruction" | "preset";

export type CompiledSpeechSegment = {
  id: string;
  type: "speech" | "pause" | "vocalization";
  text: string | null;
  duration_ms: number | null;
  event: VocalizationEvent | null;
  intensity: number | null;
  style: string[];
  emotion: SegmentEmotion | null;
};

export type CompiledSpeech = {
  schema_version: "1.0";
  template_id: string;
  template_family: TemplateFamily;
  provider: string;
  model: string;
  voice: string | null;
  ir_digest: string;
  language: string;
  delivery: Delivery;
  instruction: string | null;
  preset_style: string | null;
  segments: CompiledSpeechSegment[];
};

export type FeatureStatus = "applied" | "approximate" | "omitted";

export type LossReport = {
  features: Record<string, FeatureStatus>;
  warnings: string[];
};

export type SpeechPreviewAudio = {
  format: "pcm_s16le";
  sample_rate: number;
  duration_ms: number;
  data: string;
};

export type SpeechPreviewRequest = {
  text: string;
  intent?: IntentLabel | null;
  situation?: SituationLabel;
  work_context?: boolean;
  proposal?: Record<string, unknown> | null;
  expected_profile_version?: number | null;
};

export type SpeechPreviewResponse = {
  character_id: string;
  character_version: number;
  profile_version: number;
  mapping_version: number;
  emotion: CanonicalEmotion;
  intent: IntentLabel;
  situation: SituationLabel;
  work_context: boolean;
  ir: SpeechIR;
  compiled: CompiledSpeech;
  loss_report: LossReport;
  audio: SpeechPreviewAudio | null;
  text_fallback: boolean;
  resolution: ResolutionResult;
  usage: SpeechUsageReport;
  errors: SpeechErrorReport[];
};

/**
 * Build the PATCH body from a stored profile.
 * Converts `version` to `expected_version` and drops server-only fields.
 */
export function speechProfileUpdate(
  profile: CharacterSpeechProfile,
): SpeechProfileUpdate {
  return {
    expected_version: profile.version,
    expression: profile.expression,
    baseline: profile.baseline,
    habits: profile.habits,
    expression_policy: profile.expression_policy,
    emotion_overrides: profile.emotion_overrides,
    disabled_vocalizations: [...profile.disabled_vocalizations],
    dsp_allowed: profile.dsp_allowed,
    required_features: [...profile.required_features],
    fallback_bindings: profile.fallback_bindings.flatMap((binding) =>
      binding.provider_id === null
        ? []
        : [
            {
              provider_id: binding.provider_id,
              model_id: binding.model_id,
              voice: binding.voice,
              language: binding.language,
              region: binding.region,
            },
          ],
    ),
  };
}

/**
 * Split a base64 PCM s16le payload into even-byte chunks no larger than maxBytes.
 * Returns an empty array for empty, malformed, or odd-byte input.
 */
export function splitPcmChunks(
  dataBase64: string,
  maxBytes = PREVIEW_CHUNK_BYTES,
): string[] {
  if (typeof dataBase64 !== "string" || dataBase64.length === 0) return [];
  if (dataBase64.length % 4 !== 0) return [];
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(dataBase64)) return [];
  if (!Number.isFinite(maxBytes)) return [];
  const chunkBytes = Math.floor(maxBytes / 2) * 2;
  if (chunkBytes < 2) return [];
  let raw: string;
  try {
    raw = atob(dataBase64);
  } catch {
    return [];
  }
  if (raw.length === 0 || raw.length % 2 !== 0) return [];
  const chunks: string[] = [];
  for (let offset = 0; offset < raw.length; offset += chunkBytes) {
    const slice = raw.slice(offset, offset + chunkBytes);
    try {
      chunks.push(btoa(slice));
    } catch {
      return [];
    }
  }
  return chunks;
}

export function lossOutcomeLabel(outcome: FeatureStatus): string {
  if (outcome === "applied") return t("speech.loss.applied");
  if (outcome === "approximate") return t("speech.loss.approximate");
  return t("speech.loss.omitted");
}

export function resolutionOutcomeLabel(
  result: Pick<ResolutionResult, "version_mismatch" | "text_fallback">,
): string {
  if (result.version_mismatch) return t("speech.resolution.versionMismatch");
  if (result.text_fallback) return t("speech.resolution.textFallback");
  return t("speech.resolution.selected");
}

export function evidenceLabel(evidence: EvidenceStatus): string {
  if (evidence === "documented") return t("speech.evidence.documented");
  if (evidence === "measured") return t("speech.evidence.measured");
  return t("speech.evidence.unverified");
}

export function bindingRoleLabel(role: BindingRole): string {
  return role === "primary"
    ? t("speech.role.primary")
    : t("speech.role.fallback");
}

export function attemptStatusLabel(status: BindingStatus): string {
  if (status === "eligible") return t("speech.attempt.eligible");
  if (status === "failed") return t("speech.attempt.failed");
  return t("speech.attempt.ineligible");
}

export function combinationStatusLabel(
  status: CapabilityLevel | CombinationStatus,
): string {
  switch (status) {
    case "native":
      return t("speech.combination.native");
    case "approximate":
      return t("speech.combination.approximate");
    case "emulated":
      return t("speech.combination.emulated");
    case "unsupported":
      return t("speech.combination.unsupported");
    case "matched":
      return t("speech.combination.matched");
    case "mismatch":
      return t("speech.combination.mismatch");
    case "unavailable":
      return t("speech.combination.unavailable");
    default:
      return t("speech.combination.unknown");
  }
}

const COMPONENT_NAME_LABELS: Record<CombinationComponentName, string> = {
  get provider() {
    return t("speech.component.provider");
  },
  get model() {
    return t("speech.component.model");
  },
  get voice() {
    return t("speech.component.voice");
  },
  get language() {
    return t("speech.component.language");
  },
  get region() {
    return t("speech.component.region");
  },
};

export function componentNameLabel(
  name: CombinationComponent["component"],
): string {
  return COMPONENT_NAME_LABELS[name] ?? t("speech.component.fallback");
}

const USAGE_OUTCOME_LABELS: Record<SpeechUsageReport["outcome"], string> = {
  get succeeded() {
    return t("speech.usage.succeeded");
  },
  get failed() {
    return t("speech.usage.failed");
  },
  get text_fallback() {
    return t("speech.usage.textFallback");
  },
};

export function usageOutcomeLabel(
  outcome: SpeechUsageReport["outcome"],
): string {
  return USAGE_OUTCOME_LABELS[outcome] ?? t("speech.usage.fallback");
}

const ERROR_STAGE_LABELS: Record<SpeechErrorReport["stage"], string> = {
  get resolve() {
    return t("speech.stage.resolve");
  },
  get capabilities() {
    return t("speech.stage.capabilities");
  },
  get synthesize() {
    return t("speech.stage.synthesize");
  },
};

export function errorStageLabel(stage: SpeechErrorReport["stage"]): string {
  return ERROR_STAGE_LABELS[stage] ?? t("speech.stage.fallback");
}

const REASON_CODE_LABELS: Record<string, string> = {
  get no_bindings() {
    return t("speech.reason.no_bindings");
  },
  get all_bindings_failed() {
    return t("speech.reason.all_bindings_failed");
  },
  get no_eligible_binding() {
    return t("speech.reason.no_eligible_binding");
  },
  get profile_version_mismatch() {
    return t("speech.reason.profile_version_mismatch");
  },
  get binding_configuration_version_mismatch() {
    return t("speech.reason.binding_configuration_version_mismatch");
  },
  get manifest_missing() {
    return t("speech.reason.manifest_missing");
  },
  get text_unsupported() {
    return t("speech.reason.text_unsupported");
  },
  get model_mismatch() {
    return t("speech.reason.model_mismatch");
  },
  get voice_unsupported() {
    return t("speech.reason.voice_unsupported");
  },
  get voice_not_available() {
    return t("speech.reason.voice_not_available");
  },
  get language_mismatch() {
    return t("speech.reason.language_mismatch");
  },
  get language_not_listed() {
    return t("speech.reason.language_not_listed");
  },
  get region_mismatch() {
    return t("speech.reason.region_mismatch");
  },
  get compile_failed() {
    return t("speech.reason.compile_failed");
  },
  get tts_unavailable() {
    return t("speech.reason.tts_unavailable");
  },
  get tts_timeout() {
    return t("speech.reason.tts_timeout");
  },
  get tts_failed() {
    return t("speech.reason.tts_failed");
  },
  get tts_invalid_audio() {
    return t("speech.reason.tts_invalid_audio");
  },
  get tts_audio_limit() {
    return t("speech.reason.tts_audio_limit");
  },
  get tts_unsupported_option() {
    return t("speech.reason.tts_unsupported_option");
  },
  get tts_unsupported_format() {
    return t("speech.reason.tts_unsupported_format");
  },
  get tts_fallback() {
    return t("speech.reason.tts_fallback");
  },
  get emotion_label_conflict() {
    return t("speech.reason.emotion_label_conflict");
  },
  get proposal_ignored_fields() {
    return t("speech.reason.proposal_ignored_fields");
  },
  get proposal_invalid() {
    return t("speech.reason.proposal_invalid");
  },
  get style_ignored() {
    return t("speech.reason.style_ignored");
  },
};

export function reasonCodeLabel(code: string): string {
  const direct = REASON_CODE_LABELS[code];
  if (direct) return direct;
  const separator = code.indexOf(":");
  if (separator > 0) {
    const prefix = code.slice(0, separator);
    const detail = code.slice(separator + 1);
    switch (prefix) {
      case "combination_unknown":
        return t("speech.reason.combination_unknown", {
          component: componentNameLabel(detail as CombinationComponentName),
        });
      case "required_feature_unsatisfied":
        return t("speech.reason.required_feature_unsatisfied", {
          feature: featureNameLabel(detail),
        });
      case "synthesis_failed":
        return t("speech.reason.synthesis_failed", {
          reason: reasonCodeLabel(detail),
        });
      case "dsp_disabled":
        return t("speech.reason.dsp_disabled", {
          feature: featureNameLabel(detail),
        });
      case "binding_failed":
        return t("speech.reason.binding_failed", {
          reason: reasonCodeLabel(detail),
        });
      case "feature_applied":
        return t("speech.reason.feature_applied", {
          feature: featureNameLabel(detail),
        });
      case "feature_approximate":
        return t("speech.reason.feature_approximate", {
          feature: featureNameLabel(detail),
        });
      case "feature_omitted":
        return t("speech.reason.feature_omitted", {
          feature: featureNameLabel(detail),
        });
      case "proposal_invalid":
        return t("speech.reason.proposal_invalid");
      case "style_ignored":
        return t("speech.reason.style_ignored");
      default:
        break;
    }
  }
  return t("speech.reason.fallback");
}

async function requestSpeech<T>(
  path: string,
  options?: RequestInit,
  timeoutMs?: number,
): Promise<T> {
  const { chatRequest } = await import("./chat");
  return chatRequest<T>(path, options, timeoutMs);
}

export async function readSpeechProfile(
  characterId: string,
): Promise<CharacterSpeechProfile> {
  return requestSpeech<CharacterSpeechProfile>(
    `/characters/${encodeURIComponent(characterId)}/speech`,
  );
}

export async function saveSpeechProfile(
  characterId: string,
  update: SpeechProfileUpdate,
): Promise<CharacterSpeechProfile> {
  return requestSpeech<CharacterSpeechProfile>(
    `/characters/${encodeURIComponent(characterId)}/speech`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(update),
    },
  );
}

export async function previewSpeech(
  characterId: string,
  input: SpeechPreviewRequest,
): Promise<SpeechPreviewResponse> {
  return requestSpeech<SpeechPreviewResponse>(
    `/characters/${encodeURIComponent(characterId)}/speech/preview`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    },
    30000,
  );
}
