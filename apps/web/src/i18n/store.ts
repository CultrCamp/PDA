import { useMemo, useSyncExternalStore } from "react";
import { ko } from "./catalogs/ko.ts";
import type { MessageKey } from "./catalogs/ko.ts";
import { ja } from "./catalogs/ja.ts";
import { zhCN } from "./catalogs/zh-CN.ts";
import { zhTW } from "./catalogs/zh-TW.ts";
import { en } from "./catalogs/en.ts";
import { DEFAULT_LOCALE, isSupportedLocale } from "./types.ts";
import type { SupportedLocale } from "./types.ts";
import {
  formatDate,
  formatDateTime,
  formatNumber,
  formatPercent,
  formatTime,
} from "./format.ts";

export const LOCALE_STORAGE_KEY = "pda.locale";

const CATALOGS: Record<SupportedLocale, Readonly<Record<MessageKey, string>>> = {
  ko,
  ja,
  "zh-CN": zhCN,
  "zh-TW": zhTW,
  en,
};

let currentLocale: SupportedLocale = DEFAULT_LOCALE;
const listeners = new Set<() => void>();

function localeStorage(): Storage | null {
  try {
    return (globalThis as { localStorage?: Storage }).localStorage ?? null;
  } catch {
    return null;
  }
}

export function getCachedLocale(): SupportedLocale | null {
  try {
    const raw = localeStorage()?.getItem(LOCALE_STORAGE_KEY);
    return isSupportedLocale(raw) ? raw : null;
  } catch {
    return null;
  }
}

function writeCachedLocale(locale: SupportedLocale): void {
  try {
    localeStorage()?.setItem(LOCALE_STORAGE_KEY, locale);
  } catch {
    // The local cache is a display-only fallback; ignore storage failures.
  }
}

function applyDocumentLang(locale: SupportedLocale): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (root) root.lang = locale;
}

export function getLocale(): SupportedLocale {
  return currentLocale;
}

export function setLocale(
  locale: SupportedLocale,
  options: { persistCache?: boolean } = {},
): SupportedLocale {
  const next = isSupportedLocale(locale) ? locale : DEFAULT_LOCALE;
  const changed = next !== currentLocale;
  currentLocale = next;
  applyDocumentLang(next);
  if (options.persistCache ?? true) writeCachedLocale(next);
  if (changed) {
    for (const listener of Array.from(listeners)) {
      try {
        listener();
      } catch {
        // A listener failure must not break locale updates for other consumers.
      }
    }
  }
  return next;
}

export function subscribeLocale(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function t(
  key: MessageKey,
  params?: Record<string, string | number>,
  locale: SupportedLocale = currentLocale,
): string {
  const catalog = CATALOGS[locale] ?? CATALOGS[DEFAULT_LOCALE];
  const template = catalog[key] ?? CATALOGS[DEFAULT_LOCALE][key] ?? key;
  if (!params) return template;
  return template.replace(/\{([A-Za-z0-9_]+)\}/g, (match, name: string) =>
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : match,
  );
}

export type I18n = {
  locale: SupportedLocale;
  t: (key: MessageKey, params?: Record<string, string | number>) => string;
  formatDate: typeof formatDate;
  formatTime: typeof formatTime;
  formatDateTime: typeof formatDateTime;
  formatNumber: typeof formatNumber;
  formatPercent: typeof formatPercent;
};

export function useI18n(): I18n {
  const locale = useSyncExternalStore(subscribeLocale, getLocale, getLocale);
  return useMemo(
    () => ({
      locale,
      t,
      formatDate,
      formatTime,
      formatDateTime,
      formatNumber,
      formatPercent,
    }),
    [locale],
  );
}
