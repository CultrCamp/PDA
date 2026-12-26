// Pure proactive setting helpers and API client shared by UI and tests.

export type BriefingSource = "calendar" | "weather" | "mail" | "server";
export type ProactiveChannel = "inbox" | "push";
export type ProactiveSettingCategory = "schedule" | "interest" | "greeting" | "suggestion";

export const PROACTIVE_SETTING_CATEGORIES: readonly ProactiveSettingCategory[] = [
  "schedule",
  "interest",
  "greeting",
  "suggestion",
];

export const BRIEFING_SOURCES: readonly BriefingSource[] = [
  "calendar",
  "weather",
  "mail",
  "server",
];

export type ProactiveCategoryPolicy = {
  enabled: boolean;
  daily_cap: number;
  cooldown_minutes: number;
  channel: ProactiveChannel;
  consent: boolean;
  opt_out: boolean;
};

export type BriefingPolicy = {
  morning_enabled: boolean;
  morning_time: string;
  evening_enabled: boolean;
  evening_time: string;
  sources: BriefingSource[];
  daily_cap: number;
  cooldown_minutes: number;
  channel: ProactiveChannel;
  consent: boolean;
  opt_out: boolean;
};

export type ProactivePolicyView = {
  enabled: boolean;
  briefings: BriefingPolicy;
  categories: Record<ProactiveSettingCategory, ProactiveCategoryPolicy>;
  daily_cap: number;
  recent_activity_minutes: number;
  max_lateness_minutes: number;
  version: number;
};

export type ProactivePolicyInput = Omit<ProactivePolicyView, "version"> & {
  expected_version: number;
};

export function timeInputValue(value: string): string {
  return value.trim().slice(0, 5);
}

export function timePayloadValue(value: string): string {
  return value.trim().slice(0, 5);
}

export function buildProactivePolicyInput(view: ProactivePolicyView): ProactivePolicyInput {
  const categories = Object.fromEntries(
    PROACTIVE_SETTING_CATEGORIES.map((category) => [
      category,
      { ...view.categories[category] },
    ]),
  ) as Record<ProactiveSettingCategory, ProactiveCategoryPolicy>;
  return {
    enabled: view.enabled,
    briefings: {
      ...view.briefings,
      morning_time: timePayloadValue(view.briefings.morning_time),
      evening_time: timePayloadValue(view.briefings.evening_time),
      sources: [...view.briefings.sources],
    },
    categories,
    daily_cap: view.daily_cap,
    recent_activity_minutes: view.recent_activity_minutes,
    max_lateness_minutes: view.max_lateness_minutes,
    expected_version: view.version,
  };
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const { chatRequest } = await import("./chat.ts");
  return chatRequest<T>(path, options);
}

export async function readProactivePolicy(signal: AbortSignal): Promise<ProactivePolicyView> {
  return request("/settings/proactive", { signal });
}

export async function saveProactivePolicy(
  input: ProactivePolicyInput,
): Promise<ProactivePolicyView> {
  return request("/settings/proactive", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function stopProactive(expectedVersion: number): Promise<ProactivePolicyView> {
  return request("/proactive/stop", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ expected_version: expectedVersion }),
  });
}
