// Layout packs are selectable as a whole app shell. Affection is the only pack for now;
// new packs can be added to LAYOUT_IDS without changing the storage contract.
export const LAYOUT_IDS = ["affection"] as const;
export type LayoutId = (typeof LAYOUT_IDS)[number];
export const DEFAULT_LAYOUT_ID: LayoutId = "affection";

export const APPEARANCE_STORAGE_KEY = "pda:appearance";
export const APPEARANCE_STORAGE_VERSION = 1;
export const APPEARANCE_EVENT = "pda:appearance";

export const PALETTE_COLOR_KEYS = [
  "rosewater",
  "flamingo",
  "pink",
  "mauve",
  "red",
  "maroon",
  "peach",
  "yellow",
  "green",
  "teal",
  "sky",
  "sapphire",
  "blue",
  "lavender",
  "text",
  "subtext1",
  "subtext0",
  "overlay2",
  "overlay1",
  "overlay0",
  "surface2",
  "surface1",
  "surface0",
  "base",
  "mantle",
  "crust",
] as const;

export type PaletteColorKey = (typeof PALETTE_COLOR_KEYS)[number];
export type PaletteColors = Record<PaletteColorKey, string>;
export type Brightness = "light" | "dark";

export const CATPPUCCIN_SCHEME = "Catppuccin";
export const DEFAULT_SKIN_ID = "Catppuccin/Latte";
export const CATPPUCCIN_SOURCE_URL = "https://catppuccin.com/palette/";
export const CATPPUCCIN_LICENSE_NOTICE =
  "Palette source: https://catppuccin.com/palette/ · MIT License · Copyright (c) 2021 Catppuccin";
export const MAX_SKIN_NAME_LENGTH = 32;

export interface ColorSkin {
  readonly id: string;
  readonly scheme: string;
  readonly palette: string;
  readonly brightness: Brightness;
  readonly colors: PaletteColors;
  readonly builtin: boolean;
}

export function canonicalSkinId(scheme: string, palette: string): string {
  return `${scheme}/${palette}`;
}

const LATTE_COLORS: PaletteColors = {
  rosewater: "#dc8a78",
  flamingo: "#dd7878",
  pink: "#ea76cb",
  mauve: "#8839ef",
  red: "#d20f39",
  maroon: "#e64553",
  peach: "#fe640b",
  yellow: "#df8e1d",
  green: "#40a02b",
  teal: "#179299",
  sky: "#04a5e5",
  sapphire: "#209fb5",
  blue: "#1e66f5",
  lavender: "#7287fd",
  text: "#4c4f69",
  subtext1: "#5c5f77",
  subtext0: "#6c6f85",
  overlay2: "#7c7f93",
  overlay1: "#8c8fa1",
  overlay0: "#9ca0b0",
  surface2: "#acb0be",
  surface1: "#bcc0cc",
  surface0: "#ccd0da",
  base: "#eff1f5",
  mantle: "#e6e9ef",
  crust: "#dce0e8",
};

const FRAPPE_COLORS: PaletteColors = {
  rosewater: "#f2d5cf",
  flamingo: "#eebebe",
  pink: "#f4b8e4",
  mauve: "#ca9ee6",
  red: "#e78284",
  maroon: "#ea999c",
  peach: "#ef9f76",
  yellow: "#e5c890",
  green: "#a6d189",
  teal: "#81c8be",
  sky: "#99d1db",
  sapphire: "#85c1dc",
  blue: "#8caaee",
  lavender: "#babbf1",
  text: "#c6d0f5",
  subtext1: "#b5bfe2",
  subtext0: "#a5adce",
  overlay2: "#949cbb",
  overlay1: "#838ba7",
  overlay0: "#737994",
  surface2: "#626880",
  surface1: "#51576d",
  surface0: "#414559",
  base: "#303446",
  mantle: "#292c3c",
  crust: "#232634",
};

const MACCHIATO_COLORS: PaletteColors = {
  rosewater: "#f4dbd6",
  flamingo: "#f0c6c6",
  pink: "#f5bde6",
  mauve: "#c6a0f6",
  red: "#ed8796",
  maroon: "#ee99a0",
  peach: "#f5a97f",
  yellow: "#eed49f",
  green: "#a6da95",
  teal: "#8bd5ca",
  sky: "#91d7e3",
  sapphire: "#7dc4e4",
  blue: "#8aadf4",
  lavender: "#b7bdf8",
  text: "#cad3f5",
  subtext1: "#b8c0e0",
  subtext0: "#a5adcb",
  overlay2: "#939ab7",
  overlay1: "#8087a2",
  overlay0: "#6e738d",
  surface2: "#5b6078",
  surface1: "#494d64",
  surface0: "#363a4f",
  base: "#24273a",
  mantle: "#1e2030",
  crust: "#181926",
};

const MOCHA_COLORS: PaletteColors = {
  rosewater: "#f5e0dc",
  flamingo: "#f2cdcd",
  pink: "#f5c2e7",
  mauve: "#cba6f7",
  red: "#f38ba8",
  maroon: "#eba0ac",
  peach: "#fab387",
  yellow: "#f9e2af",
  green: "#a6e3a1",
  teal: "#94e2d5",
  sky: "#89dceb",
  sapphire: "#74c7ec",
  blue: "#89b4fa",
  lavender: "#b4befe",
  text: "#cdd6f4",
  subtext1: "#bac2de",
  subtext0: "#a6adc8",
  overlay2: "#9399b2",
  overlay1: "#7f849c",
  overlay0: "#6c7086",
  surface2: "#585b70",
  surface1: "#45475a",
  surface0: "#313244",
  base: "#1e1e2e",
  mantle: "#181825",
  crust: "#11111b",
};

// Penpot `PDA` dark palette (Affection layout pack) mapped onto the 26 palette keys.
const AFFECTION_DARK_COLORS: PaletteColors = {
  rosewater: "#f1f5f9",
  flamingo: "#94a3b8",
  pink: "#60a5fa",
  mauve: "#5e81f4",
  red: "#f87171",
  maroon: "#f87171",
  peach: "#f59e0b",
  yellow: "#f59e0b",
  green: "#34d399",
  teal: "#34d399",
  sky: "#60a5fa",
  sapphire: "#60a5fa",
  blue: "#60a5fa",
  lavender: "#5e81f4",
  text: "#f1f5f9",
  subtext1: "#94a3b8",
  subtext0: "#64748b",
  overlay2: "#64748b",
  overlay1: "#475569",
  overlay0: "#323b52",
  surface2: "#323b52",
  surface1: "#242b3d",
  surface0: "#191e2b",
  base: "#141822",
  mantle: "#11141d",
  crust: "#0d1017",
};

export const AFFECTION_SCHEME = "Affection";

export const BUILTIN_SKINS: readonly ColorSkin[] = [
  {
    id: "Catppuccin/Latte",
    scheme: CATPPUCCIN_SCHEME,
    palette: "Latte",
    brightness: "light",
    colors: LATTE_COLORS,
    builtin: true,
  },
  {
    id: "Catppuccin/Frappé",
    scheme: CATPPUCCIN_SCHEME,
    palette: "Frappé",
    brightness: "dark",
    colors: FRAPPE_COLORS,
    builtin: true,
  },
  {
    id: "Catppuccin/Macchiato",
    scheme: CATPPUCCIN_SCHEME,
    palette: "Macchiato",
    brightness: "dark",
    colors: MACCHIATO_COLORS,
    builtin: true,
  },
  {
    id: "Catppuccin/Mocha",
    scheme: CATPPUCCIN_SCHEME,
    palette: "Mocha",
    brightness: "dark",
    colors: MOCHA_COLORS,
    builtin: true,
  },
  {
    id: "Affection/Dark",
    scheme: AFFECTION_SCHEME,
    palette: "Dark",
    brightness: "dark",
    colors: AFFECTION_DARK_COLORS,
    builtin: true,
  },
];

export const DEFAULT_SKIN: ColorSkin = BUILTIN_SKINS[0];

export const RESERVED_SCHEME_NAMES: readonly string[] = [
  ...new Set(BUILTIN_SKINS.map((skin) => skin.scheme)),
];

export function resolveLayoutId(candidate: unknown): LayoutId {
  if (typeof candidate === "string" && (LAYOUT_IDS as readonly string[]).includes(candidate)) {
    return candidate as LayoutId;
  }
  return DEFAULT_LAYOUT_ID;
}

function normalizeHex(hex: string): string {
  return hex.trim().toLowerCase();
}

function parseHexRgb(hex: string): [number, number, number] {
  const value = normalizeHex(hex).replace(/^#/, "");
  return [
    Number.parseInt(value.slice(0, 2), 16),
    Number.parseInt(value.slice(2, 4), 16),
    Number.parseInt(value.slice(4, 6), 16),
  ];
}

function toHexByte(value: number): string {
  return Math.max(0, Math.min(255, Math.round(value)))
    .toString(16)
    .padStart(2, "0");
}

export function mixColors(colorA: string, colorB: string, weightA: number): string {
  const [ar, ag, ab] = parseHexRgb(colorA);
  const [br, bg, bb] = parseHexRgb(colorB);
  const ratio = Math.max(0, Math.min(1, weightA));
  return `#${toHexByte(ar * ratio + br * (1 - ratio))}${toHexByte(
    ag * ratio + bg * (1 - ratio),
  )}${toHexByte(ab * ratio + bb * (1 - ratio))}`;
}

export function rgba(hex: string, alpha: number): string {
  const [r, g, b] = parseHexRgb(hex);
  return `rgba(${r}, ${g}, ${b}, ${Math.max(0, Math.min(1, alpha))})`;
}

function linearChannel(channel: number): number {
  const value = channel / 255;
  return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
}

export function relativeLuminance(hex: string): number {
  const [r, g, b] = parseHexRgb(hex);
  return 0.2126 * linearChannel(r) + 0.7152 * linearChannel(g) + 0.0722 * linearChannel(b);
}

export function contrastRatio(colorA: string, colorB: string): number {
  const first = relativeLuminance(colorA);
  const second = relativeLuminance(colorB);
  const lighter = Math.max(first, second);
  const darker = Math.min(first, second);
  return (lighter + 0.05) / (darker + 0.05);
}

export function colorSchemeFor(brightness: Brightness): "light" | "dark" {
  return brightness === "dark" ? "dark" : "light";
}

export function deriveColorTokens(colors: PaletteColors): Record<string, string> {
  const { base, mantle, crust, surface0, surface1, surface2, text, subtext1, overlay0, mauve, red, yellow, green, blue } =
    colors;
  return {
    "--color-bg": crust,
    "--color-base": base,
    "--color-surface": mantle,
    "--color-surface-2": surface0,
    "--color-border": surface1,
    "--color-border-strong": surface2,
    "--color-text": text,
    "--color-text-muted": subtext1,
    "--color-primary": mauve,
    "--color-on-primary": base,
    "--color-primary-soft": mixColors(mauve, base, 0.18),
    "--color-focus": blue,
    "--color-danger": red,
    "--color-danger-bg": mixColors(red, base, 0.16),
    "--color-danger-border": mixColors(red, base, 0.45),
    "--color-warning": yellow,
    "--color-warning-bg": mixColors(yellow, base, 0.22),
    "--color-warning-border": mixColors(yellow, base, 0.5),
    "--color-success": green,
    "--color-success-bg": mixColors(green, base, 0.18),
    "--color-info": blue,
    "--color-info-bg": mixColors(blue, base, 0.16),
    "--color-info-border": mixColors(blue, base, 0.45),
    "--color-stage-bg": `radial-gradient(circle at 50% 24%, ${mixColors(base, surface0, 0.85)} 0%, ${mantle} 100%)`,
    "--color-overlay-bg": rgba(base, 0.92),
    "--color-backdrop": rgba(crust, 0.5),
    "--color-shadow": rgba(crust, 0.35),
    "--color-text-shadow": rgba(base, 0.85),
    "--color-input-bg": rgba(base, 0.55),
    "--color-input-border": rgba(overlay0, 0.6),
    "--color-scrim": rgba(crust, 0.72),
    "--color-scrim-end": rgba(crust, 0),
  };
}

export function contrastWarnings(colors: PaletteColors): string[] {
  const checks: Array<{ label: string; foreground: string; background: string; minimum: number }> = [
    { label: "본문/배경", foreground: colors.text, background: colors.base, minimum: 4.5 },
    { label: "보조 텍스트/배경", foreground: colors.subtext1, background: colors.base, minimum: 4.5 },
    { label: "본문/표면", foreground: colors.text, background: colors.mantle, minimum: 4.5 },
    { label: "본문/입력 표면", foreground: colors.text, background: colors.surface0, minimum: 4.5 },
    { label: "주요 강조/배경", foreground: colors.mauve, background: colors.base, minimum: 4.5 },
    { label: "주요 버튼 텍스트/강조", foreground: colors.base, background: colors.mauve, minimum: 4.5 },
    { label: "포커스/배경", foreground: colors.blue, background: colors.base, minimum: 3 },
  ];
  const warnings: string[] = [];
  for (const check of checks) {
    const ratio = contrastRatio(check.foreground, check.background);
    if (ratio < check.minimum) {
      warnings.push(
        `${check.label} 대비가 낮습니다 (${ratio.toFixed(2)}:1, 최소 ${check.minimum}:1). 저장과 선택은 가능합니다.`,
      );
    }
  }
  return warnings;
}

export function isBuiltinSkinId(id: string): boolean {
  return BUILTIN_SKINS.some((skin) => skin.id === id);
}

export function allSkins(customSkins: readonly ColorSkin[] = []): ColorSkin[] {
  return [...BUILTIN_SKINS, ...customSkins];
}

export function resolveSkinId(candidate: unknown, customSkins: readonly ColorSkin[] = []): string {
  if (
    typeof candidate === "string" &&
    (isBuiltinSkinId(candidate) || customSkins.some((skin) => skin.id === candidate))
  ) {
    return candidate;
  }
  return DEFAULT_SKIN_ID;
}

export function getSkinById(
  id: string | null | undefined,
  customSkins: readonly ColorSkin[] = [],
): ColorSkin {
  const resolved = resolveSkinId(id, customSkins);
  return allSkins(customSkins).find((skin) => skin.id === resolved) ?? DEFAULT_SKIN;
}

export function normalizeHexColor(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const match = /^#?([0-9a-fA-F]{6})$/.exec(value.trim());
  return match ? `#${match[1].toLowerCase()}` : null;
}

export function parsePaletteColors(input: unknown): PaletteColors | null {
  if (!input || typeof input !== "object" || Array.isArray(input)) return null;
  const record = input as Record<string, unknown>;
  const colors: Partial<PaletteColors> = {};
  for (const key of PALETTE_COLOR_KEYS) {
    const normalized = normalizeHexColor(record[key]);
    if (!normalized) return null;
    colors[key] = normalized;
  }
  return colors as PaletteColors;
}

export interface CustomSkinInput {
  readonly scheme: string;
  readonly palette: string;
  readonly brightness: string;
  readonly colors: Readonly<Record<string, string>>;
}

export interface SkinValidationErrors {
  scheme?: string;
  palette?: string;
  brightness?: string;
  colors?: Record<string, string>;
  form?: string;
}

export type CustomSkinValidation =
  | { ok: true; skin: ColorSkin }
  | { ok: false; errors: SkinValidationErrors };

function skinNameError(label: string, value: string): string | null {
  if (!value) return `${label} 이름을 입력해 주세요.`;
  if (value.includes("/")) return `${label} 이름에 '/'를 사용할 수 없습니다.`;
  if (value.length > MAX_SKIN_NAME_LENGTH) {
    return `${label} 이름은 ${MAX_SKIN_NAME_LENGTH}자 이하여야 합니다.`;
  }
  return null;
}

export function validateCustomSkin(
  input: unknown,
  existingSkins: readonly ColorSkin[],
  excludeId?: string,
): CustomSkinValidation {
  const errors: SkinValidationErrors = {};
  const source =
    input && typeof input === "object" && !Array.isArray(input)
      ? (input as Record<string, unknown>)
      : {};
  const scheme = typeof source.scheme === "string" ? source.scheme.trim() : "";
  const palette = typeof source.palette === "string" ? source.palette.trim() : "";

  const schemeError = skinNameError("스킴", scheme);
  const reservedScheme = RESERVED_SCHEME_NAMES.find(
    (name) => name.toLowerCase() === scheme.toLowerCase(),
  );
  if (schemeError) {
    errors.scheme = schemeError;
  } else if (reservedScheme) {
    errors.scheme = `${reservedScheme}은(는) 내장 스킴 이름이라 사용할 수 없습니다.`;
  }

  const paletteError = skinNameError("팔레트", palette);
  if (paletteError) errors.palette = paletteError;

  const brightness =
    source.brightness === "light" || source.brightness === "dark" ? source.brightness : null;
  if (!brightness) {
    errors.brightness = "밝기 구분은 light 또는 dark여야 합니다.";
  }

  const rawColors =
    source.colors && typeof source.colors === "object" && !Array.isArray(source.colors)
      ? (source.colors as Record<string, unknown>)
      : {};
  const colors: Partial<PaletteColors> = {};
  const colorErrors: Record<string, string> = {};
  for (const key of PALETTE_COLOR_KEYS) {
    const normalized = normalizeHexColor(rawColors[key]);
    if (!normalized) {
      colorErrors[key] = "6자리 16진수 색 값이어야 합니다 (예: #1e1e2e).";
    } else {
      colors[key] = normalized;
    }
  }
  if (Object.keys(colorErrors).length > 0) errors.colors = colorErrors;

  const id = scheme && palette ? canonicalSkinId(scheme, palette) : "";
  if (!errors.scheme && !errors.palette && id) {
    const duplicate = existingSkins.some((skin) => skin.id === id && skin.id !== excludeId);
    if (duplicate) {
      errors.palette = `이미 존재하는 스킨입니다: ${id}`;
    }
  }

  if (Object.keys(errors).length > 0) return { ok: false, errors };
  return {
    ok: true,
    skin: {
      id,
      scheme,
      palette,
      brightness: brightness as Brightness,
      colors: colors as PaletteColors,
      builtin: false,
    },
  };
}

export function parseCustomSkins(raw: unknown): ColorSkin[] {
  if (!Array.isArray(raw)) return [];
  const accepted: ColorSkin[] = [];
  for (const item of raw) {
    const result = validateCustomSkin(item, [...BUILTIN_SKINS, ...accepted]);
    if (result.ok) accepted.push(result.skin);
  }
  return accepted;
}

export interface AppearanceState {
  readonly layout: LayoutId;
  readonly skinId: string;
  readonly customSkins: readonly ColorSkin[];
}

export const DEFAULT_APPEARANCE: AppearanceState = {
  layout: DEFAULT_LAYOUT_ID,
  skinId: DEFAULT_SKIN_ID,
  customSkins: [],
};

export function parseAppearanceRecord(raw: string | null | undefined): AppearanceState {
  if (!raw) return { ...DEFAULT_APPEARANCE };
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ...DEFAULT_APPEARANCE };
    }
    const record = parsed as Record<string, unknown>;
    const customSkins = parseCustomSkins(record.customSkins);
    return {
      layout: resolveLayoutId(record.layout),
      skinId: resolveSkinId(record.skin, customSkins),
      customSkins,
    };
  } catch {
    return { ...DEFAULT_APPEARANCE };
  }
}

export function serializeAppearanceRecord(state: AppearanceState): string {
  const customSkins = state.customSkins.filter((skin) => !skin.builtin);
  return JSON.stringify({
    version: APPEARANCE_STORAGE_VERSION,
    layout: resolveLayoutId(state.layout),
    skin: resolveSkinId(state.skinId, customSkins),
    customSkins: customSkins.map((skin) => ({
      id: skin.id,
      scheme: skin.scheme,
      palette: skin.palette,
      brightness: skin.brightness,
      colors: { ...skin.colors },
    })),
  });
}

export function withCustomSkin(
  state: AppearanceState,
  input: unknown,
  editingId?: string,
): { ok: true; state: AppearanceState; skin: ColorSkin } | { ok: false; errors: SkinValidationErrors } {
  const existing = allSkins(state.customSkins);
  const validation = validateCustomSkin(input, existing, editingId);
  if (!validation.ok) return validation;
  const skin = validation.skin;

  let customSkins: ColorSkin[];
  if (editingId) {
    if (isBuiltinSkinId(editingId)) {
      return { ok: false, errors: { form: "내장 팔레트는 수정할 수 없습니다." } };
    }
    if (!state.customSkins.some((item) => item.id === editingId)) {
      return { ok: false, errors: { form: "수정할 커스텀 컬러 스킴을 찾을 수 없습니다." } };
    }
    customSkins = state.customSkins.map((item) => (item.id === editingId ? skin : item));
  } else {
    customSkins = [...state.customSkins, skin];
  }

  const skinId = editingId
    ? state.skinId === editingId
      ? skin.id
      : state.skinId
    : skin.id;
  return {
    ok: true,
    skin,
    state: {
      ...state,
      customSkins,
      skinId: resolveSkinId(skinId, customSkins),
    },
  };
}

export function withoutCustomSkin(state: AppearanceState, skinId: string): AppearanceState {
  if (isBuiltinSkinId(skinId)) return state;
  const customSkins = state.customSkins.filter((skin) => skin.id !== skinId);
  if (customSkins.length === state.customSkins.length) return state;
  const nextSkinId =
    state.skinId === skinId ? DEFAULT_SKIN_ID : resolveSkinId(state.skinId, customSkins);
  return { ...state, customSkins, skinId: nextSkinId };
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
  const customSkins = state.customSkins.filter((skin) => !skin.builtin);
  const resolved: AppearanceState = {
    layout: resolveLayoutId(state.layout),
    skinId: resolveSkinId(state.skinId, customSkins),
    customSkins,
  };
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

// ---------------------------------------------------------------------------
// Theme schema v2: semantic token inventory (ADR-027, docs/COLOR_SCHEME.md).
// These declarations are purely additive. The v1 palette skin contract above
// (APPEARANCE_STORAGE_VERSION = 1, PALETTE_COLOR_KEYS, deriveColorTokens, ...)
// stays unchanged until the migration issues replace it.
// ---------------------------------------------------------------------------

export const THEME_SCHEMA_VERSION = 2 as const;
export type ThemeSchemaVersion = typeof THEME_SCHEMA_VERSION;
export const SUPPORTED_THEME_SCHEMA_VERSIONS = [THEME_SCHEMA_VERSION] as const;
export const LEGACY_THEME_SCHEMA_VERSIONS = [1] as const;
export type ThemeSchemaVersionKind = "supported" | "legacy" | "unsupported";

// Required semantic tokens. A Theme Definition must provide all 15 values.
export const REQUIRED_TOKEN_KEYS = [
  "bg",
  "base",
  "surface",
  "surface-2",
  "text",
  "text-muted",
  "on-primary",
  "primary",
  "focus",
  "danger",
  "warning",
  "success",
  "info",
  "border",
  "border-strong",
] as const;
export type RequiredTokenKey = (typeof REQUIRED_TOKEN_KEYS)[number];

// Derived color tokens in dependency-safe evaluation order: a token only
// depends on required tokens or on derived tokens listed before it.
export const DERIVED_COLOR_TOKEN_KEYS = [
  "text-subtle",
  "text-disabled",
  "primary-hover",
  "primary-active",
  "primary-soft",
  "danger-bg",
  "danger-border",
  "on-danger",
  "warning-bg",
  "warning-border",
  "on-warning",
  "success-bg",
  "success-border",
  "on-success",
  "info-bg",
  "info-border",
  "on-info",
  "input-bg",
  "input-border",
  "overlay-bg",
  "backdrop",
  "scrim",
  "scrim-end",
  "shadow",
  "text-shadow",
] as const;
export type DerivedColorTokenKey = (typeof DERIVED_COLOR_TOKEN_KEYS)[number];

// Composite (non-color) tokens. They hold a CSS value built from other tokens
// and are always recomputed, so they are never overridable.
export const COMPOSITE_TOKEN_KEYS = ["stage-bg"] as const;
export type CompositeTokenKey = (typeof COMPOSITE_TOKEN_KEYS)[number];

export const DERIVED_TOKEN_KEYS = [
  ...DERIVED_COLOR_TOKEN_KEYS,
  ...COMPOSITE_TOKEN_KEYS,
] as const;
export type DerivedTokenKey = (typeof DERIVED_TOKEN_KEYS)[number];

// The full semantic token set of a Resolved Theme (15 required + 26 derived = 41).
//
// `secondary` is intentionally not part of this inventory. It has no current
// consumer, and its role is already covered by `primary` (main accent),
// `focus` (focus ring), `info` (informational state) and the status tokens
// `danger`/`warning`/`success` (ADR-027 §2, docs/COLOR_SCHEME.md §3.1).
// If a real consumer appears, it is added by a separate decision.
export const SEMANTIC_TOKEN_KEYS = [
  ...REQUIRED_TOKEN_KEYS,
  ...DERIVED_TOKEN_KEYS,
] as const;
export type SemanticTokenKey = (typeof SEMANTIC_TOKEN_KEYS)[number];

// Only derived color tokens may be overridden. Required tokens define the
// scheme identity and `stage-bg` is a composite token, so neither is
// overridable (ADR-027 §2-§3, docs/COLOR_SCHEME.md §3.2).
export const OVERRIDABLE_TOKEN_KEYS = DERIVED_COLOR_TOKEN_KEYS;
export type OverridableTokenKey = DerivedColorTokenKey;

// `bg` and `base` are opaque surfaces and accept only `#RRGGBB`.
export const OPAQUE_TOKEN_KEYS = ["bg", "base"] as const;
export type OpaqueTokenKey = (typeof OPAQUE_TOKEN_KEYS)[number];

export const TOKEN_CSS_VAR_PREFIX = "--color-";

export function tokenCssVarName(token: SemanticTokenKey): string {
  return `${TOKEN_CSS_VAR_PREFIX}${token}`;
}

export const TOKEN_CSS_VAR_NAMES: Readonly<Record<SemanticTokenKey, string>> = Object.freeze(
  Object.fromEntries(SEMANTIC_TOKEN_KEYS.map((token) => [token, tokenCssVarName(token)])) as Record<
    SemanticTokenKey,
    string
  >,
);

export type RequiredThemeTokens = Readonly<Record<RequiredTokenKey, string>>;
export type ThemeTokenOverrides = Partial<Readonly<Record<DerivedColorTokenKey, string>>>;
export type ResolvedTheme = Readonly<Record<SemanticTokenKey, string>>;

export interface ThemeSourceMetadata {
  readonly scheme?: string;
  readonly reference?: string;
  readonly license?: string;
  readonly attribution?: string;
}

export interface ThemeDefinition {
  readonly schemaVersion: ThemeSchemaVersion;
  readonly id: string;
  readonly scheme: string;
  readonly palette: string;
  readonly displayName?: string;
  readonly brightness: Brightness;
  readonly tokens: RequiredThemeTokens;
  readonly overrides?: ThemeTokenOverrides;
  readonly source?: ThemeSourceMetadata;
}

// Keys that must never be read or written as token or metadata fields.
export const PROTOTYPE_POLLUTION_KEYS = ["__proto__", "constructor", "prototype"] as const;

export const THEME_SCHEMA_POLICY = {
  legacySchemaVersions: LEGACY_THEME_SCHEMA_VERSIONS,
  supportedSchemaVersions: SUPPORTED_THEME_SCHEMA_VERSIONS,
  unknownSchemaVersion: "reject",
  unknownTokenKey: "reject",
  requiredTokenOverride: "reject",
  compositeTokenOverride: "reject",
  unknownMetadataField: "ignore",
  prototypeKeys: PROTOTYPE_POLLUTION_KEYS,
} as const;
