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

let cached: string[] | null = null;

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
