const FALLBACK_TIMEZONES = [
  "UTC",
  "Pacific/Auckland",
  "Australia/Sydney",
  "Australia/Adelaide",
  "Australia/Brisbane",
  "Australia/Perth",
  "Asia/Tokyo",
  "Asia/Seoul",
  "Asia/Shanghai",
  "Asia/Hong_Kong",
  "Asia/Taipei",
  "Asia/Singapore",
  "Asia/Bangkok",
  "Asia/Jakarta",
  "Asia/Kolkata",
  "Asia/Kathmandu",
  "Asia/Dubai",
  "Asia/Tehran",
  "Europe/Istanbul",
  "Europe/Moscow",
  "Europe/Kyiv",
  "Europe/Warsaw",
  "Europe/Berlin",
  "Europe/Paris",
  "Europe/Madrid",
  "Europe/Rome",
  "Europe/Amsterdam",
  "Europe/Stockholm",
  "Europe/London",
  "Europe/Lisbon",
  "Africa/Cairo",
  "Africa/Johannesburg",
  "Africa/Lagos",
  "America/Sao_Paulo",
  "America/Argentina/Buenos_Aires",
  "America/Halifax",
  "America/New_York",
  "America/Chicago",
  "America/Denver",
  "America/Phoenix",
  "America/Los_Angeles",
  "America/Anchorage",
  "Pacific/Honolulu",
];

export const DEFAULT_SETUP_TIMEZONE = "Asia/Seoul";

const MAX_TIMEZONE_LENGTH = 64;

let cached: string[] | null = null;

function hasInvalidTimezoneChar(value: string): boolean {
  for (const char of value) {
    const code = char.codePointAt(0) ?? 0;
    if (
      char.trim() === "" ||
      code < 0x20 ||
      (code >= 0x7f && code <= 0x9f)
    ) {
      return true;
    }
  }
  return false;
}

export function detectBrowserTimezone(): string | null {
  if (typeof Intl === "undefined" || typeof Intl.DateTimeFormat !== "function") {
    return null;
  }
  try {
    const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return typeof timeZone === "string" ? timeZone : null;
  } catch {
    return null;
  }
}

export function normalizeTimezoneCandidate(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (
    !trimmed ||
    trimmed.length > MAX_TIMEZONE_LENGTH ||
    trimmed.startsWith("+") ||
    trimmed.startsWith("-") ||
    trimmed.includes("..") ||
    trimmed.includes("\\") ||
    trimmed.startsWith("/") ||
    trimmed.endsWith("/") ||
    hasInvalidTimezoneChar(trimmed)
  ) {
    return null;
  }
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: trimmed });
  } catch {
    return null;
  }
  return trimmed;
}

export function resolveInitialTimezone(
  serverDefault: string | null | undefined,
  browserTimezone: string | null = detectBrowserTimezone(),
): string {
  const browser = normalizeTimezoneCandidate(browserTimezone);
  if (browser) return browser;
  const server = typeof serverDefault === "string" ? serverDefault.trim() : "";
  return server || DEFAULT_SETUP_TIMEZONE;
}

export function listTimezones(): string[] {
  if (cached) return cached;
  const intl = Intl as typeof Intl & {
    supportedValuesOf?: (key: string) => string[];
  };
  let supported: string[] = [];
  if (typeof intl.supportedValuesOf === "function") {
    try {
      supported = intl.supportedValuesOf("timeZone");
    } catch {
      supported = [];
    }
  }
  cached = [...new Set(["UTC", ...FALLBACK_TIMEZONES, ...supported])].sort(
    (left, right) => left.localeCompare(right),
  );
  return cached;
}

export function filterTimezones(zones: string[], query: string): string[] {
  const normalized = query.trim().toLowerCase().replaceAll("_", " ");
  if (!normalized) return zones;
  return zones.filter((zone) =>
    zone.toLowerCase().replaceAll("_", " ").includes(normalized),
  );
}
