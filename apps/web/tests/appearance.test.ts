import assert from "node:assert/strict";
import test from "node:test";
import {
  APPEARANCE_STORAGE_VERSION,
  BUILTIN_SKINS,
  CATPPUCCIN_LICENSE_NOTICE,
  CATPPUCCIN_SOURCE_URL,
  COMPOSITE_TOKEN_KEYS,
  DEFAULT_LAYOUT_ID,
  DEFAULT_SKIN_ID,
  DERIVED_COLOR_TOKEN_KEYS,
  DERIVED_TOKEN_KEYS,
  LAYOUT_IDS,
  LEGACY_THEME_SCHEMA_VERSIONS,
  MAX_SKIN_NAME_LENGTH,
  OPAQUE_TOKEN_KEYS,
  OVERRIDABLE_TOKEN_KEYS,
  PALETTE_COLOR_KEYS,
  PROTOTYPE_POLLUTION_KEYS,
  REQUIRED_TOKEN_KEYS,
  SEMANTIC_TOKEN_KEYS,
  SUPPORTED_THEME_SCHEMA_VERSIONS,
  THEME_SCHEMA_POLICY,
  THEME_SCHEMA_VERSION,
  TOKEN_CSS_VAR_NAMES,
  TOKEN_CSS_VAR_PREFIX,
  clearAppearanceMemory,
  colorSchemeFor,
  contrastRatio,
  contrastWarnings,
  deriveColorTokens,
  getSkinById,
  parseAppearanceRecord,
  parseCustomSkins,
  readStoredAppearance,
  resolveLayoutId,
  resolveSkinId,
  serializeAppearanceRecord,
  tokenCssVarName,
  validateCustomSkin,
  withCustomSkin,
  withoutCustomSkin,
  writeStoredAppearance,
} from "../src/appearance.ts";
import type {
  AppearanceState,
  CustomSkinInput,
  SemanticTokenKey,
  ThemeDefinition,
  ThemeSchemaVersionKind,
  ThemeSourceMetadata,
  ThemeTokenOverrides,
} from "../src/appearance.ts";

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
