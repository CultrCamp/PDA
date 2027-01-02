import { authenticatedFetch, csrfToken, passkey } from "./authApi.ts";
import { t } from "./i18n/store.ts";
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
  get openai_compatible() {
    return t("providers.adapter.openaiCompatible");
  },
  get typecast() {
    return t("providers.adapter.typecast");
  },
  get rest_decisions_v1() {
    return t("providers.adapter.restDecisions");
  },
  get typesafe_systemone_v1() {
    return t("providers.adapter.typesafeSystemone");
  },
};

export function isDecisionAdapter(
  adapterType: AdapterType | string,
): adapterType is DecisionAdapterType {
  return (DECISION_ADAPTER_TYPES as readonly string[]).includes(adapterType);
}

export const CAPABILITY_LABELS: Record<ProviderCapability, string> = {
  get llm() {
    return t("providers.capability.llm");
  },
  get stt() {
    return t("providers.capability.stt");
  },
  get tts() {
    return t("providers.capability.tts");
  },
  get embedding() {
    return t("providers.capability.embedding");
  },
  get vision() {
    return t("providers.capability.vision");
  },
  get decision() {
    return t("providers.capability.decision");
  },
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
  get untested() {
    return t("providers.status.untested");
  },
  get ok() {
    return t("providers.status.ok");
  },
  get error() {
    return t("providers.status.error");
  },
  get unsupported() {
    return t("providers.status.unsupported");
  },
};

export const ERROR_LABELS: Record<string, string> = {
  get auth_failed() {
    return t("providers.error.authFailed");
  },
  get rate_limited() {
    return t("providers.error.rateLimited");
  },
  get timeout() {
    return t("providers.error.timeout");
  },
  get endpoint_blocked() {
    return t("providers.error.endpointBlocked");
  },
  get endpoint_unresolved() {
    return t("providers.error.endpointUnresolved");
  },
  get provider_error() {
    return t("providers.error.providerError");
  },
  get duplicate_key_scope() {
    return t("providers.error.duplicateKeyScope");
  },
  get provider_disabled() {
    return t("providers.error.providerDisabled");
  },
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
  let message = t("providers.error.requestFailed");
  let code = "provider_request_failed";
  try {
    const payload = (await response.json()) as { code?: string; message?: string };
    if (payload.code) code = payload.code;
    // The server localizes its own error messages; display a non-empty
    // server message verbatim and only fall back to the localized client
    // label when the server message is absent.
    const serverMessage =
      typeof payload.message === "string" && payload.message.trim() !== ""
        ? payload.message
        : "";
    // Step-up challenges always point the user at Passkey re-verification so
    // a persistent challenge never loops or shows a generic server string.
    message = STEP_UP_CODES.has(code)
      ? t("auth.device.stepUp")
      : serverMessage || ERROR_LABELS[code] || message;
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
