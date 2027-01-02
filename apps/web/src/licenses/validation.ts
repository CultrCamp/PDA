import { LICENSE_CATEGORY_ORDER } from "./types.ts";
import type {
  LicenseEntry,
  LicenseExclusion,
  LicenseManifest,
  LicenseValidationResult,
} from "./types.ts";

// Hostnames that may appear in `sourceUrl`. Only verified official upstream
// repositories belong here. URLs must also use https without credentials.
export const LICENSE_SOURCE_URL_ALLOWLIST: readonly string[] = Object.freeze([
  "catppuccin.com",
  "cultr.camp",
  "github.com",
  "rosepinetheme.com",
  "stephango.com",
]);

const ALLOWED_SOURCE_HOSTS: ReadonlySet<string> = new Set(
  LICENSE_SOURCE_URL_ALLOWLIST,
);
const VALID_CATEGORIES: ReadonlySet<string> = new Set(LICENSE_CATEGORY_ORDER);

const KEBAB_CASE_ID = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const SPDX_LIKE =
  /^[A-Za-z0-9][A-Za-z0-9.+-]*(?: (?:AND|OR|WITH) [A-Za-z0-9][A-Za-z0-9.+-]*)*$/;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

// Tag-aware markup detection: `<tj@vision-media.ca>` is an email address, not
// an HTML tag, because the name is followed by `@` instead of whitespace,
// `/`, or `>`.
const HTML_TAG = /<\/?[A-Za-z][A-Za-z0-9-]*(?=[\s/>]|$)/;
const HTML_DECLARATION = /<[!?]/;
const JAVASCRIPT_SCHEME = /javascript\s*:/i;
const FORBIDDEN_LICENSE_TEXT_PATTERNS: readonly RegExp[] = [
  /<script/i,
  /<\/script/i,
  /<!doctype\s+html/i,
  /<html/i,
];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function hasUnsafeMarkup(value: string): boolean {
  return (
    HTML_TAG.test(value) ||
    HTML_DECLARATION.test(value) ||
    JAVASCRIPT_SCHEME.test(value)
  );
}

function requireText(
  value: unknown,
  label: string,
  errors: string[],
): value is string {
  if (typeof value !== "string" || value.trim().length === 0) {
    errors.push(`${label}: must be a non-empty string`);
    return false;
  }
  if (value !== value.trim()) {
    errors.push(`${label}: must not have surrounding whitespace`);
    return false;
  }
  if (hasUnsafeMarkup(value)) {
    errors.push(`${label}: must not contain HTML, script, or javascript: text`);
    return false;
  }
  return true;
}

function validateIsoDate(value: unknown, errors: string[]): void {
  if (typeof value !== "string" || !ISO_DATE.test(value)) {
    errors.push("updatedAt: must be a YYYY-MM-DD date");
    return;
  }
  const parsed = new Date(`${value}T00:00:00.000Z`);
  if (
    Number.isNaN(parsed.getTime()) ||
    parsed.toISOString().slice(0, 10) !== value
  ) {
    errors.push("updatedAt: must be a valid UTC calendar date");
  }
}

function validateSourceUrl(
  value: unknown,
  label: string,
  errors: string[],
): void {
  if (typeof value !== "string" || value.trim().length === 0) {
    errors.push(`${label}: sourceUrl must be a non-empty string`);
    return;
  }
  if (value !== value.trim()) {
    errors.push(`${label}: sourceUrl must not have surrounding whitespace`);
    return;
  }
  if (/\s/.test(value)) {
    errors.push(`${label}: sourceUrl must not contain whitespace`);
    return;
  }
  if (hasUnsafeMarkup(value)) {
    errors.push(`${label}: sourceUrl must not contain HTML, script, or javascript: text`);
    return;
  }
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    errors.push(`${label}: sourceUrl must be a valid URL`);
    return;
  }
  if (url.protocol !== "https:") {
    errors.push(`${label}: sourceUrl must use https:`);
  }
  if (url.username !== "" || url.password !== "") {
    errors.push(`${label}: sourceUrl must not contain credentials`);
  }
  if (url.port !== "") {
    errors.push(`${label}: sourceUrl must not specify a port`);
  }
  if (!ALLOWED_SOURCE_HOSTS.has(url.hostname.toLowerCase())) {
    errors.push(`${label}: sourceUrl host is not in the allowlist`);
  }
}

function validateLicenseText(
  licenseTextId: string,
  texts: Readonly<Record<string, string>>,
  label: string,
  errors: string[],
): void {
  if (!Object.prototype.hasOwnProperty.call(texts, licenseTextId)) {
    errors.push(`${label}: license text "${licenseTextId}" is missing`);
    return;
  }
  const text = texts[licenseTextId];
  if (typeof text !== "string" || text.trim().length === 0) {
    errors.push(`${label}: license text "${licenseTextId}" is empty`);
    return;
  }
  for (const pattern of FORBIDDEN_LICENSE_TEXT_PATTERNS) {
    if (pattern.test(text)) {
      errors.push(
        `${label}: license text "${licenseTextId}" contains forbidden HTML/script markup`,
      );
      return;
    }
  }
}

function validateEntry(
  entry: unknown,
  index: number,
  seenIds: Set<string>,
  texts: Readonly<Record<string, string>>,
  errors: string[],
): void {
  const baseLabel = `entries[${index}]`;
  if (!isRecord(entry)) {
    errors.push(`${baseLabel}: must be an object`);
    return;
  }

  const idLabel = `${baseLabel}.id`;
  if (
    typeof entry.id !== "string" ||
    entry.id.trim().length === 0 ||
    !KEBAB_CASE_ID.test(entry.id)
  ) {
    errors.push(`${idLabel}: must be a non-empty kebab-case id`);
  } else if (seenIds.has(entry.id)) {
    errors.push(`${idLabel}: duplicate id "${entry.id}"`);
  } else {
    seenIds.add(entry.id);
  }

  const label = typeof entry.id === "string" ? `entries[${entry.id}]` : baseLabel;

  if (
    typeof entry.category !== "string" ||
    !VALID_CATEGORIES.has(entry.category)
  ) {
    errors.push(`${label}.category: must be a valid license category`);
  }

  requireText(entry.name, `${label}.name`, errors);
  requireText(entry.version, `${label}.version`, errors);
  const hasLicense = requireText(entry.license, `${label}.license`, errors);
  if (
    hasLicense &&
    typeof entry.license === "string" &&
    !SPDX_LIKE.test(entry.license)
  ) {
    errors.push(`${label}.license: must be an SPDX-like license identifier`);
  }
  requireText(entry.copyright, `${label}.copyright`, errors);
  const hasTextId = requireText(
    entry.licenseTextId,
    `${label}.licenseTextId`,
    errors,
  );
  if (hasTextId && typeof entry.licenseTextId === "string") {
    validateLicenseText(entry.licenseTextId, texts, label, errors);
  }

  if (entry.notes !== undefined) {
    requireText(entry.notes, `${label}.notes`, errors);
  }

  if (entry.sourceUrl !== undefined) {
    if (entry.category === "project") {
      errors.push(`${label}.sourceUrl: project entry must omit sourceUrl`);
    } else {
      validateSourceUrl(entry.sourceUrl, label, errors);
    }
  }
}

function validateExclusion(
  exclusion: unknown,
  index: number,
  seenIds: Set<string>,
  errors: string[],
): void {
  const label = `excluded[${index}]`;
  if (!isRecord(exclusion)) {
    errors.push(`${label}: must be an object`);
    return;
  }
  if (
    typeof exclusion.id !== "string" ||
    exclusion.id.trim().length === 0 ||
    hasUnsafeMarkup(exclusion.id)
  ) {
    errors.push(`${label}.id: must be a non-empty safe string`);
  } else if (seenIds.has(exclusion.id)) {
    errors.push(`${label}.id: duplicate id "${exclusion.id}"`);
  } else {
    seenIds.add(exclusion.id);
  }
  requireText(exclusion.name, `${label}.name`, errors);
  requireText(exclusion.reason, `${label}.reason`, errors);
}

export function validateLicenseManifest(
  manifest: LicenseManifest,
  texts: Readonly<Record<string, string>>,
): LicenseValidationResult {
  const errors: string[] = [];
  try {
    if (!isRecord(manifest)) {
      return { ok: false, errors: ["manifest: must be an object"] };
    }
    const candidate = manifest as unknown as Record<string, unknown>;
    const textMap: Readonly<Record<string, string>> = isRecord(texts)
      ? (texts as Readonly<Record<string, string>>)
      : {};

    if (candidate.schemaVersion !== 1) {
      errors.push("schemaVersion: must be 1");
    }
    validateIsoDate(candidate.updatedAt, errors);

    if (!Array.isArray(candidate.entries)) {
      errors.push("entries: must be an array");
    } else if (candidate.entries.length === 0) {
      errors.push("entries: must contain at least one entry");
    } else {
      const seenIds = new Set<string>();
      candidate.entries.forEach((entry, index) => {
        validateEntry(entry, index, seenIds, textMap, errors);
      });
    }

    if (!Array.isArray(candidate.excluded)) {
      errors.push("excluded: must be an array");
    } else {
      const seenIds = new Set<string>();
      candidate.excluded.forEach((exclusion, index) => {
        validateExclusion(exclusion, index, seenIds, errors);
      });
    }
  } catch (error) {
    errors.push(
      `manifest: validation failed unexpectedly (${error instanceof Error ? error.message : String(error)})`,
    );
  }
  return { ok: errors.length === 0, errors: Object.freeze(errors) };
}

// Re-exported for callers that only import from validation.
export type { LicenseEntry, LicenseExclusion, LicenseManifest };
