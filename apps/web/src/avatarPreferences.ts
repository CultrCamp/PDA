import type { AvatarModelSource } from "@pda/live2d-adapter";
import { USER_AVATAR_MODELS } from "./avatarModels.ts";
import type { CharacterBundle } from "./characters.ts";

export const AVATAR_MODEL_STORAGE_KEY = "pda:avatar-model-id";
export const REDUCED_MOTION_STORAGE_KEY = "pda:reduced-motion";
export const AVATAR_PREF_EVENT = "pda:avatar-preferences";

let memoryModelId: string | null = null;
let memoryReducedMotion: boolean | null = null;

export function resolveAvatarModelId(candidate: string | null | undefined): string {
  if (candidate && USER_AVATAR_MODELS.some((model) => model.id === candidate)) {
    return candidate;
  }
  return USER_AVATAR_MODELS[0].id;
}

export function getAvatarModelById(id: string | null | undefined): AvatarModelSource {
  const resolved = resolveAvatarModelId(id);
  return USER_AVATAR_MODELS.find((model) => model.id === resolved) ?? USER_AVATAR_MODELS[0];
}

/**
 * Resolve the avatar model for a server-configured character bundle.
 * Bundled models keep their metadata (credits, license, renderConfig) but use
 * the character's rig_path. Non-bundled character packs never fall back to
 * hanaka-haru; they are described as user-configured sources and validated by
 * the live2d-adapter policy at load time.
 */
export function resolveCharacterAvatarModel(character: CharacterBundle): AvatarModelSource {
  const { model_id: modelId, rig_path: rigPath } = character.live2d;
  const bundled = USER_AVATAR_MODELS.find((model) => model.id === modelId);
  if (bundled) {
    return { ...bundled, rigUrl: rigPath };
  }
  return {
    id: modelId,
    name: character.name,
    rigUrl: rigPath,
    license: "user-configured",
    attribution: "user-configured",
    origin: "user-provided",
  };
}

export function parseReducedMotionOverride(raw: string | null | undefined): boolean | null {
  if (raw === "true") return true;
  if (raw === "false") return false;
  return null;
}

export function resolveReducedMotion(override: boolean | null, systemReduced: boolean): boolean {
  return override !== null ? override : systemReduced;
}

export function readSystemReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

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

function notifyPreferenceChange(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent(AVATAR_PREF_EVENT));
}

export function readStoredAvatarModelId(): string {
  const stored = safeReadStorage(AVATAR_MODEL_STORAGE_KEY);
  return resolveAvatarModelId(stored ?? memoryModelId);
}

export function writeStoredAvatarModelId(modelId: string): string {
  const resolved = resolveAvatarModelId(modelId);
  memoryModelId = resolved;
  safeWriteStorage(AVATAR_MODEL_STORAGE_KEY, resolved);
  notifyPreferenceChange();
  return resolved;
}

export function readStoredReducedMotionOverride(): boolean | null {
  const stored = parseReducedMotionOverride(safeReadStorage(REDUCED_MOTION_STORAGE_KEY));
  return stored !== null ? stored : memoryReducedMotion;
}

export function writeStoredReducedMotionOverride(value: boolean): void {
  memoryReducedMotion = value;
  safeWriteStorage(REDUCED_MOTION_STORAGE_KEY, String(value));
  notifyPreferenceChange();
}
