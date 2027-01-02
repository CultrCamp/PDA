import { t } from "../../i18n/store.ts";
import type { LicenseEntry } from "../types.ts";

// Bundled character packs under apps/web/public/models/. Versions are the
// pinned upstream commits recorded in vendor/ASSET_MANIFEST.md §3; license
// texts are byte-for-byte copies of each pack's LICENSE.md.
export const BUNDLED_CHARACTER_ENTRIES: readonly LicenseEntry[] = Object.freeze([
  Object.freeze({
    id: "character-hanaka-haru",
    category: "bundled-character",
    get name() {
      return t("licenses.entry.characterHanakaHaru.name");
    },
    version: "db36f0c823403187a5ddd1286a4a053f1e7e85dd",
    license: "CC-BY-NC-ND-4.0",
    copyright: "Copyright fregmented",
    licenseTextId: "model-hanaka-haru",
    sourceUrl: "https://github.com/fregmented/hanaka_haru",
    get notes() {
      return t("licenses.entry.characterHanakaHaru.notes");
    },
  }),
  Object.freeze({
    id: "character-iruka",
    category: "bundled-character",
    get name() {
      return t("licenses.entry.characterIruka.name");
    },
    version: "f7055f127bb5c173759d4931e78a484509b95cf6",
    license: "CC-BY-NC-ND-4.0",
    copyright: "Copyright fregmented",
    licenseTextId: "model-iruka",
    sourceUrl: "https://github.com/fregmented/iRUKA",
    get notes() {
      return t("licenses.entry.characterIruka.notes");
    },
  }),
  Object.freeze({
    id: "character-baek-sundeok",
    category: "bundled-character",
    get name() {
      return t("licenses.entry.characterBaekSundeok.name");
    },
    version: "689672b96d405c28013b62f09be8d596be107106",
    license: "CC-BY-NC-ND-4.0",
    copyright: "Copyright fregmented",
    licenseTextId: "model-baek-sundeok",
    sourceUrl: "https://github.com/fregmented/baek-sundeok",
    get notes() {
      return t("licenses.entry.characterBaekSundeok.notes");
    },
  }),
]);
