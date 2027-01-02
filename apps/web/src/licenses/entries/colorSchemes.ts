import {
  BUILTIN_THEME_LICENSE_NOTICES,
  BUILTIN_THEME_PRESETS,
} from "../../appearance.ts";
import type {
  BuiltinThemeLicenseNotice,
  ThemeDefinition,
} from "../../appearance.ts";
import { t } from "../../i18n/store.ts";
import type { LicenseEntry } from "../types.ts";

function schemeSlug(scheme: string): string {
  const slug = scheme
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  if (slug.length === 0) {
    throw new Error(`Color scheme name "${scheme}" cannot be converted to a slug`);
  }
  return slug;
}

function licenseTextIdForNotice(
  notice: BuiltinThemeLicenseNotice,
  slug: string,
): string {
  if (notice.license === "Apache-2.0") return "apache-2.0";
  if (notice.license === "MIT") return `mit-${slug}`;
  throw new Error(
    `Unsupported license "${notice.license}" for color scheme "${notice.scheme}"`,
  );
}

export function colorSchemeEntryForNotice(
  notice: BuiltinThemeLicenseNotice,
  presets: readonly ThemeDefinition[] = BUILTIN_THEME_PRESETS,
): LicenseEntry {
  const slug = schemeSlug(notice.scheme);
  const palettes = presets
    .filter((preset) => preset.scheme === notice.scheme)
    .map((preset) => preset.palette);
  return Object.freeze({
    id: `color-scheme-${slug}`,
    category: "color-scheme",
    name: notice.scheme,
    get version() {
      return palettes.length > 0
        ? t("licenses.colorScheme.presetCountWithList", {
            count: palettes.length,
            palettes: palettes.join(", "),
          })
        : t("licenses.colorScheme.presetCount", { count: 0 });
    },
    license: notice.license,
    copyright: notice.attribution,
    licenseTextId: licenseTextIdForNotice(notice, slug),
    sourceUrl: notice.sourceUrl,
  });
}

export const COLOR_SCHEME_ENTRIES: readonly LicenseEntry[] = Object.freeze(
  BUILTIN_THEME_LICENSE_NOTICES.map((notice) =>
    colorSchemeEntryForNotice(notice),
  ),
);
