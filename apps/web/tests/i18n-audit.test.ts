import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import { ko } from "../src/i18n/catalogs/ko.ts";
import { ja } from "../src/i18n/catalogs/ja.ts";
import { zhCN } from "../src/i18n/catalogs/zh-CN.ts";
import { zhTW } from "../src/i18n/catalogs/zh-TW.ts";
import { en } from "../src/i18n/catalogs/en.ts";

const LOCALES = ["ko", "ja", "zh-CN", "zh-TW", "en"] as const;
type AuditLocale = (typeof LOCALES)[number];

const CATALOGS: Record<AuditLocale, Record<string, string>> = {
  ko,
  ja,
  "zh-CN": zhCN,
  "zh-TW": zhTW,
  en,
};

const HANGUL = /[\uac00-\ud7af]/;
const PLACEHOLDER = /\{([A-Za-z0-9_]+)\}/g;
const SRC_DIR = path.resolve(import.meta.dirname, "../src");

// Documented exclusions for the zero-residual-Korean source guard:
// - i18n/catalogs/**: the Korean source catalog and translated catalogs.
// - i18n/locales.ts: native locale name "한국어" shown in the language picker.
// - avatarModels.ts: bundled character model metadata/ko default names.
// - speechOutput.ts: legacy exported Korean constants kept for
//   backward-compatible unit tests.
const EXCLUDED_FILES = new Set([
  "i18n/locales.ts",
  "avatarModels.ts",
  "speechOutput.ts",
]);

// ServerTimezoneSection.tsx keeps legacy exported Korean default constants
// (INVALID_TIMEZONE_MESSAGE..AUTH_MESSAGE) for backward-compatible unit
// tests. Only those exported declarations are stripped before the audit so
// new hardcoded Hangul in the component JSX is still caught.
const SERVER_TIMEZONE_FILE = "ServerTimezoneSection.tsx";
const LEGACY_SERVER_TIMEZONE_CONSTANTS = [
  "INVALID_TIMEZONE_MESSAGE",
  "CONFLICT_MESSAGE",
  "LOAD_FALLBACK_MESSAGE",
  "SAVE_FALLBACK_MESSAGE",
  "NETWORK_MESSAGE",
  "AUTH_MESSAGE",
];
const LEGACY_CONSTANT_DECLARATION = new RegExp(
  `export\\s+const\\s+(?:${LEGACY_SERVER_TIMEZONE_CONSTANTS.join("|")})\\s*=\\s*[^;]*;`,
  "g",
);

function stripLegacyServerTimezoneConstants(source: string): string {
  return source.replace(LEGACY_CONSTANT_DECLARATION, (declaration) =>
    declaration.replace(/[^\n]/g, ""),
  );
}

function normalizeRelative(filePath: string): string {
  return filePath.split(path.sep).join("/");
}

function isExcluded(relativePath: string): boolean {
  const normalized = normalizeRelative(relativePath);
  return (
    normalized.startsWith("i18n/catalogs/") ||
    EXCLUDED_FILES.has(normalized)
  );
}

function listSourceFiles(directory: string): string[] {
  const files: string[] = [];
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    const fullPath = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      files.push(...listSourceFiles(fullPath));
    } else if (entry.isFile() && /\.(ts|tsx)$/.test(entry.name)) {
      files.push(fullPath);
    }
  }
  return files;
}

function stripComments(source: string): string {
  let output = "";
  let index = 0;
  let state:
    | "code"
    | "single"
    | "double"
    | "template"
    | "lineComment"
    | "blockComment" = "code";

  while (index < source.length) {
    const char = source[index];
    const next = source[index + 1];

    if (state === "code") {
      if (char === "/" && next === "/") {
        state = "lineComment";
        index += 2;
        continue;
      }
      if (char === "/" && next === "*") {
        state = "blockComment";
        index += 2;
        continue;
      }
      if (char === "'") state = "single";
      else if (char === '"') state = "double";
      else if (char === "`") state = "template";
      output += char;
      index += 1;
      continue;
    }

    if (state === "lineComment") {
      if (char === "\n") {
        state = "code";
        output += char;
      }
      index += 1;
      continue;
    }

    if (state === "blockComment") {
      if (char === "*" && next === "/") {
        state = "code";
        index += 2;
      } else {
        if (char === "\n") output += char;
        index += 1;
      }
      continue;
    }

    // String and template literal contents are preserved so Hangul inside
    // string literals is still detected.
    if (char === "\\") {
      output += char;
      if (index + 1 < source.length) output += source[index + 1];
      index += 2;
      continue;
    }
    if (state === "single" && char === "'") state = "code";
    else if (state === "double" && char === '"') state = "code";
    else if (state === "template" && char === "`") state = "code";
    else if ((state === "single" || state === "double") && char === "\n") {
      // JSX text can contain an unmatched apostrophe; do not let it swallow
      // comments on following lines.
      state = "code";
    }
    output += char;
    index += 1;
  }
  return output;
}

function placeholderSet(value: string): string[] {
  return [...value.matchAll(PLACEHOLDER)].map((match) => match[1]).sort();
}

test("all five merged catalogs share keys, trimmed values and placeholders with no Hangul outside ko", () => {
  const baseKeys = Object.keys(CATALOGS.ko).sort();
  assert.ok(baseKeys.length > 0, "ko catalog must not be empty");

  for (const locale of LOCALES) {
    const catalog = CATALOGS[locale];
    assert.deepEqual(
      Object.keys(catalog).sort(),
      baseKeys,
      `${locale} key set must match ko`,
    );
    for (const key of baseKeys) {
      const value = catalog[key];
      assert.equal(typeof value, "string", `${locale}.${key} must be a string`);
      assert.ok(value.trim().length > 0, `${locale}.${key} must not be empty`);
      assert.equal(value, value.trim(), `${locale}.${key} must be trimmed`);
      assert.deepEqual(
        placeholderSet(value),
        placeholderSet(CATALOGS.ko[key]),
        `${locale}.${key} placeholders must match ko`,
      );
      if (locale !== "ko") {
        assert.equal(
          HANGUL.test(value),
          false,
          `${locale}.${key} must not contain Hangul: ${value}`,
        );
      }
    }
  }
});

test("web source files contain no hardcoded Hangul outside documented exclusions", () => {
  const files = listSourceFiles(SRC_DIR);
  assert.ok(files.length > 0, "expected source files under apps/web/src");

  const violations: string[] = [];
  for (const file of files) {
    const relativePath = path.relative(SRC_DIR, file);
    if (isExcluded(relativePath)) continue;
    const rawSource = fs.readFileSync(file, "utf8");
    const source =
      normalizeRelative(relativePath) === SERVER_TIMEZONE_FILE
        ? stripLegacyServerTimezoneConstants(rawSource)
        : rawSource;
    const stripped = stripComments(source);
    stripped.split(/\r?\n/).forEach((line, index) => {
      if (HANGUL.test(line)) {
        violations.push(
          `${normalizeRelative(relativePath)}:${index + 1}: ${line.trim()}`,
        );
      }
    });
  }

  assert.deepEqual(
    violations,
    [],
    `unexpected hardcoded Hangul in translatable UI files:\n${violations.join("\n")}`,
  );
});
