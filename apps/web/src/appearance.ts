export const LAYOUT_IDS = ["default", "topbar", "split"] as const;
export type LayoutId = (typeof LAYOUT_IDS)[number];
export const DEFAULT_LAYOUT_ID: LayoutId = "default";

export const APPEARANCE_STORAGE_KEY = "pda:appearance";
export const APPEARANCE_STORAGE_VERSION = 1;
export const APPEARANCE_EVENT = "pda:appearance";

export interface AppearanceState {
  readonly layout: LayoutId;
}

export const DEFAULT_APPEARANCE: AppearanceState = { layout: DEFAULT_LAYOUT_ID };

export function resolveLayoutId(candidate: unknown): LayoutId {
  if (typeof candidate === "string" && (LAYOUT_IDS as readonly string[]).includes(candidate)) {
    return candidate as LayoutId;
  }
  return DEFAULT_LAYOUT_ID;
}

export function parseAppearanceRecord(raw: string | null | undefined): AppearanceState {
  if (!raw) return { ...DEFAULT_APPEARANCE };
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ...DEFAULT_APPEARANCE };
    }
    const record = parsed as Record<string, unknown>;
    return { layout: resolveLayoutId(record.layout) };
  } catch {
    return { ...DEFAULT_APPEARANCE };
  }
}

export function serializeAppearanceRecord(state: AppearanceState): string {
  return JSON.stringify({
    version: APPEARANCE_STORAGE_VERSION,
    layout: resolveLayoutId(state.layout),
  });
}

let memoryState: AppearanceState | null = null;
let memoryDirty = false;

function readRawStorage(): { available: boolean; raw: string | null } {
  if (typeof window === "undefined") return { available: false, raw: null };
  try {
    return { available: true, raw: window.localStorage.getItem(APPEARANCE_STORAGE_KEY) };
  } catch {
    return { available: false, raw: null };
  }
}

function safeWriteStorage(value: string): boolean {
  if (typeof window === "undefined") return false;
  try {
    window.localStorage.setItem(APPEARANCE_STORAGE_KEY, value);
    return true;
  } catch {
    return false;
  }
}

function notifyAppearanceChange(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent(APPEARANCE_EVENT));
}

export function readStoredAppearance(): AppearanceState {
  if (memoryDirty && memoryState) return memoryState;
  const { available, raw } = readRawStorage();
  if (!available) return memoryState ?? { ...DEFAULT_APPEARANCE };
  if (raw === null) return memoryState ?? { ...DEFAULT_APPEARANCE };
  return parseAppearanceRecord(raw);
}

export function writeStoredAppearance(state: AppearanceState): AppearanceState {
  const resolved: AppearanceState = { layout: resolveLayoutId(state.layout) };
  memoryState = resolved;
  const written = safeWriteStorage(serializeAppearanceRecord(resolved));
  memoryDirty = !written && typeof window !== "undefined";
  notifyAppearanceChange();
  return resolved;
}

export function clearAppearanceMemory(): void {
  memoryState = null;
  memoryDirty = false;
}
