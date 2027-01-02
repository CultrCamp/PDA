// Shared server-timezone date grouping, presets, TTL formatting, and labels
// used by history and inbox lists.

import { normalizeTimezoneCandidate } from "./timezoneOptions.ts";
import { formatIsoDateInZone, utcOffsetLabel } from "./serverTimezoneFormat.ts";
import { getLocale, t } from "./i18n/store.ts";

export type HistoryDatePreset = "all" | "7d" | "30d" | "custom";

type IsoDateParts = { year: number; month: number; day: number };

function parseIsoDateParts(value: string): IsoDateParts | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return null;
  return {
    year: Number(match[1]),
    month: Number(match[2]),
    day: Number(match[3]),
  };
}

export function unconfirmedDateGroupLabel(status: string): string {
  return status === "error" ? t("date.unconfirmedError") : t("date.unconfirmedLoading");
}

function formatCalendarDate(parts: IsoDateParts): string {
  const date = new Date(Date.UTC(parts.year, parts.month - 1, parts.day));
  try {
    return new Intl.DateTimeFormat(getLocale(), {
      year: "numeric",
      month: "long",
      day: "numeric",
      timeZone: "UTC",
    }).format(date);
  } catch {
    const month = String(parts.month).padStart(2, "0");
    const day = String(parts.day).padStart(2, "0");
    return `${parts.year}-${month}-${day}`;
  }
}

export function dateGroupLabel(
  iso: string | null | undefined,
  timeZone: string | null | undefined,
  now: Date = new Date(),
  unconfirmedTimezoneLabel: string = t("date.none"),
): string {
  if (!iso) return t("date.none");
  if (Number.isNaN(now.getTime())) return t("date.none");
  if (Number.isNaN(Date.parse(iso))) return t("date.none");
  if (!normalizeTimezoneCandidate(timeZone)) return unconfirmedTimezoneLabel;
  const itemDate = formatIsoDateInZone(iso, timeZone);
  const todayDate = formatIsoDateInZone(now.toISOString(), timeZone);
  if (!itemDate || !todayDate) return t("date.none");
  const item = parseIsoDateParts(itemDate);
  const today = parseIsoDateParts(todayDate);
  if (!item || !today) return t("date.none");
  const diff = Math.round(
    (Date.UTC(today.year, today.month - 1, today.day) -
      Date.UTC(item.year, item.month - 1, item.day)) /
      86400000,
  );
  if (diff === 0) return t("date.today");
  if (diff === 1) return t("date.yesterday");
  return formatCalendarDate(item);
}

export function serverTimezoneLabel(
  timeZone: string | null | undefined,
  instant: Date = new Date(),
): string {
  const normalized = normalizeTimezoneCandidate(timeZone);
  if (!normalized) return t("server.timezone.unavailable");
  const offset = utcOffsetLabel(normalized, instant);
  return offset
    ? t("date.timezoneWithOffset", { timezone: normalized, offset })
    : t("date.timezone", { timezone: normalized });
}

export function groupByDate<T>(
  items: readonly T[],
  dateOf: (item: T) => string | null | undefined,
  timeZone: string | null | undefined,
  now: Date = new Date(),
  unconfirmedTimezoneLabel: string = t("date.none"),
): Array<[string, T[]]> {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const label = dateGroupLabel(dateOf(item), timeZone, now, unconfirmedTimezoneLabel);
    const list = groups.get(label) ?? [];
    list.push(item);
    groups.set(label, list);
  }
  return [...groups.entries()];
}

export function presetDateRange(
  preset: HistoryDatePreset,
  timeZone: string | null | undefined,
  now: Date = new Date(),
): { from: string; to: string } {
  if (preset === "all" || preset === "custom") return { from: "", to: "" };
  if (Number.isNaN(now.getTime())) return { from: "", to: "" };
  if (!normalizeTimezoneCandidate(timeZone)) return { from: "", to: "" };
  const today = formatIsoDateInZone(now.toISOString(), timeZone);
  if (!today) return { from: "", to: "" };
  const parts = parseIsoDateParts(today);
  if (!parts) return { from: "", to: "" };
  const daysBack = preset === "7d" ? 6 : 29;
  const fromDate = new Date(
    Date.UTC(parts.year, parts.month - 1, parts.day - daysBack),
  );
  const from = `${fromDate.getUTCFullYear()}-${String(fromDate.getUTCMonth() + 1).padStart(2, "0")}-${String(fromDate.getUTCDate()).padStart(2, "0")}`;
  return { from, to: today };
}

export type ConversationTtl = {
  expiry: string | null;
  remainingDays: number;
  progress: number;
};

export function conversationTtl(
  conv: { last_activity?: string | null; created_at?: string | null },
  retentionDays: number,
  timeZone: string | null | undefined,
  nowMs: number = Date.now(),
): ConversationTtl | null {
  const baseIso = conv.last_activity ?? conv.created_at;
  if (!baseIso) return null;
  const base = new Date(baseIso);
  if (Number.isNaN(base.getTime())) return null;
  const expiryInstant = base.getTime() + retentionDays * 86400000;
  const remainingDays = Math.ceil((expiryInstant - nowMs) / 86400000);
  const progress = Math.max(0, Math.min(1, remainingDays / Math.max(1, retentionDays)));
  const expiry = formatIsoDateInZone(new Date(expiryInstant).toISOString(), timeZone);
  return { expiry, remainingDays, progress };
}
