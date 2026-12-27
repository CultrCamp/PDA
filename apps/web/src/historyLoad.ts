export type HistoryLoadKeyInput = {
  readonly appliedFilters: {
    readonly q: string;
    readonly from_date: string;
    readonly to_date: string;
  };
  readonly backendMode: "normal" | "degraded" | "unknown";
  readonly conversationId?: string;
  readonly online: boolean;
};

/**
 * Stable identity of the inputs that require reloading history data. Message
 * count/result count is intentionally excluded so updating messages after a
 * fetch does not recreate the loader and trigger a second fetch.
 */
export function historyLoadKey(input: HistoryLoadKeyInput): string {
  return JSON.stringify([
    input.conversationId ?? "",
    input.appliedFilters.q,
    input.appliedFilters.from_date,
    input.appliedFilters.to_date,
    input.backendMode,
    input.online,
  ]);
}
