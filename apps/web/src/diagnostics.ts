import {
  DEVICE_PROOF_HEADER,
  csrfToken,
  deviceProofHeader,
  retryExpiredSession,
} from "./authApi.ts";
import { ChatRequestError, chatRequest } from "./chat.ts";
import { t } from "./i18n/store.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

export type CaptureStreamKind = "conversation" | "agentic_task_run";
export type CaptureOutcome = "succeeded" | "failed" | "cancelled";
export type CaptureStatus = "captured" | "missing";
export type CaptureMissingReason = "write_failed" | "store_unavailable";
export type CaptureTruncationReason = "step_size_limit";
export type CaptureUnavailableReason =
  | "store_not_configured"
  | "database_unavailable"
  | "encryption_unavailable"
  | "corrupt_payload";
export type CaptureLocation = "system" | "tools" | "messages";
export type CaptureKind =
  | "core_prompt"
  | "tone"
  | "character_card"
  | "personality_expression"
  | "memory_recall"
  | "conversation_history"
  | "tool_definition"
  | "tool_call"
  | "tool_result";

export type CaptureCharacter = {
  id: string;
  name: string | null;
  bundle_version: number | null;
};

export type CaptureStreamSummary = {
  kind: CaptureStreamKind;
  stream_id: string;
  character: CaptureCharacter | null;
  step_count: number;
  first_captured_at: string;
  last_captured_at: string;
};

export type CaptureComponent = {
  location: CaptureLocation;
  kind: CaptureKind;
  chars: number;
  tokens: number;
  token_measured: boolean;
  token_offset: number;
  truncated: boolean;
  ref: Record<string, unknown> | null;
  body: unknown;
};

export type CaptureUsage = {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  measured: boolean;
  pricing_version: number | null;
};

export type CaptureSettings = {
  core_prompt_version: number;
  prompt_hash: string;
  character_id: string | null;
  character_name: string | null;
  bundle_version: number | null;
  model: string;
  provider_id: string | null;
  provider_key: string | null;
};

export type CaptureStep = {
  id: string;
  request_id: string;
  trace_id: string;
  turn_id: string;
  stream_kind: CaptureStreamKind;
  stream_id: string;
  started_at: string;
  ended_at: string;
  outcome: CaptureOutcome;
  error_code: string | null;
  capture_status: CaptureStatus;
  missing_reason: CaptureMissingReason | null;
  truncated: boolean;
  truncation_reason: CaptureTruncationReason | null;
  stored_bytes: number;
  model: string;
  provider_id: string | null;
  provider_key: string | null;
  usage: CaptureUsage;
  settings: CaptureSettings;
  components: CaptureComponent[];
};

export type CaptureSteps = {
  stream: CaptureStreamSummary;
  steps: CaptureStep[];
};

export type CaptureConfig = {
  enabled: boolean;
  retention_days: number;
  default_retention_days: number;
  min_retention_days: number;
  max_retention_days: number;
  version: number;
  updated_at: string | null;
};

export type CaptureStorageSummary = {
  capture_count: number;
  total_bytes: number;
  oldest_captured_at: string | null;
};

export type CaptureDeleteResult = {
  deleted_count: number;
};

export type CaptureTurn = {
  readonly turnId: string;
  readonly steps: CaptureStep[];
};

export type DiagnosticsFailure =
  | { kind: "unavailable"; reason: CaptureUnavailableReason | null; label: string }
  | { kind: "error"; message: string };

export const CAPTURE_KIND_LABELS: Record<CaptureKind, string> = {
  get core_prompt() {
    return t("diagnostics.kind.corePrompt");
  },
  get tone() {
    return t("diagnostics.kind.tone");
  },
  get character_card() {
    return t("diagnostics.kind.characterCard");
  },
  get personality_expression() {
    return t("diagnostics.kind.personalityExpression");
  },
  get memory_recall() {
    return t("diagnostics.kind.memoryRecall");
  },
  get conversation_history() {
    return t("diagnostics.kind.conversationHistory");
  },
  get tool_definition() {
    return t("diagnostics.kind.toolDefinition");
  },
  get tool_call() {
    return t("diagnostics.kind.toolCall");
  },
  get tool_result() {
    return t("diagnostics.kind.toolResult");
  },
};

export const CAPTURE_OUTCOME_LABELS: Record<CaptureOutcome, string> = {
  get succeeded() {
    return t("diagnostics.outcome.succeeded");
  },
  get failed() {
    return t("diagnostics.outcome.failed");
  },
  get cancelled() {
    return t("diagnostics.outcome.cancelled");
  },
};

export function captureKindLabel(kind: string): string {
  return CAPTURE_KIND_LABELS[kind as CaptureKind] ?? kind;
}

export function captureOutcomeLabel(outcome: string): string {
  return CAPTURE_OUTCOME_LABELS[outcome as CaptureOutcome] ?? outcome;
}

export const CAPTURE_MISSING_REASON_LABELS: Record<CaptureMissingReason, string> = {
  get write_failed() {
    return t("diagnostics.missingReason.writeFailed");
  },
  get store_unavailable() {
    return t("diagnostics.missingReason.storeUnavailable");
  },
};

export const CAPTURE_TRUNCATION_REASON_LABELS: Record<CaptureTruncationReason, string> = {
  get step_size_limit() {
    return t("diagnostics.truncationReason.stepSizeLimit");
  },
};

export const CAPTURE_UNAVAILABLE_REASON_LABELS: Record<CaptureUnavailableReason, string> = {
  get store_not_configured() {
    return t("diagnostics.unavailableReason.storeNotConfigured");
  },
  get database_unavailable() {
    return t("diagnostics.unavailableReason.databaseUnavailable");
  },
  get encryption_unavailable() {
    return t("diagnostics.unavailableReason.encryptionUnavailable");
  },
  get corrupt_payload() {
    return t("diagnostics.unavailableReason.corruptPayload");
  },
};

export function captureMissingReasonLabel(reason: string | null): string {
  if (reason === null) return t("diagnostics.missingReason.unknown");
  return (
    CAPTURE_MISSING_REASON_LABELS[reason as CaptureMissingReason] ??
    t("diagnostics.missingReason.unknown")
  );
}

export function captureTruncationReasonLabel(reason: string | null): string {
  if (reason === null) return t("diagnostics.truncationReason.unknown");
  return (
    CAPTURE_TRUNCATION_REASON_LABELS[reason as CaptureTruncationReason] ??
    t("diagnostics.truncationReason.unknown")
  );
}

export function captureUnavailableReasonLabel(reason: string | null): string {
  if (reason === null) return t("diagnostics.unavailableReason.storeUnavailable");
  return (
    CAPTURE_UNAVAILABLE_REASON_LABELS[reason as CaptureUnavailableReason] ??
    t("diagnostics.unavailableReason.storeUnavailable")
  );
}

export function captureStepStatus(
  step: Pick<
    CaptureStep,
    | "capture_status"
    | "missing_reason"
    | "outcome"
    | "error_code"
    | "truncated"
    | "truncation_reason"
  >,
): { primary: string; truncation: string | null } {
  if (step.capture_status === "missing") {
    return {
      primary: t("diagnostics.step.missing", {
        reason: captureMissingReasonLabel(step.missing_reason),
      }),
      truncation: null,
    };
  }
  const outcome = captureOutcomeLabel(step.outcome);
  const primary = step.error_code ? `${outcome} · ${step.error_code}` : outcome;
  const truncation = step.truncated
    ? t("diagnostics.step.truncated", {
        reason: captureTruncationReasonLabel(step.truncation_reason),
      })
    : null;
  return { primary, truncation };
}

function isKnownUnavailableReason(reason: string | null): reason is CaptureUnavailableReason {
  return (
    reason !== null &&
    Object.prototype.hasOwnProperty.call(CAPTURE_UNAVAILABLE_REASON_LABELS, reason)
  );
}

export function classifyDiagnosticsFailure(
  error: unknown,
  fallbackMessage: string,
): DiagnosticsFailure {
  if (error instanceof ChatRequestError && error.code === "storage_unavailable") {
    return {
      kind: "unavailable",
      reason: isKnownUnavailableReason(error.reason) ? error.reason : null,
      label: captureUnavailableReasonLabel(error.reason),
    };
  }
  return {
    kind: "error",
    message: error instanceof Error && error.message ? error.message : fallbackMessage,
  };
}

export function groupStepsByTurn(steps: readonly CaptureStep[]): CaptureTurn[] {
  const groups = new Map<string, CaptureStep[]>();
  for (const step of steps) {
    const list = groups.get(step.turn_id) ?? [];
    list.push(step);
    groups.set(step.turn_id, list);
  }
  return [...groups.entries()].map(([turnId, items]) => ({
    turnId,
    steps: items,
  }));
}

export function componentBodyText(body: unknown): string {
  if (typeof body === "string") return body;
  if (body === null || body === undefined) return "";
  return JSON.stringify(body, null, 2);
}

export function formatByteSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const value = Math.trunc(bytes);
  if (value < 1024) return `${value} B`;
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(1).replace(/\.0$/, "")} ${units[unit]}`;
}

export async function readCaptureConfig(signal?: AbortSignal): Promise<CaptureConfig> {
  return chatRequest<CaptureConfig>("/diagnostics/context/settings", { signal });
}

export async function updateCaptureConfig(input: {
  enabled: boolean;
  retention_days: number;
  expected_version?: number | null;
}): Promise<CaptureConfig> {
  return chatRequest<CaptureConfig>("/diagnostics/context/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function readCaptureSummary(
  signal?: AbortSignal,
): Promise<CaptureStorageSummary> {
  return chatRequest<CaptureStorageSummary>("/diagnostics/context/summary", { signal });
}

export async function deleteAllCaptures(): Promise<CaptureDeleteResult> {
  return chatRequest<CaptureDeleteResult>("/diagnostics/context/captures", {
    method: "DELETE",
  });
}

export async function readCaptureStreams(
  signal: AbortSignal,
): Promise<CaptureStreamSummary[]> {
  const page = await chatRequest<{
    items: CaptureStreamSummary[];
    next_cursor: number | null;
  }>("/diagnostics/context/streams?kind=conversation&limit=100", { signal });
  return page.items;
}

export async function readCaptureSteps(
  kind: CaptureStreamKind,
  streamId: string,
  signal: AbortSignal,
): Promise<CaptureSteps> {
  return chatRequest<CaptureSteps>(
    `/diagnostics/context/streams/${kind}/${encodeURIComponent(streamId)}/steps`,
    { signal },
    15000,
  );
}

export async function readCaptureStep(
  kind: CaptureStreamKind,
  streamId: string,
  stepId: string,
  signal: AbortSignal,
): Promise<CaptureStep> {
  return chatRequest<CaptureStep>(
    `/diagnostics/context/streams/${kind}/${encodeURIComponent(streamId)}/steps/${encodeURIComponent(stepId)}`,
    { signal },
    15000,
  );
}

export function exportFilename(
  disposition: string | null,
  kind: CaptureStreamKind,
  streamId: string,
  redacted = false,
): string {
  const match = /filename="([^"]+)"/.exec(disposition ?? "");
  if (match?.[1]) return match[1];
  return `context-${kind}-${streamId}-${redacted ? "redacted" : "raw"}.json`;
}

export async function downloadCaptureExport(
  kind: CaptureStreamKind,
  streamId: string,
  options: { redacted?: boolean } = {},
): Promise<string> {
  const redacted = options.redacted ?? false;
  const exportUrl = `/api/v1/diagnostics/context/streams/${kind}/${encodeURIComponent(streamId)}/export?redacted=${redacted ? "true" : "false"}`;
  const send = async (): Promise<Response> => {
    const proof = await deviceProofHeader("GET", exportUrl);
    const headers: Record<string, string> = { "X-CSRF-Token": csrfToken() };
    if (proof) headers[DEVICE_PROOF_HEADER] = proof;
    return fetch(exportUrl, {
      method: "GET",
      cache: "no-store",
      headers,
    });
  };
  const response = await retryExpiredSession(exportUrl, await send(), send);
  if (isSessionExpiredStatus(response.status)) expireSession();
  if (!response.ok) {
    const error = (await response.json().catch(() => ({}))) as {
      code?: string;
      message?: string;
      reason?: string;
    };
    throw new ChatRequestError(
      response.status,
      error.message ?? t("diagnostics.error.exportFailed"),
      error.code ?? "request_error",
      typeof error.reason === "string" ? error.reason : null,
    );
  }
  const filename = exportFilename(
    response.headers.get("Content-Disposition"),
    kind,
    streamId,
    redacted,
  );
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = "noopener";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
  return filename;
}
