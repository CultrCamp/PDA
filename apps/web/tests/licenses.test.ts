import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { APACHE_2_0_LICENSE_TEXT } from "../src/themeLicenses.ts";
import {
  BUILTIN_THEME_LICENSE_NOTICES,
  BUILTIN_THEME_PRESETS,
  TOKYO_NIGHT_ATTRIBUTION,
} from "../src/appearance.ts";
import type { BuiltinThemeLicenseNotice } from "../src/appearance.ts";
import {
  LICENSE_CATEGORY_LABELS,
  LICENSE_CATEGORY_ORDER,
  LICENSE_MANIFEST,
  validateLicenseManifest,
} from "../src/licenses/manifest.ts";
import {
  COLOR_SCHEME_ENTRIES,
  colorSchemeEntryForNotice,
} from "../src/licenses/entries/colorSchemes.ts";
import { BUNDLED_CHARACTER_ENTRIES } from "../src/licenses/entries/bundledCharacters.ts";
import { UPSTREAM_ENTRIES } from "../src/licenses/entries/upstream.ts";
import { LICENSE_SOURCE_URL_ALLOWLIST } from "../src/licenses/validation.ts";
import type {
  LicenseCategory,
  LicenseEntry,
  LicenseManifest,
  LicenseValidationResult,
} from "../src/licenses/manifest.ts";

const webRoot = path.resolve(import.meta.dirname, "..");
const repoRoot = path.resolve(webRoot, "..", "..");
const adapterRoot = path.join(repoRoot, "packages", "live2d-adapter");
const licenseDir = path.join(webRoot, "src", "licenses");
const textsDir = path.join(licenseDir, "texts");

interface PackageJson {
  version?: string;
  dependencies?: Record<string, string>;
  devDependencies?: Record<string, string>;
  repository?: string | { url?: string };
}

interface LockPackage {
  version?: string;
  license?: string;
  dev?: boolean;
  dependencies?: Record<string, string>;
  optionalDependencies?: Record<string, string>;
}

interface LockFile {
  packages: Record<string, LockPackage>;
}

interface MutableEntry {
  [key: string]: unknown;
}

interface MutableManifest {
  schemaVersion: unknown;
  updatedAt: unknown;
  entries: MutableEntry[];
  excluded: MutableEntry[];
}

interface MutableLicenseEntry {
  id: string;
  category: LicenseCategory;
  name: string;
  version: string;
  license: string;
  copyright: string;
  licenseTextId: string;
  sourceUrl?: string;
  notes?: string;
}

interface MutableLicenseExclusion {
  id: string;
  name: string;
  reason: string;
}

function readJson<T>(filePath: string): T {
  return JSON.parse(fs.readFileSync(filePath, "utf8")) as T;
}

function walkTextFiles(dir: string): string[] {
  if (!fs.existsSync(dir)) return [];
  const files: string[] = [];
  const entries = fs
    .readdirSync(dir, { withFileTypes: true })
    .sort((left, right) =>
      left.name < right.name ? -1 : left.name > right.name ? 1 : 0,
    );
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      files.push(...walkTextFiles(fullPath));
    } else if (entry.isFile() && entry.name.endsWith(".txt")) {
      files.push(fullPath);
    }
  }
  return files;
}

function readLicenseTexts(): Record<string, string> {
  const result: Record<string, string> = {};
  for (const file of walkTextFiles(textsDir)) {
    const id = path.basename(file, ".txt");
    if (Object.hasOwn(result, id)) {
      throw new Error(`duplicate license text id "${id}"`);
    }
    result[id] = fs.readFileSync(file, "utf8");
  }
  return result;
}

function productionClosure(
  lock: LockFile,
  rootDependencies: Record<string, string> | undefined,
  skip: readonly string[],
): Map<string, LockPackage> {
  const closure = new Map<string, LockPackage>();
  const skipped = new Set(skip);
  const visit = (name: string) => {
    if (skipped.has(name) || closure.has(name)) {
      return;
    }
    const pkg = lock.packages[`node_modules/${name}`];
    assert.ok(pkg, `lockfile is missing production dependency ${name}`);
    assert.notEqual(pkg.dev, true, `${name} must not be a dev dependency`);
    assert.ok(pkg.version, `${name} must have a locked version`);
    closure.set(name, pkg);
    for (const dependency of Object.keys(pkg.dependencies ?? {})) {
      visit(dependency);
    }
    for (const dependency of Object.keys(pkg.optionalDependencies ?? {})) {
      visit(dependency);
    }
  };
  for (const dependency of Object.keys(rootDependencies ?? {})) {
    visit(dependency);
  }
  return closure;
}

function normalizeRepositoryUrl(
  repository: PackageJson["repository"],
): string | undefined {
  const raw =
    typeof repository === "string" ? repository : repository?.url;
  if (!raw) {
    return undefined;
  }
  let url = raw.trim().replace(/^git\+/, "");
  if (url.startsWith("git://")) {
    url = `https://${url.slice("git://".length)}`;
  } else if (url.startsWith("ssh://git@")) {
    url = `https://${url.slice("ssh://git@".length)}`;
  } else if (url.startsWith("git@github.com:")) {
    url = `https://github.com/${url.slice("git@github.com:".length)}`;
  } else if (/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(url)) {
    url = `https://github.com/${url}`;
  }
  return url
    .replace(/\.git$/, "")
    .replace(/\/(?:tree|blob)\/.*$/, "")
    .replace(/\/+$/, "");
}

// --- Minimal deterministic TOML parser for uv.lock -------------------------
// uv.lock is a TOML document using tables, arrays of tables, inline tables,
// arrays, basic/literal strings, numbers, and booleans. This parser covers
// that subset without external dependencies so coverage tests stay offline.

type TomlValue = string | number | boolean | TomlValue[] | TomlTable;

interface TomlTable {
  [key: string]: TomlValue;
}

interface TomlParserState {
  source: string;
  index: number;
}

function isTomlTable(value: unknown): value is TomlTable {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function tomlError(state: TomlParserState, message: string): never {
  throw new Error(`uv.lock TOML: ${message} at offset ${state.index}`);
}

function tomlSkipInlineSpaces(state: TomlParserState): void {
  while (
    state.index < state.source.length &&
    (state.source[state.index] === " " || state.source[state.index] === "\t")
  ) {
    state.index += 1;
  }
}

function tomlSkipWhitespaceAndComments(state: TomlParserState): void {
  while (state.index < state.source.length) {
    const ch = state.source[state.index];
    if (ch === " " || ch === "\t" || ch === "\r" || ch === "\n") {
      state.index += 1;
      continue;
    }
    if (ch === "#") {
      while (
        state.index < state.source.length &&
        state.source[state.index] !== "\n"
      ) {
        state.index += 1;
      }
      continue;
    }
    break;
  }
}

function tomlExpect(state: TomlParserState, literal: string): void {
  if (!state.source.startsWith(literal, state.index)) {
    tomlError(state, `expected "${literal}"`);
  }
  state.index += literal.length;
}

function tomlExpectEndOfLine(state: TomlParserState): void {
  tomlSkipInlineSpaces(state);
  if (state.source[state.index] === "#") {
    while (
      state.index < state.source.length &&
      state.source[state.index] !== "\n"
    ) {
      state.index += 1;
    }
  }
  if (state.index >= state.source.length) return;
  if (state.source[state.index] === "\r") {
    state.index += 1;
    if (state.source[state.index] === "\n") state.index += 1;
    return;
  }
  if (state.source[state.index] === "\n") {
    state.index += 1;
    return;
  }
  tomlError(state, "expected end of line");
}

function tomlReadHexDigits(state: TomlParserState, count: number): string {
  const digits = state.source.slice(state.index, state.index + count);
  if (digits.length !== count || !/^[0-9A-Fa-f]+$/.test(digits)) {
    tomlError(state, `expected ${count} hexadecimal digits`);
  }
  state.index += count;
  return digits;
}

function tomlParseEscape(state: TomlParserState): string {
  if (state.index >= state.source.length) {
    tomlError(state, "unterminated escape sequence");
  }
  const esc = state.source[state.index];
  state.index += 1;
  switch (esc) {
    case "b":
      return "\b";
    case "t":
      return "\t";
    case "n":
      return "\n";
    case "f":
      return "\f";
    case "r":
      return "\r";
    case '"':
      return '"';
    case "\\":
      return "\\";
    case "u": {
      const digits = tomlReadHexDigits(state, 4);
      return String.fromCodePoint(Number.parseInt(digits, 16));
    }
    case "U": {
      const digits = tomlReadHexDigits(state, 8);
      return String.fromCodePoint(Number.parseInt(digits, 16));
    }
    default:
      tomlError(state, `unsupported escape sequence "\\${esc}"`);
  }
}

function tomlParseString(state: TomlParserState): string {
  const quote = state.source[state.index];
  if (quote !== '"' && quote !== "'") {
    tomlError(state, "expected string");
  }
  const delimiter = quote.repeat(3);
  const multiline = state.source.startsWith(delimiter, state.index);
  if (multiline) {
    state.index += 3;
    if (state.source.startsWith("\r\n", state.index)) {
      state.index += 2;
    } else if (state.source[state.index] === "\n") {
      state.index += 1;
    }
    let result = "";
    while (state.index < state.source.length) {
      if (state.source.startsWith(delimiter, state.index)) {
        state.index += 3;
        return result;
      }
      const ch = state.source[state.index];
      if (quote === '"' && ch === "\\") {
        state.index += 1;
        if (
          state.source[state.index] === "\n" ||
          state.source[state.index] === "\r"
        ) {
          while (
            state.index < state.source.length &&
            /[ \t\r\n]/.test(state.source[state.index])
          ) {
            state.index += 1;
          }
          continue;
        }
        result += tomlParseEscape(state);
        continue;
      }
      result += ch;
      state.index += 1;
    }
    tomlError(state, "unterminated multiline string");
  }
  state.index += 1;
  let result = "";
  while (state.index < state.source.length) {
    const ch = state.source[state.index];
    if (ch === quote) {
      state.index += 1;
      return result;
    }
    if (ch === "\n" || ch === "\r") {
      tomlError(state, "newline in single-line string");
    }
    if (quote === '"' && ch === "\\") {
      state.index += 1;
      result += tomlParseEscape(state);
      continue;
    }
    result += ch;
    state.index += 1;
  }
  tomlError(state, "unterminated string");
}

function tomlParseKeySegment(state: TomlParserState): string {
  tomlSkipInlineSpaces(state);
  const ch = state.source[state.index];
  if (ch === '"' || ch === "'") {
    return tomlParseString(state);
  }
  const start = state.index;
  while (
    state.index < state.source.length &&
    /[A-Za-z0-9_-]/.test(state.source[state.index])
  ) {
    state.index += 1;
  }
  if (state.index === start) {
    tomlError(state, "expected key");
  }
  return state.source.slice(start, state.index);
}

function tomlParseKeyPath(state: TomlParserState): string[] {
  const path: string[] = [tomlParseKeySegment(state)];
  while (true) {
    tomlSkipInlineSpaces(state);
    if (state.source[state.index] !== ".") break;
    state.index += 1;
    path.push(tomlParseKeySegment(state));
  }
  return path;
}

function tomlParseBareValue(state: TomlParserState): TomlValue {
  const start = state.index;
  while (
    state.index < state.source.length &&
    !/[\s,\]}#]/.test(state.source[state.index])
  ) {
    state.index += 1;
  }
  if (state.index === start) {
    tomlError(state, "expected value");
  }
  const token = state.source.slice(start, state.index);
  if (token === "true") return true;
  if (token === "false") return false;
  const normalized = token.replaceAll("_", "");
  if (/^[+-]?\d+$/.test(normalized)) return Number(normalized);
  if (
    /^[+-]?(?:\d+)?\.\d+(?:[eE][+-]?\d+)?$/.test(normalized) ||
    /^[+-]?\d+[eE][+-]?\d+$/.test(normalized)
  ) {
    return Number(normalized);
  }
  tomlError(state, `unsupported bare value "${token}"`);
}

function tomlParseArray(state: TomlParserState): TomlValue[] {
  tomlExpect(state, "[");
  const values: TomlValue[] = [];
  while (true) {
    tomlSkipWhitespaceAndComments(state);
    if (state.source[state.index] === "]") {
      state.index += 1;
      return values;
    }
    values.push(tomlParseValue(state));
    tomlSkipWhitespaceAndComments(state);
    const ch = state.source[state.index];
    if (ch === ",") {
      state.index += 1;
      continue;
    }
    if (ch === "]") {
      state.index += 1;
      return values;
    }
    tomlError(state, "expected ',' or ']' in array");
  }
}

function tomlParseInlineTable(state: TomlParserState): TomlTable {
  tomlExpect(state, "{");
  const table: TomlTable = {};
  while (true) {
    tomlSkipWhitespaceAndComments(state);
    if (state.source[state.index] === "}") {
      state.index += 1;
      return table;
    }
    const path = tomlParseKeyPath(state);
    tomlSkipInlineSpaces(state);
    tomlExpect(state, "=");
    const value = tomlParseValue(state);
    tomlAssign(table, path, value);
    tomlSkipWhitespaceAndComments(state);
    const ch = state.source[state.index];
    if (ch === ",") {
      state.index += 1;
      continue;
    }
    if (ch === "}") {
      state.index += 1;
      return table;
    }
    tomlError(state, "expected ',' or '}' in inline table");
  }
}

function tomlParseValue(state: TomlParserState): TomlValue {
  tomlSkipWhitespaceAndComments(state);
  const ch = state.source[state.index];
  if (ch === '"' || ch === "'") return tomlParseString(state);
  if (ch === "[") return tomlParseArray(state);
  if (ch === "{") return tomlParseInlineTable(state);
  return tomlParseBareValue(state);
}

function tomlAssign(table: TomlTable, path: readonly string[], value: TomlValue): void {
  let node = table;
  for (let index = 0; index < path.length - 1; index += 1) {
    const key = path[index];
    const next = node[key];
    if (isTomlTable(next)) {
      node = next;
    } else if (next === undefined) {
      const created: TomlTable = {};
      node[key] = created;
      node = created;
    } else {
      throw new Error(`uv.lock TOML: key "${key}" is not a table`);
    }
  }
  const last = path[path.length - 1];
  if (Object.hasOwn(node, last)) {
    throw new Error(`uv.lock TOML: duplicate key "${path.join(".")}"`);
  }
  node[last] = value;
}

function tomlResolveTable(root: TomlTable, path: readonly string[]): TomlTable {
  let node = root;
  for (const key of path) {
    let next = node[key];
    if (Array.isArray(next)) {
      const last = next[next.length - 1];
      if (!isTomlTable(last)) {
        throw new Error(`uv.lock TOML: array "${key}" has no table element`);
      }
      next = last;
    } else if (!isTomlTable(next)) {
      if (next !== undefined) {
        throw new Error(`uv.lock TOML: key "${key}" is not a table`);
      }
      const created: TomlTable = {};
      node[key] = created;
      next = created;
    }
    node = next;
  }
  return node;
}

function tomlCreateArrayTable(root: TomlTable, path: readonly string[]): TomlTable {
  if (path.length === 0) {
    throw new Error("uv.lock TOML: empty array-of-tables path");
  }
  const parent = tomlResolveTable(root, path.slice(0, -1));
  const key = path[path.length - 1];
  let array = parent[key];
  if (array === undefined) {
    array = [];
    parent[key] = array;
  }
  if (!Array.isArray(array)) {
    throw new Error(`uv.lock TOML: "${path.join(".")}" is not an array of tables`);
  }
  const table: TomlTable = {};
  array.push(table);
  return table;
}

function parseTomlDocument(source: string): TomlTable {
  const root: TomlTable = {};
  const state: TomlParserState = { source, index: 0 };
  let current = root;
  tomlSkipWhitespaceAndComments(state);
  while (state.index < source.length) {
    if (source.startsWith("[[", state.index)) {
      state.index += 2;
      const path = tomlParseKeyPath(state);
      tomlSkipInlineSpaces(state);
      tomlExpect(state, "]]");
      current = tomlCreateArrayTable(root, path);
      tomlExpectEndOfLine(state);
    } else if (source[state.index] === "[") {
      state.index += 1;
      const path = tomlParseKeyPath(state);
      tomlSkipInlineSpaces(state);
      tomlExpect(state, "]");
      current = tomlResolveTable(root, path);
      tomlExpectEndOfLine(state);
    } else {
      const path = tomlParseKeyPath(state);
      tomlSkipInlineSpaces(state);
      tomlExpect(state, "=");
      const value = tomlParseValue(state);
      tomlAssign(current, path, value);
      tomlExpectEndOfLine(state);
    }
    tomlSkipWhitespaceAndComments(state);
  }
  return root;
}

// --- uv.lock model and fixed-target runtime closure -----------------------

interface UvLockDependency {
  readonly name: string;
  readonly marker?: string;
  readonly extra?: string | readonly string[];
}

interface UvLockPackage {
  readonly name: string;
  readonly version: string;
  readonly source?: Readonly<Record<string, string>>;
  readonly dependencies?: readonly UvLockDependency[];
  readonly optionalDependencies?: Readonly<
    Record<string, readonly UvLockDependency[]>
  >;
  readonly devDependencies?: Readonly<
    Record<string, readonly UvLockDependency[]>
  >;
}

interface UvLock {
  readonly manifest: { readonly members: readonly string[] };
  readonly packages: readonly UvLockPackage[];
}

function tomlRequireTable(value: unknown, label: string): TomlTable {
  if (!isTomlTable(value)) {
    throw new Error(`uv.lock: ${label} must be a table`);
  }
  return value;
}

function tomlRequireString(value: unknown, label: string): string {
  if (typeof value !== "string") {
    throw new Error(`uv.lock: ${label} must be a string`);
  }
  return value;
}

function parseUvLockDependency(
  value: unknown,
  label: string,
): UvLockDependency {
  const table = tomlRequireTable(value, label);
  const name = tomlRequireString(table.name, `${label}.name`);
  const marker =
    table.marker === undefined
      ? undefined
      : tomlRequireString(table.marker, `${label}.marker`);
  let extra: string | readonly string[] | undefined;
  if (typeof table.extra === "string") {
    extra = table.extra;
  } else if (Array.isArray(table.extra)) {
    extra = table.extra.map((item, index) =>
      tomlRequireString(item, `${label}.extra[${index}]`),
    );
  } else if (table.extra !== undefined) {
    throw new Error(`uv.lock: ${label}.extra must be a string or string array`);
  }
  return { name, marker, extra };
}

function parseUvLockDependencyArray(
  value: unknown,
  label: string,
): UvLockDependency[] {
  if (!Array.isArray(value)) {
    throw new Error(`uv.lock: ${label} must be an array`);
  }
  return value.map((item, index) =>
    parseUvLockDependency(item, `${label}[${index}]`),
  );
}

function parseUvLockDependencyGroups(
  value: unknown,
  label: string,
): Record<string, readonly UvLockDependency[]> | undefined {
  if (value === undefined) return undefined;
  const table = tomlRequireTable(value, label);
  const groups: Record<string, readonly UvLockDependency[]> = {};
  for (const [group, raw] of Object.entries(table)) {
    groups[group] = parseUvLockDependencyArray(raw, `${label}.${group}`);
  }
  return groups;
}

function parseUvLockSource(
  value: unknown,
  label: string,
): Readonly<Record<string, string>> | undefined {
  if (value === undefined) return undefined;
  const table = tomlRequireTable(value, label);
  const source: Record<string, string> = {};
  for (const [key, raw] of Object.entries(table)) {
    source[key] = tomlRequireString(raw, `${label}.${key}`);
  }
  return source;
}

function parseUvLock(source: string): UvLock {
  const root = parseTomlDocument(source);
  const manifestTable = tomlRequireTable(root.manifest, "manifest");
  if (!Array.isArray(manifestTable.members)) {
    throw new Error("uv.lock: manifest.members must be an array");
  }
  const members = manifestTable.members.map((item, index) =>
    tomlRequireString(item, `manifest.members[${index}]`),
  );
  if (!Array.isArray(root.package)) {
    throw new Error("uv.lock: missing [[package]] entries");
  }
  const packages = root.package.map((item, index): UvLockPackage => {
    const label = `package[${index}]`;
    const table = tomlRequireTable(item, label);
    return {
      name: tomlRequireString(table.name, `${label}.name`),
      version: tomlRequireString(table.version, `${label}.version`),
      source: parseUvLockSource(table.source, `${label}.source`),
      dependencies:
        table.dependencies === undefined
          ? undefined
          : parseUvLockDependencyArray(
              table.dependencies,
              `${label}.dependencies`,
            ),
      optionalDependencies: parseUvLockDependencyGroups(
        table["optional-dependencies"],
        `${label}.optional-dependencies`,
      ),
      devDependencies: parseUvLockDependencyGroups(
        table["dev-dependencies"],
        `${label}.dev-dependencies`,
      ),
    };
  });
  return { manifest: { members }, packages };
}

interface MarkerOperand {
  readonly value: string;
  readonly variable?: string;
}

type MarkerToken =
  | { readonly kind: "identifier"; readonly value: string }
  | { readonly kind: "string"; readonly value: string }
  | { readonly kind: "operator"; readonly value: string }
  | { readonly kind: "lparen" }
  | { readonly kind: "rparen" };

interface MarkerParserState {
  readonly tokens: readonly MarkerToken[];
  readonly expression: string;
  readonly env: Readonly<Record<string, string>>;
  index: number;
}

function tokenizeMarker(expression: string): MarkerToken[] {
  const tokens: MarkerToken[] = [];
  let index = 0;
  while (index < expression.length) {
    const ch = expression[index];
    if (/\s/.test(ch)) {
      index += 1;
      continue;
    }
    if (ch === "(") {
      tokens.push({ kind: "lparen" });
      index += 1;
      continue;
    }
    if (ch === ")") {
      tokens.push({ kind: "rparen" });
      index += 1;
      continue;
    }
    const two = expression.slice(index, index + 2);
    if (two === "==" || two === "!=" || two === "<=" || two === ">=") {
      tokens.push({ kind: "operator", value: two });
      index += 2;
      continue;
    }
    if (ch === "<" || ch === ">") {
      tokens.push({ kind: "operator", value: ch });
      index += 1;
      continue;
    }
    if (ch === "'" || ch === '"') {
      const quote = ch;
      index += 1;
      let value = "";
      let closed = false;
      while (index < expression.length) {
        const current = expression[index];
        if (current === "\\") {
          index += 1;
          if (index >= expression.length) {
            throw new Error(`marker string escape at end: ${expression}`);
          }
          value += expression[index];
          index += 1;
          continue;
        }
        if (current === quote) {
          index += 1;
          closed = true;
          break;
        }
        value += current;
        index += 1;
      }
      if (!closed) {
        throw new Error(`unterminated marker string: ${expression}`);
      }
      tokens.push({ kind: "string", value });
      continue;
    }
    if (/[A-Za-z_]/.test(ch)) {
      const start = index;
      index += 1;
      while (index < expression.length && /[A-Za-z0-9_]/.test(expression[index])) {
        index += 1;
      }
      tokens.push({
        kind: "identifier",
        value: expression.slice(start, index),
      });
      continue;
    }
    throw new Error(`unsupported marker character "${ch}" in ${expression}`);
  }
  return tokens;
}

function markerParseOr(state: MarkerParserState): boolean {
  let value = markerParseAnd(state);
  while (true) {
    const token = state.tokens[state.index];
    if (token?.kind === "identifier" && token.value === "or") {
      state.index += 1;
      const right = markerParseAnd(state);
      value = value || right;
      continue;
    }
    return value;
  }
}

function markerParseAnd(state: MarkerParserState): boolean {
  let value = markerParseNot(state);
  while (true) {
    const token = state.tokens[state.index];
    if (token?.kind === "identifier" && token.value === "and") {
      state.index += 1;
      const right = markerParseNot(state);
      value = value && right;
      continue;
    }
    return value;
  }
}

function markerParseNot(state: MarkerParserState): boolean {
  const token = state.tokens[state.index];
  if (token?.kind === "identifier" && token.value === "not") {
    state.index += 1;
    return !markerParseNot(state);
  }
  return markerParsePrimary(state);
}

function markerParsePrimary(state: MarkerParserState): boolean {
  const token = state.tokens[state.index];
  if (token?.kind === "lparen") {
    state.index += 1;
    const value = markerParseOr(state);
    const closing = state.tokens[state.index];
    if (closing?.kind !== "rparen") {
      throw new Error(`marker: expected ")" in ${state.expression}`);
    }
    state.index += 1;
    return value;
  }
  return markerParseComparison(state);
}

function markerParseOperand(state: MarkerParserState): MarkerOperand {
  const token = state.tokens[state.index];
  if (!token) {
    throw new Error(`marker: expected operand in ${state.expression}`);
  }
  if (token.kind === "string") {
    state.index += 1;
    return { value: token.value };
  }
  if (token.kind === "identifier") {
    state.index += 1;
    if (!Object.hasOwn(state.env, token.value)) {
      throw new Error(
        `marker: unsupported variable "${token.value}" in ${state.expression}`,
      );
    }
    return { value: state.env[token.value], variable: token.value };
  }
  throw new Error(`marker: expected operand in ${state.expression}`);
}

function markerVersionParts(value: string): number[] | undefined {
  if (!/^\d+(?:\.\d+)*$/.test(value)) return undefined;
  return value.split(".").map((part) => Number(part));
}

function compareMarkerOperands(
  left: MarkerOperand,
  right: MarkerOperand,
): number {
  const leftVersion = markerVersionParts(left.value);
  const rightVersion = markerVersionParts(right.value);
  if (leftVersion && rightVersion) {
    const length = Math.max(leftVersion.length, rightVersion.length);
    for (let index = 0; index < length; index += 1) {
      const a = leftVersion[index] ?? 0;
      const b = rightVersion[index] ?? 0;
      if (a !== b) return a < b ? -1 : 1;
    }
    return 0;
  }
  if (left.value < right.value) return -1;
  if (left.value > right.value) return 1;
  return 0;
}

function markerCompare(
  left: MarkerOperand,
  operator: string,
  right: MarkerOperand,
): boolean {
  switch (operator) {
    case "==":
      return left.value === right.value;
    case "!=":
      return left.value !== right.value;
    case "in":
      return right.value.includes(left.value);
    case "not in":
      return !right.value.includes(left.value);
    case "<":
      return compareMarkerOperands(left, right) < 0;
    case "<=":
      return compareMarkerOperands(left, right) <= 0;
    case ">":
      return compareMarkerOperands(left, right) > 0;
    case ">=":
      return compareMarkerOperands(left, right) >= 0;
    default:
      throw new Error(`marker: unsupported operator "${operator}"`);
  }
}

function markerParseComparison(state: MarkerParserState): boolean {
  const left = markerParseOperand(state);
  const token = state.tokens[state.index];
  let operator: string | undefined;
  if (token?.kind === "operator") {
    operator = token.value;
    state.index += 1;
  } else if (token?.kind === "identifier" && token.value === "in") {
    operator = "in";
    state.index += 1;
  } else if (token?.kind === "identifier" && token.value === "not") {
    const next = state.tokens[state.index + 1];
    if (next?.kind === "identifier" && next.value === "in") {
      operator = "not in";
      state.index += 2;
    }
  }
  if (operator === undefined) {
    throw new Error(`marker: missing operator in ${state.expression}`);
  }
  const right = markerParseOperand(state);
  return markerCompare(left, operator, right);
}

function evaluateMarker(
  expression: string,
  env: Readonly<Record<string, string>>,
): boolean {
  const state: MarkerParserState = {
    tokens: tokenizeMarker(expression),
    expression,
    env,
    index: 0,
  };
  const value = markerParseOr(state);
  if (state.index !== state.tokens.length) {
    const token = state.tokens[state.index];
    throw new Error(
      `marker: unexpected token in ${expression} (${JSON.stringify(token)})`,
    );
  }
  return value;
}

const UV_LOCK_TARGET_ENV: Readonly<Record<string, string>> = Object.freeze({
  implementation_name: "cpython",
  implementation_version: "3.15.0",
  os_name: "posix",
  platform_machine: "x86_64",
  platform_python_implementation: "CPython",
  platform_release: "",
  platform_system: "Linux",
  platform_version: "",
  python_full_version: "3.15.0",
  python_version: "3.15",
  sys_platform: "linux",
});

function isWorkspacePackage(
  pkg: UvLockPackage,
  members: ReadonlySet<string>,
): boolean {
  if (members.has(pkg.name)) return true;
  const source = pkg.source;
  if (source === undefined) return false;
  return (
    typeof source.editable === "string" || typeof source.virtual === "string"
  );
}

function normalizeDependencyExtras(
  dependency: UvLockDependency,
): readonly string[] {
  if (dependency.extra === undefined) return [];
  return typeof dependency.extra === "string"
    ? [dependency.extra]
    : dependency.extra;
}

function serverRuntimeClosure(lock: UvLock): Map<string, UvLockPackage> {
  const byName = new Map<string, UvLockPackage>();
  for (const pkg of lock.packages) {
    if (byName.has(pkg.name)) {
      throw new Error(
        `uv.lock has multiple package entries for "${pkg.name}"; target-specific resolution is unsupported`,
      );
    }
    byName.set(pkg.name, pkg);
  }
  const members = new Set(lock.manifest.members);
  const root = lock.packages.find((pkg) => pkg.source?.virtual === ".");
  if (!root) {
    throw new Error("uv.lock is missing the virtual workspace root package");
  }

  const included = new Map<string, UvLockPackage>();
  const state = new Map<
    string,
    { baseDone: boolean; extrasDone: Set<string> }
  >();
  const queue: Array<{ name: string; extras: readonly string[] }> = [];
  const enqueueDependency = (dependency: UvLockDependency): void => {
    if (
      dependency.marker !== undefined &&
      !evaluateMarker(dependency.marker, UV_LOCK_TARGET_ENV)
    ) {
      return;
    }
    queue.push({
      name: dependency.name,
      extras: normalizeDependencyExtras(dependency),
    });
  };

  for (const dependency of root.dependencies ?? []) {
    enqueueDependency(dependency);
  }

  let cursor = 0;
  while (cursor < queue.length) {
    const item = queue[cursor];
    cursor += 1;
    const pkg = byName.get(item.name);
    if (!pkg) {
      throw new Error(`uv.lock is missing dependency package "${item.name}"`);
    }
    let pkgState = state.get(item.name);
    if (!pkgState) {
      pkgState = { baseDone: false, extrasDone: new Set<string>() };
      state.set(item.name, pkgState);
    }
    if (!isWorkspacePackage(pkg, members)) {
      included.set(pkg.name, pkg);
    }
    if (!pkgState.baseDone) {
      pkgState.baseDone = true;
      for (const dependency of pkg.dependencies ?? []) {
        enqueueDependency(dependency);
      }
    }
    for (const extra of item.extras) {
      if (pkgState.extrasDone.has(extra)) continue;
      pkgState.extrasDone.add(extra);
      const group = pkg.optionalDependencies?.[extra];
      if (!group) {
        throw new Error(
          `uv.lock package "${pkg.name}" has no optional dependency group "${extra}"`,
        );
      }
      for (const dependency of group) {
        enqueueDependency(dependency);
      }
    }
  }
  return included;
}

function isValidGitHubSourceUrl(value: string | undefined): boolean {
  if (typeof value !== "string" || value.length === 0 || /\s/.test(value)) {
    return false;
  }
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    return false;
  }
  if (url.protocol !== "https:") return false;
  if (url.hostname.toLowerCase() !== "github.com") return false;
  if (url.username !== "" || url.password !== "" || url.port !== "") {
    return false;
  }
  const segments = url.pathname
    .split("/")
    .filter((segment) => segment.length > 0);
  return segments.length >= 2;
}

function serverRuntimeCoverageErrors(
  closure: ReadonlyMap<string, { readonly version: string }>,
  manifest: LicenseManifest,
  textMap: Readonly<Record<string, string>>,
): string[] {
  const errors: string[] = [];
  const serverEntries = manifest.entries.filter(
    (entry) => entry.category === "server-runtime",
  );
  const byName = new Map<string, LicenseEntry>();
  for (const entry of serverEntries) {
    if (byName.has(entry.name)) {
      errors.push(`server-runtime: duplicate license entry for ${entry.name}`);
      continue;
    }
    byName.set(entry.name, entry);
    if (entry.id !== `server-${entry.name}`) {
      errors.push(
        `server-runtime: entry id for ${entry.name} must be "server-${entry.name}" (got "${entry.id}")`,
      );
    }
    if (!closure.has(entry.name)) {
      errors.push(
        `server-runtime: stale license entry for ${entry.name} (not in uv.lock runtime closure)`,
      );
    }
  }
  for (const [name, pkg] of closure) {
    const entry = byName.get(name);
    if (!entry) {
      errors.push(
        `server-runtime: missing license entry for ${name}@${pkg.version}`,
      );
      continue;
    }
    if (entry.version !== pkg.version) {
      errors.push(
        `server-runtime: version mismatch for ${name}: manifest ${entry.version}, uv.lock ${pkg.version}`,
      );
    }
    if (typeof entry.license !== "string" || entry.license.trim().length === 0) {
      errors.push(`server-runtime: ${name} must declare a license`);
    }
    if (
      typeof entry.copyright !== "string" ||
      entry.copyright.trim().length === 0
    ) {
      errors.push(`server-runtime: ${name} must declare a copyright notice`);
    }
    if (
      typeof entry.licenseTextId !== "string" ||
      entry.licenseTextId.trim().length === 0
    ) {
      errors.push(`server-runtime: ${name} must declare a licenseTextId`);
    } else if (
      !Object.hasOwn(textMap, entry.licenseTextId) ||
      (textMap[entry.licenseTextId] ?? "").trim().length === 0
    ) {
      errors.push(
        `server-runtime: missing license text "${entry.licenseTextId}" for ${name}`,
      );
    }
    if (!isValidGitHubSourceUrl(entry.sourceUrl)) {
      errors.push(
        `server-runtime: ${name} must have a valid https://github.com/... sourceUrl`,
      );
    }
  }
  return errors;
}

function cloneLicenseManifest(): {
  schemaVersion: 1;
  updatedAt: string;
  entries: MutableLicenseEntry[];
  excluded: MutableLicenseExclusion[];
} {
  return JSON.parse(JSON.stringify(LICENSE_MANIFEST)) as {
    schemaVersion: 1;
    updatedAt: string;
    entries: MutableLicenseEntry[];
    excluded: MutableLicenseExclusion[];
  };
}

// --- Color scheme, bundled character, and upstream coverage helpers --------

function slugifySchemeName(name: string): string {
  return name
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

function normalizeDisplayName(value: string): string {
  return value.replace(/\s*\(/g, " (").replace(/\s+/g, " ").trim();
}

function normalizeLicenseText(value: string): string {
  return value
    .replace(/\r\n?/g, "\n")
    .split("\n")
    .map((line) => line.trimEnd())
    .join("\n")
    .trim();
}

function relativeTextRegistration(file: string): string {
  const relative = path.relative(textsDir, file).split(path.sep).join("/");
  return `./texts/${relative}?raw`;
}

function stripTsComments(source: string): string {
  let result = "";
  let index = 0;
  let quote: string | undefined;
  while (index < source.length) {
    const ch = source[index];
    if (quote !== undefined) {
      result += ch;
      if (ch === "\\" && index + 1 < source.length) {
        result += source[index + 1];
        index += 2;
        continue;
      }
      if (ch === quote) quote = undefined;
      index += 1;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === "`") {
      quote = ch;
      result += ch;
      index += 1;
      continue;
    }
    if (ch === "/" && source[index + 1] === "/") {
      while (index < source.length && source[index] !== "\n") index += 1;
      continue;
    }
    if (ch === "/" && source[index + 1] === "*") {
      index += 2;
      while (
        index < source.length &&
        !(source[index] === "*" && source[index + 1] === "/")
      ) {
        index += 1;
      }
      index += 2;
      continue;
    }
    result += ch;
    index += 1;
  }
  return result;
}

function colorSchemeCoverageErrors(
  notices: readonly BuiltinThemeLicenseNotice[],
  presets: readonly { readonly scheme: string }[],
  manifest: LicenseManifest,
  textMap: Readonly<Record<string, string>>,
): string[] {
  const errors: string[] = [];
  const noticeSchemes = new Set(notices.map((notice) => notice.scheme));
  const presetSchemes = new Set(presets.map((preset) => preset.scheme));
  for (const scheme of presetSchemes) {
    if (!noticeSchemes.has(scheme)) {
      errors.push(
        `color-scheme: missing license notice for built-in scheme ${scheme}`,
      );
    }
  }
  for (const notice of notices) {
    if (!presetSchemes.has(notice.scheme)) {
      errors.push(
        `color-scheme: stale license notice for ${notice.scheme} (no built-in presets)`,
      );
    }
  }

  const entries = manifest.entries.filter(
    (entry) => entry.category === "color-scheme",
  );
  const byId = new Map<string, LicenseEntry>();
  for (const entry of entries) {
    if (byId.has(entry.id)) {
      errors.push(`color-scheme: duplicate license entry for ${entry.id}`);
      continue;
    }
    byId.set(entry.id, entry);
  }

  const expectedIds = new Set<string>();
  for (const notice of notices) {
    const slug = slugifySchemeName(notice.scheme);
    const id = `color-scheme-${slug}`;
    expectedIds.add(id);
    const expectedTextId =
      notice.license === "Apache-2.0" ? "apache-2.0" : `mit-${slug}`;
    const entry = byId.get(id);
    if (!entry) {
      errors.push(
        `color-scheme: missing license entry for ${notice.scheme} (${id})`,
      );
    } else {
      if (entry.name !== notice.scheme) {
        errors.push(
          `color-scheme: name mismatch for ${notice.scheme}: manifest ${entry.name}`,
        );
      }
      if (entry.license !== notice.license) {
        errors.push(
          `color-scheme: license mismatch for ${notice.scheme}: manifest ${entry.license}, notice ${notice.license}`,
        );
      }
      if (entry.copyright !== notice.attribution) {
        errors.push(
          `color-scheme: copyright mismatch for ${notice.scheme}: manifest ${entry.copyright}, notice ${notice.attribution}`,
        );
      }
      if (entry.sourceUrl !== notice.sourceUrl) {
        errors.push(
          `color-scheme: sourceUrl mismatch for ${notice.scheme}: manifest ${entry.sourceUrl ?? "none"}, notice ${notice.sourceUrl}`,
        );
      }
      if (entry.licenseTextId !== expectedTextId) {
        errors.push(
          `color-scheme: licenseTextId mismatch for ${notice.scheme}: manifest ${entry.licenseTextId}, expected ${expectedTextId}`,
        );
      }
      if (entry.version.trim().length === 0) {
        errors.push(`color-scheme: ${id} must declare a version`);
      }
    }
    const text = textMap[expectedTextId];
    if (typeof text !== "string" || text.trim().length === 0) {
      errors.push(
        `color-scheme: missing license text "${expectedTextId}" for ${notice.scheme}`,
      );
    } else if (
      notice.license === "Apache-2.0" &&
      text !== APACHE_2_0_LICENSE_TEXT
    ) {
      errors.push(
        `color-scheme: license text "${expectedTextId}" for ${notice.scheme} must equal APACHE_2_0_LICENSE_TEXT`,
      );
    } else if (notice.license === "MIT" && !text.includes(notice.attribution)) {
      errors.push(
        `color-scheme: license text "${expectedTextId}" for ${notice.scheme} must include "${notice.attribution}"`,
      );
    }
  }
  for (const id of byId.keys()) {
    if (!expectedIds.has(id)) {
      errors.push(
        `color-scheme: stale license entry ${id} (no built-in scheme notice)`,
      );
    }
  }
  return errors;
}

interface VendorComponentRecord {
  readonly name: string;
  readonly sourceUrl: string;
  readonly pin: string;
  readonly license: string;
}

interface VendorModelRow {
  readonly id: string;
  readonly displayName: string;
  readonly sourceUrl: string;
  readonly commit: string;
  readonly license: string;
  readonly author: string;
}

interface BundledModelRecord {
  readonly id: string;
  readonly displayName?: string;
  readonly license: string;
  readonly copyright?: string;
  readonly sourceUrl?: string;
  readonly commit?: string;
  readonly licenseText: string;
}

interface BundledPackJson {
  license?: string;
  creator?: { name?: string; url?: string };
}

function readVendorManifest(): string {
  return fs.readFileSync(
    path.join(repoRoot, "vendor", "ASSET_MANIFEST.md"),
    "utf8",
  );
}

function stripBackticks(value: string): string {
  return value.replace(/`/g, "").trim();
}

function firstHttpsUrl(value: string): string {
  const match = /https:\/\/[^\s)`]+/.exec(value);
  assert.ok(match, `expected an https URL in "${value}"`);
  return match[0].replace(/[.,;]+$/, "");
}

function vendorTableRows(
  source: string,
  startMarker: string,
  endMarker: string,
): string[][] {
  const start = source.indexOf(startMarker);
  assert.ok(start >= 0, `vendor/ASSET_MANIFEST.md is missing ${startMarker}`);
  const end = source.indexOf(endMarker, start + startMarker.length);
  assert.ok(end > start, `vendor/ASSET_MANIFEST.md is missing ${endMarker}`);
  const rows: string[][] = [];
  for (const line of source
    .slice(start + startMarker.length, end)
    .split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed.startsWith("|")) continue;
    const cells = trimmed
      .split("|")
      .slice(1, -1)
      .map((cell) => cell.trim());
    if (cells.length === 0) continue;
    if (cells.every((cell) => /^:?-{3,}:?$/.test(cell))) continue;
    if (cells[0] === "구성 요소" || cells[0] === "모델 ID") continue;
    rows.push(cells);
  }
  return rows;
}

function parseVendorUpstreamComponents(): VendorComponentRecord[] {
  return vendorTableRows(readVendorManifest(), "## 1.", "## 2.").map(
    (cells) => ({
      name: stripBackticks(cells[0]),
      sourceUrl: firstHttpsUrl(cells[1]),
      pin: stripBackticks(/`([^`]+)`/.exec(cells[2])?.[1] ?? cells[2]),
      license: stripBackticks(cells[3]),
    }),
  );
}

function parseVendorModels(): VendorModelRow[] {
  return vendorTableRows(
    readVendorManifest(),
    "## 3.",
    "### 포함 및 준수 조건",
  ).map((cells) => {
    const licenseCell = cells[6];
    const license = /[A-Z]{2}-[A-Z-]+-\d+\.\d+/.exec(licenseCell)?.[0];
    assert.ok(license, `expected a license id in "${licenseCell}"`);
    const author = /Copyright\s+`([^`]+)`/.exec(licenseCell)?.[1];
    assert.ok(author, `expected an author in "${licenseCell}"`);
    return {
      id: stripBackticks(cells[0]),
      displayName: cells[1].trim(),
      sourceUrl: firstHttpsUrl(cells[2]),
      commit: stripBackticks(cells[3]),
      license,
      author,
    };
  });
}

function readBundledModels(): BundledModelRecord[] {
  const modelsRoot = path.join(webRoot, "public", "models");
  const vendorRows = parseVendorModels();
  const vendorById = new Map(vendorRows.map((row) => [row.id, row]));
  const dirs = fs
    .readdirSync(modelsRoot, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => entry.name)
    .sort();
  return dirs.map((id) => {
    const modelDir = path.join(modelsRoot, id);
    const pack = readJson<BundledPackJson>(path.join(modelDir, "pack.json"));
    const vendor = vendorById.get(id);
    const author = vendor?.author ?? pack.creator?.name;
    return {
      id,
      displayName: vendor?.displayName,
      license: pack.license ?? "",
      copyright: author ? `Copyright ${author}` : undefined,
      sourceUrl: vendor?.sourceUrl ?? pack.creator?.url,
      commit: vendor?.commit,
      licenseText: fs.readFileSync(path.join(modelDir, "LICENSE.md"), "utf8"),
    };
  });
}

function bundledCharacterCoverageErrors(
  models: readonly BundledModelRecord[],
  manifest: LicenseManifest,
  textMap: Readonly<Record<string, string>>,
): string[] {
  const errors: string[] = [];
  const entries = manifest.entries.filter(
    (entry) => entry.category === "bundled-character",
  );
  const byId = new Map<string, LicenseEntry>();
  for (const entry of entries) {
    if (byId.has(entry.id)) {
      errors.push(`bundled-character: duplicate license entry for ${entry.id}`);
      continue;
    }
    byId.set(entry.id, entry);
  }
  const expectedIds = new Set<string>();
  for (const model of models) {
    const id = `character-${model.id}`;
    expectedIds.add(id);
    const textId = `model-${model.id}`;
    const entry = byId.get(id);
    if (!entry) {
      errors.push(
        `bundled-character: missing license entry for ${model.id} (${id})`,
      );
    } else {
      if (entry.name.trim().length === 0) {
        errors.push(`bundled-character: ${id} must declare a name`);
      } else if (
        model.displayName !== undefined &&
        normalizeDisplayName(entry.name) !==
          normalizeDisplayName(model.displayName)
      ) {
        errors.push(
          `bundled-character: name mismatch for ${model.id}: manifest ${entry.name}, vendor ${model.displayName}`,
        );
      }
      if (entry.license !== model.license) {
        errors.push(
          `bundled-character: license mismatch for ${model.id}: manifest ${entry.license}, pack.json ${model.license}`,
        );
      }
      if (
        model.copyright !== undefined &&
        entry.copyright !== model.copyright
      ) {
        errors.push(
          `bundled-character: copyright mismatch for ${model.id}: manifest ${entry.copyright}, expected ${model.copyright}`,
        );
      }
      if (
        model.sourceUrl !== undefined &&
        entry.sourceUrl !== model.sourceUrl
      ) {
        errors.push(
          `bundled-character: sourceUrl mismatch for ${model.id}: manifest ${entry.sourceUrl ?? "none"}, expected ${model.sourceUrl}`,
        );
      }
      if (entry.licenseTextId !== textId) {
        errors.push(
          `bundled-character: licenseTextId mismatch for ${model.id}: manifest ${entry.licenseTextId}, expected ${textId}`,
        );
      }
      if (entry.version.trim().length === 0) {
        errors.push(`bundled-character: ${id} must declare a version`);
      }
      if (
        typeof entry.notes !== "string" ||
        !entry.notes.includes(`모델 ID: ${model.id}`)
      ) {
        errors.push(
          `bundled-character: ${id} notes must contain "모델 ID: ${model.id}"`,
        );
      }
      if (model.commit !== undefined) {
        const shortCommit = model.commit.slice(0, 7);
        if (!`${entry.version}\n${entry.notes ?? ""}`.includes(shortCommit)) {
          errors.push(
            `bundled-character: ${id} must record pinned commit ${shortCommit}`,
          );
        }
      }
    }
    const text = textMap[textId];
    if (typeof text !== "string" || text.trim().length === 0) {
      errors.push(
        `bundled-character: missing license text "${textId}" for ${model.id}`,
      );
    } else if (text !== model.licenseText) {
      errors.push(
        `bundled-character: license text "${textId}" for ${model.id} must equal public/models/${model.id}/LICENSE.md`,
      );
    }
  }
  for (const id of byId.keys()) {
    if (!expectedIds.has(id)) {
      errors.push(
        `bundled-character: stale license entry ${id} (no matching public/models pack)`,
      );
    }
  }
  return errors;
}

function upstreamCoverageErrors(
  components: readonly VendorComponentRecord[],
  manifest: LicenseManifest,
  textMap: Readonly<Record<string, string>>,
): string[] {
  const errors: string[] = [];
  const entries = manifest.entries.filter(
    (entry) => entry.category === "upstream",
  );
  const byId = new Map<string, LicenseEntry>();
  const seenNames = new Set<string>();
  for (const entry of entries) {
    if (byId.has(entry.id)) {
      errors.push(`upstream: duplicate license entry for ${entry.id}`);
      continue;
    }
    byId.set(entry.id, entry);
    if (seenNames.has(entry.name)) {
      errors.push(`upstream: duplicate license entry name for ${entry.name}`);
    }
    seenNames.add(entry.name);
  }
  const expectedIds = new Set<string>();
  for (const component of components) {
    const slug = component.name.replace(/^vendor\//, "");
    const id = `upstream-${slug}`;
    expectedIds.add(id);
    const entry = byId.get(id);
    if (!entry) {
      errors.push(
        `upstream: missing license entry for ${component.name} (${id})`,
      );
    } else {
      if (entry.name !== component.name) {
        errors.push(
          `upstream: name mismatch for ${id}: manifest ${entry.name}, expected ${component.name}`,
        );
      }
      if (entry.license !== component.license) {
        errors.push(
          `upstream: license mismatch for ${component.name}: manifest ${entry.license}, expected ${component.license}`,
        );
      }
      if (entry.sourceUrl !== component.sourceUrl) {
        errors.push(
          `upstream: sourceUrl mismatch for ${component.name}: manifest ${entry.sourceUrl ?? "none"}, expected ${component.sourceUrl}`,
        );
      }
      if (entry.licenseTextId !== "agpl-3.0") {
        errors.push(
          `upstream: licenseTextId mismatch for ${component.name}: manifest ${entry.licenseTextId}, expected agpl-3.0`,
        );
      }
      if (entry.version.trim().length === 0) {
        errors.push(`upstream: ${id} must declare a version`);
      }
      const shortPin =
        component.pin.length > 7 ? component.pin.slice(0, 7) : component.pin;
      if (!`${entry.version}\n${entry.notes ?? ""}`.includes(shortPin)) {
        errors.push(`upstream: ${id} must record pinned ${shortPin}`);
      }
    }
    const text = textMap["agpl-3.0"];
    if (typeof text !== "string" || text.trim().length === 0) {
      errors.push(
        `upstream: missing license text "agpl-3.0" for ${component.name}`,
      );
    }
  }
  for (const id of byId.keys()) {
    if (!expectedIds.has(id)) {
      errors.push(
        `upstream: stale license entry ${id} (no matching ASSET_MANIFEST component)`,
      );
    }
  }
  return errors;
}

const texts = readLicenseTexts();

const webPackageJson = readJson<PackageJson>(
  path.join(webRoot, "package.json"),
);
const adapterPackageJson = readJson<PackageJson>(
  path.join(adapterRoot, "package.json"),
);
const webLock = readJson<LockFile>(path.join(webRoot, "package-lock.json"));
const adapterLock = readJson<LockFile>(
  path.join(adapterRoot, "package-lock.json"),
);

const webClosure = productionClosure(
  webLock,
  webPackageJson.dependencies,
  ["@pda/live2d-adapter"],
);
const adapterClosure = productionClosure(
  adapterLock,
  adapterPackageJson.dependencies,
  [],
);
const combinedClosure = new Map([...webClosure, ...adapterClosure]);

const packageDirs: Record<string, string> = {
  react: path.join(webRoot, "node_modules", "react"),
  "react-dom": path.join(webRoot, "node_modules", "react-dom"),
  scheduler: path.join(webRoot, "node_modules", "scheduler"),
  katex: path.join(webRoot, "node_modules", "katex"),
  commander: path.join(webRoot, "node_modules", "commander"),
  "banana-live2d-player": path.join(
    adapterRoot,
    "node_modules",
    "banana-live2d-player",
  ),
  "@mediapipe/tasks-vision": path.join(
    adapterRoot,
    "node_modules",
    "@mediapipe",
    "tasks-vision",
  ),
  "pinyin-pro": path.join(adapterRoot, "node_modules", "pinyin-pro"),
};
for (const name of webClosure.keys()) {
  if (!Object.hasOwn(packageDirs, name)) {
    packageDirs[name] = path.join(webRoot, "node_modules", ...name.split("/"));
  }
}
for (const name of adapterClosure.keys()) {
  if (!Object.hasOwn(packageDirs, name)) {
    packageDirs[name] = path.join(
      adapterRoot,
      "node_modules",
      ...name.split("/"),
    );
  }
}

const EXPECTED_SOURCE_URLS: Readonly<Record<string, string>> = {
  "@mediapipe/tasks-vision": "https://github.com/google-ai-edge/mediapipe",
  "banana-live2d-player":
    "https://github.com/banana-live2d/banana-live2d-player",
  "@mermaid-js/core": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-agentflow": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-architecture": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-block": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-c4": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-class": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-cynefin": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-er": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-eventmodeling": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-flowchart": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-gantt": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-gitgraph": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-info": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-ishikawa": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-journey": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-json": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-kanban": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-mindmap": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-packet": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-pie": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-quadrant": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-radar": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-railroad": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-requirement": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-sankey": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-sequence": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-state": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-timeline": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-treemap": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-treeview": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-usecase": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-venn": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-wardley": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-xychart": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/diagram-zenuml": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/mermaid-base": "https://github.com/mermaid-js/mermaid",
  "@mermaid-js/shared": "https://github.com/mermaid-js/mermaid",
  "@types/debug": "https://github.com/DefinitelyTyped/DefinitelyTyped",
  "@types/estree": "https://github.com/DefinitelyTyped/DefinitelyTyped",
  "@types/estree-jsx": "https://github.com/DefinitelyTyped/DefinitelyTyped",
  "@types/hast": "https://github.com/DefinitelyTyped/DefinitelyTyped",
  "@types/mdast": "https://github.com/DefinitelyTyped/DefinitelyTyped",
  "@types/ms": "https://github.com/DefinitelyTyped/DefinitelyTyped",
  "@types/unist": "https://github.com/DefinitelyTyped/DefinitelyTyped",
  "@ungap/structured-clone": "https://github.com/ungap/structured-clone",
  "bail": "https://github.com/wooorm/bail",
  "ccount": "https://github.com/wooorm/ccount",
  "character-entities": "https://github.com/wooorm/character-entities",
  "character-entities-html4": "https://github.com/wooorm/character-entities-html4",
  "character-entities-legacy": "https://github.com/wooorm/character-entities-legacy",
  "character-reference-invalid": "https://github.com/wooorm/character-reference-invalid",
  "comma-separated-tokens": "https://github.com/wooorm/comma-separated-tokens",
  "commander": "https://github.com/tj/commander.js",
  "debug": "https://github.com/debug-js/debug",
  "decode-named-character-reference": "https://github.com/wooorm/decode-named-character-reference",
  "dequal": "https://github.com/lukeed/dequal",
  "devlop": "https://github.com/wooorm/devlop",
  "escape-string-regexp": "https://github.com/sindresorhus/escape-string-regexp",
  "estree-util-is-identifier-name": "https://github.com/syntax-tree/estree-util-is-identifier-name",
  "extend": "https://github.com/justmoon/node-extend",
  "hast-util-to-jsx-runtime": "https://github.com/syntax-tree/hast-util-to-jsx-runtime",
  "hast-util-to-text": "https://github.com/syntax-tree/hast-util-to-text",
  "hast-util-whitespace": "https://github.com/syntax-tree/hast-util-whitespace",
  "highlight.js": "https://github.com/highlightjs/highlight.js",
  "html-url-attributes": "https://github.com/rehypejs/rehype-minify",
  "inline-style-parser": "https://github.com/remarkablemark/inline-style-parser",
  "is-alphabetical": "https://github.com/wooorm/is-alphabetical",
  "is-alphanumerical": "https://github.com/wooorm/is-alphanumerical",
  "is-decimal": "https://github.com/wooorm/is-decimal",
  "is-hexadecimal": "https://github.com/wooorm/is-hexadecimal",
  "is-plain-obj": "https://github.com/sindresorhus/is-plain-obj",
  "katex": "https://github.com/KaTeX/KaTeX",
  "longest-streak": "https://github.com/wooorm/longest-streak",
  "lowlight": "https://github.com/wooorm/lowlight",
  "markdown-table": "https://github.com/wooorm/markdown-table",
  "mdast-util-find-and-replace": "https://github.com/syntax-tree/mdast-util-find-and-replace",
  "mdast-util-from-markdown": "https://github.com/syntax-tree/mdast-util-from-markdown",
  "mdast-util-gfm": "https://github.com/syntax-tree/mdast-util-gfm",
  "mdast-util-gfm-autolink-literal": "https://github.com/syntax-tree/mdast-util-gfm-autolink-literal",
  "mdast-util-gfm-footnote": "https://github.com/syntax-tree/mdast-util-gfm-footnote",
  "mdast-util-gfm-strikethrough": "https://github.com/syntax-tree/mdast-util-gfm-strikethrough",
  "mdast-util-gfm-table": "https://github.com/syntax-tree/mdast-util-gfm-table",
  "mdast-util-gfm-task-list-item": "https://github.com/syntax-tree/mdast-util-gfm-task-list-item",
  "mdast-util-mdx-expression": "https://github.com/syntax-tree/mdast-util-mdx-expression",
  "mdast-util-mdx-jsx": "https://github.com/syntax-tree/mdast-util-mdx-jsx",
  "mdast-util-mdxjs-esm": "https://github.com/syntax-tree/mdast-util-mdxjs-esm",
  "mdast-util-phrasing": "https://github.com/syntax-tree/mdast-util-phrasing",
  "mdast-util-to-hast": "https://github.com/syntax-tree/mdast-util-to-hast",
  "mdast-util-to-markdown": "https://github.com/syntax-tree/mdast-util-to-markdown",
  "mdast-util-to-string": "https://github.com/syntax-tree/mdast-util-to-string",
  "mermaid": "https://github.com/mermaid-js/mermaid",
  "micromark": "https://github.com/micromark/micromark",
  "micromark-core-commonmark": "https://github.com/micromark/micromark",
  "micromark-extension-gfm": "https://github.com/micromark/micromark-extension-gfm",
  "micromark-extension-gfm-autolink-literal": "https://github.com/micromark/micromark-extension-gfm-autolink-literal",
  "micromark-extension-gfm-footnote": "https://github.com/micromark/micromark-extension-gfm-footnote",
  "micromark-extension-gfm-strikethrough": "https://github.com/micromark/micromark-extension-gfm-strikethrough",
  "micromark-extension-gfm-table": "https://github.com/micromark/micromark-extension-gfm-table",
  "micromark-extension-gfm-tagfilter": "https://github.com/micromark/micromark-extension-gfm-tagfilter",
  "micromark-extension-gfm-task-list-item": "https://github.com/micromark/micromark-extension-gfm-task-list-item",
  "micromark-factory-destination": "https://github.com/micromark/micromark",
  "micromark-factory-label": "https://github.com/micromark/micromark",
  "micromark-factory-space": "https://github.com/micromark/micromark",
  "micromark-factory-title": "https://github.com/micromark/micromark",
  "micromark-factory-whitespace": "https://github.com/micromark/micromark",
  "micromark-util-character": "https://github.com/micromark/micromark",
  "micromark-util-chunked": "https://github.com/micromark/micromark",
  "micromark-util-classify-character": "https://github.com/micromark/micromark",
  "micromark-util-combine-extensions": "https://github.com/micromark/micromark",
  "micromark-util-decode-numeric-character-reference": "https://github.com/micromark/micromark",
  "micromark-util-decode-string": "https://github.com/micromark/micromark",
  "micromark-util-edit-map": "https://github.com/micromark/micromark",
  "micromark-util-encode": "https://github.com/micromark/micromark",
  "micromark-util-html-tag-name": "https://github.com/micromark/micromark",
  "micromark-util-normalize-identifier": "https://github.com/micromark/micromark",
  "micromark-util-resolve-all": "https://github.com/micromark/micromark",
  "micromark-util-sanitize-uri": "https://github.com/micromark/micromark",
  "micromark-util-subtokenize": "https://github.com/micromark/micromark",
  "micromark-util-symbol": "https://github.com/micromark/micromark",
  "micromark-util-types": "https://github.com/micromark/micromark",
  "ms": "https://github.com/vercel/ms",
  "parse-entities": "https://github.com/wooorm/parse-entities",
  "pinyin-pro": "https://github.com/zh-lx/pinyin-pro",
  "property-information": "https://github.com/wooorm/property-information",
  "react": "https://github.com/react/react",
  "react-dom": "https://github.com/react/react",
  "react-markdown": "https://github.com/remarkjs/react-markdown",
  "rehype-highlight": "https://github.com/rehypejs/rehype-highlight",
  "remark-gfm": "https://github.com/remarkjs/remark-gfm",
  "remark-parse": "https://github.com/remarkjs/remark",
  "remark-rehype": "https://github.com/remarkjs/remark-rehype",
  "remark-stringify": "https://github.com/remarkjs/remark",
  "scheduler": "https://github.com/react/react",
  "space-separated-tokens": "https://github.com/wooorm/space-separated-tokens",
  "stringify-entities": "https://github.com/wooorm/stringify-entities",
  "style-to-object": "https://github.com/remarkablemark/style-to-object",
  "trim-lines": "https://github.com/wooorm/trim-lines",
  "trough": "https://github.com/wooorm/trough",
  "unified": "https://github.com/unifiedjs/unified",
  "unist-util-is": "https://github.com/syntax-tree/unist-util-is",
  "unist-util-position": "https://github.com/syntax-tree/unist-util-position",
  "unist-util-stringify-position": "https://github.com/syntax-tree/unist-util-stringify-position",
  "unist-util-visit": "https://github.com/syntax-tree/unist-util-visit",
  "unist-util-visit-parents": "https://github.com/syntax-tree/unist-util-visit-parents",
  "vfile": "https://github.com/vfile/vfile",
  "vfile-message": "https://github.com/vfile/vfile-message",
  "zwitch": "https://github.com/wooorm/zwitch",
};

function mutableManifest(): MutableManifest {
  return JSON.parse(JSON.stringify(LICENSE_MANIFEST)) as MutableManifest;
}

function validateMutated(
  mutate: (manifest: MutableManifest) => void,
  textMap: Readonly<Record<string, string>> = texts,
): LicenseValidationResult {
  const manifest = mutableManifest();
  mutate(manifest);
  return validateLicenseManifest(
    manifest as unknown as LicenseManifest,
    textMap,
  );
}

function assertInvalid(
  mutate: (manifest: MutableManifest) => void,
  messagePattern?: RegExp,
  textMap: Readonly<Record<string, string>> = texts,
): void {
  const result = validateMutated(mutate, textMap);
  assert.equal(result.ok, false, "expected manifest validation to fail");
  assert.ok(result.errors.length > 0, "expected validation errors");
  if (messagePattern) {
    assert.ok(
      result.errors.some((error) => messagePattern.test(error)),
      `expected an error matching ${messagePattern}; got ${result.errors.join(" | ")}`,
    );
  }
}

function assertValid(mutate: (manifest: MutableManifest) => void): void {
  const result = validateMutated(mutate);
  assert.equal(result.ok, true, result.errors.join(" | "));
  assert.deepEqual(result.errors, []);
}

test("LICENSE_MANIFEST is valid and exposes the shared category contract", () => {
  assert.deepEqual(LICENSE_CATEGORY_ORDER, [
    "project",
    "web-runtime",
    "server-runtime",
    "color-scheme",
    "bundled-character",
    "upstream",
  ]);
  assert.deepEqual(LICENSE_CATEGORY_LABELS, {
    project: "프로젝트",
    "web-runtime": "웹 런타임 라이브러리",
    "server-runtime": "서버 런타임 라이브러리",
    "color-scheme": "내장 컬러 스킴",
    "bundled-character": "번들 캐릭터 자산",
    upstream: "업스트림 · 벤더 구성요소",
  });
  for (const category of LICENSE_CATEGORY_ORDER) {
    assert.equal(typeof LICENSE_CATEGORY_LABELS[category as LicenseCategory], "string");
    assert.ok(LICENSE_CATEGORY_LABELS[category as LicenseCategory].length > 0);
  }

  assert.equal(LICENSE_MANIFEST.schemaVersion, 1);
  assert.equal(LICENSE_MANIFEST.updatedAt, "2027-01-02");
  assert.ok(LICENSE_MANIFEST.entries.length > 0);
  assert.ok(LICENSE_MANIFEST.excluded.length > 0);

  const result = validateLicenseManifest(LICENSE_MANIFEST, texts);
  assert.equal(result.ok, true, result.errors.join(" | "));
  assert.deepEqual(result.errors, []);
});

test("project entry matches the root LICENSE and pyproject version", () => {
  const project = LICENSE_MANIFEST.entries.find(
    (entry) => entry.id === "project-pda",
  );
  assert.ok(project, "project-pda entry must exist");
  assert.equal(project.category, "project");
  assert.equal(project.name, "PDA");
  assert.equal(project.license, "AGPL-3.0");
  assert.equal(project.copyright, "PDA 프로젝트 기여자");
  assert.equal(project.licenseTextId, "agpl-3.0");
  assert.equal(
    project.notes,
    "대응 소스(Corresponding Source)는 배포 시 확정된 경로로 제공됩니다. @pda/live2d-adapter를 포함합니다.",
  );
  assert.equal(Object.hasOwn(project, "sourceUrl"), false);
  assert.equal(project.sourceUrl, undefined);

  const pyproject = fs.readFileSync(
    path.join(repoRoot, "pyproject.toml"),
    "utf8",
  );
  const version = /^version = "([^"]+)"$/m.exec(pyproject)?.[1];
  assert.ok(version, "pyproject.toml must define a version");
  assert.equal(project.version, version);
  assert.equal(project.version, "1.0.28");

  const rootLicense = fs.readFileSync(path.join(repoRoot, "LICENSE"));
  const textAsset = fs.readFileSync(path.join(textsDir, "agpl-3.0.txt"));
  assert.ok(
    textAsset.equals(rootLicense),
    "agpl-3.0.txt must be byte-identical to root LICENSE",
  );
  assert.equal(texts["agpl-3.0"], rootLicense.toString("utf8"));
});

test("local license texts are registered, non-empty, and unmodified", () => {
  const baseTextIds = [
    "agpl-3.0",
    "apache-2.0",
    "mit-commander",
    "mit-katex",
    "mit-pinyin-pro",
    "mit-react",
    "mit-react-dom",
    "mit-scheduler",
  ];
  const allTextFiles = walkTextFiles(textsDir);
  const baseIdsOnDisk = allTextFiles
    .filter((file) => path.dirname(file) === textsDir)
    .map((file) => path.basename(file, ".txt"))
    .sort();
  assert.deepEqual(baseIdsOnDisk, [...baseTextIds].sort());

  const textsSource = fs.readFileSync(
    path.join(licenseDir, "texts.ts"),
    "utf8",
  );
  const serverTextsPath = path.join(licenseDir, "serverTexts.ts");
  const serverTextsSource = fs.existsSync(serverTextsPath)
    ? fs.readFileSync(serverTextsPath, "utf8")
    : "";
  const registrationSources = `${textsSource}\n${serverTextsSource}`;
  const manifestTextIds = new Set(
    LICENSE_MANIFEST.entries.map((entry) => entry.licenseTextId),
  );

  // Every .txt file under texts/ (top-level, schemes/, models/, server/) must
  // be registered by its relative posix path in texts.ts or serverTexts.ts and
  // referenced by a manifest entry.
  const fileById = new Map<string, string>();
  for (const file of allTextFiles) {
    const id = path.basename(file, ".txt");
    assert.equal(
      fileById.has(id),
      false,
      `duplicate license text id "${id}" in ${path.relative(repoRoot, file)}`,
    );
    fileById.set(id, file);
    const registration = relativeTextRegistration(file);
    assert.ok(
      registrationSources.includes(registration),
      `license text ${id} is not registered via ${registration} in texts.ts or serverTexts.ts`,
    );
    assert.ok(
      manifestTextIds.has(id),
      `orphan license text file ${path.relative(repoRoot, file)}`,
    );
  }

  for (const id of baseTextIds) {
    assert.ok(texts[id] !== undefined, `base license text ${id} must exist`);
    assert.ok(texts[id].trim().length > 0, `${id} must not be empty`);
    assert.ok(
      textsSource.includes(`./texts/${id}.txt?raw`),
      `texts.ts must register ${id}`,
    );
    assert.ok(!/<script|<\/script|<!doctype html|<html/i.test(texts[id]));
  }

  for (const entry of LICENSE_MANIFEST.entries) {
    const id = entry.licenseTextId;
    const file = fileById.get(id);
    assert.ok(
      file !== undefined,
      `${entry.id} references missing license text ${id}`,
    );
    assert.ok(texts[id] !== undefined, `license text ${id} must be loaded`);
    assert.ok(texts[id].trim().length > 0, `${id} must not be empty`);
    assert.ok(
      registrationSources.includes(relativeTextRegistration(file)),
      `license text ${id} is not registered by texts.ts or serverTexts.ts`,
    );
    assert.ok(!/<script|<\/script|<!doctype html|<html/i.test(texts[id]));
  }

  assert.equal(texts["apache-2.0"], APACHE_2_0_LICENSE_TEXT);
  assert.equal(
    texts["mit-generic"],
    undefined,
    "scheme MIT notices must not share a generic MIT text",
  );
  assert.equal(fs.existsSync(path.join(textsDir, "mit-generic.txt")), false);

  const verbatimSources: Readonly<Record<string, string>> = {
    "agpl-3.0": path.join(repoRoot, "LICENSE"),
    "mit-commander": path.join(packageDirs.commander, "LICENSE"),
    "mit-katex": path.join(packageDirs.katex, "LICENSE"),
    "mit-pinyin-pro": path.join(packageDirs["pinyin-pro"], "LICENSE"),
    "mit-react": path.join(packageDirs.react, "LICENSE"),
    "mit-react-dom": path.join(packageDirs["react-dom"], "LICENSE"),
    "mit-scheduler": path.join(packageDirs.scheduler, "LICENSE"),
  };
  for (const [id, sourcePath] of Object.entries(verbatimSources)) {
    assert.ok(fs.existsSync(sourcePath), `missing source license ${sourcePath}`);
    assert.ok(
      fs.readFileSync(path.join(textsDir, `${id}.txt`)).equals(
        fs.readFileSync(sourcePath),
      ),
      `${id}.txt must be a verbatim copy of ${sourcePath}`,
    );
  }

  // Bundled character license texts are byte-identical copies of each pack's
  // LICENSE.md.
  const modelLicenseSources: Readonly<Record<string, string>> = {
    "model-hanaka-haru": path.join(
      webRoot,
      "public",
      "models",
      "hanaka-haru",
      "LICENSE.md",
    ),
    "model-iruka": path.join(
      webRoot,
      "public",
      "models",
      "iruka",
      "LICENSE.md",
    ),
    "model-baek-sundeok": path.join(
      webRoot,
      "public",
      "models",
      "baek-sundeok",
      "LICENSE.md",
    ),
  };
  for (const [id, sourcePath] of Object.entries(modelLicenseSources)) {
    assert.ok(fs.existsSync(sourcePath), `missing model license ${sourcePath}`);
    assert.ok(
      fs
        .readFileSync(path.join(textsDir, "models", `${id}.txt`))
        .equals(fs.readFileSync(sourcePath)),
      `${id}.txt must be a byte-identical copy of ${sourcePath}`,
    );
  }

  // The vendored langcore LICENSE matches the project AGPL text after newline
  // and trailing-whitespace normalization.
  const vendorLicensePath = path.join(
    repoRoot,
    "vendor",
    "langcore-live2d-studio",
    "LICENSE",
  );
  assert.ok(
    fs.existsSync(vendorLicensePath),
    "vendor/langcore-live2d-studio/LICENSE must exist",
  );
  assert.equal(
    normalizeLicenseText(fs.readFileSync(vendorLicensePath, "utf8")),
    normalizeLicenseText(texts["agpl-3.0"]),
    "vendor/langcore-live2d-studio/LICENSE must match agpl-3.0.txt after normalization",
  );

  // Each MIT scheme notice carries its own copyright line.
  const schemeTextCopyrights: Readonly<Record<string, string>> = {
    "mit-day-of-seoul": "Copyright (c) Cultr.Camp",
    "mit-catppuccin": "Copyright (c) 2021 Catppuccin",
    "mit-rose-pine": "Copyright (c) 2023 Rosé Pine",
    "mit-flexoki": "Copyright (c) 2023 Steph Ango",
    "mit-kanagawa": "Copyright (c) 2021 Tommaso Laurenzi",
  };
  for (const [id, copyright] of Object.entries(schemeTextCopyrights)) {
    const text = texts[id];
    assert.ok(text !== undefined, `scheme license text ${id} must exist`);
    assert.ok(text.trim().length > 0, `${id} must not be empty`);
    assert.ok(
      text.startsWith("MIT License"),
      `${id} must start with the MIT License title`,
    );
    assert.ok(
      text.includes(copyright),
      `${id} must include "${copyright}"`,
    );
    assert.ok(
      text.includes("Permission is hereby granted, free of charge"),
      `${id} must contain the MIT permission text`,
    );
    const file = fileById.get(id);
    assert.ok(file, `missing file for ${id}`);
    assert.ok(
      textsSource.includes(relativeTextRegistration(file)),
      `texts.ts must register ${id}`,
    );
    assert.ok(!/<script|<\/script|<!doctype html|<html/i.test(text));
  }

  const bananaLicense = path.join(
    packageDirs["banana-live2d-player"],
    "LICENSE.md",
  );
  assert.ok(fs.existsSync(bananaLicense), "banana-live2d-player LICENSE.md must exist");
  assert.ok(
    fs.readFileSync(bananaLicense).equals(
      fs.readFileSync(path.join(textsDir, "agpl-3.0.txt")),
    ),
    "banana-live2d-player LICENSE.md must match agpl-3.0.txt",
  );

  const mediapipeTypes = fs.readFileSync(
    path.join(packageDirs["@mediapipe/tasks-vision"], "vision.d.ts"),
    "utf8",
  );
  assert.ok(mediapipeTypes.includes("Copyright 2022 The MediaPipe Authors"));
  assert.ok(mediapipeTypes.includes("Copyright 2023 The MediaPipe Authors"));
});

test("manifest covers the full production dependency closure", () => {
  assert.deepEqual(
    [...webClosure.keys()].sort(),
    [
      "@mermaid-js/core",
      "@mermaid-js/diagram-agentflow",
      "@mermaid-js/diagram-architecture",
      "@mermaid-js/diagram-block",
      "@mermaid-js/diagram-c4",
      "@mermaid-js/diagram-class",
      "@mermaid-js/diagram-cynefin",
      "@mermaid-js/diagram-er",
      "@mermaid-js/diagram-eventmodeling",
      "@mermaid-js/diagram-flowchart",
      "@mermaid-js/diagram-gantt",
      "@mermaid-js/diagram-gitgraph",
      "@mermaid-js/diagram-info",
      "@mermaid-js/diagram-ishikawa",
      "@mermaid-js/diagram-journey",
      "@mermaid-js/diagram-json",
      "@mermaid-js/diagram-kanban",
      "@mermaid-js/diagram-mindmap",
      "@mermaid-js/diagram-packet",
      "@mermaid-js/diagram-pie",
      "@mermaid-js/diagram-quadrant",
      "@mermaid-js/diagram-radar",
      "@mermaid-js/diagram-railroad",
      "@mermaid-js/diagram-requirement",
      "@mermaid-js/diagram-sankey",
      "@mermaid-js/diagram-sequence",
      "@mermaid-js/diagram-state",
      "@mermaid-js/diagram-timeline",
      "@mermaid-js/diagram-treemap",
      "@mermaid-js/diagram-treeview",
      "@mermaid-js/diagram-usecase",
      "@mermaid-js/diagram-venn",
      "@mermaid-js/diagram-wardley",
      "@mermaid-js/diagram-xychart",
      "@mermaid-js/diagram-zenuml",
      "@mermaid-js/mermaid-base",
      "@mermaid-js/shared",
      "@types/debug",
      "@types/estree",
      "@types/estree-jsx",
      "@types/hast",
      "@types/mdast",
      "@types/ms",
      "@types/unist",
      "@ungap/structured-clone",
      "bail",
      "ccount",
      "character-entities",
      "character-entities-html4",
      "character-entities-legacy",
      "character-reference-invalid",
      "comma-separated-tokens",
      "commander",
      "debug",
      "decode-named-character-reference",
      "dequal",
      "devlop",
      "escape-string-regexp",
      "estree-util-is-identifier-name",
      "extend",
      "hast-util-to-jsx-runtime",
      "hast-util-to-text",
      "hast-util-whitespace",
      "highlight.js",
      "html-url-attributes",
      "inline-style-parser",
      "is-alphabetical",
      "is-alphanumerical",
      "is-decimal",
      "is-hexadecimal",
      "is-plain-obj",
      "katex",
      "longest-streak",
      "lowlight",
      "markdown-table",
      "mdast-util-find-and-replace",
      "mdast-util-from-markdown",
      "mdast-util-gfm",
      "mdast-util-gfm-autolink-literal",
      "mdast-util-gfm-footnote",
      "mdast-util-gfm-strikethrough",
      "mdast-util-gfm-table",
      "mdast-util-gfm-task-list-item",
      "mdast-util-mdx-expression",
      "mdast-util-mdx-jsx",
      "mdast-util-mdxjs-esm",
      "mdast-util-phrasing",
      "mdast-util-to-hast",
      "mdast-util-to-markdown",
      "mdast-util-to-string",
      "mermaid",
      "micromark",
      "micromark-core-commonmark",
      "micromark-extension-gfm",
      "micromark-extension-gfm-autolink-literal",
      "micromark-extension-gfm-footnote",
      "micromark-extension-gfm-strikethrough",
      "micromark-extension-gfm-table",
      "micromark-extension-gfm-tagfilter",
      "micromark-extension-gfm-task-list-item",
      "micromark-factory-destination",
      "micromark-factory-label",
      "micromark-factory-space",
      "micromark-factory-title",
      "micromark-factory-whitespace",
      "micromark-util-character",
      "micromark-util-chunked",
      "micromark-util-classify-character",
      "micromark-util-combine-extensions",
      "micromark-util-decode-numeric-character-reference",
      "micromark-util-decode-string",
      "micromark-util-edit-map",
      "micromark-util-encode",
      "micromark-util-html-tag-name",
      "micromark-util-normalize-identifier",
      "micromark-util-resolve-all",
      "micromark-util-sanitize-uri",
      "micromark-util-subtokenize",
      "micromark-util-symbol",
      "micromark-util-types",
      "ms",
      "parse-entities",
      "property-information",
      "react",
      "react-dom",
      "react-markdown",
      "rehype-highlight",
      "remark-gfm",
      "remark-parse",
      "remark-rehype",
      "remark-stringify",
      "scheduler",
      "space-separated-tokens",
      "stringify-entities",
      "style-to-object",
      "trim-lines",
      "trough",
      "unified",
      "unist-util-is",
      "unist-util-position",
      "unist-util-stringify-position",
      "unist-util-visit",
      "unist-util-visit-parents",
      "vfile",
      "vfile-message",
      "zwitch",
    ],
  );
  assert.deepEqual(
    [...adapterClosure.keys()].sort(),
    ["@mediapipe/tasks-vision", "banana-live2d-player", "pinyin-pro"],
  );
  assert.equal(combinedClosure.size, 149);
  assert.equal(combinedClosure.has("@pda/live2d-adapter"), false);

  const runtimeEntries = LICENSE_MANIFEST.entries.filter(
    (entry) => entry.category === "web-runtime",
  );
  assert.deepEqual(
    runtimeEntries.map((entry) => entry.name).sort(),
    [
      "@mediapipe/tasks-vision",
      "@mermaid-js/core",
      "@mermaid-js/diagram-agentflow",
      "@mermaid-js/diagram-architecture",
      "@mermaid-js/diagram-block",
      "@mermaid-js/diagram-c4",
      "@mermaid-js/diagram-class",
      "@mermaid-js/diagram-cynefin",
      "@mermaid-js/diagram-er",
      "@mermaid-js/diagram-eventmodeling",
      "@mermaid-js/diagram-flowchart",
      "@mermaid-js/diagram-gantt",
      "@mermaid-js/diagram-gitgraph",
      "@mermaid-js/diagram-info",
      "@mermaid-js/diagram-ishikawa",
      "@mermaid-js/diagram-journey",
      "@mermaid-js/diagram-json",
      "@mermaid-js/diagram-kanban",
      "@mermaid-js/diagram-mindmap",
      "@mermaid-js/diagram-packet",
      "@mermaid-js/diagram-pie",
      "@mermaid-js/diagram-quadrant",
      "@mermaid-js/diagram-radar",
      "@mermaid-js/diagram-railroad",
      "@mermaid-js/diagram-requirement",
      "@mermaid-js/diagram-sankey",
      "@mermaid-js/diagram-sequence",
      "@mermaid-js/diagram-state",
      "@mermaid-js/diagram-timeline",
      "@mermaid-js/diagram-treemap",
      "@mermaid-js/diagram-treeview",
      "@mermaid-js/diagram-usecase",
      "@mermaid-js/diagram-venn",
      "@mermaid-js/diagram-wardley",
      "@mermaid-js/diagram-xychart",
      "@mermaid-js/diagram-zenuml",
      "@mermaid-js/mermaid-base",
      "@mermaid-js/shared",
      "@types/debug",
      "@types/estree",
      "@types/estree-jsx",
      "@types/hast",
      "@types/mdast",
      "@types/ms",
      "@types/unist",
      "@ungap/structured-clone",
      "bail",
      "ccount",
      "character-entities",
      "character-entities-html4",
      "character-entities-legacy",
      "character-reference-invalid",
      "comma-separated-tokens",
      "commander",
      "debug",
      "decode-named-character-reference",
      "dequal",
      "devlop",
      "escape-string-regexp",
      "estree-util-is-identifier-name",
      "extend",
      "hast-util-to-jsx-runtime",
      "hast-util-to-text",
      "hast-util-whitespace",
      "highlight.js",
      "html-url-attributes",
      "inline-style-parser",
      "is-alphabetical",
      "is-alphanumerical",
      "is-decimal",
      "is-hexadecimal",
      "is-plain-obj",
      "katex",
      "longest-streak",
      "lowlight",
      "markdown-table",
      "mdast-util-find-and-replace",
      "mdast-util-from-markdown",
      "mdast-util-gfm",
      "mdast-util-gfm-autolink-literal",
      "mdast-util-gfm-footnote",
      "mdast-util-gfm-strikethrough",
      "mdast-util-gfm-table",
      "mdast-util-gfm-task-list-item",
      "mdast-util-mdx-expression",
      "mdast-util-mdx-jsx",
      "mdast-util-mdxjs-esm",
      "mdast-util-phrasing",
      "mdast-util-to-hast",
      "mdast-util-to-markdown",
      "mdast-util-to-string",
      "mermaid",
      "micromark",
      "micromark-core-commonmark",
      "micromark-extension-gfm",
      "micromark-extension-gfm-autolink-literal",
      "micromark-extension-gfm-footnote",
      "micromark-extension-gfm-strikethrough",
      "micromark-extension-gfm-table",
      "micromark-extension-gfm-tagfilter",
      "micromark-extension-gfm-task-list-item",
      "micromark-factory-destination",
      "micromark-factory-label",
      "micromark-factory-space",
      "micromark-factory-title",
      "micromark-factory-whitespace",
      "micromark-util-character",
      "micromark-util-chunked",
      "micromark-util-classify-character",
      "micromark-util-combine-extensions",
      "micromark-util-decode-numeric-character-reference",
      "micromark-util-decode-string",
      "micromark-util-edit-map",
      "micromark-util-encode",
      "micromark-util-html-tag-name",
      "micromark-util-normalize-identifier",
      "micromark-util-resolve-all",
      "micromark-util-sanitize-uri",
      "micromark-util-subtokenize",
      "micromark-util-symbol",
      "micromark-util-types",
      "ms",
      "parse-entities",
      "pinyin-pro",
      "property-information",
      "react",
      "react-dom",
      "react-markdown",
      "rehype-highlight",
      "remark-gfm",
      "remark-parse",
      "remark-rehype",
      "remark-stringify",
      "scheduler",
      "space-separated-tokens",
      "stringify-entities",
      "style-to-object",
      "trim-lines",
      "trough",
      "unified",
      "unist-util-is",
      "unist-util-position",
      "unist-util-stringify-position",
      "unist-util-visit",
      "unist-util-visit-parents",
      "vfile",
      "vfile-message",
      "zwitch",
    ],
  );
  assert.equal(runtimeEntries.length, 148);
  assert.equal(
    runtimeEntries.some((entry) => entry.name === "banana-live2d-player"),
    false,
    "banana-live2d-player is an upstream component, not a web-runtime entry",
  );

  const upstreamEntries = LICENSE_MANIFEST.entries.filter(
    (entry) => entry.category === "upstream",
  );
  const coverageEntries = [...runtimeEntries, ...upstreamEntries];
  const entryByName = new Map<string, LicenseEntry>();
  for (const entry of coverageEntries) {
    assert.equal(
      entryByName.has(entry.name),
      false,
      `duplicate manifest entry name ${entry.name}`,
    );
    entryByName.set(entry.name, entry);
  }
  assert.deepEqual(
    [...entryByName.keys()].sort(),
    [...combinedClosure.keys(), "vendor/langcore-live2d-studio"].sort(),
  );
  assert.equal(
    entryByName.get("banana-live2d-player")?.id,
    "upstream-banana-live2d-player",
  );
  assert.equal(entryByName.get("banana-live2d-player")?.category, "upstream");
  assert.equal(
    LICENSE_MANIFEST.entries.filter(
      (entry) => entry.name === "banana-live2d-player",
    ).length,
    1,
    "banana-live2d-player must appear exactly once in the manifest",
  );

  for (const [name, locked] of combinedClosure) {
    const entry = entryByName.get(name);
    assert.ok(entry, `missing manifest entry for ${name}`);
    assert.equal(entry.version, locked.version, `${name} version must match lockfile`);
    assert.equal(entry.license, locked.license, `${name} license must match lockfile`);
    assert.ok(entry.sourceUrl, `${name} must have a sourceUrl`);
    assert.equal(entry.sourceUrl, EXPECTED_SOURCE_URLS[name]);

    const sourceUrl = new URL(entry.sourceUrl);
    assert.equal(sourceUrl.protocol, "https:");
    assert.ok(
      LICENSE_SOURCE_URL_ALLOWLIST.includes(sourceUrl.hostname),
      `${name} sourceUrl host must be allowlisted`,
    );

    const installedPath = packageDirs[name];
    assert.ok(
      fs.existsSync(path.join(installedPath, "package.json")),
      `${name} must be installed to verify metadata`,
    );
    const installed = readJson<PackageJson>(
      path.join(installedPath, "package.json"),
    );
    assert.equal(installed.version, entry.version, `${name} installed version`);
    const repositoryUrl = normalizeRepositoryUrl(installed.repository);
    if (repositoryUrl) {
      assert.equal(entry.sourceUrl, repositoryUrl, `${name} repository URL`);
    }
  }

  assert.equal(
    LICENSE_MANIFEST.entries.some((entry) => entry.name === "@pda/live2d-adapter"),
    false,
    "@pda/live2d-adapter is project-owned and must not be a web-runtime entry",
  );
});

test("manifest covers the full uv.lock server runtime closure", () => {
  const lock = parseUvLock(
    fs.readFileSync(path.join(repoRoot, "uv.lock"), "utf8"),
  );
  const closure = serverRuntimeClosure(lock);
  const members = new Set(lock.manifest.members);

  assert.equal(lock.manifest.members.length, 22);
  assert.equal(closure.size, 79);
  for (const member of members) {
    assert.equal(
      closure.has(member),
      false,
      `workspace member ${member} must not be a server-runtime package`,
    );
  }
  for (const pkg of lock.packages) {
    if (isWorkspacePackage(pkg, members)) {
      assert.equal(
        closure.has(pkg.name),
        false,
        `workspace package ${pkg.name} must not be a server-runtime package`,
      );
    }
  }
  assert.equal(closure.has("httpx2"), true);
  assert.equal(closure.has("pywin32"), false);
  assert.equal(closure.has("httpx2-jsfetch"), false);

  const errors = serverRuntimeCoverageErrors(closure, LICENSE_MANIFEST, texts);
  assert.deepEqual(errors, []);

  const serverEntries = LICENSE_MANIFEST.entries.filter(
    (entry) => entry.category === "server-runtime",
  );
  assert.equal(serverEntries.length, 79);
  assert.equal(serverEntries.length, closure.size);
  const entryByName = new Map(
    serverEntries.map((entry) => [entry.name, entry]),
  );
  assert.deepEqual(
    [...entryByName.keys()].sort(),
    [...closure.keys()].sort(),
  );
  for (const [name, pkg] of closure) {
    const entry = entryByName.get(name);
    assert.ok(entry, `missing server-runtime entry for ${name}`);
    assert.equal(entry.id, `server-${name}`);
    assert.equal(entry.version, pkg.version, `${name} version must match uv.lock`);
    assert.ok(entry.sourceUrl, `${name} must have a sourceUrl`);
    assert.ok(
      isValidGitHubSourceUrl(entry.sourceUrl),
      `${name} sourceUrl must be a valid https://github.com/... URL`,
    );
    assert.ok(entry.copyright.trim().length > 0, `${name} copyright`);
    assert.ok(entry.license.trim().length > 0, `${name} license`);
    assert.ok(entry.licenseTextId.trim().length > 0, `${name} licenseTextId`);
  }

  const thirdPartyLockNames = lock.packages
    .filter((pkg) => !isWorkspacePackage(pkg, members))
    .map((pkg) => pkg.name);
  const excludedThirdParty = thirdPartyLockNames
    .filter((name) => !closure.has(name))
    .sort();
  assert.deepEqual(excludedThirdParty, [
    "colorama",
    "execnet",
    "fakeredis",
    "httpx2-jsfetch",
    "iniconfig",
    "pluggy",
    "pytest",
    "pytest-xdist",
    "pywin32",
    "ruff",
    "sortedcontainers",
    "ty",
  ]);

  const excludedNames = new Set(
    LICENSE_MANIFEST.excluded.map((exclusion) => exclusion.name),
  );
  const manifestEntryNames = new Set(
    LICENSE_MANIFEST.entries.map((entry) => entry.name),
  );
  for (const name of excludedThirdParty) {
    assert.equal(
      excludedNames.has(name),
      true,
      `${name} must be listed in manifest.excluded`,
    );
    assert.equal(
      manifestEntryNames.has(name),
      false,
      `${name} must not be listed in manifest.entries`,
    );
  }
  for (const name of closure.keys()) {
    assert.equal(
      excludedNames.has(name),
      false,
      `${name} is a server runtime dependency and must not be excluded`,
    );
  }
});

test("server runtime coverage helper reports missing, stale, mismatched, and textless entries", () => {
  const lock = parseUvLock(
    fs.readFileSync(path.join(repoRoot, "uv.lock"), "utf8"),
  );
  const closure = serverRuntimeClosure(lock);
  assert.deepEqual(serverRuntimeCoverageErrors(closure, LICENSE_MANIFEST, texts), []);

  const withNewDependency = new Map(closure);
  withNewDependency.set("new-server-dep", { version: "1.0.0" });
  const missingErrors = serverRuntimeCoverageErrors(
    withNewDependency,
    LICENSE_MANIFEST,
    texts,
  );
  assert.ok(
    missingErrors.some((error) =>
      error.includes("missing license entry for new-server-dep"),
    ),
    missingErrors.join(" | "),
  );

  const staleManifest = cloneLicenseManifest();
  staleManifest.entries.push({
    id: "server-stale-package",
    category: "server-runtime",
    name: "stale-package",
    version: "1.0.0",
    license: "MIT",
    copyright: "Copyright (c) Example",
    licenseTextId: "mit-stale",
    sourceUrl: "https://github.com/example/stale-package",
  });
  const staleErrors = serverRuntimeCoverageErrors(closure, staleManifest, {
    ...texts,
    "mit-stale": "MIT License\n",
  });
  assert.ok(
    staleErrors.some((error) =>
      error.includes("stale license entry for stale-package"),
    ),
    staleErrors.join(" | "),
  );

  const mismatchedManifest = cloneLicenseManifest();
  const fastapiEntry = mismatchedManifest.entries.find(
    (entry) => entry.name === "fastapi",
  );
  assert.ok(fastapiEntry);
  fastapiEntry.version = "0.0.0";
  const mismatchErrors = serverRuntimeCoverageErrors(
    closure,
    mismatchedManifest,
    texts,
  );
  assert.ok(
    mismatchErrors.some((error) =>
      error.includes("version mismatch for fastapi"),
    ),
    mismatchErrors.join(" | "),
  );

  const fastapiTextId = LICENSE_MANIFEST.entries.find(
    (entry) => entry.name === "fastapi",
  )?.licenseTextId;
  assert.ok(fastapiTextId);
  const missingTextMap: Record<string, string> = { ...texts };
  delete missingTextMap[fastapiTextId];
  const missingTextErrors = serverRuntimeCoverageErrors(
    closure,
    LICENSE_MANIFEST,
    missingTextMap,
  );
  assert.ok(
    missingTextErrors.some((error) =>
      error.includes(
        `missing license text "${fastapiTextId}" for fastapi`,
      ),
    ),
    missingTextErrors.join(" | "),
  );
});

test("manifest exclusions cover JS dev, Python dev, platform, and other entries", () => {
  // Direct devDependencies that also ship in the production closure (for
  // example @types/hast and @types/mdast used by react-markdown) are runtime
  // entries and must not be listed as dev exclusions.
  const devNames = new Set(
    [
      ...Object.keys(webPackageJson.devDependencies ?? {}),
      ...Object.keys(adapterPackageJson.devDependencies ?? {}),
    ].filter((name) => !combinedClosure.has(name)),
  );
  const jsDevExclusions = LICENSE_MANIFEST.excluded.filter(
    (exclusion) =>
      exclusion.id.startsWith("dev-") &&
      !exclusion.id.startsWith("dev-python-"),
  );
  assert.deepEqual(
    new Set(jsDevExclusions.map((exclusion) => exclusion.name)),
    devNames,
  );
  for (const exclusion of jsDevExclusions) {
    assert.equal(
      exclusion.reason,
      "개발 전용 의존성 (배포 산출물 미포함)",
      `${exclusion.id} must use the shared JS dev reason`,
    );
  }
  assert.equal(
    new Set(jsDevExclusions.map((exclusion) => exclusion.id)).size,
    jsDevExclusions.length,
  );

  const expectedPythonDevNames = [
    "colorama",
    "execnet",
    "fakeredis",
    "iniconfig",
    "pluggy",
    "pytest",
    "pytest-xdist",
    "ruff",
    "sortedcontainers",
    "ty",
  ];
  const pythonDevExclusions = LICENSE_MANIFEST.excluded.filter((exclusion) =>
    exclusion.id.startsWith("dev-python-"),
  );
  assert.deepEqual(
    pythonDevExclusions.map((exclusion) => exclusion.name).sort(),
    [...expectedPythonDevNames].sort(),
  );
  assert.deepEqual(
    pythonDevExclusions.map((exclusion) => exclusion.id).sort(),
    expectedPythonDevNames.map((name) => `dev-python-${name}`).sort(),
  );
  for (const exclusion of pythonDevExclusions) {
    assert.ok(
      exclusion.reason.includes("개발 전용"),
      `${exclusion.id} reason must mention 개발 전용`,
    );
    assert.ok(exclusion.reason.trim().length > 0);
  }
  assert.equal(
    new Set(pythonDevExclusions.map((exclusion) => exclusion.id)).size,
    pythonDevExclusions.length,
  );

  const platformExclusions = LICENSE_MANIFEST.excluded.filter((exclusion) =>
    exclusion.id.startsWith("platform-"),
  );
  assert.deepEqual(
    platformExclusions.map((exclusion) => exclusion.id).sort(),
    ["platform-httpx2-jsfetch", "platform-pywin32"],
  );
  const platformById = new Map(
    platformExclusions.map((exclusion) => [exclusion.id, exclusion]),
  );
  assert.equal(platformById.get("platform-pywin32")?.name, "pywin32");
  assert.equal(
    platformById.get("platform-httpx2-jsfetch")?.name,
    "httpx2-jsfetch",
  );
  for (const exclusion of platformExclusions) {
    assert.ok(
      exclusion.reason.includes("플랫폼"),
      `${exclusion.id} reason must mention 플랫폼`,
    );
    assert.ok(exclusion.reason.trim().length > 0);
  }

  const otherIds = LICENSE_MANIFEST.excluded
    .map((exclusion) => exclusion.id)
    .filter(
      (id) => !id.startsWith("dev-") && !id.startsWith("platform-"),
    );
  assert.deepEqual(otherIds.sort(), [
    "excluded-custom-color-schemes",
    "excluded-test-assets",
    "excluded-user-character-packs",
    "excluded-vendor-langcore-characters",
    "excluded-vendor-langcore-mediapipe",
    "excluded-vendor-langcore-models",
  ]);

  const otherById = new Map(
    LICENSE_MANIFEST.excluded.map((exclusion) => [exclusion.id, exclusion]),
  );
  const testAssetsExclusion = otherById.get("excluded-test-assets");
  assert.ok(testAssetsExclusion);
  assert.ok(
    testAssetsExclusion.reason.includes(
      "packages/live2d-adapter/fixtures/synthetic/",
    ),
    "excluded-test-assets reason must mention packages/live2d-adapter/fixtures/synthetic/",
  );
  for (const [id, pathFragment] of [
    ["excluded-vendor-langcore-models", "public/model"],
    ["excluded-vendor-langcore-characters", "public/characters"],
    ["excluded-vendor-langcore-mediapipe", "public/mediapipe"],
  ] as const) {
    const exclusion = otherById.get(id);
    assert.ok(exclusion, `${id} exclusion must exist`);
    assert.ok(
      exclusion.name.includes(pathFragment),
      `${id} name must mention ${pathFragment}`,
    );
    assert.ok(exclusion.reason.trim().length > 0);
  }

  const excludedNames = new Set(
    LICENSE_MANIFEST.excluded.map((exclusion) => exclusion.name),
  );
  for (const productionName of combinedClosure.keys()) {
    assert.equal(
      excludedNames.has(productionName),
      false,
      `${productionName} must not be excluded`,
    );
  }
  assert.equal(
    excludedNames.has("httpx2"),
    false,
    "httpx2 is a server runtime dependency and must not be excluded",
  );
  assert.equal(
    new Set(LICENSE_MANIFEST.excluded.map((exclusion) => exclusion.id)).size,
    LICENSE_MANIFEST.excluded.length,
  );
  for (const exclusion of LICENSE_MANIFEST.excluded) {
    assert.ok(exclusion.reason.trim().length > 0);
    assert.ok(exclusion.name.trim().length > 0);
  }
});

test("validation rejects schema, date, entry, and id errors", () => {
  assertInvalid((manifest) => {
    manifest.schemaVersion = 2;
  }, /schemaVersion/);
  assertInvalid((manifest) => {
    manifest.schemaVersion = "1";
  }, /schemaVersion/);
  assertInvalid((manifest) => {
    manifest.updatedAt = "2027-02-30";
  }, /updatedAt/);
  assertInvalid((manifest) => {
    manifest.updatedAt = "2027-1-2";
  }, /updatedAt/);
  assertInvalid((manifest) => {
    manifest.updatedAt = "not-a-date";
  }, /updatedAt/);
  assertInvalid((manifest) => {
    manifest.entries = [];
  }, /entries/);
  assertInvalid((manifest) => {
    (manifest as unknown as Record<string, unknown>).entries = "not an array";
  }, /entries/);
  assertInvalid((manifest) => {
    (manifest as unknown as Record<string, unknown>).excluded = "not an array";
  }, /excluded/);
  assertInvalid((manifest) => {
    manifest.entries[1].id = manifest.entries[0].id;
  }, /duplicate id/);
  assertInvalid((manifest) => {
    manifest.entries[0].id = "Project_PDA";
  }, /kebab-case/);
  assertInvalid((manifest) => {
    manifest.entries[0].id = "project pda";
  }, /kebab-case/);
  assertInvalid((manifest) => {
    manifest.entries[0].category = "unknown";
  }, /category/);

  for (const field of [
    "name",
    "version",
    "license",
    "copyright",
    "licenseTextId",
  ]) {
    assertInvalid((manifest) => {
      delete manifest.entries[0][field];
    }, new RegExp(field));
    assertInvalid((manifest) => {
      manifest.entries[0][field] = "   ";
    }, new RegExp(field));
    assertInvalid((manifest) => {
      manifest.entries[0][field] = ` ${String(manifest.entries[0][field])} `;
    }, /whitespace/);
  }

  assertInvalid((manifest) => {
    manifest.entries[0].license = "MIT License";
  }, /license/);
  assertInvalid((manifest) => {
    manifest.entries[0].license = "MIT; DROP TABLE";
  }, /license/);
  assertInvalid((manifest) => {
    manifest.entries[0].notes = "";
  }, /notes/);
});

test("validation rejects HTML, script, and javascript: in metadata", () => {
  assertInvalid((manifest) => {
    manifest.entries[1].name = "<script>alert(1)</script>";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.entries[1].copyright = "<img src=x onerror=alert(1)>";
  }, /\.copyright/);
  assertInvalid((manifest) => {
    manifest.entries[1].version = "1.0<svg/onload=alert(1)>";
  }, /\.version/);
  assertInvalid((manifest) => {
    manifest.entries[1].notes = "javascript:alert(1)";
  }, /\.notes/);
  assertInvalid((manifest) => {
    manifest.entries[1].license = "MIT<script>";
  }, /\.license/);
  assertInvalid((manifest) => {
    manifest.entries[1].licenseTextId = "<html>";
  }, /\.licenseTextId/);
  assertInvalid((manifest) => {
    manifest.entries[1].name = "<!-- comment -->";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.entries[1].name = "<!DOCTYPE html>";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.entries[1].name = "prefix <script";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.excluded[0].name = "<b>dev</b>";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.excluded[0].reason = "</script>";
  }, /\.reason/);
  assertInvalid((manifest) => {
    manifest.excluded[0].reason = "javascript:alert(1)";
  }, /\.reason/);
});

test("validation allows email addresses in copyright and SPDX expressions", () => {
  const commander = LICENSE_MANIFEST.entries.find(
    (entry) => entry.name === "commander",
  );
  assert.ok(commander);
  assert.equal(
    commander.copyright,
    "Copyright (c) 2011 TJ Holowaychuk <tj@vision-media.ca>",
  );

  assertValid((manifest) => {
    const entry = manifest.entries.find(
      (candidate) => candidate.name === "commander",
    );
    assert.ok(entry);
    entry.copyright = "Copyright (c) 2011 TJ Holowaychuk <tj@vision-media.ca>";
    entry.license = "MIT OR Apache-2.0";
  });
});

test("validation enforces the sourceUrl policy", () => {
  assert.deepEqual(
    [...LICENSE_SOURCE_URL_ALLOWLIST].sort(),
    [
      "catppuccin.com",
      "cultr.camp",
      "github.com",
      "rosepinetheme.com",
      "stephango.com",
    ],
  );
  assert.equal(
    new Set(LICENSE_SOURCE_URL_ALLOWLIST).size,
    LICENSE_SOURCE_URL_ALLOWLIST.length,
  );

  assertInvalid((manifest) => {
    manifest.entries[0].sourceUrl = "https://github.com/example/pda";
  }, /omit sourceUrl/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "http://github.com/react/react";
  }, /https/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "javascript:alert(1)";
  }, /javascript/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://example.com/react";
  }, /allowlist/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl =
      "https://user:pass@github.com/react/react";
  }, /credentials/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://user@github.com/react/react";
  }, /credentials/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://github.com.evil.example/react";
  }, /allowlist/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://github.com:8443/react/react";
  }, /port/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "not-a-url";
  }, /URL/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = " https://github.com/react/react";
  }, /whitespace/);
  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://github.com/react/<script>";
  }, /HTML/);

  assertInvalid((manifest) => {
    manifest.entries[1].sourceUrl = "https://www.stephango.com/flexoki";
  }, /allowlist/);

  for (const allowedUrl of [
    "https://catppuccin.com/palette/",
    "https://cultr.camp/day_of_seoul/",
    "https://rosepinetheme.com/palette/",
    "https://stephango.com/flexoki",
  ]) {
    assertValid((manifest) => {
      manifest.entries[1].sourceUrl = allowedUrl;
    });
  }

  assertValid((manifest) => {
    delete manifest.entries[1].sourceUrl;
  });
  assertValid((manifest) => {
    manifest.entries[1].sourceUrl = "https://github.com/example/repo";
  });
});

test("validation requires local license texts and rejects HTML in them", () => {
  assertInvalid((manifest) => {
    manifest.entries[0].licenseTextId = "missing-text";
  }, /missing/);
  assertInvalid((manifest) => {
    manifest.entries[0].licenseTextId = "constructor";
  }, /missing/);
  assertInvalid(() => {}, /missing/, {});
  assertInvalid(
    () => {},
    /empty/,
    { ...texts, "agpl-3.0": "   " },
  );
  for (const snippet of [
    "<script>alert(1)</script>",
    "</script>",
    "<!doctype html>",
    "<html>",
  ]) {
    assertInvalid(
      () => {},
      /forbidden HTML\/script/,
      { ...texts, "agpl-3.0": `license text ${snippet}` },
    );
  }
});

test("validation rejects invalid excluded entries", () => {
  assertInvalid((manifest) => {
    manifest.excluded[1].id = manifest.excluded[0].id;
  }, /duplicate id/);
  assertInvalid((manifest) => {
    manifest.excluded[0].id = "";
  }, /\.id/);
  assertInvalid((manifest) => {
    manifest.excluded[0].name = "";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.excluded[0].reason = "   ";
  }, /\.reason/);
  assertInvalid((manifest) => {
    manifest.excluded[0].name = "<script>x</script>";
  }, /\.name/);
  assertInvalid((manifest) => {
    manifest.excluded[0].reason = "javascript:alert(1)";
  }, /\.reason/);
});

test("validateLicenseManifest never throws on malformed input", () => {
  for (const value of [null, undefined, 1, "x", [], {}]) {
    const result = validateLicenseManifest(
      value as unknown as LicenseManifest,
      texts,
    );
    assert.equal(result.ok, false);
    assert.ok(result.errors.length > 0);
  }
  const missingTexts = validateLicenseManifest(
    LICENSE_MANIFEST,
    null as unknown as Readonly<Record<string, string>>,
  );
  assert.equal(missingTexts.ok, false);
  assert.ok(missingTexts.errors.length > 0);
});

test("color-scheme entries match BUILTIN_THEME_LICENSE_NOTICES 1:1", () => {
  assert.deepEqual(
    COLOR_SCHEME_ENTRIES.map((entry) => entry.id),
    [
      "color-scheme-day-of-seoul",
      "color-scheme-catppuccin",
      "color-scheme-rose-pine",
      "color-scheme-flexoki",
      "color-scheme-tokyo-night",
      "color-scheme-kanagawa",
    ],
  );
  assert.deepEqual(
    COLOR_SCHEME_ENTRIES.map((entry) => entry.name),
    [
      "Day of Seoul",
      "Catppuccin",
      "Rosé Pine",
      "Flexoki",
      "Tokyo Night",
      "Kanagawa",
    ],
  );
  assert.equal(COLOR_SCHEME_ENTRIES.length, BUILTIN_THEME_LICENSE_NOTICES.length);
  assert.equal(COLOR_SCHEME_ENTRIES.length, 6);
  assert.equal(
    BUILTIN_THEME_LICENSE_NOTICES.some((notice) => notice.scheme === "Affection"),
    false,
  );
  assert.equal(
    COLOR_SCHEME_ENTRIES.some(
      (entry) => entry.id.includes("affection") || entry.name === "Affection",
    ),
    false,
  );

  for (let index = 0; index < BUILTIN_THEME_LICENSE_NOTICES.length; index += 1) {
    const notice = BUILTIN_THEME_LICENSE_NOTICES[index];
    const entry = COLOR_SCHEME_ENTRIES[index];
    const slug = slugifySchemeName(notice.scheme);
    assert.equal(entry.category, "color-scheme");
    assert.equal(entry.id, `color-scheme-${slug}`);
    assert.equal(entry.name, notice.scheme);
    assert.equal(entry.license, notice.license);
    assert.equal(entry.copyright, notice.attribution);
    assert.equal(entry.sourceUrl, notice.sourceUrl);
    assert.ok(entry.version.trim().length > 0);
    assert.deepEqual(
      colorSchemeEntryForNotice(notice, BUILTIN_THEME_PRESETS),
      entry,
      `${notice.scheme} entry must be derived from its notice`,
    );
    if (notice.license === "Apache-2.0") {
      assert.equal(entry.licenseTextId, "apache-2.0");
      assert.equal(texts[entry.licenseTextId], APACHE_2_0_LICENSE_TEXT);
    } else {
      assert.equal(entry.license, "MIT");
      assert.equal(entry.licenseTextId, `mit-${slug}`);
      assert.ok(texts[entry.licenseTextId]?.includes(notice.attribution));
    }
  }

  const dayOfSeoul = COLOR_SCHEME_ENTRIES[0];
  assert.equal(dayOfSeoul.id, "color-scheme-day-of-seoul");
  assert.equal(dayOfSeoul.name, "Day of Seoul");
  assert.equal(dayOfSeoul.license, "MIT");
  assert.equal(dayOfSeoul.copyright, "Copyright (c) Cultr.Camp");
  assert.equal(dayOfSeoul.sourceUrl, "https://cultr.camp/day_of_seoul/");
  assert.equal(dayOfSeoul.licenseTextId, "mit-day-of-seoul");

  const tokyoNight = COLOR_SCHEME_ENTRIES.find(
    (entry) => entry.id === "color-scheme-tokyo-night",
  );
  assert.ok(tokyoNight);
  assert.equal(tokyoNight.name, "Tokyo Night");
  assert.equal(tokyoNight.license, "Apache-2.0");
  assert.equal(tokyoNight.licenseTextId, "apache-2.0");
  assert.equal(tokyoNight.copyright, TOKYO_NIGHT_ATTRIBUTION);
  assert.equal(texts[tokyoNight.licenseTextId], APACHE_2_0_LICENSE_TEXT);

  const manifestSchemes = LICENSE_MANIFEST.entries.filter(
    (entry) => entry.category === "color-scheme",
  );
  assert.equal(manifestSchemes.length, 6);
  assert.deepEqual(manifestSchemes, [...COLOR_SCHEME_ENTRIES]);

  const source = stripTsComments(
    fs.readFileSync(path.join(licenseDir, "entries", "colorSchemes.ts"), "utf8"),
  );
  assert.ok(source.includes("BUILTIN_THEME_LICENSE_NOTICES"));
  assert.equal(
    /https?:\/\//.test(source),
    false,
    "colorSchemes.ts must not hardcode source URLs",
  );
  for (const scheme of [
    "Day of Seoul",
    "Catppuccin",
    "Rosé Pine",
    "Flexoki",
    "Tokyo Night",
    "Kanagawa",
  ]) {
    assert.equal(
      source.includes(scheme),
      false,
      `colorSchemes.ts must not hardcode scheme name ${scheme}`,
    );
  }

  assert.deepEqual(
    colorSchemeCoverageErrors(
      BUILTIN_THEME_LICENSE_NOTICES,
      BUILTIN_THEME_PRESETS,
      LICENSE_MANIFEST,
      texts,
    ),
    [],
  );
});

test("color-scheme coverage helper detects new schemes without notices and stale entries", () => {
  assert.deepEqual(
    colorSchemeCoverageErrors(
      BUILTIN_THEME_LICENSE_NOTICES,
      BUILTIN_THEME_PRESETS,
      LICENSE_MANIFEST,
      texts,
    ),
    [],
  );

  // A new built-in scheme added without a license notice fails coverage.
  const extendedPresets = [...BUILTIN_THEME_PRESETS, { scheme: "Solarized" }];
  const missingNoticeErrors = colorSchemeCoverageErrors(
    BUILTIN_THEME_LICENSE_NOTICES,
    extendedPresets,
    LICENSE_MANIFEST,
    texts,
  );
  assert.ok(
    missingNoticeErrors.some((error) =>
      error.includes("missing license notice for built-in scheme Solarized"),
    ),
    missingNoticeErrors.join(" | "),
  );

  // A new notice without a manifest entry fails coverage.
  const solarizedNotice: BuiltinThemeLicenseNotice = {
    scheme: "Solarized",
    sourceUrl: "https://stephango.com/solarized",
    license: "MIT",
    attribution: "Copyright (c) Ethan Schoonover",
    notice:
      "Palette source: https://stephango.com/solarized · MIT License · Copyright (c) Ethan Schoonover",
    source: {
      scheme: "Solarized",
      reference: "altercation/solarized",
      license: "MIT",
      attribution: "Copyright (c) Ethan Schoonover",
    },
  };
  const extendedTexts = {
    ...texts,
    "mit-solarized":
      "MIT License\n\nCopyright (c) Ethan Schoonover\n\nPermission is hereby granted, free of charge\n",
  };
  const missingEntryErrors = colorSchemeCoverageErrors(
    [...BUILTIN_THEME_LICENSE_NOTICES, solarizedNotice],
    extendedPresets,
    LICENSE_MANIFEST,
    extendedTexts,
  );
  assert.ok(
    missingEntryErrors.some((error) =>
      error.includes(
        "missing license entry for Solarized (color-scheme-solarized)",
      ),
    ),
    missingEntryErrors.join(" | "),
  );

  // Missing license text fails coverage.
  const missingTextMap = { ...texts };
  delete missingTextMap["mit-catppuccin"];
  const missingTextErrors = colorSchemeCoverageErrors(
    BUILTIN_THEME_LICENSE_NOTICES,
    BUILTIN_THEME_PRESETS,
    LICENSE_MANIFEST,
    missingTextMap,
  );
  assert.ok(
    missingTextErrors.some((error) =>
      error.includes('missing license text "mit-catppuccin" for Catppuccin'),
    ),
    missingTextErrors.join(" | "),
  );

  // Stale manifest entry fails coverage.
  const staleManifest = cloneLicenseManifest();
  staleManifest.entries.push({
    id: "color-scheme-stale",
    category: "color-scheme",
    name: "Stale Scheme",
    version: "1.0.0",
    license: "MIT",
    copyright: "Copyright (c) Stale",
    licenseTextId: "mit-stale",
    sourceUrl: "https://stephango.com/stale",
  });
  const staleErrors = colorSchemeCoverageErrors(
    BUILTIN_THEME_LICENSE_NOTICES,
    BUILTIN_THEME_PRESETS,
    staleManifest,
    { ...texts, "mit-stale": "MIT License\n\nCopyright (c) Stale\n" },
  );
  assert.ok(
    staleErrors.some((error) =>
      error.includes("stale license entry color-scheme-stale"),
    ),
    staleErrors.join(" | "),
  );

  // Field mismatches fail coverage.
  const mismatchedManifest = cloneLicenseManifest();
  const dayEntry = mismatchedManifest.entries.find(
    (entry) => entry.id === "color-scheme-day-of-seoul",
  );
  assert.ok(dayEntry);
  dayEntry.sourceUrl = "https://github.com/CultrCamp/day_of_seoul";
  const mismatchErrors = colorSchemeCoverageErrors(
    BUILTIN_THEME_LICENSE_NOTICES,
    BUILTIN_THEME_PRESETS,
    mismatchedManifest,
    texts,
  );
  assert.ok(
    mismatchErrors.some((error) =>
      error.includes("sourceUrl mismatch for Day of Seoul"),
    ),
    mismatchErrors.join(" | "),
  );
});

test("bundled-character entries match public/models pack.json and LICENSE.md 1:1", () => {
  const vendorModels = parseVendorModels();
  assert.deepEqual(
    vendorModels.map((row) => row.id).sort(),
    ["baek-sundeok", "hanaka-haru", "iruka"],
  );

  const models = readBundledModels();
  assert.deepEqual(
    models.map((model) => model.id),
    ["baek-sundeok", "hanaka-haru", "iruka"],
  );
  assert.equal(models.length, 3);

  assert.deepEqual(
    BUNDLED_CHARACTER_ENTRIES.map((entry) => entry.id),
    ["character-hanaka-haru", "character-iruka", "character-baek-sundeok"],
  );
  assert.deepEqual(
    BUNDLED_CHARACTER_ENTRIES.map((entry) => entry.name),
    ["하나카 하루 (Hanaka Haru)", "iRUKA (이루카)", "백순덕"],
  );

  const manifestBundled = LICENSE_MANIFEST.entries.filter(
    (entry) => entry.category === "bundled-character",
  );
  assert.equal(manifestBundled.length, 3);
  assert.deepEqual(manifestBundled, [...BUNDLED_CHARACTER_ENTRIES]);

  const modelsRoot = path.join(webRoot, "public", "models");
  for (const entry of BUNDLED_CHARACTER_ENTRIES) {
    const modelId = entry.id.replace(/^character-/, "");
    const model = models.find((candidate) => candidate.id === modelId);
    assert.ok(model, `missing public/models pack for ${entry.id}`);
    const vendor = vendorModels.find((row) => row.id === modelId);
    assert.ok(vendor, `missing vendor/ASSET_MANIFEST.md §3 row for ${modelId}`);
    const pack = readJson<BundledPackJson>(
      path.join(modelsRoot, modelId, "pack.json"),
    );

    assert.equal(entry.category, "bundled-character");
    assert.equal(entry.license, "CC-BY-NC-ND-4.0");
    assert.equal(entry.license, pack.license);
    assert.equal(entry.license, vendor.license);
    assert.equal(entry.copyright, "Copyright fregmented");
    assert.equal(entry.copyright, `Copyright ${vendor.author}`);
    assert.equal(entry.sourceUrl, vendor.sourceUrl);
    assert.equal(
      normalizeDisplayName(entry.name),
      normalizeDisplayName(vendor.displayName),
    );
    assert.equal(entry.licenseTextId, `model-${modelId}`);
    assert.ok(entry.version.trim().length > 0);
    assert.ok(
      entry.notes?.includes(`모델 ID: ${modelId}`),
      `${entry.id} notes must contain 모델 ID: ${modelId}`,
    );
    const shortCommit = vendor.commit.slice(0, 7);
    assert.ok(
      `${entry.version}\n${entry.notes ?? ""}`.includes(shortCommit),
      `${entry.id} must record pinned commit ${shortCommit}`,
    );

    const licenseBytes = fs.readFileSync(
      path.join(modelsRoot, modelId, "LICENSE.md"),
    );
    const textBytes = fs.readFileSync(
      path.join(textsDir, "models", `model-${modelId}.txt`),
    );
    assert.ok(
      textBytes.equals(licenseBytes),
      `model-${modelId}.txt must be byte-identical to public/models/${modelId}/LICENSE.md`,
    );
    assert.equal(texts[entry.licenseTextId], licenseBytes.toString("utf8"));
    assert.ok(
      licenseBytes.toString("utf8").includes("CC BY-NC-ND 4.0"),
      `public/models/${modelId}/LICENSE.md must state CC BY-NC-ND 4.0`,
    );
  }

  assert.deepEqual(
    bundledCharacterCoverageErrors(models, LICENSE_MANIFEST, texts),
    [],
  );
});

test("bundled-character coverage helper detects new packs without entries and stale entries", () => {
  const models = readBundledModels();
  assert.deepEqual(
    bundledCharacterCoverageErrors(models, LICENSE_MANIFEST, texts),
    [],
  );

  // A new bundled character pack without a manifest entry fails coverage.
  const newModel: BundledModelRecord = {
    id: "new-character",
    displayName: "New Character",
    license: "CC-BY-NC-ND-4.0",
    copyright: "Copyright fregmented",
    sourceUrl: "https://github.com/fregmented/new-character",
    commit: "0123456789abcdef0123456789abcdef01234567",
    licenseText: "# License — New Character\n",
  };
  const missingEntryErrors = bundledCharacterCoverageErrors(
    [...models, newModel],
    LICENSE_MANIFEST,
    { ...texts, "model-new-character": newModel.licenseText },
  );
  assert.ok(
    missingEntryErrors.some((error) =>
      error.includes(
        "missing license entry for new-character (character-new-character)",
      ),
    ),
    missingEntryErrors.join(" | "),
  );

  // Missing license text fails coverage.
  const missingTextMap = { ...texts };
  delete missingTextMap["model-iruka"];
  const missingTextErrors = bundledCharacterCoverageErrors(
    models,
    LICENSE_MANIFEST,
    missingTextMap,
  );
  assert.ok(
    missingTextErrors.some((error) =>
      error.includes('missing license text "model-iruka" for iruka'),
    ),
    missingTextErrors.join(" | "),
  );

  // License text that differs from LICENSE.md fails coverage.
  const mismatchTextMap = {
    ...texts,
    "model-iruka": `${texts["model-iruka"]}\n`,
  };
  const mismatchErrors = bundledCharacterCoverageErrors(
    models,
    LICENSE_MANIFEST,
    mismatchTextMap,
  );
  assert.ok(
    mismatchErrors.some((error) =>
      error.includes(
        'license text "model-iruka" for iruka must equal public/models/iruka/LICENSE.md',
      ),
    ),
    mismatchErrors.join(" | "),
  );

  // A pack.json license that differs from the manifest fails coverage.
  const wrongLicenseModels = models.map((model) =>
    model.id === "iruka" ? { ...model, license: "MIT" } : model,
  );
  const licenseErrors = bundledCharacterCoverageErrors(
    wrongLicenseModels,
    LICENSE_MANIFEST,
    texts,
  );
  assert.ok(
    licenseErrors.some((error) =>
      error.includes("license mismatch for iruka"),
    ),
    licenseErrors.join(" | "),
  );

  // Stale manifest entry fails coverage.
  const staleManifest = cloneLicenseManifest();
  staleManifest.entries.push({
    id: "character-stale",
    category: "bundled-character",
    name: "Stale Character",
    version: "1.0.0",
    license: "CC-BY-NC-ND-4.0",
    copyright: "Copyright fregmented",
    licenseTextId: "model-stale",
    sourceUrl: "https://github.com/fregmented/stale",
    notes: "모델 ID: stale",
  });
  const staleErrors = bundledCharacterCoverageErrors(
    models,
    staleManifest,
    { ...texts, "model-stale": "License\n" },
  );
  assert.ok(
    staleErrors.some((error) =>
      error.includes("stale license entry character-stale"),
    ),
    staleErrors.join(" | "),
  );
});

test("upstream entries match vendor/ASSET_MANIFEST.md §1", () => {
  const components = parseVendorUpstreamComponents();
  assert.deepEqual(
    components.map((component) => component.name),
    ["vendor/langcore-live2d-studio", "banana-live2d-player"],
  );
  assert.deepEqual(
    UPSTREAM_ENTRIES.map((entry) => entry.id),
    ["upstream-langcore-live2d-studio", "upstream-banana-live2d-player"],
  );
  assert.deepEqual(
    UPSTREAM_ENTRIES.map((entry) => entry.name),
    ["vendor/langcore-live2d-studio", "banana-live2d-player"],
  );

  const manifestUpstream = LICENSE_MANIFEST.entries.filter(
    (entry) => entry.category === "upstream",
  );
  assert.equal(manifestUpstream.length, 2);
  assert.deepEqual(manifestUpstream, [...UPSTREAM_ENTRIES]);

  for (const entry of UPSTREAM_ENTRIES) {
    const component = components.find(
      (candidate) => candidate.name === entry.name,
    );
    assert.ok(component, `missing ASSET_MANIFEST §1 row for ${entry.name}`);
    assert.equal(entry.category, "upstream");
    assert.equal(entry.license, "AGPL-3.0-only");
    assert.equal(entry.license, component.license);
    assert.equal(entry.licenseTextId, "agpl-3.0");
    assert.equal(entry.sourceUrl, component.sourceUrl);
    assert.ok(entry.version.trim().length > 0);
    assert.ok(entry.copyright.trim().length > 0);
    const shortPin =
      component.pin.length > 7 ? component.pin.slice(0, 7) : component.pin;
    assert.ok(
      `${entry.version}\n${entry.notes ?? ""}`.includes(shortPin),
      `${entry.id} must record pinned ${shortPin}`,
    );
  }

  const bananaEntries = LICENSE_MANIFEST.entries.filter(
    (entry) => entry.name === "banana-live2d-player",
  );
  assert.equal(
    bananaEntries.length,
    1,
    "banana-live2d-player must appear exactly once in the manifest",
  );
  assert.equal(bananaEntries[0].id, "upstream-banana-live2d-player");
  assert.equal(bananaEntries[0].category, "upstream");
  assert.equal(
    LICENSE_MANIFEST.entries.some(
      (entry) =>
        entry.category === "web-runtime" &&
        entry.name === "banana-live2d-player",
    ),
    false,
  );

  const excludedById = new Map(
    LICENSE_MANIFEST.excluded.map((exclusion) => [exclusion.id, exclusion]),
  );
  for (const [id, pathFragment] of [
    ["excluded-vendor-langcore-models", "public/model"],
    ["excluded-vendor-langcore-characters", "public/characters"],
    ["excluded-vendor-langcore-mediapipe", "public/mediapipe"],
  ] as const) {
    const exclusion = excludedById.get(id);
    assert.ok(exclusion, `${id} exclusion must exist`);
    assert.ok(
      exclusion.name.includes(pathFragment),
      `${id} name must mention ${pathFragment}`,
    );
    assert.ok(exclusion.reason.trim().length > 0);
  }

  assert.deepEqual(
    upstreamCoverageErrors(components, LICENSE_MANIFEST, texts),
    [],
  );
});

test("upstream coverage helper detects new vendor components and stale entries", () => {
  const components = parseVendorUpstreamComponents();
  assert.deepEqual(
    upstreamCoverageErrors(components, LICENSE_MANIFEST, texts),
    [],
  );

  // A new vendor component without a manifest entry fails coverage.
  const newComponent: VendorComponentRecord = {
    name: "vendor/new-upstream",
    sourceUrl: "https://github.com/example/new-upstream",
    pin: "abcdef0123456789",
    license: "AGPL-3.0-only",
  };
  const missingEntryErrors = upstreamCoverageErrors(
    [...components, newComponent],
    LICENSE_MANIFEST,
    texts,
  );
  assert.ok(
    missingEntryErrors.some((error) =>
      error.includes(
        "missing license entry for vendor/new-upstream (upstream-new-upstream)",
      ),
    ),
    missingEntryErrors.join(" | "),
  );

  // Missing AGPL license text fails coverage.
  const missingTextMap = { ...texts };
  delete missingTextMap["agpl-3.0"];
  const missingTextErrors = upstreamCoverageErrors(
    components,
    LICENSE_MANIFEST,
    missingTextMap,
  );
  assert.ok(
    missingTextErrors.some((error) =>
      error.includes('missing license text "agpl-3.0"'),
    ),
    missingTextErrors.join(" | "),
  );

  // Stale manifest entry fails coverage.
  const staleManifest = cloneLicenseManifest();
  staleManifest.entries.push({
    id: "upstream-stale-component",
    category: "upstream",
    name: "stale-component",
    version: "1.0.0",
    license: "AGPL-3.0-only",
    copyright: "Copyright (c) Stale",
    licenseTextId: "agpl-3.0",
    sourceUrl: "https://github.com/example/stale-component",
    notes: "고정 버전: 1.0.0",
  });
  const staleErrors = upstreamCoverageErrors(
    components,
    staleManifest,
    texts,
  );
  assert.ok(
    staleErrors.some((error) =>
      error.includes("stale license entry upstream-stale-component"),
    ),
    staleErrors.join(" | "),
  );
});
