import type { AvatarMotionState } from "@pda/live2d-adapter";
import type { VoiceChunkMeta } from "./voicePlayer.ts";

export type SpeechTimingSource = "native" | "estimated";

export type SpeechFeatureStatus = "applied" | "approximate" | "omitted";

export type LossReport = {
  features: Record<string, SpeechFeatureStatus>;
  warnings: string[];
};

export type SpeechPlanAudio = {
  encoding: string;
  format: string;
  sample_rate: number;
  channels: number;
};

export type SpeechPlanSegment = {
  expression: string;
  motion: AvatarMotionState;
  intensity: number;
  emotion: string;
  duration_ms: number;
};

export type SpeechPlanPayload = {
  character_id: string;
  character_version: number;
  speech_config_id: string | null;
  profile_version: number;
  mapping_version: number;
  voice_profile_id: string | null;
  generation_id: string;
  utterance_id: string;
  segment_id: string;
  segment_index: number;
  plan: SpeechPlanSegment;
  loss_report: LossReport | null;
  timing_source: SpeechTimingSource;
  audio: SpeechPlanAudio;
};

const VALID_EXPRESSIONS: ReadonlySet<string> = new Set([
  "neutral",
  "happy",
  "focused",
  "amused",
  "sleepy",
  "shy",
  "surprised",
  "smug",
]);

const VALID_MOTIONS: ReadonlySet<string> = new Set([
  "idle",
  "listening",
  "thinking",
  "speaking",
  "working",
  "error",
]);

const CANONICAL_EMOTIONS: ReadonlySet<string> = new Set([
  "neutral",
  "joy",
  "sadness",
  "anger",
  "fear",
  "surprise",
  "disgust",
  "affection",
  "relief",
  "embarrassment",
  "curiosity",
  "amusement",
  "gratitude",
  "concern",
  "anticipation",
  "calm",
  "pride",
  "shyness",
  "focus",
  "sleepiness",
]);

/** Live2D expression -> canonical emotion (mirrors pda_emotion.canonical). */
const EXPRESSION_TO_CANONICAL: Readonly<Record<string, string>> = {
  neutral: "neutral",
  happy: "joy",
  focused: "focus",
  amused: "amusement",
  sleepy: "sleepiness",
  shy: "shyness",
  surprised: "surprise",
  smug: "pride",
};

/** Canonical emotion -> default Live2D basic expression preset. */
const EMOTION_TO_EXPRESSION: Readonly<Record<string, string>> = {
  neutral: "neutral",
  joy: "happy",
  sadness: "neutral",
  anger: "neutral",
  fear: "neutral",
  surprise: "surprised",
  disgust: "neutral",
  affection: "happy",
  relief: "happy",
  embarrassment: "shy",
  curiosity: "focused",
  amusement: "amused",
  gratitude: "happy",
  concern: "neutral",
  anticipation: "focused",
  calm: "neutral",
  pride: "smug",
  shyness: "shy",
  focus: "focused",
  sleepiness: "sleepy",
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function integerAtLeast(value: unknown, min: number): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= min ? value : null;
}

function parseOptionalId(value: unknown): { ok: true; value: string | null } | { ok: false } {
  if (value === null) return { ok: true, value: null };
  if (typeof value === "string" && value.length > 0) return { ok: true, value };
  return { ok: false };
}

function parseLossReport(value: unknown): LossReport | null {
  if (!isRecord(value)) return null;
  const features: Record<string, SpeechFeatureStatus> = {};
  if (isRecord(value.features)) {
    for (const [key, raw] of Object.entries(value.features)) {
      if (key.length === 0 || key.length > 128) continue;
      if (raw === "applied" || raw === "approximate" || raw === "omitted") {
        features[key] = raw;
      }
    }
  }
  const warnings: string[] = [];
  if (Array.isArray(value.warnings)) {
    for (const raw of value.warnings) {
      if (typeof raw === "string" && raw.length > 0 && warnings.length < 64) {
        warnings.push(raw);
      }
    }
  }
  return { features, warnings };
}

function parseAudio(value: unknown): SpeechPlanAudio | null {
  if (!isRecord(value)) return null;
  const encodingRaw = nonEmptyString(value.encoding);
  const formatRaw = nonEmptyString(value.format);
  const encoding = encodingRaw ?? formatRaw;
  const format = formatRaw ?? encodingRaw;
  if (!encoding || !format) return null;
  const sampleRate = integerAtLeast(value.sample_rate, 1);
  const channels = integerAtLeast(value.channels, 1);
  if (sampleRate === null || channels === null) return null;
  if (sampleRate > 192000 || channels > 8) return null;
  return { encoding, format, sample_rate: sampleRate, channels };
}

function parseSegment(value: unknown): SpeechPlanSegment | null {
  if (!isRecord(value)) return null;
  const rawExpression = typeof value.expression === "string" ? value.expression : "";
  const rawEmotion = typeof value.emotion === "string" ? value.emotion : "";
  const emotion = CANONICAL_EMOTIONS.has(rawEmotion)
    ? rawEmotion
    : (EXPRESSION_TO_CANONICAL[rawExpression] ?? "neutral");
  const expression = VALID_EXPRESSIONS.has(rawExpression)
    ? rawExpression
    : (EMOTION_TO_EXPRESSION[emotion] ?? "neutral");
  const rawMotion = typeof value.motion === "string" ? value.motion : "";
  const motion: AvatarMotionState = VALID_MOTIONS.has(rawMotion)
    ? (rawMotion as AvatarMotionState)
    : "idle";
  const intensityRaw = value.intensity;
  const intensity =
    typeof intensityRaw === "number" && Number.isFinite(intensityRaw)
      ? Math.max(0, Math.min(1, intensityRaw))
      : 0;
  const durationRaw = value.duration_ms;
  if (typeof durationRaw !== "number" || !Number.isFinite(durationRaw) || durationRaw < 0) {
    return null;
  }
  return {
    expression,
    motion,
    intensity,
    emotion,
    duration_ms: Math.round(durationRaw),
  };
}

/** Validates a server `voice.plan` payload; returns null for malformed data. */
export function parseSpeechPlan(payload: unknown): SpeechPlanPayload | null {
  if (!isRecord(payload)) return null;
  const characterId = nonEmptyString(payload.character_id);
  // The default identity profile reports version 0 when no character is active.
  const characterVersion = integerAtLeast(payload.character_version, 0);
  const speechConfigId = parseOptionalId(payload.speech_config_id);
  const profileVersion = integerAtLeast(payload.profile_version, 0);
  const mappingVersion = integerAtLeast(payload.mapping_version, 1);
  const voiceProfileId = parseOptionalId(payload.voice_profile_id);
  const generationId = nonEmptyString(payload.generation_id);
  const utteranceId = nonEmptyString(payload.utterance_id);
  const segmentId = nonEmptyString(payload.segment_id);
  const segmentIndex = integerAtLeast(payload.segment_index, 0);
  const segment = parseSegment(payload.plan);
  const audio = parseAudio(payload.audio);
  const timingRaw = payload.timing_source;
  const timingSource: SpeechTimingSource | null =
    timingRaw === "native" || timingRaw === "estimated" ? timingRaw : null;
  if (
    characterId === null ||
    characterVersion === null ||
    !speechConfigId.ok ||
    profileVersion === null ||
    mappingVersion === null ||
    !voiceProfileId.ok ||
    generationId === null ||
    utteranceId === null ||
    segmentId === null ||
    segmentIndex === null ||
    segment === null ||
    audio === null ||
    timingSource === null
  ) {
    return null;
  }
  const lossReport = payload.loss_report === undefined || payload.loss_report === null
    ? null
    : parseLossReport(payload.loss_report);
  return {
    character_id: characterId,
    character_version: characterVersion,
    speech_config_id: speechConfigId.value,
    profile_version: profileVersion,
    mapping_version: mappingVersion,
    voice_profile_id: voiceProfileId.value,
    generation_id: generationId,
    utterance_id: utteranceId,
    segment_id: segmentId,
    segment_index: segmentIndex,
    plan: segment,
    loss_report: lossReport,
    timing_source: timingSource,
    audio,
  };
}

/** Extracts optional phrase metadata attached to a `speech.chunk` payload. */
export function speechChunkMeta(payload: Record<string, unknown>): VoiceChunkMeta | null {
  if (!isRecord(payload)) return null;
  const nested = isRecord(payload.meta) ? payload.meta : null;
  const read = (snake: string, camel: string): unknown =>
    nested?.[snake] ?? nested?.[camel] ?? payload[snake] ?? payload[camel];

  const generationId = nonEmptyString(read("generation_id", "generationId"));
  const utteranceId = nonEmptyString(read("utterance_id", "utteranceId"));
  const segmentId = nonEmptyString(read("segment_id", "segmentId"));
  const segmentIndexRaw = read("segment_index", "segmentIndex");
  const segmentIndex =
    typeof segmentIndexRaw === "number" && Number.isInteger(segmentIndexRaw) && segmentIndexRaw >= 0
      ? segmentIndexRaw
      : undefined;
  const timingRaw = read("timing_source", "timingSource");
  const timingSource: SpeechTimingSource | undefined =
    timingRaw === "native" || timingRaw === "estimated" ? timingRaw : undefined;

  const meta: VoiceChunkMeta = {};
  if (generationId) meta.generationId = generationId;
  if (utteranceId) meta.utteranceId = utteranceId;
  if (segmentId) meta.segmentId = segmentId;
  if (segmentIndex !== undefined) meta.segmentIndex = segmentIndex;
  if (timingSource) meta.timingSource = timingSource;
  return Object.keys(meta).length > 0 ? meta : null;
}
