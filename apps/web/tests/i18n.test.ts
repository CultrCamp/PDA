import assert from "node:assert/strict";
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

const i18nModule = await vite.ssrLoadModule("/src/i18n/index.ts");
const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const formatModule = await vite.ssrLoadModule("/src/i18n/format.ts");

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";
type LocaleOption = { readonly value: SupportedLocale; readonly label: string };

const {
  SUPPORTED_LOCALES,
  DEFAULT_LOCALE,
  LOCALE_OPTIONS,
  isSupportedLocale,
  resolveBrowserLocale,
} = i18nModule as {
  SUPPORTED_LOCALES: readonly SupportedLocale[];
  DEFAULT_LOCALE: SupportedLocale;
  LOCALE_OPTIONS: readonly LocaleOption[];
  isSupportedLocale: (value: unknown) => value is SupportedLocale;
  resolveBrowserLocale: (languages?: readonly string[]) => SupportedLocale;
};

const { getLocale, setLocale, subscribeLocale, t, useI18n } = storeModule as {
  getLocale: () => SupportedLocale;
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  subscribeLocale: (listener: () => void) => () => void;
  t: (
    key: string,
    params?: Record<string, string | number>,
    locale?: SupportedLocale,
  ) => string;
  useI18n: () => {
    locale: SupportedLocale;
    t: (key: string, params?: Record<string, string | number>) => string;
    formatDate: (value: unknown, options?: unknown) => string;
    formatTime: (value: unknown, options?: unknown) => string;
    formatDateTime: (value: unknown, options?: unknown) => string;
    formatNumber: (value: number, options?: Record<string, unknown>) => string;
    formatPercent: (value: number, options?: Record<string, unknown>) => string;
  };
};

const {
  formatDate,
  formatTime,
  formatDateTime,
  formatNumber,
  formatPercent,
} = formatModule as {
  formatDate: (value: unknown, options?: unknown) => string;
  formatTime: (value: unknown, options?: unknown) => string;
  formatDateTime: (value: unknown, options?: unknown) => string;
  formatNumber: (value: number, options?: Record<string, unknown>) => string;
  formatPercent: (value: number, options?: Record<string, unknown>) => string;
};

const catalogModules = await Promise.all([
  vite.ssrLoadModule("/src/i18n/catalogs/ko.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/ja.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-CN.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-TW.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/en.ts"),
]);

const catalogs: Record<SupportedLocale, Record<string, string>> = {
  ko: (catalogModules[0] as { ko: Record<string, string> }).ko,
  ja: (catalogModules[1] as { ja: Record<string, string> }).ja,
  "zh-CN": (catalogModules[2] as { zhCN: Record<string, string> }).zhCN,
  "zh-TW": (catalogModules[3] as { zhTW: Record<string, string> }).zhTW,
  en: (catalogModules[4] as { en: Record<string, string> }).en,
};

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

function stubDocument(lang = ""): {
  documentElement: { lang: string };
  restore: () => void;
} {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "document");
  const documentElement = { lang };
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    writable: true,
    value: { documentElement },
  });
  return {
    documentElement,
    restore: () => {
      if (descriptor) {
        Object.defineProperty(globalThis, "document", descriptor);
      } else {
        delete (globalThis as { document?: unknown }).document;
      }
    },
  };
}

test("SUPPORTED_LOCALES and LOCALE_OPTIONS expose the five supported locales with native names", () => {
  assert.deepEqual([...SUPPORTED_LOCALES], ["ko", "ja", "zh-CN", "zh-TW", "en"]);
  assert.equal(DEFAULT_LOCALE, "ko");
  assert.deepEqual(
    LOCALE_OPTIONS.map((option) => [option.value, option.label]),
    [
      ["ko", "한국어"],
      ["ja", "日本語"],
      ["zh-CN", "简体中文"],
      ["zh-TW", "繁體中文"],
      ["en", "English"],
    ],
  );
  assert.equal(isSupportedLocale("zh-TW"), true);
  assert.equal(isSupportedLocale("en"), true);
  assert.equal(isSupportedLocale("fr"), false);
  assert.equal(isSupportedLocale(""), false);
  assert.equal(isSupportedLocale(null), false);
});

test("resolveBrowserLocale maps traditional Chinese variants to zh-TW", () => {
  for (const tag of [
    "zh-Hant",
    "zh-Hant-TW",
    "zh-Hant-HK",
    "zh-TW",
    "zh-HK",
    "zh-MO",
    "zh_tw",
    "ZH-HANT",
  ]) {
    assert.equal(resolveBrowserLocale([tag]), "zh-TW", tag);
  }
});

test("resolveBrowserLocale maps simplified Chinese variants and bare zh to zh-CN", () => {
  for (const tag of ["zh-Hans", "zh-Hans-CN", "zh-CN", "zh-SG", "zh", "zh_cn"]) {
    assert.equal(resolveBrowserLocale([tag]), "zh-CN", tag);
  }
});

test("resolveBrowserLocale maps ja, en, ko and falls back to ko", () => {
  for (const tag of ["ja", "ja-JP", "JA-jp"]) {
    assert.equal(resolveBrowserLocale([tag]), "ja", tag);
  }
  for (const tag of ["en", "en-US", "EN-gb"]) {
    assert.equal(resolveBrowserLocale([tag]), "en", tag);
  }
  for (const tag of ["ko", "ko-KR"]) {
    assert.equal(resolveBrowserLocale([tag]), "ko", tag);
  }
  for (const languages of [
    [],
    [""],
    ["   "],
    ["fr-FR"],
    ["de-DE", "fr-FR"],
    ["zh-XX"],
  ]) {
    assert.equal(resolveBrowserLocale(languages), "ko", JSON.stringify(languages));
  }
});

test("resolveBrowserLocale honors the browser language priority order", () => {
  assert.equal(resolveBrowserLocale(["fr-FR", "ja-JP", "en-US"]), "ja");
  assert.equal(resolveBrowserLocale(["en-US", "ja-JP"]), "en");
  assert.equal(resolveBrowserLocale(["zh-HK", "zh-CN"]), "zh-TW");
  assert.equal(resolveBrowserLocale(["fr", "zh-SG"]), "zh-CN");
  assert.equal(resolveBrowserLocale(["de-DE", "en-GB", "ko-KR"]), "en");
});

test("all five catalogs share identical keys, trimmed non-empty values and placeholders", () => {
  const baseKeys = Object.keys(catalogs.ko).sort();
  assert.ok(baseKeys.length > 0);
  for (const key of baseKeys) {
    assert.ok(
      key.startsWith("server.locale.") ||
        key.startsWith("server.settings.") ||
        key.startsWith("common."),
      `key must be feature-namespaced: ${key}`,
    );
  }
  for (const locale of SUPPORTED_LOCALES) {
    const catalog = catalogs[locale];
    assert.deepEqual(Object.keys(catalog).sort(), baseKeys, `${locale} keys`);
    for (const key of baseKeys) {
      const value = catalog[key];
      assert.equal(typeof value, "string", `${locale}.${key} type`);
      assert.ok(value.trim().length > 0, `${locale}.${key} must not be empty`);
      assert.equal(value, value.trim(), `${locale}.${key} must be trimmed`);
    }
  }
  const placeholderSets = (value: string): string[] =>
    [...value.matchAll(/\{([A-Za-z0-9_]+)\}/g)]
      .map((match) => match[1])
      .sort();
  for (const key of baseKeys) {
    const expected = placeholderSets(catalogs.ko[key]);
    for (const locale of SUPPORTED_LOCALES) {
      assert.deepEqual(
        placeholderSets(catalogs[locale][key]),
        expected,
        `${locale}.${key} placeholders`,
      );
    }
  }
});

test("t interpolates named parameters and supports an explicit locale", () => {
  setLocale("ko", { persistCache: false });
  assert.equal(
    t("server.locale.current", { language: "한국어" }),
    "현재 언어: 한국어",
  );
  assert.equal(
    t("server.locale.current", { language: "日本語" }, "ja"),
    "現在の言語: 日本語",
  );
  assert.equal(
    t("server.locale.current", { language: "English" }, "en"),
    "Current language: English",
  );
  assert.equal(
    t("server.locale.current", { language: "繁體中文" }, "zh-TW"),
    "目前語言：繁體中文",
  );
  assert.equal(
    t("server.locale.current", { language: "简体中文" }, "zh-CN"),
    "当前语言：简体中文",
  );
  assert.equal(t("server.locale.current", {}), "현재 언어: {language}");
});

test("setLocale updates the store, html lang and notifies subscribers", () => {
  const doc = stubDocument("ko");
  try {
    setLocale("ko", { persistCache: false });
    const events: string[] = [];
    const unsubscribe = subscribeLocale(() => events.push(getLocale()));
    assert.equal(setLocale("ja", { persistCache: false }), "ja");
    assert.equal(getLocale(), "ja");
    assert.equal(doc.documentElement.lang, "ja");
    assert.deepEqual(events, ["ja"]);
    setLocale("ja", { persistCache: false });
    assert.deepEqual(events, ["ja"]);
    unsubscribe();
    setLocale("en", { persistCache: false });
    assert.equal(doc.documentElement.lang, "en");
    assert.deepEqual(events, ["ja"]);
  } finally {
    doc.restore();
  }
});

test("useI18n returns the current locale, translator and formatters", () => {
  setLocale("en", { persistCache: false });
  function Probe() {
    const i18n = useI18n();
    return React.createElement(
      "span",
      null,
      `${i18n.locale}|${i18n.t("server.locale.title")}|${i18n.formatNumber(1234)}|${i18n.formatPercent(0.25)}`,
    );
  }
  const markup = renderToStaticMarkup(React.createElement(Probe));
  const expectedPercent = new Intl.NumberFormat("en-US", { style: "percent" }).format(0.25);
  assert.equal(markup, `<span>en|UI language|1,234|${expectedPercent}</span>`);
});

test("Intl formatters use the current locale and preserve an explicit timezone", () => {
  setLocale("ja", { persistCache: false });
  const instant = "2026-06-15T18:30:00Z";
  const date = new Date(instant);

  assert.equal(
    formatDateTime(instant, { timeZone: "Asia/Seoul" }),
    new Intl.DateTimeFormat("ja-JP", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "Asia/Seoul",
    }).format(date),
  );
  assert.equal(
    formatDateTime(instant, "Asia/Seoul"),
    new Intl.DateTimeFormat("ja-JP", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "Asia/Seoul",
    }).format(date),
  );
  assert.equal(
    formatDate(instant, { timeZone: "Asia/Seoul" }),
    new Intl.DateTimeFormat("ja-JP", {
      dateStyle: "medium",
      timeZone: "Asia/Seoul",
    }).format(date),
  );
  assert.equal(
    formatTime(instant, { timeZone: "Asia/Seoul" }),
    new Intl.DateTimeFormat("ja-JP", {
      hour: "2-digit",
      minute: "2-digit",
      timeZone: "Asia/Seoul",
    }).format(date),
  );
  assert.notEqual(
    formatDateTime(instant, { timeZone: "Asia/Seoul" }),
    formatDateTime(instant, { timeZone: "America/New_York" }),
  );
  assert.equal(formatDate(null), "-");
  assert.equal(formatDateTime("not-a-date"), "-");
  assert.equal(formatTime(instant, { timeZone: "Mars/Phobos" }), "-");

  assert.equal(
    formatNumber(1234567.89),
    new Intl.NumberFormat("ja-JP").format(1234567.89),
  );
  assert.equal(
    formatPercent(0.25),
    new Intl.NumberFormat("ja-JP", { style: "percent" }).format(0.25),
  );
  assert.equal(
    formatNumber(1234, { locale: "en" }),
    new Intl.NumberFormat("en-US").format(1234),
  );
});
