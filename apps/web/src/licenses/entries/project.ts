import { t } from "../../i18n/store.ts";
import type { LicenseEntry } from "../types.ts";

export const PROJECT_ENTRIES: readonly LicenseEntry[] = Object.freeze([
  Object.freeze({
    id: "project-pda",
    category: "project",
    name: "PDA",
    version: "1.0.28",
    license: "AGPL-3.0",
    get copyright() {
      return t("licenses.entry.project.copyright");
    },
    licenseTextId: "agpl-3.0",
    get notes() {
      return t("licenses.entry.project.notes");
    },
  }),
]);
