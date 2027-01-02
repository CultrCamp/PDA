import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

// CharacterSpeechPanel is localized separately (out of scope for #235); isolate
// CharacterSettings' own copy so the no-Hangul checks cover this component.
function stubCharacterSpeechPanel() {
  const virtualId = "\0virtual:character-speech-panel-stub";
  return {
    name: "stub-character-speech-panel",
    enforce: "pre" as const,
    resolveId(source: string, importer: string | undefined) {
      if (
        importer !== undefined &&
        importer.replaceAll("\\", "/").endsWith("/src/CharacterSettings.tsx") &&
        (source === "./CharacterSpeechPanel" ||
          source.endsWith("/CharacterSpeechPanel"))
      ) {
        return virtualId;
      }
      return null;
    },
    load(id: string) {
      if (id !== virtualId) return null;
      return [
        'import React from "react";',
        "export function CharacterSpeechPanel() {",
        '  return React.createElement("div", { "data-test-stub": "character-speech-panel" });',
        "}",
      ].join("\n");
    },
  };
}

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
  plugins: [stubCharacterSpeechPanel()],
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
const characterDomainModule = await vite.ssrLoadModule(
  "/src/i18n/catalogs/domains/character.ts",
);
const avatarModelsModule = await vite.ssrLoadModule("/src/avatarModels.ts");
const activeCharacterModule = await vite.ssrLoadModule("/src/activeCharacter.ts");
const characterSettingsModule = await vite.ssrLoadModule("/src/CharacterSettings.tsx");
const timezoneContextModule = await vite.ssrLoadModule(
  "/src/ServerTimezoneContext.tsx",
);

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

const { characterCatalogs } = characterDomainModule as {
  characterCatalogs: Record<SupportedLocale, Record<string, string>>;
};

const {
  USER_AVATAR_MODELS,
  resolveCharacterDisplayName,
} = avatarModelsModule as {
  USER_AVATAR_MODELS: readonly {
    id: string;
    name: string;
    i18n?: Partial<Record<SupportedLocale, { name?: string }>>;
  }[];
  resolveCharacterDisplayName: (
    name: string,
    options?: {
      modelId?: string | null;
      i18n?: Partial<Record<string, { name?: string } | string>> | null;
      locale?: SupportedLocale;
    },
  ) => string;
};

const { readActiveCharacter } = activeCharacterModule as {
  readActiveCharacter: (signal?: AbortSignal) => Promise<unknown>;
};

const { CharacterSettings, calibrationStatusLabel } = characterSettingsModule as {
  CharacterSettings: React.ComponentType<Record<string, never>>;
  calibrationStatusLabel: (
    status: string,
    t?: (key: string, params?: Record<string, string | number>) => string,
  ) => string;
};

const { ServerTimezoneProvider } = timezoneContextModule as {
  ServerTimezoneProvider: React.ComponentType<{
    mode: "authenticated" | "unavailable";
    initialState?: {
      status: string;
      timezone: string | null;
      version: number | null;
      error: string | null;
    };
    children: React.ReactNode;
  }>;
};

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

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

function assertRendered(markup: string, value: string, label: string): void {
  assert.ok(
    markup.includes(escapeHtml(value)),
    `${label} must render "${value}": ${markup.slice(0, 1200)}`,
  );
}

function assertKey(
  markup: string,
  key: string,
  label: string,
  params?: Record<string, string | number>,
): void {
  assertRendered(markup, translate(key, params), `${label} ${key}`);
}

// Strip comments so the no-Hangul check covers only rendered copy.
function stripComments(source: string): string {
  return source
    .replace(/\{\/\*[\s\S]*?\*\/\}/g, "")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:])\/\/[^\n]*/g, "$1");
}

function renderCharacterSettings(): string {
  return renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      {
        mode: "authenticated",
        initialState: {
          status: "ready",
          timezone: "Asia/Seoul",
          version: 1,
          error: null,
        },
      },
      React.createElement(CharacterSettings),
    ),
  );
}

function withInvalidActiveFetch() {
  const globals = globalThis as Record<string, unknown>;
  const previousFetch = globals.fetch;
  const previousDocument = globals.document;
  globals.document = { cookie: "__Host-pda-csrf=csrf-token" };
  globals.fetch = async () => ({
    ok: true,
    status: 200,
    json: async () => ({ invalid: true }),
  });
  return () => {
    if (previousFetch === undefined) delete globals.fetch;
    else globals.fetch = previousFetch;
    if (previousDocument === undefined) delete globals.document;
    else globals.document = previousDocument;
  };
}

test("character and personality catalogs share keys and placeholders and contain no Hangul outside ko", () => {
  const baseKeys = Object.keys(characterCatalogs.ko).sort();
  assert.ok(baseKeys.length > 0);
  for (const key of baseKeys) {
    assert.ok(
      key.startsWith("character.") || key.startsWith("personality."),
      `key must be namespaced: ${key}`,
    );
  }
  const placeholderSets = (value: string): string[] =>
    [...value.matchAll(/\{([A-Za-z0-9_]+)\}/g)]
      .map((match) => match[1])
      .sort();
  for (const locale of LOCALES) {
    const catalog = characterCatalogs[locale];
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
        placeholderSets(characterCatalogs.ko[key]),
        `${locale}.${key} placeholders`,
      );
    }
  }
});

test("character and personality domain keys are wired into all locale catalogs and t()", () => {
  const keys = Object.keys(characterCatalogs.ko);
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    for (const key of keys) {
      const expected = characterCatalogs[locale][key];
      assert.equal(fullCatalogs[locale][key], expected, `${locale} full catalog ${key}`);
      assert.equal(translate(key), expected, `${locale} t(${key})`);
      if (locale !== "ko") {
        assertNoHangul(translate(key), `${locale} t(${key})`);
      }
    }
  }
});

test("character UI sources contain no hardcoded Korean and keep raw content interpolation", () => {
  for (const file of ["CharacterSettings.tsx", "activeCharacter.ts"]) {
    const source = fs.readFileSync(
      path.resolve(import.meta.dirname, "../src", file),
      "utf8",
    );
    assertNoHangul(stripComments(source), file);
  }

  const settings = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/CharacterSettings.tsx"),
    "utf8",
  );
  for (const raw of [
    "tone: activeCharacter.personality.tone",
    "activeCharacter.personality.system_prompt.slice(0, 160)",
    "{detail.personality.tone}",
    '{detail.personality.system_prompt || t("character.value.unset")}',
    "value={systemPrompt}",
    "value={editSystemPrompt}",
    "value={editTone}",
    "value={tone}",
    "{item.editor}",
    '{item.reason || t("personality.history.noReason")}',
    "{item.tone}",
    "item.system_prompt.slice(0, 80)",
    'item.traits.tone_tags.join(", ")',
    "item.traits.tastes.join",
    "item.traits.habits.join",
    "{item.input_tone}",
    '{item.proposed_tone ?? t("character.value.none")}',
    "{detail.persona_id}",
    "{s.provider_key}",
  ]) {
    assert.ok(
      settings.includes(raw),
      `CharacterSettings.tsx must keep raw content interpolation: ${raw}`,
    );
  }

  const active = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/activeCharacter.ts"),
    "utf8",
  );
  assert.ok(
    active.includes('t("character.active.invalidResponse")'),
    "activeCharacter.ts must localize the invalid active response error at call time",
  );
});

test("voice style description field copy is wired in CharacterSettings across locales", () => {
  const settings = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/CharacterSettings.tsx"),
    "utf8",
  );
  for (const key of [
    "character.field.voiceStyleDescription",
    "character.placeholder.voiceStyleDescription",
    "character.button.copyVoiceStyleDescription",
    "character.button.copyVoiceStyleDescriptionAria",
    "character.feedback.voiceStyleDescriptionCopied",
    "character.error.copyFailed",
  ]) {
    assert.ok(
      settings.includes(`t("${key}")`),
      `CharacterSettings.tsx must render ${key}`,
    );
  }
  assert.equal(
    settings.split('aria-label={t("character.button.copyVoiceStyleDescriptionAria")}').length - 1,
    2,
    "both copy buttons must carry an accessible label",
  );
  for (const key of [
    "character.field.voiceStyleDescription",
    "character.placeholder.voiceStyleDescription",
    "character.button.copyVoiceStyleDescription",
    "character.button.copyVoiceStyleDescriptionAria",
    "character.feedback.voiceStyleDescriptionCopied",
    "character.error.copyFailed",
  ]) {
    for (const locale of LOCALES) {
      assert.ok(
        characterCatalogs[locale][key]?.trim().length > 0,
        `${locale}.${key} must exist`,
      );
    }
  }
});

test("resolveCharacterDisplayName prefers character-pack metadata and falls back to the existing name", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    for (const model of USER_AVATAR_MODELS) {
      const expected = model.i18n?.[locale]?.name;
      assert.ok(expected, `${locale} metadata for ${model.id}`);
      const resolved = resolveCharacterDisplayName(model.name, {
        modelId: model.id,
      });
      assert.equal(resolved, expected, `${locale} ${model.id}`);
      if (locale !== "ko") {
        assertNoHangul(resolved, `${locale} ${model.id}`);
      }
    }

    assert.equal(
      resolveCharacterDisplayName("Fallback", {
        i18n: { [locale]: { name: "Metadata name" } },
      }),
      "Metadata name",
      `${locale} object metadata`,
    );
    assert.equal(
      resolveCharacterDisplayName("Fallback", {
        i18n: { [locale]: "Metadata string" },
      }),
      "Metadata string",
      `${locale} string metadata`,
    );
    assert.equal(
      resolveCharacterDisplayName("사용자 캐릭터", {
        modelId: "custom-pack",
        locale,
      }),
      "사용자 캐릭터",
      `${locale} missing metadata fallback`,
    );
    assert.equal(
      resolveCharacterDisplayName("Fallback", { i18n: {}, locale }),
      "Fallback",
      `${locale} missing locale fallback`,
    );
    assert.equal(
      resolveCharacterDisplayName("Fallback", {
        i18n: { [locale]: { name: "   " } },
        locale,
      }),
      "Fallback",
      `${locale} blank metadata fallback`,
    );
  }

  assert.equal(
    resolveCharacterDisplayName("하나카 하루", {
      modelId: "hanaka-haru",
      locale: "en",
    }),
    "Hanaka Haru",
    "explicit locale option",
  );
});

test("resolveCharacterDisplayName preserves a custom user name on a bundled avatar", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    assert.equal(
      resolveCharacterDisplayName("Alice", {
        modelId: "hanaka-haru",
        locale,
      }),
      "Alice",
      `${locale} custom name on bundled avatar`,
    );
    assert.equal(
      resolveCharacterDisplayName("  Alice  ", {
        modelId: "hanaka-haru",
        locale,
      }),
      "  Alice  ",
      `${locale} custom name whitespace preserved`,
    );
    assert.equal(
      resolveCharacterDisplayName("Alice", {
        modelId: "hanaka-haru",
        i18n: { [locale]: { name: "Explicit name" } },
        locale,
      }),
      "Explicit name",
      `${locale} explicit i18n wins over bundled pack`,
    );
  }
  assert.equal(
    resolveCharacterDisplayName("Hanaka Haru", {
      modelId: "hanaka-haru",
      locale: "ja",
    }),
    "ハナカ ハル",
    "bundled pack i18n name is replaced by the current locale",
  );
  assert.equal(
    resolveCharacterDisplayName("   ", {
      modelId: "hanaka-haru",
      locale: "en",
    }),
    "Hanaka Haru",
    "blank name uses the bundled pack localized name",
  );
});

test("calibration status labels and active character errors localize at call time", async () => {
  const statusKeys: Record<string, string> = {
    applied: "personality.calibration.status.applied",
    succeeded: "personality.calibration.status.succeeded",
    failed: "personality.calibration.status.failed",
    error: "personality.calibration.status.failed",
    pending: "personality.calibration.status.running",
    running: "personality.calibration.status.running",
    other: "personality.calibration.status.processed",
  };
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    for (const [status, key] of Object.entries(statusKeys)) {
      const value = calibrationStatusLabel(status);
      assert.equal(value, translate(key), label(`calibration ${status}`));
      if (locale !== "ko") {
        assertNoHangul(value, label(`calibration ${status}`));
      }
    }

    const restore = withInvalidActiveFetch();
    try {
      await assert.rejects(
        () => readActiveCharacter(),
        (error: unknown) => {
          assert.ok(error instanceof Error, label("active error type"));
          assert.equal(
            error.message,
            translate("character.active.invalidResponse"),
            label("active error message"),
          );
          if (locale !== "ko") {
            assertNoHangul(error.message, label("active error message"));
          }
          return true;
        },
      );
    } finally {
      restore();
    }
  }
});

test("CharacterSettings renders localized copy in all five languages with no Hangul outside ko", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    const markup = renderCharacterSettings();
    for (const key of [
      "character.title",
      "character.create.open",
      "character.refresh",
      "character.active.title",
      "character.active.empty",
      "character.motion.title",
      "character.motion.reducedOff",
      "character.motion.note",
      "character.expression.title",
      "character.expression.intensity",
      "character.expression.note",
      "character.memory.sharedTitle",
    ]) {
      assertKey(markup, key, label("CharacterSettings"));
    }
    if (locale === "ko") {
      assert.ok(markup.includes("캐릭터"));
    } else {
      assertNoHangul(markup, label("CharacterSettings"));
    }
  }
});
