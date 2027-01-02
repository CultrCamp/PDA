import { authenticatedFetch, csrfToken, passkey } from "./authApi.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

const STEP_UP_CODES: ReadonlySet<string> = new Set([
  "step_up_required",
  "reauth_required",
]);

type ProviderReauth = () => Promise<void>;

let providerReauth: ProviderReauth = () => passkey("reauth-options");

/** Test hook: replace the Passkey step-up callback used after a 403 challenge. */
export function setProviderReauthHandler(handler: ProviderReauth | null): void {
  providerReauth = handler ?? (() => passkey("reauth-options"));
}

export type AICapability = "llm" | "stt" | "tts" | "embedding" | "vision";
export type DecisionProviderCapability = "decision";
export type ProviderCapability = AICapability | DecisionProviderCapability;
export type DecisionAdapterType = "rest_decisions_v1" | "typesafe_systemone_v1";
export type AdapterType = "openai_compatible" | "typecast" | DecisionAdapterType;

export const TYPECAST_TTS_MODELS = ["ssfm-v31", "ssfm-v30", "ssfm-v21"] as const;
export type LimitMode = "unlimited" | "soft" | "hard";
export type UsageMetric = "requests" | "tokens" | "cost" | "audio_seconds";
export type UsageWindow = "day" | "month";

export const ALL_AI_CAPABILITIES: readonly AICapability[] = [
  "llm",
  "stt",
  "tts",
  "embedding",
  "vision",
];

export const DECISION_ADAPTER_TYPES: readonly DecisionAdapterType[] = [
  "rest_decisions_v1",
  "typesafe_systemone_v1",
];

export const ADAPTER_LABELS: Record<AdapterType, string> = {
  openai_compatible: "OpenAI(호환)",
  typecast: "TypeCast TTS",
  rest_decisions_v1: "Decision Provider (REST)",
  typesafe_systemone_v1: "Decision Provider (SystemOne)",
};

export function isDecisionAdapter(
  adapterType: AdapterType | string,
): adapterType is DecisionAdapterType {
  return (DECISION_ADAPTER_TYPES as readonly string[]).includes(adapterType);
}

export const CAPABILITY_LABELS: Record<ProviderCapability, string> = {
  llm: "LLM (텍스트 대화)",
  stt: "STT (음성 인식)",
  tts: "TTS (음성 합성)",
  embedding: "Embedding (검색 벡터)",
  vision: "Vision (이미지 분석)",
  decision: "Decision (판정)",
};

export type DecisionEvaluateMode = "evaluate" | "record";
export type DecisionAuthType = "none" | "bearer_token" | "service_token" | "mtls";
export type DecisionFallbackStrategy =
  | "default_outcome"
  | "secondary_provider"
  | "fail_fast";
export type DecisionOutcome =
  | "ALLOW"
  | "BLOCK"
  | "QUARANTINE"
  | "MANUAL_REVIEW"
  | "APPROVE"
  | "DENY";

export type DecisionProviderOptions = {
  path: string;
  evaluate_mode: DecisionEvaluateMode;
  auth_type: DecisionAuthType;
  ca_cert_path: string | null;
  client_cert_path: string | null;
  client_key_path: string | null;
  fallback_strategy: DecisionFallbackStrategy;
  default_outcome: DecisionOutcome;
  secondary_provider_key: string | null;
  shadow_provider_key: string | null;
  pii_features: string[];
  model_routes: string[];
};

export function defaultDecisionPath(adapterType: DecisionAdapterType): string {
  return adapterType === "typesafe_systemone_v1"
    ? "/typesafe/v1/systemone"
    : "/v1/decisions";
}

export function defaultDecisionOptions(
  adapterType: DecisionAdapterType,
): DecisionProviderOptions {
  return {
    path: defaultDecisionPath(adapterType),
    evaluate_mode: "evaluate",
    auth_type: "bearer_token",
    ca_cert_path: null,
    client_cert_path: null,
    client_key_path: null,
    fallback_strategy: "default_outcome",
    default_outcome: "MANUAL_REVIEW",
    secondary_provider_key: null,
    shadow_provider_key: null,
    pii_features: [],
    model_routes: [],
  };
}

export type ProviderCapabilitySummary = {
  settings: ProviderCapabilitySettings;
  schema_version: 1;
  text_models: string[];
  voices?: string[];
  supports_streaming: boolean;
  supports_remote_cancel: boolean;
  supports_usage_reporting: boolean;
  last_tested_at: string | null;
  last_test_status: "untested" | "ok" | "error" | "unsupported";
  last_test_error_code: string | null;
  last_test_latency_ms: number | null;
};

export type ProviderCapabilitySettings = {
  supports_streaming: boolean;
  supports_usage_reporting: boolean;
  supports_remote_cancel: false;
};

export type UsagePolicy = {
  mode: LimitMode;
  metric: UsageMetric;
  window: UsageWindow;
  threshold: number | null;
  currency: string;
  version: number;
};

export type STTSpeechOptions = { language: string | null };
export type SpeechOptions = {
  schema_version: 1;
  stt: STTSpeechOptions | null;
};

export type ProviderQueueSettings = {
  concurrency: number;
  buffer_size: number;
};

export const DEFAULT_PROVIDER_QUEUE: ProviderQueueSettings = {
  concurrency: 1,
  buffer_size: 20,
};

export function parseProviderQueueSettings(
  concurrency: string,
  bufferSize: string,
  fallback: ProviderQueueSettings,
): ProviderQueueSettings {
  const parsedConcurrency = concurrency.trim() === "" ? Number.NaN : Number(concurrency);
  const parsedBufferSize = bufferSize.trim() === "" ? Number.NaN : Number(bufferSize);
  return {
    concurrency:
      Number.isInteger(parsedConcurrency) && parsedConcurrency >= 1
        ? parsedConcurrency
        : fallback.concurrency,
    buffer_size:
      Number.isInteger(parsedBufferSize) && parsedBufferSize >= 0
        ? parsedBufferSize
        : fallback.buffer_size,
  };
}

export type ProviderItem = {
  speech_options: SpeechOptions;
  id: string;
  provider_key: string;
  adapter_type: AdapterType;
  endpoint: string;
  capabilities: ProviderCapability[];
  capability_models: Partial<Record<ProviderCapability, string>>;
  secret_ref: string | null;
  has_secret: boolean;
  secret_rotated_at: string | null;
  max_concurrent_requests: 1;
  timeout_seconds: number;
  is_default: boolean;
  enabled: boolean;
  allow_fallback: boolean;
  fallback_order: number;
  capability: ProviderCapabilitySummary;
  usage_policy: UsagePolicy;
  queue: ProviderQueueSettings;
  decision_options: DecisionProviderOptions | null;
  policy_version: number;
};

export type ProviderList = {
  items: ProviderItem[];
  personal_single_slot_enforced: true;
  implemented_capabilities: AICapability[];
};

export type SlotStatus = {
  provider_id: string;
  lifecycle_state: "idle" | "active" | "unknown" | "uninitialized";
  request_id: string | null;
  owner_epoch: number;
  unknown_reason: string | null;
  started_at: string | null;
  updated_at: string | null;
};

export type UsageEntry = {
  id: string;
  provider_key: string;
  model: string;
  outcome: string;
  error_code: string | null;
  total_tokens: number;
  measured: boolean;
  latency_ms: number;
  estimated_cost: number | null;
  currency: string;
  soft_limit_warning: boolean;
  occurred_at: string;
  pricing_version?: number | null;
  unit?: "tokens" | "audio_seconds";
  audio_seconds?: number | null;
};

export type UsageSummary = {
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
  recent: UsageEntry[];
  next_cursor: string | null;
};

export const STATUS_LABELS: Record<ProviderCapabilitySummary["last_test_status"], string> = {
  untested: "미검사",
  ok: "연결·모델 확인됨",
  error: "연결 오류",
  unsupported: "미지원",
};

export const ERROR_LABELS: Record<string, string> = {
  auth_failed: "인증 키가 거부되었습니다.",
  rate_limited: "속도 제한(429)에 도달했습니다.",
  timeout: "엔드포인트 응답 시간이 초과되었습니다.",
  endpoint_blocked: "보안 정책상 허용되지 않는 엔드포인트입니다.",
  endpoint_unresolved: "Provider 호스트를 찾을 수 없습니다. 엔드포인트 주소를 확인해 주세요.",
  provider_error: "엔드포인트에 연결할 수 없습니다.",
  duplicate_key_scope: "동일한 API 키와 엔드포인트 조합은 중복 등록할 수 없습니다.",
  provider_disabled:
    "비활성화된 Provider는 테스트할 수 없습니다. Provider를 활성화한 뒤 다시 테스트해 주세요.",
  step_up_required: "본인 확인이 필요합니다. Passkey로 다시 확인해 주세요.",
  reauth_required: "본인 확인이 필요합니다. Passkey로 다시 확인해 주세요.",
};

export class ProviderRequestError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(code: string, message: string, status: number) {
    super(message);
    this.name = "ProviderRequestError";
    this.code = code;
    this.status = status;
  }
}

async function sendProviderRequest(path: string, init: RequestInit): Promise<Response> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (method !== "GET" && method !== "HEAD") {
    headers.set("X-CSRF-Token", csrfToken());
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const url = `/api/v1/providers${path}`;
  const response = await authenticatedFetch(url, {
    ...init,
    cache: "no-store",
    headers,
  });
  if (isSessionExpiredStatus(response.status)) expireSession();
  return response;
}

async function providerFailure(response: Response): Promise<{
  code: string;
  message: string;
}> {
  let message = "Provider 요청을 처리할 수 없습니다.";
  let code = "provider_request_failed";
  try {
    const payload = (await response.json()) as { code?: string; message?: string };
    if (payload.code) code = payload.code;
    message = (payload.code && ERROR_LABELS[payload.code]) || payload.message || message;
  } catch {
    // ignore non-JSON error body
  }
  return { code, message };
}

async function readProviderResponse<T>(response: Response): Promise<T> {
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export async function providerApiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const isMutation = method !== "GET" && method !== "HEAD";
  let response = await sendProviderRequest(path, init);
  if (!response.ok) {
    let failure = await providerFailure(response);
    if (isMutation && response.status === 403 && STEP_UP_CODES.has(failure.code)) {
      // Provider mutations are sensitive routes: the server answers
      // step_up_required when recent WebAuthn UV is missing. Ask for the
      // Passkey step-up once, then retry with the rotated CSRF token.
      await providerReauth();
      response = await sendProviderRequest(path, init);
      if (response.ok) return readProviderResponse<T>(response);
      failure = await providerFailure(response);
    }
    throw new ProviderRequestError(failure.code, failure.message, response.status);
  }
  return readProviderResponse<T>(response);
}
