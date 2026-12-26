import type { AvatarMotionState } from "@pda/live2d-adapter";

export const DEFAULT_EXPRESSION_INTENSITY = 0.7;
export const EXPRESSION_INTENSITY_STORAGE_KEY = "pda:expression-intensity";
export const EXPRESSION_PREF_EVENT = "pda:expression-preferences";

export type EmotionState = {
  valence: number;
  arousal: number;
  dominance: number;
  energy: number;
};

export type RelationshipState = {
  affection: number;
  familiarity: number;
};

export type ExpressionPlan = {
  expression: string;
  intensity: number;
  motion: AvatarMotionState;
  gaze: { x: number; y: number };
  idle: "calm" | "attentive" | "relaxed";
  voice_style: string;
};

export type EmotionSnapshot = {
  persona_id: string;
  emotion: EmotionState;
  relationship: RelationshipState;
  expression: ExpressionPlan;
  expression_intensity: number;
  version: number;
  updated_at: string;
};

export const DEFAULT_EXPRESSION_PLAN: ExpressionPlan = {
  expression: "neutral",
  intensity: 0,
  motion: "idle",
  gaze: { x: 0, y: 0 },
  idle: "calm",
  voice_style: "normal",
};

export const DEFAULT_EMOTION_SNAPSHOT: EmotionSnapshot = {
  persona_id: "",
  emotion: { valence: 0, arousal: 0.35, dominance: 0.5, energy: 0.5 },
  relationship: { affection: 0.4, familiarity: 0.25 },
  expression: DEFAULT_EXPRESSION_PLAN,
  expression_intensity: DEFAULT_EXPRESSION_INTENSITY,
  version: 0,
  updated_at: "1970-01-01T00:00:00Z",
};

export function parseExpressionIntensity(
  value: unknown,
  fallback = DEFAULT_EXPRESSION_INTENSITY,
): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return fallback;
  return Math.max(0, Math.min(1, value));
}

export function effectiveExpressionIntensity(
  plan: ExpressionPlan,
  setting: number,
): number {
  const value = plan.intensity * parseExpressionIntensity(setting, 1);
  return Math.round(Math.max(0, Math.min(1, value)) * 10000) / 10000;
}

export function reduceExpressionPlan(
  plan: ExpressionPlan,
  capabilities: { voiceAvailable: boolean; motionAvailable: boolean },
): ExpressionPlan {
  let intensity = parseExpressionIntensity(plan.intensity, 0);
  let voiceStyle = plan.voice_style;
  let motion = plan.motion;
  let gaze = plan.gaze;
  let idle = plan.idle;
  if (!capabilities.voiceAvailable) {
    voiceStyle = "normal";
    intensity *= 0.8;
  }
  if (!capabilities.motionAvailable) {
    motion = "idle";
    gaze = { x: 0, y: 0 };
    idle = "calm";
    intensity *= 0.7;
  }
  return {
    ...plan,
    intensity: Math.round(Math.max(0, Math.min(1, intensity)) * 10000) / 10000,
    voice_style: voiceStyle,
    motion,
    gaze,
    idle,
  };
}

export function idleMotionFromPlan(plan: ExpressionPlan): AvatarMotionState {
  if (plan.idle === "attentive" || plan.motion === "listening") return "listening";
  if (plan.motion === "thinking") return "thinking";
  return "idle";
}

type NumericRecord = Record<string, unknown>;

function asRecord(value: unknown): NumericRecord | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as NumericRecord)
    : null;
}

function finiteNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function mergeNumericFields<T extends object>(base: T, incoming: unknown): T {
  const record = asRecord(incoming);
  if (!record) return { ...base };
  const result: NumericRecord = { ...(base as NumericRecord) };
  for (const key of Object.keys(base)) {
    const value = finiteNumber(record[key]);
    if (value !== undefined) result[key] = value;
  }
  return result as unknown as T;
}

function mergeExpressionPlan(base: ExpressionPlan, incoming: unknown): ExpressionPlan {
  const record = asRecord(incoming);
  if (!record) {
    return { ...base, gaze: { ...base.gaze } };
  }
  const gazeRecord = asRecord(record.gaze);
  const gaze = {
    x: finiteNumber(gazeRecord?.x) ?? base.gaze.x,
    y: finiteNumber(gazeRecord?.y) ?? base.gaze.y,
  };
  return {
    expression: typeof record.expression === "string" ? record.expression : base.expression,
    intensity: parseExpressionIntensity(record.intensity, base.intensity),
    motion:
      typeof record.motion === "string"
        ? (record.motion as ExpressionPlan["motion"])
        : base.motion,
    gaze,
    idle:
      typeof record.idle === "string"
        ? (record.idle as ExpressionPlan["idle"])
        : base.idle,
    voice_style:
      typeof record.voice_style === "string" ? record.voice_style : base.voice_style,
  };
}

export function mergeEmotionSnapshot(
  previous: EmotionSnapshot | null,
  payload:
    | Partial<EmotionSnapshot>
    | { snapshot?: Partial<EmotionSnapshot> }
    | null
    | undefined,
  intensity?: number,
): EmotionSnapshot | null {
  const record = asRecord(payload);
  if (!record) return previous;
  const wrapped = asRecord(record.snapshot);
  const incoming = wrapped ?? record;

  const incomingVersion = finiteNumber(incoming.version);
  if (previous && incomingVersion !== undefined && incomingVersion < previous.version) {
    return previous;
  }

  const base = previous ?? DEFAULT_EMOTION_SNAPSHOT;
  const baseIntensity = parseExpressionIntensity(base.expression_intensity);
  const resolvedIntensity =
    intensity !== undefined
      ? parseExpressionIntensity(intensity, baseIntensity)
      : parseExpressionIntensity(incoming.expression_intensity, baseIntensity);

  return {
    persona_id:
      typeof incoming.persona_id === "string" ? incoming.persona_id : base.persona_id,
    emotion: mergeNumericFields(base.emotion, incoming.emotion),
    relationship: mergeNumericFields(base.relationship, incoming.relationship),
    expression: mergeExpressionPlan(base.expression, incoming.expression),
    expression_intensity: resolvedIntensity,
    version: incomingVersion !== undefined ? incomingVersion : base.version,
    updated_at:
      typeof incoming.updated_at === "string" ? incoming.updated_at : base.updated_at,
  };
}

export function emotionPersonaId(payload: unknown): string | null {
  const record = asRecord(payload);
  if (!record) return null;
  const wrapped = asRecord(record.snapshot);
  const incoming = wrapped ?? record;
  return typeof incoming.persona_id === "string" && incoming.persona_id.length > 0
    ? incoming.persona_id
    : null;
}

export function emotionMatchesPersona(
  activePersonaId: string | null | undefined,
  payload: unknown,
): boolean {
  const personaId = emotionPersonaId(payload);
  if (!activePersonaId || !personaId) return true;
  return activePersonaId === personaId;
}

let memoryExpressionIntensity: number | null = null;

function safeReadStorage(key: string): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function safeWriteStorage(key: string, value: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Ignore storage write failures in restricted environments.
  }
}

function notifyExpressionPreferenceChange(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent(EXPRESSION_PREF_EVENT));
}

export function readStoredExpressionIntensity(): number {
  const raw = safeReadStorage(EXPRESSION_INTENSITY_STORAGE_KEY);
  if (raw !== null) {
    const parsed = Number(raw);
    if (Number.isFinite(parsed)) return parseExpressionIntensity(parsed);
  }
  return memoryExpressionIntensity ?? DEFAULT_EXPRESSION_INTENSITY;
}

export function writeStoredExpressionIntensity(value: number): number {
  const parsed = parseExpressionIntensity(value);
  memoryExpressionIntensity = parsed;
  safeWriteStorage(EXPRESSION_INTENSITY_STORAGE_KEY, String(parsed));
  notifyExpressionPreferenceChange();
  return parsed;
}
