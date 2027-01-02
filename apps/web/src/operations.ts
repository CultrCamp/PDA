import { ChatRequestError, chatRequest } from "./chat.ts";
import type { UsageSummary } from "./providersApi.ts";
import type { OpsDiagnostics } from "./slotDiagnostics.ts";

export type OperationsTone = "danger" | "warning" | "info" | "success" | "neutral";

export type OperationsDiagnostics = OpsDiagnostics & {
  unknown_slot_reasons?: Record<string, number> | null;
};

export type OperationsQuotaPolicy = {
  mode?: string | null;
  metric?: string | null;
  window?: string | null;
  threshold?: number | null;
  currency?: string | null;
  version?: number | null;
};

export type OperationsQuotaItem = {
  provider_id?: string | null;
  provider_key: string;
  state?: string | null;
  policy?: OperationsQuotaPolicy | null;
  used?: number | null;
  limit?: number | null;
  remaining?: number | null;
  window_usage?: number | null;
  ratio?: number | null;
};

export type OperationsUsageSummary = {
  total_requests: number;
  succeeded_count: number;
  failed_count: number;
  rate_limited_count: number;
  timeout_count: number;
  quota_blocked_count: number;
  measured_tokens: number;
  estimated_tokens: number;
  measured_audio_seconds?: number;
  estimated_audio_seconds?: number;
  estimated_cost: number;
  currency: string;
  pricing_versions?: number[];
  recent?: UsageSummary["recent"];
  next_cursor?: UsageSummary["next_cursor"];
};

export type OperationsUsageResponse = {
  summary: OperationsUsageSummary;
  quotas: OperationsQuotaItem[];
};

export type OperationsQueueCounters = {
  depth: number;
  inflight: number;
  rejected: number;
};

export type OperationsSlotStatus = {
  lifecycle_state: string;
  request_id: string | null;
  owner_epoch: number;
  unknown_reason: string | null;
};

export type OperationsProviderItem = {
  id?: string | null;
  provider_id?: string | null;
  provider_key: string;
  adapter_type: string;
  enabled: boolean;
  queue: OperationsQueueCounters;
  slot: OperationsSlotStatus;
  quota: OperationsQuotaItem | null;
  usage: OperationsUsageSummary | null;
};

export function operationsProviderId(
  item: { provider_id?: string | null; id?: string | null },
  fallback = "",
): string {
  return item.provider_id ?? item.id ?? fallback;
}

export type OperationsProvidersResponse = {
  items: OperationsProviderItem[];
};

export type OperationsAuditMetadata = Record<string, unknown>;

export type OperationsAuditItem = {
  id?: string | null;
  event_id?: string | null;
  domain: string;
  action: string;
  outcome: string;
  occurred_at: string | null;
  trace_id?: string | null;
  actor_id?: string | null;
  actor_scope?: string | null;
  object_ref?: string | null;
  error_code?: string | null;
  reason?: string | null;
  metadata?: OperationsAuditMetadata | null;
};

export type OperationsAuditResponse = {
  audits: OperationsAuditItem[];
  operational_events: unknown[];
  operational_log_unavailable: boolean;
  operational_log_source: string;
};

type RawOperationsAuditResponse = {
  audits?: OperationsAuditItem[] | null;
  items?: OperationsAuditItem[] | null;
  operational_events?: unknown[] | null;
  operational_log_unavailable?: boolean | null;
  operational_log_source?: string | null;
};

export type OperationsLogTrace = {
  trace_id?: string | null;
  turn_id?: string | null;
  job_id?: string | null;
  request_id?: string | null;
  span_id?: string | null;
  parent_span_id?: string | null;
  tool_call_id?: string | null;
  external_request_id?: string | null;
  attempt?: number | null;
  retry_index?: number | null;
  parallel_branch_id?: string | null;
};

export type OperationsLogEvent = {
  timestamp: string;
  level: string;
  component: string;
  event: string;
  message?: string | null;
  outcome?: string | null;
  reason?: string | null;
  duration_ms?: number | null;
  trace?: OperationsLogTrace | null;
  trace_id?: string | null;
  fields?: Record<string, unknown> | null;
};

export type OperationsLogsResponse = {
  items: OperationsLogEvent[];
  next_cursor: number | string | null;
  source?: string | null;
  unavailable?: boolean;
  components?: string[] | null;
  known_components?: string[] | null;
};

export type OperationsAuditIntegrityTable = {
  domain: string;
  table: string;
  append_only: boolean;
  can_update: boolean;
  can_delete: boolean;
  can_truncate: boolean;
  rows: number;
};

export type OperationsAuditIntegrityResponse = {
  append_only: boolean | null;
  tables: OperationsAuditIntegrityTable[];
  unavailable: boolean;
};

export type OperationsFailureKind = "denied" | "unavailable" | "error";

export type OperationsFailure = {
  kind: OperationsFailureKind;
  message: string;
};

export type OperationsComponentOption = {
  readonly id: string;
  readonly label: string;
};

const COMPONENT_LABELS: Record<string, string> = {
  api: "API",
  chat: "대화",
  worker: "워커",
  gateway: "LLM",
  provider: "Provider",
  tool: "도구",
  speech: "음성",
  memory: "기억",
  emotion: "감정",
  personality: "성격",
  notification: "알림",
  retention: "보존",
  ephemeral: "임시 대화",
  deletion: "삭제",
  audit: "감사",
  config: "설정",
  server: "서버",
  stream: "스트림",
  widget: "위젯",
  reply_format: "응답 형식",
};

const LOG_COMPONENT_IDS = [
  "api",
  "chat",
  "worker",
  "gateway",
  "provider",
  "tool",
  "speech",
  "memory",
  "emotion",
  "personality",
  "notification",
  "retention",
  "ephemeral",
  "deletion",
  "audit",
  "config",
  "server",
  "stream",
  "widget",
  "reply_format",
] as const;

export const LOG_COMPONENTS: readonly OperationsComponentOption[] = LOG_COMPONENT_IDS.map(
  (id) => ({ id, label: COMPONENT_LABELS[id] }),
);

export const OPERATIONS_AUDIT_DOMAINS: readonly { readonly value: string; readonly label: string }[] = [
  { value: "", label: "전체" },
  { value: "auth", label: "인증" },
  { value: "provider", label: "Provider" },
  { value: "tool", label: "도구" },
  { value: "notification", label: "알림" },
];

export function operationsComponentLabel(component: string): string {
  const key = typeof component === "string" ? component.trim() : "";
  return COMPONENT_LABELS[key] ?? key;
}

export function operationsComponentOptions(
  known: readonly string[] | null | undefined,
): OperationsComponentOption[] {
  const seen = new Set<string>();
  const options: OperationsComponentOption[] = [];
  for (const item of LOG_COMPONENTS) {
    seen.add(item.id);
    options.push(item);
  }
  for (const raw of known ?? []) {
    if (typeof raw !== "string") continue;
    const id = raw.trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    options.push({ id, label: operationsComponentLabel(id) });
  }
  return options;
}

export function filterLogEvents(
  events: readonly OperationsLogEvent[],
  selected: readonly string[],
): OperationsLogEvent[] {
  if (selected.length === 0) return [];
  const allowed = new Set(selected);
  return events.filter((item) => allowed.has(item.component));
}

export function toggleComponent(selected: readonly string[], component: string): string[] {
  return selected.includes(component)
    ? selected.filter((item) => item !== component)
    : [...selected, component];
}

export function logLevelTone(level: string): OperationsTone {
  switch ((level ?? "").trim().toLowerCase()) {
    case "error":
      return "danger";
    case "warning":
    case "warn":
      return "warning";
    case "info":
      return "info";
    default:
      return "neutral";
  }
}

export function operationsAuditDomainLabel(domain: string): string {
  switch (domain) {
    case "auth":
      return "인증";
    case "provider":
      return "Provider";
    case "tool":
      return "도구";
    case "notification":
      return "알림";
    default:
      return domain;
  }
}

export function auditOutcomeTone(outcome: string): OperationsTone {
  switch ((outcome ?? "").trim().toLowerCase()) {
    case "ok":
    case "succeeded":
    case "success":
      return "success";
    case "denied":
    case "failed":
    case "error":
      return "danger";
    default:
      return "neutral";
  }
}

export function workerStateLabel(state: string | null | undefined): string {
  switch (state) {
    case "ready":
      return "정상";
    case "blocked":
      return "차단";
    case "stale":
      return "지연";
    case "missing":
      return "없음";
    default:
      return "없음";
  }
}

export function slotStateLabel(state: string | null | undefined): string {
  switch (state) {
    case "idle":
      return "유휴";
    case "active":
      return "사용 중";
    case "unknown":
      return "불명";
    case "uninitialized":
      return "초기화 전";
    default:
      return state ?? "";
  }
}

export function operationsQuotaStateLabel(state: string | null | undefined): string {
  switch (state) {
    case "unlimited":
      return "무제한";
    case "ok":
    case "normal":
      return "정상";
    case "warning":
      return "경고";
    case "blocked":
      return "차단";
    default:
      return state ?? "없음";
  }
}

export function auditIntegrityTone(appendOnly: boolean | null | undefined): OperationsTone {
  if (appendOnly === true) return "success";
  if (appendOnly === false) return "danger";
  return "neutral";
}

export function auditIntegrityGrantedPrivileges(table: {
  can_update: boolean;
  can_delete: boolean;
  can_truncate: boolean;
}): string[] {
  const privileges: string[] = [];
  if (table.can_update) privileges.push("UPDATE");
  if (table.can_delete) privileges.push("DELETE");
  if (table.can_truncate) privileges.push("TRUNCATE");
  return privileges;
}

export function quotaStateTone(state: string | null | undefined): OperationsTone {
  switch (state) {
    case "ok":
    case "normal":
      return "success";
    case "warning":
      return "warning";
    case "blocked":
      return "danger";
    default:
      return "neutral";
  }
}

export function formatHeartbeatAge(seconds: number | null | undefined): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds)) return "없음";
  return `${Math.max(0, Math.round(seconds))}초`;
}

export function logEventTraceId(item: OperationsLogEvent): string | null {
  if (typeof item.trace_id === "string" && item.trace_id.trim() !== "") {
    return item.trace_id;
  }
  const nested = item.trace?.trace_id;
  if (typeof nested === "string" && nested.trim() !== "") return nested;
  return null;
}

export const DEFAULT_LOG_FOLLOW = true;
export const LOG_FOLLOW_INTERVAL_MS = 3000;

export function logEventKey(item: OperationsLogEvent): string {
  return `${item.timestamp}:${item.component}:${item.event}:${logEventTraceId(item) ?? ""}`;
}

export function mergeFollowLogEvents(
  existing: readonly OperationsLogEvent[],
  incoming: readonly OperationsLogEvent[],
  maxItems = 500,
): OperationsLogEvent[] {
  const limit = Math.max(0, Math.floor(maxItems));
  const seen = new Set<string>();
  for (const item of existing) seen.add(logEventKey(item));
  const fresh: OperationsLogEvent[] = [];
  for (const item of incoming) {
    const key = logEventKey(item);
    if (seen.has(key)) continue;
    seen.add(key);
    fresh.push(item);
  }
  if (fresh.length === 0) {
    return existing.length > limit ? existing.slice(0, limit) : (existing as OperationsLogEvent[]);
  }
  return [...fresh, ...existing].slice(0, limit);
}

export function formatLogFields(fields: Record<string, unknown> | null | undefined): string {
  if (fields === null || fields === undefined) return "";
  if (typeof fields !== "object") return String(fields);
  try {
    return JSON.stringify(fields, null, 2) ?? "";
  } catch {
    return "";
  }
}

export function formatChangedFields(value: unknown): string {
  if (Array.isArray(value)) {
    return value
      .filter((item): item is string => typeof item === "string")
      .map((item) => item.trim())
      .filter((item) => item !== "")
      .join(", ");
  }
  if (typeof value === "string") {
    return value
      .split(",")
      .map((item) => item.trim())
      .filter((item) => item !== "")
      .join(", ");
  }
  return "";
}

export function formatEstimatedCost(
  value: number | null | undefined,
  currency?: string | null,
): string {
  const amount = typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 0;
  const code = typeof currency === "string" ? currency.trim() : "";
  const formatted =
    amount === 0 ? "0" : amount.toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
  return code === "" ? formatted : `${formatted} ${code}`;
}

export function classifyOperationsFailure(
  error: unknown,
  fallbackMessage: string,
): OperationsFailure {
  if (error instanceof ChatRequestError) {
    if (
      error.status === 403 ||
      error.code === "forbidden" ||
      error.code === "access_denied" ||
      error.code === "permission_denied"
    ) {
      return {
        kind: "denied",
        message: error.message || "접근 권한이 없습니다.",
      };
    }
    if (
      error.status === 503 ||
      error.code === "unavailable" ||
      error.code === "storage_unavailable" ||
      error.code === "ops_unavailable"
    ) {
      return {
        kind: "unavailable",
        message: error.message || "사용할 수 없습니다.",
      };
    }
    return {
      kind: "error",
      message: error.message || fallbackMessage,
    };
  }
  return {
    kind: "error",
    message: error instanceof Error && error.message ? error.message : fallbackMessage,
  };
}

export type OperationsAuditParams = {
  domain?: string;
  outcome?: string;
  trace_id?: string;
  limit?: number;
};

export type OperationsLogsParams = {
  components?: readonly string[];
  level?: string;
  outcome?: string;
  trace_id?: string;
  limit?: number;
  cursor?: number | string | null;
};

export async function readOperationsUsage(
  signal?: AbortSignal,
): Promise<OperationsUsageResponse> {
  return chatRequest<OperationsUsageResponse>("/ops/usage?limit=50", { signal });
}

export async function readOperationsProviders(
  signal?: AbortSignal,
): Promise<OperationsProvidersResponse> {
  return chatRequest<OperationsProvidersResponse>("/ops/providers", { signal });
}

export async function readOperationsAudit(
  params: OperationsAuditParams = {},
  signal?: AbortSignal,
): Promise<OperationsAuditResponse> {
  const query = new URLSearchParams();
  if (params.domain) query.set("domain", params.domain);
  if (params.outcome) query.set("outcome", params.outcome);
  const traceId = params.trace_id?.trim();
  if (traceId) query.set("trace_id", traceId);
  query.set("limit", String(params.limit ?? 50));
  const response = await chatRequest<RawOperationsAuditResponse>(
    `/ops/audit?${query.toString()}`,
    { signal },
  );
  return {
    audits: response.audits ?? response.items ?? [],
    operational_events: response.operational_events ?? [],
    operational_log_unavailable: response.operational_log_unavailable === true,
    operational_log_source: response.operational_log_source ?? "unavailable",
  };
}

function normalizeAuditIntegrityTable(value: unknown): OperationsAuditIntegrityTable | null {
  if (value === null || typeof value !== "object") return null;
  const record = value as Record<string, unknown>;
  if (typeof record.domain !== "string" || typeof record.table !== "string") return null;
  const canUpdate = record.can_update === true;
  const canDelete = record.can_delete === true;
  const canTruncate = record.can_truncate === true;
  const appendOnly =
    typeof record.append_only === "boolean"
      ? record.append_only
      : !(canUpdate || canDelete || canTruncate);
  return {
    domain: record.domain,
    table: record.table,
    append_only: appendOnly,
    can_update: canUpdate,
    can_delete: canDelete,
    can_truncate: canTruncate,
    rows:
      typeof record.rows === "number" && Number.isFinite(record.rows) ? record.rows : 0,
  };
}

export async function readOperationsAuditIntegrity(
  signal?: AbortSignal,
): Promise<OperationsAuditIntegrityResponse> {
  const response = await chatRequest<Partial<OperationsAuditIntegrityResponse>>(
    "/ops/audit/integrity",
    { signal },
  );
  const tables = Array.isArray(response.tables)
    ? response.tables
        .map(normalizeAuditIntegrityTable)
        .filter((item): item is OperationsAuditIntegrityTable => item !== null)
    : [];
  return {
    append_only: typeof response.append_only === "boolean" ? response.append_only : null,
    tables,
    unavailable: response.unavailable === true,
  };
}

export async function readOperationsLogs(
  params: OperationsLogsParams = {},
  signal?: AbortSignal,
): Promise<OperationsLogsResponse> {
  const query = new URLSearchParams();
  for (const component of params.components ?? []) {
    const trimmed = typeof component === "string" ? component.trim() : "";
    if (trimmed) query.append("component", trimmed);
  }
  if (params.level) query.set("level", params.level);
  if (params.outcome) query.set("outcome", params.outcome);
  const traceId = params.trace_id?.trim();
  if (traceId) query.set("trace_id", traceId);
  query.set("limit", String(params.limit ?? 100));
  if (params.cursor !== null && params.cursor !== undefined && params.cursor !== "") {
    query.set("cursor", String(params.cursor));
  }
  return chatRequest<OperationsLogsResponse>(`/ops/logs?${query.toString()}`, { signal });
}
