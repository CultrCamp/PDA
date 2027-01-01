import { detectBrowserTimezone, normalizeTimezoneCandidate } from "./timezoneOptions.ts";
import type { ServerTimezoneStatus } from "./ServerTimezoneContext.tsx";
import { getLocale } from "./i18n/store.ts";
import type { SupportedLocale } from "./i18n/types.ts";

export const SERVER_TIME_PLACEHOLDER = "-";

const INTL_LOCALES: Record<SupportedLocale, string> = {
  ko: "ko-KR",
  ja: "ja-JP",
  "zh-CN": "zh-CN",
  "zh-TW": "zh-TW",
  en: "en-US",
};

export function resolveDisplayTimezone(
  state: { status: ServerTimezoneStatus; timezone: string | null },
  browserTimezone?: string | null,
): string | null {
  if (state.status === "unavailable") {
    const candidate = browserTimezone === undefined ? detectBrowserTimezone() : browserTimezone;
    return normalizeTimezoneCandidate(candidate) ?? "UTC";
  }
  return normalizeTimezoneCandidate(state.timezone);
}

/** True while an authenticated screen has no confirmed server timezone yet. */
export function isTimezoneUnconfirmed(state: {
  status: ServerTimezoneStatus;
  timezone: string | null;
}): boolean {
  if (state.status === "unavailable") return false;
  return normalizeTimezoneCandidate(state.timezone) === null;
}

function parseInstant(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return date;
}

export function formatDateTimeInZone(
  iso: string | null | undefined,
  timeZone: string | null | undefined,
  locale: SupportedLocale = getLocale(),
): string {
  const date = parseInstant(iso);
  if (!date) return SERVER_TIME_PLACEHOLDER;
  const normalized = normalizeTimezoneCandidate(timeZone);
  if (!normalized) return SERVER_TIME_PLACEHOLDER;
  try {
    return new Intl.DateTimeFormat(INTL_LOCALES[locale] ?? INTL_LOCALES.ko, {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: normalized,
    }).format(date);
  } catch {
    return SERVER_TIME_PLACEHOLDER;
  }
}

export function formatTimeInZone(
  iso: string | null | undefined,
  timeZone: string | null | undefined,
  locale: SupportedLocale = getLocale(),
): string {
  const date = parseInstant(iso);
  if (!date) return SERVER_TIME_PLACEHOLDER;
  const normalized = normalizeTimezoneCandidate(timeZone);
  if (!normalized) return SERVER_TIME_PLACEHOLDER;
  try {
    return new Intl.DateTimeFormat(INTL_LOCALES[locale] ?? INTL_LOCALES.ko, {
      hour: "2-digit",
      minute: "2-digit",
      timeZone: normalized,
    }).format(date);
  } catch {
    return SERVER_TIME_PLACEHOLDER;
  }
}

export function formatIsoDateInZone(
  iso: string | null | undefined,
  timeZone: string | null | undefined,
): string | null {
  const date = parseInstant(iso);
  if (!date) return null;
  const normalized = normalizeTimezoneCandidate(timeZone);
  if (!normalized) return null;
  try {
    const parts = new Intl.DateTimeFormat("en-CA", {
      timeZone: normalized,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(date);
    const year = parts.find((part) => part.type === "year")?.value;
    const month = parts.find((part) => part.type === "month")?.value;
    const day = parts.find((part) => part.type === "day")?.value;
    if (!year || !month || !day) return null;
    return `${year}-${month}-${day}`;
  } catch {
    return null;
  }
}

export function utcOffsetLabel(timeZone: string, instant: Date = new Date()): string | null {
  if (typeof timeZone !== "string") return null;
  const trimmed = timeZone.trim();
  if (trimmed === "") return null;
  if (Number.isNaN(instant.getTime())) return null;

  let label = "";
  try {
    const formatter = new Intl.DateTimeFormat("en-US", {
      timeZone: trimmed,
      timeZoneName: "longOffset",
    });
    const part = formatter
      .formatToParts(instant)
      .find((item) => item.type === "timeZoneName");
    label = (part?.value ?? "").replaceAll("\u2212", "-").trim();
  } catch {
    return null;
  }

  if (label === "GMT" || label === "UTC") return "UTC+0";

  const match = /^(?:GMT|UTC)([+-])(\d{1,2})(?::?(\d{2}))?$/.exec(label);
  if (!match) return null;

  const sign = match[1] === "-" ? -1 : 1;
  const hours = Number(match[2]);
  const minutes = Number(match[3] ?? "0");
  const total = sign * (hours * 60 + minutes);
  const absolute = Math.abs(total);
  const offsetHours = Math.floor(absolute / 60);
  const offsetMinutes = absolute % 60;
  const offsetSign = total >= 0 ? "+" : "-";
  if (offsetMinutes === 0) return `UTC${offsetSign}${offsetHours}`;
  return `UTC${offsetSign}${offsetHours}:${String(offsetMinutes).padStart(2, "0")}`;
}
