import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

const LOCALES: readonly SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];
const HANGUL = /[\uac00-\ud7af]/;

const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const catalogModules = await Promise.all([
  vite.ssrLoadModule("/src/i18n/catalogs/ko.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/ja.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-CN.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-TW.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/en.ts"),
]);
const appearanceDomainModule = await vite.ssrLoadModule(
  "/src/i18n/catalogs/domains/appearance.ts",
);
const appearanceModule = await vite.ssrLoadModule("/src/appearance.ts");
const appearanceSettingsModule = await vite.ssrLoadModule("/src/AppearanceSettings.tsx");

const { setLocale, t: translate } = storeModule as {
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (key: string, params?: Record<string, string | number>) => string;
};

const fullCatalogs: Record<SupportedLocale, Record<string, string>> = {
  ko: (catalogModules[0] as { ko: Record<string, string> }).ko,
  ja: (catalogModules[1] as { ja: Record<string, string> }).ja,
  "zh-CN": (catalogModules[2] as { zhCN: Record<string, string> }).zhCN,
  "zh-TW": (catalogModules[3] as { zhTW: Record<string, string> }).zhTW,
  en: (catalogModules[4] as { en: Record<string, string> }).en,
};

const { appearanceCatalogs } = appearanceDomainModule as {
  appearanceCatalogs: Record<SupportedLocale, Record<string, string>>;
};

const appearance = appearanceModule as {
  CONTRAST_CHECK_DEFINITIONS: readonly { id: string; label: string }[];
  DEFAULT_APPEARANCE_V2: unknown;
  APPEARANCE_STORAGE_VERSION: number;
  APPEARANCE_STORAGE_VERSION_V2: number;
  validateCustomSkin: (
    input: unknown,
    existingSkins: readonly unknown[],
    excludeId?: string,
  ) =>
    | { ok: true }
    | {
        ok: false;
        errors: {
          scheme?: string;
          palette?: string;
          brightness?: string;
          colors?: Record<string, string>;
          form?: string;
        };
      };
  parseThemeDefinition: (
    input: unknown,
  ) =>
    | { ok: true }
    | {
        ok: false;
        errors: readonly { field: string; code: string; message: string }[];
      };
  withCustomTheme: (
    state: unknown,
    input: unknown,
    editingId?: string,
  ) =>
    | { ok: true }
    | { ok: false; errors: { form?: string } };
  pickContrast: (background: string, candidates: readonly string[]) => string;
  resolveDerivedTokenOrder: (dependencies?: Record<string, readonly string[]>) => string[];
  resolveThemeTokens: (input: unknown) =>
    | { ok: true; theme: Record<string, string> }
    | { ok: false; errors: readonly { field: string; code: string; message: string }[] };
  resolvedThemeCssVariables: (theme: unknown) => Readonly<Record<string, string>>;
  migrateAppearanceRecordToV2: (
    raw: string | null | undefined,
  ) =>
    | { ok: true }
    | { ok: false; errors: readonly { field: string; code: string; message: string }[] };
  migrateStoredAppearanceToV2: (options?: unknown) =>
    | { status: "migrated" | "unchanged"; state: unknown }
    | {
        status: "failed";
        state: unknown;
        error: { kind: "theme"; errors: readonly { message: string }[] } | { kind: "storage"; message: string };
      };
  compositeColorOver: (color: string, background: string) => string;
  contrastWarnings: (colors: Record<string, string>) => string[];
  themeContrastChecks: (
    theme: Record<string, string>,
  ) => readonly { id: string; label: string; passed: boolean; ratio: number; minimum: number; message: string }[];
  resolveSkinTheme: (skin: unknown) => Record<string, string>;
  getSkinById: (id: string) => { id: string; colors: Record<string, string> };
  themeEditorInputFromBuiltin: (id: string) => { tokens: Record<string, string> } | null;
};

const { AppearanceSettings } = appearanceSettingsModule as {
  AppearanceSettings: React.ComponentType<Record<string, never>>;
};

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

function assertNoHangul(value: string, label: string): void {
  const match = HANGUL.exec(value);
  assert.equal(
    match,
    null,
    `${label} must not contain Korean: ${
      match ? value.slice(Math.max(0, match.index - 60), match.index + 60) : ""
    }`,
  );
}

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function assertRendered(markup: string, value: string, label: string): void {
  assert.ok(
    markup.includes(escapeHtml(value)),
    `${label} must render "${value}": ${markup.slice(0, 1200)}`,
  );
}

function stripComments(source: string): string {
  return source
    .replace(/\{\/\*[\s\S]*?\*\/\}/g, "")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:])\/\/[^\n]*/g, "$1");
}

function contrastCheckKey(id: string): string {
  const suffix = id.replace(/[^a-z0-9]+([a-z0-9])/g, (_, character: string) =>
    character.toUpperCase(),
  );
  return `appearance.contrast.check.${suffix}`;
}

const VALID_PALETTE = appearance.getSkinById("Catppuccin/Latte").colors;

function validThemeInput(overrides: Record<string, unknown> = {}) {
  const tokens = appearance.themeEditorInputFromBuiltin("Catppuccin/Latte")?.tokens;
  assert.ok(tokens);
  return {
    schemaVersion: 2,
    scheme: "Example",
    palette: "Dark",
    brightness: "dark",
    tokens,
    ...overrides,
  };
}

test("appearance catalogs share keys, placeholders and no Hangul outside ko", () => {
  const baseKeys = Object.keys(appearanceCatalogs.ko).sort();
  assert.ok(baseKeys.length > 0);
  for (const key of baseKeys) {
    assert.ok(key.startsWith("appearance."), `key must be namespaced: ${key}`);
  }
  const placeholderSets = (value: string): string[] =>
    [...value.matchAll(/\{([A-Za-z0-9_]+)\}/g)].map((match) => match[1]).sort();
  for (const locale of LOCALES) {
    const catalog = appearanceCatalogs[locale];
    assert.deepEqual(Object.keys(catalog).sort(), baseKeys, `${locale} keys`);
    for (const key of baseKeys) {
      const value = catalog[key];
      assert.equal(typeof value, "string", `${locale}.${key} type`);
      assert.ok(value.trim().length > 0, `${locale}.${key} must not be empty`);
      assert.equal(value, value.trim(), `${locale}.${key} must be trimmed`);
      if (locale !== "ko") {
        assertNoHangul(value, `${locale}.${key}`);
      }
      assert.deepEqual(
        placeholderSets(value),
        placeholderSets(appearanceCatalogs.ko[key]),
        `${locale}.${key} placeholders`,
      );
    }
  }
});

test("appearance keys are wired into all locale catalogs and t()", () => {
  const keys = Object.keys(appearanceCatalogs.ko);
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    for (const key of keys) {
      const expected = appearanceCatalogs[locale][key];
      assert.equal(
        fullCatalogs[locale][key],
        expected,
        `${locale} full catalog ${key}`,
      );
      assert.equal(translate(key), expected, `${locale} t(${key})`);
      if (locale !== "ko") {
        assertNoHangul(translate(key), `${locale} t(${key})`);
      }
    }
  }
});

test("appearance contrast labels, warnings and validation messages localize at call time", () => {
  const lowContrastPalette = {
    ...VALID_PALETTE,
    text: "#ffffff",
    base: "#ffffff",
    subtext1: "#ffffff",
    mantle: "#ffffff",
    surface0: "#ffffff",
    mauve: "#ffffff",
    blue: "#ffffff",
  };
  const themeInput = appearance.themeEditorInputFromBuiltin("Catppuccin/Latte");
  assert.ok(themeInput);
  const resolvedTheme = appearance.resolveSkinTheme(
    appearance.getSkinById("Catppuccin/Latte"),
  );

  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    const storageFailure = appearance.migrateStoredAppearanceToV2({
      storage: {
        getItem() {
          throw new Error("boom");
        },
        setItem() {},
      },
    });

    // Contrast check labels on CONTRAST_CHECK_DEFINITIONS are call-time getters.
    for (const definition of appearance.CONTRAST_CHECK_DEFINITIONS) {
      const expected = translate(contrastCheckKey(definition.id));
      assert.equal(definition.label, expected, label(`definition ${definition.id}`));
      if (locale !== "ko") {
        assertNoHangul(definition.label, label(`definition ${definition.id}`));
      }
    }

    // v1 contrast warnings use localized labels and message templates.
    const v1Warnings = appearance.contrastWarnings(lowContrastPalette);
    assert.ok(v1Warnings.length > 0, label("v1 warnings"));
    for (const warning of v1Warnings) {
      assert.ok(
        appearance.CONTRAST_CHECK_DEFINITIONS.some((definition) =>
          warning.startsWith(definition.label),
        ),
        label(`v1 warning label: ${warning}`),
      );
      if (locale !== "ko") {
        assertNoHangul(warning, label("v1 warning"));
      }
    }

    // v2 contrast checks return localized labels and failure messages.
    const checks = appearance.themeContrastChecks(resolvedTheme);
    const failed = checks.filter((check) => !check.passed);
    assert.ok(failed.length > 0, label("v2 failed checks"));
    for (const check of checks) {
      assert.equal(
        check.label,
        translate(contrastCheckKey(check.id)),
        label(`check label ${check.id}`),
      );
      if (locale !== "ko") {
        assertNoHangul(check.label, label(`check label ${check.id}`));
      }
    }
    for (const check of failed) {
      const expected = translate("appearance.contrast.checkWarning", {
        label: translate(contrastCheckKey(check.id)),
        ratio: check.ratio.toFixed(2),
        minimum: check.minimum,
      });
      assert.equal(check.message, expected, label(`check message ${check.id}`));
      if (locale !== "ko") {
        assertNoHangul(check.message, label(`check message ${check.id}`));
      }
    }

    // v1 custom skin validation messages.
    const emptyName = appearance.validateCustomSkin(
      { scheme: "", palette: "", brightness: "medium", colors: {} },
      [],
    );
    assert.equal(emptyName.ok, false);
    if (!emptyName.ok) {
      assert.equal(
        emptyName.errors.scheme,
        translate("appearance.validation.nameRequired", {
          label: translate("appearance.validation.schemeLabel"),
        }),
        label("scheme required"),
      );
      assert.equal(
        emptyName.errors.palette,
        translate("appearance.validation.nameRequired", {
          label: translate("appearance.validation.paletteLabel"),
        }),
        label("palette required"),
      );
      assert.equal(
        emptyName.errors.brightness,
        translate("appearance.validation.brightness"),
        label("brightness"),
      );
      assert.equal(
        emptyName.errors.colors?.text,
        translate("appearance.validation.colorHex6"),
        label("colorHex6"),
      );
      for (const message of [
        emptyName.errors.scheme,
        emptyName.errors.palette,
        emptyName.errors.brightness,
        emptyName.errors.colors?.text,
      ]) {
        if (locale !== "ko" && message) {
          assertNoHangul(message, label("v1 validation message"));
        }
      }
    }

    const reserved = appearance.validateCustomSkin(
      { scheme: "Catppuccin", palette: "Test", brightness: "dark", colors: VALID_PALETTE },
      [],
    );
    assert.equal(reserved.ok, false);
    if (!reserved.ok) {
      assert.equal(
        reserved.errors.scheme,
        translate("appearance.validation.reservedScheme", { scheme: "Catppuccin" }),
        label("reserved scheme"),
      );
      if (locale !== "ko" && reserved.errors.scheme) {
        assertNoHangul(reserved.errors.scheme, label("reserved scheme"));
      }
    }

    const duplicate = appearance.validateCustomSkin(
      { scheme: "Test", palette: "Dup", brightness: "dark", colors: VALID_PALETTE },
      [{ id: "Test/Dup" }],
    );
    assert.equal(duplicate.ok, false);
    if (!duplicate.ok) {
      assert.equal(
        duplicate.errors.palette,
        translate("appearance.validation.duplicateSkin", { id: "Test/Dup" }),
        label("duplicate skin"),
      );
      if (locale !== "ko" && duplicate.errors.palette) {
        assertNoHangul(duplicate.errors.palette, label("duplicate skin"));
      }
    }

    // v2 theme validation messages.
    const unsupported = appearance.parseThemeDefinition({ schemaVersion: 3 });
    assert.equal(unsupported.ok, false);
    if (!unsupported.ok) {
      assert.equal(
        unsupported.errors[0]?.message,
        translate("appearance.validation.unsupportedSchema", { versions: "2" }),
        label("unsupported schema"),
      );
      if (locale !== "ko") {
        assertNoHangul(unsupported.errors[0]?.message ?? "", label("unsupported schema"));
      }
    }

    const unsafe = appearance.parseThemeDefinition(validThemeInput({ scheme: "Bad/Name" }));
    assert.equal(unsafe.ok, false);
    if (!unsafe.ok) {
      assert.equal(
        unsafe.errors[0]?.message,
        translate("appearance.validation.nameSlash", {
          label: translate("appearance.validation.schemeLabel"),
        }),
        label("scheme slash"),
      );
    }

    const badOverride = appearance.resolveThemeTokens({
      tokens: themeInput.tokens,
      overrides: { "text-subtle": "not-a-color" },
    });
    assert.equal(badOverride.ok, false);
    if (!badOverride.ok) {
      assert.equal(
        badOverride.errors[0]?.message,
        translate("appearance.validation.colorHex8"),
        label("override colorHex8"),
      );
      if (locale !== "ko") {
        assertNoHangul(badOverride.errors[0]?.message ?? "", label("override colorHex8"));
      }
    }

    const builtinEdit = appearance.withCustomTheme(
      appearance.DEFAULT_APPEARANCE_V2,
      {
        scheme: "Example",
        palette: "Dark",
        brightness: "dark",
        tokens: themeInput.tokens,
        overrides: {},
      },
      "Catppuccin/Latte",
    );
    assert.equal(builtinEdit.ok, false);
    if (!builtinEdit.ok) {
      assert.equal(
        builtinEdit.errors.form,
        translate("appearance.validation.builtinThemeEdit"),
        label("builtin theme edit"),
      );
    }

    const unsupportedRecord = appearance.migrateAppearanceRecordToV2(
      JSON.stringify({ version: 99 }),
    );
    assert.equal(unsupportedRecord.ok, false);
    if (!unsupportedRecord.ok) {
      assert.equal(
        unsupportedRecord.errors[0]?.message,
        translate("appearance.validation.unsupportedRecordVersion", {
          versions: `${appearance.APPEARANCE_STORAGE_VERSION}, ${appearance.APPEARANCE_STORAGE_VERSION_V2}`,
        }),
        label("unsupported record version"),
      );
    }

    // Thrown helper messages localize at call time.
    assert.throws(
      () => appearance.pickContrast("#000000", []),
      (error: unknown) => {
        assert.ok(error instanceof Error);
        assert.equal(
          error.message,
          translate("appearance.validation.contrastCandidatesEmpty"),
          label("pickContrast"),
        );
        if (locale !== "ko") assertNoHangul(error.message, label("pickContrast"));
        return true;
      },
    );
    assert.throws(
      () => appearance.resolveDerivedTokenOrder({ a: ["b"], b: ["a"] }),
      (error: unknown) => {
        assert.ok(error instanceof Error);
        assert.equal(
          error.message,
          translate("appearance.validation.circularDependency", { path: "a -> b -> a" }),
          label("circular dependency"),
        );
        if (locale !== "ko") assertNoHangul(error.message, label("circular dependency"));
        return true;
      },
    );
    assert.throws(
      () => appearance.compositeColorOver("#000000", "#ffffff80"),
      (error: unknown) => {
        assert.ok(error instanceof Error);
        assert.equal(
          error.message,
          translate("appearance.validation.backgroundOpaque", { color: "#ffffff80" }),
          label("background opaque"),
        );
        if (locale !== "ko") assertNoHangul(error.message, label("background opaque"));
        return true;
      },
    );

    // Storage failure messages localize at call time.
    assert.equal(storageFailure.status, "failed", label("storage failure status"));
    if (storageFailure.status === "failed" && storageFailure.error.kind === "storage") {
      assert.equal(
        storageFailure.error.message,
        `${translate("appearance.storage.readFailed")}: boom`,
        label("storage read failure"),
      );
      if (locale !== "ko") {
        assertNoHangul(storageFailure.error.message, label("storage read failure"));
      }
    } else {
      assert.fail("expected storage failure");
    }
  }

  // Switching locale changes call-time results without reloading the module.
  setLocale("en", { persistCache: false });
  const englishCheck = appearance.themeContrastChecks(resolvedTheme).find(
    (check) => !check.passed,
  );
  assert.ok(englishCheck);
  setLocale("ja", { persistCache: false });
  const japaneseCheck = appearance.themeContrastChecks(resolvedTheme).find(
    (check) => !check.passed,
  );
  assert.ok(japaneseCheck);
  assert.equal(
    japaneseCheck.message,
    translate("appearance.contrast.checkWarning", {
      label: translate(contrastCheckKey(japaneseCheck.id)),
      ratio: japaneseCheck.ratio.toFixed(2),
      minimum: japaneseCheck.minimum,
    }),
  );
  assert.notEqual(englishCheck.message, japaneseCheck.message);

  // Default ko output stays byte-identical to the pre-i18n messages.
  setLocale("ko", { persistCache: false });
  assert.equal(
    appearance.contrastWarnings(lowContrastPalette)[0]?.includes("대비가 낮습니다"),
    true,
  );
  assert.equal(
    appearance.validateCustomSkin(
      { scheme: "Catppuccin", palette: "Test", brightness: "dark", colors: VALID_PALETTE },
      [],
    ).ok,
    false,
  );
});

test("AppearanceSettings source and non-ko renders contain no hardcoded Korean", () => {
  for (const file of ["AppearanceSettings.tsx", "appearance.ts"]) {
    const source = fs.readFileSync(
      path.resolve(import.meta.dirname, "../src", file),
      "utf8",
    );
    assertNoHangul(stripComments(source), file);
  }

  const settingsSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/AppearanceSettings.tsx"),
    "utf8",
  );
  assert.ok(
    settingsSource.includes('t("appearance.dialog.addTitle")'),
    "AppearanceSettings must render the custom scheme dialog from the catalog",
  );
  assert.ok(
    settingsSource.includes('t("appearance.preview.placeholder")'),
    "AppearanceSettings must render the preview placeholder from the catalog",
  );

  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    const markup = renderToStaticMarkup(React.createElement(AppearanceSettings, {}));
    if (locale !== "ko") {
      assertNoHangul(markup, label("AppearanceSettings"));
    }
    for (const key of [
      "appearance.layout.title",
      "appearance.layout.packLegend",
      "appearance.layout.current",
      "appearance.layout.affection.description",
      "appearance.status.applied",
      "appearance.status.appliedCheck",
      "appearance.skin.title",
      "appearance.skin.addAria",
      "appearance.skin.licenseSource",
      "appearance.skin.current",
      "appearance.license.aria",
      "appearance.license.apacheSummary",
      "appearance.reset.defaults",
      "appearance.brightness.light",
    ]) {
      const value = translate(key, {
        scheme: "Tokyo Night",
      });
      assertRendered(markup, value, label(`AppearanceSettings ${key}`));
    }
  }
});
