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
    heartbeat_age_seconds: number | null;
  };
  slots?: SlotDiagnostic[];
};

export type BlockedSlotNotice = {
  providerId: string | null;
  unknownReason: string | null;
};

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
