import { csrfToken } from "./authApi.ts";
import { ChatRequestError, chatRequest } from "./chat.ts";

export type CaptureStreamKind = "conversation" | "agentic_task_run";
export type CaptureOutcome = "succeeded" | "failed" | "cancelled";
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

export const CAPTURE_KIND_LABELS: Record<CaptureKind, string> = {
  core_prompt: "핵심 프롬프트",
  tone: "말투",
  character_card: "캐릭터 카드",
  personality_expression: "성격 표현",
  memory_recall: "기억 회상",
  conversation_history: "대화 이력",
  tool_definition: "도구 정의",
  tool_call: "도구 호출",
  tool_result: "도구 결과",
};

export const CAPTURE_OUTCOME_LABELS: Record<CaptureOutcome, string> = {
  succeeded: "성공",
  failed: "실패",
  cancelled: "취소",
};

export function captureKindLabel(kind: string): string {
  return CAPTURE_KIND_LABELS[kind as CaptureKind] ?? kind;
}

export function captureOutcomeLabel(outcome: string): string {
  return CAPTURE_OUTCOME_LABELS[outcome as CaptureOutcome] ?? outcome;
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
  const response = await fetch(
    `/api/v1/diagnostics/context/streams/${kind}/${encodeURIComponent(streamId)}/export?redacted=${redacted ? "true" : "false"}`,
    {
      method: "GET",
      cache: "no-store",
      headers: { "X-CSRF-Token": csrfToken() },
    },
  );
  if (!response.ok) {
    const error = (await response.json().catch(() => ({}))) as {
      code?: string;
      message?: string;
    };
    throw new ChatRequestError(
      response.status,
      error.message ?? "내보내기에 실패했습니다.",
      error.code ?? "request_error",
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
