/**
 * Character speech profile and preview API (CSI-03, issue #46).
 * Types mirror the backend pydantic models 1:1.
 */

export const DISABLED_VOCALIZATIONS = [
  "laughter",
  "giggle",
  "sigh",
  "hesitation",
  "dramatic_pause",
] as const;

export type VocalizationEvent = (typeof DISABLED_VOCALIZATIONS)[number];

export const VOCALIZATION_LABELS: Record<VocalizationEvent, string> = {
  laughter: "웃음",
  giggle: "킥킥거림",
  sigh: "한숨",
  hesitation: "머뭇거림",
  dramatic_pause: "극적 멈춤",
};

export const CANONICAL_EMOTION_LABELS = {
  neutral: "중립",
  joy: "기쁨",
  sadness: "슬픔",
  anger: "분노",
  fear: "두려움",
  surprise: "놀람",
  disgust: "혐오",
  affection: "애정",
  relief: "안도",
  embarrassment: "당황",
  curiosity: "호기심",
  amusement: "재미",
  gratitude: "감사",
  concern: "걱정",
  anticipation: "기대",
  calm: "차분함",
  pride: "자부심",
  shyness: "수줍음",
  focus: "집중",
  sleepiness: "졸림",
} as const;

export type CanonicalEmotionLabel = keyof typeof CANONICAL_EMOTION_LABELS;

export const CANONICAL_EMOTION_KEYS = Object.keys(
  CANONICAL_EMOTION_LABELS,
) as CanonicalEmotionLabel[];

export const INTENT_LABELS = {
  neutral: "중립",
  inform: "안내",
  comfort: "위로",
  warn: "경고",
  play: "장난",
  apologize: "사과",
  ask: "질문",
  celebrate: "축하",
  encourage: "격려",
  remind: "상기",
} as const;

export type IntentLabel = keyof typeof INTENT_LABELS;

export const INTENT_KEYS = Object.keys(INTENT_LABELS) as IntentLabel[];

export const SITUATION_LABELS = {
  normal: "일반",
  warning: "경고",
  sensitive: "민감",
  celebration: "축하",
} as const;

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
  language: "언어",
  rate: "말하기 속도",
  pitch: "피치",
  volume: "볼륨",
  breathiness: "숨결",
  pause: "멈춤",
  vocalization: "비언어 발성",
  emotion: "감정",
  emotion_intensity: "감정 강도",
  style: "말하기 스타일",
  segment_emotion: "구간 감정",
};

export const SPEECH_FEATURE_LABELS: Record<string, string> = {
  ...REQUIRED_FEATURE_LABELS,
  text: "문장",
  instruction: "지시",
  preset: "프리셋",
  pitch_variation: "피치 변화",
  transition_smoothing: "전환 완화",
  preserve_voice_identity: "음색 보존",
};

export function featureNameLabel(feature: string): string {
  return SPEECH_FEATURE_LABELS[feature] ?? "표현";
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
  if (outcome === "applied") return "적용";
  if (outcome === "approximate") return "근사";
  return "생략";
}

export function resolutionOutcomeLabel(
  result: Pick<ResolutionResult, "version_mismatch" | "text_fallback">,
): string {
  if (result.version_mismatch) return "프로필 버전 불일치 · 텍스트 대체";
  if (result.text_fallback) return "텍스트 대체";
  return "선택된 바인딩 사용";
}

export function evidenceLabel(evidence: EvidenceStatus): string {
  if (evidence === "documented") return "문서 근거";
  if (evidence === "measured") return "실측";
  return "미확인";
}

export function bindingRoleLabel(role: BindingRole): string {
  return role === "primary" ? "주 바인딩" : "대체 바인딩";
}

export function attemptStatusLabel(status: BindingStatus): string {
  if (status === "eligible") return "사용 가능";
  if (status === "failed") return "시도 실패";
  return "제외";
}

export function combinationStatusLabel(
  status: CapabilityLevel | CombinationStatus,
): string {
  switch (status) {
    case "native":
      return "지원";
    case "approximate":
      return "근사";
    case "emulated":
      return "에뮬레이션";
    case "unsupported":
      return "미지원";
    case "matched":
      return "일치";
    case "mismatch":
      return "불일치";
    case "unavailable":
      return "사용 불가";
    default:
      return "미확인";
  }
}

const COMPONENT_NAME_LABELS: Record<CombinationComponentName, string> = {
  provider: "제공자",
  model: "모델",
  voice: "음성",
  language: "언어",
  region: "리전",
};

export function componentNameLabel(
  name: CombinationComponent["component"],
): string {
  return COMPONENT_NAME_LABELS[name] ?? "항목";
}

const USAGE_OUTCOME_LABELS: Record<SpeechUsageReport["outcome"], string> = {
  succeeded: "성공",
  failed: "실패",
  text_fallback: "텍스트 대체",
};

export function usageOutcomeLabel(
  outcome: SpeechUsageReport["outcome"],
): string {
  return USAGE_OUTCOME_LABELS[outcome] ?? "처리 불가";
}

const ERROR_STAGE_LABELS: Record<SpeechErrorReport["stage"], string> = {
  resolve: "해석",
  capabilities: "기능 확인",
  synthesize: "합성",
};

export function errorStageLabel(stage: SpeechErrorReport["stage"]): string {
  return ERROR_STAGE_LABELS[stage] ?? "처리 불가";
}

const REASON_CODE_LABELS: Record<string, string> = {
  no_bindings: "설정된 바인딩 없음",
  all_bindings_failed: "모든 바인딩 시도 실패",
  no_eligible_binding: "사용 가능한 바인딩 없음",
  profile_version_mismatch: "프로필 버전 불일치",
  binding_configuration_version_mismatch: "바인딩 설정 버전 불일치",
  manifest_missing: "기능 정보 없음",
  text_unsupported: "텍스트 합성 미지원",
  model_mismatch: "모델 불일치",
  voice_unsupported: "음성 미지원",
  voice_not_available: "사용할 수 없는 음성",
  language_mismatch: "언어 불일치",
  language_not_listed: "지원 목록에 없는 언어",
  region_mismatch: "리전 불일치",
  compile_failed: "컴파일 실패",
  tts_unavailable: "음성 합성 사용 불가",
  tts_timeout: "음성 합성 시간 초과",
  tts_failed: "음성 합성 실패",
  tts_invalid_audio: "음성 데이터 오류",
  tts_audio_limit: "음성 길이 제한 초과",
  tts_unsupported_option: "지원하지 않는 옵션",
  tts_unsupported_format: "지원하지 않는 음성 형식",
  tts_fallback: "텍스트 대체",
  emotion_label_conflict: "감정 표현 충돌",
  proposal_ignored_fields: "반영하지 않은 제안 항목",
  proposal_invalid: "잘못된 제안",
  style_ignored: "무시한 스타일",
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
        return `${componentNameLabel(detail as CombinationComponentName)} 확인 필요`;
      case "required_feature_unsatisfied":
        return `필수 표현 미충족: ${featureNameLabel(detail)}`;
      case "synthesis_failed":
        return `합성 실패: ${REASON_CODE_LABELS[detail] ?? "처리 불가"}`;
      case "dsp_disabled":
        return `후처리 DSP 꺼짐: ${featureNameLabel(detail)}`;
      case "binding_failed":
        return `바인딩 실패: ${REASON_CODE_LABELS[detail] ?? "처리 불가"}`;
      case "feature_applied":
        return `적용: ${featureNameLabel(detail)}`;
      case "feature_approximate":
        return `근사: ${featureNameLabel(detail)}`;
      case "feature_omitted":
        return `생략: ${featureNameLabel(detail)}`;
      case "proposal_invalid":
        return "잘못된 제안";
      case "style_ignored":
        return "무시한 스타일";
      default:
        break;
    }
  }
  return "처리 불가";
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
