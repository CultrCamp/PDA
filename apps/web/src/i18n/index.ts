import { resolveBrowserLocale } from "./locales.ts";
import { getCachedLocale, setLocale } from "./store.ts";
import { isSupportedLocale } from "./types.ts";
import type { SupportedLocale } from "./types.ts";

export {
  SUPPORTED_LOCALES,
  DEFAULT_LOCALE,
  isSupportedLocale,
} from "./types.ts";
export type { SupportedLocale, LocaleOption } from "./types.ts";
export { LOCALE_OPTIONS, localeNativeName, resolveBrowserLocale } from "./locales.ts";
export {
  LOCALE_STORAGE_KEY,
  getCachedLocale,
  getLocale,
  setLocale,
  subscribeLocale,
  t,
  useI18n,
} from "./store.ts";
export type { I18n } from "./store.ts";
export {
  DATE_PLACEHOLDER,
  formatDate,
  formatTime,
  formatDateTime,
  formatNumber,
  formatPercent,
} from "./format.ts";
export type { DateFormatOptions, NumberFormatOptions } from "./format.ts";

export type LocaleFetcher = (
  input: RequestInfo | URL,
  init?: RequestInit,
) => Promise<Response>;

function applyFallbackLocale(): SupportedLocale {
  const cached = getCachedLocale();
  if (cached) return setLocale(cached, { persistCache: false });
  return setLocale(resolveBrowserLocale(), { persistCache: false });
}

function globalFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  if (typeof fetch !== "function") {
    return Promise.reject(new Error("fetch unavailable"));
  }
  return fetch(input, init);
}

export async function initializeLocaleFromServer(
  fetcher: LocaleFetcher = globalFetch,
): Promise<SupportedLocale> {
  try {
    const timeoutSignal =
      typeof AbortSignal !== "undefined" &&
      typeof AbortSignal.timeout === "function"
        ? AbortSignal.timeout(3000)
        : undefined;
    const response = await fetcher("/api/v1/settings/locale", {
      method: "GET",
      cache: "no-store",
      signal: timeoutSignal,
    });
    if (!response.ok) return applyFallbackLocale();
    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      return applyFallbackLocale();
    }
    if (payload === null || typeof payload !== "object") {
      return applyFallbackLocale();
    }
    const record = payload as Record<string, unknown>;
    if (record.locale === null) {
      // Setup mode has no saved server locale; never use the stale local cache.
      return setLocale(resolveBrowserLocale(), { persistCache: false });
    }
    if (
      isSupportedLocale(record.locale) &&
      typeof record.version === "number" &&
      Number.isInteger(record.version) &&
      record.version >= 0
    ) {
      return setLocale(record.locale, { persistCache: true });
    }
    return applyFallbackLocale();
  } catch {
    return applyFallbackLocale();
  }
}

export type { ServerLocaleView } from "../serverLocaleApi.ts";
