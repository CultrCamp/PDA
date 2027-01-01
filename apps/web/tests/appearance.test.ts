import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import {
  ALL_BUILTIN_SKINS,
  APACHE_2_0_LICENSE_TEXT,
  APPEARANCE_STORAGE_KEY,
  APPEARANCE_STORAGE_VERSION,
  APPEARANCE_STORAGE_VERSION_V2,
  APPEARANCE_V1_BACKUP_KEY,
  BUILTIN_SKINS,
  BUILTIN_THEME_LICENSE_NOTICES,
  BUILTIN_THEME_PRESETS,
  CATPPUCCIN_LICENSE_NOTICE,
  CATPPUCCIN_SCHEME,
  CATPPUCCIN_SOURCE_METADATA,
  CATPPUCCIN_SOURCE_URL,
  COMPOSITE_TOKEN_KEYS,
  CONTRAST_CHECK_DEFINITIONS,
  DAY_OF_SEOUL_LICENSE_NOTICE,
  DAY_OF_SEOUL_SCHEME,
  DAY_OF_SEOUL_SOURCE_METADATA,
  DAY_OF_SEOUL_SOURCE_URL,
  DAY_OF_SEOUL_THEME_PRESETS,
  DEFAULT_APPEARANCE_V2,
  DEFAULT_LAYOUT_ID,
  DEFAULT_SKIN,
  DEFAULT_SKIN_ID,
  DERIVED_COLOR_TOKEN_KEYS,
  DERIVED_TOKEN_DEPENDENCIES,
  DERIVED_TOKEN_KEYS,
  FLEXOKI_LICENSE_NOTICE,
  FLEXOKI_SCHEME,
  FLEXOKI_SOURCE_METADATA,
  FLEXOKI_SOURCE_URL,
  FLEXOKI_THEME_PRESETS,
  KANAGAWA_LICENSE_NOTICE,
  KANAGAWA_SCHEME,
  KANAGAWA_SOURCE_METADATA,
  KANAGAWA_SOURCE_URL,
  KANAGAWA_THEME_PRESETS,
  LAYOUT_IDS,
  LEGACY_INPUT_BORDER_ALPHA_HEX,
  LEGACY_PALETTE_TOKEN_MAP,
  LEGACY_THEME_SCHEMA_VERSIONS,
  MAX_APPEARANCE_RECORD_LENGTH,
  MAX_CUSTOM_THEMES,
  MAX_SKIN_NAME_LENGTH,
  MAX_THEME_DEFINITION_KEYS,
  MAX_THEME_DISPLAY_NAME_LENGTH,
  MAX_THEME_SOURCE_FIELD_LENGTH,
  MAX_THEME_SOURCE_KEYS,
  OPAQUE_TOKEN_KEYS,
  OVERRIDABLE_TOKEN_KEYS,
  PALETTE_COLOR_KEYS,
  PROTOTYPE_POLLUTION_KEYS,
  REQUIRED_TOKEN_KEYS,
  RESERVED_SCHEME_NAMES,
  ROSE_PINE_LICENSE_NOTICE,
  ROSE_PINE_SCHEME,
  ROSE_PINE_SOURCE_METADATA,
  ROSE_PINE_SOURCE_URL,
  ROSE_PINE_THEME_PRESETS,
  SEMANTIC_TOKEN_KEYS,
  SUPPORTED_THEME_SCHEMA_VERSIONS,
  THEME_SCHEMA_POLICY,
  THEME_SCHEMA_VERSION,
  THEME_SOURCE_KEYS,
  TOKEN_CSS_VAR_NAMES,
  TOKEN_CSS_VAR_PREFIX,
  TOKYO_NIGHT_ATTRIBUTION,
  TOKYO_NIGHT_LICENSE_NOTICE,
  TOKYO_NIGHT_SCHEME,
  TOKYO_NIGHT_SOURCE_METADATA,
  TOKYO_NIGHT_SOURCE_URL,
  TOKYO_NIGHT_THEME_PRESETS,
  adaptLegacyColorSkinToV2,
  classifyThemeSchemaVersion,
  clearAppearanceMemory,
  clearAppearanceMemoryV2,
  colorPickerValue,
  colorSchemeFor,
  compositeColorOver,
  contrastRatio,
  contrastWarnings,
  deriveColorTokens,
  getSkinById,
  getSkinForId,
  initializeStoredAppearanceV2,
  isLegacyColorSkin,
  migrateAppearanceRecordToV2,
  migrateStoredAppearanceToV2,
  mixColors,
  nonEmptyOverrides,
  normalizeThemeColor,
  parseAppearanceRecord,
  parseAppearanceRecordV2,
  parseCustomSkins,
  parseThemeDefinition,
  pickContrast,
  readStoredAppearance,
  readStoredAppearanceV2,
  resolveDerivedTokenOrder,
  resolveLayoutId,
  resolveSkinId,
  resolveSkinTheme,
  resolveThemeTokens,
  resolvedThemeCssVariables,
  serializeAppearanceRecord,
  serializeAppearanceRecordV2,
  serializeThemeDefinition,
  skinSwatchColors,
  themeColorFor,
  themeContrastChecks,
  themeContrastWarnings,
  themeEditorInputFromBuiltin,
  themeEditorInputFromTheme,
  themeLicenseNoticeForScheme,
  tokenCssVarName,
  validateCustomSkin,
  validateThemeEditorInput,
  withCustomSkin,
  withCustomTheme,
  withoutCustomSkin,
  withoutCustomTheme,
  writeStoredAppearance,
  writeStoredAppearanceV2,
} from "../src/appearance.ts";
import type {
  AppearanceMigrationStorage,
  AppearanceState,
  AppearanceStateV2,
  ContrastCheckResult,
  CustomSkinInput,
  LegacySkinAdaptationOptions,
  PaletteColors,
  ResolvedTheme,
  SemanticTokenKey,
  ThemeDefinition,
  ThemeDefinitionValidationOptions,
  ThemeEditorInput,
  ThemeSchemaVersionKind,
  ThemeSkin,
  ThemeSourceMetadata,
  ThemeTokenInput,
  ThemeTokenOverrides,
  ThemeValidationError,
} from "../src/appearance.ts";
import { APACHE_2_0_LICENSE_TEXT as DIRECT_APACHE_2_0_LICENSE_TEXT } from "../src/themeLicenses.ts";

const LATTE_COLORS = getSkinById("Catppuccin/Latte").colors;

function customInput(overrides: Partial<CustomSkinInput> = {}): CustomSkinInput {
  return {
    scheme: "MyScheme",
    palette: "Dawn",
    brightness: "light",
    colors: { ...LATTE_COLORS },
    ...overrides,
  };
}

test("resolveLayoutId accepts built-in layouts and falls back to default for unknown values", () => {
  for (const id of LAYOUT_IDS) {
    assert.equal(resolveLayoutId(id), id);
  }
  assert.equal(resolveLayoutId("unknown"), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId(""), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId(null), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId(undefined), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId(42), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId({ layout: "topbar" }), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId("default"), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId("topbar"), DEFAULT_LAYOUT_ID);
  assert.equal(resolveLayoutId("split"), DEFAULT_LAYOUT_ID);
  assert.deepEqual([...LAYOUT_IDS], ["affection"]);
  assert.equal(DEFAULT_LAYOUT_ID, "affection");
});

test("parseAppearanceRecord falls back to default for missing, corrupted, or unknown records", () => {
  const fallback = { layout: "affection", skinId: "Catppuccin/Latte", customSkins: [] };
  assert.deepEqual(parseAppearanceRecord(null), fallback);
  assert.deepEqual(parseAppearanceRecord(undefined), fallback);
  assert.deepEqual(parseAppearanceRecord(""), fallback);
  assert.deepEqual(parseAppearanceRecord("{not json"), fallback);
  assert.deepEqual(parseAppearanceRecord("null"), fallback);
  assert.deepEqual(parseAppearanceRecord("[]"), fallback);
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "removed-layout" })), fallback);
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "affection" })), {
    layout: "affection",
    skinId: "Catppuccin/Latte",
    customSkins: [],
  });
  // Removed layout packs fall back to the Affection default.
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "split" })), fallback);
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "topbar" })), fallback);
});

test("serializeAppearanceRecord round-trips a versioned layout and skin record", () => {
  const serialized = serializeAppearanceRecord({
    layout: "affection",
    skinId: "Catppuccin/Mocha",
    customSkins: [],
  });
  const parsed = JSON.parse(serialized) as { version: number; layout: string; skin: string };
  assert.equal(parsed.version, 1);
  assert.equal(parsed.layout, "affection");
  assert.equal(parsed.skin, "Catppuccin/Mocha");
  assert.deepEqual(parseAppearanceRecord(serialized), {
    layout: "affection",
    skinId: "Catppuccin/Mocha",
    customSkins: [],
  });
  assert.equal(
    JSON.parse(
      serializeAppearanceRecord({ layout: "invalid" as "affection", skinId: "nope", customSkins: [] }),
    ).layout,
    "affection",
  );
});

test("built-in palettes expose canonical names and all 26 colors", () => {
  assert.deepEqual(
    BUILTIN_SKINS.map((skin) => skin.id),
    [
      "Catppuccin/Latte",
      "Catppuccin/Frappé",
      "Catppuccin/Macchiato",
      "Catppuccin/Mocha",
      "Affection/Dark",
    ],
  );
  for (const skin of BUILTIN_SKINS) {
    assert.ok(skin.scheme === "Catppuccin" || skin.scheme === "Affection");
    assert.equal(skin.builtin, true);
    assert.deepEqual(Object.keys(skin.colors), [...PALETTE_COLOR_KEYS]);
    for (const value of Object.values(skin.colors)) {
      assert.match(value, /^#[0-9a-f]{6}$/);
    }
  }
  assert.equal(BUILTIN_SKINS[0].colors.base, "#eff1f5");
  assert.equal(BUILTIN_SKINS[3].colors.base, "#1e1e2e");
  const affection = getSkinById("Affection/Dark");
  assert.equal(affection.brightness, "dark");
  assert.equal(affection.colors.crust, "#0d1017");
  assert.equal(affection.colors.mantle, "#11141d");
  assert.equal(affection.colors.base, "#141822");
  assert.equal(affection.colors.surface0, "#191e2b");
  assert.equal(affection.colors.surface1, "#242b3d");
  assert.equal(affection.colors.surface2, "#323b52");
  assert.equal(affection.colors.text, "#f1f5f9");
  assert.equal(affection.colors.mauve, "#5e81f4");
  assert.ok(CATPPUCCIN_LICENSE_NOTICE.includes("MIT License"));
  assert.ok(CATPPUCCIN_LICENSE_NOTICE.includes("Catppuccin"));
  assert.equal(CATPPUCCIN_SOURCE_URL, "https://catppuccin.com/palette/");
});

test("default skin is Catppuccin/Latte and unknown skins fall back to it", () => {
  assert.equal(DEFAULT_SKIN_ID, "Catppuccin/Latte");
  assert.equal(resolveSkinId("Catppuccin/Mocha"), "Catppuccin/Mocha");
  assert.equal(resolveSkinId("Catppuccin/Unknown"), DEFAULT_SKIN_ID);
  assert.equal(resolveSkinId("Custom/Skin"), DEFAULT_SKIN_ID);
  assert.equal(resolveSkinId(null), DEFAULT_SKIN_ID);
  assert.equal(resolveSkinId(undefined), DEFAULT_SKIN_ID);
  assert.equal(getSkinById("missing").id, DEFAULT_SKIN_ID);
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "affection", skin: "Catppuccin/Unknown" })), {
    layout: "affection",
    skinId: DEFAULT_SKIN_ID,
    customSkins: [],
  });
});

test("token derivation maps palette colors to semantic tokens and brightness to color-scheme", () => {
  const latte = deriveColorTokens(getSkinById("Catppuccin/Latte").colors);
  assert.equal(latte["--color-base"], "#eff1f5");
  assert.equal(latte["--color-text"], "#4c4f69");
  assert.equal(latte["--color-primary"], "#8839ef");
  assert.equal(latte["--color-border"], "#bcc0cc");

  const mocha = deriveColorTokens(getSkinById("Catppuccin/Mocha").colors);
  assert.equal(mocha["--color-base"], "#1e1e2e");
  assert.equal(mocha["--color-text"], "#cdd6f4");
  assert.equal(mocha["--color-primary"], "#cba6f7");
  assert.notEqual(latte["--color-stage-bg"], mocha["--color-stage-bg"]);
  assert.notEqual(latte["--color-input-bg"], mocha["--color-input-bg"]);

  const affection = deriveColorTokens(getSkinById("Affection/Dark").colors);
  assert.equal(affection["--color-bg"], "#0d1017");
  assert.equal(affection["--color-base"], "#141822");
  assert.equal(affection["--color-surface"], "#11141d");
  assert.equal(affection["--color-surface-2"], "#191e2b");
  assert.equal(affection["--color-border"], "#242b3d");
  assert.equal(affection["--color-border-strong"], "#323b52");
  assert.equal(affection["--color-text"], "#f1f5f9");
  assert.equal(affection["--color-text-muted"], "#94a3b8");
  assert.equal(affection["--color-primary"], "#5e81f4");
  assert.equal(affection["--color-focus"], "#60a5fa");
  assert.equal(affection["--color-danger"], "#f87171");
  assert.equal(affection["--color-warning"], "#f59e0b");
  assert.equal(affection["--color-success"], "#34d399");
  assert.equal(affection["--color-info"], "#60a5fa");

  assert.equal(colorSchemeFor("light"), "light");
  assert.equal(colorSchemeFor("dark"), "dark");
  assert.equal(getSkinById("Catppuccin/Latte").brightness, "light");
  for (const id of ["Catppuccin/Frappé", "Catppuccin/Macchiato", "Catppuccin/Mocha", "Affection/Dark"]) {
    assert.equal(getSkinById(id).brightness, "dark");
  }
});

test("built-in palettes keep readable contrast while low-contrast palettes only warn", () => {
  for (const skin of BUILTIN_SKINS) {
    assert.deepEqual(contrastWarnings(skin.colors), [], skin.id);
  }
  assert.ok(contrastRatio("#000000", "#ffffff") > 20);
  assert.ok(contrastRatio("#ffffff", "#ffffff") < 1.01);

  const lowContrast = { ...getSkinById("Catppuccin/Latte").colors, text: "#eff1f5" };
  const warnings = contrastWarnings(lowContrast);
  assert.ok(warnings.length > 0);
  assert.ok(warnings.every((warning) => warning.includes("대비가 낮습니다")));
});

test("validateCustomSkin accepts valid skins and normalizes names and colors", () => {
  const result = validateCustomSkin(
    customInput({
      scheme: "  MyScheme  ",
      palette: " Dawn ",
      colors: { ...LATTE_COLORS, base: "AABBCC", text: "#4C4F69" },
    }),
    BUILTIN_SKINS,
  );
  assert.equal(result.ok, true);
  if (!result.ok) return;
  assert.equal(result.skin.id, "MyScheme/Dawn");
  assert.equal(result.skin.scheme, "MyScheme");
  assert.equal(result.skin.palette, "Dawn");
  assert.equal(result.skin.builtin, false);
  assert.equal(result.skin.brightness, "light");
  assert.equal(result.skin.colors.base, "#aabbcc");
  assert.equal(result.skin.colors.text, "#4c4f69");

  const second = validateCustomSkin(
    customInput({ palette: "Dusk", brightness: "dark" }),
    [...BUILTIN_SKINS, result.skin],
  );
  assert.equal(second.ok, true);
  if (second.ok) assert.equal(second.skin.id, "MyScheme/Dusk");
});

test("validateCustomSkin rejects invalid names, reserved schemes, duplicates, and color values", () => {
  const invalidCases: Array<{ input: CustomSkinInput; field: "scheme" | "palette" | "brightness" | "colors"; key?: string }> = [
    { input: customInput({ scheme: "" }), field: "scheme" },
    { input: customInput({ scheme: "   " }), field: "scheme" },
    { input: customInput({ scheme: "My/Scheme" }), field: "scheme" },
    { input: customInput({ scheme: "Catppuccin" }), field: "scheme" },
    { input: customInput({ scheme: "catppuccin" }), field: "scheme" },
    { input: customInput({ scheme: "Affection" }), field: "scheme" },
    { input: customInput({ scheme: "affection" }), field: "scheme" },
    { input: customInput({ scheme: "x".repeat(MAX_SKIN_NAME_LENGTH + 1) }), field: "scheme" },
    { input: customInput({ palette: "" }), field: "palette" },
    { input: customInput({ palette: "  " }), field: "palette" },
    { input: customInput({ palette: "Dawn/Dusk" }), field: "palette" },
    { input: customInput({ palette: "y".repeat(MAX_SKIN_NAME_LENGTH + 1) }), field: "palette" },
    { input: customInput({ brightness: "sepia" }), field: "brightness" },
    { input: customInput({ colors: { ...LATTE_COLORS, base: "#12345" } }), field: "colors", key: "base" },
    { input: customInput({ colors: { ...LATTE_COLORS, base: "#1234567" } }), field: "colors", key: "base" },
    { input: customInput({ colors: { ...LATTE_COLORS, text: "not-a-color" } }), field: "colors", key: "text" },
    { input: customInput({ colors: { ...LATTE_COLORS, mauve: "" } }), field: "colors", key: "mauve" },
  ];
  for (const { input, field, key } of invalidCases) {
    const result = validateCustomSkin(input, BUILTIN_SKINS);
    assert.equal(result.ok, false, JSON.stringify(input));
    if (result.ok) continue;
    if (field === "colors") {
      assert.ok(result.errors.colors?.[key ?? ""], `expected color error for ${key}`);
    } else {
      assert.ok(result.errors[field], `expected ${field} error`);
    }
  }

  const first = validateCustomSkin(customInput(), BUILTIN_SKINS);
  assert.equal(first.ok, true);
  if (!first.ok) return;
  const duplicate = validateCustomSkin(customInput(), [...BUILTIN_SKINS, first.skin]);
  assert.equal(duplicate.ok, false);
  if (!duplicate.ok) assert.match(duplicate.errors.palette ?? "", /이미 존재하는 스킨/);

  // Same name is allowed while editing the skin itself.
  const editing = validateCustomSkin(
    customInput({ colors: { ...LATTE_COLORS, base: "#111111" } }),
    [...BUILTIN_SKINS, first.skin],
    first.skin.id,
  );
  assert.equal(editing.ok, true);
});

test("corrupted custom skin records keep valid entries and fall back safely", () => {
  const validA = validateCustomSkin(customInput(), BUILTIN_SKINS);
  const validB = validateCustomSkin(
    customInput({ palette: "Dusk", brightness: "dark" }),
    BUILTIN_SKINS,
  );
  assert.equal(validA.ok, true);
  assert.equal(validB.ok, true);
  if (!validA.ok || !validB.ok) return;

  const raw = JSON.stringify({
    version: 1,
    layout: "split",
    skin: "MyScheme/Dusk",
    customSkins: [
      validA.skin,
      { ...validB.skin, colors: { ...validB.skin.colors, base: "broken" } },
      { scheme: "Catppuccin", palette: "Fake", brightness: "light", colors: validA.skin.colors },
      "not-an-object",
      validB.skin,
    ],
  });
  const parsed = parseAppearanceRecord(raw);
  assert.equal(parsed.layout, "affection");
  assert.equal(parsed.skinId, "MyScheme/Dusk");
  assert.deepEqual(
    parsed.customSkins.map((skin) => skin.id),
    ["MyScheme/Dawn", "MyScheme/Dusk"],
  );
  assert.equal(parsed.customSkins[1].brightness, "dark");

  // Active skin pointing to a dropped/invalid record falls back to Latte.
  const brokenActive = parseAppearanceRecord(
    JSON.stringify({
      version: 1,
      layout: "default",
      skin: "MyScheme/Ghost",
      customSkins: [{ scheme: "MyScheme", palette: "Ghost", brightness: "light", colors: {} }],
    }),
  );
  assert.equal(brokenActive.skinId, DEFAULT_SKIN_ID);
  assert.deepEqual(brokenActive.customSkins, []);

  assert.deepEqual(parseCustomSkins("not-array"), []);
});

test("withCustomSkin adds, selects, edits, and withoutCustomSkin falls back to Latte", () => {
  const initial: AppearanceState = {
    layout: "affection",
    skinId: DEFAULT_SKIN_ID,
    customSkins: [],
  };
  const added = withCustomSkin(initial, customInput());
  assert.equal(added.ok, true);
  if (!added.ok) return;
  assert.equal(added.state.skinId, "MyScheme/Dawn");
  assert.equal(added.state.customSkins.length, 1);

  const second = withCustomSkin(added.state, customInput({ palette: "Dusk", brightness: "dark" }));
  assert.equal(second.ok, true);
  if (!second.ok) return;
  assert.equal(second.state.skinId, "MyScheme/Dusk");
  assert.deepEqual(
    second.state.customSkins.map((skin) => skin.id),
    ["MyScheme/Dawn", "MyScheme/Dusk"],
  );

  // Editing the active skin applies the new palette and keeps it selected.
  const edited = withCustomSkin(
    second.state,
    customInput({ palette: "Dusk", brightness: "dark", colors: { ...LATTE_COLORS, base: "#101010" } }),
    "MyScheme/Dusk",
  );
  assert.equal(edited.ok, true);
  if (!edited.ok) return;
  assert.equal(edited.state.skinId, "MyScheme/Dusk");
  assert.equal(edited.state.customSkins[1].colors.base, "#101010");

  // Editing a non-active skin keeps the current selection.
  const editedOther = withCustomSkin(
    edited.state,
    customInput({ colors: { ...LATTE_COLORS, base: "#202020" } }),
    "MyScheme/Dawn",
  );
  assert.equal(editedOther.ok, true);
  if (!editedOther.ok) return;
  assert.equal(editedOther.state.skinId, "MyScheme/Dusk");

  // Built-in skins are read-only.
  const builtinEdit = withCustomSkin(edited.state, customInput(), "Catppuccin/Latte");
  assert.equal(builtinEdit.ok, false);

  // Deleting the active custom skin returns to Catppuccin/Latte.
  const deletedActive = withoutCustomSkin(editedOther.state, "MyScheme/Dusk");
  assert.equal(deletedActive.skinId, DEFAULT_SKIN_ID);
  assert.deepEqual(deletedActive.customSkins.map((skin) => skin.id), ["MyScheme/Dawn"]);

  // Deleting a non-active custom skin keeps the selection; built-ins are untouched.
  const selectedDawn = { ...editedOther.state, skinId: "MyScheme/Dawn" };
  const deletedOther = withoutCustomSkin(selectedDawn, "MyScheme/Dusk");
  assert.equal(deletedOther.skinId, "MyScheme/Dawn");
  assert.equal(withoutCustomSkin(selectedDawn, "Catppuccin/Latte"), selectedDawn);
});

test("low-contrast custom palettes warn without blocking validation", () => {
  const lowContrast = { ...LATTE_COLORS, text: LATTE_COLORS.base, subtext1: LATTE_COLORS.base };
  const result = validateCustomSkin(customInput({ colors: lowContrast }), BUILTIN_SKINS);
  assert.equal(result.ok, true);
  assert.ok(contrastWarnings(lowContrast).length > 0);
});

test("storage failures keep appearance working from memory", () => {
  const previousWindow = (globalThis as { window?: unknown }).window;
  const throwingStorage = {
    getItem() {
      throw new Error("storage blocked");
    },
    setItem() {
      throw new Error("storage blocked");
    },
  };
  (globalThis as { window?: unknown }).window = {
    localStorage: throwingStorage,
    dispatchEvent() {},
  };
  try {
    clearAppearanceMemory();
    const stored = writeStoredAppearance({
      layout: "affection",
      skinId: "MyScheme/Dawn",
      customSkins: [],
    });
    assert.equal(stored.layout, "affection");
    assert.equal(stored.skinId, DEFAULT_SKIN_ID);
    assert.equal(readStoredAppearance().layout, "affection");
  } finally {
    clearAppearanceMemory();
    (globalThis as { window?: unknown }).window = previousWindow;
  }
});

test("semantic token inventory fixes the required, derived, composite, and overridable sets", () => {
  assert.equal(REQUIRED_TOKEN_KEYS.length, 15);
  assert.equal(DERIVED_COLOR_TOKEN_KEYS.length, 25);
  assert.deepEqual([...COMPOSITE_TOKEN_KEYS], ["stage-bg"]);
  assert.equal(DERIVED_TOKEN_KEYS.length, 26);
  assert.equal(SEMANTIC_TOKEN_KEYS.length, 41);

  for (const keys of [
    REQUIRED_TOKEN_KEYS,
    DERIVED_COLOR_TOKEN_KEYS,
    DERIVED_TOKEN_KEYS,
    SEMANTIC_TOKEN_KEYS,
  ]) {
    assert.equal(new Set<string>(keys).size, keys.length);
  }
  assert.deepEqual([...DERIVED_TOKEN_KEYS], [...DERIVED_COLOR_TOKEN_KEYS, "stage-bg"]);
  assert.deepEqual([...SEMANTIC_TOKEN_KEYS], [...REQUIRED_TOKEN_KEYS, ...DERIVED_TOKEN_KEYS]);

  const required = new Set<string>(REQUIRED_TOKEN_KEYS);
  const derived = new Set<string>(DERIVED_TOKEN_KEYS);
  const semantic = new Set<string>(SEMANTIC_TOKEN_KEYS);
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(derived.has(key), false, key);
  }
  for (const key of DERIVED_TOKEN_KEYS) {
    assert.equal(required.has(key), false, key);
  }

  // Only the 25 derived color tokens are overridable; `stage-bg` and required tokens are not.
  assert.deepEqual([...OVERRIDABLE_TOKEN_KEYS], [...DERIVED_COLOR_TOKEN_KEYS]);
  const overridable = new Set<string>(OVERRIDABLE_TOKEN_KEYS);
  assert.equal(overridable.size, 25);
  assert.equal(overridable.has("stage-bg"), false);
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(overridable.has(key), false, key);
  }

  // `bg` and `base` are the only tokens restricted to opaque colors.
  assert.deepEqual([...OPAQUE_TOKEN_KEYS], ["bg", "base"]);
  for (const key of OPAQUE_TOKEN_KEYS) {
    assert.equal(required.has(key), true, key);
  }

  // `secondary` is deliberately not part of the inventory (ADR-027 §2).
  assert.equal(semantic.has("secondary"), false);
  const sampleKeys: SemanticTokenKey[] = ["bg", "stage-bg", "text-subtle"];
  for (const key of sampleKeys) {
    assert.equal(semantic.has(key), true, key);
  }
});

test("semantic tokens map to unique --color-* CSS custom properties covering the v1 inventory", () => {
  assert.equal(TOKEN_CSS_VAR_PREFIX, "--color-");
  assert.equal(tokenCssVarName("stage-bg"), "--color-stage-bg");
  assert.equal(tokenCssVarName("border-strong"), "--color-border-strong");

  const names = Object.values(TOKEN_CSS_VAR_NAMES);
  assert.equal(names.length, 41);
  assert.equal(new Set(names).size, 41);
  for (const token of SEMANTIC_TOKEN_KEYS) {
    const expected = `${TOKEN_CSS_VAR_PREFIX}${token}`;
    assert.equal(tokenCssVarName(token), expected, token);
    assert.equal(TOKEN_CSS_VAR_NAMES[token], expected, token);
  }

  // All 32 v1 derived token names survive unchanged; the 9 new tokens are additive.
  const v1Names = Object.keys(deriveColorTokens(getSkinById("Catppuccin/Latte").colors));
  assert.equal(v1Names.length, 32);
  for (const name of v1Names) {
    assert.equal(names.includes(name), true, name);
  }
  const addedNames = names.filter((name) => !v1Names.includes(name)).sort();
  assert.deepEqual(addedNames, [
    "--color-on-danger",
    "--color-on-info",
    "--color-on-success",
    "--color-on-warning",
    "--color-primary-active",
    "--color-primary-hover",
    "--color-success-border",
    "--color-text-disabled",
    "--color-text-subtle",
  ]);
});

test("theme schema v2 policy classifies schema versions and keeps the v1 storage version", () => {
  assert.equal(THEME_SCHEMA_VERSION, 2);
  assert.deepEqual([...SUPPORTED_THEME_SCHEMA_VERSIONS], [2]);
  assert.deepEqual([...LEGACY_THEME_SCHEMA_VERSIONS], [1]);
  assert.equal((SUPPORTED_THEME_SCHEMA_VERSIONS as readonly number[]).includes(1), false);
  assert.equal((LEGACY_THEME_SCHEMA_VERSIONS as readonly number[]).includes(2), false);

  const versionKinds: ThemeSchemaVersionKind[] = ["supported", "legacy", "unsupported"];
  assert.deepEqual(versionKinds, ["supported", "legacy", "unsupported"]);

  assert.deepEqual([...PROTOTYPE_POLLUTION_KEYS], ["__proto__", "constructor", "prototype"]);
  assert.deepEqual(THEME_SCHEMA_POLICY.legacySchemaVersions, [1]);
  assert.deepEqual(THEME_SCHEMA_POLICY.supportedSchemaVersions, [2]);
  assert.equal(THEME_SCHEMA_POLICY.unknownSchemaVersion, "reject");
  assert.equal(THEME_SCHEMA_POLICY.unknownTokenKey, "reject");
  assert.equal(THEME_SCHEMA_POLICY.requiredTokenOverride, "reject");
  assert.equal(THEME_SCHEMA_POLICY.compositeTokenOverride, "reject");
  assert.equal(THEME_SCHEMA_POLICY.unknownMetadataField, "ignore");
  assert.deepEqual(THEME_SCHEMA_POLICY.prototypeKeys, ["__proto__", "constructor", "prototype"]);

  // The v1 storage record contract is untouched by the additive v2 schema declarations.
  assert.equal(APPEARANCE_STORAGE_VERSION, 1);
  const stored = JSON.parse(
    serializeAppearanceRecord({ layout: "affection", skinId: DEFAULT_SKIN_ID, customSkins: [] }),
  ) as { version: number };
  assert.equal(stored.version, 1);
});

test("theme definition v2 fixture uses all 15 required tokens with valid overrides and provenance", () => {
  const theme: ThemeDefinition = {
    schemaVersion: 2,
    id: "Example/Dark",
    scheme: "Example",
    palette: "Dark",
    displayName: "Example Dark",
    brightness: "dark",
    tokens: {
      bg: "#101014",
      base: "#16161d",
      surface: "#1e1e28",
      "surface-2": "#282836",
      text: "#e6e6f0",
      "text-muted": "#b0b0c4",
      "on-primary": "#16161d",
      primary: "#a78bfa",
      focus: "#7aa2f7",
      danger: "#f7768e",
      warning: "#e0af68",
      success: "#9ece6a",
      info: "#7dcfff",
      border: "#3a3a4d",
      "border-strong": "#4a4a63",
    },
    overrides: {
      "input-border": "#4a4a6399",
    },
    source: {
      scheme: "Example",
      reference: "example/palette",
      license: "MIT",
      attribution: "Copyright (c) 2026 Example",
    },
  };

  assert.equal(theme.schemaVersion, THEME_SCHEMA_VERSION);
  assert.equal(theme.id, `${theme.scheme}/${theme.palette}`);
  assert.deepEqual(Object.keys(theme.tokens), [...REQUIRED_TOKEN_KEYS]);
  for (const value of Object.values(theme.tokens)) {
    assert.match(value, /^#[0-9a-f]{6}$/);
  }
  for (const key of OPAQUE_TOKEN_KEYS) {
    assert.match(theme.tokens[key], /^#[0-9a-f]{6}$/, key);
  }

  const overrides: ThemeTokenOverrides = theme.overrides ?? {};
  const overrideKeys = Object.keys(overrides);
  assert.equal(overrideKeys.length, 1);
  for (const key of overrideKeys) {
    assert.equal((OVERRIDABLE_TOKEN_KEYS as readonly string[]).includes(key), true, key);
    assert.equal((SEMANTIC_TOKEN_KEYS as readonly string[]).includes(key), true, key);
  }
  assert.equal(overrideKeys.includes("stage-bg"), false);
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(overrideKeys.includes(key), false, key);
  }
  assert.match(overrides["input-border"] ?? "", /^#[0-9a-f]{8}$/);

  const source: ThemeSourceMetadata = theme.source ?? {};
  assert.equal(source.scheme, "Example");
  assert.equal(source.reference, "example/palette");
  assert.equal(source.license, "MIT");
  assert.equal(source.attribution, "Copyright (c) 2026 Example");
  for (const value of Object.values(source)) {
    assert.equal(/^[a-z]+:\/\//.test(value ?? ""), false);
  }
});

// ---------------------------------------------------------------------------
// Theme schema v2 validation and serialization (#127)
// ---------------------------------------------------------------------------

const VALID_THEME_TOKENS = {
  bg: "#101014",
  base: "#16161D",
  surface: "#1e1e28",
  "surface-2": "#282836",
  text: "#e6e6f0",
  "text-muted": "#b0b0c4",
  "on-primary": "#16161d",
  primary: "#a78bfa",
  focus: "#7aa2f7",
  danger: "#f7768e",
  warning: "#e0af68",
  success: "#9ece6a",
  info: "#7dcfff",
  border: "#3a3a4d",
  "border-strong": "#4a4a63",
} as const;

function validThemeInput(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schemaVersion: 2,
    scheme: "Example",
    palette: "Dark",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
    ...overrides,
  };
}

function parsedTheme(
  input: unknown,
  options?: ThemeDefinitionValidationOptions,
): ThemeDefinition {
  const result = parseThemeDefinition(input, options);
  if (!result.ok) {
    assert.fail(`expected a valid theme, got: ${JSON.stringify(result.errors)}`);
  }
  return result.theme;
}

function themeErrorPairs(
  input: unknown,
  options?: ThemeDefinitionValidationOptions,
): Array<[string, string]> {
  const result = parseThemeDefinition(input, options);
  if (result.ok) {
    assert.fail("expected theme validation errors");
  }
  return result.errors.map((error) => [error.field, error.code]);
}

test("normalizeThemeColor accepts 6/8-digit hex and rejects alpha when disallowed", () => {
  assert.equal(normalizeThemeColor("#1E1E2E"), "#1e1e2e");
  assert.equal(normalizeThemeColor("  1e1e2e  "), "#1e1e2e");
  assert.equal(normalizeThemeColor("#4A4A6399"), "#4a4a6399");
  assert.equal(normalizeThemeColor("4a4a6399"), "#4a4a6399");
  assert.equal(normalizeThemeColor("  4A4A6399 ", true), "#4a4a6399");

  // 8-digit values are rejected when alpha is not allowed, even with an `ff` alpha.
  assert.equal(normalizeThemeColor("#4a4a63ff", false), null);
  assert.equal(normalizeThemeColor("4a4a63ff", false), null);
  assert.equal(normalizeThemeColor("#4a4a6300", false), null);
  assert.equal(normalizeThemeColor("#4a4a63", false), "#4a4a63");
  assert.equal(normalizeThemeColor("#4A4A63", false), "#4a4a63");

  const rejected: unknown[] = [
    "#fff",
    "fff",
    "#12345",
    "#1234567",
    "#123456789",
    "#1234567g",
    "# 123456",
    "#123456 #",
    "123456; background: red",
    "red",
    "rebeccapurple",
    "transparent",
    "currentColor",
    "rgb(0, 0, 0)",
    "rgba(0, 0, 0, 0.5)",
    "hsl(0 0% 0%)",
    "var(--color-bg)",
    "calc(1 + 2)",
    "expression(alert(1))",
    "url(https://example.com/x.png)",
    "data:text/html,<script>",
    "#12345\n6",
    123,
    0,
    null,
    undefined,
    true,
    {},
    [],
    ["#123456"],
  ];
  for (const value of rejected) {
    assert.equal(normalizeThemeColor(value), null, `expected reject: ${String(value)}`);
  }
});

test("parseThemeDefinition normalizes a valid v2 definition without mutating the input", () => {
  const input: Record<string, unknown> = {
    schemaVersion: 2,
    id: " Example/Dark ",
    scheme: " Example ",
    palette: " Dark ",
    displayName: "  Example Dark  ",
    brightness: "dark",
    tokens: {
      ...VALID_THEME_TOKENS,
      bg: "101014",
      base: "#16161D",
      surface: " #1E1E28 ",
    },
    overrides: {
      "input-border": "#4A4A6399",
      "primary-soft": "AABBCC",
    },
    source: {
      scheme: " Example ",
      reference: "example/palette",
      license: "Apache-2.0",
      attribution: "Copyright (c) 2026 Example",
    },
    futureMetadata: { anything: true },
    unknownFlag: "ignored",
  };
  const snapshot = JSON.stringify(input);
  const tokens = input.tokens as Record<string, unknown>;
  const overrides = input.overrides as Record<string, unknown>;
  const source = input.source as Record<string, unknown>;
  Object.freeze(tokens);
  Object.freeze(overrides);
  Object.freeze(source);
  Object.freeze(input);

  const theme = parsedTheme(input);
  assert.equal(JSON.stringify(input), snapshot);
  assert.deepEqual(Object.keys(theme), [
    "schemaVersion",
    "id",
    "scheme",
    "palette",
    "displayName",
    "brightness",
    "tokens",
    "overrides",
    "source",
  ]);
  assert.equal(theme.schemaVersion, 2);
  assert.equal(theme.id, "Example/Dark");
  assert.equal(theme.scheme, "Example");
  assert.equal(theme.palette, "Dark");
  assert.equal(theme.displayName, "Example Dark");
  assert.equal(theme.brightness, "dark");
  assert.deepEqual(Object.keys(theme.tokens), [...REQUIRED_TOKEN_KEYS]);
  assert.equal(theme.tokens.bg, "#101014");
  assert.equal(theme.tokens.base, "#16161d");
  assert.equal(theme.tokens.surface, "#1e1e28");
  assert.deepEqual(Object.keys(theme.overrides ?? {}), ["primary-soft", "input-border"]);
  assert.equal(theme.overrides?.["primary-soft"], "#aabbcc");
  assert.equal(theme.overrides?.["input-border"], "#4a4a6399");
  assert.deepEqual(Object.keys(theme.source ?? {}), [...THEME_SOURCE_KEYS]);
  assert.equal(theme.source?.scheme, "Example");
  assert.equal(theme.source?.reference, "example/palette");
  assert.equal(theme.source?.license, "Apache-2.0");
  assert.equal(theme.source?.attribution, "Copyright (c) 2026 Example");
  assert.equal(Object.hasOwn(theme, "futureMetadata"), false);
  assert.equal(Object.hasOwn(theme, "unknownFlag"), false);
  assert.equal(Object.getPrototypeOf(theme), Object.prototype);
});

test("parseThemeDefinition omits empty optional fields and derives the canonical id", () => {
  const theme = parsedTheme({
    schemaVersion: 2,
    scheme: " Example ",
    palette: " Dark ",
    brightness: "light",
    displayName: "   ",
    tokens: { ...VALID_THEME_TOKENS },
    overrides: {},
    source: { scheme: "   ", reference: "", license: "\t", attribution: "  " },
    metadata: { ignored: true },
    futureField: "ignored",
  });
  assert.equal(theme.id, "Example/Dark");
  assert.equal(theme.scheme, "Example");
  assert.equal(theme.palette, "Dark");
  assert.equal(Object.hasOwn(theme, "displayName"), false);
  assert.equal(Object.hasOwn(theme, "overrides"), false);
  assert.equal(Object.hasOwn(theme, "source"), false);
  assert.equal(Object.hasOwn(theme, "metadata"), false);
  assert.equal(Object.hasOwn(theme, "futureField"), false);
  assert.deepEqual(Object.keys(theme), [
    "schemaVersion",
    "id",
    "scheme",
    "palette",
    "brightness",
    "tokens",
  ]);

  const explicitUndefined = parsedTheme(
    validThemeInput({ overrides: undefined, source: undefined, displayName: undefined }),
  );
  assert.equal(Object.hasOwn(explicitUndefined, "overrides"), false);
  assert.equal(Object.hasOwn(explicitUndefined, "source"), false);
  assert.equal(Object.hasOwn(explicitUndefined, "displayName"), false);
});

test("parseThemeDefinition validates displayName length, type, and safety", () => {
  const name64 = "가".repeat(MAX_THEME_DISPLAY_NAME_LENGTH);
  assert.equal(MAX_THEME_DISPLAY_NAME_LENGTH, 64);
  assert.equal(parsedTheme(validThemeInput({ displayName: `  ${name64}  ` })).displayName, name64);

  const tooLong = "가".repeat(MAX_THEME_DISPLAY_NAME_LENGTH + 1);
  assert.deepEqual(themeErrorPairs(validThemeInput({ displayName: tooLong })), [
    ["displayName", "invalid_display_name"],
  ]);
  assert.deepEqual(themeErrorPairs(validThemeInput({ displayName: 42 })), [
    ["displayName", "invalid_display_name"],
  ]);
  assert.deepEqual(themeErrorPairs(validThemeInput({ displayName: { text: "x" } })), [
    ["displayName", "invalid_display_name"],
  ]);
  assert.deepEqual(themeErrorPairs(validThemeInput({ displayName: "<b>Name</b>" })), [
    ["displayName", "unsafe_text"],
  ]);
});

test("classifyThemeSchemaVersion classifies supported, legacy, and unsupported values", () => {
  assert.equal(classifyThemeSchemaVersion(THEME_SCHEMA_VERSION), "supported");
  assert.equal(classifyThemeSchemaVersion(2), "supported");
  assert.equal(classifyThemeSchemaVersion(1), "legacy");
  assert.equal(classifyThemeSchemaVersion(undefined), "legacy");

  const unsupported: unknown[] = [3, 0, -1, 2.5, "2", "1", null, true, false, {}, [], [2], Number.NaN];
  for (const value of unsupported) {
    assert.equal(classifyThemeSchemaVersion(value), "unsupported", String(value));
  }
});

test("parseThemeDefinition rejects legacy and unsupported schema versions", () => {
  assert.deepEqual(themeErrorPairs(validThemeInput({ schemaVersion: 1 })), [
    ["schemaVersion", "legacy_schema_version"],
  ]);
  assert.deepEqual(themeErrorPairs(validThemeInput({ schemaVersion: undefined })), [
    ["schemaVersion", "legacy_schema_version"],
  ]);

  const missing = validThemeInput();
  delete missing.schemaVersion;
  assert.deepEqual(themeErrorPairs(missing), [["schemaVersion", "legacy_schema_version"]]);

  for (const version of [3, "2", null, 0, true]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ schemaVersion: version })),
      [["schemaVersion", "unsupported_schema_version"]],
      String(version),
    );
  }
});

test("parseThemeDefinition reports missing required tokens in canonical order", () => {
  const tokens: Record<string, unknown> = { ...VALID_THEME_TOKENS };
  delete tokens.bg;
  delete tokens.text;
  delete tokens["border-strong"];
  assert.deepEqual(themeErrorPairs(validThemeInput({ tokens })), [
    ["tokens.bg", "missing_token"],
    ["tokens.text", "missing_token"],
    ["tokens.border-strong", "missing_token"],
  ]);
});

test("parseThemeDefinition rejects unknown token keys in sorted order with truncated fields", () => {
  const longKey = `unknown-${"k".repeat(40)}`;
  const truncated = longKey.slice(0, 32);
  const tokens: Record<string, unknown> = {
    ...VALID_THEME_TOKENS,
    zeta: "#000000",
    alpha: "#000000",
    [longKey]: "#000000",
  };
  const result = parseThemeDefinition(validThemeInput({ tokens }));
  assert.equal(result.ok, false);
  if (result.ok) return;
  assert.deepEqual(
    result.errors.map((error) => [error.field, error.code]),
    [
      ["tokens.alpha", "unknown_token"],
      [`tokens.${truncated}`, "unknown_token"],
      ["tokens.zeta", "unknown_token"],
    ],
  );
  const longError = result.errors.find((error) => error.field === `tokens.${truncated}`);
  assert.ok(longError);
  assert.equal(longError.message.includes(truncated), true);
  assert.equal(longError.message.includes(longKey), false);
});

test("parseThemeDefinition rejects opaque alpha on bg/base but allows alpha elsewhere", () => {
  assert.deepEqual(
    themeErrorPairs(
      validThemeInput({
        tokens: {
          ...VALID_THEME_TOKENS,
          bg: "#101014ff",
          base: "#16161d80",
          surface: "#1e1e2880",
          text: "#e6e6f080",
          "surface-2": "#28283600",
          primary: "#a78bfaff",
        },
      }),
    ),
    [
      ["tokens.bg", "opaque_token_alpha"],
      ["tokens.base", "opaque_token_alpha"],
    ],
  );

  const withAlpha = parsedTheme(
    validThemeInput({
      tokens: {
        ...VALID_THEME_TOKENS,
        surface: "#1e1e2880",
        text: "#e6e6f0cc",
        primary: "#a78bfa00",
      },
    }),
  );
  assert.equal(withAlpha.tokens.surface, "#1e1e2880");
  assert.equal(withAlpha.tokens.text, "#e6e6f0cc");
  assert.equal(withAlpha.tokens.primary, "#a78bfa00");
});

test("parseThemeDefinition rejects invalid token colors and non-object tokens", () => {
  assert.deepEqual(
    themeErrorPairs(
      validThemeInput({
        tokens: {
          ...VALID_THEME_TOKENS,
          surface: "red",
          "surface-2": "url(https://evil.example/x)",
          text: "#12345",
          primary: "var(--color-bg)",
          focus: "rgb(1, 2, 3)",
          danger: "calc(1 + 2)",
          warning: "#e0af68; background: red",
        },
      }),
    ),
    [
      ["tokens.surface", "invalid_color"],
      ["tokens.surface-2", "invalid_color"],
      ["tokens.text", "invalid_color"],
      ["tokens.primary", "invalid_color"],
      ["tokens.focus", "invalid_color"],
      ["tokens.danger", "invalid_color"],
      ["tokens.warning", "invalid_color"],
    ],
  );

  for (const tokens of [null, undefined, [], "tokens", 42]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ tokens })),
      [["tokens", "invalid_input"]],
      String(tokens),
    );
  }
});

test("parseThemeDefinition normalizes valid overrides in canonical order", () => {
  const theme = parsedTheme(
    validThemeInput({
      overrides: {
        "scrim-end": "00000000",
        "input-border": "#4A4A63FF",
        "text-subtle": "#AABBCC",
      },
    }),
  );
  const overrides = theme.overrides ?? {};
  assert.deepEqual(Object.keys(overrides), ["text-subtle", "input-border", "scrim-end"]);
  assert.equal(overrides["text-subtle"], "#aabbcc");
  assert.equal(overrides["input-border"], "#4a4a63ff");
  assert.equal(overrides["scrim-end"], "#00000000");
});

test("parseThemeDefinition rejects required, composite, unknown, and invalid overrides", () => {
  assert.deepEqual(
    themeErrorPairs(
      validThemeInput({
        overrides: {
          primary: "#aabbcc",
          bg: "#000000",
          "stage-bg": "#000000",
          secondary: "#000000",
          "not-a-token": "#000000",
          "input-border": "not-a-color",
        },
      }),
    ),
    [
      ["overrides.bg", "required_token_override"],
      ["overrides.not-a-token", "unknown_override_key"],
      ["overrides.primary", "required_token_override"],
      ["overrides.secondary", "unknown_override_key"],
      ["overrides.stage-bg", "composite_token_override"],
      ["overrides.input-border", "invalid_color"],
    ],
  );

  for (const overrides of [null, [], "input-border", 7]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ overrides })),
      [["overrides", "invalid_input"]],
      String(overrides),
    );
  }
});

test("parseThemeDefinition enforces v1-compatible scheme and palette name rules", () => {
  for (const scheme of ["", "   ", "A/B", "x".repeat(MAX_SKIN_NAME_LENGTH + 1)]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ scheme })),
      [["scheme", "invalid_scheme"]],
      JSON.stringify(scheme),
    );
  }
  for (const palette of ["", "  ", "A/B", "y".repeat(MAX_SKIN_NAME_LENGTH + 1)]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ palette })),
      [["palette", "invalid_palette"]],
      JSON.stringify(palette),
    );
  }
  for (const scheme of [123, null, {}, ["Example"]]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ scheme })),
      [["scheme", "invalid_scheme"]],
      String(scheme),
    );
  }

  // 32 characters are allowed.
  const longName = "x".repeat(MAX_SKIN_NAME_LENGTH);
  const theme = parsedTheme(validThemeInput({ scheme: longName }));
  assert.equal(theme.scheme, longName);
  assert.equal(theme.id, `${longName}/Dark`);

  // Names are trimmed before validation.
  const trimmed = parsedTheme(validThemeInput({ scheme: "  Example  ", palette: "  Dark  " }));
  assert.equal(trimmed.id, "Example/Dark");
});

test("parseThemeDefinition rejects reserved built-in scheme names unless explicitly allowed", () => {
  for (const scheme of ["Catppuccin", "catppuccin", "CATPPUCCIN", "Affection", "affection"]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ scheme, palette: "Custom" })),
      [["scheme", "reserved_scheme"]],
      scheme,
    );
  }

  const allowed = parsedTheme(validThemeInput({ scheme: "Catppuccin", palette: "Custom" }), {
    allowReservedScheme: true,
  });
  assert.equal(allowed.id, "Catppuccin/Custom");

  // Reserved names only protect the scheme field; palette names stay valid like v1.
  const paletteName = parsedTheme(validThemeInput({ scheme: "Example", palette: "Catppuccin" }));
  assert.equal(paletteName.id, "Example/Catppuccin");
});

test("parseThemeDefinition validates explicit ids and rejects duplicates while honoring excludeId", () => {
  assert.deepEqual(themeErrorPairs(validThemeInput({ id: "Other/Dark" })), [
    ["id", "invalid_id"],
  ]);
  assert.deepEqual(themeErrorPairs(validThemeInput({ id: 123 })), [["id", "invalid_id"]]);
  assert.deepEqual(themeErrorPairs(validThemeInput({ id: "Example/Dark/Extra" })), [
    ["id", "invalid_id"],
  ]);

  const trimmed = parsedTheme(validThemeInput({ id: "  Example/Dark  " }));
  assert.equal(trimmed.id, "Example/Dark");

  assert.deepEqual(
    themeErrorPairs(validThemeInput({ id: "Example/Dark" }), {
      existingIds: ["Catppuccin/Latte", "Example/Dark"],
    }),
    [["id", "duplicate_id"]],
  );

  const edited = parsedTheme(validThemeInput({ id: "Example/Dark" }), {
    existingIds: ["Catppuccin/Latte", "Example/Dark"],
    excludeId: "Example/Dark",
  });
  assert.equal(edited.id, "Example/Dark");

  const distinct = parsedTheme(validThemeInput({ id: "Example/Dark" }), {
    existingIds: ["Catppuccin/Latte", "Other/Dark"],
  });
  assert.equal(distinct.id, "Example/Dark");
});

test("parseThemeDefinition requires light or dark brightness", () => {
  assert.equal(parsedTheme(validThemeInput({ brightness: "light" })).brightness, "light");
  assert.equal(parsedTheme(validThemeInput({ brightness: "dark" })).brightness, "dark");
  for (const brightness of ["Light", "DARK", "medium", "", null, undefined, 1, true]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ brightness })),
      [["brightness", "invalid_brightness"]],
      String(brightness),
    );
  }
});

test("parseThemeDefinition rejects prototype pollution keys at every level without polluting Object.prototype", () => {
  const tokensJson = JSON.stringify(VALID_THEME_TOKENS);
  const rootInput: unknown = JSON.parse(
    `{"schemaVersion":2,"scheme":"Example","palette":"Dark","brightness":"dark","tokens":${tokensJson},"__proto__":{"polluted":"root"},"constructor":{"prototype":{"polluted":"root"}},"prototype":{"polluted":"root"}}`,
  );
  const rootResult = parseThemeDefinition(rootInput);
  assert.equal(rootResult.ok, false);
  if (!rootResult.ok) {
    assert.deepEqual(
      rootResult.errors.map((error) => [error.field, error.code]),
      [
        ["__proto__", "prototype_key"],
        ["constructor", "prototype_key"],
        ["prototype", "prototype_key"],
      ],
    );
  }

  const nested: Array<[string, string]> = [
    [
      "tokens",
      `{"__proto__":{"polluted":"tokens"},"constructor":{"prototype":{"polluted":"tokens"}},"prototype":{"polluted":"tokens"}}`,
    ],
    [
      "overrides",
      `{"__proto__":"#000000","constructor":"#000000","prototype":"#000000"}`,
    ],
    ["source", `{"__proto__":"polluted","constructor":"polluted","prototype":"polluted"}`],
  ];
  for (const [field, nestedJson] of nested) {
    const parts = [
      `"schemaVersion":2`,
      `"scheme":"Example"`,
      `"palette":"Dark"`,
      `"brightness":"dark"`,
      `"tokens":${field === "tokens" ? nestedJson : tokensJson}`,
    ];
    if (field !== "tokens") parts.push(`"${field}":${nestedJson}`);
    const parsed: unknown = JSON.parse(`{${parts.join(",")}}`);
    const result = parseThemeDefinition(parsed);
    assert.equal(result.ok, false, field);
    if (!result.ok) {
      assert.deepEqual(
        result.errors.map((error) => [error.field, error.code]),
        [
          [`${field}.__proto__`, "prototype_key"],
          [`${field}.constructor`, "prototype_key"],
          [`${field}.prototype`, "prototype_key"],
        ],
        field,
      );
    }
  }

  assert.equal(Object.hasOwn(Object.prototype, "polluted"), false);
  assert.equal("polluted" in {}, false);
  assert.equal(({} as Record<string, unknown>).polluted, undefined);
  assert.equal((JSON.parse("{}") as Record<string, unknown>).polluted, undefined);
});

test("parseThemeDefinition rejects CSS, URL, HTML, script, and control characters in metadata text", () => {
  const unsafeValues = [
    "url(https://evil.example/x)",
    "URL(https://evil.example/x)",
    "var(--color-bg)",
    "calc(1 + 2)",
    "expression(alert(1))",
    "eval(1)",
    "attr(data-x)",
    "env(secret)",
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "color: red; background: blue",
    "a { color: red }",
    "`${alert(1)}`",
    "@import url(x)",
    "@IMPORT 'x'",
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    "vbscript:msgbox(1)",
    "data:text/html,<script>",
    "https://example.com/theme",
    "http://example.com",
    "line\nbreak",
    "tab\tchar",
    "nul\u0000byte",
    "del\u007fchar",
  ];
  for (const value of unsafeValues) {
    const result = parseThemeDefinition(validThemeInput({ source: { reference: value } }));
    assert.equal(result.ok, false, JSON.stringify(value));
    if (!result.ok) {
      assert.deepEqual(
        result.errors.map((error) => [error.field, error.code]),
        [["source.reference", "unsafe_text"]],
        JSON.stringify(value),
      );
    }
  }

  // Legitimate provenance values still pass.
  const safe = parsedTheme(
    validThemeInput({
      source: {
        scheme: "Example",
        reference: "example/palette",
        license: "Apache-2.0",
        attribution: "Copyright (c) 2026 Example",
      },
    }),
  );
  assert.deepEqual(safe.source, {
    scheme: "Example",
    reference: "example/palette",
    license: "Apache-2.0",
    attribution: "Copyright (c) 2026 Example",
  });

  const korean = parsedTheme(
    validThemeInput({ displayName: "예시 테마", source: { attribution: "저작자 예시" } }),
  );
  assert.equal(korean.displayName, "예시 테마");
  assert.equal(korean.source?.attribution, "저작자 예시");
});

test("parseThemeDefinition rejects unsafe text in scheme, palette, and displayName", () => {
  for (const value of ["a<b>c", "x;y", "calc(1)", "javascript:alert(1)", "`x`"]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ scheme: value })),
      [["scheme", "unsafe_text"]],
      value,
    );
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ palette: value })),
      [["palette", "unsafe_text"]],
      value,
    );
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ displayName: value })),
      [["displayName", "unsafe_text"]],
      value,
    );
  }
});

test("parseThemeDefinition enforces definition, source, and field size limits", () => {
  const tooManyFields = validThemeInput();
  for (let index = 0; index < MAX_THEME_DEFINITION_KEYS; index += 1) {
    tooManyFields[`extra${index}`] = index;
  }
  assert.equal(Object.keys(tooManyFields).length > MAX_THEME_DEFINITION_KEYS, true);
  assert.deepEqual(themeErrorPairs(tooManyFields), [["form", "input_too_large"]]);

  const maxFields = validThemeInput();
  const baseKeyCount = Object.keys(maxFields).length;
  for (let index = 0; index < MAX_THEME_DEFINITION_KEYS - baseKeyCount; index += 1) {
    maxFields[`extra${index}`] = index;
  }
  assert.equal(Object.keys(maxFields).length, MAX_THEME_DEFINITION_KEYS);
  assert.equal(parsedTheme(maxFields).id, "Example/Dark");

  const sourceTooMany: Record<string, string> = {};
  for (let index = 0; index < MAX_THEME_SOURCE_KEYS; index += 1) {
    sourceTooMany[`extra${index}`] = "x";
  }
  sourceTooMany.scheme = "Example";
  assert.equal(Object.keys(sourceTooMany).length, MAX_THEME_SOURCE_KEYS + 1);
  assert.deepEqual(themeErrorPairs(validThemeInput({ source: sourceTooMany })), [
    ["source", "input_too_large"],
  ]);

  const maxSourceLength = "a".repeat(MAX_THEME_SOURCE_FIELD_LENGTH);
  assert.equal(
    parsedTheme(validThemeInput({ source: { reference: maxSourceLength } })).source?.reference,
    maxSourceLength,
  );
  assert.deepEqual(
    themeErrorPairs(
      validThemeInput({ source: { reference: "a".repeat(MAX_THEME_SOURCE_FIELD_LENGTH + 1) } }),
    ),
    [["source.reference", "invalid_source_field"]],
  );
  assert.deepEqual(themeErrorPairs(validThemeInput({ source: { reference: 123 } })), [
    ["source.reference", "invalid_source_field"],
  ]);

  const ignored = parsedTheme(
    validThemeInput({ source: { scheme: "Example", unknown: "ignored" } }),
  );
  assert.deepEqual(Object.keys(ignored.source ?? {}), ["scheme"]);
  assert.equal(Object.hasOwn(ignored.source ?? {}, "unknown"), false);

  for (const source of [null, [], "source", 7]) {
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ source })),
      [["source", "invalid_input"]],
      String(source),
    );
  }
});

test("parseThemeDefinition rejects non-object input", () => {
  for (const input of [null, undefined, "theme", 42, true, [], [validThemeInput()]]) {
    assert.deepEqual(
      themeErrorPairs(input),
      [["form", "invalid_input"]],
      String(input),
    );
  }
});

test("serializeThemeDefinition is deterministic and round-trips through parseThemeDefinition", () => {
  const input = validThemeInput({
    id: "Example/Dark",
    displayName: "Example Dark",
    tokens: { ...VALID_THEME_TOKENS, bg: "101014" },
    overrides: { "input-border": "#4A4A6399", "primary-soft": "#AABBCC" },
    source: {
      scheme: "Example",
      reference: "example/palette",
      license: "MIT",
      attribution: "Copyright (c) 2026 Example",
    },
    ignoredMetadata: "not copied",
  });
  const theme = parsedTheme(input);
  const first = serializeThemeDefinition(theme);
  const parsedJson = JSON.parse(first) as Record<string, unknown>;
  assert.deepEqual(Object.keys(parsedJson), [
    "schemaVersion",
    "id",
    "scheme",
    "palette",
    "displayName",
    "brightness",
    "tokens",
    "overrides",
    "source",
  ]);
  assert.equal(parsedJson.schemaVersion, 2);
  assert.deepEqual(Object.keys(parsedJson.tokens as Record<string, unknown>), [
    ...REQUIRED_TOKEN_KEYS,
  ]);
  assert.deepEqual(Object.keys(parsedJson.overrides as Record<string, unknown>), [
    "primary-soft",
    "input-border",
  ]);
  assert.deepEqual(Object.keys(parsedJson.source as Record<string, unknown>), [
    ...THEME_SOURCE_KEYS,
  ]);

  const reparsed = parseThemeDefinition(parsedJson);
  assert.equal(reparsed.ok, true);
  if (reparsed.ok) assert.deepEqual(reparsed.theme, theme);
  assert.equal(serializeThemeDefinition(theme), first);

  const withExtra = { ...theme, extraRuntimeKey: "ignored" } as unknown as ThemeDefinition;
  assert.equal(serializeThemeDefinition(withExtra), first);

  const minimal = parsedTheme({
    schemaVersion: 2,
    scheme: "Example",
    palette: "Dark",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  });
  const minimalJson = JSON.parse(serializeThemeDefinition(minimal)) as Record<string, unknown>;
  assert.deepEqual(Object.keys(minimalJson), [
    "schemaVersion",
    "id",
    "scheme",
    "palette",
    "brightness",
    "tokens",
  ]);
  assert.equal(Object.hasOwn(minimalJson, "displayName"), false);
  assert.equal(Object.hasOwn(minimalJson, "overrides"), false);
  assert.equal(Object.hasOwn(minimalJson, "source"), false);
  assert.equal(
    serializeThemeDefinition(minimal),
    serializeThemeDefinition(parsedTheme(JSON.parse(serializeThemeDefinition(minimal)))),
  );
});

test("parseAppearanceRecordV2 parses and round-trips a valid v2 record", () => {
  const custom = parsedTheme(
    validThemeInput({
      scheme: "Mine",
      palette: "Dusk",
      displayName: "Mine Dusk",
      overrides: { "input-border": "#4a4a6399" },
      source: { scheme: "Mine", license: "MIT" },
    }),
  );
  const state: AppearanceStateV2 = {
    layout: "affection",
    skinId: "Mine/Dusk",
    customSkins: [custom],
  };
  const raw = serializeAppearanceRecordV2(state);
  const record = JSON.parse(raw) as Record<string, unknown>;
  assert.equal(APPEARANCE_STORAGE_VERSION_V2, 2);
  assert.deepEqual(Object.keys(record), ["version", "layout", "skin", "customSkins"]);
  assert.equal(record.version, 2);
  assert.equal(record.layout, "affection");
  assert.equal(record.skin, "Mine/Dusk");
  assert.deepEqual(record.customSkins, [JSON.parse(serializeThemeDefinition(custom))]);

  const reparsed = parseAppearanceRecordV2(raw);
  assert.equal(reparsed.layout, "affection");
  assert.equal(reparsed.skinId, "Mine/Dusk");
  assert.deepEqual(reparsed.customSkins, [custom]);
  assert.equal(serializeAppearanceRecordV2(reparsed), raw);
});

test("parseAppearanceRecordV2 resolves the active skin against builtins and accepted custom themes", () => {
  const builtinRecord = JSON.stringify({
    version: 2,
    layout: "affection",
    skin: "Catppuccin/Mocha",
    customSkins: [],
  });
  assert.equal(parseAppearanceRecordV2(builtinRecord).skinId, "Catppuccin/Mocha");

  const customBuiltin = parseAppearanceRecordV2(
    JSON.stringify({ version: 2, layout: "affection", skin: "Builtin/Extra", customSkins: [] }),
    { builtinSkinIds: ["Builtin/Extra"] },
  );
  assert.equal(customBuiltin.skinId, "Builtin/Extra");

  const missingSkin = parseAppearanceRecordV2(
    JSON.stringify({ version: 2, layout: "affection", skin: "Missing/Skin", customSkins: [] }),
  );
  assert.equal(missingSkin.skinId, DEFAULT_SKIN_ID);
  assert.equal(missingSkin.skinId, "Catppuccin/Latte");

  const unknownLayout = parseAppearanceRecordV2(
    JSON.stringify({ version: 2, layout: "unknown", skin: "Catppuccin/Latte", customSkins: [] }),
  );
  assert.equal(unknownLayout.layout, DEFAULT_LAYOUT_ID);
  assert.equal(unknownLayout.layout, "affection");

  const nonStringSkin = parseAppearanceRecordV2(
    JSON.stringify({ version: 2, layout: "affection", skin: 42, customSkins: [] }),
  );
  assert.equal(nonStringSkin.skinId, DEFAULT_SKIN_ID);
});

test("parseAppearanceRecordV2 keeps valid custom themes and skips corrupt, duplicate, and reserved entries", () => {
  const dusk = {
    schemaVersion: 2,
    scheme: "Mine",
    palette: "Dusk",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  };
  const dawn = {
    schemaVersion: 2,
    scheme: "Mine",
    palette: "Dawn",
    brightness: "light",
    tokens: { ...VALID_THEME_TOKENS },
  };
  const corrupt = {
    schemaVersion: 2,
    scheme: "Broken",
    palette: "One",
    brightness: "dark",
    tokens: { bg: "#000000" },
  };
  const badColor = {
    schemaVersion: 2,
    scheme: "Bad",
    palette: "One",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS, text: "red" },
  };
  const reservedCatppuccin = {
    schemaVersion: 2,
    scheme: "Catppuccin",
    palette: "Custom",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  };
  const reservedAffection = {
    schemaVersion: 2,
    scheme: "affection",
    palette: "Custom",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  };
  const legacy = {
    schemaVersion: 1,
    scheme: "Old",
    palette: "One",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  };
  const raw = JSON.stringify({
    version: 2,
    layout: "affection",
    skin: "Mine/Dawn",
    customSkins: [
      dusk,
      corrupt,
      "nope",
      null,
      42,
      dawn,
      dusk,
      badColor,
      reservedCatppuccin,
      reservedAffection,
      legacy,
    ],
  });
  const state = parseAppearanceRecordV2(raw);
  assert.deepEqual(
    state.customSkins.map((theme) => theme.id),
    ["Mine/Dusk", "Mine/Dawn"],
  );
  assert.equal(state.skinId, "Mine/Dawn");

  const notArray = parseAppearanceRecordV2(
    JSON.stringify({ version: 2, layout: "affection", skin: "Catppuccin/Latte", customSkins: "nope" }),
  );
  assert.deepEqual(notArray.customSkins, []);
});

test("parseAppearanceRecordV2 falls back to fresh defaults for corrupt records", () => {
  const corrupt: Array<string | null | undefined> = [
    null,
    undefined,
    "",
    "   ",
    "not json",
    "{",
    "[]",
    "null",
    '"text"',
    "42",
    "true",
    "{}",
    JSON.stringify({ version: 1, layout: "affection", skin: "Catppuccin/Latte", customSkins: [] }),
    JSON.stringify({ version: 3, layout: "affection", skin: "Catppuccin/Latte", customSkins: [] }),
    JSON.stringify({ version: "2", layout: "affection", skin: "Catppuccin/Latte", customSkins: [] }),
  ];
  for (const raw of corrupt) {
    assert.deepEqual(
      parseAppearanceRecordV2(raw),
      { layout: DEFAULT_LAYOUT_ID, skinId: DEFAULT_SKIN_ID, customSkins: [] },
      String(raw),
    );
  }

  assert.equal(DEFAULT_APPEARANCE_V2.layout, "affection");
  assert.equal(DEFAULT_APPEARANCE_V2.skinId, "Catppuccin/Latte");
  assert.deepEqual([...DEFAULT_APPEARANCE_V2.customSkins], []);

  // Each fallback returns a fresh object and array.
  const first = parseAppearanceRecordV2("not json");
  const second = parseAppearanceRecordV2("not json");
  assert.notEqual(first, second);
  assert.notEqual(first.customSkins, second.customSkins);
  assert.notEqual(first, DEFAULT_APPEARANCE_V2);

  // Root prototype pollution keys reject the whole record.
  const pollutedRoot = `{"version":2,"layout":"affection","skin":"Catppuccin/Latte","customSkins":[],"__proto__":{"polluted":"record"},"constructor":{"prototype":{"polluted":"record"}},"prototype":{"polluted":"record"}}`;
  assert.deepEqual(parseAppearanceRecordV2(pollutedRoot), {
    layout: DEFAULT_LAYOUT_ID,
    skinId: DEFAULT_SKIN_ID,
    customSkins: [],
  });
  assert.equal(Object.hasOwn(Object.prototype, "polluted"), false);
});

test("parseAppearanceRecordV2 limits custom themes and rejects oversized records", () => {
  const themes = Array.from({ length: MAX_CUSTOM_THEMES + 6 }, (_, index) => ({
    schemaVersion: 2,
    scheme: `Scheme${index}`,
    palette: "Dark",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  }));
  const raw = JSON.stringify({
    version: 2,
    layout: "affection",
    skin: "Scheme0/Dark",
    customSkins: themes,
  });
  assert.equal(raw.length < MAX_APPEARANCE_RECORD_LENGTH, true);
  const state = parseAppearanceRecordV2(raw);
  assert.equal(state.customSkins.length, MAX_CUSTOM_THEMES);
  assert.equal(state.customSkins[0]?.id, "Scheme0/Dark");
  assert.equal(state.customSkins[MAX_CUSTOM_THEMES - 1]?.id, `Scheme${MAX_CUSTOM_THEMES - 1}/Dark`);
  assert.equal(state.skinId, "Scheme0/Dark");

  const oversized = `{"version":2,"layout":"affection","skin":"Catppuccin/Latte","customSkins":[],"note":"${"a".repeat(MAX_APPEARANCE_RECORD_LENGTH)}"}`;
  assert.equal(oversized.length > MAX_APPEARANCE_RECORD_LENGTH, true);
  assert.deepEqual(parseAppearanceRecordV2(oversized), {
    layout: DEFAULT_LAYOUT_ID,
    skinId: DEFAULT_SKIN_ID,
    customSkins: [],
  });
});

test("serializeAppearanceRecordV2 resolves layout and skin and emits canonical themes", () => {
  const invalidState = {
    layout: "unknown",
    skinId: "Missing/Skin",
    customSkins: [],
  } as unknown as AppearanceStateV2;
  const fallback = JSON.parse(serializeAppearanceRecordV2(invalidState)) as Record<string, unknown>;
  assert.deepEqual(fallback, {
    version: 2,
    layout: "affection",
    skin: "Catppuccin/Latte",
    customSkins: [],
  });

  const customBuiltin = JSON.parse(
    serializeAppearanceRecordV2(
      { layout: "affection", skinId: "Builtin/Extra", customSkins: [] },
      { builtinSkinIds: ["Builtin/Extra"] },
    ),
  ) as Record<string, unknown>;
  assert.equal(customBuiltin.skin, "Builtin/Extra");

  const unnormalized = {
    schemaVersion: 2,
    id: "Mine/Dusk",
    scheme: "Mine",
    palette: "Dusk",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS, bg: "101014", surface: "#1E1E28" },
    overrides: { "input-border": "#4A4A6399" },
    source: { scheme: "Mine", license: "MIT", ignored: "dropped" },
    extraRuntimeKey: "dropped",
  } as unknown as ThemeDefinition;
  const record = JSON.parse(
    serializeAppearanceRecordV2({
      layout: "affection",
      skinId: "Mine/Dusk",
      customSkins: [unnormalized, unnormalized],
    }),
  ) as { customSkins: Array<Record<string, unknown>> };
  assert.equal(record.customSkins.length, 1);
  const theme = record.customSkins[0];
  assert.ok(theme);
  assert.equal(theme.id, "Mine/Dusk");
  const tokens = theme.tokens as Record<string, string>;
  assert.equal(tokens.bg, "#101014");
  assert.equal(tokens.surface, "#1e1e28");
  assert.deepEqual(Object.keys(tokens), [...REQUIRED_TOKEN_KEYS]);
  assert.deepEqual(theme.overrides, { "input-border": "#4a4a6399" });
  assert.deepEqual(theme.source, { scheme: "Mine", license: "MIT" });
  assert.equal(Object.hasOwn(theme, "extraRuntimeKey"), false);
});

// ---------------------------------------------------------------------------
// Theme schema v2 deterministic Token Resolver (#128)
// ---------------------------------------------------------------------------

const GOLDEN_RESOLVED_THEME = {
  bg: "#101014",
  base: "#16161d",
  surface: "#1e1e28",
  "surface-2": "#282836",
  text: "#e6e6f0",
  "text-muted": "#b0b0c4",
  "on-primary": "#16161d",
  primary: "#a78bfa",
  focus: "#7aa2f7",
  danger: "#f7768e",
  warning: "#e0af68",
  success: "#9ece6a",
  info: "#7dcfff",
  border: "#3a3a4d",
  "border-strong": "#4a4a63",
  "text-subtle": "#858595",
  "text-disabled": "#5b5b68",
  "primary-hover": "#dedbf1",
  "primary-active": "#d7d0f2",
  "primary-soft": "#302b45",
  "danger-bg": "#3a252f",
  "danger-border": "#7b4150",
  "on-danger": "#101014",
  "warning-bg": "#42382e",
  "warning-border": "#7b6343",
  "on-warning": "#101014",
  "success-bg": "#2e372b",
  "success-border": "#536940",
  "on-success": "#101014",
  "info-bg": "#263441",
  "info-border": "#446983",
  "on-info": "#101014",
  "input-bg": "rgba(22, 22, 29, 0.55)",
  "input-border": "rgba(125, 125, 148, 0.6)",
  "overlay-bg": "rgba(22, 22, 29, 0.92)",
  backdrop: "rgba(16, 16, 20, 0.5)",
  scrim: "rgba(16, 16, 20, 0.72)",
  "scrim-end": "rgba(16, 16, 20, 0)",
  shadow: "rgba(16, 16, 20, 0.35)",
  "text-shadow": "rgba(22, 22, 29, 0.85)",
  "stage-bg": "radial-gradient(circle at 50% 24%, #191921 0%, #1e1e28 100%)",
} as const;

function resolvedTokensFor(input: unknown): ResolvedTheme {
  const result = resolveThemeTokens(input as ThemeTokenInput);
  if (!result.ok) {
    assert.fail(`expected a valid token resolution, got: ${JSON.stringify(result.errors)}`);
  }
  return result.theme;
}

function resolutionErrorPairs(input: unknown): Array<[string, string]> {
  const result = resolveThemeTokens(input as ThemeTokenInput);
  if (result.ok) {
    assert.fail("expected token resolution errors");
  }
  return result.errors.map((error) => [error.field, error.code]);
}

test("resolveThemeTokens computes all 41 tokens from the 15 required tokens", () => {
  const result = resolveThemeTokens({
    schemaVersion: 2,
    tokens: { ...VALID_THEME_TOKENS },
  });
  assert.equal(result.ok, true);
  if (!result.ok) return;
  assert.equal(Object.keys(result.theme).length, 41);
  assert.deepEqual(Object.keys(result.theme), [...SEMANTIC_TOKEN_KEYS]);
  assert.deepEqual(result.theme, GOLDEN_RESOLVED_THEME);
  assert.equal(Object.isFrozen(result.theme), true);
});

test("resolveThemeTokens is deterministic, key-order independent, and does not mutate input", () => {
  const input: ThemeTokenInput = {
    schemaVersion: 2,
    tokens: { ...VALID_THEME_TOKENS },
    overrides: { scrim: "#FF000080", "input-border": "#4A4A6399" },
  };
  const snapshot = JSON.stringify(input);
  const first = resolveThemeTokens(input);
  const second = resolveThemeTokens(input);
  assert.equal(first.ok, true);
  assert.equal(second.ok, true);
  if (!first.ok || !second.ok) return;
  assert.deepEqual(first.theme, second.theme);
  assert.deepEqual(Object.keys(first.theme), Object.keys(second.theme));
  assert.notEqual(first.theme, second.theme);
  assert.equal(JSON.stringify(input), snapshot);

  // Token and override key insertion order does not change the result.
  const reversedTokens = Object.fromEntries(Object.entries(VALID_THEME_TOKENS).reverse());
  const reordered = resolveThemeTokens({
    schemaVersion: 2,
    tokens: reversedTokens as unknown as ThemeTokenInput["tokens"],
    overrides: { "input-border": "#4A4A6399", scrim: "#FF000080" },
  });
  assert.equal(reordered.ok, true);
  if (!reordered.ok) return;
  assert.deepEqual(reordered.theme, first.theme);
  assert.deepEqual(Object.keys(reordered.theme), [...SEMANTIC_TOKEN_KEYS]);

  // Frozen inputs resolve without attempting any writes.
  const frozenInput: ThemeTokenInput = Object.freeze({
    schemaVersion: 2,
    tokens: Object.freeze({ ...VALID_THEME_TOKENS }),
    overrides: Object.freeze({ scrim: "#FF000080", "input-border": "#4A4A6399" }),
  });
  const frozenResult = resolveThemeTokens(frozenInput);
  assert.equal(frozenResult.ok, true);
  if (frozenResult.ok) assert.deepEqual(frozenResult.theme, first.theme);
});

test("resolveThemeTokens applies overrides and propagates them to dependent tokens", () => {
  const baseTheme = resolvedTokensFor({
    schemaVersion: 2,
    tokens: { ...VALID_THEME_TOKENS },
  });

  const scrimOverride = resolvedTokensFor({
    schemaVersion: 2,
    tokens: { ...VALID_THEME_TOKENS },
    overrides: { scrim: "#FF000080" },
  });
  assert.equal(scrimOverride.scrim, "#ff000080");
  assert.equal(scrimOverride["scrim-end"], "rgba(255, 0, 0, 0)");
  assert.notEqual(scrimOverride.scrim, baseTheme.scrim);

  const scrimEndOverride = resolvedTokensFor({
    schemaVersion: 2,
    tokens: { ...VALID_THEME_TOKENS },
    overrides: { "scrim-end": "#00FF0080" },
  });
  assert.equal(scrimEndOverride.scrim, baseTheme.scrim);
  assert.equal(scrimEndOverride["scrim-end"], "#00ff0080");

  const inputBorderOverride = resolvedTokensFor({
    schemaVersion: 2,
    tokens: { ...VALID_THEME_TOKENS },
    overrides: { "input-border": "#4A4A6399" },
  });
  assert.equal(inputBorderOverride["input-border"], "#4a4a6399");
  assert.notEqual(inputBorderOverride["input-border"], baseTheme["input-border"]);
});

test("resolveThemeTokens matches v1 deriveColorTokens across all builtin skins", () => {
  for (const skin of BUILTIN_SKINS) {
    const colors = skin.colors;
    const tokens: ThemeTokenInput["tokens"] = {
      bg: colors.crust,
      base: colors.base,
      surface: colors.mantle,
      "surface-2": colors.surface0,
      text: colors.text,
      "text-muted": colors.subtext1,
      "on-primary": colors.base,
      primary: colors.mauve,
      focus: colors.blue,
      danger: colors.red,
      warning: colors.yellow,
      success: colors.green,
      info: colors.blue,
      border: colors.surface1,
      "border-strong": colors.surface2,
    };
    const theme = resolvedTokensFor({ schemaVersion: 2, tokens });
    const v2Vars = resolvedThemeCssVariables(theme);
    const v1Vars = deriveColorTokens(colors);
    const v1Keys = Object.keys(v1Vars).filter((key) => key !== "--color-input-border");
    assert.equal(v1Keys.length, 31, skin.id);
    for (const key of v1Keys) {
      assert.equal(v2Vars[key], v1Vars[key], `${skin.id} ${key}`);
    }
    assert.equal(Object.keys(v2Vars).length, 41, skin.id);

    // Alpha tokens use the same rgba(r, g, b, a) formatting as the v1 helper.
    assert.match(v2Vars["--color-input-bg"] ?? "", /^rgba\(\d+, \d+, \d+, 0\.55\)$/);
    assert.match(v2Vars["--color-input-border"] ?? "", /^rgba\(\d+, \d+, \d+, 0\.6\)$/);
    assert.match(v2Vars["--color-overlay-bg"] ?? "", /^rgba\(\d+, \d+, \d+, 0\.92\)$/);
    assert.match(v2Vars["--color-backdrop"] ?? "", /^rgba\(\d+, \d+, \d+, 0\.5\)$/);
    assert.match(v2Vars["--color-scrim"] ?? "", /^rgba\(\d+, \d+, \d+, 0\.72\)$/);
    assert.match(v2Vars["--color-scrim-end"] ?? "", /^rgba\(\d+, \d+, \d+, 0\)$/);
    assert.match(v2Vars["--color-shadow"] ?? "", /^rgba\(\d+, \d+, \d+, 0\.35\)$/);
    assert.match(v2Vars["--color-text-shadow"] ?? "", /^rgba\(\d+, \d+, \d+, 0\.85\)$/);
  }
});

test("pickContrast chooses the highest contrast candidate and breaks ties in order", () => {
  assert.equal(pickContrast("#000000", ["#111111", "#ffffff"]), "#ffffff");
  assert.equal(pickContrast("#ffffff", ["#ffffff", "#000000"]), "#000000");
  // Strictly greater comparison keeps the earlier candidate on exact ties.
  assert.equal(pickContrast("#000000", ["#ffffff", "#FFFFFF", "#808080"]), "#ffffff");
  assert.equal(pickContrast("#000000", ["#808080", "#FFFFFF", "#ffffff"]), "#FFFFFF");
  assert.throws(() => pickContrast("#000000", []), /대비 후보 색상이 비어 있습니다/);
});

test("resolveThemeTokens breaks on-* contrast ties in base, text, bg order", () => {
  // Highest contrast wins.
  const highest = resolvedTokensFor({
    tokens: { ...VALID_THEME_TOKENS, danger: "#000000", base: "#ffffff", text: "#808080", bg: "#101014" },
  });
  assert.equal(highest["on-danger"], "#ffffff");

  // base and text have equal luminance; base is earlier, so base wins.
  const baseWinsTie = resolvedTokensFor({
    tokens: { ...VALID_THEME_TOKENS, danger: "#000000", base: "#ffffff", text: "#ffffffff", bg: "#808080" },
  });
  assert.equal(baseWinsTie["on-danger"], "#ffffff");

  // text and bg have equal luminance; text is earlier, so text wins.
  const textWinsTie = resolvedTokensFor({
    tokens: { ...VALID_THEME_TOKENS, danger: "#000000", base: "#808080", text: "#ffffffff", bg: "#ffffff" },
  });
  assert.equal(textWinsTie["on-danger"], "#ffffffff");
});

test("resolveThemeTokens rejects invalid overrides", () => {
  assert.deepEqual(
    resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS }, overrides: { primary: "#ffffff" } }),
    [["overrides.primary", "required_token_override"]],
  );
  assert.deepEqual(
    resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS }, overrides: { "stage-bg": "#000000" } }),
    [["overrides.stage-bg", "composite_token_override"]],
  );
  assert.deepEqual(
    resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS }, overrides: { secondary: "#000000" } }),
    [["overrides.secondary", "unknown_override_key"]],
  );
  assert.deepEqual(
    resolutionErrorPairs({
      tokens: { ...VALID_THEME_TOKENS },
      overrides: { scrim: "rgba(0, 0, 0, 0.5)" },
    }),
    [["overrides.scrim", "invalid_color"]],
  );
  for (const overrides of [null, [], "scrim", 42]) {
    assert.deepEqual(
      resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS }, overrides }),
      [["overrides", "invalid_input"]],
      String(overrides),
    );
  }
});

test("resolveThemeTokens rejects malformed required tokens, prototype keys, and unsupported schema versions", () => {
  const missing = { ...VALID_THEME_TOKENS } as Record<string, string>;
  delete missing.text;
  assert.deepEqual(resolutionErrorPairs({ tokens: missing }), [["tokens.text", "missing_token"]]);

  assert.deepEqual(
    resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS, secondary: "#000000" } }),
    [["tokens.secondary", "unknown_token"]],
  );
  assert.deepEqual(
    resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS, primary: "red" } }),
    [["tokens.primary", "invalid_color"]],
  );
  assert.deepEqual(
    resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS, bg: "#10101480" } }),
    [["tokens.bg", "opaque_token_alpha"]],
  );
  assert.deepEqual(
    resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS, base: "#16161d80" } }),
    [["tokens.base", "opaque_token_alpha"]],
  );

  // 8-digit alpha is allowed on non-opaque required tokens.
  const withAlpha = resolvedTokensFor({
    tokens: { ...VALID_THEME_TOKENS, primary: "#A78BFA80" },
  });
  assert.equal(withAlpha.primary, "#a78bfa80");

  for (const tokens of [null, [], "tokens", 42]) {
    assert.deepEqual(
      resolutionErrorPairs({ tokens }),
      [["tokens", "invalid_input"]],
      String(tokens),
    );
  }

  for (const input of [null, undefined, "tokens", 42, true, [], [{ tokens: VALID_THEME_TOKENS }]]) {
    assert.deepEqual(resolutionErrorPairs(input), [["form", "invalid_input"]], String(input));
  }

  // Prototype pollution keys are rejected at every level.
  assert.deepEqual(
    resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS }, ["__proto__"]: { polluted: true } }),
    [["__proto__", "prototype_key"]],
  );
  assert.deepEqual(
    resolutionErrorPairs({ tokens: { ...VALID_THEME_TOKENS, constructor: "#000000" } }),
    [["tokens.constructor", "prototype_key"]],
  );
  assert.deepEqual(
    resolutionErrorPairs({
      tokens: { ...VALID_THEME_TOKENS },
      overrides: { prototype: "#000000" },
    }),
    [["overrides.prototype", "prototype_key"]],
  );
  assert.equal(Object.hasOwn(Object.prototype, "polluted"), false);

  // Legacy and unsupported schema versions are rejected when present.
  for (const [schemaVersion, expectedCode] of [
    [1, "legacy_schema_version"],
    [3, "unsupported_schema_version"],
    ["2", "unsupported_schema_version"],
    [null, "unsupported_schema_version"],
  ] as const) {
    assert.deepEqual(
      resolutionErrorPairs({ schemaVersion, tokens: { ...VALID_THEME_TOKENS } }),
      [["schemaVersion", expectedCode]],
      String(schemaVersion),
    );
  }

  // Direct calls normalize tokens and overrides like the schema validator.
  const normalized = resolvedTokensFor({
    tokens: {
      ...VALID_THEME_TOKENS,
      bg: "101014",
      base: "#16161D",
      surface: "1E1E28",
    },
    overrides: { "input-border": "#4A4A6399" },
  });
  assert.equal(normalized.bg, "#101014");
  assert.equal(normalized.base, "#16161d");
  assert.equal(normalized.surface, "#1e1e28");
  assert.equal(normalized["input-border"], "#4a4a6399");

  // An explicit undefined schemaVersion behaves like an omitted one.
  const omitted = resolvedTokensFor({
    schemaVersion: undefined,
    tokens: { ...VALID_THEME_TOKENS },
  });
  assert.deepEqual(omitted, GOLDEN_RESOLVED_THEME);
});

test("resolveDerivedTokenOrder validates dependency graphs deterministically", () => {
  assert.deepEqual(resolveDerivedTokenOrder(), [...DERIVED_TOKEN_KEYS]);
  assert.equal(Object.isFrozen(DERIVED_TOKEN_DEPENDENCIES), true);
  assert.deepEqual(Object.keys(DERIVED_TOKEN_DEPENDENCIES), [...DERIVED_TOKEN_KEYS]);
  for (const token of DERIVED_TOKEN_KEYS) {
    assert.equal(Object.isFrozen(DERIVED_TOKEN_DEPENDENCIES[token]), true, token);
  }
  assert.deepEqual(DERIVED_TOKEN_DEPENDENCIES["scrim-end"], ["scrim"]);
  assert.deepEqual(DERIVED_TOKEN_DEPENDENCIES["on-danger"], ["danger", "base", "text", "bg"]);
  assert.deepEqual(DERIVED_TOKEN_DEPENDENCIES["input-border"], ["border-strong", "text-muted"]);
  assert.deepEqual(DERIVED_TOKEN_DEPENDENCIES["stage-bg"], ["base", "surface-2", "surface"]);

  // Deterministic DFS post-order over graph keys; required tokens are leaves.
  assert.deepEqual(resolveDerivedTokenOrder({ b: ["a"], a: [] }), ["a", "b"]);
  assert.deepEqual(resolveDerivedTokenOrder({ a: ["base"] }), ["a"]);

  assert.throws(
    () => resolveDerivedTokenOrder({ a: ["b"], b: ["a"] }),
    /토큰 의존 그래프에 순환 참조가 있습니다: a -> b -> a/,
  );
  assert.throws(
    () => resolveDerivedTokenOrder({ a: ["a"] }),
    /토큰 의존 그래프에 순환 참조가 있습니다: a -> a/,
  );
  assert.throws(
    () => resolveDerivedTokenOrder({ a: ["missing"] }),
    /의존 그래프에 없는 토큰을 참조했습니다: missing/,
  );
  assert.throws(
    () => resolveDerivedTokenOrder({ a: ["b"], b: ["ghost"] }),
    /의존 그래프에 없는 토큰을 참조했습니다: ghost/,
  );
});

test("resolvedThemeCssVariables maps all 41 tokens to CSS custom properties", () => {
  const theme = resolvedTokensFor({
    schemaVersion: 2,
    tokens: { ...VALID_THEME_TOKENS },
  });
  const vars = resolvedThemeCssVariables(theme);
  assert.equal(Object.isFrozen(vars), true);
  assert.equal(Object.keys(vars).length, 41);
  assert.deepEqual(
    Object.keys(vars),
    SEMANTIC_TOKEN_KEYS.map((token) => TOKEN_CSS_VAR_NAMES[token]),
  );
  for (const token of SEMANTIC_TOKEN_KEYS) {
    assert.equal(vars[TOKEN_CSS_VAR_NAMES[token]], theme[token], token);
    assert.equal(TOKEN_CSS_VAR_NAMES[token], tokenCssVarName(token));
  }
  assert.equal(vars["--color-bg"], "#101014");
  assert.equal(vars["--color-scrim-end"], "rgba(16, 16, 20, 0)");
  assert.equal(vars["--color-stage-bg"], GOLDEN_RESOLVED_THEME["stage-bg"]);

  const missing = { ...theme } as Record<string, string>;
  delete missing["stage-bg"];
  assert.throws(
    () => resolvedThemeCssVariables(missing as unknown as ResolvedTheme),
    /해석된 테마에 토큰이 없습니다: stage-bg/,
  );
  assert.throws(
    () => resolvedThemeCssVariables({ ...theme, "scrim-end": "" }),
    /해석된 테마에 토큰이 없습니다: scrim-end/,
  );
});

// ---------------------------------------------------------------------------
// Legacy Catppuccin adapter and v1 -> v2 migration (#129)
// ---------------------------------------------------------------------------

function legacySkinInput(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: "Legacy/Skin",
    scheme: "Legacy",
    palette: "Skin",
    brightness: "dark",
    colors: { ...LATTE_COLORS },
    ...overrides,
  };
}

function legacyErrorPairs(
  input: unknown,
  options?: LegacySkinAdaptationOptions,
): Array<[string, string]> {
  const result = adaptLegacyColorSkinToV2(input, options);
  if (result.ok) assert.fail("expected legacy adaptation errors");
  return result.errors.map((error) => [error.field, error.code]);
}

function parseCssColorChannels(value: string): [number, number, number, number] {
  const trimmed = value.trim();
  const hex = /^#([0-9a-f]{6})([0-9a-f]{2})?$/i.exec(trimmed);
  if (hex) {
    const rgb = hex[1];
    const alphaHex = hex[2];
    return [
      Number.parseInt(rgb.slice(0, 2), 16),
      Number.parseInt(rgb.slice(2, 4), 16),
      Number.parseInt(rgb.slice(4, 6), 16),
      alphaHex === undefined ? 255 : Number.parseInt(alphaHex, 16),
    ];
  }
  const rgba = /^rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*([0-9]*\.?[0-9]+)\s*\)$/i.exec(
    trimmed,
  );
  if (rgba) {
    return [
      Number(rgba[1]),
      Number(rgba[2]),
      Number(rgba[3]),
      Math.round(Number(rgba[4]) * 255),
    ];
  }
  assert.fail(`unsupported color value: ${value}`);
}

interface FakeStorageFaults {
  readonly failGetKeys?: readonly string[];
  readonly failSetKeys?: readonly string[];
  readonly ignoreSetKeys?: readonly string[];
  readonly failGetAfterWriteKey?: string;
}

function fakeStorage(initial: Record<string, string>, faults: FakeStorageFaults = {}) {
  const entries = new Map<string, string>(Object.entries(initial));
  const writes: Array<{ key: string; value: string }> = [];
  const attempts: Array<{ key: string; value: string }> = [];
  let writeCount = 0;
  const storage: AppearanceMigrationStorage = {
    getItem(key: string): string | null {
      if (faults.failGetKeys?.includes(key)) throw new Error(`getItem failed: ${key}`);
      if (faults.failGetAfterWriteKey === key && writeCount > 0) {
        throw new Error(`getItem failed after write: ${key}`);
      }
      const value = entries.get(key);
      return value === undefined ? null : value;
    },
    setItem(key: string, value: string): void {
      attempts.push({ key, value });
      if (faults.failSetKeys?.includes(key)) throw new Error(`setItem failed: ${key}`);
      writes.push({ key, value });
      writeCount += 1;
      if (faults.ignoreSetKeys?.includes(key)) return;
      entries.set(key, value);
    },
  };
  return { storage, entries, writes, attempts };
}

const V1_MIGRATION_DEFAULT_STATE = {
  layout: DEFAULT_LAYOUT_ID,
  skinId: DEFAULT_SKIN_ID,
  customSkins: [],
};

test("isLegacyColorSkin detects plain v1 26-color palette skins", () => {
  assert.equal(isLegacyColorSkin(legacySkinInput()), true);
  assert.equal(isLegacyColorSkin(legacySkinInput({ schemaVersion: 1 })), true);
  // A validated v1 ColorSkin carries no schemaVersion and a 26-color palette.
  assert.equal(isLegacyColorSkin(BUILTIN_SKINS[0]), true);

  // v2 themes, unsupported versions, and objects without a plain colors map are not legacy skins.
  assert.equal(isLegacyColorSkin(parsedTheme(validThemeInput())), false);
  assert.equal(isLegacyColorSkin(legacySkinInput({ schemaVersion: 2 })), false);
  assert.equal(isLegacyColorSkin(legacySkinInput({ schemaVersion: 3 })), false);
  assert.equal(isLegacyColorSkin(legacySkinInput({ colors: "nope" })), false);
  assert.equal(isLegacyColorSkin(legacySkinInput({ colors: [] })), false);
  assert.equal(isLegacyColorSkin(legacySkinInput({ colors: undefined })), false);
  assert.equal(isLegacyColorSkin({ scheme: "Legacy", palette: "Skin" }), false);
  for (const input of [null, undefined, "skin", 42, true, []]) {
    assert.equal(isLegacyColorSkin(input), false, String(input));
  }
});

test("adaptLegacyColorSkinToV2 maps the 15 required tokens and preserves skin identity", () => {
  const colors = {
    ...LATTE_COLORS,
    overlay0: "#112233",
    surface1: "#223344",
    surface2: "#334455",
  };
  const result = adaptLegacyColorSkinToV2(legacySkinInput({ colors }));
  assert.equal(result.ok, true);
  if (!result.ok) return;
  const theme = result.theme;

  assert.equal(theme.schemaVersion, THEME_SCHEMA_VERSION);
  assert.equal(theme.id, "Legacy/Skin");
  assert.equal(theme.scheme, "Legacy");
  assert.equal(theme.palette, "Skin");
  assert.equal(theme.brightness, "dark");
  assert.deepEqual(Object.keys(theme.tokens), [...REQUIRED_TOKEN_KEYS]);
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(theme.tokens[key], colors[LEGACY_PALETTE_TOKEN_MAP[key]], key);
  }
  assert.deepEqual(LEGACY_PALETTE_TOKEN_MAP, {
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
  assert.equal(Object.isFrozen(LEGACY_PALETTE_TOKEN_MAP), true);
  assert.equal(theme.tokens.bg, colors.crust);
  assert.equal(theme.tokens.surface, colors.mantle);
  assert.equal(theme.tokens["surface-2"], colors.surface0);
  assert.equal(theme.tokens["text-muted"], colors.subtext1);
  assert.equal(theme.tokens["on-primary"], colors.base);
  assert.equal(theme.tokens.primary, colors.mauve);
  assert.equal(theme.tokens.focus, colors.blue);
  assert.equal(theme.tokens.danger, colors.red);
  assert.equal(theme.tokens.warning, colors.yellow);
  assert.equal(theme.tokens.success, colors.green);
  assert.equal(theme.tokens.info, colors.blue);
  assert.equal(theme.tokens.border, "#223344");
  assert.equal(theme.tokens["border-strong"], "#334455");

  // Legacy rgba(overlay0, 0.6) is kept as an explicit 8-digit hex override.
  assert.equal(LEGACY_INPUT_BORDER_ALPHA_HEX, "99");
  assert.deepEqual(theme.overrides, { "input-border": "#11223399" });
  assert.equal(theme.overrides?.["input-border"], `${colors.overlay0}99`);

  // Custom skins carry no attribution metadata.
  assert.equal(theme.source, undefined);
  assert.equal(Object.hasOwn(theme, "source"), false);

  // Light brightness and an omitted id are preserved/handled by the v2 validator.
  const light = adaptLegacyColorSkinToV2(legacySkinInput({ brightness: "light" }));
  assert.equal(light.ok, true);
  if (light.ok) assert.equal(light.theme.brightness, "light");
  const withoutId = adaptLegacyColorSkinToV2({
    scheme: "Legacy",
    palette: "Skin",
    brightness: "dark",
    colors: { ...LATTE_COLORS },
  });
  assert.equal(withoutId.ok, true);
  if (withoutId.ok) assert.equal(withoutId.theme.id, "Legacy/Skin");

  // Catppuccin skins get the static source metadata; the metadata object is frozen.
  assert.deepEqual(CATPPUCCIN_SOURCE_METADATA, {
    scheme: "Catppuccin",
    license: "MIT",
    attribution: "Copyright (c) 2021 Catppuccin",
  });
  assert.equal(Object.isFrozen(CATPPUCCIN_SOURCE_METADATA), true);
  const catppuccin = adaptLegacyColorSkinToV2(
    legacySkinInput({ id: "Catppuccin/Latte", scheme: "Catppuccin", palette: "Latte" }),
    { allowReservedScheme: true },
  );
  assert.equal(catppuccin.ok, true);
  if (catppuccin.ok) {
    assert.deepEqual(catppuccin.theme.source, CATPPUCCIN_SOURCE_METADATA);
    assert.equal(catppuccin.theme.id, "Catppuccin/Latte");
  }
});

test("adaptLegacyColorSkinToV2 preserves all 32 v1 tokens for built-in skins and a custom v1 skin", () => {
  const customColors = {
    ...getSkinById("Catppuccin/Mocha").colors,
    overlay0: "#4b5563",
    surface1: "#374151",
    surface2: "#1f2937",
  };
  const customSkin = validateCustomSkin(
    { scheme: "Sample", palette: "Dusk", brightness: "dark", colors: customColors },
    BUILTIN_SKINS,
  );
  assert.equal(customSkin.ok, true);
  if (!customSkin.ok) return;

  const cases: Array<{
    label: string;
    colors: PaletteColors;
    input: unknown;
    options?: LegacySkinAdaptationOptions;
  }> = [
    ...BUILTIN_SKINS.map((skin) => ({
      label: skin.id,
      colors: skin.colors,
      input: skin,
      options: { allowReservedScheme: true },
    })),
    {
      label: customSkin.skin.id,
      colors: customSkin.skin.colors,
      input: customSkin.skin,
    },
  ];

  for (const item of cases) {
    const adaptation = adaptLegacyColorSkinToV2(item.input, item.options);
    assert.equal(adaptation.ok, true, item.label);
    if (!adaptation.ok) continue;

    if (item.label.startsWith("Catppuccin/")) {
      assert.deepEqual(adaptation.theme.source, CATPPUCCIN_SOURCE_METADATA, item.label);
    } else {
      assert.equal(adaptation.theme.source, undefined, item.label);
    }

    const legacyTokens = deriveColorTokens(item.colors);
    assert.equal(Object.keys(legacyTokens).length, 32, item.label);
    const resolved = resolvedTokensFor(adaptation.theme);
    let exactMatches = 0;
    let semanticMatches = 0;
    for (const [cssVar, legacyValue] of Object.entries(legacyTokens)) {
      const token = cssVar.slice(TOKEN_CSS_VAR_PREFIX.length) as SemanticTokenKey;
      const migratedValue = resolved[token];
      assert.notEqual(migratedValue, undefined, `${item.label}: ${token}`);
      if (token === "input-border") {
        // v1 rgba(overlay0, 0.6) and the v2 #rrggbb99 override are equal colors.
        assert.notEqual(migratedValue, legacyValue, `${item.label}: input-border`);
        assert.deepEqual(
          parseCssColorChannels(migratedValue),
          parseCssColorChannels(legacyValue),
          `${item.label}: input-border`,
        );
        semanticMatches += 1;
      } else {
        assert.equal(migratedValue, legacyValue, `${item.label}: ${token}`);
        exactMatches += 1;
      }
    }
    assert.equal(exactMatches, 31, item.label);
    assert.equal(semanticMatches, 1, item.label);
  }
});

test("adaptLegacyColorSkinToV2 rejects non-legacy, malformed, unsafe, reserved, mismatched, and duplicate skins", () => {
  for (const input of [null, undefined, "skin", 42, true, [], ["Legacy/Skin"]]) {
    assert.deepEqual(legacyErrorPairs(input), [["form", "invalid_input"]], String(input));
  }

  // Already v2, unsupported versions.
  assert.deepEqual(legacyErrorPairs(parsedTheme(validThemeInput())), [
    ["schemaVersion", "invalid_input"],
  ]);
  assert.deepEqual(legacyErrorPairs(legacySkinInput({ schemaVersion: 2 })), [
    ["schemaVersion", "invalid_input"],
  ]);
  assert.deepEqual(legacyErrorPairs(legacySkinInput({ schemaVersion: 3 })), [
    ["schemaVersion", "unsupported_schema_version"],
  ]);
  assert.deepEqual(legacyErrorPairs(legacySkinInput({ schemaVersion: "1" })), [
    ["schemaVersion", "unsupported_schema_version"],
  ]);

  // Malformed 26-color palettes.
  assert.deepEqual(legacyErrorPairs(legacySkinInput({ colors: null })), [
    ["tokens", "invalid_color"],
  ]);
  assert.deepEqual(legacyErrorPairs(legacySkinInput({ colors: { ...LATTE_COLORS, overlay0: "red" } })), [
    ["tokens", "invalid_color"],
  ]);
  const missingColor: Record<string, string> = { ...LATTE_COLORS };
  delete missingColor.crust;
  assert.deepEqual(legacyErrorPairs(legacySkinInput({ colors: missingColor })), [
    ["tokens", "invalid_color"],
  ]);

  // Unsafe text that the v1 rules accepted is rejected by the v2 text rules.
  assert.deepEqual(
    legacyErrorPairs(legacySkinInput({ id: "Bad<Scheme>/Skin", scheme: "Bad<Scheme>", palette: "Skin" })),
    [["scheme", "unsafe_text"]],
  );
  assert.deepEqual(
    legacyErrorPairs(legacySkinInput({ id: "Legacy/Bad;Palette", scheme: "Legacy", palette: "Bad;Palette" })),
    [["palette", "unsafe_text"]],
  );

  // Reserved scheme names, mismatched ids, duplicates, and invalid names/brightness.
  assert.deepEqual(
    legacyErrorPairs(legacySkinInput({ id: "Catppuccin/Latte", scheme: "Catppuccin", palette: "Latte" })),
    [["scheme", "reserved_scheme"]],
  );
  assert.deepEqual(legacyErrorPairs(legacySkinInput({ id: "Other/Skin" })), [["id", "invalid_id"]]);
  assert.deepEqual(legacyErrorPairs(legacySkinInput(), { existingIds: ["Legacy/Skin"] }), [
    ["id", "duplicate_id"],
  ]);
  assert.deepEqual(
    legacyErrorPairs(legacySkinInput({ id: "Bad/Scheme/Skin", scheme: "Bad/Scheme", palette: "Skin" })),
    [["scheme", "invalid_scheme"]],
  );
  assert.deepEqual(legacyErrorPairs(legacySkinInput({ brightness: "dim" })), [
    ["brightness", "invalid_brightness"],
  ]);

  // excludeId allows editing the skin that already owns the id.
  const allowed = adaptLegacyColorSkinToV2(legacySkinInput(), {
    existingIds: ["Legacy/Skin"],
    excludeId: "Legacy/Skin",
  });
  assert.equal(allowed.ok, true);
});

test("migrateAppearanceRecordToV2 converts a valid v1 record and skips v1-invalid custom skins", () => {
  const customColors = { ...getSkinById("Catppuccin/Mocha").colors, overlay0: "#123456" };
  const validCustom = {
    id: "Sample/Dusk",
    scheme: "Sample",
    palette: "Dusk",
    brightness: "dark",
    colors: customColors,
  };
  const alreadyV2 = {
    schemaVersion: 2,
    scheme: "Modern",
    palette: "Dark",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  };
  const reservedV1 = {
    id: "Catppuccin/Custom",
    scheme: "Catppuccin",
    palette: "Custom",
    brightness: "dark",
    colors: { ...LATTE_COLORS },
  };
  const brokenV1 = {
    id: "Broken/One",
    scheme: "Broken",
    palette: "One",
    brightness: "dark",
    colors: { ...LATTE_COLORS, text: "red" },
  };
  const raw = JSON.stringify({
    version: 1,
    layout: "affection",
    skin: "Sample/Dusk",
    customSkins: [validCustom, alreadyV2, reservedV1, brokenV1, validCustom, "nope", null, 42],
  });

  const result = migrateAppearanceRecordToV2(raw);
  assert.equal(result.ok, true);
  if (!result.ok) return;
  assert.equal(result.migrated, true);
  assert.equal(result.backup, raw);
  const migratedRecord = result.record;
  assert.ok(migratedRecord);
  if (migratedRecord === null) return;

  const record = JSON.parse(migratedRecord) as {
    version: number;
    layout: string;
    skin: string;
    customSkins: Array<Record<string, unknown>>;
  };
  assert.equal(record.version, APPEARANCE_STORAGE_VERSION_V2);
  assert.equal(record.layout, "affection");
  assert.equal(record.skin, "Sample/Dusk");
  assert.deepEqual(
    record.customSkins.map((theme) => theme.id),
    ["Sample/Dusk", "Modern/Dark"],
  );

  // Legacy entry: 26-color palette converted to tokens + input-border override.
  const converted = record.customSkins[0];
  assert.equal(converted.schemaVersion, 2);
  assert.equal(converted.scheme, "Sample");
  assert.equal(converted.palette, "Dusk");
  assert.equal(converted.brightness, "dark");
  assert.deepEqual(converted.overrides, { "input-border": "#12345699" });
  assert.equal((converted.tokens as Record<string, string>).surface, customColors.mantle);
  assert.equal((converted.tokens as Record<string, string>).primary, customColors.mauve);
  assert.equal(Object.hasOwn(converted, "colors"), false);
  assert.equal(Object.hasOwn(converted, "source"), false);

  // Already-v2 entry is kept as a canonical v2 theme definition.
  assert.deepEqual(
    record.customSkins[1],
    JSON.parse(serializeThemeDefinition(parsedTheme(alreadyV2))),
  );

  assert.equal(result.state.layout, "affection");
  assert.equal(result.state.skinId, "Sample/Dusk");
  assert.deepEqual(
    result.state.customSkins.map((theme) => theme.id),
    ["Sample/Dusk", "Modern/Dark"],
  );
  assert.equal(serializeAppearanceRecordV2(result.state), migratedRecord);
});

test("migrateAppearanceRecordToV2 is idempotent and deterministic", () => {
  const customColors = { ...getSkinById("Catppuccin/Mocha").colors, overlay0: "#334455" };
  const raw = JSON.stringify({
    version: 1,
    layout: "affection",
    skin: "Sample/Dusk",
    customSkins: [
      {
        id: "Sample/Dusk",
        scheme: "Sample",
        palette: "Dusk",
        brightness: "dark",
        colors: customColors,
      },
    ],
  });

  const first = migrateAppearanceRecordToV2(raw);
  const second = migrateAppearanceRecordToV2(raw);
  assert.equal(first.ok, true);
  assert.deepEqual(first, second);
  if (!first.ok) return;
  assert.equal(first.migrated, true);
  assert.equal(first.backup, raw);
  const firstRecord = first.record;
  assert.ok(firstRecord);
  if (firstRecord === null) return;

  // Re-running on the migrated v2 record is a no-op that returns the same record.
  const third = migrateAppearanceRecordToV2(firstRecord);
  assert.equal(third.ok, true);
  if (!third.ok) return;
  assert.equal(third.migrated, false);
  assert.equal(third.record, firstRecord);
  assert.equal(third.backup, null);
  assert.deepEqual(third.state, first.state);

  // The migrated state serializes back to the exact same v2 record string.
  assert.equal(serializeAppearanceRecordV2(first.state), firstRecord);
  assert.equal(serializeAppearanceRecordV2(third.state), firstRecord);
});

test("migrateAppearanceRecordToV2 resolves the active skin against builtins and migrated custom themes", () => {
  const migrateSkin = (skin: unknown, customSkins: unknown[] = []) =>
    migrateAppearanceRecordToV2(
      JSON.stringify({ version: 1, layout: "affection", skin, customSkins }),
    );

  const builtin = migrateSkin("Catppuccin/Mocha");
  assert.equal(builtin.ok, true);
  if (builtin.ok) assert.equal(builtin.state.skinId, "Catppuccin/Mocha");

  const affection = migrateSkin("Affection/Dark");
  assert.equal(affection.ok, true);
  if (affection.ok) assert.equal(affection.state.skinId, "Affection/Dark");

  const customSkin = {
    id: "Sample/Dusk",
    scheme: "Sample",
    palette: "Dusk",
    brightness: "dark",
    colors: { ...LATTE_COLORS },
  };
  const custom = migrateSkin("Sample/Dusk", [customSkin]);
  assert.equal(custom.ok, true);
  if (custom.ok) assert.equal(custom.state.skinId, "Sample/Dusk");

  // Deleted or invalid active skins fall back to Catppuccin/Latte.
  const deleted = migrateSkin("Deleted/Skin");
  assert.equal(deleted.ok, true);
  if (deleted.ok) assert.equal(deleted.state.skinId, DEFAULT_SKIN_ID);

  const nonString = migrateSkin(42, [customSkin]);
  assert.equal(nonString.ok, true);
  if (nonString.ok) assert.equal(nonString.state.skinId, DEFAULT_SKIN_ID);

  const skippedCustom = migrateSkin("Broken/One", [
    {
      id: "Broken/One",
      scheme: "Broken",
      palette: "One",
      brightness: "dark",
      colors: { ...LATTE_COLORS, text: "red" },
    },
  ]);
  assert.equal(skippedCustom.ok, true);
  if (skippedCustom.ok) {
    assert.deepEqual(skippedCustom.state.customSkins, []);
    assert.equal(skippedCustom.state.skinId, "Catppuccin/Latte");
  }

  const unknownLayout = migrateAppearanceRecordToV2(
    JSON.stringify({ version: 1, layout: "split", skin: "Catppuccin/Mocha", customSkins: [] }),
  );
  assert.equal(unknownLayout.ok, true);
  if (unknownLayout.ok) {
    assert.equal(unknownLayout.state.layout, DEFAULT_LAYOUT_ID);
    assert.equal(unknownLayout.state.skinId, "Catppuccin/Mocha");
  }
});

test("migrateAppearanceRecordToV2 treats empty and corrupt records as a no-op and rejects unsupported versions", () => {
  const noopInputs: Array<string | null | undefined> = [
    null,
    undefined,
    "",
    "   ",
    "not json",
    "{",
    "[]",
    "null",
    '"text"',
    "42",
    "true",
  ];
  for (const raw of noopInputs) {
    assert.deepEqual(
      migrateAppearanceRecordToV2(raw),
      {
        ok: true,
        migrated: false,
        record: null,
        backup: null,
        state: V1_MIGRATION_DEFAULT_STATE,
      },
      String(raw),
    );
  }

  // Each no-op returns fresh state objects.
  const firstNoop = migrateAppearanceRecordToV2("not json");
  const secondNoop = migrateAppearanceRecordToV2("not json");
  assert.equal(firstNoop.ok, true);
  assert.equal(secondNoop.ok, true);
  if (firstNoop.ok && secondNoop.ok) {
    assert.notEqual(firstNoop.state, secondNoop.state);
    assert.notEqual(firstNoop.state.customSkins, secondNoop.state.customSkins);
  }

  // Oversized records are ignored.
  const oversized = `{"version":1,"layout":"affection","skin":"Catppuccin/Latte","customSkins":[],"note":"${"a".repeat(MAX_APPEARANCE_RECORD_LENGTH)}"}`;
  assert.equal(oversized.length > MAX_APPEARANCE_RECORD_LENGTH, true);
  assert.deepEqual(migrateAppearanceRecordToV2(oversized), {
    ok: true,
    migrated: false,
    record: null,
    backup: null,
    state: V1_MIGRATION_DEFAULT_STATE,
  });

  // Root prototype pollution keys reject the whole record as a no-op.
  const polluted = `{"version":1,"layout":"affection","skin":"Catppuccin/Latte","customSkins":[],"__proto__":{"polluted":"record"}}`;
  assert.deepEqual(migrateAppearanceRecordToV2(polluted), {
    ok: true,
    migrated: false,
    record: null,
    backup: null,
    state: V1_MIGRATION_DEFAULT_STATE,
  });
  assert.equal(Object.hasOwn(Object.prototype, "polluted"), false);

  // Already-v2 records are returned unchanged.
  const v2Raw = serializeAppearanceRecordV2({
    layout: "affection",
    skinId: "Catppuccin/Mocha",
    customSkins: [parsedTheme(validThemeInput())],
  });
  const alreadyV2 = migrateAppearanceRecordToV2(v2Raw);
  assert.equal(alreadyV2.ok, true);
  if (!alreadyV2.ok) return;
  assert.equal(alreadyV2.migrated, false);
  assert.equal(alreadyV2.record, v2Raw);
  assert.equal(alreadyV2.backup, null);
  assert.deepEqual(alreadyV2.state, parseAppearanceRecordV2(v2Raw));
  assert.equal(alreadyV2.state.skinId, "Catppuccin/Mocha");

  // Unsupported record versions are rejected instead of converted.
  for (const version of [3, 0, "2", "1", null, true, {}]) {
    const result = migrateAppearanceRecordToV2(
      JSON.stringify({
        version,
        layout: "affection",
        skin: "Catppuccin/Latte",
        customSkins: [],
      }),
    );
    assert.equal(result.ok, false, String(version));
    if (result.ok) continue;
    assert.deepEqual(
      result.errors.map((error) => [error.field, error.code]),
      [["version", "unsupported_schema_version"]],
      String(version),
    );
  }

  // A legacy record without a version field still migrates.
  const omittedVersion = JSON.stringify({
    layout: "affection",
    skin: "Catppuccin/Mocha",
    customSkins: [],
  });
  const omitted = migrateAppearanceRecordToV2(omittedVersion);
  assert.equal(omitted.ok, true);
  if (omitted.ok) {
    assert.equal(omitted.migrated, true);
    assert.equal(omitted.backup, omittedVersion);
    assert.equal(omitted.state.skinId, "Catppuccin/Mocha");
  }
});

test("migrateAppearanceRecordToV2 aborts when a v1-valid skin cannot be converted", () => {
  // v1 name rules accept '<' and ';'; the v2 text rules reject them.
  const unsafeScheme = {
    id: "Bad<Scheme>/Dusk",
    scheme: "Bad<Scheme>",
    palette: "Dusk",
    brightness: "dark",
    colors: { ...LATTE_COLORS },
  };
  assert.equal(validateCustomSkin(unsafeScheme, BUILTIN_SKINS).ok, true);
  const unsafeRaw = JSON.stringify({
    version: 1,
    layout: "affection",
    skin: "Catppuccin/Mocha",
    customSkins: [unsafeScheme],
  });
  const unsafeResult = migrateAppearanceRecordToV2(unsafeRaw);
  assert.equal(unsafeResult.ok, false);
  if (!unsafeResult.ok) {
    assert.deepEqual(
      unsafeResult.errors.map((error) => [error.field, error.code]),
      [["customSkins[0].scheme", "unsafe_text"]],
    );
  }

  const unsafePalette = {
    id: "Ok/Bad;Palette",
    scheme: "Ok",
    palette: "Bad;Palette",
    brightness: "dark",
    colors: { ...LATTE_COLORS },
  };
  assert.equal(validateCustomSkin(unsafePalette, BUILTIN_SKINS).ok, true);
  const paletteResult = migrateAppearanceRecordToV2(
    JSON.stringify({
      version: 1,
      layout: "affection",
      skin: "Catppuccin/Mocha",
      customSkins: [unsafePalette],
    }),
  );
  assert.equal(paletteResult.ok, false);
  if (!paletteResult.ok) {
    assert.deepEqual(
      paletteResult.errors.map((error) => [error.field, error.code]),
      [["customSkins[0].palette", "unsafe_text"]],
    );
  }

  // An entry with an unsupported schemaVersion aborts the whole migration too.
  const future = {
    schemaVersion: 3,
    scheme: "Future",
    palette: "One",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  };
  const futureResult = migrateAppearanceRecordToV2(
    JSON.stringify({
      version: 1,
      layout: "affection",
      skin: "Catppuccin/Latte",
      customSkins: [future],
    }),
  );
  assert.equal(futureResult.ok, false);
  if (!futureResult.ok) {
    assert.deepEqual(
      futureResult.errors.map((error) => [error.field, error.code]),
      [["customSkins[0].schemaVersion", "unsupported_schema_version"]],
    );
  }
});

test("migrateStoredAppearanceToV2 backs up v1 before overwriting and never overwrites an existing backup", () => {
  const v1Raw = JSON.stringify({
    version: 1,
    layout: "affection",
    skin: "Sample/Dusk",
    customSkins: [
      {
        id: "Sample/Dusk",
        scheme: "Sample",
        palette: "Dusk",
        brightness: "dark",
        colors: { ...getSkinById("Catppuccin/Mocha").colors },
      },
    ],
  });

  const fake = fakeStorage({ [APPEARANCE_STORAGE_KEY]: v1Raw });
  const first = migrateStoredAppearanceToV2({ storage: fake.storage });
  assert.equal(first.status, "migrated");
  if (first.status !== "migrated") return;
  assert.equal(first.state.skinId, "Sample/Dusk");
  assert.equal(first.state.customSkins.length, 1);
  assert.equal(first.state.customSkins[0]?.id, "Sample/Dusk");

  // Backup is written before the main key is overwritten, and holds the original v1 JSON.
  assert.equal(APPEARANCE_V1_BACKUP_KEY, "pda:appearance:v1-backup");
  assert.equal(APPEARANCE_STORAGE_KEY, "pda:appearance");
  assert.deepEqual(
    fake.writes.map((write) => write.key),
    [APPEARANCE_V1_BACKUP_KEY, APPEARANCE_STORAGE_KEY],
  );
  assert.equal(fake.entries.get(APPEARANCE_V1_BACKUP_KEY), v1Raw);
  const storedV2 = fake.entries.get(APPEARANCE_STORAGE_KEY);
  assert.ok(storedV2);
  if (storedV2 === undefined) return;
  assert.notEqual(storedV2, v1Raw);
  assert.equal((JSON.parse(storedV2) as { version: number }).version, APPEARANCE_STORAGE_VERSION_V2);
  assert.deepEqual(parseAppearanceRecordV2(storedV2), first.state);

  // A second run is a no-op: same state, no new writes, same backup.
  const second = migrateStoredAppearanceToV2({ storage: fake.storage });
  assert.equal(second.status, "unchanged");
  assert.deepEqual(second.state, first.state);
  assert.equal(fake.writes.length, 2);
  assert.equal(fake.entries.get(APPEARANCE_V1_BACKUP_KEY), v1Raw);
  assert.equal(fake.entries.get(APPEARANCE_STORAGE_KEY), storedV2);

  // An existing backup is never overwritten.
  const existing = fakeStorage({
    [APPEARANCE_STORAGE_KEY]: v1Raw,
    [APPEARANCE_V1_BACKUP_KEY]: "earlier-backup",
  });
  const third = migrateStoredAppearanceToV2({ storage: existing.storage });
  assert.equal(third.status, "migrated");
  assert.equal(existing.entries.get(APPEARANCE_V1_BACKUP_KEY), "earlier-backup");
  assert.deepEqual(
    existing.writes.map((write) => write.key),
    [APPEARANCE_STORAGE_KEY],
  );
});

test("migrateStoredAppearanceToV2 preserves v1 and rolls back on conversion and storage failures", () => {
  const v1Raw = JSON.stringify({
    version: 1,
    layout: "affection",
    skin: "Catppuccin/Mocha",
    customSkins: [],
  });
  const unconvertibleRaw = JSON.stringify({
    version: 1,
    layout: "affection",
    skin: "Catppuccin/Mocha",
    customSkins: [
      {
        id: "Bad<Scheme>/Dusk",
        scheme: "Bad<Scheme>",
        palette: "Dusk",
        brightness: "dark",
        colors: { ...LATTE_COLORS },
      },
    ],
  });

  // Conversion failure: v1 untouched, no backup written, theme error reported.
  {
    const fake = fakeStorage({ [APPEARANCE_STORAGE_KEY]: unconvertibleRaw });
    const result = migrateStoredAppearanceToV2({ storage: fake.storage });
    assert.equal(result.status, "failed");
    assert.deepEqual(result.state, V1_MIGRATION_DEFAULT_STATE);
    if (result.status === "failed") {
      assert.equal(result.error.kind, "theme");
      if (result.error.kind === "theme") {
        assert.deepEqual(
          result.error.errors.map((error) => [error.field, error.code]),
          [["customSkins[0].scheme", "unsafe_text"]],
        );
      }
    }
    assert.equal(fake.entries.get(APPEARANCE_STORAGE_KEY), unconvertibleRaw);
    assert.equal(fake.entries.has(APPEARANCE_V1_BACKUP_KEY), false);
    assert.deepEqual(fake.writes, []);
  }

  // Backup write failure: v1 untouched.
  {
    const fake = fakeStorage(
      { [APPEARANCE_STORAGE_KEY]: v1Raw },
      { failSetKeys: [APPEARANCE_V1_BACKUP_KEY] },
    );
    const result = migrateStoredAppearanceToV2({ storage: fake.storage });
    assert.equal(result.status, "failed");
    assert.deepEqual(result.state, V1_MIGRATION_DEFAULT_STATE);
    if (result.status === "failed") assert.equal(result.error.kind, "storage");
    assert.equal(fake.entries.get(APPEARANCE_STORAGE_KEY), v1Raw);
    assert.equal(fake.entries.has(APPEARANCE_V1_BACKUP_KEY), false);
    assert.deepEqual(fake.writes, []);
  }

  // Backup lookup failure: migration refuses to run without knowing the backup state.
  {
    const fake = fakeStorage(
      { [APPEARANCE_STORAGE_KEY]: v1Raw },
      { failGetKeys: [APPEARANCE_V1_BACKUP_KEY] },
    );
    const result = migrateStoredAppearanceToV2({ storage: fake.storage });
    assert.equal(result.status, "failed");
    assert.deepEqual(result.state, V1_MIGRATION_DEFAULT_STATE);
    if (result.status === "failed") assert.equal(result.error.kind, "storage");
    assert.equal(fake.entries.get(APPEARANCE_STORAGE_KEY), v1Raw);
    assert.deepEqual(fake.writes, []);
  }

  // Initial read failure: no writes happen and v1 stays in storage.
  {
    const fake = fakeStorage(
      { [APPEARANCE_STORAGE_KEY]: v1Raw },
      { failGetKeys: [APPEARANCE_STORAGE_KEY] },
    );
    const result = migrateStoredAppearanceToV2({ storage: fake.storage });
    assert.equal(result.status, "failed");
    assert.deepEqual(result.state, V1_MIGRATION_DEFAULT_STATE);
    if (result.status === "failed") assert.equal(result.error.kind, "storage");
    assert.equal(fake.entries.get(APPEARANCE_STORAGE_KEY), v1Raw);
    assert.deepEqual(fake.writes, []);
  }

  // Main write failure: rollback is attempted and the backup stays available.
  {
    const fake = fakeStorage(
      { [APPEARANCE_STORAGE_KEY]: v1Raw },
      { failSetKeys: [APPEARANCE_STORAGE_KEY] },
    );
    const result = migrateStoredAppearanceToV2({ storage: fake.storage });
    assert.equal(result.status, "failed");
    assert.deepEqual(result.state, V1_MIGRATION_DEFAULT_STATE);
    if (result.status === "failed") assert.equal(result.error.kind, "storage");
    assert.equal(fake.entries.get(APPEARANCE_STORAGE_KEY), v1Raw);
    assert.equal(fake.entries.get(APPEARANCE_V1_BACKUP_KEY), v1Raw);
    assert.deepEqual(
      fake.writes.map((write) => write.key),
      [APPEARANCE_V1_BACKUP_KEY],
    );
    assert.deepEqual(
      fake.attempts.map((attempt) => attempt.key),
      [APPEARANCE_V1_BACKUP_KEY, APPEARANCE_STORAGE_KEY, APPEARANCE_STORAGE_KEY],
    );
    assert.equal(fake.attempts[2]?.value, v1Raw);
  }

  // Read-back failure after the main write: rollback restores the original v1 record.
  {
    const fake = fakeStorage(
      { [APPEARANCE_STORAGE_KEY]: v1Raw },
      { failGetAfterWriteKey: APPEARANCE_STORAGE_KEY },
    );
    const result = migrateStoredAppearanceToV2({ storage: fake.storage });
    assert.equal(result.status, "failed");
    assert.deepEqual(result.state, V1_MIGRATION_DEFAULT_STATE);
    if (result.status === "failed") assert.equal(result.error.kind, "storage");
    assert.equal(fake.entries.get(APPEARANCE_STORAGE_KEY), v1Raw);
    assert.deepEqual(
      fake.attempts.map((attempt) => attempt.key),
      [APPEARANCE_V1_BACKUP_KEY, APPEARANCE_STORAGE_KEY, APPEARANCE_STORAGE_KEY],
    );
    assert.equal(fake.attempts[2]?.value, v1Raw);
  }

  // Silent write loss (read-back mismatch): rollback is attempted and v1 remains stored.
  {
    const fake = fakeStorage(
      { [APPEARANCE_STORAGE_KEY]: v1Raw },
      { ignoreSetKeys: [APPEARANCE_STORAGE_KEY] },
    );
    const result = migrateStoredAppearanceToV2({ storage: fake.storage });
    assert.equal(result.status, "failed");
    assert.deepEqual(result.state, V1_MIGRATION_DEFAULT_STATE);
    if (result.status === "failed") assert.equal(result.error.kind, "storage");
    assert.equal(fake.entries.get(APPEARANCE_STORAGE_KEY), v1Raw);
    assert.deepEqual(
      fake.attempts.map((attempt) => attempt.key),
      [APPEARANCE_V1_BACKUP_KEY, APPEARANCE_STORAGE_KEY, APPEARANCE_STORAGE_KEY],
    );
    assert.equal(fake.attempts[2]?.value, v1Raw);
  }
});

test("migrateStoredAppearanceToV2 handles empty, corrupt, oversized, already-v2, and missing storage", () => {
  // No window storage in the unit-test runtime and no explicit storage option.
  assert.deepEqual(migrateStoredAppearanceToV2(), {
    status: "unchanged",
    state: V1_MIGRATION_DEFAULT_STATE,
  });
  assert.deepEqual(migrateStoredAppearanceToV2({}), {
    status: "unchanged",
    state: V1_MIGRATION_DEFAULT_STATE,
  });

  // Missing, empty, corrupt, and oversized records leave storage untouched.
  const untouched: Array<string | undefined> = [
    undefined,
    "",
    "not json",
    "[]",
    `{"version":1,"note":"${"a".repeat(MAX_APPEARANCE_RECORD_LENGTH)}"}`,
  ];
  for (const raw of untouched) {
    const fake = fakeStorage(raw === undefined ? {} : { [APPEARANCE_STORAGE_KEY]: raw });
    const result = migrateStoredAppearanceToV2({ storage: fake.storage });
    assert.equal(result.status, "unchanged", String(raw));
    assert.deepEqual(result.state, V1_MIGRATION_DEFAULT_STATE);
    assert.deepEqual(fake.writes, []);
    assert.equal(fake.entries.has(APPEARANCE_V1_BACKUP_KEY), false);
  }

  // Already-v2 records are returned as parsed state without any writes or backup.
  const v2Raw = serializeAppearanceRecordV2({
    layout: "affection",
    skinId: "Catppuccin/Mocha",
    customSkins: [parsedTheme(validThemeInput())],
  });
  const already = fakeStorage({ [APPEARANCE_STORAGE_KEY]: v2Raw });
  const result = migrateStoredAppearanceToV2({ storage: already.storage });
  assert.equal(result.status, "unchanged");
  assert.deepEqual(result.state, parseAppearanceRecordV2(v2Raw));
  assert.equal(result.state.skinId, "Catppuccin/Mocha");
  assert.equal(result.state.customSkins.length, 1);
  assert.deepEqual(already.writes, []);
  assert.equal(already.entries.has(APPEARANCE_V1_BACKUP_KEY), false);
  assert.equal(already.entries.get(APPEARANCE_STORAGE_KEY), v2Raw);
});

// ---------------------------------------------------------------------------
// Theme schema v2: resolved theme facade for UI consumers (#130)
// ---------------------------------------------------------------------------

test("resolveSkinTheme resolves all 41 semantic tokens for every built-in v1 skin", () => {
  for (const skin of BUILTIN_SKINS) {
    const theme = resolveSkinTheme(skin);
    assert.deepEqual(Object.keys(theme), [...SEMANTIC_TOKEN_KEYS], skin.id);
    assert.equal(Object.keys(theme).length, 41, skin.id);
    for (const key of SEMANTIC_TOKEN_KEYS) {
      assert.equal(typeof theme[key], "string", `${skin.id}:${key}`);
      assert.ok(theme[key].trim().length > 0, `${skin.id}:${key}`);
    }

    // Built-in skins are v1 palettes and resolve through the legacy adapter.
    assert.equal(isLegacyColorSkin(skin), true, skin.id);
    const adapted = adaptLegacyColorSkinToV2(skin, { allowReservedScheme: true });
    assert.equal(adapted.ok, true, skin.id);
    if (!adapted.ok) continue;
    const direct = resolveThemeTokens(adapted.theme);
    assert.equal(direct.ok, true, skin.id);
    if (direct.ok) assert.deepEqual(theme, direct.theme, skin.id);
  }

  const defaultTheme = resolveSkinTheme(DEFAULT_SKIN);
  assert.equal(defaultTheme.bg, "#dce0e8");
  assert.equal(defaultTheme.base, "#eff1f5");
  assert.equal(defaultTheme.text, "#4c4f69");
  assert.equal(defaultTheme.primary, "#8839ef");
  assert.deepEqual(
    Object.keys(resolvedThemeCssVariables(defaultTheme)),
    Object.values(TOKEN_CSS_VAR_NAMES),
  );
});

test("resolveSkinTheme resolves v2 Theme Definitions directly without the legacy adapter", () => {
  const theme = parsedTheme(
    validThemeInput({
      overrides: { "input-border": "#4a4a6399", "text-subtle": "#aabbcc" },
    }),
  );

  // The legacy adapter rejects v2 definitions, yet resolveSkinTheme resolves them.
  assert.equal(isLegacyColorSkin(theme), false);
  assert.equal(adaptLegacyColorSkinToV2(theme).ok, false);

  const resolved = resolveSkinTheme(theme);
  assert.deepEqual(Object.keys(resolved), [...SEMANTIC_TOKEN_KEYS]);
  assert.equal(Object.keys(resolved).length, 41);
  assert.equal(resolved.bg, "#101014");
  assert.equal(resolved.base, "#16161d");
  assert.equal(resolved.text, "#e6e6f0");
  assert.equal(resolved.primary, "#a78bfa");
  assert.equal(resolved["on-primary"], "#16161d");
  assert.equal(resolved["input-border"], "#4a4a6399");
  assert.equal(resolved["text-subtle"], "#aabbcc");
  assert.equal(resolved["primary-soft"], mixColors("#a78bfa", "#16161d", 0.18));
  assert.equal(resolved["stage-bg"], resolvedThemeCssVariables(resolveSkinTheme(theme))["--color-stage-bg"]);

  const expected = resolveThemeTokens(theme);
  assert.equal(expected.ok, true);
  if (expected.ok) assert.deepEqual(resolved, expected.theme);

  // A v2 definition is not silently replaced by the default Latte theme.
  assert.notDeepEqual(resolved, resolveSkinTheme(DEFAULT_SKIN));
});

test("resolveSkinTheme falls back to DEFAULT_SKIN for malformed input", () => {
  const fallback = resolveSkinTheme(DEFAULT_SKIN);
  const mocha = getSkinById("Catppuccin/Mocha");
  const malformed: unknown[] = [
    null,
    undefined,
    "Catppuccin/Mocha",
    42,
    [],
    {},
    { id: "Broken/Skin", scheme: "Broken", palette: "Skin", brightness: "dark", colors: "nope", builtin: false },
    { ...mocha, colors: { ...mocha.colors, base: "not-a-color" } },
    { schemaVersion: 2, tokens: { bg: "#000000" } },
    { schemaVersion: 2, tokens: { ...VALID_THEME_TOKENS, base: "#16161d80" } },
    { schemaVersion: 2, tokens: { ...VALID_THEME_TOKENS, text: "red" } },
    { schemaVersion: 3, tokens: { ...VALID_THEME_TOKENS } },
  ];
  for (const skin of malformed) {
    const resolved = resolveSkinTheme(skin as ThemeSkin);
    assert.deepEqual(resolved, fallback, String(JSON.stringify(skin)));
    assert.equal(Object.keys(resolved).length, 41);
  }
});

test("skinSwatchColors reads base, text, and primary from resolved v1 and v2 skins", () => {
  assert.deepEqual(skinSwatchColors(getSkinById("Catppuccin/Latte")), {
    base: "#eff1f5",
    text: "#4c4f69",
    primary: "#8839ef",
  });
  assert.deepEqual(skinSwatchColors(getSkinById("Catppuccin/Mocha")), {
    base: "#1e1e2e",
    text: "#cdd6f4",
    primary: "#cba6f7",
  });

  const v2 = parsedTheme(validThemeInput());
  assert.deepEqual(skinSwatchColors(v2), {
    base: "#16161d",
    text: "#e6e6f0",
    primary: "#a78bfa",
  });
  const overridden = parsedTheme(validThemeInput({ overrides: { "text-subtle": "#000000" } }));
  assert.deepEqual(skinSwatchColors(overridden), skinSwatchColors(v2));

  assert.deepEqual(
    skinSwatchColors({} as ThemeSkin),
    skinSwatchColors(getSkinById("Catppuccin/Latte")),
  );
});

test("themeColorFor returns the resolved bg token for built-in and v2 skins", () => {
  assert.equal(themeColorFor(resolveSkinTheme(getSkinById("Catppuccin/Latte"))), "#dce0e8");
  assert.equal(themeColorFor(resolveSkinTheme(getSkinById("Catppuccin/Mocha"))), "#11111b");
  assert.equal(themeColorFor(resolveSkinTheme(getSkinById("Affection/Dark"))), "#0d1017");
  assert.equal(themeColorFor(resolveSkinTheme(DEFAULT_SKIN)), "#dce0e8");
  assert.equal(themeColorFor(resolveSkinTheme(parsedTheme(validThemeInput()))), "#101014");
});

test("style.css :root declares exactly the 41 default Latte semantic tokens", () => {
  const css = fs.readFileSync(path.resolve(import.meta.dirname, "../src/style.css"), "utf8");
  const rootMatch = /:root\s*\{([\s\S]*?)\}/.exec(css);
  assert.ok(rootMatch, "style.css must contain a :root block");
  const rootBody = rootMatch[1];

  const declarations = new Map<string, string>();
  for (const match of rootBody.matchAll(/(--color-[a-z0-9-]+)\s*:\s*([^;]+);/g)) {
    assert.equal(declarations.has(match[1]), false, `duplicate declaration: ${match[1]}`);
    declarations.set(match[1], match[2].trim());
  }

  const expected = resolvedThemeCssVariables(resolveSkinTheme(DEFAULT_SKIN));
  assert.equal(declarations.size, 41);
  assert.deepEqual(
    [...declarations.keys()].sort(),
    Object.values(TOKEN_CSS_VAR_NAMES).sort(),
  );
  for (const [name, value] of Object.entries(expected)) {
    assert.equal(declarations.get(name), value, name);
  }

  for (const legacy of ["--green", "--muted", "--line", "--stage-bg", "--panel"]) {
    assert.equal(css.includes(legacy), false, `legacy alias must be removed: ${legacy}`);
  }
});

test("index.html theme-color meta matches the default Latte resolved bg", () => {
  const html = fs.readFileSync(path.resolve(import.meta.dirname, "../index.html"), "utf8");
  const match = /<meta\s+name="theme-color"\s+content="([^"]+)"/.exec(html);
  assert.ok(match, "index.html must declare a theme-color meta tag");
  const expected = themeColorFor(resolveSkinTheme(DEFAULT_SKIN));
  assert.equal(expected, "#dce0e8");
  assert.equal(match[1], expected);
});

test("AppearanceSettings SkinOptionContent uses skinSwatchColors and not raw skin.colors", () => {
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/AppearanceSettings.tsx"),
    "utf8",
  );
  const start = source.indexOf("function SkinOptionContent");
  assert.ok(start >= 0, "SkinOptionContent must exist");
  const end = source.indexOf("\n}", start);
  assert.ok(end > start, "SkinOptionContent must have a closing brace");
  const body = source.slice(start, end);
  assert.match(body, /skinSwatchColors\(skin\)/);
  assert.equal(body.includes("skin.colors"), false);
  assert.match(body, /swatch\.base/);
  assert.match(body, /swatch\.text/);
  assert.match(body, /swatch\.primary/);
});

// ---------------------------------------------------------------------------
// Theme schema v2: user-defined skin editor interface (#131)
// ---------------------------------------------------------------------------

const NORMALIZED_THEME_TOKENS = { ...VALID_THEME_TOKENS, base: "#16161d" } as const;

function themeEditorInput(overrides: Partial<ThemeEditorInput> = {}): ThemeEditorInput {
  return {
    scheme: "Example",
    palette: "Dark",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
    overrides: {},
    ...overrides,
  };
}

// Frozen exception baseline for #137: the exact required contrast check ids
// that each built-in skin still fails. Pre-existing Catppuccin-wide gaps for
// border, border-strong, text-subtle, and *-border tokens are recorded here;
// Rosé Pine, Flexoki, Tokyo Night, and Kanagawa keep the 22-pair §7.1
// text/status/focus matrix as a hard pass; Day of Seoul preserves verbatim
// seoul-colors.json hex values with its exact gaps frozen below.
// Any new or fixed gap must update this baseline.
const BUILTIN_REQUIRED_CONTRAST_GAPS: Readonly<Record<string, readonly string[]>> = Object.freeze({
  "Day of Seoul/Dawn": Object.freeze([
    "danger/danger-bg",
    "warning/warning-bg",
    "success/success-bg",
    "info/info-bg",
    "border/base",
    "border/surface",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Day of Seoul/Daylight": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "warning/warning-bg",
    "info/info-bg",
    "border/base",
    "border/surface",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Day of Seoul/Sunset": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "warning/warning-bg",
    "success/success-bg",
    "info/info-bg",
    "border/base",
    "border/surface",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Day of Seoul/Midnight": Object.freeze([
    "text-subtle/surface",
    "danger/danger-bg",
    "success/success-bg",
    "info/info-bg",
    "border/base",
    "border/surface",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Catppuccin/Latte": Object.freeze([
    "text-muted/surface-2",
    "text-subtle/base",
    "text-subtle/surface",
    "danger/danger-bg",
    "warning/warning-bg",
    "success/success-bg",
    "info/info-bg",
    "on-warning/warning",
    "on-success/success",
    "on-info/info",
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Catppuccin/Frappé": Object.freeze([
    "text-subtle/base",
    "danger/danger-bg",
    "info/info-bg",
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Catppuccin/Macchiato": Object.freeze([
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/warning-bg",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Catppuccin/Mocha": Object.freeze([
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/warning-bg",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Rosé Pine/Dawn": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Rosé Pine/Main": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/info-bg",
  ]),
  "Rosé Pine/Moon": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Flexoki/Light": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Flexoki/Dark": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Tokyo Night/Day": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "border/base",
    "border/surface",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Tokyo Night/Night": Object.freeze([
    "border/base",
    "border/surface",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Tokyo Night/Storm": Object.freeze([
    "text-subtle/base",
    "border/base",
    "border/surface",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Tokyo Night/Moon": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "border/base",
    "border/surface",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/warning-bg",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Kanagawa/Lotus": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Kanagawa/Wave": Object.freeze([
    "border/base",
    "border/surface",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Kanagawa/Dragon": Object.freeze([
    "text-subtle/base",
    "border/base",
    "border/surface",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
  "Affection/Dark": Object.freeze([
    "text-subtle/base",
    "text-subtle/surface",
    "border/base",
    "border/surface",
    "border-strong/base",
    "input-border/input-bg@base",
    "danger-border/base",
    "danger-border/danger-bg",
    "warning-border/base",
    "warning-border/warning-bg",
    "success-border/base",
    "success-border/success-bg",
    "info-border/base",
    "info-border/info-bg",
  ]),
});

function requiredContrastGapIds(theme: ResolvedTheme): string[] {
  return themeContrastChecks(theme)
    .filter((check) => check.required && !check.passed)
    .map((check) => check.id);
}

function contrastCheckById(checks: readonly ContrastCheckResult[], id: string): ContrastCheckResult {
  const found = checks.find((check) => check.id === id);
  if (!found) assert.fail(`missing contrast check: ${id}`);
  return found;
}

test("themeContrastWarnings only reports the frozen required gaps for built-in skins and flags low-contrast tokens", () => {
  for (const skin of BUILTIN_SKINS) {
    const theme = resolveSkinTheme(skin);
    const failedRequired = themeContrastChecks(theme).filter(
      (check) => check.required && !check.passed,
    );
    assert.deepEqual(
      failedRequired.map((check) => check.id),
      [...BUILTIN_REQUIRED_CONTRAST_GAPS[skin.id]],
      skin.id,
    );
    assert.deepEqual(
      themeContrastWarnings(theme),
      failedRequired.map((check) => check.message),
      skin.id,
    );
  }

  const lowContrast = resolveThemeTokens({
    tokens: { ...VALID_THEME_TOKENS, text: VALID_THEME_TOKENS.base },
  });
  assert.equal(lowContrast.ok, true);
  if (!lowContrast.ok) return;
  const warnings = themeContrastWarnings(lowContrast.theme);
  assert.ok(warnings.length > 0, "text equal to base must warn");
  assert.ok(warnings.some((warning) => warning.includes("대비가 낮습니다")));
});

test("validateThemeEditorInput normalizes valid input and maps field errors", () => {
  const valid = validateThemeEditorInput(themeEditorInput(), []);
  assert.equal(valid.ok, true);
  if (!valid.ok) return;
  assert.equal(valid.theme.id, "Example/Dark");
  assert.equal(valid.theme.scheme, "Example");
  assert.equal(valid.theme.palette, "Dark");
  assert.equal(valid.theme.brightness, "dark");
  assert.deepEqual(valid.theme.tokens, NORMALIZED_THEME_TOKENS);
  assert.equal(valid.theme.overrides, undefined);

  const badToken = validateThemeEditorInput(
    themeEditorInput({ tokens: { ...VALID_THEME_TOKENS, base: "#12345" } }),
    [],
  );
  assert.equal(badToken.ok, false);
  if (badToken.ok) return;
  assert.ok(badToken.errors.tokens?.base, "invalid tokens.base maps to errors.tokens.base");

  const alphaBg = validateThemeEditorInput(
    themeEditorInput({ tokens: { ...VALID_THEME_TOKENS, bg: "#10101480" } }),
    [],
  );
  assert.equal(alphaBg.ok, false);
  if (alphaBg.ok) return;
  assert.ok(alphaBg.errors.tokens?.bg, "alpha in bg maps to errors.tokens.bg");

  const duplicate = validateThemeEditorInput(themeEditorInput(), ["Example/Dark"]);
  assert.equal(duplicate.ok, false);
  if (duplicate.ok) return;
  assert.ok(duplicate.errors.palette, "duplicate id maps to errors.palette");

  const reserved = validateThemeEditorInput(themeEditorInput({ scheme: "Catppuccin" }), []);
  assert.equal(reserved.ok, false);
  if (reserved.ok) return;
  assert.ok(reserved.errors.scheme, "reserved scheme maps to errors.scheme");

  const badOverride = validateThemeEditorInput(
    themeEditorInput({ overrides: { "input-border": "not-a-color" } }),
    [],
  );
  assert.equal(badOverride.ok, false);
  if (badOverride.ok) return;
  assert.ok(
    badOverride.errors.overrides?.["input-border"],
    "invalid override maps to errors.overrides[key]",
  );

  // Whitespace-only overrides are dropped, so the theme omits `overrides`.
  const emptyOverride = validateThemeEditorInput(
    themeEditorInput({ overrides: { "input-border": "   " } }),
    [],
  );
  assert.equal(emptyOverride.ok, true);
  if (!emptyOverride.ok) return;
  assert.equal("overrides" in emptyOverride.theme, false);
});

test("withCustomTheme creates, edits, renames, caps, and withoutCustomTheme falls back to Latte", () => {
  const created = withCustomTheme(DEFAULT_APPEARANCE_V2, themeEditorInput(), undefined);
  assert.equal(created.ok, true);
  if (!created.ok) return;
  assert.equal(created.state.skinId, "Example/Dark");
  assert.deepEqual(
    created.state.customSkins.map((theme) => theme.id),
    ["Example/Dark"],
  );

  // Editing the active theme renames it and follows the new id.
  const renamed = withCustomTheme(
    created.state,
    themeEditorInput({ palette: "Light" }),
    "Example/Dark",
  );
  assert.equal(renamed.ok, true);
  if (!renamed.ok) return;
  assert.equal(renamed.state.skinId, "Example/Light");
  assert.deepEqual(
    renamed.state.customSkins.map((theme) => theme.id),
    ["Example/Light"],
  );

  // Editing an inactive theme keeps the current selection.
  const added = withCustomTheme(renamed.state, themeEditorInput({ palette: "Extra" }), undefined);
  assert.equal(added.ok, true);
  if (!added.ok) return;
  assert.equal(added.state.skinId, "Example/Extra");
  const editedInactive = withCustomTheme(
    added.state,
    themeEditorInput({ palette: "Renamed" }),
    "Example/Light",
  );
  assert.equal(editedInactive.ok, true);
  if (!editedInactive.ok) return;
  assert.equal(editedInactive.state.skinId, "Example/Extra");
  assert.deepEqual(
    editedInactive.state.customSkins.map((theme) => theme.id),
    ["Example/Renamed", "Example/Extra"],
  );

  // Built-in edits and unknown ids are rejected.
  const builtinEdit = withCustomTheme(added.state, themeEditorInput(), "Catppuccin/Latte");
  assert.equal(builtinEdit.ok, false);
  if (!builtinEdit.ok) assert.match(builtinEdit.errors.form ?? "", /내장 컬러 스킴/);
  const unknownEdit = withCustomTheme(added.state, themeEditorInput(), "Missing/Theme");
  assert.equal(unknownEdit.ok, false);
  if (!unknownEdit.ok) assert.match(unknownEdit.errors.form ?? "", /찾을 수 없습니다/);

  // The 64-theme cap blocks new themes.
  const fullThemes = Array.from({ length: MAX_CUSTOM_THEMES }, (_, index) =>
    parsedTheme(validThemeInput({ scheme: "Cap", palette: `P${index}` })),
  );
  const capped = withCustomTheme(
    { ...DEFAULT_APPEARANCE_V2, customSkins: fullThemes },
    themeEditorInput({ scheme: "Cap", palette: "Overflow" }),
    undefined,
  );
  assert.equal(capped.ok, false);
  if (!capped.ok) assert.match(capped.errors.form ?? "", /최대 64개/);

  // Deleting the active theme falls back to Catppuccin/Latte.
  const deletedActive = withoutCustomTheme(added.state, "Example/Extra");
  assert.equal(deletedActive.skinId, DEFAULT_SKIN_ID);
  assert.equal(DEFAULT_SKIN_ID, "Catppuccin/Latte");
  assert.deepEqual(
    deletedActive.customSkins.map((theme) => theme.id),
    ["Example/Light"],
  );

  // Built-in delete is a no-op.
  assert.equal(withoutCustomTheme(added.state, "Catppuccin/Latte"), added.state);
});

test("themeEditorInputFromBuiltin copies Catppuccin/Latte and Theme input round-trips", () => {
  const builtin = themeEditorInputFromBuiltin("Catppuccin/Latte");
  assert.ok(builtin, "Catppuccin/Latte must produce an editor input");
  if (!builtin) return;
  assert.equal(builtin.scheme, "");
  assert.equal(builtin.palette, "");
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(builtin.tokens[key], LATTE_COLORS[LEGACY_PALETTE_TOKEN_MAP[key]], key);
  }
  assert.equal(
    builtin.overrides["input-border"],
    `${LATTE_COLORS.overlay0}${LEGACY_INPUT_BORDER_ALPHA_HEX}`,
  );

  const adapted = adaptLegacyColorSkinToV2(getSkinById("Catppuccin/Latte"), {
    allowReservedScheme: true,
  });
  assert.equal(adapted.ok, true);
  if (!adapted.ok) return;
  const expected = themeEditorInputFromTheme(adapted.theme);
  assert.deepEqual(builtin.tokens, expected.tokens);
  assert.deepEqual(builtin.overrides, expected.overrides);

  assert.equal(themeEditorInputFromBuiltin("Missing/Theme"), null);

  const theme = parsedTheme(validThemeInput({ overrides: { "input-border": "#4a4a6399" } }));
  const roundTrip = validateThemeEditorInput(themeEditorInputFromTheme(theme), []);
  assert.equal(roundTrip.ok, true);
  if (!roundTrip.ok) return;
  assert.deepEqual(roundTrip.theme, theme);
});

test("colorPickerValue strips alpha and nonEmptyOverrides drops blank or non-overridable entries", () => {
  assert.equal(colorPickerValue("#4a4a6399"), "#4a4a63");
  assert.equal(colorPickerValue("#4A4A63FF"), "#4a4a63");
  assert.equal(colorPickerValue("#123456"), "#123456");
  assert.equal(colorPickerValue("  4a4a63  "), "#4a4a63");
  assert.equal(colorPickerValue(undefined), "#000000");
  assert.equal(colorPickerValue(null), "#000000");
  assert.equal(colorPickerValue(""), "#000000");
  assert.equal(colorPickerValue("not-a-color"), "#000000");

  assert.deepEqual(
    nonEmptyOverrides({
      "input-border": "  ",
      shadow: "#000000",
      "text-shadow": "",
    }),
    { shadow: "#000000" },
  );

  // Non-overridable keys are dropped even when present in the map.
  const withNonOverridable: Record<string, string> = {
    "stage-bg": "linear-gradient(red, blue)",
    text: "#ffffff",
    shadow: "#111111",
  };
  assert.deepEqual(nonEmptyOverrides(withNonOverridable), { shadow: "#111111" });
});

test("v2 storage helpers migrate v1 on initialize, read v1 without writing, and persist version 2", () => {
  const v1Raw = JSON.stringify({
    version: 1,
    layout: "affection",
    skin: "Sample/Dusk",
    customSkins: [
      {
        id: "Sample/Dusk",
        scheme: "Sample",
        palette: "Dusk",
        brightness: "dark",
        colors: { ...getSkinById("Catppuccin/Mocha").colors },
      },
    ],
  });

  // readStoredAppearanceV2 migrates a v1 record in memory without writing.
  const readFake = fakeStorage({ [APPEARANCE_STORAGE_KEY]: v1Raw });
  const readState = readStoredAppearanceV2(readFake.storage);
  assert.equal(readState.skinId, "Sample/Dusk");
  assert.equal(readState.customSkins.length, 1);
  assert.equal(readFake.writes.length, 0);
  assert.equal(readFake.entries.get(APPEARANCE_STORAGE_KEY), v1Raw);

  // initializeStoredAppearanceV2 backs up v1 before writing the v2 record.
  const initFake = fakeStorage({ [APPEARANCE_STORAGE_KEY]: v1Raw });
  const initialized = initializeStoredAppearanceV2(initFake.storage);
  assert.equal(initialized.skinId, "Sample/Dusk");
  assert.equal(APPEARANCE_V1_BACKUP_KEY, "pda:appearance:v1-backup");
  assert.deepEqual(
    initFake.writes.map((write) => write.key),
    [APPEARANCE_V1_BACKUP_KEY, APPEARANCE_STORAGE_KEY],
  );
  assert.equal(initFake.entries.get(APPEARANCE_V1_BACKUP_KEY), v1Raw);
  const migratedRecord = initFake.entries.get(APPEARANCE_STORAGE_KEY);
  assert.ok(migratedRecord);
  if (migratedRecord === undefined) return;
  assert.equal(
    (JSON.parse(migratedRecord) as { version: number }).version,
    APPEARANCE_STORAGE_VERSION_V2,
  );

  // writeStoredAppearanceV2 persists a version 2 record and returns the normalized state.
  const writeFake = fakeStorage({});
  const written = writeStoredAppearanceV2(
    { layout: "affection", skinId: "Catppuccin/Mocha", customSkins: [] },
    writeFake.storage,
  );
  assert.equal(written.skinId, "Catppuccin/Mocha");
  const persisted = writeFake.entries.get(APPEARANCE_STORAGE_KEY);
  assert.ok(persisted);
  if (persisted === undefined) return;
  assert.equal((JSON.parse(persisted) as { version: number }).version, 2);
  assert.deepEqual(parseAppearanceRecordV2(persisted), written);
});

test("writeStoredAppearanceV2 backs up a pre-existing v1 record and never replaces an existing backup", () => {
  const v1Raw = JSON.stringify({
    version: 1,
    layout: "affection",
    skin: "Sample/Dusk",
    customSkins: [],
  });
  const nextState: AppearanceStateV2 = {
    layout: "affection",
    skinId: "Catppuccin/Mocha",
    customSkins: [],
  };

  // The v1 record is backed up before the v2 record overwrites the main key.
  const fake = fakeStorage({ [APPEARANCE_STORAGE_KEY]: v1Raw });
  const written = writeStoredAppearanceV2(nextState, fake.storage);
  assert.equal(written.skinId, "Catppuccin/Mocha");
  assert.deepEqual(
    fake.writes.map((write) => write.key),
    [APPEARANCE_V1_BACKUP_KEY, APPEARANCE_STORAGE_KEY],
  );
  assert.equal(fake.entries.get(APPEARANCE_V1_BACKUP_KEY), v1Raw);
  const storedV2 = fake.entries.get(APPEARANCE_STORAGE_KEY);
  assert.ok(storedV2);
  if (storedV2 === undefined) return;
  assert.equal((JSON.parse(storedV2) as { version: number }).version, APPEARANCE_STORAGE_VERSION_V2);

  // A corrupt non-v2 record is also preserved as a backup.
  const corrupt = fakeStorage({ [APPEARANCE_STORAGE_KEY]: "not json" });
  writeStoredAppearanceV2(nextState, corrupt.storage);
  assert.equal(corrupt.entries.get(APPEARANCE_V1_BACKUP_KEY), "not json");

  // An existing backup is never overwritten.
  const existing = fakeStorage({
    [APPEARANCE_STORAGE_KEY]: v1Raw,
    [APPEARANCE_V1_BACKUP_KEY]: "earlier-backup",
  });
  writeStoredAppearanceV2(nextState, existing.storage);
  assert.equal(existing.entries.get(APPEARANCE_V1_BACKUP_KEY), "earlier-backup");
  assert.deepEqual(
    existing.writes.map((write) => write.key),
    [APPEARANCE_STORAGE_KEY],
  );

  // An already-v2 record needs no backup.
  const alreadyV2 = serializeAppearanceRecordV2({
    layout: "affection",
    skinId: "Catppuccin/Latte",
    customSkins: [],
  });
  const v2Fake = fakeStorage({ [APPEARANCE_STORAGE_KEY]: alreadyV2 });
  writeStoredAppearanceV2(nextState, v2Fake.storage);
  assert.equal(v2Fake.entries.has(APPEARANCE_V1_BACKUP_KEY), false);
  assert.deepEqual(
    v2Fake.writes.map((write) => write.key),
    [APPEARANCE_STORAGE_KEY],
  );
});

test("writeStoredAppearanceV2 memory fallback is cleared by clearAppearanceMemoryV2", () => {
  try {
    clearAppearanceMemoryV2();
    assert.equal(readStoredAppearanceV2().skinId, DEFAULT_SKIN_ID);
    const written = writeStoredAppearanceV2({
      layout: "affection",
      skinId: "Catppuccin/Mocha",
      customSkins: [],
    });
    assert.equal(written.skinId, "Catppuccin/Mocha");
    assert.equal(readStoredAppearanceV2().skinId, "Catppuccin/Mocha");
  } finally {
    clearAppearanceMemoryV2();
  }
  assert.equal(readStoredAppearanceV2().skinId, DEFAULT_SKIN_ID);
});

test("AppearanceSettings uses the v2 theme editor and no longer imports PALETTE_COLOR_KEYS", () => {
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/AppearanceSettings.tsx"),
    "utf8",
  );
  assert.equal(source.includes("PALETTE_COLOR_KEYS"), false);
  assert.match(source, /REQUIRED_TOKEN_KEYS/);
  assert.match(source, /themeContrastWarnings/);
});

// ---------------------------------------------------------------------------
// Theme schema v2: Catppuccin built-in Theme Definition presets (#132)
// ---------------------------------------------------------------------------

test("BUILTIN_THEME_PRESETS exposes the four frozen Catppuccin v2 presets", () => {
  const catppuccinPresets = BUILTIN_THEME_PRESETS.filter(
    (preset) => preset.scheme === "Catppuccin",
  );
  assert.deepEqual(
    catppuccinPresets.map((preset) => preset.id),
    [
      "Catppuccin/Latte",
      "Catppuccin/Frappé",
      "Catppuccin/Macchiato",
      "Catppuccin/Mocha",
    ],
  );
  assert.deepEqual(
    catppuccinPresets.map((preset) => [preset.palette, preset.brightness]),
    [
      ["Latte", "light"],
      ["Frappé", "dark"],
      ["Macchiato", "dark"],
      ["Mocha", "dark"],
    ],
  );
  assert.equal(Object.isFrozen(BUILTIN_THEME_PRESETS), true);

  for (const preset of catppuccinPresets) {
    assert.equal(Object.isFrozen(preset), true, preset.id);
    assert.equal(preset.schemaVersion, THEME_SCHEMA_VERSION, preset.id);
    assert.equal(preset.scheme, "Catppuccin", preset.id);
    assert.equal(preset.id, `${preset.scheme}/${preset.palette}`, preset.id);
    assert.deepEqual(Object.keys(preset.tokens), [...REQUIRED_TOKEN_KEYS], preset.id);
    assert.deepEqual(preset.source, CATPPUCCIN_SOURCE_METADATA, preset.id);

    const colors = getSkinById(preset.id).colors;
    for (const key of REQUIRED_TOKEN_KEYS) {
      assert.equal(
        preset.tokens[key],
        colors[LEGACY_PALETTE_TOKEN_MAP[key]],
        `${preset.id}: ${key}`,
      );
    }
    assert.equal(LEGACY_INPUT_BORDER_ALPHA_HEX, "99");
    assert.deepEqual(
      preset.overrides,
      { "input-border": `${colors.overlay0}${LEGACY_INPUT_BORDER_ALPHA_HEX}` },
      preset.id,
    );
  }
});

test("every BUILTIN_THEME_PRESET passes parseThemeDefinition round-trip", () => {
  for (const preset of BUILTIN_THEME_PRESETS) {
    const result = parseThemeDefinition(preset, { allowReservedScheme: true });
    assert.equal(result.ok, true, preset.id);
    if (!result.ok) continue;
    assert.deepEqual(result.theme, preset, preset.id);
    assert.equal(
      serializeThemeDefinition(result.theme),
      serializeThemeDefinition(preset),
      preset.id,
    );
  }
});

test("BUILTIN_THEME_PRESETS resolve to the same 41 tokens as the adapted v1 skins", () => {
  for (const preset of BUILTIN_THEME_PRESETS.filter((item) => item.scheme === "Catppuccin")) {
    const resolved = resolveSkinTheme(preset);
    const legacySkin = getSkinById(preset.id);
    assert.deepEqual(resolved, resolveSkinTheme(legacySkin), preset.id);
    assert.equal(Object.keys(resolved).length, 41, preset.id);

    const legacyTokens = deriveColorTokens(legacySkin.colors);
    assert.equal(Object.keys(legacyTokens).length, 32, preset.id);
    let exactMatches = 0;
    let semanticMatches = 0;
    for (const [cssVar, legacyValue] of Object.entries(legacyTokens)) {
      const token = cssVar.slice(TOKEN_CSS_VAR_PREFIX.length) as SemanticTokenKey;
      if (token === "input-border") {
        // The preset keeps v1 rgba(overlay0, 0.6) as the #rrggbb99 override.
        assert.equal(resolved[token], `${legacySkin.colors.overlay0}99`, preset.id);
        assert.deepEqual(
          parseCssColorChannels(resolved[token]),
          parseCssColorChannels(legacyValue),
          preset.id,
        );
        semanticMatches += 1;
      } else {
        assert.equal(resolved[token], legacyValue, `${preset.id}: ${token}`);
        exactMatches += 1;
      }
    }
    assert.equal(exactMatches, 31, preset.id);
    assert.equal(semanticMatches, 1, preset.id);
  }
});

test("BUILTIN_THEME_PRESETS only fail the frozen required contrast gaps", () => {
  for (const preset of BUILTIN_THEME_PRESETS) {
    const theme = resolveSkinTheme(preset);
    assert.deepEqual(
      requiredContrastGapIds(theme),
      [...BUILTIN_REQUIRED_CONTRAST_GAPS[preset.id]],
      preset.id,
    );
    assert.deepEqual(
      themeContrastWarnings(theme),
      themeContrastChecks(theme)
        .filter((check) => check.required && !check.passed)
        .map((check) => check.message),
      preset.id,
    );
  }
});

test("built-in lookups prefer v2 presets while keeping Affection/Dark and reserved names", () => {
  assert.equal(DEFAULT_SKIN_ID, "Catppuccin/Latte");

  const mocha = getSkinForId("Catppuccin/Mocha");
  assert.equal(mocha.id, "Catppuccin/Mocha");
  assert.equal(isLegacyColorSkin(mocha), false);
  assert.equal((mocha as ThemeDefinition).schemaVersion, THEME_SCHEMA_VERSION);
  assert.equal(Object.isFrozen(mocha), true);

  const custom = parsedTheme(validThemeInput({ scheme: "Mine", palette: "Dusk" }));
  assert.equal(getSkinForId("Mine/Dusk", [custom]), custom);

  const affection = getSkinForId("Affection/Dark");
  assert.equal(affection.id, "Affection/Dark");
  assert.equal(isLegacyColorSkin(affection), true);
  assert.equal(getSkinForId("Missing/Skin"), DEFAULT_SKIN);
  assert.equal(getSkinForId(null), DEFAULT_SKIN);

  assert.equal(Object.isFrozen(ALL_BUILTIN_SKINS), true);
  assert.deepEqual(
    ALL_BUILTIN_SKINS.map((skin) => skin.id),
    [
      "Day of Seoul/Dawn",
      "Day of Seoul/Daylight",
      "Day of Seoul/Sunset",
      "Day of Seoul/Midnight",
      "Catppuccin/Latte",
      "Catppuccin/Frappé",
      "Catppuccin/Macchiato",
      "Catppuccin/Mocha",
      "Rosé Pine/Dawn",
      "Rosé Pine/Main",
      "Rosé Pine/Moon",
      "Flexoki/Light",
      "Flexoki/Dark",
      "Tokyo Night/Day",
      "Tokyo Night/Night",
      "Tokyo Night/Storm",
      "Tokyo Night/Moon",
      "Kanagawa/Lotus",
      "Kanagawa/Wave",
      "Kanagawa/Dragon",
      "Affection/Dark",
    ],
  );
  assert.equal(new Set(ALL_BUILTIN_SKINS.map((skin) => skin.id)).size, 21);
  for (const id of [
    "Day of Seoul/Dawn",
    "Day of Seoul/Daylight",
    "Day of Seoul/Sunset",
    "Day of Seoul/Midnight",
    "Catppuccin/Latte",
    "Catppuccin/Frappé",
    "Catppuccin/Macchiato",
    "Catppuccin/Mocha",
    "Rosé Pine/Dawn",
    "Rosé Pine/Main",
    "Rosé Pine/Moon",
    "Flexoki/Light",
    "Flexoki/Dark",
    "Tokyo Night/Day",
    "Tokyo Night/Night",
    "Tokyo Night/Storm",
    "Tokyo Night/Moon",
    "Kanagawa/Lotus",
    "Kanagawa/Wave",
    "Kanagawa/Dragon",
  ]) {
    const entry = ALL_BUILTIN_SKINS.find((skin) => skin.id === id);
    assert.ok(entry, id);
    if (!entry) continue;
    assert.equal(isLegacyColorSkin(entry), false, id);
    assert.equal((entry as ThemeDefinition).schemaVersion, THEME_SCHEMA_VERSION, id);
  }
  const affectionEntry = ALL_BUILTIN_SKINS.find((skin) => skin.id === "Affection/Dark");
  assert.ok(affectionEntry);
  if (affectionEntry) assert.equal(isLegacyColorSkin(affectionEntry), true);

  assert.equal(RESERVED_SCHEME_NAMES.includes("Day of Seoul"), true);
  assert.equal(RESERVED_SCHEME_NAMES.includes("Catppuccin"), true);
  assert.equal(RESERVED_SCHEME_NAMES.includes("Affection"), true);
  assert.equal(RESERVED_SCHEME_NAMES.includes("Rosé Pine"), true);
  assert.equal(RESERVED_SCHEME_NAMES.includes("Tokyo Night"), true);
  assert.equal(RESERVED_SCHEME_NAMES.includes("Kanagawa"), true);
  assert.equal(new Set(RESERVED_SCHEME_NAMES).size, RESERVED_SCHEME_NAMES.length);

  const editor = themeEditorInputFromBuiltin("Catppuccin/Mocha");
  assert.ok(editor);
  if (!editor) return;
  assert.equal(editor.scheme, "");
  assert.equal(editor.palette, "");
  assert.equal(editor.brightness, "dark");
  const mochaColors = getSkinById("Catppuccin/Mocha").colors;
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(editor.tokens[key], mochaColors[LEGACY_PALETTE_TOKEN_MAP[key]], key);
  }
  assert.deepEqual(editor.overrides, {
    "input-border": `${mochaColors.overlay0}${LEGACY_INPUT_BORDER_ALPHA_HEX}`,
  });
  assert.equal(themeEditorInputFromBuiltin("Affection/Dark")?.brightness, "dark");
  assert.equal(themeEditorInputFromBuiltin("Missing/Theme"), null);
});

// ---------------------------------------------------------------------------
// Theme schema v2: Day of Seoul built-in Theme Definition presets
// ---------------------------------------------------------------------------

const DAY_OF_SEOUL_EXPECTED_TOKENS: Readonly<
  Record<"Dawn" | "Daylight" | "Sunset" | "Midnight", Readonly<Record<RequiredTokenKey, string>>>
> = {
  Dawn: {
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
  },
  Daylight: {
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
  },
  Sunset: {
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
  },
  Midnight: {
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
  },
};

test("DAY_OF_SEOUL_THEME_PRESETS exposes the four frozen Day of Seoul v2 presets with provenance", () => {
  assert.equal(DAY_OF_SEOUL_SCHEME, "Day of Seoul");
  assert.equal(DAY_OF_SEOUL_SOURCE_URL, "https://cultr.camp/day_of_seoul/");
  assert.equal(
    DAY_OF_SEOUL_LICENSE_NOTICE,
    "Palette source: https://cultr.camp/day_of_seoul/ · MIT License · Copyright (c) Cultr.Camp",
  );
  assert.ok(DAY_OF_SEOUL_LICENSE_NOTICE.includes(DAY_OF_SEOUL_SOURCE_URL));
  assert.ok(DAY_OF_SEOUL_LICENSE_NOTICE.includes("MIT License"));
  assert.ok(DAY_OF_SEOUL_LICENSE_NOTICE.includes("Copyright (c) Cultr.Camp"));
  assert.deepEqual(DAY_OF_SEOUL_SOURCE_METADATA, {
    scheme: "Day of Seoul",
    reference: "CultrCamp/day_of_seoul",
    license: "MIT",
    attribution: "Copyright (c) Cultr.Camp",
  });
  assert.equal(Object.isFrozen(DAY_OF_SEOUL_SOURCE_METADATA), true);

  assert.equal(Object.isFrozen(DAY_OF_SEOUL_THEME_PRESETS), true);
  assert.deepEqual(
    DAY_OF_SEOUL_THEME_PRESETS.map((preset) => preset.id),
    [
      "Day of Seoul/Dawn",
      "Day of Seoul/Daylight",
      "Day of Seoul/Sunset",
      "Day of Seoul/Midnight",
    ],
  );
  assert.deepEqual(
    DAY_OF_SEOUL_THEME_PRESETS.map((preset) => [preset.palette, preset.brightness]),
    [
      ["Dawn", "dark"],
      ["Daylight", "light"],
      ["Sunset", "light"],
      ["Midnight", "dark"],
    ],
  );

  for (const preset of DAY_OF_SEOUL_THEME_PRESETS) {
    assert.equal(Object.isFrozen(preset), true, preset.id);
    assert.equal(preset.schemaVersion, THEME_SCHEMA_VERSION, preset.id);
    assert.equal(preset.scheme, DAY_OF_SEOUL_SCHEME, preset.id);
    assert.equal(preset.id, `${preset.scheme}/${preset.palette}`, preset.id);
    assert.equal(Object.isFrozen(preset.tokens), true, preset.id);
    assert.deepEqual(Object.keys(preset.tokens), [...REQUIRED_TOKEN_KEYS], preset.id);
    assert.deepEqual(
      preset.tokens,
      DAY_OF_SEOUL_EXPECTED_TOKENS[preset.palette as keyof typeof DAY_OF_SEOUL_EXPECTED_TOKENS],
      preset.id,
    );
    for (const key of REQUIRED_TOKEN_KEYS) {
      assert.equal(preset.tokens[key], preset.tokens[key].toLowerCase(), `${preset.id}: ${key}`);
    }
    assert.deepEqual(preset.source, DAY_OF_SEOUL_SOURCE_METADATA, preset.id);
    // Direct 15-token mapping, so no Catppuccin legacy input-border override.
    assert.equal(preset.overrides, undefined, preset.id);
    assert.equal(Object.hasOwn(preset, "overrides"), false, preset.id);
  }

  // Day of Seoul sits at the very top of the built-in preset, skin, and notice lists.
  for (let index = 0; index < DAY_OF_SEOUL_THEME_PRESETS.length; index += 1) {
    assert.equal(BUILTIN_THEME_PRESETS[index], DAY_OF_SEOUL_THEME_PRESETS[index]);
    assert.equal(ALL_BUILTIN_SKINS[index], DAY_OF_SEOUL_THEME_PRESETS[index]);
  }
  assert.equal(BUILTIN_THEME_LICENSE_NOTICES[0]?.scheme, DAY_OF_SEOUL_SCHEME);
});

test("every DAY_OF_SEOUL_THEME_PRESET passes parseThemeDefinition round-trip", () => {
  for (const preset of DAY_OF_SEOUL_THEME_PRESETS) {
    const result = parseThemeDefinition(preset, { allowReservedScheme: true });
    assert.equal(result.ok, true, preset.id);
    if (!result.ok) continue;
    assert.deepEqual(result.theme, preset, preset.id);
    assert.equal(
      serializeThemeDefinition(result.theme),
      serializeThemeDefinition(preset),
      preset.id,
    );
  }
});

test("DAY_OF_SEOUL_THEME_PRESETS resolve to all 41 tokens", () => {
  for (const preset of DAY_OF_SEOUL_THEME_PRESETS) {
    const resolution = resolveThemeTokens(preset);
    assert.equal(resolution.ok, true, preset.id);
    if (!resolution.ok) continue;
    const resolved = resolution.theme;
    assert.equal(Object.keys(resolved).length, 41, preset.id);
    assert.deepEqual(Object.keys(resolved), [...SEMANTIC_TOKEN_KEYS], preset.id);
    assert.deepEqual(resolveSkinTheme(preset), resolved, preset.id);
    for (const token of SEMANTIC_TOKEN_KEYS) {
      assert.equal(typeof resolved[token], "string", `${preset.id}: ${token}`);
      assert.ok(resolved[token].length > 0, `${preset.id}: ${token}`);
    }
    for (const key of REQUIRED_TOKEN_KEYS) {
      assert.equal(resolved[key], preset.tokens[key], `${preset.id}: ${key}`);
    }
  }
});

test("Day of Seoul is reserved for built-in presets and rejected for custom themes", () => {
  assert.equal(RESERVED_SCHEME_NAMES.includes("Day of Seoul"), true);
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "Day of Seoul", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "day of seoul", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  const result = validateCustomSkin(customInput({ scheme: "Day of Seoul" }), BUILTIN_SKINS);
  assert.equal(result.ok, false);
  if (!result.ok) assert.match(result.errors.scheme ?? "", /내장 스킴 이름/);
});

test("Day of Seoul presets resolve through built-in lookups and the theme editor", () => {
  const midnight = getSkinForId("Day of Seoul/Midnight");
  assert.equal(midnight.id, "Day of Seoul/Midnight");
  assert.equal(isLegacyColorSkin(midnight), false);
  assert.equal((midnight as ThemeDefinition).schemaVersion, THEME_SCHEMA_VERSION);
  assert.equal(Object.isFrozen(midnight), true);
  assert.equal(midnight.brightness, "dark");

  const editor = themeEditorInputFromBuiltin("Day of Seoul/Daylight");
  assert.ok(editor);
  if (!editor) return;
  assert.equal(editor.scheme, "");
  assert.equal(editor.palette, "");
  assert.equal(editor.brightness, "light");
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(editor.tokens[key], DAY_OF_SEOUL_EXPECTED_TOKENS.Daylight[key], key);
  }
  assert.deepEqual(editor.overrides, {});

  // The default skin stays Catppuccin/Latte.
  assert.equal(DEFAULT_SKIN_ID, "Catppuccin/Latte");
});

// ---------------------------------------------------------------------------
// Theme schema v2: Rosé Pine built-in Theme Definition presets (#133)
// ---------------------------------------------------------------------------

const ROSE_PINE_EXPECTED_TOKENS: Readonly<
  Record<"Dawn" | "Main" | "Moon", Readonly<Record<RequiredTokenKey, string>>>
> = {
  Dawn: {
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
  },
  Main: {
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
  },
  Moon: {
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
  },
};

// docs/COLOR_SCHEME.md §7.1 text, status, and focus contrast pairs that the
// built-in presets must satisfy. border/border-strong/text-subtle are
// pre-existing Catppuccin-wide gaps tracked in #137.
const BUILTIN_REQUIRED_CONTRAST_PAIRS: ReadonlyArray<{
  readonly foreground: SemanticTokenKey;
  readonly background: SemanticTokenKey;
  readonly minimum: number;
}> = [
  { foreground: "text", background: "base", minimum: 4.5 },
  { foreground: "text", background: "surface", minimum: 4.5 },
  { foreground: "text", background: "surface-2", minimum: 4.5 },
  { foreground: "text-muted", background: "base", minimum: 4.5 },
  { foreground: "text-muted", background: "surface", minimum: 4.5 },
  { foreground: "text-muted", background: "surface-2", minimum: 4.5 },
  { foreground: "primary", background: "base", minimum: 4.5 },
  { foreground: "on-primary", background: "primary", minimum: 4.5 },
  { foreground: "on-primary", background: "primary-hover", minimum: 4.5 },
  { foreground: "on-primary", background: "primary-active", minimum: 4.5 },
  { foreground: "focus", background: "base", minimum: 3 },
  { foreground: "focus", background: "surface", minimum: 3 },
  { foreground: "focus", background: "surface-2", minimum: 3 },
  { foreground: "focus", background: "primary-soft", minimum: 3 },
  { foreground: "danger", background: "danger-bg", minimum: 4.5 },
  { foreground: "warning", background: "warning-bg", minimum: 4.5 },
  { foreground: "success", background: "success-bg", minimum: 4.5 },
  { foreground: "info", background: "info-bg", minimum: 4.5 },
  { foreground: "on-danger", background: "danger", minimum: 4.5 },
  { foreground: "on-warning", background: "warning", minimum: 4.5 },
  { foreground: "on-success", background: "success", minimum: 4.5 },
  { foreground: "on-info", background: "info", minimum: 4.5 },
];

test("ROSE_PINE_THEME_PRESETS exposes the three frozen Rosé Pine v2 presets with provenance", () => {
  assert.equal(ROSE_PINE_SCHEME, "Rosé Pine");
  assert.equal(ROSE_PINE_SOURCE_URL, "https://rosepinetheme.com/palette/");
  assert.ok(ROSE_PINE_LICENSE_NOTICE.includes(ROSE_PINE_SOURCE_URL));
  assert.ok(ROSE_PINE_LICENSE_NOTICE.includes("MIT License"));
  assert.ok(ROSE_PINE_LICENSE_NOTICE.includes("Copyright (c) 2023 Rosé Pine"));
  assert.deepEqual(ROSE_PINE_SOURCE_METADATA, {
    scheme: "Rosé Pine",
    license: "MIT",
    attribution: "Copyright (c) 2023 Rosé Pine",
  });
  assert.equal(Object.isFrozen(ROSE_PINE_SOURCE_METADATA), true);

  assert.equal(Object.isFrozen(ROSE_PINE_THEME_PRESETS), true);
  assert.deepEqual(
    ROSE_PINE_THEME_PRESETS.map((preset) => preset.id),
    ["Rosé Pine/Dawn", "Rosé Pine/Main", "Rosé Pine/Moon"],
  );
  assert.deepEqual(
    ROSE_PINE_THEME_PRESETS.map((preset) => [preset.palette, preset.brightness]),
    [
      ["Dawn", "light"],
      ["Main", "dark"],
      ["Moon", "dark"],
    ],
  );

  for (const preset of ROSE_PINE_THEME_PRESETS) {
    assert.equal(Object.isFrozen(preset), true, preset.id);
    assert.equal(preset.schemaVersion, THEME_SCHEMA_VERSION, preset.id);
    assert.equal(preset.scheme, ROSE_PINE_SCHEME, preset.id);
    assert.equal(preset.id, `${preset.scheme}/${preset.palette}`, preset.id);
    assert.equal(Object.isFrozen(preset.tokens), true, preset.id);
    assert.deepEqual(Object.keys(preset.tokens), [...REQUIRED_TOKEN_KEYS], preset.id);
    assert.deepEqual(
      preset.tokens,
      ROSE_PINE_EXPECTED_TOKENS[preset.palette as keyof typeof ROSE_PINE_EXPECTED_TOKENS],
      preset.id,
    );
    assert.deepEqual(preset.source, ROSE_PINE_SOURCE_METADATA, preset.id);
    // Direct 15-token mapping, so no Catppuccin legacy input-border override.
    assert.equal(preset.overrides, undefined, preset.id);
    assert.equal(Object.hasOwn(preset, "overrides"), false, preset.id);
  }

  // Placed after the Day of Seoul and four Catppuccin presets.
  const rosePineStart = BUILTIN_THEME_PRESETS.findIndex(
    (preset) => preset.scheme === ROSE_PINE_SCHEME,
  );
  assert.equal(rosePineStart, 8);
  assert.deepEqual(
    BUILTIN_THEME_PRESETS.slice(rosePineStart, rosePineStart + ROSE_PINE_THEME_PRESETS.length),
    ROSE_PINE_THEME_PRESETS,
  );
});

test("every ROSE_PINE_THEME_PRESET passes parseThemeDefinition round-trip", () => {
  for (const preset of ROSE_PINE_THEME_PRESETS) {
    const result = parseThemeDefinition(preset, { allowReservedScheme: true });
    assert.equal(result.ok, true, preset.id);
    if (!result.ok) continue;
    assert.deepEqual(result.theme, preset, preset.id);
    assert.equal(
      serializeThemeDefinition(result.theme),
      serializeThemeDefinition(preset),
      preset.id,
    );
  }
});

test("ROSE_PINE_THEME_PRESETS resolve to all 41 tokens", () => {
  for (const preset of ROSE_PINE_THEME_PRESETS) {
    const resolution = resolveThemeTokens(preset);
    assert.equal(resolution.ok, true, preset.id);
    if (!resolution.ok) continue;
    const resolved = resolution.theme;
    assert.equal(Object.keys(resolved).length, 41, preset.id);
    assert.deepEqual(Object.keys(resolved), [...SEMANTIC_TOKEN_KEYS], preset.id);
    assert.deepEqual(resolveSkinTheme(preset), resolved, preset.id);
    for (const token of SEMANTIC_TOKEN_KEYS) {
      assert.equal(typeof resolved[token], "string", `${preset.id}: ${token}`);
      assert.ok(resolved[token].length > 0, `${preset.id}: ${token}`);
    }
    for (const key of REQUIRED_TOKEN_KEYS) {
      assert.equal(resolved[key], preset.tokens[key], `${preset.id}: ${key}`);
    }
  }
});

test("ROSE_PINE_THEME_PRESETS only fail the frozen required contrast gaps", () => {
  for (const preset of ROSE_PINE_THEME_PRESETS) {
    assert.deepEqual(
      requiredContrastGapIds(resolveSkinTheme(preset)),
      [...BUILTIN_REQUIRED_CONTRAST_GAPS[preset.id]],
      preset.id,
    );
  }
});

test("ROSE_PINE_THEME_PRESETS satisfy every §7.1 text, status, and focus contrast pair", () => {
  assert.equal(BUILTIN_REQUIRED_CONTRAST_PAIRS.length, 22);
  for (const preset of ROSE_PINE_THEME_PRESETS) {
    const resolved = resolveSkinTheme(preset);
    for (const pair of BUILTIN_REQUIRED_CONTRAST_PAIRS) {
      const ratio = contrastRatio(resolved[pair.foreground], resolved[pair.background]);
      assert.ok(
        ratio >= pair.minimum,
        `${preset.id}: ${pair.foreground}/${pair.background} contrast ${ratio.toFixed(2)}:1 is below ${pair.minimum}:1`,
      );
    }
  }
});

test("Rosé Pine is reserved for built-in presets and rejected for custom themes", () => {
  assert.equal(RESERVED_SCHEME_NAMES.includes("Rosé Pine"), true);
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "Rosé Pine", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "rosé pine", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  const result = validateCustomSkin(customInput({ scheme: "Rosé Pine" }), BUILTIN_SKINS);
  assert.equal(result.ok, false);
  if (!result.ok) assert.match(result.errors.scheme ?? "", /내장 스킴 이름/);
});

test("Rosé Pine presets resolve through built-in lookups and the theme editor", () => {
  const moon = getSkinForId("Rosé Pine/Moon");
  assert.equal(moon.id, "Rosé Pine/Moon");
  assert.equal(isLegacyColorSkin(moon), false);
  assert.equal((moon as ThemeDefinition).schemaVersion, THEME_SCHEMA_VERSION);
  assert.equal(Object.isFrozen(moon), true);
  assert.equal(moon.brightness, "dark");

  const editor = themeEditorInputFromBuiltin("Rosé Pine/Dawn");
  assert.ok(editor);
  if (!editor) return;
  assert.equal(editor.scheme, "");
  assert.equal(editor.palette, "");
  assert.equal(editor.brightness, "light");
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(editor.tokens[key], ROSE_PINE_EXPECTED_TOKENS.Dawn[key], key);
  }
  assert.deepEqual(editor.overrides, {});
});

// ---------------------------------------------------------------------------
// Theme schema v2: Flexoki built-in Theme Definition presets (#134)
// ---------------------------------------------------------------------------

const FLEXOKI_EXPECTED_TOKENS: Readonly<
  Record<"Light" | "Dark", Readonly<Record<RequiredTokenKey, string>>>
> = {
  Light: {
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
  },
  Dark: {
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
  },
};

test("FLEXOKI_THEME_PRESETS exposes the two frozen Flexoki v2 presets with provenance", () => {
  assert.equal(FLEXOKI_SCHEME, "Flexoki");
  assert.equal(FLEXOKI_SOURCE_URL, "https://stephango.com/flexoki");
  assert.ok(FLEXOKI_LICENSE_NOTICE.includes(FLEXOKI_SOURCE_URL));
  assert.ok(FLEXOKI_LICENSE_NOTICE.includes("MIT License"));
  assert.ok(FLEXOKI_LICENSE_NOTICE.includes("Copyright (c) 2023 Steph Ango"));
  assert.deepEqual(FLEXOKI_SOURCE_METADATA, {
    scheme: "Flexoki",
    license: "MIT",
    attribution: "Copyright (c) 2023 Steph Ango",
  });
  assert.equal(Object.isFrozen(FLEXOKI_SOURCE_METADATA), true);

  assert.equal(Object.isFrozen(FLEXOKI_THEME_PRESETS), true);
  assert.deepEqual(
    FLEXOKI_THEME_PRESETS.map((preset) => preset.id),
    ["Flexoki/Light", "Flexoki/Dark"],
  );
  assert.deepEqual(
    FLEXOKI_THEME_PRESETS.map((preset) => [preset.palette, preset.brightness]),
    [
      ["Light", "light"],
      ["Dark", "dark"],
    ],
  );

  for (const preset of FLEXOKI_THEME_PRESETS) {
    assert.equal(Object.isFrozen(preset), true, preset.id);
    assert.equal(preset.schemaVersion, THEME_SCHEMA_VERSION, preset.id);
    assert.equal(preset.scheme, FLEXOKI_SCHEME, preset.id);
    assert.equal(preset.id, `${preset.scheme}/${preset.palette}`, preset.id);
    assert.equal(Object.isFrozen(preset.tokens), true, preset.id);
    assert.deepEqual(Object.keys(preset.tokens), [...REQUIRED_TOKEN_KEYS], preset.id);
    assert.deepEqual(
      preset.tokens,
      FLEXOKI_EXPECTED_TOKENS[preset.palette as keyof typeof FLEXOKI_EXPECTED_TOKENS],
      preset.id,
    );
    assert.deepEqual(preset.source, FLEXOKI_SOURCE_METADATA, preset.id);
    // Direct 15-token mapping, so no Catppuccin legacy input-border override.
    assert.equal(preset.overrides, undefined, preset.id);
    assert.equal(Object.hasOwn(preset, "overrides"), false, preset.id);
  }

  // Placed after the Day of Seoul, Catppuccin and Rosé Pine presets.
  const flexokiStart = BUILTIN_THEME_PRESETS.findIndex(
    (preset) => preset.scheme === FLEXOKI_SCHEME,
  );
  assert.equal(flexokiStart, 11);
  assert.deepEqual(
    BUILTIN_THEME_PRESETS.slice(flexokiStart, flexokiStart + FLEXOKI_THEME_PRESETS.length),
    FLEXOKI_THEME_PRESETS,
  );
});

test("every FLEXOKI_THEME_PRESET passes parseThemeDefinition round-trip", () => {
  for (const preset of FLEXOKI_THEME_PRESETS) {
    const result = parseThemeDefinition(preset, { allowReservedScheme: true });
    assert.equal(result.ok, true, preset.id);
    if (!result.ok) continue;
    assert.deepEqual(result.theme, preset, preset.id);
    assert.equal(
      serializeThemeDefinition(result.theme),
      serializeThemeDefinition(preset),
      preset.id,
    );
  }
});

test("FLEXOKI_THEME_PRESETS resolve to all 41 tokens", () => {
  for (const preset of FLEXOKI_THEME_PRESETS) {
    const resolution = resolveThemeTokens(preset);
    assert.equal(resolution.ok, true, preset.id);
    if (!resolution.ok) continue;
    const resolved = resolution.theme;
    assert.equal(Object.keys(resolved).length, 41, preset.id);
    assert.deepEqual(Object.keys(resolved), [...SEMANTIC_TOKEN_KEYS], preset.id);
    assert.deepEqual(resolveSkinTheme(preset), resolved, preset.id);
    for (const token of SEMANTIC_TOKEN_KEYS) {
      assert.equal(typeof resolved[token], "string", `${preset.id}: ${token}`);
      assert.ok(resolved[token].length > 0, `${preset.id}: ${token}`);
    }
    for (const key of REQUIRED_TOKEN_KEYS) {
      assert.equal(resolved[key], preset.tokens[key], `${preset.id}: ${key}`);
    }
  }
});

test("FLEXOKI_THEME_PRESETS only fail the frozen required contrast gaps", () => {
  for (const preset of FLEXOKI_THEME_PRESETS) {
    assert.deepEqual(
      requiredContrastGapIds(resolveSkinTheme(preset)),
      [...BUILTIN_REQUIRED_CONTRAST_GAPS[preset.id]],
      preset.id,
    );
  }
});

test("FLEXOKI_THEME_PRESETS satisfy every §7.1 text, status, and focus contrast pair", () => {
  assert.equal(BUILTIN_REQUIRED_CONTRAST_PAIRS.length, 22);
  for (const preset of FLEXOKI_THEME_PRESETS) {
    const resolved = resolveSkinTheme(preset);
    for (const pair of BUILTIN_REQUIRED_CONTRAST_PAIRS) {
      const ratio = contrastRatio(resolved[pair.foreground], resolved[pair.background]);
      assert.ok(
        ratio >= pair.minimum,
        `${preset.id}: ${pair.foreground}/${pair.background} contrast ${ratio.toFixed(2)}:1 is below ${pair.minimum}:1`,
      );
    }
  }
});

test("Flexoki is reserved for built-in presets and rejected for custom themes", () => {
  assert.equal(RESERVED_SCHEME_NAMES.includes("Flexoki"), true);
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "Flexoki", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "flexoki", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  const result = validateCustomSkin(customInput({ scheme: "Flexoki" }), BUILTIN_SKINS);
  assert.equal(result.ok, false);
  if (!result.ok) assert.match(result.errors.scheme ?? "", /내장 스킴 이름/);
});

test("Flexoki presets resolve through built-in lookups and the theme editor", () => {
  const dark = getSkinForId("Flexoki/Dark");
  assert.equal(dark.id, "Flexoki/Dark");
  assert.equal(isLegacyColorSkin(dark), false);
  assert.equal((dark as ThemeDefinition).schemaVersion, THEME_SCHEMA_VERSION);
  assert.equal(Object.isFrozen(dark), true);
  assert.equal(dark.brightness, "dark");

  const editor = themeEditorInputFromBuiltin("Flexoki/Light");
  assert.ok(editor);
  if (!editor) return;
  assert.equal(editor.scheme, "");
  assert.equal(editor.palette, "");
  assert.equal(editor.brightness, "light");
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(editor.tokens[key], FLEXOKI_EXPECTED_TOKENS.Light[key], key);
  }
  assert.deepEqual(editor.overrides, {});
});

// ---------------------------------------------------------------------------
// Theme schema v2: Tokyo Night built-in Theme Definition presets (#135)
// ---------------------------------------------------------------------------

const TOKYO_NIGHT_EXPECTED_TOKENS: Readonly<
  Record<"Day" | "Night" | "Storm" | "Moon", Readonly<Record<RequiredTokenKey, string>>>
> = {
  Day: {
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
  },
  Night: {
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
  },
  Storm: {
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
  },
  Moon: {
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
  },
};

test("TOKYO_NIGHT_THEME_PRESETS exposes the four frozen Tokyo Night v2 presets with provenance", () => {
  assert.equal(TOKYO_NIGHT_SCHEME, "Tokyo Night");
  assert.equal(TOKYO_NIGHT_SOURCE_URL, "https://github.com/folke/tokyonight.nvim");
  assert.equal(
    TOKYO_NIGHT_ATTRIBUTION,
    "Copyright (c) Folke Lemaitre (ported from enkia/tokyo-night-vscode-theme)",
  );
  assert.ok(TOKYO_NIGHT_LICENSE_NOTICE.includes(TOKYO_NIGHT_SOURCE_URL));
  assert.ok(TOKYO_NIGHT_LICENSE_NOTICE.includes("Apache-2.0 License"));
  assert.ok(TOKYO_NIGHT_LICENSE_NOTICE.includes("Copyright (c) Folke Lemaitre"));
  assert.deepEqual(TOKYO_NIGHT_SOURCE_METADATA, {
    scheme: "Tokyo Night",
    reference: "folke/tokyonight.nvim",
    license: "Apache-2.0",
    attribution: "Copyright (c) Folke Lemaitre",
  });
  assert.equal(Object.isFrozen(TOKYO_NIGHT_SOURCE_METADATA), true);

  // Verbatim Apache-2.0 text is shared with #139 through themeLicenses.ts.
  assert.equal(APACHE_2_0_LICENSE_TEXT, DIRECT_APACHE_2_0_LICENSE_TEXT);
  assert.ok(APACHE_2_0_LICENSE_TEXT.includes("Apache License"));
  assert.ok(APACHE_2_0_LICENSE_TEXT.includes("Version 2.0, January 2004"));
  assert.ok(APACHE_2_0_LICENSE_TEXT.includes("http://www.apache.org/licenses/"));
  assert.ok(
    APACHE_2_0_LICENSE_TEXT.includes("TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION"),
  );
  assert.ok(APACHE_2_0_LICENSE_TEXT.includes("1. Definitions."));
  assert.ok(APACHE_2_0_LICENSE_TEXT.includes("9. Accepting Warranty or Additional Liability."));
  assert.ok(APACHE_2_0_LICENSE_TEXT.includes("END OF TERMS AND CONDITIONS"));
  assert.ok(APACHE_2_0_LICENSE_TEXT.includes("Copyright [yyyy] [name of copyright owner]"));

  assert.equal(Object.isFrozen(TOKYO_NIGHT_THEME_PRESETS), true);
  assert.deepEqual(
    TOKYO_NIGHT_THEME_PRESETS.map((preset) => preset.id),
    [
      "Tokyo Night/Day",
      "Tokyo Night/Night",
      "Tokyo Night/Storm",
      "Tokyo Night/Moon",
    ],
  );
  assert.deepEqual(
    TOKYO_NIGHT_THEME_PRESETS.map((preset) => [preset.palette, preset.brightness]),
    [
      ["Day", "light"],
      ["Night", "dark"],
      ["Storm", "dark"],
      ["Moon", "dark"],
    ],
  );

  for (const preset of TOKYO_NIGHT_THEME_PRESETS) {
    assert.equal(Object.isFrozen(preset), true, preset.id);
    assert.equal(preset.schemaVersion, THEME_SCHEMA_VERSION, preset.id);
    assert.equal(preset.scheme, TOKYO_NIGHT_SCHEME, preset.id);
    assert.equal(preset.id, `${preset.scheme}/${preset.palette}`, preset.id);
    assert.equal(Object.isFrozen(preset.tokens), true, preset.id);
    assert.deepEqual(Object.keys(preset.tokens), [...REQUIRED_TOKEN_KEYS], preset.id);
    assert.deepEqual(
      preset.tokens,
      TOKYO_NIGHT_EXPECTED_TOKENS[preset.palette as keyof typeof TOKYO_NIGHT_EXPECTED_TOKENS],
      preset.id,
    );
    for (const key of REQUIRED_TOKEN_KEYS) {
      assert.equal(preset.tokens[key], preset.tokens[key].toLowerCase(), `${preset.id}: ${key}`);
    }
    assert.deepEqual(preset.source, TOKYO_NIGHT_SOURCE_METADATA, preset.id);
    // Direct 15-token mapping, so no Catppuccin legacy input-border override.
    assert.equal(preset.overrides, undefined, preset.id);
    assert.equal(Object.hasOwn(preset, "overrides"), false, preset.id);
  }

  // Placed after the Day of Seoul, Catppuccin, Rosé Pine and Flexoki presets.
  const tokyoNightStart = BUILTIN_THEME_PRESETS.findIndex(
    (preset) => preset.scheme === TOKYO_NIGHT_SCHEME,
  );
  assert.equal(tokyoNightStart, 13);
  assert.deepEqual(
    BUILTIN_THEME_PRESETS.slice(tokyoNightStart, tokyoNightStart + TOKYO_NIGHT_THEME_PRESETS.length),
    TOKYO_NIGHT_THEME_PRESETS,
  );
});

test("every TOKYO_NIGHT_THEME_PRESET passes parseThemeDefinition round-trip", () => {
  for (const preset of TOKYO_NIGHT_THEME_PRESETS) {
    const result = parseThemeDefinition(preset, { allowReservedScheme: true });
    assert.equal(result.ok, true, preset.id);
    if (!result.ok) continue;
    assert.deepEqual(result.theme, preset, preset.id);
    assert.equal(
      serializeThemeDefinition(result.theme),
      serializeThemeDefinition(preset),
      preset.id,
    );
  }
});

test("TOKYO_NIGHT_THEME_PRESETS resolve to all 41 tokens", () => {
  for (const preset of TOKYO_NIGHT_THEME_PRESETS) {
    const resolution = resolveThemeTokens(preset);
    assert.equal(resolution.ok, true, preset.id);
    if (!resolution.ok) continue;
    const resolved = resolution.theme;
    assert.equal(Object.keys(resolved).length, 41, preset.id);
    assert.deepEqual(Object.keys(resolved), [...SEMANTIC_TOKEN_KEYS], preset.id);
    assert.deepEqual(resolveSkinTheme(preset), resolved, preset.id);
    for (const token of SEMANTIC_TOKEN_KEYS) {
      assert.equal(typeof resolved[token], "string", `${preset.id}: ${token}`);
      assert.ok(resolved[token].length > 0, `${preset.id}: ${token}`);
    }
    for (const key of REQUIRED_TOKEN_KEYS) {
      assert.equal(resolved[key], preset.tokens[key], `${preset.id}: ${key}`);
    }
  }
});

test("TOKYO_NIGHT_THEME_PRESETS only fail the frozen required contrast gaps", () => {
  for (const preset of TOKYO_NIGHT_THEME_PRESETS) {
    assert.deepEqual(
      requiredContrastGapIds(resolveSkinTheme(preset)),
      [...BUILTIN_REQUIRED_CONTRAST_GAPS[preset.id]],
      preset.id,
    );
  }
});

test("TOKYO_NIGHT_THEME_PRESETS satisfy every §7.1 text, status, and focus contrast pair", () => {
  assert.equal(BUILTIN_REQUIRED_CONTRAST_PAIRS.length, 22);
  for (const preset of TOKYO_NIGHT_THEME_PRESETS) {
    const resolved = resolveSkinTheme(preset);
    for (const pair of BUILTIN_REQUIRED_CONTRAST_PAIRS) {
      const ratio = contrastRatio(resolved[pair.foreground], resolved[pair.background]);
      assert.ok(
        ratio >= pair.minimum,
        `${preset.id}: ${pair.foreground}/${pair.background} contrast ${ratio.toFixed(2)}:1 is below ${pair.minimum}:1`,
      );
    }
  }
});

test("Tokyo Night is reserved for built-in presets and rejected for custom themes", () => {
  assert.equal(RESERVED_SCHEME_NAMES.includes("Tokyo Night"), true);
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "Tokyo Night", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "tokyo night", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  const result = validateCustomSkin(customInput({ scheme: "Tokyo Night" }), BUILTIN_SKINS);
  assert.equal(result.ok, false);
  if (!result.ok) assert.match(result.errors.scheme ?? "", /내장 스킴 이름/);
});

test("Tokyo Night presets resolve through built-in lookups and the theme editor", () => {
  const storm = getSkinForId("Tokyo Night/Storm");
  assert.equal(storm.id, "Tokyo Night/Storm");
  assert.equal(isLegacyColorSkin(storm), false);
  assert.equal((storm as ThemeDefinition).schemaVersion, THEME_SCHEMA_VERSION);
  assert.equal(Object.isFrozen(storm), true);
  assert.equal(storm.brightness, "dark");

  const editor = themeEditorInputFromBuiltin("Tokyo Night/Day");
  assert.ok(editor);
  if (!editor) return;
  assert.equal(editor.scheme, "");
  assert.equal(editor.palette, "");
  assert.equal(editor.brightness, "light");
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(editor.tokens[key], TOKYO_NIGHT_EXPECTED_TOKENS.Day[key], key);
  }
  assert.deepEqual(editor.overrides, {});
});

// ---------------------------------------------------------------------------
// Theme schema v2: Kanagawa built-in Theme Definition presets (#136)
// ---------------------------------------------------------------------------

const KANAGAWA_EXPECTED_TOKENS: Readonly<
  Record<"Lotus" | "Wave" | "Dragon", Readonly<Record<RequiredTokenKey, string>>>
> = {
  Lotus: {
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
  },
  Wave: {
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
  },
  Dragon: {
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
  },
};

test("KANAGAWA_THEME_PRESETS exposes the three frozen Kanagawa v2 presets with provenance", () => {
  assert.equal(KANAGAWA_SCHEME, "Kanagawa");
  assert.equal(KANAGAWA_SOURCE_URL, "https://github.com/rebelot/kanagawa.nvim");
  assert.ok(KANAGAWA_LICENSE_NOTICE.includes(KANAGAWA_SOURCE_URL));
  assert.ok(KANAGAWA_LICENSE_NOTICE.includes("MIT License"));
  assert.ok(KANAGAWA_LICENSE_NOTICE.includes("Copyright (c) 2021 Tommaso Laurenzi"));
  assert.deepEqual(KANAGAWA_SOURCE_METADATA, {
    scheme: "Kanagawa",
    reference: "rebelot/kanagawa.nvim",
    license: "MIT",
    attribution: "Copyright (c) 2021 Tommaso Laurenzi",
  });
  assert.equal(Object.isFrozen(KANAGAWA_SOURCE_METADATA), true);

  assert.equal(Object.isFrozen(KANAGAWA_THEME_PRESETS), true);
  assert.deepEqual(
    KANAGAWA_THEME_PRESETS.map((preset) => preset.id),
    ["Kanagawa/Lotus", "Kanagawa/Wave", "Kanagawa/Dragon"],
  );
  assert.deepEqual(
    KANAGAWA_THEME_PRESETS.map((preset) => [preset.palette, preset.brightness]),
    [
      ["Lotus", "light"],
      ["Wave", "dark"],
      ["Dragon", "dark"],
    ],
  );

  for (const preset of KANAGAWA_THEME_PRESETS) {
    assert.equal(Object.isFrozen(preset), true, preset.id);
    assert.equal(preset.schemaVersion, THEME_SCHEMA_VERSION, preset.id);
    assert.equal(preset.scheme, KANAGAWA_SCHEME, preset.id);
    assert.equal(preset.id, `${preset.scheme}/${preset.palette}`, preset.id);
    assert.equal(Object.isFrozen(preset.tokens), true, preset.id);
    assert.deepEqual(Object.keys(preset.tokens), [...REQUIRED_TOKEN_KEYS], preset.id);
    assert.deepEqual(
      preset.tokens,
      KANAGAWA_EXPECTED_TOKENS[preset.palette as keyof typeof KANAGAWA_EXPECTED_TOKENS],
      preset.id,
    );
    for (const key of REQUIRED_TOKEN_KEYS) {
      assert.equal(preset.tokens[key], preset.tokens[key].toLowerCase(), `${preset.id}: ${key}`);
    }
    assert.deepEqual(preset.source, KANAGAWA_SOURCE_METADATA, preset.id);
    // Direct 15-token mapping, so no Catppuccin legacy input-border override.
    assert.equal(preset.overrides, undefined, preset.id);
    assert.equal(Object.hasOwn(preset, "overrides"), false, preset.id);
  }

  // Placed after the Day of Seoul, Catppuccin, Rosé Pine, Flexoki and Tokyo Night presets.
  const kanagawaStart = BUILTIN_THEME_PRESETS.findIndex(
    (preset) => preset.scheme === KANAGAWA_SCHEME,
  );
  assert.equal(kanagawaStart, 17);
  assert.deepEqual(
    BUILTIN_THEME_PRESETS.slice(kanagawaStart, kanagawaStart + KANAGAWA_THEME_PRESETS.length),
    KANAGAWA_THEME_PRESETS,
  );
});

test("BUILTIN_THEME_PRESETS lists all 20 external presets across 6 schemes", () => {
  assert.equal(BUILTIN_THEME_PRESETS.length, 20);
  assert.deepEqual(
    BUILTIN_THEME_PRESETS.map((preset) => preset.scheme),
    [
      "Day of Seoul",
      "Day of Seoul",
      "Day of Seoul",
      "Day of Seoul",
      "Catppuccin",
      "Catppuccin",
      "Catppuccin",
      "Catppuccin",
      "Rosé Pine",
      "Rosé Pine",
      "Rosé Pine",
      "Flexoki",
      "Flexoki",
      "Tokyo Night",
      "Tokyo Night",
      "Tokyo Night",
      "Tokyo Night",
      "Kanagawa",
      "Kanagawa",
      "Kanagawa",
    ],
  );
  assert.deepEqual([...new Set(BUILTIN_THEME_PRESETS.map((preset) => preset.scheme))], [
    "Day of Seoul",
    "Catppuccin",
    "Rosé Pine",
    "Flexoki",
    "Tokyo Night",
    "Kanagawa",
  ]);
  assert.equal(ALL_BUILTIN_SKINS.length, 21);
  assert.equal(new Set(ALL_BUILTIN_SKINS.map((skin) => skin.id)).size, 21);
});

test("every KANAGAWA_THEME_PRESET passes parseThemeDefinition round-trip", () => {
  for (const preset of KANAGAWA_THEME_PRESETS) {
    const result = parseThemeDefinition(preset, { allowReservedScheme: true });
    assert.equal(result.ok, true, preset.id);
    if (!result.ok) continue;
    assert.deepEqual(result.theme, preset, preset.id);
    assert.equal(
      serializeThemeDefinition(result.theme),
      serializeThemeDefinition(preset),
      preset.id,
    );
  }
});

test("KANAGAWA_THEME_PRESETS resolve to all 41 tokens", () => {
  for (const preset of KANAGAWA_THEME_PRESETS) {
    const resolution = resolveThemeTokens(preset);
    assert.equal(resolution.ok, true, preset.id);
    if (!resolution.ok) continue;
    const resolved = resolution.theme;
    assert.equal(Object.keys(resolved).length, 41, preset.id);
    assert.deepEqual(Object.keys(resolved), [...SEMANTIC_TOKEN_KEYS], preset.id);
    assert.deepEqual(resolveSkinTheme(preset), resolved, preset.id);
    for (const token of SEMANTIC_TOKEN_KEYS) {
      assert.equal(typeof resolved[token], "string", `${preset.id}: ${token}`);
      assert.ok(resolved[token].length > 0, `${preset.id}: ${token}`);
    }
    for (const key of REQUIRED_TOKEN_KEYS) {
      assert.equal(resolved[key], preset.tokens[key], `${preset.id}: ${key}`);
    }
  }
});

test("KANAGAWA_THEME_PRESETS only fail the frozen required contrast gaps", () => {
  for (const preset of KANAGAWA_THEME_PRESETS) {
    assert.deepEqual(
      requiredContrastGapIds(resolveSkinTheme(preset)),
      [...BUILTIN_REQUIRED_CONTRAST_GAPS[preset.id]],
      preset.id,
    );
  }
});

test("KANAGAWA_THEME_PRESETS satisfy every §7.1 text, status, and focus contrast pair", () => {
  assert.equal(BUILTIN_REQUIRED_CONTRAST_PAIRS.length, 22);
  for (const preset of KANAGAWA_THEME_PRESETS) {
    const resolved = resolveSkinTheme(preset);
    for (const pair of BUILTIN_REQUIRED_CONTRAST_PAIRS) {
      const ratio = contrastRatio(resolved[pair.foreground], resolved[pair.background]);
      assert.ok(
        ratio >= pair.minimum,
        `${preset.id}: ${pair.foreground}/${pair.background} contrast ${ratio.toFixed(2)}:1 is below ${pair.minimum}:1`,
      );
    }
  }
});

test("Kanagawa is reserved for built-in presets and rejected for custom themes", () => {
  assert.equal(RESERVED_SCHEME_NAMES.includes("Kanagawa"), true);
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "Kanagawa", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  assert.deepEqual(
    themeErrorPairs(validThemeInput({ scheme: "kanagawa", palette: "Custom" })),
    [["scheme", "reserved_scheme"]],
  );
  const result = validateCustomSkin(customInput({ scheme: "Kanagawa" }), BUILTIN_SKINS);
  assert.equal(result.ok, false);
  if (!result.ok) assert.match(result.errors.scheme ?? "", /내장 스킴 이름/);
});

test("Kanagawa presets resolve through built-in lookups and the theme editor", () => {
  const wave = getSkinForId("Kanagawa/Wave");
  assert.equal(wave.id, "Kanagawa/Wave");
  assert.equal(isLegacyColorSkin(wave), false);
  assert.equal((wave as ThemeDefinition).schemaVersion, THEME_SCHEMA_VERSION);
  assert.equal(Object.isFrozen(wave), true);
  assert.equal(wave.brightness, "dark");

  const dragon = getSkinForId("Kanagawa/Dragon");
  assert.equal(dragon.id, "Kanagawa/Dragon");
  assert.equal(dragon.brightness, "dark");

  const editor = themeEditorInputFromBuiltin("Kanagawa/Lotus");
  assert.ok(editor);
  if (!editor) return;
  assert.equal(editor.scheme, "");
  assert.equal(editor.palette, "");
  assert.equal(editor.brightness, "light");
  for (const key of REQUIRED_TOKEN_KEYS) {
    assert.equal(editor.tokens[key], KANAGAWA_EXPECTED_TOKENS.Lotus[key], key);
  }
  assert.deepEqual(editor.overrides, {});
});

// ---------------------------------------------------------------------------
// Theme schema v2: accessibility and contrast verification (#137)
// ---------------------------------------------------------------------------

test("#137 CONTRAST_CHECK_DEFINITIONS fixes the 41-check matrix (40 required + 1 advisory)", () => {
  assert.equal(Object.isFrozen(CONTRAST_CHECK_DEFINITIONS), true);
  assert.equal(CONTRAST_CHECK_DEFINITIONS.length, 41);
  assert.deepEqual(
    CONTRAST_CHECK_DEFINITIONS.map((check) => check.id),
    [
      "text/base",
      "text/surface",
      "text/surface-2",
      "text/overlay-bg@base",
      "text/overlay-bg@surface",
      "text/scrim@surface-2",
      "text/scrim@base",
      "text-muted/base",
      "text-muted/surface",
      "text-muted/surface-2",
      "text-subtle/base",
      "text-subtle/surface",
      "primary/base",
      "on-primary/primary",
      "on-primary/primary-hover",
      "on-primary/primary-active",
      "danger/danger-bg",
      "warning/warning-bg",
      "success/success-bg",
      "info/info-bg",
      "on-danger/danger",
      "on-warning/warning",
      "on-success/success",
      "on-info/info",
      "focus/base",
      "focus/surface",
      "focus/surface-2",
      "focus/primary-soft",
      "border/base",
      "border/surface",
      "border-strong/base",
      "input-border/input-bg@base",
      "danger-border/base",
      "danger-border/danger-bg",
      "warning-border/base",
      "warning-border/warning-bg",
      "success-border/base",
      "success-border/success-bg",
      "info-border/base",
      "info-border/info-bg",
      "text-disabled/base",
    ],
  );
  assert.equal(new Set(CONTRAST_CHECK_DEFINITIONS.map((check) => check.id)).size, 41);

  const required = CONTRAST_CHECK_DEFINITIONS.filter((check) => check.required);
  const advisory = CONTRAST_CHECK_DEFINITIONS.filter((check) => !check.required);
  assert.equal(required.length, 40);
  assert.deepEqual(
    advisory.map((check) => check.id),
    ["text-disabled/base"],
  );
  assert.equal(advisory[0].minimum, 4.5);
  assert.equal(advisory[0].label, "비활성 텍스트/기본 표면(참고)");

  for (const check of CONTRAST_CHECK_DEFINITIONS) {
    assert.ok(check.minimum === 3 || check.minimum === 4.5, check.id);
    assert.ok(SEMANTIC_TOKEN_KEYS.includes(check.foregroundToken), check.id);
    assert.ok(SEMANTIC_TOKEN_KEYS.includes(check.backgroundToken), check.id);
    assert.ok(SEMANTIC_TOKEN_KEYS.includes(check.effectiveBaseToken), check.id);
    assert.ok(check.label.length > 0, check.id);
  }
});

test("#137 compositeColorOver composites hex, 8-digit hex, and rgba over opaque backgrounds", () => {
  // Opaque colors pass through as lowercase #rrggbb.
  assert.equal(compositeColorOver("#4c4f69", "#ffffff"), "#4c4f69");
  assert.equal(compositeColorOver("#4C4F69", "#FFFFFF"), "#4c4f69");

  // #rrggbbaa alpha = byte / 255.
  assert.equal(compositeColorOver("#4c4f6980", "#ffffff"), "#a5a7b4");
  assert.equal(compositeColorOver("#00000000", "#ffffff"), "#ffffff");
  assert.equal(compositeColorOver("#000000ff", "#ffffff"), "#000000");

  // rgba(r, g, b, a) with alpha clamped to [0, 1].
  assert.equal(compositeColorOver("rgba(0, 0, 0, 0.5)", "#ffffff"), "#808080");
  assert.equal(compositeColorOver("rgba(76, 79, 105, 0.5)", "#ffffff"), "#a6a7b4");
  assert.equal(compositeColorOver("rgba(0, 0, 0, 2)", "#ffffff"), "#000000");
  assert.equal(compositeColorOver("rgba(0, 0, 0, 0)", "#ffffff"), "#ffffff");

  // An opaque rgba background is accepted.
  assert.equal(compositeColorOver("#000000", "rgba(255, 255, 255, 1)"), "#000000");

  for (const invalid of [
    "not-a-color",
    "#12345",
    "#1234567",
    "#gggggg",
    "rgb(0, 0, 0)",
    "rgba(0, 0, 0)",
    "rgba(256, 0, 0, 1)",
  ]) {
    assert.throws(() => compositeColorOver(invalid, "#ffffff"), Error, invalid);
  }

  // Non-opaque backgrounds are rejected.
  assert.throws(() => compositeColorOver("#000000", "#ffffff80"), Error);
  assert.throws(() => compositeColorOver("#000000", "rgba(255, 255, 255, 0.5)"), Error);
});

test("#137 themeContrastChecks composites translucent foreground and background tokens", () => {
  const baseTheme = resolvedTokensFor({ tokens: { ...VALID_THEME_TOKENS } });

  const overlay = contrastCheckById(themeContrastChecks(baseTheme), "text/overlay-bg@base");
  assert.equal(overlay.foreground, "#e6e6f0");
  assert.equal(overlay.background, "rgba(22, 22, 29, 0.92)");
  assert.equal(overlay.effectiveBaseToken, "base");
  assert.equal(overlay.effectiveBackground, "#16161d");
  assert.equal(overlay.ratio, contrastRatio("#e6e6f0", "#16161d"));

  const scrim = contrastCheckById(themeContrastChecks(baseTheme), "text/scrim@surface-2");
  assert.equal(scrim.background, "rgba(16, 16, 20, 0.72)");
  assert.equal(scrim.effectiveBaseToken, "surface-2");
  assert.equal(scrim.effectiveBackground, "#17171e");
  assert.equal(scrim.ratio, contrastRatio("#e6e6f0", "#17171e"));

  const inputBorder = contrastCheckById(
    themeContrastChecks(baseTheme),
    "input-border/input-bg@base",
  );
  assert.equal(inputBorder.foreground, "rgba(125, 125, 148, 0.6)");
  assert.equal(inputBorder.background, "rgba(22, 22, 29, 0.55)");
  assert.equal(inputBorder.effectiveBackground, "#16161d");
  assert.equal(inputBorder.ratio, contrastRatio("#545464", "#16161d"));
  assert.equal(inputBorder.passed, false);

  // Alpha foreground token: #4c4f6980 over #ffffff composites to #a5a7b4.
  const alphaForegroundTheme = resolvedTokensFor({
    tokens: { ...VALID_THEME_TOKENS, base: "#ffffff", text: "#4c4f6980" },
  });
  const alphaForeground = contrastCheckById(
    themeContrastChecks(alphaForegroundTheme),
    "text/base",
  );
  assert.equal(alphaForeground.foreground, "#4c4f6980");
  assert.equal(alphaForeground.effectiveBackground, "#ffffff");
  assert.equal(compositeColorOver("#4c4f6980", "#ffffff"), "#a5a7b4");
  assert.equal(alphaForeground.ratio, contrastRatio("#a5a7b4", "#ffffff"));
  assert.equal(alphaForeground.passed, false);

  // #rrggbbaa override on input-border composites over the base surface.
  const inputBorderOverride = resolvedTokensFor({
    tokens: { ...VALID_THEME_TOKENS },
    overrides: { "input-border": "#4A4A6399" },
  });
  const overridden = contrastCheckById(
    themeContrastChecks(inputBorderOverride),
    "input-border/input-bg@base",
  );
  assert.equal(overridden.foreground, "#4a4a6399");
  assert.equal(overridden.effectiveBackground, "#16161d");
  assert.equal(overridden.ratio, contrastRatio("#353547", "#16161d"));
  assert.equal(overridden.passed, false);
});

test("#137 contrast checks compare unrounded ratios so rounded 4.50/3.00 still fail", () => {
  const blueTheme = resolvedTokensFor({
    tokens: { ...VALID_THEME_TOKENS, base: "#ffffff", text: "#006ffb" },
  });
  const blue = contrastCheckById(themeContrastChecks(blueTheme), "text/base");
  assert.ok(blue.ratio < 4.5);
  assert.equal(blue.ratio.toFixed(2), "4.50");
  assert.equal(blue.passed, false);
  assert.equal(blue.message, "본문/배경 대비가 낮습니다 (4.50:1, 최소 4.5:1).");

  const grayTheme = resolvedTokensFor({
    tokens: { ...VALID_THEME_TOKENS, base: "#ffffff", focus: "#959595" },
  });
  const gray = contrastCheckById(themeContrastChecks(grayTheme), "focus/base");
  assert.ok(gray.ratio < 3);
  assert.equal(gray.ratio.toFixed(2), "3.00");
  assert.equal(gray.passed, false);
  assert.equal(gray.message, "포커스/배경 대비가 낮습니다 (3.00:1, 최소 3:1).");

  const wave = getSkinForId("Kanagawa/Wave");
  const warningBorder = contrastCheckById(
    themeContrastChecks(resolveSkinTheme(wave)),
    "warning-border/base",
  );
  assert.ok(warningBorder.ratio < 3);
  assert.equal(warningBorder.ratio.toFixed(2), "3.00");
  assert.equal(warningBorder.passed, false);
  assert.equal(warningBorder.message, "경고 테두리/배경 대비가 낮습니다 (3.00:1, 최소 3:1).");
});

test("#137 text-disabled/base is an advisory check excluded from themeContrastWarnings", () => {
  const definition = CONTRAST_CHECK_DEFINITIONS.find(
    (check) => check.id === "text-disabled/base",
  );
  assert.ok(definition);
  assert.equal(definition?.required, false);
  assert.equal(definition?.minimum, 4.5);
  assert.equal(definition?.label, "비활성 텍스트/기본 표면(참고)");

  const theme = resolvedTokensFor({ tokens: { ...VALID_THEME_TOKENS } });
  const checks = themeContrastChecks(theme);
  const disabled = contrastCheckById(checks, "text-disabled/base");
  assert.equal(disabled.required, false);
  assert.equal(disabled.passed, false);
  assert.ok(disabled.ratio < disabled.minimum);
  assert.ok(disabled.message.includes("비활성 텍스트/기본 표면(참고)"));
  assert.equal(themeContrastWarnings(theme).includes(disabled.message), false);
  assert.deepEqual(
    themeContrastWarnings(theme),
    checks
      .filter((check) => check.required && !check.passed)
      .map((check) => check.message),
  );
});

test("#137 low-contrast themes save and round-trip while missing required tokens are rejected", () => {
  const lowContrastInput: ThemeEditorInput = {
    scheme: "LowContrast",
    palette: "Test",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS, text: VALID_THEME_TOKENS.base },
    overrides: {},
  };
  const saved = withCustomTheme(DEFAULT_APPEARANCE_V2, lowContrastInput);
  assert.equal(saved.ok, true);
  if (!saved.ok) return;
  assert.equal(saved.theme.id, "LowContrast/Test");
  assert.ok(themeContrastWarnings(resolveSkinTheme(saved.theme)).length > 0);

  const store = fakeStorage({});
  const written = writeStoredAppearanceV2(saved.state, store.storage);
  assert.equal(written.skinId, "LowContrast/Test");
  const raw = store.storage.getItem(APPEARANCE_STORAGE_KEY);
  assert.ok(typeof raw === "string" && raw.length > 0);
  const roundTripped = parseAppearanceRecordV2(raw);
  assert.equal(roundTripped.skinId, "LowContrast/Test");
  assert.deepEqual(
    roundTripped.customSkins.map((theme) => theme.id),
    ["LowContrast/Test"],
  );
  assert.equal(roundTripped.customSkins[0].tokens.base, "#16161d");
  assert.equal(roundTripped.customSkins[0].tokens.text, "#16161d");

  // A missing required token is a blocking schema error, not a warning.
  const missingTokens: Record<string, string> = { ...VALID_THEME_TOKENS };
  delete missingTokens.text;
  const rejectedInput: ThemeEditorInput = {
    scheme: "MissingToken",
    palette: "Test",
    brightness: "dark",
    tokens: missingTokens as ThemeEditorInput["tokens"],
    overrides: {},
  };
  const rejected = withCustomTheme(DEFAULT_APPEARANCE_V2, rejectedInput);
  assert.equal(rejected.ok, false);
  if (!rejected.ok) {
    assert.ok(rejected.errors.tokens?.text, "missing token maps to errors.tokens.text");
  }

  const parsed = parseThemeDefinition(validThemeInput({ tokens: missingTokens }));
  assert.equal(parsed.ok, false);
  if (parsed.ok) return;
  const errors: readonly ThemeValidationError[] = parsed.errors;
  assert.deepEqual(
    errors.map((error) => [error.field, error.code]),
    [["tokens.text", "missing_token"]],
  );
});

test("#137 BUILTIN_REQUIRED_CONTRAST_GAPS freezes exact gaps for all 20 presets and Affection/Dark", () => {
  assert.equal(Object.isFrozen(BUILTIN_REQUIRED_CONTRAST_GAPS), true);
  const expectedIds = [...BUILTIN_THEME_PRESETS.map((preset) => preset.id), "Affection/Dark"].sort();
  assert.equal(expectedIds.length, 21);
  assert.deepEqual(Object.keys(BUILTIN_REQUIRED_CONTRAST_GAPS).sort(), expectedIds);
  for (const id of expectedIds) {
    const gaps = BUILTIN_REQUIRED_CONTRAST_GAPS[id];
    assert.equal(Object.isFrozen(gaps), true, id);
    const skin = getSkinForId(id);
    assert.equal(skin.id, id);
    assert.deepEqual(requiredContrastGapIds(resolveSkinTheme(skin)), [...gaps], id);
  }
});

test("#137 AppearanceSettings exposes non-color contrast warning cues", () => {
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/AppearanceSettings.tsx"),
    "utf8",
  );
  assert.match(source, /themeContrastWarnings/);
  assert.ok(source.includes('aria-label="대비 경고"'));
  assert.ok(source.includes('aria-hidden="true"'));
  assert.ok(source.includes("대비 기준 미달 {previewWarnings.length}건"));
  assert.ok(source.includes('<span aria-hidden="true">⚠</span>'));
});

// ---------------------------------------------------------------------------
// Theme schema v2: migration, regression, and visual test gaps (#138)
// ---------------------------------------------------------------------------

const SAMPLE_DUSK_COLORS: PaletteColors = {
  ...getSkinById("Catppuccin/Mocha").colors,
  overlay0: "#4b5563",
  surface1: "#374151",
  surface2: "#1f2937",
};

// Frozen literal snapshot of the 32 v1 `--color-*` tokens for the four
// Catppuccin skins and the sample custom v1 skin `Sample/Dusk`
// (docs/COLOR_SCHEME.md §5.2 and §9). Any change to a value is a visible
// regression that must be justified explicitly.
const V1_32_TOKEN_SNAPSHOT: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  "Catppuccin/Latte": {
    "--color-bg": "#dce0e8",
    "--color-base": "#eff1f5",
    "--color-surface": "#e6e9ef",
    "--color-surface-2": "#ccd0da",
    "--color-border": "#bcc0cc",
    "--color-border-strong": "#acb0be",
    "--color-text": "#4c4f69",
    "--color-text-muted": "#5c5f77",
    "--color-primary": "#8839ef",
    "--color-on-primary": "#eff1f5",
    "--color-primary-soft": "#dcd0f4",
    "--color-focus": "#1e66f5",
    "--color-danger": "#d20f39",
    "--color-danger-bg": "#eacdd7",
    "--color-danger-border": "#e28ba0",
    "--color-warning": "#df8e1d",
    "--color-warning-bg": "#ebdbc5",
    "--color-warning-border": "#e7c089",
    "--color-success": "#40a02b",
    "--color-success-bg": "#d0e2d1",
    "--color-info": "#1e66f5",
    "--color-info-bg": "#cedbf5",
    "--color-info-border": "#91b2f5",
    "--color-stage-bg": "radial-gradient(circle at 50% 24%, #eaecf1 0%, #e6e9ef 100%)",
    "--color-overlay-bg": "rgba(239, 241, 245, 0.92)",
    "--color-backdrop": "rgba(220, 224, 232, 0.5)",
    "--color-shadow": "rgba(220, 224, 232, 0.35)",
    "--color-text-shadow": "rgba(239, 241, 245, 0.85)",
    "--color-input-bg": "rgba(239, 241, 245, 0.55)",
    "--color-input-border": "rgba(156, 160, 176, 0.6)",
    "--color-scrim": "rgba(220, 224, 232, 0.72)",
    "--color-scrim-end": "rgba(220, 224, 232, 0)",
  },
  "Catppuccin/Frappé": {
    "--color-bg": "#232634",
    "--color-base": "#303446",
    "--color-surface": "#292c3c",
    "--color-surface-2": "#414559",
    "--color-border": "#51576d",
    "--color-border-strong": "#626880",
    "--color-text": "#c6d0f5",
    "--color-text-muted": "#b5bfe2",
    "--color-primary": "#ca9ee6",
    "--color-on-primary": "#303446",
    "--color-primary-soft": "#4c4763",
    "--color-focus": "#8caaee",
    "--color-danger": "#e78284",
    "--color-danger-bg": "#4d4050",
    "--color-danger-border": "#825762",
    "--color-warning": "#e5c890",
    "--color-warning-bg": "#585556",
    "--color-warning-border": "#8b7e6b",
    "--color-success": "#a6d189",
    "--color-success-bg": "#455052",
    "--color-info": "#8caaee",
    "--color-info-bg": "#3f4761",
    "--color-info-border": "#596992",
    "--color-stage-bg": "radial-gradient(circle at 50% 24%, #333749 0%, #292c3c 100%)",
    "--color-overlay-bg": "rgba(48, 52, 70, 0.92)",
    "--color-backdrop": "rgba(35, 38, 52, 0.5)",
    "--color-shadow": "rgba(35, 38, 52, 0.35)",
    "--color-text-shadow": "rgba(48, 52, 70, 0.85)",
    "--color-input-bg": "rgba(48, 52, 70, 0.55)",
    "--color-input-border": "rgba(115, 121, 148, 0.6)",
    "--color-scrim": "rgba(35, 38, 52, 0.72)",
    "--color-scrim-end": "rgba(35, 38, 52, 0)",
  },
  "Catppuccin/Macchiato": {
    "--color-bg": "#181926",
    "--color-base": "#24273a",
    "--color-surface": "#1e2030",
    "--color-surface-2": "#363a4f",
    "--color-border": "#494d64",
    "--color-border-strong": "#5b6078",
    "--color-text": "#cad3f5",
    "--color-text-muted": "#b8c0e0",
    "--color-primary": "#c6a0f6",
    "--color-on-primary": "#24273a",
    "--color-primary-soft": "#413d5c",
    "--color-focus": "#8aadf4",
    "--color-danger": "#ed8796",
    "--color-danger-bg": "#443649",
    "--color-danger-border": "#7e5263",
    "--color-warning": "#eed49f",
    "--color-warning-bg": "#504d50",
    "--color-warning-border": "#897e6d",
    "--color-success": "#a6da95",
    "--color-success-bg": "#3b474a",
    "--color-info": "#8aadf4",
    "--color-info-bg": "#343c58",
    "--color-info-border": "#52638e",
    "--color-stage-bg": "radial-gradient(circle at 50% 24%, #272a3d 0%, #1e2030 100%)",
    "--color-overlay-bg": "rgba(36, 39, 58, 0.92)",
    "--color-backdrop": "rgba(24, 25, 38, 0.5)",
    "--color-shadow": "rgba(24, 25, 38, 0.35)",
    "--color-text-shadow": "rgba(36, 39, 58, 0.85)",
    "--color-input-bg": "rgba(36, 39, 58, 0.55)",
    "--color-input-border": "rgba(110, 115, 141, 0.6)",
    "--color-scrim": "rgba(24, 25, 38, 0.72)",
    "--color-scrim-end": "rgba(24, 25, 38, 0)",
  },
  "Catppuccin/Mocha": {
    "--color-bg": "#11111b",
    "--color-base": "#1e1e2e",
    "--color-surface": "#181825",
    "--color-surface-2": "#313244",
    "--color-border": "#45475a",
    "--color-border-strong": "#585b70",
    "--color-text": "#cdd6f4",
    "--color-text-muted": "#bac2de",
    "--color-primary": "#cba6f7",
    "--color-on-primary": "#1e1e2e",
    "--color-primary-soft": "#3d3652",
    "--color-focus": "#89b4fa",
    "--color-danger": "#f38ba8",
    "--color-danger-bg": "#402f42",
    "--color-danger-border": "#7e4f65",
    "--color-warning": "#f9e2af",
    "--color-warning-bg": "#4e494a",
    "--color-warning-border": "#8c806f",
    "--color-success": "#a6e3a1",
    "--color-success-bg": "#364143",
    "--color-info": "#89b4fa",
    "--color-info-bg": "#2f364f",
    "--color-info-border": "#4e628a",
    "--color-stage-bg": "radial-gradient(circle at 50% 24%, #212131 0%, #181825 100%)",
    "--color-overlay-bg": "rgba(30, 30, 46, 0.92)",
    "--color-backdrop": "rgba(17, 17, 27, 0.5)",
    "--color-shadow": "rgba(17, 17, 27, 0.35)",
    "--color-text-shadow": "rgba(30, 30, 46, 0.85)",
    "--color-input-bg": "rgba(30, 30, 46, 0.55)",
    "--color-input-border": "rgba(108, 112, 134, 0.6)",
    "--color-scrim": "rgba(17, 17, 27, 0.72)",
    "--color-scrim-end": "rgba(17, 17, 27, 0)",
  },
  "Sample/Dusk": {
    "--color-bg": "#11111b",
    "--color-base": "#1e1e2e",
    "--color-surface": "#181825",
    "--color-surface-2": "#313244",
    "--color-border": "#374151",
    "--color-border-strong": "#1f2937",
    "--color-text": "#cdd6f4",
    "--color-text-muted": "#bac2de",
    "--color-primary": "#cba6f7",
    "--color-on-primary": "#1e1e2e",
    "--color-primary-soft": "#3d3652",
    "--color-focus": "#89b4fa",
    "--color-danger": "#f38ba8",
    "--color-danger-bg": "#402f42",
    "--color-danger-border": "#7e4f65",
    "--color-warning": "#f9e2af",
    "--color-warning-bg": "#4e494a",
    "--color-warning-border": "#8c806f",
    "--color-success": "#a6e3a1",
    "--color-success-bg": "#364143",
    "--color-info": "#89b4fa",
    "--color-info-bg": "#2f364f",
    "--color-info-border": "#4e628a",
    "--color-stage-bg": "radial-gradient(circle at 50% 24%, #212131 0%, #181825 100%)",
    "--color-overlay-bg": "rgba(30, 30, 46, 0.92)",
    "--color-backdrop": "rgba(17, 17, 27, 0.5)",
    "--color-shadow": "rgba(17, 17, 27, 0.35)",
    "--color-text-shadow": "rgba(30, 30, 46, 0.85)",
    "--color-input-bg": "rgba(30, 30, 46, 0.55)",
    "--color-input-border": "rgba(75, 85, 99, 0.6)",
    "--color-scrim": "rgba(17, 17, 27, 0.72)",
    "--color-scrim-end": "rgba(17, 17, 27, 0)",
  },
};

const SAMPLE_DUSK_V1_SKIN = {
  id: "Sample/Dusk",
  scheme: "Sample",
  palette: "Dusk",
  brightness: "dark",
  colors: SAMPLE_DUSK_COLORS,
};

function sampleDuskV2Theme(): ThemeDefinition {
  const validated = validateCustomSkin(
    {
      scheme: "Sample",
      palette: "Dusk",
      brightness: "dark",
      colors: SAMPLE_DUSK_COLORS,
    },
    BUILTIN_SKINS,
  );
  if (!validated.ok) assert.fail("Sample/Dusk must validate as a v1 skin");
  const adapted = adaptLegacyColorSkinToV2(validated.skin);
  if (!adapted.ok) assert.fail("Sample/Dusk must adapt to a v2 theme");
  return adapted.theme;
}

function v2ThemeForSnapshot(label: string): ThemeSkin {
  if (label === "Sample/Dusk") return sampleDuskV2Theme();
  const preset = BUILTIN_THEME_PRESETS.find((item) => item.id === label);
  if (!preset) assert.fail(`missing built-in preset: ${label}`);
  return preset;
}

function assertV1SnapshotParity(
  cssVars: Readonly<Record<string, string>>,
  expected: Readonly<Record<string, string>>,
  label: string,
): void {
  let exactMatches = 0;
  let semanticMatches = 0;
  for (const [name, v1Value] of Object.entries(expected)) {
    const value = cssVars[name];
    assert.notEqual(value, undefined, `${label}: ${name}`);
    if (name === "--color-input-border") {
      // v1 rgba(overlay0, 0.6) and the v2 #rrggbb99 override are equal colors.
      assert.notEqual(value, v1Value, `${label}: ${name}`);
      assert.deepEqual(
        parseCssColorChannels(value),
        parseCssColorChannels(v1Value),
        `${label}: ${name}`,
      );
      semanticMatches += 1;
    } else {
      assert.equal(value, v1Value, `${label}: ${name}`);
      exactMatches += 1;
    }
  }
  assert.equal(exactMatches, 31, label);
  assert.equal(semanticMatches, 1, label);
}

function projectToV1Names(
  cssVars: Readonly<Record<string, string>>,
  expected: Readonly<Record<string, string>>,
): Record<string, string> {
  return Object.fromEntries(Object.keys(expected).map((name) => [name, cssVars[name] ?? ""]));
}

test("#138 G1 frozen literal 32-token snapshot matches deriveColorTokens for Catppuccin 4 and Sample/Dusk", () => {
  const labels = Object.keys(V1_32_TOKEN_SNAPSHOT);
  assert.deepEqual(labels, [
    "Catppuccin/Latte",
    "Catppuccin/Frappé",
    "Catppuccin/Macchiato",
    "Catppuccin/Mocha",
    "Sample/Dusk",
  ]);
  for (const [label, expected] of Object.entries(V1_32_TOKEN_SNAPSHOT)) {
    assert.equal(Object.keys(expected).length, 32, label);
    const colors = label === "Sample/Dusk" ? SAMPLE_DUSK_COLORS : getSkinById(label).colors;
    assert.deepEqual(deriveColorTokens(colors), expected, label);
  }
});

test("#138 G1 v2 resolution and v1 -> v2 migration reproduce the frozen 32-token snapshot", () => {
  for (const [label, expected] of Object.entries(V1_32_TOKEN_SNAPSHOT)) {
    // (b) v2 resolution projected onto the 32 v1 token names.
    const v2Vars = resolvedThemeCssVariables(resolveSkinTheme(v2ThemeForSnapshot(label)));
    assert.equal(Object.keys(v2Vars).length, 41, label);
    const projected = projectToV1Names(v2Vars, expected);
    assert.deepEqual(Object.keys(projected), Object.keys(expected), label);
    assertV1SnapshotParity(projected, expected, `v2 ${label}`);

    // (c) migrating a seeded v1 record and resolving its active skin.
    const raw =
      label === "Sample/Dusk"
        ? JSON.stringify({
            version: 1,
            layout: "affection",
            skin: "Sample/Dusk",
            customSkins: [SAMPLE_DUSK_V1_SKIN],
          })
        : JSON.stringify({ version: 1, layout: "affection", skin: label, customSkins: [] });
    const migrated = migrateAppearanceRecordToV2(raw);
    assert.equal(migrated.ok, true, label);
    if (!migrated.ok) continue;
    assert.equal(migrated.migrated, true, label);
    const activeSkin = getSkinForId(migrated.state.skinId, migrated.state.customSkins);
    assert.equal(activeSkin.id, label, label);
    const migratedVars = resolvedThemeCssVariables(resolveSkinTheme(activeSkin));
    assert.equal(Object.keys(migratedVars).length, 41, label);
    assertV1SnapshotParity(
      projectToV1Names(migratedVars, expected),
      expected,
      `migrated ${label}`,
    );
  }
});

test("#138 G2 all 20 presets round-trip in one consolidated v2 record and resolve deterministically", () => {
  assert.equal(BUILTIN_THEME_PRESETS.length, 20);

  const copies: ThemeDefinition[] = [];
  for (const preset of BUILTIN_THEME_PRESETS) {
    // Provenance metadata never embeds a URL (docs/COLOR_SCHEME.md §4.1).
    for (const value of Object.values(preset.source ?? {})) {
      assert.equal(value.includes("://"), false, preset.id);
    }
    // Only the 25 derived color tokens are overridable.
    for (const key of Object.keys(preset.overrides ?? {})) {
      assert.equal(
        (OVERRIDABLE_TOKEN_KEYS as readonly string[]).includes(key),
        true,
        `${preset.id}: ${key}`,
      );
    }

    const result = parseThemeDefinition({
      schemaVersion: THEME_SCHEMA_VERSION,
      scheme: `${preset.scheme} Copy`,
      palette: preset.palette,
      brightness: preset.brightness,
      tokens: { ...preset.tokens },
      ...(preset.overrides ? { overrides: { ...preset.overrides } } : {}),
      ...(preset.source ? { source: { ...preset.source } } : {}),
    });
    assert.equal(result.ok, true, preset.id);
    if (!result.ok) continue;
    const copy = result.theme;
    assert.equal(copy.id, `${preset.scheme} Copy/${preset.palette}`, preset.id);
    for (const value of Object.values(copy.source ?? {})) {
      assert.equal(value.includes("://"), false, copy.id);
    }
    copies.push(copy);
  }
  assert.equal(copies.length, 20);
  assert.equal(new Set(copies.map((theme) => theme.id)).size, 20);

  const state: AppearanceStateV2 = {
    layout: "affection",
    skinId: copies[0].id,
    customSkins: copies,
  };
  const serialized = serializeAppearanceRecordV2(state);
  assert.equal(serialized.length < MAX_APPEARANCE_RECORD_LENGTH, true);
  const parsed = parseAppearanceRecordV2(serialized);
  assert.deepEqual(parsed, state);
  assert.equal(serializeAppearanceRecordV2(parsed), serialized);

  for (const preset of BUILTIN_THEME_PRESETS) {
    const first = resolveSkinTheme(preset);
    const second = resolveSkinTheme(preset);
    assert.deepEqual(first, second, preset.id);
    assert.equal(JSON.stringify(first), JSON.stringify(second), preset.id);
    assert.notEqual(first, second, preset.id);
    assert.deepEqual(Object.keys(first), [...SEMANTIC_TOKEN_KEYS], preset.id);
  }
});

test("#138 G3 v2 storage helpers survive throwing storage and keep the memory fallback", () => {
  const throwingStorage: AppearanceMigrationStorage = {
    getItem() {
      throw new Error("storage blocked");
    },
    setItem() {
      throw new Error("storage blocked");
    },
  };
  const defaultState = {
    layout: DEFAULT_LAYOUT_ID,
    skinId: DEFAULT_SKIN_ID,
    customSkins: [],
  };

  // Explicit storage failures never throw and return the normalized state.
  const normalized = writeStoredAppearanceV2(
    { layout: "unknown", skinId: "Missing/Skin", customSkins: [] } as unknown as AppearanceStateV2,
    throwingStorage,
  );
  assert.deepEqual(normalized, defaultState);
  const valid = writeStoredAppearanceV2(
    { layout: "affection", skinId: "Catppuccin/Mocha", customSkins: [] },
    throwingStorage,
  );
  assert.equal(valid.skinId, "Catppuccin/Mocha");

  // Readers with an explicit throwing storage fall back to fresh defaults.
  assert.deepEqual(readStoredAppearanceV2(throwingStorage), DEFAULT_APPEARANCE_V2);
  assert.deepEqual(readStoredAppearanceV2(throwingStorage), defaultState);
  assert.deepEqual(initializeStoredAppearanceV2(throwingStorage), DEFAULT_APPEARANCE_V2);
  assert.deepEqual(initializeStoredAppearanceV2(throwingStorage), defaultState);

  // A throwing window.localStorage flips the v2 writer into the memory fallback.
  const previousWindow = (globalThis as { window?: unknown }).window;
  (globalThis as { window?: unknown }).window = {
    localStorage: throwingStorage,
    dispatchEvent() {},
  };
  try {
    clearAppearanceMemoryV2();
    const written = writeStoredAppearanceV2({
      layout: "affection",
      skinId: "Catppuccin/Mocha",
      customSkins: [],
    });
    assert.equal(written.skinId, "Catppuccin/Mocha");
    assert.deepEqual(readStoredAppearanceV2(), written);
    assert.equal(readStoredAppearanceV2().skinId, "Catppuccin/Mocha");
    clearAppearanceMemoryV2();
    assert.deepEqual(readStoredAppearanceV2(), defaultState);
  } finally {
    clearAppearanceMemoryV2();
    (globalThis as { window?: unknown }).window = previousWindow;
  }

  // A throwing window.localStorage getter makes startup migration a safe no-op.
  (globalThis as { window?: unknown }).window = {
    get localStorage() {
      throw new Error("storage blocked");
    },
    dispatchEvent() {},
  };
  try {
    assert.deepEqual(migrateStoredAppearanceToV2(), {
      status: "unchanged",
      state: defaultState,
    });
  } finally {
    (globalThis as { window?: unknown }).window = previousWindow;
  }
});

test("#138 G4 unsafe CSS, URL, HTML, script, and control characters are rejected across every theme surface", () => {
  const unsafeValues = [
    "url(https://evil.example/x)",
    "URL(https://evil.example/x)",
    "var(--color-bg)",
    "calc(1 + 2)",
    "expression(alert(1))",
    "eval(1)",
    "attr(data-x)",
    "env(secret)",
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "color: red; background: blue",
    "a { color: red }",
    "`${alert(1)}`",
    "@import url(x)",
    "@IMPORT 'x'",
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    "vbscript:msgbox(1)",
    "data:text/html,<script>",
    "https://example.com/theme",
    "http://example.com",
    "line\nbreak",
    "tab\tchar",
    "nul\u0000byte",
    "del\u007fchar",
  ];

  for (const value of unsafeValues) {
    const label = JSON.stringify(value);

    for (const key of ["scheme", "license", "attribution"] as const) {
      assert.deepEqual(
        themeErrorPairs(validThemeInput({ source: { [key]: value } })),
        [[`source.${key}`, "unsafe_text"]],
        `${label} source.${key}`,
      );
    }

    // An explicit id must match the canonical {scheme}/{palette} id.
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ id: value })),
      [["id", "invalid_id"]],
      `${label} id`,
    );
    // Unsafe scheme text is rejected before any id comparison; names with '/'
    // fail the name rule first, everything else fails the unsafe-text rule.
    const unsafeScheme = parseThemeDefinition(validThemeInput({ scheme: value }));
    assert.equal(unsafeScheme.ok, false, `${label} scheme`);
    if (!unsafeScheme.ok) {
      assert.deepEqual(
        unsafeScheme.errors.map((error) => [error.field, error.code]),
        [["scheme", value.includes("/") ? "invalid_scheme" : "unsafe_text"]],
        `${label} scheme`,
      );
    }

    // Overrides only accept normalized 6/8-digit hex colors.
    assert.deepEqual(
      themeErrorPairs(validThemeInput({ overrides: { "input-border": value } })),
      [["overrides.input-border", "invalid_color"]],
      `${label} overrides`,
    );

    // validateThemeEditorInput maps the same rejections onto editor fields.
    const schemeEditor = validateThemeEditorInput(themeEditorInput({ scheme: value }), []);
    assert.equal(schemeEditor.ok, false, `${label} editor scheme`);
    if (!schemeEditor.ok) assert.ok(schemeEditor.errors.scheme, `${label} editor scheme`);

    const tokenEditor = validateThemeEditorInput(
      themeEditorInput({ tokens: { ...VALID_THEME_TOKENS, base: value } }),
      [],
    );
    assert.equal(tokenEditor.ok, false, `${label} editor token`);
    if (!tokenEditor.ok) assert.ok(tokenEditor.errors.tokens?.base, `${label} editor token`);

    const overrideEditor = validateThemeEditorInput(
      themeEditorInput({ overrides: { "input-border": value } }),
      [],
    );
    assert.equal(overrideEditor.ok, false, `${label} editor override`);
    if (!overrideEditor.ok) {
      assert.ok(overrideEditor.errors.overrides?.["input-border"], `${label} editor override`);
    }
  }

  // parseAppearanceRecordV2 keeps valid entries and skips unsafe/proto entries.
  const validTheme = {
    schemaVersion: 2,
    scheme: "Mine",
    palette: "Dusk",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  };
  const unsafeSourceTheme = {
    schemaVersion: 2,
    scheme: "BadSource",
    palette: "One",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
    source: { license: "<script>alert(1)</script>" },
  };
  const unsafeSchemeTheme = {
    schemaVersion: 2,
    scheme: "Bad<Scheme>",
    palette: "One",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
  };
  const unsafeOverrideTheme = {
    schemaVersion: 2,
    scheme: "BadOverride",
    palette: "One",
    brightness: "dark",
    tokens: { ...VALID_THEME_TOKENS },
    overrides: { "input-border": "url(https://evil.example/x)" },
  };
  const protoThemeJson = `{"schemaVersion":2,"scheme":"Proto","palette":"Entry","brightness":"dark","tokens":${JSON.stringify(VALID_THEME_TOKENS)},"__proto__":{"polluted":"custom"}}`;
  const recordV2 = `{"version":2,"layout":"affection","skin":"<script>alert(1)</script>","customSkins":[${JSON.stringify(validTheme)},${JSON.stringify(unsafeSourceTheme)},${JSON.stringify(unsafeSchemeTheme)},${JSON.stringify(unsafeOverrideTheme)},${protoThemeJson}]}`;
  const parsedV2 = parseAppearanceRecordV2(recordV2);
  assert.equal(parsedV2.layout, "affection");
  assert.equal(parsedV2.skinId, DEFAULT_SKIN_ID);
  assert.equal(parsedV2.skinId, "Catppuccin/Latte");
  assert.deepEqual(
    parsedV2.customSkins.map((theme) => theme.id),
    ["Mine/Dusk"],
  );
  assert.equal(Object.hasOwn(Object.prototype, "polluted"), false);
  assert.equal(({} as Record<string, unknown>).polluted, undefined);

  // The v1 reader ignores root prototype keys without polluting Object.prototype.
  const pollutedV1 = `{"version":1,"layout":"affection","skin":"Catppuccin/Mocha","customSkins":[],"__proto__":{"polluted":"v1"},"constructor":{"prototype":{"polluted":"v1"}},"prototype":{"polluted":"v1"}}`;
  assert.deepEqual(parseAppearanceRecord(pollutedV1), {
    layout: "affection",
    skinId: "Catppuccin/Mocha",
    customSkins: [],
  });
  assert.equal(Object.hasOwn(Object.prototype, "polluted"), false);
  assert.equal(({} as Record<string, unknown>).polluted, undefined);
});

// ---------------------------------------------------------------------------
// Built-in theme license notices (#139)
// ---------------------------------------------------------------------------

test("#139 BUILTIN_THEME_LICENSE_NOTICES lists the 6 built-in schemes in preset order", () => {
  assert.equal(Object.isFrozen(BUILTIN_THEME_LICENSE_NOTICES), true);
  const presetOrder = [...new Set(BUILTIN_THEME_PRESETS.map((preset) => preset.scheme))];
  assert.deepEqual(
    BUILTIN_THEME_LICENSE_NOTICES.map((notice) => notice.scheme),
    [
      DAY_OF_SEOUL_SCHEME,
      CATPPUCCIN_SCHEME,
      ROSE_PINE_SCHEME,
      FLEXOKI_SCHEME,
      TOKYO_NIGHT_SCHEME,
      KANAGAWA_SCHEME,
    ],
  );
  assert.deepEqual(
    BUILTIN_THEME_LICENSE_NOTICES.map((notice) => notice.scheme),
    presetOrder,
  );
  for (const notice of BUILTIN_THEME_LICENSE_NOTICES) {
    assert.equal(Object.isFrozen(notice), true, notice.scheme);
  }
  assert.equal(
    BUILTIN_THEME_LICENSE_NOTICES.some((notice) => notice.scheme === "Affection"),
    false,
  );
});

test("#139 built-in license notices reuse scheme constants and source metadata", () => {
  const expected = [
    {
      scheme: DAY_OF_SEOUL_SCHEME,
      sourceUrl: DAY_OF_SEOUL_SOURCE_URL,
      notice: DAY_OF_SEOUL_LICENSE_NOTICE,
      source: DAY_OF_SEOUL_SOURCE_METADATA,
      attribution: DAY_OF_SEOUL_SOURCE_METADATA.attribution,
    },
    {
      scheme: CATPPUCCIN_SCHEME,
      sourceUrl: CATPPUCCIN_SOURCE_URL,
      notice: CATPPUCCIN_LICENSE_NOTICE,
      source: CATPPUCCIN_SOURCE_METADATA,
      attribution: CATPPUCCIN_SOURCE_METADATA.attribution,
    },
    {
      scheme: ROSE_PINE_SCHEME,
      sourceUrl: ROSE_PINE_SOURCE_URL,
      notice: ROSE_PINE_LICENSE_NOTICE,
      source: ROSE_PINE_SOURCE_METADATA,
      attribution: ROSE_PINE_SOURCE_METADATA.attribution,
    },
    {
      scheme: FLEXOKI_SCHEME,
      sourceUrl: FLEXOKI_SOURCE_URL,
      notice: FLEXOKI_LICENSE_NOTICE,
      source: FLEXOKI_SOURCE_METADATA,
      attribution: FLEXOKI_SOURCE_METADATA.attribution,
    },
    {
      scheme: TOKYO_NIGHT_SCHEME,
      sourceUrl: TOKYO_NIGHT_SOURCE_URL,
      notice: TOKYO_NIGHT_LICENSE_NOTICE,
      source: TOKYO_NIGHT_SOURCE_METADATA,
      attribution: TOKYO_NIGHT_ATTRIBUTION,
    },
    {
      scheme: KANAGAWA_SCHEME,
      sourceUrl: KANAGAWA_SOURCE_URL,
      notice: KANAGAWA_LICENSE_NOTICE,
      source: KANAGAWA_SOURCE_METADATA,
      attribution: KANAGAWA_SOURCE_METADATA.attribution,
    },
  ];
  assert.equal(BUILTIN_THEME_LICENSE_NOTICES.length, expected.length);
  for (let index = 0; index < expected.length; index += 1) {
    const notice = BUILTIN_THEME_LICENSE_NOTICES[index];
    const want = expected[index];
    assert.equal(notice.scheme, want.scheme);
    assert.equal(notice.sourceUrl, want.sourceUrl);
    assert.equal(notice.notice, want.notice);
    assert.equal(notice.source, want.source);
    assert.equal(notice.license, want.source.license);
    assert.equal(notice.attribution, want.attribution);
  }
  const tokyoNight = BUILTIN_THEME_LICENSE_NOTICES.find(
    (notice) => notice.scheme === TOKYO_NIGHT_SCHEME,
  );
  assert.ok(tokyoNight);
  assert.equal(tokyoNight.attribution, TOKYO_NIGHT_ATTRIBUTION);
});

test("#139 only Tokyo Night carries the Apache-2.0 license text", () => {
  const tokyoNight = BUILTIN_THEME_LICENSE_NOTICES.find(
    (notice) => notice.scheme === TOKYO_NIGHT_SCHEME,
  );
  assert.ok(tokyoNight);
  assert.equal(tokyoNight.license, "Apache-2.0");
  assert.equal(tokyoNight.licenseText, APACHE_2_0_LICENSE_TEXT);
  for (const notice of BUILTIN_THEME_LICENSE_NOTICES) {
    if (notice.scheme === TOKYO_NIGHT_SCHEME) continue;
    assert.equal(Object.hasOwn(notice, "licenseText"), false, notice.scheme);
    assert.equal(notice.license, "MIT", notice.scheme);
  }
});

test("#139 themeLicenseNoticeForScheme resolves built-in schemes and returns null otherwise", () => {
  for (const notice of BUILTIN_THEME_LICENSE_NOTICES) {
    assert.equal(themeLicenseNoticeForScheme(notice.scheme), notice);
  }
  assert.equal(themeLicenseNoticeForScheme("Affection"), null);
  assert.equal(themeLicenseNoticeForScheme("Unknown"), null);
  assert.equal(themeLicenseNoticeForScheme(""), null);
  assert.equal(themeLicenseNoticeForScheme("catppuccin"), null);
  assert.equal(themeLicenseNoticeForScheme("Catppuccin "), null);
});

test("#139 AppearanceSettings renders license notices from BUILTIN_THEME_LICENSE_NOTICES", () => {
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/AppearanceSettings.tsx"),
    "utf8",
  );
  assert.ok(source.includes("BUILTIN_THEME_LICENSE_NOTICES"));
  assert.ok(source.includes("themeLicenseNoticeForScheme"));
  assert.ok(source.includes('aria-label="컬러 스킴 출처 및 라이선스"'));
  assert.ok(source.includes('className="appearance-license-notice"'));
  assert.ok(source.includes('<details className="appearance-license-text">'));
  assert.ok(source.includes("<pre>{notice.licenseText}</pre>"));
  assert.ok(source.includes("notice.licenseText &&"));
  assert.ok(source.includes("notice.scheme} Apache-2.0 라이선스 전문"));
  assert.equal(source.includes("CATPPUCCIN_LICENSE_NOTICE"), false);
  assert.equal(source.includes("CATPPUCCIN_SCHEME"), false);
  assert.equal(source.includes("CATPPUCCIN_SOURCE_URL"), false);
});
