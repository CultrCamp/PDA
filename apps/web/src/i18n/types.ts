export const SUPPORTED_LOCALES = ["ko", "ja", "zh-CN", "zh-TW", "en"] as const;

export type SupportedLocale = (typeof SUPPORTED_LOCALES)[number];

export const DEFAULT_LOCALE: SupportedLocale = "ko";

export type LocaleOption = {
  readonly value: SupportedLocale;
  readonly label: string;
};

export function isSupportedLocale(value: unknown): value is SupportedLocale {
  return (
    typeof value === "string" &&
    (SUPPORTED_LOCALES as readonly string[]).includes(value)
  );
}
