import type { AvatarViewport } from "@pda/live2d-adapter";

/** Tall desktop/fold stages are width-constrained, so zoom in to fill the stage height. */
export const PORTRAIT_STAGE_VIEWPORT: AvatarViewport = { zoom: 1.4, panY: 0.04 };

/** Landscape stages (mobile) already height-fit the model and keep vendor defaults. */
export function resolveAvatarViewport(width: number, height: number): AvatarViewport | undefined {
  if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
    return undefined;
  }
  return height > width ? PORTRAIT_STAGE_VIEWPORT : undefined;
}

export const AVATAR_VIEWPORT_STORAGE_KEY = "pda:avatar-viewport";
export const AVATAR_ZOOM_MIN = 0.8;
export const AVATAR_ZOOM_MAX = 2.4;
export const AVATAR_PAN_LIMIT = 0.5;
export const AVATAR_ZOOM_STEP = 1.15;

export interface StoredAvatarViewport {
  readonly zoom: number;
  readonly panX: number;
  readonly panY: number;
}

export type AvatarViewportSource = "stored" | "default" | "none";

export interface EffectiveAvatarViewport {
  readonly viewport: AvatarViewport | undefined;
  readonly source: AvatarViewportSource;
}

function clampFinite(
  value: number | undefined,
  min: number,
  max: number,
  fallback: number,
): number {
  if (value === undefined || !Number.isFinite(value)) return fallback;
  return Math.min(max, Math.max(min, value));
}

export function clampAvatarViewport(
  viewport: AvatarViewport | StoredAvatarViewport | null | undefined,
): StoredAvatarViewport {
  return {
    zoom: clampFinite(viewport?.zoom, AVATAR_ZOOM_MIN, AVATAR_ZOOM_MAX, 1),
    panX: clampFinite(viewport?.panX, -AVATAR_PAN_LIMIT, AVATAR_PAN_LIMIT, 0),
    panY: clampFinite(viewport?.panY, -AVATAR_PAN_LIMIT, AVATAR_PAN_LIMIT, 0),
  };
}

export function parseStoredAvatarViewport(
  raw: string | null | undefined,
): StoredAvatarViewport | null {
  if (typeof raw !== "string" || raw.length === 0) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return null;
  const record = parsed as Record<string, unknown>;
  const { zoom, panX, panY } = record;
  if (typeof zoom !== "number" || !Number.isFinite(zoom)) return null;
  if (typeof panX !== "number" || !Number.isFinite(panX)) return null;
  if (typeof panY !== "number" || !Number.isFinite(panY)) return null;
  return clampAvatarViewport({ zoom, panX, panY });
}

let memoryStoredViewport: StoredAvatarViewport | null = null;

export function readStoredAvatarViewport(): StoredAvatarViewport | null {
  if (typeof window !== "undefined") {
    try {
      const raw = window.localStorage.getItem(AVATAR_VIEWPORT_STORAGE_KEY);
      if (raw !== null) {
        const parsed = parseStoredAvatarViewport(raw);
        memoryStoredViewport = parsed;
        return parsed;
      }
    } catch {
      // Fall through to the in-memory value when localStorage is unavailable.
    }
  }
  return memoryStoredViewport;
}

export function writeStoredAvatarViewport(
  viewport: AvatarViewport | StoredAvatarViewport | null | undefined,
): StoredAvatarViewport {
  const clamped = clampAvatarViewport(viewport);
  memoryStoredViewport = clamped;
  if (typeof window !== "undefined") {
    try {
      window.localStorage.setItem(AVATAR_VIEWPORT_STORAGE_KEY, JSON.stringify(clamped));
    } catch {
      // Keep the in-memory value when localStorage writes fail.
    }
  }
  return clamped;
}

export function clearStoredAvatarViewport(): void {
  memoryStoredViewport = null;
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(AVATAR_VIEWPORT_STORAGE_KEY);
  } catch {
    // Memory fallback is already cleared.
  }
}

export function resolveEffectiveAvatarViewport(
  width: number,
  height: number,
  stored: StoredAvatarViewport | null | undefined,
): EffectiveAvatarViewport {
  if (stored) {
    return { viewport: clampAvatarViewport(stored), source: "stored" };
  }
  const fallback = resolveAvatarViewport(width, height);
  if (fallback) {
    return { viewport: fallback, source: "default" };
  }
  return { viewport: undefined, source: "none" };
}

export function panAvatarViewport(
  base: AvatarViewport | StoredAvatarViewport | null | undefined,
  deltaX: number,
  deltaY: number,
): StoredAvatarViewport {
  const current = clampAvatarViewport(base);
  const dx = Number.isFinite(deltaX) ? deltaX : 0;
  const dy = Number.isFinite(deltaY) ? deltaY : 0;
  return clampAvatarViewport({
    zoom: current.zoom,
    panX: current.panX + dx,
    panY: current.panY + dy,
  });
}

export function zoomAvatarViewport(
  base: AvatarViewport | StoredAvatarViewport | null | undefined,
  factor: number,
): StoredAvatarViewport {
  const current = clampAvatarViewport(base);
  const safeFactor = Number.isFinite(factor) && factor > 0 ? factor : 1;
  const zoom = clampFinite(
    current.zoom * safeFactor,
    AVATAR_ZOOM_MIN,
    AVATAR_ZOOM_MAX,
    current.zoom,
  );
  const ratio = zoom / current.zoom;
  return clampAvatarViewport({
    zoom,
    panX: current.panX * ratio,
    panY: current.panY * ratio,
  });
}
