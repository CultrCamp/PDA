import { t } from "../i18n/store.ts";

export const LICENSE_CATEGORY_ORDER = [
  "project",
  "web-runtime",
  "server-runtime",
  "color-scheme",
  "bundled-character",
  "upstream",
] as const;

export type LicenseCategory = (typeof LICENSE_CATEGORY_ORDER)[number];

export const LICENSE_CATEGORY_LABELS: Readonly<Record<LicenseCategory, string>> =
  Object.freeze({
    get project() {
      return t("licenses.category.project");
    },
    get "web-runtime"() {
      return t("licenses.category.webRuntime");
    },
    get "server-runtime"() {
      return t("licenses.category.serverRuntime");
    },
    get "color-scheme"() {
      return t("licenses.category.colorScheme");
    },
    get "bundled-character"() {
      return t("licenses.category.bundledCharacter");
    },
    get upstream() {
      return t("licenses.category.upstream");
    },
  });

export interface LicenseEntry {
  readonly id: string;
  readonly category: LicenseCategory;
  readonly name: string;
  readonly version: string;
  readonly license: string;
  readonly copyright: string;
  readonly licenseTextId: string;
  readonly sourceUrl?: string;
  readonly notes?: string;
}

export interface LicenseExclusion {
  readonly id: string;
  readonly name: string;
  readonly reason: string;
}

export interface LicenseManifest {
  readonly schemaVersion: 1;
  readonly updatedAt: string;
  readonly entries: readonly LicenseEntry[];
  readonly excluded: readonly LicenseExclusion[];
}

export interface LicenseValidationResult {
  readonly ok: boolean;
  readonly errors: readonly string[];
}
