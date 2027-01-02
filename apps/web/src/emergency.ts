export type EmergencyBannerState = "emergency" | "read_only" | null;

export function emergencyBannerLabel(banner: EmergencyBannerState): string | null {
  if (banner === "emergency") return "비상";
  if (banner === "read_only") return "읽기 전용";
  return null;
}

function parseEmergencyBanner(data: unknown): EmergencyBannerState {
  if (typeof data !== "object" || data === null) return null;
  const value = (data as { emergency_banner?: unknown }).emergency_banner;
  return value === "emergency" || value === "read_only" ? value : null;
}

export async function readEmergencyBanner(
  signal?: AbortSignal,
): Promise<EmergencyBannerState> {
  const response = await fetch("/health/ready", { cache: "no-store", signal });
  const data: unknown = await response.json();
  return parseEmergencyBanner(data);
}
