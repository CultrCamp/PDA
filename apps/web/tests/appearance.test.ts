import assert from "node:assert/strict";
import test from "node:test";
import {
  BUILTIN_SKINS,
  CATPPUCCIN_LICENSE_NOTICE,
  CATPPUCCIN_SOURCE_URL,
  DEFAULT_LAYOUT_ID,
  DEFAULT_SKIN_ID,
  LAYOUT_IDS,
  MAX_SKIN_NAME_LENGTH,
  PALETTE_COLOR_KEYS,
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
  validateCustomSkin,
  withCustomSkin,
  withoutCustomSkin,
  writeStoredAppearance,
} from "../src/appearance.ts";
import type { AppearanceState, CustomSkinInput } from "../src/appearance.ts";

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
});

test("parseAppearanceRecord falls back to default for missing, corrupted, or unknown records", () => {
  const fallback = { layout: "default", skinId: "Catppuccin/Latte", customSkins: [] };
  assert.deepEqual(parseAppearanceRecord(null), fallback);
  assert.deepEqual(parseAppearanceRecord(undefined), fallback);
  assert.deepEqual(parseAppearanceRecord(""), fallback);
  assert.deepEqual(parseAppearanceRecord("{not json"), fallback);
  assert.deepEqual(parseAppearanceRecord("null"), fallback);
  assert.deepEqual(parseAppearanceRecord("[]"), fallback);
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "removed-layout" })), fallback);
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "topbar" })), {
    layout: "topbar",
    skinId: "Catppuccin/Latte",
    customSkins: [],
  });
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "split" })), {
    layout: "split",
    skinId: "Catppuccin/Latte",
    customSkins: [],
  });
});

test("serializeAppearanceRecord round-trips a versioned layout and skin record", () => {
  const serialized = serializeAppearanceRecord({
    layout: "split",
    skinId: "Catppuccin/Mocha",
    customSkins: [],
  });
  const parsed = JSON.parse(serialized) as { version: number; layout: string; skin: string };
  assert.equal(parsed.version, 1);
  assert.equal(parsed.layout, "split");
  assert.equal(parsed.skin, "Catppuccin/Mocha");
  assert.deepEqual(parseAppearanceRecord(serialized), {
    layout: "split",
    skinId: "Catppuccin/Mocha",
    customSkins: [],
  });
  assert.equal(
    JSON.parse(
      serializeAppearanceRecord({ layout: "invalid" as "default", skinId: "nope", customSkins: [] }),
    ).layout,
    "default",
  );
});

test("built-in Catppuccin palettes expose canonical names and all 26 colors", () => {
  assert.deepEqual(
    BUILTIN_SKINS.map((skin) => skin.id),
    [
      "Catppuccin/Latte",
      "Catppuccin/Frappé",
      "Catppuccin/Macchiato",
      "Catppuccin/Mocha",
    ],
  );
  for (const skin of BUILTIN_SKINS) {
    assert.equal(skin.scheme, "Catppuccin");
    assert.equal(skin.builtin, true);
    assert.deepEqual(Object.keys(skin.colors), [...PALETTE_COLOR_KEYS]);
    for (const value of Object.values(skin.colors)) {
      assert.match(value, /^#[0-9a-f]{6}$/);
    }
  }
  assert.equal(BUILTIN_SKINS[0].colors.base, "#eff1f5");
  assert.equal(BUILTIN_SKINS[3].colors.base, "#1e1e2e");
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
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "topbar", skin: "Catppuccin/Unknown" })), {
    layout: "topbar",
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

  assert.equal(colorSchemeFor("light"), "light");
  assert.equal(colorSchemeFor("dark"), "dark");
  assert.equal(getSkinById("Catppuccin/Latte").brightness, "light");
  for (const id of ["Catppuccin/Frappé", "Catppuccin/Macchiato", "Catppuccin/Mocha"]) {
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
  assert.equal(parsed.layout, "split");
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
    layout: "default",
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
      layout: "split",
      skinId: "MyScheme/Dawn",
      customSkins: [],
    });
    assert.equal(stored.layout, "split");
    assert.equal(stored.skinId, DEFAULT_SKIN_ID);
    assert.equal(readStoredAppearance().layout, "split");
  } finally {
    clearAppearanceMemory();
    (globalThis as { window?: unknown }).window = previousWindow;
  }
});
