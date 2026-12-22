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
