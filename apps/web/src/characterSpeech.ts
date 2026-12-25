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
    disabled_vocalizations: profile.disabled_vocalizations,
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
