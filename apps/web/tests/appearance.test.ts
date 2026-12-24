import assert from "node:assert/strict";
import test from "node:test";
import {
  BUILTIN_SKINS,
  CATPPUCCIN_LICENSE_NOTICE,
  CATPPUCCIN_SOURCE_URL,
  DEFAULT_LAYOUT_ID,
  DEFAULT_SKIN_ID,
  LAYOUT_IDS,
  PALETTE_COLOR_KEYS,
  colorSchemeFor,
  contrastRatio,
  contrastWarnings,
  deriveColorTokens,
  getSkinById,
  parseAppearanceRecord,
  resolveLayoutId,
  resolveSkinId,
  serializeAppearanceRecord,
} from "../src/appearance.ts";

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
  const fallback = { layout: "default", skinId: "Catppuccin/Latte" };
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
  });
  assert.deepEqual(parseAppearanceRecord(JSON.stringify({ layout: "split" })), {
    layout: "split",
    skinId: "Catppuccin/Latte",
  });
});

test("serializeAppearanceRecord round-trips a versioned layout and skin record", () => {
  const serialized = serializeAppearanceRecord({ layout: "split", skinId: "Catppuccin/Mocha" });
  const parsed = JSON.parse(serialized) as { version: number; layout: string; skin: string };
  assert.equal(parsed.version, 1);
  assert.equal(parsed.layout, "split");
  assert.equal(parsed.skin, "Catppuccin/Mocha");
  assert.deepEqual(parseAppearanceRecord(serialized), {
    layout: "split",
    skinId: "Catppuccin/Mocha",
  });
  assert.equal(
    JSON.parse(serializeAppearanceRecord({ layout: "invalid" as "default", skinId: "nope" })).layout,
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
