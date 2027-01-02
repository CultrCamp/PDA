import { APACHE_2_0_LICENSE_TEXT } from "./themeLicenses.ts";
import { t } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

// Re-exported so theme consumers can reach the verbatim license text through
// the appearance module alongside the preset provenance constants.
export { APACHE_2_0_LICENSE_TEXT };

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
  const checks: Array<{
    labelKey: MessageKey;
    foreground: string;
    background: string;
    minimum: number;
  }> = [
    {
      labelKey: "appearance.contrast.check.textBase",
      foreground: colors.text,
      background: colors.base,
      minimum: 4.5,
    },
    {
      labelKey: "appearance.contrast.check.textMutedBase",
      foreground: colors.subtext1,
      background: colors.base,
      minimum: 4.5,
    },
    {
      labelKey: "appearance.contrast.check.textSurface",
      foreground: colors.text,
      background: colors.mantle,
      minimum: 4.5,
    },
    {
      labelKey: "appearance.contrast.check.textSurface2",
      foreground: colors.text,
      background: colors.surface0,
      minimum: 4.5,
    },
    {
      labelKey: "appearance.contrast.check.primaryBase",
      foreground: colors.mauve,
      background: colors.base,
      minimum: 4.5,
    },
    {
      labelKey: "appearance.contrast.check.onPrimaryPrimary",
      foreground: colors.base,
      background: colors.mauve,
      minimum: 4.5,
    },
    {
      labelKey: "appearance.contrast.check.focusBase",
      foreground: colors.blue,
      background: colors.base,
      minimum: 3,
    },
  ];
  const warnings: string[] = [];
  for (const check of checks) {
    const ratio = contrastRatio(check.foreground, check.background);
    if (ratio < check.minimum) {
      warnings.push(
        t("appearance.contrast.v1Warning", {
          label: t(check.labelKey),
          ratio: ratio.toFixed(2),
          minimum: check.minimum,
        }),
      );
    }
  }
  return warnings;
}

export function isBuiltinSkinId(id: string): boolean {
  return (
    BUILTIN_THEME_PRESETS.some((theme) => theme.id === id) ||
    BUILTIN_SKINS.some((skin) => skin.id === id)
  );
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
  if (!value) return t("appearance.validation.nameRequired", { label });
  if (value.includes("/")) return t("appearance.validation.nameSlash", { label });
  if (value.length > MAX_SKIN_NAME_LENGTH) {
    return t("appearance.validation.nameTooLong", { label, max: MAX_SKIN_NAME_LENGTH });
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

  const schemeError = skinNameError(t("appearance.validation.schemeLabel"), scheme);
  const reservedScheme = RESERVED_SCHEME_NAMES.find(
    (name) => name.toLowerCase() === scheme.toLowerCase(),
  );
  if (schemeError) {
    errors.scheme = schemeError;
  } else if (reservedScheme) {
    errors.scheme = t("appearance.validation.reservedScheme", { scheme: reservedScheme });
  }

  const paletteError = skinNameError(t("appearance.validation.paletteLabel"), palette);
  if (paletteError) errors.palette = paletteError;

  const brightness =
    source.brightness === "light" || source.brightness === "dark" ? source.brightness : null;
  if (!brightness) {
    errors.brightness = t("appearance.validation.brightness");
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
      colorErrors[key] = t("appearance.validation.colorHex6");
    } else {
      colors[key] = normalized;
    }
  }
  if (Object.keys(colorErrors).length > 0) errors.colors = colorErrors;

  const id = scheme && palette ? canonicalSkinId(scheme, palette) : "";
  if (!errors.scheme && !errors.palette && id) {
    const duplicate = existingSkins.some((skin) => skin.id === id && skin.id !== excludeId);
    if (duplicate) {
      errors.palette = t("appearance.validation.duplicateSkin", { id });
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
      return { ok: false, errors: { form: t("appearance.validation.builtinSkinEdit") } };
    }
    if (!state.customSkins.some((item) => item.id === editingId)) {
      return { ok: false, errors: { form: t("appearance.validation.customSkinNotFound") } };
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

// ---------------------------------------------------------------------------
// Theme schema v2: definition validation, canonical serialization, and the
// v2 storage record (#127). Purely additive on top of the #126 declarations;
// the v1 palette skin contract above stays unchanged.
// ---------------------------------------------------------------------------

export const APPEARANCE_STORAGE_VERSION_V2 = 2 as const;

export const THEME_SOURCE_KEYS = ["scheme", "reference", "license", "attribution"] as const;
export type ThemeSourceKey = (typeof THEME_SOURCE_KEYS)[number];

export const MAX_THEME_DISPLAY_NAME_LENGTH = 64;
export const MAX_THEME_SOURCE_FIELD_LENGTH = 120;
export const MAX_THEME_SOURCE_KEYS = 16;
export const MAX_THEME_DEFINITION_KEYS = 32;
export const MAX_CUSTOM_THEMES = 64;
export const MAX_APPEARANCE_RECORD_LENGTH = 262_144;

// Strings containing control characters, HTML/CSS structure, backticks, CSS
// functions, at-rules, script/data URLs, or absolute URLs are never accepted
// as theme text (FR-13.12). Legitimate values such as "example/palette",
// "MIT", "Apache-2.0", "Copyright (c) 2026 Example", or Korean text pass.
const UNSAFE_THEME_TEXT_PATTERNS: readonly RegExp[] = [
  // eslint-disable-next-line no-control-regex -- control characters are rejected in theme text
  /[\u0000-\u001f\u007f]/,
  /[<>{};]/,
  /`/,
  /\b(?:url|var|calc|expression|eval|attr|env)\s*\(/i,
  /@import\b/i,
  /(?:javascript|vbscript|data)\s*:/i,
  /:\/\//,
];

export type ThemeValidationErrorCode =
  | "invalid_input"
  | "input_too_large"
  | "prototype_key"
  | "legacy_schema_version"
  | "unsupported_schema_version"
  | "invalid_scheme"
  | "invalid_palette"
  | "reserved_scheme"
  | "invalid_id"
  | "duplicate_id"
  | "invalid_display_name"
  | "invalid_brightness"
  | "unsafe_text"
  | "missing_token"
  | "unknown_token"
  | "invalid_color"
  | "opaque_token_alpha"
  | "unknown_override_key"
  | "required_token_override"
  | "composite_token_override"
  | "invalid_source_field"
  | "circular_dependency"
  | "unknown_dependency";

export interface ThemeValidationError {
  readonly field: string;
  readonly code: ThemeValidationErrorCode;
  readonly message: string;
}

export type ThemeDefinitionValidation =
  | { readonly ok: true; readonly theme: ThemeDefinition }
  | { readonly ok: false; readonly errors: readonly ThemeValidationError[] };

export interface ThemeDefinitionValidationOptions {
  readonly existingIds?: readonly string[];
  readonly excludeId?: string;
  readonly allowReservedScheme?: boolean;
}

const REQUIRED_TOKEN_KEY_SET: ReadonlySet<string> = new Set(REQUIRED_TOKEN_KEYS);
const SEMANTIC_TOKEN_KEY_SET: ReadonlySet<string> = new Set(SEMANTIC_TOKEN_KEYS);
const COMPOSITE_TOKEN_KEY_SET: ReadonlySet<string> = new Set(COMPOSITE_TOKEN_KEYS);
const OPAQUE_TOKEN_KEY_SET: ReadonlySet<string> = new Set(OPAQUE_TOKEN_KEYS);
const THEME_COLOR_PATTERN = /^#?([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$/;

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const prototype: unknown = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

function isUnsafeThemeText(value: string): boolean {
  return UNSAFE_THEME_TEXT_PATTERNS.some((pattern) => pattern.test(value));
}

function truncateFieldKey(key: string): string {
  return key.slice(0, 32);
}

function themeError(
  field: string,
  code: ThemeValidationErrorCode,
  message: string,
): ThemeValidationError {
  return { field, code, message };
}

function prototypeKeyErrors(
  record: Record<string, unknown>,
  prefix: string,
): ThemeValidationError[] {
  const errors: ThemeValidationError[] = [];
  for (const key of PROTOTYPE_POLLUTION_KEYS) {
    if (Object.hasOwn(record, key)) {
      const field = prefix ? `${prefix}.${key}` : key;
      errors.push(themeError(field, "prototype_key", t("appearance.validation.prototypeKey", { key })));
    }
  }
  return errors;
}

export function classifyThemeSchemaVersion(value: unknown): ThemeSchemaVersionKind {
  if (value === THEME_SCHEMA_VERSION) return "supported";
  if (value === undefined) return "legacy";
  if ((LEGACY_THEME_SCHEMA_VERSIONS as readonly unknown[]).includes(value)) return "legacy";
  return "unsupported";
}

export function normalizeThemeColor(value: unknown, allowAlpha = true): string | null {
  if (typeof value !== "string") return null;
  const match = THEME_COLOR_PATTERN.exec(value.trim());
  if (!match) return null;
  const rgb = match[1].toLowerCase();
  const alpha = match[2];
  if (alpha === undefined) return `#${rgb}`;
  if (!allowAlpha) return null;
  return `#${rgb}${alpha.toLowerCase()}`;
}

export function parseThemeDefinition(
  input: unknown,
  options?: ThemeDefinitionValidationOptions,
): ThemeDefinitionValidation {
  if (!isPlainObject(input)) {
    return {
      ok: false,
      errors: [themeError("form", "invalid_input", t("appearance.validation.themeObject"))],
    };
  }

  if (Object.keys(input).length > MAX_THEME_DEFINITION_KEYS) {
    return {
      ok: false,
      errors: [
        themeError(
          "form",
          "input_too_large",
          t("appearance.validation.themeTooManyFields", { max: MAX_THEME_DEFINITION_KEYS }),
        ),
      ],
    };
  }

  const rootPrototypeErrors = prototypeKeyErrors(input, "");
  if (rootPrototypeErrors.length > 0) return { ok: false, errors: rootPrototypeErrors };

  const schemaKind = classifyThemeSchemaVersion(input.schemaVersion);
  if (schemaKind === "legacy") {
    return {
      ok: false,
      errors: [
        themeError(
          "schemaVersion",
          "legacy_schema_version",
          t("appearance.validation.legacySchema"),
        ),
      ],
    };
  }
  if (schemaKind === "unsupported") {
    return {
      ok: false,
      errors: [
        themeError(
          "schemaVersion",
          "unsupported_schema_version",
          t("appearance.validation.unsupportedSchema", {
            versions: SUPPORTED_THEME_SCHEMA_VERSIONS.join(", "),
          }),
        ),
      ],
    };
  }

  const errors: ThemeValidationError[] = [];
  const allowReservedScheme = options?.allowReservedScheme === true;

  // Scheme and palette names reuse the v1 name rules. The reserved-scheme
  // check applies to the scheme name only, as in validateCustomSkin.
  const scheme = typeof input.scheme === "string" ? input.scheme.trim() : "";
  let schemeOk = true;
  const schemeError = skinNameError(t("appearance.validation.schemeLabel"), scheme);
  if (schemeError) {
    schemeOk = false;
    errors.push(themeError("scheme", "invalid_scheme", schemeError));
  } else if (isUnsafeThemeText(scheme)) {
    schemeOk = false;
    errors.push(
      themeError("scheme", "unsafe_text", t("appearance.validation.schemeUnsafe")),
    );
  } else if (!allowReservedScheme) {
    const reservedScheme = RESERVED_SCHEME_NAMES.find(
      (name) => name.toLowerCase() === scheme.toLowerCase(),
    );
    if (reservedScheme) {
      schemeOk = false;
      errors.push(
        themeError(
          "scheme",
          "reserved_scheme",
          t("appearance.validation.reservedScheme", { scheme: reservedScheme }),
        ),
      );
    }
  }

  const palette = typeof input.palette === "string" ? input.palette.trim() : "";
  let paletteOk = true;
  const paletteError = skinNameError(t("appearance.validation.paletteLabel"), palette);
  if (paletteError) {
    paletteOk = false;
    errors.push(themeError("palette", "invalid_palette", paletteError));
  } else if (isUnsafeThemeText(palette)) {
    paletteOk = false;
    errors.push(
      themeError("palette", "unsafe_text", t("appearance.validation.paletteUnsafe")),
    );
  }

  // id: optional, must equal the canonical {scheme}/{palette} value after trim.
  const canonicalId = scheme && palette ? canonicalSkinId(scheme, palette) : "";
  const id = canonicalId;
  let idOk = schemeOk && paletteOk;
  if (idOk && input.id !== undefined) {
    const providedId = typeof input.id === "string" ? input.id.trim() : null;
    if (providedId !== canonicalId) {
      idOk = false;
      errors.push(
        themeError("id", "invalid_id", t("appearance.validation.schemeIdFormat")),
      );
    }
  }

  if (idOk) {
    const existingIds = options?.existingIds ?? [];
    const excludeId = options?.excludeId;
    const duplicate = existingIds.some((existing) => existing === id && existing !== excludeId);
    if (duplicate) {
      idOk = false;
      errors.push(themeError("id", "duplicate_id", t("appearance.validation.duplicateScheme", { id })));
    }
  }

  // displayName: optional; trimmed, omitted when empty.
  let displayName: string | undefined;
  if (input.displayName !== undefined) {
    if (typeof input.displayName !== "string") {
      errors.push(
        themeError("displayName", "invalid_display_name", t("appearance.validation.displayNameString")),
      );
    } else {
      const trimmedName = input.displayName.trim();
      if (trimmedName.length > MAX_THEME_DISPLAY_NAME_LENGTH) {
        errors.push(
          themeError(
            "displayName",
            "invalid_display_name",
            t("appearance.validation.displayNameTooLong", {
              max: MAX_THEME_DISPLAY_NAME_LENGTH,
            }),
          ),
        );
      } else if (trimmedName.length > 0) {
        if (isUnsafeThemeText(trimmedName)) {
          errors.push(
            themeError(
              "displayName",
              "unsafe_text",
              t("appearance.validation.displayNameUnsafe"),
            ),
          );
        } else {
          displayName = trimmedName;
        }
      }
    }
  }

  const brightness =
    input.brightness === "light" || input.brightness === "dark" ? input.brightness : null;
  if (brightness === null) {
    errors.push(
      themeError("brightness", "invalid_brightness", t("appearance.validation.brightness")),
    );
  }

  // tokens: required 15-token object, no unknown keys, no prototype keys.
  let tokens: RequiredThemeTokens | undefined;
  const rawTokens = input.tokens;
  if (!isPlainObject(rawTokens)) {
    errors.push(themeError("tokens", "invalid_input", t("appearance.validation.tokensObject")));
  } else {
    const tokenPrototypeErrors = prototypeKeyErrors(rawTokens, "tokens");
    if (tokenPrototypeErrors.length > 0) {
      errors.push(...tokenPrototypeErrors);
      return { ok: false, errors };
    }

    const unknownTokenKeys = Object.keys(rawTokens)
      .filter((key) => !REQUIRED_TOKEN_KEY_SET.has(key))
      .sort();
    for (const key of unknownTokenKeys) {
      const label = truncateFieldKey(key);
      errors.push(
        themeError(`tokens.${label}`, "unknown_token", t("appearance.validation.unknownToken", { label })),
      );
    }

    const normalizedTokens: Partial<Record<RequiredTokenKey, string>> = {};
    for (const key of REQUIRED_TOKEN_KEYS) {
      if (!Object.hasOwn(rawTokens, key)) {
        errors.push(
          themeError(`tokens.${key}`, "missing_token", t("appearance.validation.missingToken", { key })),
        );
        continue;
      }
      const value = rawTokens[key];
      const opaque = OPAQUE_TOKEN_KEY_SET.has(key);
      const normalized = normalizeThemeColor(value, !opaque);
      if (normalized === null) {
        if (opaque && normalizeThemeColor(value, true) !== null) {
          errors.push(
            themeError(
              `tokens.${key}`,
              "opaque_token_alpha",
              t("appearance.validation.opaqueTokenAlpha", { key }),
            ),
          );
        } else {
          errors.push(
            themeError(
              `tokens.${key}`,
              "invalid_color",
              t("appearance.validation.colorHex8"),
            ),
          );
        }
        continue;
      }
      normalizedTokens[key] = normalized;
    }
    if (Object.keys(normalizedTokens).length === REQUIRED_TOKEN_KEYS.length) {
      tokens = normalizedTokens as RequiredThemeTokens;
    }
  }

  // overrides: optional; only the 25 derived color tokens are overridable.
  let overrides: ThemeTokenOverrides | undefined;
  const rawOverrides = input.overrides;
  if (rawOverrides !== undefined) {
    if (!isPlainObject(rawOverrides)) {
      errors.push(themeError("overrides", "invalid_input", t("appearance.validation.overridesObject")));
    } else {
      const overridePrototypeErrors = prototypeKeyErrors(rawOverrides, "overrides");
      if (overridePrototypeErrors.length > 0) {
        errors.push(...overridePrototypeErrors);
        return { ok: false, errors };
      }

      const ownOverrideKeys = Object.keys(rawOverrides);
      const ownOverrideKeySet = new Set(ownOverrideKeys);
      for (const key of [...ownOverrideKeys].sort()) {
        const label = truncateFieldKey(key);
        if (REQUIRED_TOKEN_KEY_SET.has(key)) {
          errors.push(
            themeError(
              `overrides.${label}`,
              "required_token_override",
              t("appearance.validation.requiredTokenOverride", { key }),
            ),
          );
        } else if (COMPOSITE_TOKEN_KEY_SET.has(key)) {
          errors.push(
            themeError(
              `overrides.${label}`,
              "composite_token_override",
              t("appearance.validation.compositeTokenOverride", { key }),
            ),
          );
        } else if (!SEMANTIC_TOKEN_KEY_SET.has(key)) {
          errors.push(
            themeError(
              `overrides.${label}`,
              "unknown_override_key",
              t("appearance.validation.unknownOverrideToken", { label }),
            ),
          );
        }
      }

      const normalizedOverrides: Partial<Record<OverridableTokenKey, string>> = {};
      for (const key of OVERRIDABLE_TOKEN_KEYS) {
        if (!ownOverrideKeySet.has(key)) continue;
        const normalized = normalizeThemeColor(rawOverrides[key], true);
        if (normalized === null) {
          errors.push(
            themeError(
              `overrides.${key}`,
              "invalid_color",
              t("appearance.validation.colorHex8"),
            ),
          );
          continue;
        }
        normalizedOverrides[key] = normalized;
      }
      if (Object.keys(normalizedOverrides).length > 0) overrides = normalizedOverrides;
    }
  }

  // source: optional plain-text provenance metadata; unknown keys are ignored.
  let source: ThemeSourceMetadata | undefined;
  const rawSource = input.source;
  if (rawSource !== undefined) {
    if (!isPlainObject(rawSource)) {
      errors.push(themeError("source", "invalid_input", t("appearance.validation.sourceObject")));
    } else if (Object.keys(rawSource).length > MAX_THEME_SOURCE_KEYS) {
      errors.push(
        themeError(
          "source",
          "input_too_large",
          t("appearance.validation.sourceTooManyFields", { max: MAX_THEME_SOURCE_KEYS }),
        ),
      );
      return { ok: false, errors };
    } else {
      const sourcePrototypeErrors = prototypeKeyErrors(rawSource, "source");
      if (sourcePrototypeErrors.length > 0) {
        errors.push(...sourcePrototypeErrors);
        return { ok: false, errors };
      }

      const normalizedSource: Partial<Record<ThemeSourceKey, string>> = {};
      for (const key of THEME_SOURCE_KEYS) {
        if (!Object.hasOwn(rawSource, key)) continue;
        const value = rawSource[key];
        if (value === undefined) continue;
        if (typeof value !== "string") {
          errors.push(
            themeError(
              `source.${key}`,
              "invalid_source_field",
              t("appearance.validation.sourceString"),
            ),
          );
          continue;
        }
        const trimmedValue = value.trim();
        if (trimmedValue.length === 0) continue;
        if (trimmedValue.length > MAX_THEME_SOURCE_FIELD_LENGTH) {
          errors.push(
            themeError(
              `source.${key}`,
              "invalid_source_field",
              t("appearance.validation.sourceTooLong", { max: MAX_THEME_SOURCE_FIELD_LENGTH }),
            ),
          );
          continue;
        }
        if (isUnsafeThemeText(trimmedValue)) {
          errors.push(
            themeError(
              `source.${key}`,
              "unsafe_text",
              t("appearance.validation.sourceUnsafe"),
            ),
          );
          continue;
        }
        normalizedSource[key] = trimmedValue;
      }
      if (Object.keys(normalizedSource).length > 0) source = normalizedSource;
    }
  }

  // Unknown top-level metadata keys are ignored and never copied to the output.
  if (errors.length > 0) return { ok: false, errors };

  const theme: ThemeDefinition = {
    schemaVersion: THEME_SCHEMA_VERSION,
    id,
    scheme,
    palette,
    ...(displayName !== undefined ? { displayName } : {}),
    brightness: brightness as Brightness,
    tokens: tokens as RequiredThemeTokens,
    ...(overrides !== undefined ? { overrides } : {}),
    ...(source !== undefined ? { source } : {}),
  };
  return { ok: true, theme };
}

function canonicalThemeRecord(theme: ThemeDefinition): Record<string, unknown> {
  const record: Record<string, unknown> = {
    schemaVersion: THEME_SCHEMA_VERSION,
    id: theme.id,
    scheme: theme.scheme,
    palette: theme.palette,
  };
  if (typeof theme.displayName === "string" && theme.displayName.length > 0) {
    record.displayName = theme.displayName;
  }
  record.brightness = theme.brightness;

  const tokens: Record<string, string> = {};
  for (const key of REQUIRED_TOKEN_KEYS) {
    tokens[key] = theme.tokens[key];
  }
  record.tokens = tokens;

  const overrides = theme.overrides;
  if (overrides) {
    const canonicalOverrides: Record<string, string> = {};
    for (const key of OVERRIDABLE_TOKEN_KEYS) {
      if (Object.hasOwn(overrides, key)) {
        const value = overrides[key];
        if (typeof value === "string") canonicalOverrides[key] = value;
      }
    }
    if (Object.keys(canonicalOverrides).length > 0) record.overrides = canonicalOverrides;
  }

  const source = theme.source;
  if (source) {
    const canonicalSource: Record<string, string> = {};
    for (const key of THEME_SOURCE_KEYS) {
      if (Object.hasOwn(source, key)) {
        const value = source[key];
        if (typeof value === "string" && value.length > 0) canonicalSource[key] = value;
      }
    }
    if (Object.keys(canonicalSource).length > 0) record.source = canonicalSource;
  }

  return record;
}

export function serializeThemeDefinition(theme: ThemeDefinition): string {
  return JSON.stringify(canonicalThemeRecord(theme));
}

export interface AppearanceStateV2 {
  readonly layout: LayoutId;
  readonly skinId: string;
  readonly customSkins: readonly ThemeDefinition[];
}

export const DEFAULT_APPEARANCE_V2: AppearanceStateV2 = {
  layout: DEFAULT_LAYOUT_ID,
  skinId: DEFAULT_SKIN_ID,
  customSkins: [],
};

export interface AppearanceRecordV2Options {
  readonly builtinSkinIds?: readonly string[];
}

function defaultAppearanceV2(): AppearanceStateV2 {
  return { layout: DEFAULT_LAYOUT_ID, skinId: DEFAULT_SKIN_ID, customSkins: [] };
}

export function parseAppearanceRecordV2(
  raw: string | null | undefined,
  options?: AppearanceRecordV2Options,
): AppearanceStateV2 {
  if (typeof raw !== "string" || raw.length === 0) return defaultAppearanceV2();
  if (raw.length > MAX_APPEARANCE_RECORD_LENGTH) return defaultAppearanceV2();

  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return defaultAppearanceV2();
  }
  if (!isPlainObject(parsed)) return defaultAppearanceV2();
  if (prototypeKeyErrors(parsed, "").length > 0) return defaultAppearanceV2();
  if (parsed.version !== APPEARANCE_STORAGE_VERSION_V2) return defaultAppearanceV2();

  const layout = resolveLayoutId(parsed.layout);
  const accepted: ThemeDefinition[] = [];
  const acceptedIds: string[] = [];
  if (Array.isArray(parsed.customSkins)) {
    for (const item of parsed.customSkins.slice(0, MAX_CUSTOM_THEMES)) {
      const result = parseThemeDefinition(item, { existingIds: acceptedIds });
      if (result.ok) {
        accepted.push(result.theme);
        acceptedIds.push(result.theme.id);
      }
    }
  }

  const builtinSkinIds = options?.builtinSkinIds ?? BUILTIN_SKIN_IDS;
  const candidateSkin = parsed.skin;
  const skinId =
    typeof candidateSkin === "string" &&
    (builtinSkinIds.includes(candidateSkin) || acceptedIds.includes(candidateSkin))
      ? candidateSkin
      : DEFAULT_SKIN_ID;

  return { layout, skinId, customSkins: accepted };
}

export function serializeAppearanceRecordV2(
  state: AppearanceStateV2,
  options?: AppearanceRecordV2Options,
): string {
  const accepted: ThemeDefinition[] = [];
  const acceptedIds: string[] = [];
  const customSkins = Array.isArray(state.customSkins)
    ? state.customSkins.slice(0, MAX_CUSTOM_THEMES)
    : [];
  for (const item of customSkins) {
    const result = parseThemeDefinition(item, { existingIds: acceptedIds });
    if (result.ok) {
      accepted.push(result.theme);
      acceptedIds.push(result.theme.id);
    }
  }

  const builtinSkinIds = options?.builtinSkinIds ?? BUILTIN_SKIN_IDS;
  const candidateSkin = state.skinId;
  const skin =
    typeof candidateSkin === "string" &&
    (builtinSkinIds.includes(candidateSkin) || acceptedIds.includes(candidateSkin))
      ? candidateSkin
      : DEFAULT_SKIN_ID;

  return JSON.stringify({
    version: APPEARANCE_STORAGE_VERSION_V2,
    layout: resolveLayoutId(state.layout),
    skin,
    customSkins: accepted.map((theme) => canonicalThemeRecord(theme)),
  });
}

// ---------------------------------------------------------------------------
// Theme schema v2: deterministic Token Resolver (#128). Purely additive on top
// of the #126 declarations and #127 validation/serialization; the v1 palette
// skin contract above stays unchanged.
// ---------------------------------------------------------------------------

export interface ThemeTokenInput {
  readonly schemaVersion?: ThemeSchemaVersion;
  readonly tokens: RequiredThemeTokens;
  readonly overrides?: ThemeTokenOverrides;
}

export type ThemeTokenResolution =
  | { readonly ok: true; readonly theme: ResolvedTheme }
  | { readonly ok: false; readonly errors: readonly ThemeValidationError[] };

const DERIVED_TOKEN_DEPENDENCY_SOURCE: Readonly<
  Record<DerivedTokenKey, readonly SemanticTokenKey[]>
> = {
  "text-subtle": ["text-muted", "base"],
  "text-disabled": ["text-muted", "base"],
  "primary-hover": ["primary", "text"],
  "primary-active": ["primary", "text"],
  "primary-soft": ["primary", "base"],
  "danger-bg": ["danger", "base"],
  "danger-border": ["danger", "base"],
  "on-danger": ["danger", "base", "text", "bg"],
  "warning-bg": ["warning", "base"],
  "warning-border": ["warning", "base"],
  "on-warning": ["warning", "base", "text", "bg"],
  "success-bg": ["success", "base"],
  "success-border": ["success", "base"],
  "on-success": ["success", "base", "text", "bg"],
  "info-bg": ["info", "base"],
  "info-border": ["info", "base"],
  "on-info": ["info", "base", "text", "bg"],
  "input-bg": ["base"],
  "input-border": ["border-strong", "text-muted"],
  "overlay-bg": ["base"],
  backdrop: ["bg"],
  scrim: ["bg"],
  "scrim-end": ["scrim"],
  shadow: ["bg"],
  "text-shadow": ["base"],
  "stage-bg": ["base", "surface-2", "surface"],
};

// Deep-frozen dependency graph in canonical DERIVED_TOKEN_KEYS order.
export const DERIVED_TOKEN_DEPENDENCIES: Readonly<
  Record<DerivedTokenKey, readonly SemanticTokenKey[]>
> = Object.freeze(
  Object.fromEntries(
    DERIVED_TOKEN_KEYS.map((token) => [
      token,
      Object.freeze([...DERIVED_TOKEN_DEPENDENCY_SOURCE[token]]),
    ]),
  ) as Record<DerivedTokenKey, readonly SemanticTokenKey[]>,
);

type TokenGraphErrorCode = "unknown_dependency" | "circular_dependency";

class TokenGraphError extends Error {
  readonly code: TokenGraphErrorCode;

  constructor(code: TokenGraphErrorCode, message: string) {
    super(message);
    this.name = "TokenGraphError";
    this.code = code;
  }
}

function orderTokenGraph(dependencies: Readonly<Record<string, readonly string[]>>): string[] {
  const keys = Object.keys(dependencies);
  const keySet = new Set(keys);
  const order: string[] = [];
  const state = new Map<string, "visiting" | "visited">();
  const stack: string[] = [];

  const visit = (key: string): void => {
    const current = state.get(key);
    if (current === "visited") return;
    if (current === "visiting") {
      const start = stack.indexOf(key);
      const cyclePath = [...stack.slice(start), key].join(" -> ");
      throw new TokenGraphError(
        "circular_dependency",
        t("appearance.validation.circularDependency", { path: cyclePath }),
      );
    }
    state.set(key, "visiting");
    stack.push(key);
    for (const dependency of dependencies[key]) {
      if (keySet.has(dependency)) {
        visit(dependency);
      } else if (!REQUIRED_TOKEN_KEY_SET.has(dependency)) {
        throw new TokenGraphError(
          "unknown_dependency",
          t("appearance.validation.unknownDependency", { dependency }),
        );
      }
    }
    stack.pop();
    state.set(key, "visited");
    order.push(key);
  };

  for (const key of keys) visit(key);
  return order;
}

export function resolveDerivedTokenOrder(
  dependencies: Readonly<Record<string, readonly string[]>> = DERIVED_TOKEN_DEPENDENCIES,
): string[] {
  return orderTokenGraph(dependencies);
}

export function pickContrast(background: string, candidates: readonly string[]): string {
  if (candidates.length === 0) {
    throw new Error(t("appearance.validation.contrastCandidatesEmpty"));
  }
  let best = candidates[0];
  let bestRatio = contrastRatio(best, background);
  for (let index = 1; index < candidates.length; index += 1) {
    const candidate = candidates[index];
    const ratio = contrastRatio(candidate, background);
    if (ratio > bestRatio) {
      best = candidate;
      bestRatio = ratio;
    }
  }
  return best;
}

const RGBA_COLOR_PATTERN = /^rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*[0-9]*\.?[0-9]+\s*\)$/i;
const HEX_RGB_COLOR_PATTERN = /^#?([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?$/;

function alphaColor(color: string, alpha: number): string {
  const trimmed = color.trim();
  let r: number;
  let g: number;
  let b: number;
  const rgbaMatch = RGBA_COLOR_PATTERN.exec(trimmed);
  if (rgbaMatch) {
    r = Number.parseInt(rgbaMatch[1], 10);
    g = Number.parseInt(rgbaMatch[2], 10);
    b = Number.parseInt(rgbaMatch[3], 10);
  } else {
    const hexMatch = HEX_RGB_COLOR_PATTERN.exec(trimmed);
    if (!hexMatch) {
      throw new Error(t("appearance.validation.alphaColorInvalid", { color }));
    }
    const hex = hexMatch[1];
    r = Number.parseInt(hex.slice(0, 2), 16);
    g = Number.parseInt(hex.slice(2, 4), 16);
    b = Number.parseInt(hex.slice(4, 6), 16);
  }
  if (r > 255 || g > 255 || b > 255) {
    throw new Error(t("appearance.validation.alphaColorRange", { color }));
  }
  return `rgba(${r}, ${g}, ${b}, ${Math.max(0, Math.min(1, alpha))})`;
}

function computeDerivedToken(
  token: DerivedTokenKey,
  readToken: (key: SemanticTokenKey) => string,
): string {
  switch (token) {
    case "text-subtle":
      return mixColors(readToken("text-muted"), readToken("base"), 0.72);
    case "text-disabled":
      return mixColors(readToken("text-muted"), readToken("base"), 0.45);
    case "primary-hover":
      return mixColors(readToken("primary"), readToken("text"), 0.12);
    case "primary-active":
      return mixColors(readToken("primary"), readToken("text"), 0.24);
    case "primary-soft":
      return mixColors(readToken("primary"), readToken("base"), 0.18);
    case "danger-bg":
      return mixColors(readToken("danger"), readToken("base"), 0.16);
    case "danger-border":
      return mixColors(readToken("danger"), readToken("base"), 0.45);
    case "on-danger":
      return pickContrast(readToken("danger"), [
        readToken("base"),
        readToken("text"),
        readToken("bg"),
      ]);
    case "warning-bg":
      return mixColors(readToken("warning"), readToken("base"), 0.22);
    case "warning-border":
      return mixColors(readToken("warning"), readToken("base"), 0.5);
    case "on-warning":
      return pickContrast(readToken("warning"), [
        readToken("base"),
        readToken("text"),
        readToken("bg"),
      ]);
    case "success-bg":
      return mixColors(readToken("success"), readToken("base"), 0.18);
    case "success-border":
      return mixColors(readToken("success"), readToken("base"), 0.45);
    case "on-success":
      return pickContrast(readToken("success"), [
        readToken("base"),
        readToken("text"),
        readToken("bg"),
      ]);
    case "info-bg":
      return mixColors(readToken("info"), readToken("base"), 0.16);
    case "info-border":
      return mixColors(readToken("info"), readToken("base"), 0.45);
    case "on-info":
      return pickContrast(readToken("info"), [
        readToken("base"),
        readToken("text"),
        readToken("bg"),
      ]);
    case "input-bg":
      return alphaColor(readToken("base"), 0.55);
    case "input-border":
      return alphaColor(mixColors(readToken("border-strong"), readToken("text-muted"), 0.5), 0.6);
    case "overlay-bg":
      return alphaColor(readToken("base"), 0.92);
    case "backdrop":
      return alphaColor(readToken("bg"), 0.5);
    case "scrim":
      return alphaColor(readToken("bg"), 0.72);
    case "scrim-end":
      return alphaColor(readToken("scrim"), 0);
    case "shadow":
      return alphaColor(readToken("bg"), 0.35);
    case "text-shadow":
      return alphaColor(readToken("base"), 0.85);
    case "stage-bg":
      return `radial-gradient(circle at 50% 24%, ${mixColors(
        readToken("base"),
        readToken("surface-2"),
        0.85,
      )} 0%, ${readToken("surface")} 100%)`;
    default:
      throw new Error(t("appearance.validation.unknownDerivedToken", { token: String(token) }));
  }
}

export function resolveThemeTokens(input: ThemeTokenInput): ThemeTokenResolution {
  if (!isPlainObject(input)) {
    return {
      ok: false,
      errors: [themeError("form", "invalid_input", t("appearance.validation.tokenInputObject"))],
    };
  }
  const record: Record<string, unknown> = input;
  const rootPrototypeErrors = prototypeKeyErrors(record, "");
  if (rootPrototypeErrors.length > 0) return { ok: false, errors: rootPrototypeErrors };

  const errors: ThemeValidationError[] = [];

  const rawSchemaVersion = record.schemaVersion;
  if (rawSchemaVersion !== undefined) {
    const schemaKind = classifyThemeSchemaVersion(rawSchemaVersion);
    if (schemaKind === "legacy") {
      errors.push(
        themeError(
          "schemaVersion",
          "legacy_schema_version",
          t("appearance.validation.legacySchema"),
        ),
      );
    } else if (schemaKind === "unsupported") {
      errors.push(
        themeError(
          "schemaVersion",
          "unsupported_schema_version",
          t("appearance.validation.unsupportedSchema", {
            versions: SUPPORTED_THEME_SCHEMA_VERSIONS.join(", "),
          }),
        ),
      );
    }
  }

  let requiredTokens: RequiredThemeTokens | undefined;
  const rawTokens = record.tokens;
  if (!isPlainObject(rawTokens)) {
    errors.push(themeError("tokens", "invalid_input", t("appearance.validation.tokensObject")));
  } else {
    const tokenPrototypeErrors = prototypeKeyErrors(rawTokens, "tokens");
    if (tokenPrototypeErrors.length > 0) {
      errors.push(...tokenPrototypeErrors);
      return { ok: false, errors };
    }

    const unknownTokenKeys = Object.keys(rawTokens)
      .filter((key) => !REQUIRED_TOKEN_KEY_SET.has(key))
      .sort();
    for (const key of unknownTokenKeys) {
      const label = truncateFieldKey(key);
      errors.push(
        themeError(`tokens.${label}`, "unknown_token", t("appearance.validation.unknownToken", { label })),
      );
    }

    const normalizedTokens: Partial<Record<RequiredTokenKey, string>> = {};
    for (const key of REQUIRED_TOKEN_KEYS) {
      if (!Object.hasOwn(rawTokens, key)) {
        errors.push(
          themeError(`tokens.${key}`, "missing_token", t("appearance.validation.missingToken", { key })),
        );
        continue;
      }
      const value = rawTokens[key];
      const opaque = OPAQUE_TOKEN_KEY_SET.has(key);
      const normalized = normalizeThemeColor(value, !opaque);
      if (normalized === null) {
        if (opaque && normalizeThemeColor(value, true) !== null) {
          errors.push(
            themeError(
              `tokens.${key}`,
              "opaque_token_alpha",
              t("appearance.validation.opaqueTokenAlpha", { key }),
            ),
          );
        } else {
          errors.push(
            themeError(
              `tokens.${key}`,
              "invalid_color",
              t("appearance.validation.colorHex8"),
            ),
          );
        }
        continue;
      }
      normalizedTokens[key] = normalized;
    }
    if (Object.keys(normalizedTokens).length === REQUIRED_TOKEN_KEYS.length) {
      requiredTokens = normalizedTokens as RequiredThemeTokens;
    }
  }

  let overrides: Partial<Record<DerivedTokenKey, string>> | undefined;
  const rawOverrides = record.overrides;
  if (rawOverrides !== undefined) {
    if (!isPlainObject(rawOverrides)) {
      errors.push(themeError("overrides", "invalid_input", t("appearance.validation.overridesObject")));
    } else {
      const overridePrototypeErrors = prototypeKeyErrors(rawOverrides, "overrides");
      if (overridePrototypeErrors.length > 0) {
        errors.push(...overridePrototypeErrors);
        return { ok: false, errors };
      }

      const ownOverrideKeys = Object.keys(rawOverrides);
      const ownOverrideKeySet = new Set(ownOverrideKeys);
      for (const key of [...ownOverrideKeys].sort()) {
        const label = truncateFieldKey(key);
        if (REQUIRED_TOKEN_KEY_SET.has(key)) {
          errors.push(
            themeError(
              `overrides.${label}`,
              "required_token_override",
              t("appearance.validation.requiredTokenOverride", { key }),
            ),
          );
        } else if (COMPOSITE_TOKEN_KEY_SET.has(key)) {
          errors.push(
            themeError(
              `overrides.${label}`,
              "composite_token_override",
              t("appearance.validation.compositeTokenOverride", { key }),
            ),
          );
        } else if (!SEMANTIC_TOKEN_KEY_SET.has(key)) {
          errors.push(
            themeError(
              `overrides.${label}`,
              "unknown_override_key",
              t("appearance.validation.unknownOverrideToken", { label }),
            ),
          );
        }
      }

      const normalizedOverrides: Partial<Record<DerivedTokenKey, string>> = {};
      for (const key of OVERRIDABLE_TOKEN_KEYS) {
        if (!ownOverrideKeySet.has(key)) continue;
        const normalized = normalizeThemeColor(rawOverrides[key], true);
        if (normalized === null) {
          errors.push(
            themeError(
              `overrides.${key}`,
              "invalid_color",
              t("appearance.validation.colorHex8"),
            ),
          );
          continue;
        }
        normalizedOverrides[key] = normalized;
      }
      if (Object.keys(normalizedOverrides).length > 0) overrides = normalizedOverrides;
    }
  }

  if (errors.length > 0) return { ok: false, errors };
  if (!requiredTokens) {
    return {
      ok: false,
      errors: [themeError("tokens", "invalid_input", t("appearance.validation.tokensObject"))],
    };
  }

  try {
    orderTokenGraph(DERIVED_TOKEN_DEPENDENCIES);
  } catch (error) {
    const message =
      error instanceof Error
        ? error.message
        : t("appearance.validation.dependencyGraphFailed");
    const code: ThemeValidationErrorCode =
      error instanceof TokenGraphError ? error.code : "circular_dependency";
    return { ok: false, errors: [themeError("tokens", code, message)] };
  }

  const resolvedTokens: Partial<Record<SemanticTokenKey, string>> = {};
  for (const key of REQUIRED_TOKEN_KEYS) {
    resolvedTokens[key] = requiredTokens[key];
  }
  const readToken = (key: SemanticTokenKey): string => {
    const value = resolvedTokens[key];
    if (value === undefined) {
      throw new Error(t("appearance.validation.tokenUnresolvable", { key }));
    }
    return value;
  };

  for (const token of DERIVED_TOKEN_KEYS) {
    if (overrides && Object.hasOwn(overrides, token)) {
      const overrideValue = overrides[token];
      if (typeof overrideValue === "string") {
        resolvedTokens[token] = overrideValue;
        continue;
      }
    }
    resolvedTokens[token] = computeDerivedToken(token, readToken);
  }

  const themeRecord = {} as Record<SemanticTokenKey, string>;
  for (const key of SEMANTIC_TOKEN_KEYS) {
    const value = resolvedTokens[key];
    if (value === undefined) {
      throw new Error(t("appearance.validation.tokenUnresolvable", { key }));
    }
    themeRecord[key] = value;
  }
  const theme: ResolvedTheme = Object.freeze(themeRecord);
  return { ok: true, theme };
}

export function resolvedThemeCssVariables(theme: ResolvedTheme): Readonly<Record<string, string>> {
  const variables: Record<string, string> = {};
  for (const token of SEMANTIC_TOKEN_KEYS) {
    const value = Object.hasOwn(theme, token) ? theme[token] : undefined;
    if (typeof value !== "string" || value.trim().length === 0) {
      throw new Error(t("appearance.validation.resolvedTokenMissing", { token }));
    }
    variables[TOKEN_CSS_VAR_NAMES[token]] = value;
  }
  return Object.freeze(variables);
}

// ---------------------------------------------------------------------------
// Theme schema v2: legacy Catppuccin palette adapter and v1 -> v2 migration
// (#129). Purely additive on top of the #126-#128 declarations; the v1 palette
// skin contract above stays unchanged.
// ---------------------------------------------------------------------------

export const APPEARANCE_V1_BACKUP_KEY = "pda:appearance:v1-backup";

// docs/COLOR_SCHEME.md §5.1: legacy 26-color palette key -> required v2 token.
export const LEGACY_PALETTE_TOKEN_MAP: Readonly<Record<RequiredTokenKey, PaletteColorKey>> =
  Object.freeze({
    bg: "crust",
    base: "base",
    surface: "mantle",
    "surface-2": "surface0",
    text: "text",
    "text-muted": "subtext1",
    "on-primary": "base",
    primary: "mauve",
    focus: "blue",
    danger: "red",
    warning: "yellow",
    success: "green",
    info: "blue",
    border: "surface1",
    "border-strong": "surface2",
  });

// The v1 `--color-input-border` token was `rgba(overlay0, 0.6)`. `overlay0` is
// not a required v2 token, so the legacy value is kept as an explicit
// `input-border` override with the equivalent 8-digit hex alpha
// (0.6 * 255 = 153 = 0x99).
export const LEGACY_INPUT_BORDER_ALPHA_HEX = "99";

export const CATPPUCCIN_SOURCE_METADATA: ThemeSourceMetadata = Object.freeze({
  scheme: CATPPUCCIN_SCHEME,
  license: "MIT",
  attribution: "Copyright (c) 2021 Catppuccin",
});

export interface LegacySkinAdaptationOptions {
  readonly allowReservedScheme?: boolean;
  readonly existingIds?: readonly string[];
  readonly excludeId?: string;
}

export type LegacySkinAdaptation =
  | { readonly ok: true; readonly theme: ThemeDefinition }
  | { readonly ok: false; readonly errors: readonly ThemeValidationError[] };

export function isLegacyColorSkin(input: unknown): boolean {
  if (!isPlainObject(input)) return false;
  return classifyThemeSchemaVersion(input.schemaVersion) === "legacy" && isPlainObject(input.colors);
}

export function adaptLegacyColorSkinToV2(
  input: unknown,
  options?: LegacySkinAdaptationOptions,
): LegacySkinAdaptation {
  if (!isPlainObject(input)) {
    return {
      ok: false,
      errors: [themeError("form", "invalid_input", t("appearance.validation.legacySkinObject"))],
    };
  }

  const schemaKind = classifyThemeSchemaVersion(input.schemaVersion);
  if (schemaKind === "supported") {
    return {
      ok: false,
      errors: [
        themeError(
          "schemaVersion",
          "invalid_input",
          t("appearance.validation.alreadyV2"),
        ),
      ],
    };
  }
  if (schemaKind === "unsupported") {
    return {
      ok: false,
      errors: [
        themeError(
          "schemaVersion",
          "unsupported_schema_version",
          t("appearance.validation.unsupportedSchema", {
            versions: SUPPORTED_THEME_SCHEMA_VERSIONS.join(", "),
          }),
        ),
      ],
    };
  }

  const colors = parsePaletteColors(input.colors);
  if (!colors) {
    return {
      ok: false,
      errors: [themeError("tokens", "invalid_color", t("appearance.validation.legacyPaletteInvalid"))],
    };
  }

  const tokens: Record<string, string> = {};
  for (const key of REQUIRED_TOKEN_KEYS) {
    tokens[key] = colors[LEGACY_PALETTE_TOKEN_MAP[key]];
  }

  const candidate: Record<string, unknown> = {
    schemaVersion: THEME_SCHEMA_VERSION,
    scheme: input.scheme,
    palette: input.palette,
    brightness: input.brightness,
    tokens,
    overrides: { "input-border": `${colors.overlay0}${LEGACY_INPUT_BORDER_ALPHA_HEX}` },
  };
  if (typeof input.id === "string" && input.id.trim().length > 0) {
    candidate.id = input.id;
  }
  const scheme = typeof input.scheme === "string" ? input.scheme.trim() : "";
  if (scheme === CATPPUCCIN_SCHEME) {
    candidate.source = CATPPUCCIN_SOURCE_METADATA;
  }

  const validation = parseThemeDefinition(candidate, {
    allowReservedScheme: options?.allowReservedScheme === true,
    existingIds: options?.existingIds ?? [],
    excludeId: options?.excludeId,
  });
  if (!validation.ok) return { ok: false, errors: validation.errors };
  return { ok: true, theme: validation.theme };
}

export type AppearanceRecordMigration =
  | {
      readonly ok: true;
      readonly migrated: boolean;
      readonly record: string | null;
      readonly backup: string | null;
      readonly state: AppearanceStateV2;
    }
  | { readonly ok: false; readonly errors: readonly ThemeValidationError[] };

function noopAppearanceMigration(): AppearanceRecordMigration {
  return {
    ok: true,
    migrated: false,
    record: null,
    backup: null,
    state: defaultAppearanceV2(),
  };
}

export function migrateAppearanceRecordToV2(
  raw: string | null | undefined,
): AppearanceRecordMigration {
  if (typeof raw !== "string" || raw.length === 0) return noopAppearanceMigration();
  if (raw.length > MAX_APPEARANCE_RECORD_LENGTH) return noopAppearanceMigration();

  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return noopAppearanceMigration();
  }
  if (!isPlainObject(parsed)) return noopAppearanceMigration();
  if (prototypeKeyErrors(parsed, "").length > 0) return noopAppearanceMigration();

  // Already migrated: return the record unchanged so the migration is idempotent.
  if (parsed.version === APPEARANCE_STORAGE_VERSION_V2) {
    return {
      ok: true,
      migrated: false,
      record: raw,
      backup: null,
      state: parseAppearanceRecordV2(raw),
    };
  }
  // Only version 1 (or an omitted version) is a legacy record.
  if (parsed.version !== undefined && parsed.version !== APPEARANCE_STORAGE_VERSION) {
    return {
      ok: false,
      errors: [
        themeError(
          "version",
          "unsupported_schema_version",
          t("appearance.validation.unsupportedRecordVersion", {
            versions: `${APPEARANCE_STORAGE_VERSION}, ${APPEARANCE_STORAGE_VERSION_V2}`,
          }),
        ),
      ],
    };
  }

  const acceptedThemes: ThemeDefinition[] = [];
  const acceptedIds: string[] = [];
  const acceptedLegacySkins: ColorSkin[] = [];

  const rawCustomSkins = Array.isArray(parsed.customSkins) ? parsed.customSkins : [];
  const entries = rawCustomSkins.slice(0, MAX_CUSTOM_THEMES);
  for (let index = 0; index < entries.length; index += 1) {
    const item = entries[index];
    // Non-object entries were ignored by the v1 reader; keep ignoring them.
    if (!isPlainObject(item)) continue;

    const schemaKind = classifyThemeSchemaVersion(item.schemaVersion);
    if (schemaKind === "unsupported") {
      // Cannot convert an unknown schema version; abort so v1 is preserved.
      return {
        ok: false,
        errors: [
          themeError(
            `customSkins[${index}].schemaVersion`,
            "unsupported_schema_version",
            t("appearance.validation.unsupportedSchema", {
              versions: `${APPEARANCE_STORAGE_VERSION}, ${APPEARANCE_STORAGE_VERSION_V2}`,
            }),
          ),
        ],
      };
    }
    if (schemaKind === "supported") {
      const result = parseThemeDefinition(item, { existingIds: acceptedIds });
      if (result.ok) {
        acceptedThemes.push(result.theme);
        acceptedIds.push(result.theme.id);
      }
      continue;
    }

    // Legacy v1 26-color skin: validate with the v1 rules first so entries the
    // v1 reader ignored stay ignored (parseCustomSkins semantics).
    const legacyValidation = validateCustomSkin(item, [...BUILTIN_SKINS, ...acceptedLegacySkins]);
    if (!legacyValidation.ok) continue;

    const adaptation = adaptLegacyColorSkinToV2(legacyValidation.skin, {
      existingIds: acceptedIds,
    });
    if (!adaptation.ok) {
      // The v1-valid skin cannot be represented in v2 (e.g. unsafe text);
      // abort so the original v1 record is never overwritten.
      return {
        ok: false,
        errors: adaptation.errors.map((error) => ({
          field: `customSkins[${index}].${error.field}`,
          code: error.code,
          message: error.message,
        })),
      };
    }
    acceptedLegacySkins.push(legacyValidation.skin);
    acceptedThemes.push(adaptation.theme);
    acceptedIds.push(adaptation.theme.id);
  }

  const candidateSkin = parsed.skin;
  const skin =
    typeof candidateSkin === "string" &&
    (BUILTIN_SKIN_IDS.includes(candidateSkin) || acceptedIds.includes(candidateSkin))
      ? candidateSkin
      : DEFAULT_SKIN_ID;

  const recordV2 = serializeAppearanceRecordV2({
    layout: resolveLayoutId(parsed.layout),
    skinId: skin,
    customSkins: acceptedThemes,
  });

  return {
    ok: true,
    migrated: true,
    record: recordV2,
    backup: raw,
    state: parseAppearanceRecordV2(recordV2),
  };
}

export interface AppearanceMigrationStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

export interface StoredAppearanceMigrationOptions {
  readonly storage?: AppearanceMigrationStorage;
}

export type AppearanceMigrationError =
  | { readonly kind: "theme"; readonly errors: readonly ThemeValidationError[] }
  | { readonly kind: "storage"; readonly message: string };

export type StoredAppearanceMigrationResult =
  | { readonly status: "migrated"; readonly state: AppearanceStateV2 }
  | { readonly status: "unchanged"; readonly state: AppearanceStateV2 }
  | {
      readonly status: "failed";
      readonly state: AppearanceStateV2;
      readonly error: AppearanceMigrationError;
    };

function defaultAppearanceStorage(): AppearanceMigrationStorage | null {
  if (typeof window === "undefined") return null;
  try {
    const storage = window.localStorage;
    if (!storage) return null;
    return {
      getItem: (key: string) => storage.getItem(key),
      setItem: (key: string, value: string) => storage.setItem(key, value),
    };
  } catch {
    return null;
  }
}

function storageFailureMessage(context: string, error: unknown): string {
  const detail = error instanceof Error && error.message.length > 0 ? `: ${error.message}` : "";
  return `${context}${detail}`;
}

function failedAppearanceMigration(
  error: AppearanceMigrationError,
): StoredAppearanceMigrationResult {
  return { status: "failed", state: defaultAppearanceV2(), error };
}

export function migrateStoredAppearanceToV2(
  options?: StoredAppearanceMigrationOptions,
): StoredAppearanceMigrationResult {
  const storage = options?.storage ?? defaultAppearanceStorage();
  if (!storage) return { status: "unchanged", state: defaultAppearanceV2() };

  let raw: string | null;
  try {
    raw = storage.getItem(APPEARANCE_STORAGE_KEY);
  } catch (error) {
    return failedAppearanceMigration({
      kind: "storage",
      message: storageFailureMessage(t("appearance.storage.readFailed"), error),
    });
  }
  if (typeof raw !== "string" || raw.length === 0) {
    return { status: "unchanged", state: defaultAppearanceV2() };
  }
  const rawRecord = raw;

  const migration = migrateAppearanceRecordToV2(rawRecord);
  if (!migration.ok) {
    return failedAppearanceMigration({ kind: "theme", errors: migration.errors });
  }
  const recordV2 = migration.record;
  if (!migration.migrated || recordV2 === null) {
    return { status: "unchanged", state: migration.state };
  }

  // Backup before overwriting, and never replace an existing backup.
  let existingBackup: string | null;
  try {
    existingBackup = storage.getItem(APPEARANCE_V1_BACKUP_KEY);
  } catch (error) {
    return failedAppearanceMigration({
      kind: "storage",
      message: storageFailureMessage(t("appearance.storage.backupReadFailed"), error),
    });
  }
  if (typeof existingBackup !== "string" || existingBackup.length === 0) {
    try {
      storage.setItem(APPEARANCE_V1_BACKUP_KEY, rawRecord);
    } catch (error) {
      return failedAppearanceMigration({
        kind: "storage",
        message: storageFailureMessage(t("appearance.storage.backupWriteFailed"), error),
      });
    }
  }

  const rollback = (): void => {
    try {
      storage.setItem(APPEARANCE_STORAGE_KEY, rawRecord);
    } catch {
      // The original v1 record stays in place when rollback cannot be written.
    }
  };

  try {
    storage.setItem(APPEARANCE_STORAGE_KEY, recordV2);
  } catch (error) {
    rollback();
    return failedAppearanceMigration({
      kind: "storage",
      message: storageFailureMessage(t("appearance.storage.v2WriteFailed"), error),
    });
  }

  let readBack: string | null;
  try {
    readBack = storage.getItem(APPEARANCE_STORAGE_KEY);
  } catch (error) {
    rollback();
    return failedAppearanceMigration({
      kind: "storage",
      message: storageFailureMessage(t("appearance.storage.v2VerifyFailed"), error),
    });
  }
  if (readBack !== recordV2) {
    rollback();
    return failedAppearanceMigration({
      kind: "storage",
      message: t("appearance.storage.v2Mismatch"),
    });
  }

  return { status: "migrated", state: migration.state };
}

// ---------------------------------------------------------------------------
// Theme schema v2: resolved theme facade for UI consumers (#130). Purely
// additive on top of the v1 palette skin contract and the v2 schema, resolver
// and legacy adapter above; none of those contracts change here.
// ---------------------------------------------------------------------------

export type ThemeSkin = ColorSkin | ThemeDefinition;

// `resolveThemeTokens` validates the token set and overrides at runtime, so a
// v2 Theme Definition only needs to be recognised as a plain v2 object here.
function isV2ThemeDefinitionLike(value: unknown): value is ThemeDefinition {
  return (
    isPlainObject(value) &&
    value.schemaVersion === THEME_SCHEMA_VERSION &&
    isPlainObject(value.tokens)
  );
}

function resolveDefaultTheme(): ResolvedTheme {
  const adaptation = adaptLegacyColorSkinToV2(DEFAULT_SKIN, { allowReservedScheme: true });
  if (adaptation.ok) {
    const resolution = resolveThemeTokens(adaptation.theme);
    if (resolution.ok) return resolution.theme;
  }
  throw new Error(t("appearance.validation.defaultThemeUnresolvable"));
}

// Resolves any skin (legacy v1 26-color palette or v2 Theme Definition) into a
// complete Resolved Theme. Any failure falls back to the default skin
// (Catppuccin/Latte), which is itself adapted and resolved through the same
// v2 path.
export function resolveSkinTheme(skin: ThemeSkin): ResolvedTheme {
  try {
    if (isLegacyColorSkin(skin)) {
      const adaptation = adaptLegacyColorSkinToV2(skin, { allowReservedScheme: true });
      if (adaptation.ok) {
        const resolution = resolveThemeTokens(adaptation.theme);
        if (resolution.ok) return resolution.theme;
      }
    } else if (isV2ThemeDefinitionLike(skin)) {
      const resolution = resolveThemeTokens(skin);
      if (resolution.ok) return resolution.theme;
    }
  } catch {
    // Fall through to the default theme below.
  }
  return resolveDefaultTheme();
}

export function skinSwatchColors(skin: ThemeSkin): {
  readonly base: string;
  readonly text: string;
  readonly primary: string;
} {
  const theme = resolveSkinTheme(skin);
  return { base: theme.base, text: theme.text, primary: theme.primary };
}

export function themeColorFor(theme: ResolvedTheme): string {
  return theme.bg;
}

// ---------------------------------------------------------------------------
// Theme schema v2: user-defined skin editor interface (#131). Purely additive
// on top of the v1 palette skin contract and the v2 schema, resolver, legacy
// adapter, migration and facade above; none of those contracts change here.
// ---------------------------------------------------------------------------

// V2 storage helpers. The v2 reader/writer mirrors the v1 memory-fallback
// contract (readStoredAppearance / writeStoredAppearance) on top of the v2
// record format, and never rewrites a v1 record that cannot be migrated.
let memoryStateV2: AppearanceStateV2 | null = null;
let memoryDirtyV2 = false;

export function readStoredAppearanceV2(
  storage?: AppearanceMigrationStorage,
): AppearanceStateV2 {
  if (storage === undefined && memoryDirtyV2 && memoryStateV2) return memoryStateV2;
  const target = storage ?? defaultAppearanceStorage();
  const fallback =
    storage !== undefined ? defaultAppearanceV2() : (memoryStateV2 ?? defaultAppearanceV2());
  if (!target) return fallback;
  let raw: string | null;
  try {
    raw = target.getItem(APPEARANCE_STORAGE_KEY);
  } catch {
    return fallback;
  }
  if (typeof raw !== "string" || raw.length === 0) return fallback;
  const migration = migrateAppearanceRecordToV2(raw);
  if (migration.ok) return migration.state;
  return defaultAppearanceV2();
}

export function initializeStoredAppearanceV2(
  storage?: AppearanceMigrationStorage,
): AppearanceStateV2 {
  const result = migrateStoredAppearanceToV2(storage !== undefined ? { storage } : undefined);
  if (result.status === "failed") return readStoredAppearanceV2(storage);
  return result.state;
}

function isStoredAppearanceRecordV2(raw: string): boolean {
  try {
    const parsed: unknown = JSON.parse(raw);
    return isPlainObject(parsed) && parsed.version === APPEARANCE_STORAGE_VERSION_V2;
  } catch {
    return false;
  }
}

// Best-effort: preserve a pre-existing legacy (v1 or unreadable) record under
// the v1 backup key before a v2 write overwrites it, in case startup migration
// did not run. Never replaces an existing backup and never throws.
function backupLegacyAppearanceRecord(target: AppearanceMigrationStorage | null): void {
  if (!target) return;
  try {
    const existing = target.getItem(APPEARANCE_STORAGE_KEY);
    if (typeof existing !== "string" || existing.length === 0) return;
    if (isStoredAppearanceRecordV2(existing)) return;
    const backup = target.getItem(APPEARANCE_V1_BACKUP_KEY);
    if (typeof backup === "string" && backup.length > 0) return;
    target.setItem(APPEARANCE_V1_BACKUP_KEY, existing);
  } catch {
    // Backup is best-effort; a failed read/write must not block the main write.
  }
}

export function writeStoredAppearanceV2(
  state: AppearanceStateV2,
  storage?: AppearanceMigrationStorage,
): AppearanceStateV2 {
  const record = serializeAppearanceRecordV2({
    layout: resolveLayoutId(state.layout),
    skinId: resolveSkinIdV2(state.skinId, state.customSkins),
    customSkins: state.customSkins,
  });
  const persisted = parseAppearanceRecordV2(record);
  if (storage) {
    backupLegacyAppearanceRecord(storage);
    try {
      storage.setItem(APPEARANCE_STORAGE_KEY, record);
    } catch {
      // Storage write failures are non-fatal; the caller keeps the returned state.
    }
    return persisted;
  }
  backupLegacyAppearanceRecord(defaultAppearanceStorage());
  memoryStateV2 = persisted;
  const written = safeWriteStorage(record);
  memoryDirtyV2 = !written && typeof window !== "undefined";
  notifyAppearanceChange();
  return persisted;
}

export function clearAppearanceMemoryV2(): void {
  memoryStateV2 = null;
  memoryDirtyV2 = false;
}

// V2 skin id resolution against built-in ids and saved custom Theme Definitions.
export function resolveSkinIdV2(
  candidate: unknown,
  customThemes: readonly ThemeDefinition[] = [],
): string {
  if (
    typeof candidate === "string" &&
    (isBuiltinSkinId(candidate) || customThemes.some((theme) => theme.id === candidate))
  ) {
    return candidate;
  }
  return DEFAULT_SKIN_ID;
}

export function getSkinForId(
  id: string | null | undefined,
  customThemes: readonly ThemeDefinition[] = [],
): ThemeSkin {
  const custom = customThemes.find((theme) => theme.id === id);
  if (custom) return custom;
  const preset = BUILTIN_THEME_PRESETS.find((theme) => theme.id === id);
  if (preset) return preset;
  const builtin = BUILTIN_SKINS.find((skin) => skin.id === id);
  if (builtin) return builtin;
  return DEFAULT_SKIN;
}

// Editor model: the editable shape of a Theme Definition plus field errors
// mapped from ThemeValidationError for the editor form.
export interface ThemeEditorInput {
  readonly scheme: string;
  readonly palette: string;
  readonly brightness: Brightness;
  readonly tokens: Readonly<Record<RequiredTokenKey, string>>;
  readonly overrides: Readonly<Partial<Record<OverridableTokenKey, string>>>;
}

export interface ThemeEditorErrors {
  scheme?: string;
  palette?: string;
  brightness?: string;
  tokens?: Record<string, string>;
  overrides?: Record<string, string>;
  form?: string;
}

export type ThemeEditorValidation =
  | { readonly ok: true; readonly theme: ThemeDefinition }
  | { readonly ok: false; readonly errors: ThemeEditorErrors };

function emptyRequiredTokens(): Record<RequiredTokenKey, string> {
  const tokens = {} as Record<RequiredTokenKey, string>;
  for (const key of REQUIRED_TOKEN_KEYS) tokens[key] = "";
  return tokens;
}

export function emptyThemeEditorInput(): ThemeEditorInput {
  return {
    scheme: "",
    palette: "",
    brightness: "light",
    tokens: emptyRequiredTokens(),
    overrides: {},
  };
}

export function themeEditorInputFromTheme(theme: ThemeDefinition): ThemeEditorInput {
  const tokens = {} as Record<RequiredTokenKey, string>;
  for (const key of REQUIRED_TOKEN_KEYS) {
    tokens[key] = theme.tokens[key];
  }
  const overrides: Partial<Record<OverridableTokenKey, string>> = {};
  const sourceOverrides = theme.overrides;
  if (sourceOverrides) {
    for (const key of OVERRIDABLE_TOKEN_KEYS) {
      if (!Object.hasOwn(sourceOverrides, key)) continue;
      const value = sourceOverrides[key];
      if (typeof value === "string") overrides[key] = value;
    }
  }
  return {
    scheme: theme.scheme,
    palette: theme.palette,
    brightness: theme.brightness,
    tokens,
    overrides,
  };
}

// `<input type="color">` only accepts opaque `#rrggbb`, so an 8-digit token
// value drops its alpha channel and empty/invalid input falls back to black.
export function colorPickerValue(value: string | undefined | null): string {
  if (typeof value !== "string") return "#000000";
  const normalized = normalizeThemeColor(value, true);
  if (normalized === null) return "#000000";
  return normalized.slice(0, 7);
}

// Drops empty/whitespace-only override entries (and anything that is not an
// overridable token key) so the editor can pass the result to
// `resolveThemeTokens` for the live preview.
export function nonEmptyOverrides(
  overrides: Readonly<Partial<Record<OverridableTokenKey, string>>>,
): ThemeTokenOverrides {
  const result: Partial<Record<OverridableTokenKey, string>> = {};
  for (const key of OVERRIDABLE_TOKEN_KEYS) {
    if (!Object.hasOwn(overrides, key)) continue;
    const value = overrides[key];
    if (typeof value !== "string" || value.trim().length === 0) continue;
    result[key] = value;
  }
  return result;
}

export function themeEditorInputFromBuiltin(builtinId: string): ThemeEditorInput | null {
  const preset = BUILTIN_THEME_PRESETS.find((theme) => theme.id === builtinId);
  if (preset) {
    const input = themeEditorInputFromTheme(preset);
    return { ...input, scheme: "", palette: "" };
  }
  const skin = BUILTIN_SKINS.find((item) => item.id === builtinId);
  if (!skin) return null;
  const adaptation = adaptLegacyColorSkinToV2(skin, { allowReservedScheme: true });
  if (!adaptation.ok) return null;
  const input = themeEditorInputFromTheme(adaptation.theme);
  return { ...input, scheme: "", palette: "" };
}

function recordThemeError(
  errors: ThemeEditorErrors,
  field: string,
  message: string,
): void {
  if (field === "scheme") {
    if (errors.scheme === undefined) errors.scheme = message;
    return;
  }
  if (field === "palette" || field === "id") {
    if (errors.palette === undefined) errors.palette = message;
    return;
  }
  if (field === "brightness") {
    if (errors.brightness === undefined) errors.brightness = message;
    return;
  }
  if (field.startsWith("tokens.")) {
    const key = field.slice("tokens.".length);
    if (!errors.tokens) errors.tokens = {};
    if (!Object.hasOwn(errors.tokens, key)) errors.tokens[key] = message;
    return;
  }
  if (field.startsWith("overrides.")) {
    const key = field.slice("overrides.".length);
    if (!errors.overrides) errors.overrides = {};
    if (!Object.hasOwn(errors.overrides, key)) errors.overrides[key] = message;
    return;
  }
  if (errors.form === undefined) errors.form = message;
}

export function validateThemeEditorInput(
  input: ThemeEditorInput,
  existingIds: readonly string[],
  excludeId?: string,
): ThemeEditorValidation {
  const overrides: Record<string, string> = Object.fromEntries(
    Object.entries(input.overrides).filter(
      (entry): entry is [string, string] =>
        typeof entry[1] === "string" && entry[1].trim().length > 0,
    ),
  );
  const candidate: Record<string, unknown> = {
    schemaVersion: THEME_SCHEMA_VERSION,
    scheme: input.scheme,
    palette: input.palette,
    brightness: input.brightness,
    tokens: input.tokens,
    ...(Object.keys(overrides).length > 0 ? { overrides } : {}),
  };
  const result = parseThemeDefinition(candidate, { existingIds, excludeId });
  if (result.ok) return { ok: true, theme: result.theme };
  const errors: ThemeEditorErrors = {};
  for (const error of result.errors) {
    recordThemeError(errors, error.field, error.message);
  }
  return { ok: false, errors };
}

export type SaveCustomThemeResult =
  | { readonly ok: true; readonly state: AppearanceStateV2; readonly theme: ThemeDefinition }
  | { readonly ok: false; readonly errors: ThemeEditorErrors };

export function withCustomTheme(
  state: AppearanceStateV2,
  input: ThemeEditorInput,
  editingId?: string,
): SaveCustomThemeResult {
  const isEdit = typeof editingId === "string" && editingId.length > 0;
  if (isEdit) {
    if (isBuiltinSkinId(editingId)) {
      return { ok: false, errors: { form: t("appearance.validation.builtinThemeEdit") } };
    }
    if (!state.customSkins.some((theme) => theme.id === editingId)) {
      return { ok: false, errors: { form: t("appearance.validation.customSkinNotFound") } };
    }
  } else if (state.customSkins.length >= MAX_CUSTOM_THEMES) {
    return {
      ok: false,
      errors: { form: t("appearance.validation.customThemeLimit", { max: MAX_CUSTOM_THEMES }) },
    };
  }

  const existingIds = [...BUILTIN_SKIN_IDS, ...state.customSkins.map((theme) => theme.id)];
  const validation = validateThemeEditorInput(input, existingIds, isEdit ? editingId : undefined);
  if (!validation.ok) return validation;
  const theme = validation.theme;

  if (isEdit) {
    const customSkins = state.customSkins.map((item) => (item.id === editingId ? theme : item));
    const skinId =
      state.skinId === editingId ? theme.id : resolveSkinIdV2(state.skinId, customSkins);
    return { ok: true, theme, state: { ...state, customSkins, skinId } };
  }
  const customSkins = [...state.customSkins, theme];
  return { ok: true, theme, state: { ...state, customSkins, skinId: theme.id } };
}

export function withoutCustomTheme(state: AppearanceStateV2, themeId: string): AppearanceStateV2 {
  if (isBuiltinSkinId(themeId)) return state;
  const customSkins = state.customSkins.filter((theme) => theme.id !== themeId);
  if (customSkins.length === state.customSkins.length) return state;
  const skinId =
    state.skinId === themeId ? DEFAULT_SKIN_ID : resolveSkinIdV2(state.skinId, customSkins);
  return { ...state, customSkins, skinId };
}

// ---------------------------------------------------------------------------
// Theme schema v2: accessibility and contrast verification (#137). The v1
// `contrastWarnings`, `contrastRatio`, and `pickContrast` helpers above stay
// unchanged. This section adds alpha-aware contrast checks over the resolved
// v2 semantic token set (docs/COLOR_SCHEME.md §7).
// ---------------------------------------------------------------------------

export interface ContrastCheckDefinition {
  readonly id: string;
  readonly label: string;
  readonly foregroundToken: SemanticTokenKey;
  readonly backgroundToken: SemanticTokenKey;
  readonly effectiveBaseToken: SemanticTokenKey;
  readonly minimum: number;
  readonly required: boolean;
}

export interface ContrastCheckResult {
  readonly id: string;
  readonly label: string;
  readonly foregroundToken: SemanticTokenKey;
  readonly backgroundToken: SemanticTokenKey;
  readonly effectiveBaseToken: SemanticTokenKey;
  readonly foreground: string;
  readonly background: string;
  readonly effectiveBackground: string;
  readonly ratio: number;
  readonly minimum: number;
  readonly required: boolean;
  readonly passed: boolean;
  readonly message: string;
}

const COMPOSITE_HEX_PATTERN = /^#([0-9a-fA-F]{6})([0-9a-fA-F]{2})?$/;
const COMPOSITE_RGBA_PATTERN =
  /^rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*([0-9]*\.?[0-9]+)\s*\)$/i;

interface ParsedColorChannels {
  readonly r: number;
  readonly g: number;
  readonly b: number;
  readonly a: number;
}

function parseColorChannels(color: string): ParsedColorChannels {
  if (typeof color !== "string") {
    throw new Error(t("appearance.validation.colorUnparsable", { color: String(color) }));
  }
  const trimmed = color.trim();
  const hexMatch = COMPOSITE_HEX_PATTERN.exec(trimmed);
  if (hexMatch) {
    const rgb = hexMatch[1];
    const alphaHex = hexMatch[2];
    return {
      r: Number.parseInt(rgb.slice(0, 2), 16),
      g: Number.parseInt(rgb.slice(2, 4), 16),
      b: Number.parseInt(rgb.slice(4, 6), 16),
      a: alphaHex === undefined ? 1 : Number.parseInt(alphaHex, 16) / 255,
    };
  }
  const rgbaMatch = COMPOSITE_RGBA_PATTERN.exec(trimmed);
  if (rgbaMatch) {
    const r = Number.parseInt(rgbaMatch[1], 10);
    const g = Number.parseInt(rgbaMatch[2], 10);
    const b = Number.parseInt(rgbaMatch[3], 10);
    if (r > 255 || g > 255 || b > 255) {
      throw new Error(t("appearance.validation.colorChannelRange", { color }));
    }
    const alpha = Number.parseFloat(rgbaMatch[4]);
    return { r, g, b, a: Math.max(0, Math.min(1, alpha)) };
  }
  throw new Error(t("appearance.validation.colorUnparsable", { color }));
}

// sRGB alpha composite of `color` over an opaque `background`, returned as a
// lowercase `#rrggbb` value. A non-opaque background is rejected because the
// composited result would be ambiguous.
export function compositeColorOver(color: string, background: string): string {
  const foreground = parseColorChannels(color);
  const base = parseColorChannels(background);
  if (base.a !== 1) {
    throw new Error(t("appearance.validation.backgroundOpaque", { color: background }));
  }
  const r = Math.round(foreground.r * foreground.a + base.r * (1 - foreground.a));
  const g = Math.round(foreground.g * foreground.a + base.g * (1 - foreground.a));
  const b = Math.round(foreground.b * foreground.a + base.b * (1 - foreground.a));
  return `#${toHexByte(r)}${toHexByte(g)}${toHexByte(b)}`;
}

function contrastCheck(
  id: string,
  labelKey: MessageKey,
  foregroundToken: SemanticTokenKey,
  backgroundToken: SemanticTokenKey,
  effectiveBaseToken: SemanticTokenKey,
  minimum: number,
  required = true,
): ContrastCheckDefinition {
  return Object.freeze({
    id,
    get label(): string {
      return t(labelKey);
    },
    foregroundToken,
    backgroundToken,
    effectiveBaseToken,
    minimum,
    required,
  });
}

// The full v2 contrast matrix: 39 checks from docs/COLOR_SCHEME.md §7.1 plus
// primary/base (4.5:1, v1 parity) = 40 required checks, plus one advisory check
// (`text-disabled/base`) that is reported but never treated as a failure. Every
// pair composites translucent foreground and background tokens over an opaque
// base surface first.
export const CONTRAST_CHECK_DEFINITIONS: readonly ContrastCheckDefinition[] = Object.freeze([
  contrastCheck("text/base", "appearance.contrast.check.textBase", "text", "base", "base", 4.5),
  contrastCheck("text/surface", "appearance.contrast.check.textSurface", "text", "surface", "base", 4.5),
  contrastCheck("text/surface-2", "appearance.contrast.check.textSurface2", "text", "surface-2", "base", 4.5),
  contrastCheck(
    "text/overlay-bg@base",
    "appearance.contrast.check.textOverlayBgBase",
    "text",
    "overlay-bg",
    "base",
    4.5,
  ),
  contrastCheck(
    "text/overlay-bg@surface",
    "appearance.contrast.check.textOverlayBgSurface",
    "text",
    "overlay-bg",
    "surface",
    4.5,
  ),
  contrastCheck(
    "text/scrim@surface-2",
    "appearance.contrast.check.textScrimSurface2",
    "text",
    "scrim",
    "surface-2",
    4.5,
  ),
  contrastCheck("text/scrim@base", "appearance.contrast.check.textScrimBase", "text", "scrim", "base", 4.5),
  contrastCheck("text-muted/base", "appearance.contrast.check.textMutedBase", "text-muted", "base", "base", 4.5),
  contrastCheck(
    "text-muted/surface",
    "appearance.contrast.check.textMutedSurface",
    "text-muted",
    "surface",
    "base",
    4.5,
  ),
  contrastCheck(
    "text-muted/surface-2",
    "appearance.contrast.check.textMutedSurface2",
    "text-muted",
    "surface-2",
    "base",
    4.5,
  ),
  contrastCheck("text-subtle/base", "appearance.contrast.check.textSubtleBase", "text-subtle", "base", "base", 4.5),
  contrastCheck(
    "text-subtle/surface",
    "appearance.contrast.check.textSubtleSurface",
    "text-subtle",
    "surface",
    "base",
    4.5,
  ),
  contrastCheck("primary/base", "appearance.contrast.check.primaryBase", "primary", "base", "base", 4.5),
  contrastCheck(
    "on-primary/primary",
    "appearance.contrast.check.onPrimaryPrimary",
    "on-primary",
    "primary",
    "base",
    4.5,
  ),
  contrastCheck(
    "on-primary/primary-hover",
    "appearance.contrast.check.onPrimaryPrimaryHover",
    "on-primary",
    "primary-hover",
    "base",
    4.5,
  ),
  contrastCheck(
    "on-primary/primary-active",
    "appearance.contrast.check.onPrimaryPrimaryActive",
    "on-primary",
    "primary-active",
    "base",
    4.5,
  ),
  contrastCheck("danger/danger-bg", "appearance.contrast.check.dangerDangerBg", "danger", "danger-bg", "base", 4.5),
  contrastCheck("warning/warning-bg", "appearance.contrast.check.warningWarningBg", "warning", "warning-bg", "base", 4.5),
  contrastCheck("success/success-bg", "appearance.contrast.check.successSuccessBg", "success", "success-bg", "base", 4.5),
  contrastCheck("info/info-bg", "appearance.contrast.check.infoInfoBg", "info", "info-bg", "base", 4.5),
  contrastCheck("on-danger/danger", "appearance.contrast.check.onDangerDanger", "on-danger", "danger", "base", 4.5),
  contrastCheck(
    "on-warning/warning",
    "appearance.contrast.check.onWarningWarning",
    "on-warning",
    "warning",
    "base",
    4.5,
  ),
  contrastCheck(
    "on-success/success",
    "appearance.contrast.check.onSuccessSuccess",
    "on-success",
    "success",
    "base",
    4.5,
  ),
  contrastCheck("on-info/info", "appearance.contrast.check.onInfoInfo", "on-info", "info", "base", 4.5),
  contrastCheck("focus/base", "appearance.contrast.check.focusBase", "focus", "base", "base", 3),
  contrastCheck("focus/surface", "appearance.contrast.check.focusSurface", "focus", "surface", "base", 3),
  contrastCheck("focus/surface-2", "appearance.contrast.check.focusSurface2", "focus", "surface-2", "base", 3),
  contrastCheck("focus/primary-soft", "appearance.contrast.check.focusPrimarySoft", "focus", "primary-soft", "base", 3),
  contrastCheck("border/base", "appearance.contrast.check.borderBase", "border", "base", "base", 3),
  contrastCheck("border/surface", "appearance.contrast.check.borderSurface", "border", "surface", "base", 3),
  contrastCheck("border-strong/base", "appearance.contrast.check.borderStrongBase", "border-strong", "base", "base", 3),
  contrastCheck(
    "input-border/input-bg@base",
    "appearance.contrast.check.inputBorderInputBgBase",
    "input-border",
    "input-bg",
    "base",
    3,
  ),
  contrastCheck("danger-border/base", "appearance.contrast.check.dangerBorderBase", "danger-border", "base", "base", 3),
  contrastCheck(
    "danger-border/danger-bg",
    "appearance.contrast.check.dangerBorderDangerBg",
    "danger-border",
    "danger-bg",
    "base",
    3,
  ),
  contrastCheck("warning-border/base", "appearance.contrast.check.warningBorderBase", "warning-border", "base", "base", 3),
  contrastCheck(
    "warning-border/warning-bg",
    "appearance.contrast.check.warningBorderWarningBg",
    "warning-border",
    "warning-bg",
    "base",
    3,
  ),
  contrastCheck("success-border/base", "appearance.contrast.check.successBorderBase", "success-border", "base", "base", 3),
  contrastCheck(
    "success-border/success-bg",
    "appearance.contrast.check.successBorderSuccessBg",
    "success-border",
    "success-bg",
    "base",
    3,
  ),
  contrastCheck("info-border/base", "appearance.contrast.check.infoBorderBase", "info-border", "base", "base", 3),
  contrastCheck("info-border/info-bg", "appearance.contrast.check.infoBorderInfoBg", "info-border", "info-bg", "base", 3),
  contrastCheck(
    "text-disabled/base",
    "appearance.contrast.check.textDisabledBase",
    "text-disabled",
    "base",
    "base",
    4.5,
    false,
  ),
]);

export function themeContrastChecks(theme: ResolvedTheme): readonly ContrastCheckResult[] {
  return CONTRAST_CHECK_DEFINITIONS.map((definition) => {
    const foreground = theme[definition.foregroundToken];
    const background = theme[definition.backgroundToken];
    const effectiveBackground = compositeColorOver(
      background,
      theme[definition.effectiveBaseToken],
    );
    const effectiveForeground = compositeColorOver(foreground, effectiveBackground);
    const ratio = contrastRatio(effectiveForeground, effectiveBackground);
    const passed = ratio >= definition.minimum;
    const label = definition.label;
    return {
      id: definition.id,
      label,
      foregroundToken: definition.foregroundToken,
      backgroundToken: definition.backgroundToken,
      effectiveBaseToken: definition.effectiveBaseToken,
      foreground,
      background,
      effectiveBackground,
      ratio,
      minimum: definition.minimum,
      required: definition.required,
      passed,
      message: passed
        ? ""
        : t("appearance.contrast.checkWarning", {
            label,
            ratio: ratio.toFixed(2),
            minimum: definition.minimum,
          }),
    };
  });
}

// Contrast warnings for a resolved v2 theme: every required check that fails.
// Advisory checks (`text-disabled`) are excluded, and warnings never block
// saving or selecting a theme.
export function themeContrastWarnings(theme: ResolvedTheme): string[] {
  return themeContrastChecks(theme)
    .filter((check) => check.required && !check.passed)
    .map((check) => check.message);
}

// ---------------------------------------------------------------------------
// Theme schema v2: Day of Seoul built-in Theme Definition presets.
// Palette checked against CultrCamp/day_of_seoul seoul-colors.json
// (MIT License, Copyright (c) Cultr.Camp). Display source:
// https://cultr.camp/day_of_seoul/
// Tokens map directly to the 15 required tokens (no Catppuccin hop), keeping
// all four presets faithful to the source palette. Required contrast gaps are
// frozen in appearance.test.ts.
// ---------------------------------------------------------------------------

export const DAY_OF_SEOUL_SCHEME = "Day of Seoul";
export const DAY_OF_SEOUL_SOURCE_URL = "https://cultr.camp/day_of_seoul/";
export const DAY_OF_SEOUL_LICENSE_NOTICE =
  "Palette source: https://cultr.camp/day_of_seoul/ · MIT License · Copyright (c) Cultr.Camp";
export const DAY_OF_SEOUL_SOURCE_METADATA: ThemeSourceMetadata = Object.freeze({
  scheme: DAY_OF_SEOUL_SCHEME,
  reference: "CultrCamp/day_of_seoul",
  license: "MIT",
  attribution: "Copyright (c) Cultr.Camp",
});

function dayOfSeoulThemePreset(
  palette: string,
  brightness: Brightness,
  tokens: Readonly<Record<RequiredTokenKey, string>>,
): ThemeDefinition {
  return Object.freeze({
    schemaVersion: THEME_SCHEMA_VERSION,
    id: canonicalSkinId(DAY_OF_SEOUL_SCHEME, palette),
    scheme: DAY_OF_SEOUL_SCHEME,
    palette,
    brightness,
    tokens: Object.freeze({ ...tokens }),
    source: DAY_OF_SEOUL_SOURCE_METADATA,
  });
}

export const DAY_OF_SEOUL_THEME_PRESETS: readonly ThemeDefinition[] = Object.freeze([
  dayOfSeoulThemePreset("Dawn", "dark", {
    bg: "#24364a",
    base: "#24364a",
    surface: "#273538",
    "surface-2": "#455f54",
    text: "#dfdfdd",
    "text-muted": "#c6d5dd",
    "on-primary": "#000000",
    primary: "#97b0de",
    focus: "#9bb8b8",
    danger: "#c8908e",
    warning: "#e5b561",
    success: "#9bb8b8",
    info: "#7aa3c0",
    border: "#455f54",
    "border-strong": "#c6d5dd",
  }),
  dayOfSeoulThemePreset("Daylight", "light", {
    bg: "#dfdfdd",
    base: "#dfdfdd",
    surface: "#eae3d4",
    "surface-2": "#bac9de",
    text: "#2e3330",
    "text-muted": "#514f4a",
    "on-primary": "#ffffff",
    primary: "#455f54",
    focus: "#49618f",
    danger: "#951f34",
    warning: "#815a18",
    success: "#295844",
    info: "#28678e",
    border: "#bac9de",
    "border-strong": "#514f4a",
  }),
  dayOfSeoulThemePreset("Sunset", "light", {
    bg: "#e0d6d0",
    base: "#e0d6d0",
    surface: "#eae3d4",
    "surface-2": "#e5c29d",
    text: "#594743",
    "text-muted": "#664748",
    "on-primary": "#ffffff",
    primary: "#944543",
    focus: "#87501a",
    danger: "#951f34",
    warning: "#7b5617",
    success: "#455f54",
    info: "#465d89",
    border: "#e5c29d",
    "border-strong": "#664748",
  }),
  dayOfSeoulThemePreset("Midnight", "dark", {
    bg: "#2e3330",
    base: "#2e3330",
    surface: "#24364a",
    "surface-2": "#514f4a",
    text: "#dfdfdd",
    "text-muted": "#bec2c6",
    "on-primary": "#000000",
    primary: "#e5b561",
    focus: "#839fd4",
    danger: "#c8927c",
    warning: "#fdc536",
    success: "#9bb8b8",
    info: "#97b0de",
    border: "#514f4a",
    "border-strong": "#bec2c6",
  }),
]);

// ---------------------------------------------------------------------------
// Theme schema v2: Rosé Pine built-in Theme Definition presets (#133).
// Palette checked 2027-01-01 against https://rosepinetheme.com/palette/ and
// rose-pine/rose-pine-palette dist/css/rose-pine.css.
// Tokens map directly to the Rosé Pine palette (no Catppuccin hop).
//
// Official Rosé Pine colors that already pass docs/COLOR_SCHEME.md §7.1 are
// kept untouched: bg, base, surface, surface-2, text, on-primary, border
// (highlight-med), border-strong (highlight-high), and every accent not
// listed below. Only the failing tokens are adjusted, staying in the original
// hue family (HSL lightness only) with the smallest change that passes. The
// ratios are WCAG 2.2 contrast measured through resolveThemeTokens, and the
// full §7.1 text/status/focus pair matrix is asserted in appearance.test.ts.
//
// Adjusted tokens (official hex -> adjusted hex, reason/ratio):
//   Dawn text-muted  subtle #797593 -> #6a6685
//                    text-muted/surface-2 4.22 (#6f6b8b) -> 4.55; base 4.99,
//                    surface 5.25 (minimum 4.5)
//   Dawn primary     iris #907aa9 -> #8260a9
//                    primary/base 3.47 -> 4.58; on-primary/primary 4.58,
//                    on-primary/primary-hover 6.35, /primary-active 6.11 (min 4.5)
//   Dawn focus       foam #56949f -> #4d848e
//                    focus/surface-2 2.86 -> 3.50, focus/primary-soft 2.50 ->
//                    3.06; base 3.84, surface 4.04 (minimum 3)
//   Dawn info        foam #56949f -> #3c6870
//                    info/info-bg 2.68 -> 4.55; on-info/info 5.64 (min 4.5)
//   Dawn danger      love #b4637a -> #95485d
//                    danger/danger-bg 3.20 -> 4.55; on-danger/danger 5.72 (min 4.5)
//   Dawn warning     gold #ea9d34 -> #7f4f0d
//                    warning/warning-bg 1.76 -> 4.59; on-warning/warning 6.35 (min 4.5)
//   Dawn success     pine #286983 -> #27657e
//                    success/success-bg 4.35 -> 4.56; on-success/success 5.92 (min 4.5)
//   Main success     pine #31748f -> #4a9fc1
//                    success/success-bg 2.85 -> 4.53; on-success/success 5.90 (min 4.5)
//   Moon text-muted  subtle #908caa -> #a29fb8
//                    text-muted/surface 4.46 -> 5.61, /surface-2 3.61 -> 4.54;
//                    base 6.10 (minimum 4.5)
//   Moon danger      love #eb6f92 -> #ed7b9b
//                    danger/danger-bg 4.25 -> 4.56; on-danger/danger 5.89 (min 4.5)
//   Moon success     pine #3e8fb0 -> #67adc9
//                    success/success-bg 3.38 -> 4.56; on-success/success 6.26 (min 4.5)
//
// Known pre-existing Catppuccin-wide §7.1 gaps for border, border-strong, and
// text-subtle are tracked in #137; Rosé Pine keeps the official highlight-med
// and highlight-high for border/border-strong.
// ---------------------------------------------------------------------------

export const ROSE_PINE_SCHEME = "Rosé Pine";
export const ROSE_PINE_SOURCE_URL = "https://rosepinetheme.com/palette/";
export const ROSE_PINE_LICENSE_NOTICE =
  "Palette source: https://rosepinetheme.com/palette/ · MIT License · Copyright (c) 2023 Rosé Pine";
export const ROSE_PINE_SOURCE_METADATA: ThemeSourceMetadata = Object.freeze({
  scheme: ROSE_PINE_SCHEME,
  license: "MIT",
  attribution: "Copyright (c) 2023 Rosé Pine",
});

function rosePineThemePreset(
  palette: string,
  brightness: Brightness,
  tokens: Readonly<Record<RequiredTokenKey, string>>,
): ThemeDefinition {
  return Object.freeze({
    schemaVersion: THEME_SCHEMA_VERSION,
    id: canonicalSkinId(ROSE_PINE_SCHEME, palette),
    scheme: ROSE_PINE_SCHEME,
    palette,
    brightness,
    tokens: Object.freeze({ ...tokens }),
    source: ROSE_PINE_SOURCE_METADATA,
  });
}

export const ROSE_PINE_THEME_PRESETS: readonly ThemeDefinition[] = Object.freeze([
  rosePineThemePreset("Dawn", "light", {
    bg: "#faf4ed",
    base: "#faf4ed",
    surface: "#fffaf3",
    "surface-2": "#f2e9e1",
    text: "#575279",
    "text-muted": "#6a6685",
    "on-primary": "#faf4ed",
    primary: "#8260a9",
    focus: "#4d848e",
    danger: "#95485d",
    warning: "#7f4f0d",
    success: "#27657e",
    info: "#3c6870",
    border: "#dfdad9",
    "border-strong": "#cecacd",
  }),
  rosePineThemePreset("Main", "dark", {
    bg: "#191724",
    base: "#191724",
    surface: "#1f1d2e",
    "surface-2": "#26233a",
    text: "#e0def4",
    "text-muted": "#908caa",
    "on-primary": "#191724",
    primary: "#c4a7e7",
    focus: "#9ccfd8",
    danger: "#eb6f92",
    warning: "#f6c177",
    success: "#4a9fc1",
    info: "#9ccfd8",
    border: "#403d52",
    "border-strong": "#524f67",
  }),
  rosePineThemePreset("Moon", "dark", {
    bg: "#232136",
    base: "#232136",
    surface: "#2a273f",
    "surface-2": "#393552",
    text: "#e0def4",
    "text-muted": "#a29fb8",
    "on-primary": "#232136",
    primary: "#c4a7e7",
    focus: "#9ccfd8",
    danger: "#ed7b9b",
    warning: "#f6c177",
    success: "#67adc9",
    info: "#9ccfd8",
    border: "#44415a",
    "border-strong": "#56526e",
  }),
]);

// ---------------------------------------------------------------------------
// Theme schema v2: Flexoki built-in Theme Definition presets (#134).
// Palette checked 2027-01-01 against https://stephango.com/flexoki and
// kepano/flexoki css/flexoki.css (MIT License, Copyright (c) 2023 Steph Ango).
// Tokens map directly to the Flexoki palette (no Catppuccin hop).
//
// Official Flexoki colors that already pass docs/COLOR_SCHEME.md §7.1 are
// kept untouched: bg, base, surface, surface-2, text, on-primary, border
// (base-200), border-strong (base-300), and every accent not listed below.
// Two verified starting values are already one step off the raw mapping:
//   Light text-muted base-600 #6f6e69 (tx-2) -> base-700 #575653 (4.47 -> 6.42
//                    on base)
//   Light primary    cyan-600 #24837b -> cyan-700 #1c6c66 (3.99 -> 5.43 on base)
// The remaining failing tokens are stepped to the nearest passing official
// Flexoki shade (the same hue family). The ratios are WCAG 2.2 contrast
// measured through resolveThemeTokens, and the full §7.1 text/status/focus
// pair matrix is asserted in appearance.test.ts.
//
// Additional adjusted tokens (official hex -> adjusted hex, reason/ratio):
//   Light danger     red-600 #af3029 -> red-700 #942822
//                    danger/danger-bg 4.38 -> 5.45; on-danger/danger 6.23 ->
//                    7.90 (min 4.5)
//   Light warning    orange-600 #bc5215 -> orange-800 #71320d
//                    warning/warning-bg 3.16 -> 5.82 (orange-700 #9d4310 is
//                    4.09, still below 4.5); on-warning/warning 4.69 -> 9.44
//   Light success    green-600 #66800b -> green-800 #3d4c07
//                    success/success-bg 3.21 -> 6.11 (green-700 #536907 is
//                    4.24, still below 4.5); on-success/success 4.39 -> 9.14
//   Dark text-muted  base-500 #878580 -> base-400 #9f9d96
//                    text-muted/surface 4.04 -> 5.49, /surface-2 3.42 -> 4.65,
//                    /base 4.67 -> 6.34 (min 4.5)
//   Dark danger      red-400 #d14d41 -> red-200 #f89a8a
//                    danger/danger-bg 3.38 -> 6.03 (red-300 #e8705f is 4.48,
//                    still below 4.5); on-danger/danger 4.42 -> 9.10
//   Dark warning     orange-400 #da702c -> orange-300 #ec8b49
//                    warning/warning-bg 3.79 -> 4.62; on-warning/warning 5.77
//                    -> 7.62 (min 4.5)
//   Dark success     green-400 #879a39 -> green-300 #a0af54
//                    success/success-bg 4.20 -> 5.15; on-success/success 6.12
//                    -> 7.98 (min 4.5)
//   Dark info        blue-400 #4385be -> blue-300 #66a0c8
//                    info/info-bg 3.61 -> 4.74; on-info/info 4.86 -> 6.77
//                    (min 4.5)
//
// Known pre-existing Catppuccin-wide §7.1 gaps for border, border-strong, and
// text-subtle are tracked in #137; Flexoki keeps the official base-200 and
// base-300 for border/border-strong.
// ---------------------------------------------------------------------------

export const FLEXOKI_SCHEME = "Flexoki";
export const FLEXOKI_SOURCE_URL = "https://stephango.com/flexoki";
export const FLEXOKI_LICENSE_NOTICE =
  "Palette source: https://stephango.com/flexoki · MIT License · Copyright (c) 2023 Steph Ango";
export const FLEXOKI_SOURCE_METADATA: ThemeSourceMetadata = Object.freeze({
  scheme: FLEXOKI_SCHEME,
  license: "MIT",
  attribution: "Copyright (c) 2023 Steph Ango",
});

function flexokiThemePreset(
  palette: string,
  brightness: Brightness,
  tokens: Readonly<Record<RequiredTokenKey, string>>,
): ThemeDefinition {
  return Object.freeze({
    schemaVersion: THEME_SCHEMA_VERSION,
    id: canonicalSkinId(FLEXOKI_SCHEME, palette),
    scheme: FLEXOKI_SCHEME,
    palette,
    brightness,
    tokens: Object.freeze({ ...tokens }),
    source: FLEXOKI_SOURCE_METADATA,
  });
}

export const FLEXOKI_THEME_PRESETS: readonly ThemeDefinition[] = Object.freeze([
  flexokiThemePreset("Light", "light", {
    bg: "#fffcf0",
    base: "#f2f0e5",
    surface: "#e6e4d9",
    "surface-2": "#dad8ce",
    text: "#100f0f",
    "text-muted": "#575653",
    "on-primary": "#fffcf0",
    primary: "#1c6c66",
    focus: "#205ea6",
    danger: "#942822",
    warning: "#71320d",
    success: "#3d4c07",
    info: "#205ea6",
    border: "#cecdc3",
    "border-strong": "#b7b5ac",
  }),
  flexokiThemePreset("Dark", "dark", {
    bg: "#100f0f",
    base: "#1c1b1a",
    surface: "#282726",
    "surface-2": "#343331",
    text: "#cecdc3",
    "text-muted": "#9f9d96",
    "on-primary": "#100f0f",
    primary: "#3aa99f",
    focus: "#4385be",
    danger: "#f89a8a",
    warning: "#ec8b49",
    success: "#a0af54",
    info: "#66a0c8",
    border: "#403e3c",
    "border-strong": "#575653",
  }),
]);

// ---------------------------------------------------------------------------
// Theme schema v2: Tokyo Night built-in Theme Definition presets (#135).
// Palette checked 2027-01-01 against https://github.com/folke/tokyonight.nvim
// (main @ 5909510, Apache-2.0 License, Copyright (c) Folke Lemaitre, ported
// from enkia/tokyo-night-vscode-theme). Tokens map directly to the Tokyo Night
// palette (no Catppuccin hop). Night keeps the official upstream palette
// verbatim (0 adjustments); the other three variants carry 9 WCAG 2.2 AA
// adjustments in total so every docs/COLOR_SCHEME.md §7.1 text, status, and
// focus pair reaches its target ratio through resolveThemeTokens:
//   Day (7):
//     text: fg #3760bf (3.52:1 on surface-2) -> #24478f
//     text-muted: fg_dark #6172b0 (2.78:1 on surface-2) -> #3f4f82
//     primary: blue #2e7de9 (3.11:1 on base) -> #0b4fb5
//     danger: red #f52a65 (2.30:1 on danger-bg) -> #9e1a34
//     warning: yellow #8c6c3e (2.68:1 on warning-bg) -> #5e4620
//     success: green #587539 (3.10:1 on success-bg) -> #3d5626
//     info: cyan #007197 (3.35:1 on info-bg) -> #005a68
//   Storm (1):
//     danger: red #f7768e (4.10:1 on danger-bg) -> #ff899d (upstream
//     terminal.red_bright, derived via Util.brighten(red) under upstream
//     defaults)
//   Moon (1):
//     text-muted: fg_dark #828bb8 (3.72:1 on surface-2) -> #9aa5ce
// The §7.1 checks on border, border-strong, text-subtle, and *-border remain
// tracked alongside Catppuccin in #137. The full §7.1 pair matrix is asserted
// in appearance.test.ts.
// ---------------------------------------------------------------------------

export const TOKYO_NIGHT_SCHEME = "Tokyo Night";
export const TOKYO_NIGHT_SOURCE_URL = "https://github.com/folke/tokyonight.nvim";
export const TOKYO_NIGHT_ATTRIBUTION =
  "Copyright (c) Folke Lemaitre (ported from enkia/tokyo-night-vscode-theme)";
export const TOKYO_NIGHT_LICENSE_NOTICE =
  "Palette source: https://github.com/folke/tokyonight.nvim · Apache-2.0 License · Copyright (c) Folke Lemaitre";
export const TOKYO_NIGHT_SOURCE_METADATA: ThemeSourceMetadata = Object.freeze({
  scheme: TOKYO_NIGHT_SCHEME,
  reference: "folke/tokyonight.nvim",
  license: "Apache-2.0",
  attribution: "Copyright (c) Folke Lemaitre",
});

function tokyoNightThemePreset(
  palette: string,
  brightness: Brightness,
  tokens: Readonly<Record<RequiredTokenKey, string>>,
): ThemeDefinition {
  return Object.freeze({
    schemaVersion: THEME_SCHEMA_VERSION,
    id: canonicalSkinId(TOKYO_NIGHT_SCHEME, palette),
    scheme: TOKYO_NIGHT_SCHEME,
    palette,
    brightness,
    tokens: Object.freeze({ ...tokens }),
    source: TOKYO_NIGHT_SOURCE_METADATA,
  });
}

export const TOKYO_NIGHT_THEME_PRESETS: readonly ThemeDefinition[] = Object.freeze([
  tokyoNightThemePreset("Day", "light", {
    bg: "#c1c9df",
    base: "#e1e2e7",
    surface: "#d0d5e3",
    "surface-2": "#c4c8da",
    text: "#24478f",
    "text-muted": "#3f4f82",
    "on-primary": "#e1e2e7",
    primary: "#0b4fb5",
    focus: "#007197",
    danger: "#9e1a34",
    warning: "#5e4620",
    success: "#3d5626",
    info: "#005a68",
    border: "#8990b3",
    "border-strong": "#68709a",
  }),
  tokyoNightThemePreset("Night", "dark", {
    bg: "#0c0e14",
    base: "#1a1b26",
    surface: "#16161e",
    "surface-2": "#292e42",
    text: "#c0caf5",
    "text-muted": "#a9b1d6",
    "on-primary": "#1a1b26",
    primary: "#7aa2f7",
    focus: "#7dcfff",
    danger: "#f7768e",
    warning: "#e0af68",
    success: "#9ece6a",
    info: "#0db9d7",
    border: "#545c7e",
    "border-strong": "#737aa2",
  }),
  tokyoNightThemePreset("Storm", "dark", {
    bg: "#1b1e2d",
    base: "#24283b",
    surface: "#1f2335",
    "surface-2": "#292e42",
    text: "#c0caf5",
    "text-muted": "#a9b1d6",
    "on-primary": "#24283b",
    primary: "#7aa2f7",
    focus: "#7dcfff",
    danger: "#ff899d",
    warning: "#e0af68",
    success: "#9ece6a",
    info: "#0db9d7",
    border: "#545c7e",
    "border-strong": "#737aa2",
  }),
  tokyoNightThemePreset("Moon", "dark", {
    bg: "#191b29",
    base: "#222436",
    surface: "#1e2030",
    "surface-2": "#2f334d",
    text: "#c8d3f5",
    "text-muted": "#9aa5ce",
    "on-primary": "#222436",
    primary: "#82aaff",
    focus: "#86e1fc",
    danger: "#ff757f",
    warning: "#ffc777",
    success: "#c3e88d",
    info: "#0db9d7",
    border: "#545c7e",
    "border-strong": "#737aa2",
  }),
]);

// ---------------------------------------------------------------------------
// Theme schema v2: Kanagawa built-in Theme Definition presets (#136).
// Palette checked 2027-01-01 against https://github.com/rebelot/kanagawa.nvim
// (master @ bb85e4b, MIT License, Copyright (c) 2021 Tommaso Laurenzi).
// Tokens map directly to the Kanagawa palette (no Catppuccin hop).
//
// Official Kanagawa colors that already pass docs/COLOR_SCHEME.md §7.1 are
// kept untouched: bg, base, surface, surface-2, text, text-muted, on-primary,
// primary, focus, border, border-strong, and every status token not listed
// below. Only the 6 failing tokens are adjusted, staying in the original hue
// family with the smallest change that passes. The ratios are WCAG 2.2
// contrast measured through resolveThemeTokens, and the full §7.1
// text/status/focus pair matrix is asserted in appearance.test.ts.
//
// Adjusted tokens against upstream rebelot/kanagawa.nvim @ bb85e4b
// (official hex -> adjusted hex, before -> after ratio):
//   Lotus (4):
//     danger   lotusRed #c84053 -> #9e2940
//              danger/danger-bg 3.28 -> 4.79; on-danger/danger 4.06 -> 6.15
//              (min 4.5)
//     warning  lotusOrange #cc6d00 -> #7e4200
//              warning/warning-bg 2.42 -> 4.69; on-warning/warning 3.04 -> 6.56
//              (min 4.5)
//     success  lotusGreen #6f894e -> #466030
//              success/success-bg 2.72 -> 4.58; on-success/success 3.26 -> 5.88
//              (min 4.5)
//     info     lotusTeal1 #4e8ca2 -> #3a5a69
//              info/info-bg 2.67 -> 4.91; on-info/info 3.13 -> 6.15 (min 4.5)
//   Wave (1):
//     danger   waveRed #e46876 -> #f47c86
//              danger/danger-bg 4.07 -> 4.83; on-danger/danger 5.61 -> 6.92
//              (min 4.5)
//   Dragon (1):
//     danger   dragonRed #c4746e -> #d0857f
//              danger/danger-bg 4.23 -> 4.95; on-danger/danger 5.65 -> 6.83
//              (min 4.5)
//
// The §7.1 checks on border, border-strong, text-subtle, and *-border remain
// tracked alongside Catppuccin in #137.
// ---------------------------------------------------------------------------

export const KANAGAWA_SCHEME = "Kanagawa";
export const KANAGAWA_SOURCE_URL = "https://github.com/rebelot/kanagawa.nvim";
export const KANAGAWA_LICENSE_NOTICE =
  "Palette source: https://github.com/rebelot/kanagawa.nvim · MIT License · Copyright (c) 2021 Tommaso Laurenzi";
export const KANAGAWA_SOURCE_METADATA: ThemeSourceMetadata = Object.freeze({
  scheme: KANAGAWA_SCHEME,
  reference: "rebelot/kanagawa.nvim",
  license: "MIT",
  attribution: "Copyright (c) 2021 Tommaso Laurenzi",
});

function kanagawaThemePreset(
  palette: string,
  brightness: Brightness,
  tokens: Readonly<Record<RequiredTokenKey, string>>,
): ThemeDefinition {
  return Object.freeze({
    schemaVersion: THEME_SCHEMA_VERSION,
    id: canonicalSkinId(KANAGAWA_SCHEME, palette),
    scheme: KANAGAWA_SCHEME,
    palette,
    brightness,
    tokens: Object.freeze({ ...tokens }),
    source: KANAGAWA_SOURCE_METADATA,
  });
}

export const KANAGAWA_THEME_PRESETS: readonly ThemeDefinition[] = Object.freeze([
  kanagawaThemePreset("Lotus", "light", {
    bg: "#d5cea3",
    base: "#f2ecbc",
    surface: "#dcd5ac",
    "surface-2": "#e7dba0",
    text: "#545464",
    "text-muted": "#43436c",
    "on-primary": "#f2ecbc",
    primary: "#624c83",
    focus: "#5d57a3",
    danger: "#9e2940",
    warning: "#7e4200",
    success: "#466030",
    info: "#3a5a69",
    border: "#766b90",
    "border-strong": "#716e61",
  }),
  kanagawaThemePreset("Wave", "dark", {
    bg: "#16161d",
    base: "#1f1f28",
    surface: "#181820",
    "surface-2": "#2a2a37",
    text: "#dcd7ba",
    "text-muted": "#c8c093",
    "on-primary": "#1f1f28",
    primary: "#957fb8",
    focus: "#7e9cd8",
    danger: "#f47c86",
    warning: "#ff9e3b",
    success: "#98bb6c",
    info: "#7fb4ca",
    border: "#54546d",
    "border-strong": "#727169",
  }),
  kanagawaThemePreset("Dragon", "dark", {
    bg: "#0d0c0c",
    base: "#181616",
    surface: "#12120f",
    "surface-2": "#282727",
    text: "#c5c9c5",
    "text-muted": "#a6a69c",
    "on-primary": "#181616",
    primary: "#8992a7",
    focus: "#949fb5",
    danger: "#d0857f",
    warning: "#c4b28a",
    success: "#87a987",
    info: "#8ea4a2",
    border: "#625e5a",
    "border-strong": "#7a8382",
  }),
]);

// ---------------------------------------------------------------------------
// Theme schema v2: Catppuccin built-in Theme Definition presets (#132).
// Purely additive: the v1 `BUILTIN_SKINS` palette contract above stays
// unchanged, and the v2 presets resolve to the same tokens as the adapted v1
// palettes. The v1-derived id/scheme lists live here because they now cover
// both the v2 presets and the remaining v1 skins.
// ---------------------------------------------------------------------------

function catppuccinThemePreset(
  palette: string,
  brightness: Brightness,
  colors: PaletteColors,
): ThemeDefinition {
  const tokens = {} as Record<RequiredTokenKey, string>;
  for (const key of REQUIRED_TOKEN_KEYS) {
    tokens[key] = colors[LEGACY_PALETTE_TOKEN_MAP[key]];
  }
  return Object.freeze({
    schemaVersion: THEME_SCHEMA_VERSION,
    id: canonicalSkinId(CATPPUCCIN_SCHEME, palette),
    scheme: CATPPUCCIN_SCHEME,
    palette,
    brightness,
    tokens: Object.freeze(tokens),
    overrides: Object.freeze({
      "input-border": `${colors.overlay0}${LEGACY_INPUT_BORDER_ALPHA_HEX}`,
    }),
    source: CATPPUCCIN_SOURCE_METADATA,
  });
}

export const BUILTIN_THEME_PRESETS: readonly ThemeDefinition[] = Object.freeze([
  ...DAY_OF_SEOUL_THEME_PRESETS,
  catppuccinThemePreset("Latte", "light", LATTE_COLORS),
  catppuccinThemePreset("Frappé", "dark", FRAPPE_COLORS),
  catppuccinThemePreset("Macchiato", "dark", MACCHIATO_COLORS),
  catppuccinThemePreset("Mocha", "dark", MOCHA_COLORS),
  ...ROSE_PINE_THEME_PRESETS,
  ...FLEXOKI_THEME_PRESETS,
  ...TOKYO_NIGHT_THEME_PRESETS,
  ...KANAGAWA_THEME_PRESETS,
]);

// Deduplicated union of the built-in skins, preferring the v2 presets over the
// v1 palettes so every built-in id resolves to a Theme Definition when one
// exists (`Affection/Dark` has no v2 preset yet and stays a v1 ColorSkin).
export const ALL_BUILTIN_SKINS: readonly ThemeSkin[] = Object.freeze([
  ...BUILTIN_THEME_PRESETS,
  ...BUILTIN_SKINS.filter(
    (skin) => !BUILTIN_THEME_PRESETS.some((preset) => preset.id === skin.id),
  ),
]);

export const BUILTIN_SKIN_IDS: readonly string[] = ALL_BUILTIN_SKINS.map((skin) => skin.id);

export const RESERVED_SCHEME_NAMES: readonly string[] = [
  ...new Set(ALL_BUILTIN_SKINS.map((skin) => skin.scheme)),
];

// ---------------------------------------------------------------------------
// Built-in theme license notices (#139). One entry per built-in scheme in
// preset order (Affection is project-defined and has no external notice).
// The per-scheme constants above stay unchanged and are reused here.
// ---------------------------------------------------------------------------

export interface BuiltinThemeLicenseNotice {
  readonly scheme: string;
  readonly sourceUrl: string;
  readonly license: string;
  readonly attribution: string;
  readonly notice: string;
  readonly licenseText?: string;
  readonly source: ThemeSourceMetadata;
}

export const BUILTIN_THEME_LICENSE_NOTICES: readonly BuiltinThemeLicenseNotice[] = Object.freeze([
  Object.freeze({
    scheme: DAY_OF_SEOUL_SCHEME,
    sourceUrl: DAY_OF_SEOUL_SOURCE_URL,
    license: "MIT",
    attribution: "Copyright (c) Cultr.Camp",
    notice: DAY_OF_SEOUL_LICENSE_NOTICE,
    source: DAY_OF_SEOUL_SOURCE_METADATA,
  }),
  Object.freeze({
    scheme: CATPPUCCIN_SCHEME,
    sourceUrl: CATPPUCCIN_SOURCE_URL,
    license: "MIT",
    attribution: "Copyright (c) 2021 Catppuccin",
    notice: CATPPUCCIN_LICENSE_NOTICE,
    source: CATPPUCCIN_SOURCE_METADATA,
  }),
  Object.freeze({
    scheme: ROSE_PINE_SCHEME,
    sourceUrl: ROSE_PINE_SOURCE_URL,
    license: "MIT",
    attribution: "Copyright (c) 2023 Rosé Pine",
    notice: ROSE_PINE_LICENSE_NOTICE,
    source: ROSE_PINE_SOURCE_METADATA,
  }),
  Object.freeze({
    scheme: FLEXOKI_SCHEME,
    sourceUrl: FLEXOKI_SOURCE_URL,
    license: "MIT",
    attribution: "Copyright (c) 2023 Steph Ango",
    notice: FLEXOKI_LICENSE_NOTICE,
    source: FLEXOKI_SOURCE_METADATA,
  }),
  Object.freeze({
    scheme: TOKYO_NIGHT_SCHEME,
    sourceUrl: TOKYO_NIGHT_SOURCE_URL,
    license: "Apache-2.0",
    attribution: TOKYO_NIGHT_ATTRIBUTION,
    notice: TOKYO_NIGHT_LICENSE_NOTICE,
    licenseText: APACHE_2_0_LICENSE_TEXT,
    source: TOKYO_NIGHT_SOURCE_METADATA,
  }),
  Object.freeze({
    scheme: KANAGAWA_SCHEME,
    sourceUrl: KANAGAWA_SOURCE_URL,
    license: "MIT",
    attribution: "Copyright (c) 2021 Tommaso Laurenzi",
    notice: KANAGAWA_LICENSE_NOTICE,
    source: KANAGAWA_SOURCE_METADATA,
  }),
]);

export function themeLicenseNoticeForScheme(scheme: string): BuiltinThemeLicenseNotice | null {
  return BUILTIN_THEME_LICENSE_NOTICES.find((notice) => notice.scheme === scheme) ?? null;
}
