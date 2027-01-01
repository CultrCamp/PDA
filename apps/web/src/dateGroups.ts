// Shared server-timezone date grouping, presets, TTL formatting, and labels
// used by history and inbox lists.

import { normalizeTimezoneCandidate } from "./timezoneOptions.ts";
import { formatIsoDateInZone, utcOffsetLabel } from "./serverTimezoneFormat.ts";
import { t } from "./i18n/store.ts";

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
  return status === "error" ? "날짜 확인 불가" : "날짜 확인 중";
}

export function dateGroupLabel(
  iso: string | null | undefined,
  timeZone: string | null | undefined,
  now: Date = new Date(),
  unconfirmedTimezoneLabel: string = "날짜 없음",
): string {
  if (!iso) return "날짜 없음";
  if (Number.isNaN(now.getTime())) return "날짜 없음";
  if (Number.isNaN(Date.parse(iso))) return "날짜 없음";
  if (!normalizeTimezoneCandidate(timeZone)) return unconfirmedTimezoneLabel;
  const itemDate = formatIsoDateInZone(iso, timeZone);
  const todayDate = formatIsoDateInZone(now.toISOString(), timeZone);
  if (!itemDate || !todayDate) return "날짜 없음";
  const item = parseIsoDateParts(itemDate);
  const today = parseIsoDateParts(todayDate);
  if (!item || !today) return "날짜 없음";
  const diff = Math.round(
    (Date.UTC(today.year, today.month - 1, today.day) -
      Date.UTC(item.year, item.month - 1, item.day)) /
      86400000,
  );
  if (diff === 0) return "오늘";
  if (diff === 1) return "어제";
  return `${item.year}년 ${item.month}월 ${item.day}일`;
}

export function serverTimezoneLabel(
  timeZone: string | null | undefined,
  instant: Date = new Date(),
): string {
  const normalized = normalizeTimezoneCandidate(timeZone);
  if (!normalized) return t("server.timezone.unavailable");
  const offset = utcOffsetLabel(normalized, instant);
  return offset ? `${normalized} (${offset}) 기준` : `${normalized} 기준`;
}

export function groupByDate<T>(
  items: readonly T[],
  dateOf: (item: T) => string | null | undefined,
  timeZone: string | null | undefined,
  now: Date = new Date(),
  unconfirmedTimezoneLabel: string = "날짜 없음",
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
