import { DEFAULT_LOCALE } from "./types.ts";
import type { SupportedLocale } from "./types.ts";
import { getLocale } from "./store.ts";

const INTL_LOCALES: Record<SupportedLocale, string> = {
  ko: "ko-KR",
  ja: "ja-JP",
  "zh-CN": "zh-CN",
  "zh-TW": "zh-TW",
  en: "en-US",
};

export const DATE_PLACEHOLDER = "-";

type DateValue = Date | string | number | null | undefined;

export type DateFormatOptions = {
  timeZone?: string | null;
  locale?: SupportedLocale;
  dateStyle?: "full" | "long" | "medium" | "short";
  timeStyle?: "full" | "long" | "medium" | "short";
};

export type NumberFormatOptions = Intl.NumberFormatOptions & {
  locale?: SupportedLocale;
};

function resolveIntlLocale(locale?: SupportedLocale): string {
  return INTL_LOCALES[locale ?? getLocale()] ?? INTL_LOCALES[DEFAULT_LOCALE];
}

function parseDate(value: DateValue): Date | null {
  if (value === null || value === undefined || value === "") return null;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function normalizeTimeZone(timeZone: string | null | undefined): string | undefined {
  if (typeof timeZone !== "string") return undefined;
  const trimmed = timeZone.trim();
  return trimmed === "" ? undefined : trimmed;
}

function toDateFormatOptions(
  options: DateFormatOptions | string | null | undefined,
): DateFormatOptions {
  if (typeof options === "string") return { timeZone: options };
  return options ?? {};
}

function formatDateValue(
  value: DateValue,
  options: DateFormatOptions | string | null | undefined,
  defaults: Intl.DateTimeFormatOptions,
): string {
  const date = parseDate(value);
  if (!date) return DATE_PLACEHOLDER;
  const resolved = toDateFormatOptions(options);
  const intlOptions: Intl.DateTimeFormatOptions = { ...defaults };
  if (resolved.dateStyle) intlOptions.dateStyle = resolved.dateStyle;
  if (resolved.timeStyle) intlOptions.timeStyle = resolved.timeStyle;
  const timeZone = normalizeTimeZone(resolved.timeZone);
  if (timeZone) intlOptions.timeZone = timeZone;
  try {
    return new Intl.DateTimeFormat(resolveIntlLocale(resolved.locale), intlOptions).format(
      date,
    );
  } catch {
    return DATE_PLACEHOLDER;
  }
}

export function formatDate(
  value: DateValue,
  options?: DateFormatOptions | string | null,
): string {
  return formatDateValue(value, options, { dateStyle: "medium" });
}

export function formatTime(
  value: DateValue,
  options?: DateFormatOptions | string | null,
): string {
  return formatDateValue(value, options, { hour: "2-digit", minute: "2-digit" });
}

export function formatDateTime(
  value: DateValue,
  options?: DateFormatOptions | string | null,
): string {
  return formatDateValue(value, options, { dateStyle: "medium", timeStyle: "short" });
}

function splitNumberOptions(options: NumberFormatOptions): {
  locale: SupportedLocale | undefined;
  intl: Intl.NumberFormatOptions;
} {
  const { locale, ...intl } = options;
  return { locale, intl };
}

export function formatNumber(value: number, options: NumberFormatOptions = {}): string {
  const { locale, intl } = splitNumberOptions(options);
  try {
    return new Intl.NumberFormat(resolveIntlLocale(locale), intl).format(value);
  } catch {
    return String(value);
  }
}

export function formatPercent(value: number, options: NumberFormatOptions = {}): string {
  const { locale, intl } = splitNumberOptions(options);
  try {
    return new Intl.NumberFormat(resolveIntlLocale(locale), {
      ...intl,
      style: "percent",
    }).format(value);
  } catch {
    return String(value);
  }
}
