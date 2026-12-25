export type SlotDiagnostic = {
  provider_id: string;
  lifecycle_state: "idle" | "active" | "unknown" | "uninitialized";
  request_id: string | null;
  owner_epoch: number;
  unknown_reason: string | null;
};

export type OpsDiagnostics = {
  mode: "normal" | "degraded";
  database: "ok";
  redis_wakeup: "ok" | "unavailable" | "unconfigured";
  worker: {
    status: "ready" | "blocked" | null;
    ready: boolean;
    readiness_state: "ready" | "blocked" | "stale" | "missing";
    heartbeat_age_seconds: number | null;
  };
  slots?: SlotDiagnostic[];
};

export type BlockedSlotNotice = {
  providerId: string | null;
  unknownReason: string | null;
};

export type DegradedDiagnostics = {
  /** Stable category key used to log only when the underlying problem changes. */
  readonly key: string;
  readonly message: string;
};

/**
 * Summarizes why the server is degraded or blocked so the browser console
 * reports the concrete cause instead of a generic banner.
 */
export function describeDegradedDiagnostics(
  diagnostics: OpsDiagnostics,
): DegradedDiagnostics | null {
  const categories: string[] = [];
  const messages: string[] = [];
  const { worker } = diagnostics;
  const age = worker.heartbeat_age_seconds;
  if (worker.readiness_state === "missing") {
    categories.push("worker:missing");
    messages.push("worker heartbeat missing");
  } else if (worker.readiness_state === "stale") {
    categories.push("worker:stale");
    messages.push(
      age === null
        ? "worker heartbeat stale"
        : `worker heartbeat stale (${age.toFixed(1)}s)`,
    );
  } else if (worker.readiness_state === "blocked") {
    categories.push("worker:blocked");
    messages.push("worker blocked");
  } else if (diagnostics.mode === "degraded") {
    categories.push("worker:not-ready");
    messages.push("worker not ready");
  }
  for (const slot of diagnostics.slots ?? []) {
    if (slot.lifecycle_state !== "unknown") continue;
    categories.push(`slot:${slot.provider_id}:${slot.unknown_reason ?? "unknown"}`);
    messages.push(
      `LLM slot ${slot.provider_id} unknown${slot.unknown_reason ? ` (${slot.unknown_reason})` : ""}`,
    );
  }
  if (categories.length === 0) return null;
  if (diagnostics.redis_wakeup !== "ok") {
    categories.push(`redis:${diagnostics.redis_wakeup}`);
    messages.push(`redis wakeup ${diagnostics.redis_wakeup}`);
  }
  return { key: categories.join("|"), message: messages.join("; ") };
}

/** Gateway slot summary (`Gateway healthy/total`), omitted when diagnostics lack slots. */
export function gatewayLabelFromSlots(
  slots: ReadonlyArray<{ lifecycle_state: string }> | undefined,
): string | null {
  if (!slots || slots.length === 0) return null;
  const healthy = slots.filter(
    (slot) => slot.lifecycle_state === "idle" || slot.lifecycle_state === "active",
  ).length;
  return `Gateway ${healthy}/${slots.length}`;
}

export function detectBlockedSlot(diagnostics: OpsDiagnostics): BlockedSlotNotice | null {
  const unknown = (diagnostics.slots ?? []).find((slot) => slot.lifecycle_state === "unknown");
  if (unknown) {
    return { providerId: unknown.provider_id, unknownReason: unknown.unknown_reason };
  }
  if (diagnostics.worker.status === "blocked") {
    return { providerId: null, unknownReason: null };
  }
  return null;
}
