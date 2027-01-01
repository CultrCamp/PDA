import { DEFAULT_LOCALE } from "./types.ts";
import type { LocaleOption, SupportedLocale } from "./types.ts";

export const LOCALE_OPTIONS: readonly LocaleOption[] = [
  { value: "ko", label: "한국어" },
  { value: "ja", label: "日本語" },
  { value: "zh-CN", label: "简体中文" },
  { value: "zh-TW", label: "繁體中文" },
  { value: "en", label: "English" },
];

export function localeNativeName(locale: SupportedLocale): string {
  return LOCALE_OPTIONS.find((option) => option.value === locale)?.label ?? locale;
}

function browserLanguages(): readonly string[] {
  if (typeof navigator === "undefined") return [];
  const languages = navigator.languages;
  if (Array.isArray(languages) && languages.length > 0) return languages;
  return typeof navigator.language === "string" && navigator.language !== ""
    ? [navigator.language]
    : [];
}

function mapLocaleTag(candidate: string): SupportedLocale | null {
  const normalized = candidate.trim().replaceAll("_", "-").toLowerCase();
  if (normalized === "") return null;
  if (
    normalized.startsWith("zh-hant") ||
    normalized.startsWith("zh-tw") ||
    normalized.startsWith("zh-hk") ||
    normalized.startsWith("zh-mo")
  ) {
    return "zh-TW";
  }
  if (
    normalized.startsWith("zh-hans") ||
    normalized.startsWith("zh-cn") ||
    normalized.startsWith("zh-sg") ||
    normalized === "zh"
  ) {
    return "zh-CN";
  }
  if (normalized.startsWith("ja")) return "ja";
  if (normalized.startsWith("en")) return "en";
  if (normalized.startsWith("ko")) return "ko";
  return null;
}

export function resolveBrowserLocale(
  languages?: readonly string[],
): SupportedLocale {
  const candidates = languages ?? browserLanguages();
  for (const candidate of candidates) {
    if (typeof candidate !== "string") continue;
    const mapped = mapLocaleTag(candidate);
    if (mapped) return mapped;
  }
  return DEFAULT_LOCALE;
}
