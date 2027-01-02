import { t } from "../../i18n/store.ts";
import type { LicenseEntry } from "../types.ts";

// Upstream / vendor components pinned by vendor/ASSET_MANIFEST.md §1.
export const UPSTREAM_ENTRIES: readonly LicenseEntry[] = Object.freeze([
  Object.freeze({
    id: "upstream-langcore-live2d-studio",
    category: "upstream",
    name: "vendor/langcore-live2d-studio",
    version: "e49a900f0228a9ec037971507f83081e20839aca",
    license: "AGPL-3.0-only",
    get copyright() {
      return t("licenses.entry.upstreamLangcore.copyright");
    },
    licenseTextId: "agpl-3.0",
    sourceUrl: "https://github.com/Misakago/langcore-live2d-studio",
    get notes() {
      return t("licenses.entry.upstreamLangcore.notes");
    },
  }),
  Object.freeze({
    id: "upstream-banana-live2d-player",
    category: "upstream",
    name: "banana-live2d-player",
    version: "0.8.0",
    license: "AGPL-3.0-only",
    get copyright() {
      return t("licenses.entry.upstreamBanana.copyright");
    },
    licenseTextId: "agpl-3.0",
    sourceUrl: "https://github.com/banana-live2d/banana-live2d-player",
    get notes() {
      return t("licenses.entry.upstreamBanana.notes");
    },
  }),
]);
