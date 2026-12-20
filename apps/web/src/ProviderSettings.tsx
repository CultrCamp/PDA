import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { csrfToken } from "./AuthGate";

type ProviderKind =
  | "llm"
  | "stt"
  | "tts"
  | "embedding"
  | "vision"
  | "search"
  | "weather"
  | "notification";

type AdapterType = "openai_compatible" | "mock" | "unimplemented";
type LimitMode = "unlimited" | "soft" | "hard";
type UsageMetric = "requests" | "tokens" | "cost";
type UsageWindow = "day" | "month";

type ProviderCapability = {
  text_models: string[];
  supports_streaming: boolean;
  supports_remote_cancel: boolean;
  supports_usage_reporting: boolean;
  last_tested_at: string | null;
  last_test_status: "untested" | "ok" | "error" | "unsupported";
  last_test_error_code: string | null;
  last_test_latency_ms: number | null;
};

type UsagePolicy = {
  mode: LimitMode;
  metric: UsageMetric;
  window: UsageWindow;
  threshold: number | null;
  currency: string;
  version: number;
};

type ProviderItem = {
  id: string;
  kind: ProviderKind;
  provider_key: string;
  adapter_type: AdapterType;
  endpoint: string;
  model_or_voice: string | null;
  secret_ref: string | null;
  has_secret: boolean;
  secret_rotated_at: string | null;
  max_concurrent_requests: 1;
  timeout_seconds: number;
  is_default: boolean;
  enabled: boolean;
  allow_fallback: boolean;
  fallback_order: number;
  capability: ProviderCapability;
  usage_policy: UsagePolicy;
  policy_version: number;
};

type ProviderList = {
  items: ProviderItem[];
  personal_single_slot_enforced: true;
  allowed_local_hosts: string[];
};

type SlotStatus = {
  provider_id: string;
  lifecycle_state: "idle" | "active" | "unknown" | "uninitialized";
  request_id: string | null;
  owner_epoch: number;
  unknown_reason: string | null;
  started_at: string | null;
  updated_at: string | null;
};

type UsageEntry = {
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
};

type UsageSummary = {
  total_requests: number;
  succeeded_count: number;
  failed_count: number;
  rate_limited_count: number;
  timeout_count: number;
  quota_blocked_count: number;
  measured_tokens: number;
  estimated_tokens: number;
  estimated_cost: number;
  currency: string;
  recent: UsageEntry[];
};

const KIND_LABELS: Record<ProviderKind, string> = {
  llm: "LLM (텍스트 대화)",
  stt: "STT (음성 인식)",
  tts: "TTS (음성 합성)",
  embedding: "Embedding (검색 벡터)",
  vision: "Vision (이미지 분석)",
  search: "Search (웹 검색)",
  weather: "Weather (날씨)",
  notification: "Notification (알림)",
};

const STATUS_LABELS: Record<ProviderCapability["last_test_status"], string> = {
  untested: "미검사",
  ok: "연결·지원 확인됨",
  error: "연결 오류",
  unsupported: "미지원 어댑터",
};

const ERROR_LABELS: Record<string, string> = {
  auth_failed: "인증 키가 거부되었습니다.",
  rate_limited: "속도 제한(429)에 도달했습니다.",
  timeout: "엔드포인트 응답 시간이 초과되었습니다.",
  endpoint_blocked: "보안 정책상 허용되지 않는 엔드포인트입니다.",
  connection_failed: "엔드포인트에 연결할 수 없습니다.",
  adapter_not_implemented: "아직 구현되지 않은 Provider 종류입니다(Phase 2+ 예정).",
  duplicate_key_scope: "동일한 API 키와 엔드포인트 조합은 중복 등록할 수 없습니다.",
};

async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.method && init.method !== "GET" && init.method !== "HEAD") {
    headers.set("X-CSRF-Token", csrfToken());
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`/api/v1/providers${path}`, {
    ...init,
    cache: "no-store",
    headers,
  });
  if (!response.ok) {
    let message = "Provider 요청을 처리할 수 없습니다.";
    try {
      const payload = (await response.json()) as { code?: string; message?: string };
      message = (payload.code && ERROR_LABELS[payload.code]) || payload.message || message;
    } catch {
      // ignore non-JSON error body
    }
    throw new Error(message);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export function ProviderSettings() {
  const [list, setList] = useState<ProviderList | null>(null);
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [slots, setSlots] = useState<Record<string, SlotStatus>>({});
  const [releaseReasons, setReleaseReasons] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  // Form state (API key is strictly write-only and cleared immediately on submit).
  const [kind, setKind] = useState<ProviderKind>("llm");
  const [adapterType, setAdapterType] = useState<AdapterType>("openai_compatible");
  const [providerKey, setProviderKey] = useState("");
  const [endpoint, setEndpoint] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [timeoutSeconds, setTimeoutSeconds] = useState("60");
  const [isDefault, setIsDefault] = useState(true);
  const [allowFallback, setAllowFallback] = useState(false);
  const [fallbackOrder, setFallbackOrder] = useState("0");
  const [limitMode, setLimitMode] = useState<LimitMode>("unlimited");
  const [limitMetric, setLimitMetric] = useState<UsageMetric>("requests");
  const [limitWindow, setLimitWindow] = useState<UsageWindow>("day");
  const [limitThreshold, setLimitThreshold] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [providersData, usageData] = await Promise.all([
        apiFetch<ProviderList>(""),
        apiFetch<UsageSummary>("/usage"),
      ]);
      setList(providersData);
      setUsage(usageData);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Provider 목록을 불러올 수 없습니다.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  function handleKindChange(nextKind: ProviderKind) {
    setKind(nextKind);
    setAdapterType(nextKind === "llm" ? "openai_compatible" : "unimplemented");
  }

  async function handleCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusyId("create");
    setError("");
    setNotice("");
    const parsedThreshold = limitMode === "unlimited" ? null : Number(limitThreshold);
    const keyToSend = apiKey.trim() || null;
    try {
      await apiFetch<ProviderItem>("", {
        method: "POST",
        body: JSON.stringify({
          kind,
          provider_key: providerKey.trim(),
          adapter_type: adapterType,
          endpoint: endpoint.trim(),
          api_key: keyToSend,
          max_concurrent_requests: 1,
          timeout_seconds: Number(timeoutSeconds) || 60,
          is_default: isDefault,
          enabled: true,
          allow_fallback: allowFallback,
          fallback_order: Number(fallbackOrder) || 0,
          usage_policy: {
            mode: limitMode,
            metric: limitMetric,
            window: limitWindow,
            threshold: parsedThreshold,
          },
        }),
      });
      // Immediately clear write-only secret from browser memory.
      setApiKey("");
      setProviderKey("");
      setEndpoint("");
      setNotice("Provider를 등록했습니다. API 키는 서버에만 암호화 저장되었습니다.");
      await refresh();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Provider 등록에 실패했습니다.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleTest(provider: ProviderItem) {
    setBusyId(provider.id);
    setError("");
    setNotice("");
    try {
      const result = await apiFetch<{
        status: ProviderCapability["last_test_status"];
        models: string[];
        latency_ms: number;
        error_code: string | null;
      }>(`/${provider.id}/test`, { method: "POST" });
      if (result.status === "ok") {
        setNotice(
          `${provider.provider_key}: 연결 확인 완료 (${result.models.length}개 활성 모델, ${result.latency_ms}ms)`,
        );
      } else if (result.status === "unsupported") {
        setNotice(`${provider.provider_key}: ${ERROR_LABELS[result.error_code ?? ""] ?? "지원되지 않는 어댑터입니다."}`);
      } else {
        setError(
          `${provider.provider_key}: ${ERROR_LABELS[result.error_code ?? ""] ?? result.error_code ?? "연결 검사 실패"}`,
        );
      }
      await refresh();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "연결 검사에 실패했습니다.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleSelectModel(provider: ProviderItem, model: string) {
    setBusyId(provider.id);
    setError("");
    setNotice("");
    try {
      await apiFetch<ProviderItem>(`/${provider.id}`, {
        method: "PATCH",
        body: JSON.stringify({ model_or_voice: model }),
      });
      setNotice(`${provider.provider_key} 활성 모델을 ${model}로 저장했습니다.`);
      await refresh();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "모델 저장에 실패했습니다.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleCheckSlot(provider: ProviderItem) {
    setBusyId(provider.id);
    setError("");
    try {
      const slot = await apiFetch<SlotStatus>(`/${provider.id}/slot`);
      setSlots((prev) => ({ ...prev, [provider.id]: slot }));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "슬롯 상태를 확인할 수 없습니다.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleReleaseSlot(provider: ProviderItem, slot: SlotStatus) {
    if (!slot.request_id) return;
    const reason = (releaseReasons[provider.id] ?? "").trim();
    if (reason.length < 3) {
      setError("운영자 해제 사유를 3자 이상 입력해 주세요.");
      return;
    }
    setBusyId(provider.id);
    setError("");
    setNotice("");
    try {
      const updated = await apiFetch<SlotStatus>(`/${provider.id}/slot/release`, {
        method: "POST",
        body: JSON.stringify({
          request_id: slot.request_id,
          expected_epoch: slot.owner_epoch,
          reason,
        }),
      });
      setSlots((prev) => ({ ...prev, [provider.id]: updated }));
      setReleaseReasons((prev) => ({ ...prev, [provider.id]: "" }));
      setNotice(`${provider.provider_key} 슬롯을 안전하게 해제했습니다 (epoch ${updated.owner_epoch}).`);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "슬롯 해제에 실패했습니다.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleDelete(provider: ProviderItem) {
    setBusyId(provider.id);
    setError("");
    setNotice("");
    try {
      await apiFetch<void>(`/${provider.id}`, { method: "DELETE" });
      setNotice(`${provider.provider_key} Provider를 삭제했습니다.`);
      await refresh();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Provider 삭제에 실패했습니다.");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="provider-settings">
      <p className="provider-policy-banner" role="note">
        모든 LLM 요청은 서버 Gateway에서 단일 활성 슬롯(동시 요청 1)으로 직렬 처리됩니다.
        API 키는 write-only로 서버에만 암호화 저장되며 브라우저로 반환되지 않습니다.
      </p>
      {list && list.allowed_local_hosts.length > 0 && (
        <p className="provider-meta">
          서버 허용 로컬 호스트: {list.allowed_local_hosts.join(", ")}
        </p>
      )}
      {error && <p className="notice" role="alert">{error}</p>}
      {notice && <p className="provider-notice" role="status">{notice}</p>}

      <section aria-label="새 Provider 등록" className="provider-section">
        <h2>새 Provider 등록</h2>
        <form onSubmit={(event) => void handleCreate(event)} className="provider-form">
          <div className="provider-form-row">
            <label htmlFor="provider-kind">종류</label>
            <select
              id="provider-kind"
              value={kind}
              onChange={(event) => handleKindChange(event.target.value as ProviderKind)}
            >
              {(Object.keys(KIND_LABELS) as ProviderKind[]).map((item) => (
                <option key={item} value={item}>{KIND_LABELS[item]}</option>
              ))}
            </select>
          </div>
          <div className="provider-form-row">
            <label htmlFor="provider-adapter">어댑터</label>
            <select
              id="provider-adapter"
              value={adapterType}
              onChange={(event) => setAdapterType(event.target.value as AdapterType)}
            >
              {kind === "llm" ? (
                <>
                  <option value="openai_compatible">OpenAI-compatible HTTP</option>
                  <option value="mock">Mock (합성 테스트)</option>
                </>
              ) : (
                <option value="unimplemented">미구현 (향후 단계 연결 예정)</option>
              )}
            </select>
          </div>
          <div className="provider-form-row">
            <label htmlFor="provider-key">식별자 (Provider Key)</label>
            <input
              id="provider-key"
              value={providerKey}
              onChange={(event) => setProviderKey(event.target.value)}
              placeholder="personal-openai"
              pattern="^[a-zA-Z0-9._-]+$"
              required
              maxLength={64}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor="provider-endpoint">Base URL (서버에서 호출)</label>
            <input
              id="provider-endpoint"
              type="url"
              value={endpoint}
              onChange={(event) => setEndpoint(event.target.value)}
              placeholder="https://api.example.test/v1"
              required
              maxLength={512}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor="provider-api-key">API Key (Write-only)</label>
            <input
              id="provider-api-key"
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              placeholder="서버 암호화 저장 (저장 후 표시되지 않음)"
              maxLength={1024}
            />
          </div>
          <div className="provider-form-grid">
            <div className="provider-form-row">
              <label htmlFor="provider-timeout">타임아웃 (초)</label>
              <input
                id="provider-timeout"
                type="number"
                min="1"
                max="600"
                value={timeoutSeconds}
                onChange={(event) => setTimeoutSeconds(event.target.value)}
              />
            </div>
            <div className="provider-form-row">
              <label htmlFor="provider-fallback-order">Fallback 순서</label>
              <input
                id="provider-fallback-order"
                type="number"
                min="0"
                max="100"
                value={fallbackOrder}
                onChange={(event) => setFallbackOrder(event.target.value)}
              />
            </div>
          </div>
          <div className="provider-form-grid">
            <div className="provider-form-row">
              <label htmlFor="provider-limit-mode">사용량 정책</label>
              <select
                id="provider-limit-mode"
                value={limitMode}
                onChange={(event) => setLimitMode(event.target.value as LimitMode)}
              >
                <option value="unlimited">Unlimited (무제한)</option>
                <option value="soft">Soft (초과 경고)</option>
                <option value="hard">Hard (초과 차단)</option>
              </select>
            </div>
            <div className="provider-form-row">
              <label htmlFor="provider-limit-metric">단위</label>
              <select
                id="provider-limit-metric"
                value={limitMetric}
                onChange={(event) => setLimitMetric(event.target.value as UsageMetric)}
              >
                <option value="requests">요청 수 (requests)</option>
                <option value="tokens">토큰 (tokens)</option>
                <option value="cost">비용 (cost)</option>
              </select>
            </div>
            <div className="provider-form-row">
              <label htmlFor="provider-limit-window">기간</label>
              <select
                id="provider-limit-window"
                value={limitWindow}
                onChange={(event) => setLimitWindow(event.target.value as UsageWindow)}
              >
                <option value="day">일간 (day)</option>
                <option value="month">월간 (month)</option>
              </select>
            </div>
            {limitMode !== "unlimited" && (
              <div className="provider-form-row">
                <label htmlFor="provider-limit-threshold">임계치</label>
                <input
                  id="provider-limit-threshold"
                  type="number"
                  min="0"
                  step="any"
                  required
                  value={limitThreshold}
                  onChange={(event) => setLimitThreshold(event.target.value)}
                />
              </div>
            )}
          </div>
          <div className="provider-checkboxes">
            <label>
              <input
                type="checkbox"
                checked={isDefault}
                onChange={(event) => setIsDefault(event.target.checked)}
              />
              기본 Provider로 지정
            </label>
            <label>
              <input
                type="checkbox"
                checked={allowFallback}
                onChange={(event) => setAllowFallback(event.target.checked)}
              />
              계약·정책 충족 시 Fallback 허용
            </label>
          </div>
          <button type="submit" disabled={busyId !== null}>
            {busyId === "create" ? "저장 중" : "Provider 저장"}
          </button>
        </form>
      </section>

      <section aria-label="등록된 Provider 목록" className="provider-section">
        <h2>등록된 Provider</h2>
        {loading ? (
          <p role="status">Provider 목록을 불러오는 중</p>
        ) : !list || list.items.length === 0 ? (
          <p className="provider-meta">등록된 Provider가 없습니다. OpenAI-compatible source를 먼저 추가해 주세요.</p>
        ) : (
          <ul className="provider-list">
            {list.items.map((item) => {
              const slot = slots[item.id];
              return (
                <li key={item.id} className="provider-card">
                  <div className="provider-card-header">
                    <strong>{item.provider_key}</strong>
                    <div className="provider-badges">
                      <span className="badge">{item.kind}</span>
                      <span className="badge">{item.adapter_type}</span>
                      <span className="badge">동시 1요청</span>
                      {item.is_default && <span className="badge badge-primary">기본</span>}
                      <span className="badge">{STATUS_LABELS[item.capability.last_test_status]}</span>
                    </div>
                  </div>
                  <p className="provider-meta">Endpoint: {item.endpoint}</p>
                  <p className="provider-meta">
                    비밀 참조: {item.has_secret ? `${item.secret_ref} (write-only 저장됨)` : "미설정"} ·
                    정책: {item.usage_policy.mode}
                    {item.usage_policy.threshold !== null
                      ? ` (${item.usage_policy.threshold} ${item.usage_policy.metric}/${item.usage_policy.window})`
                      : ""}
                  </p>
                  <p className="provider-meta">
                    선택 모델: {item.model_or_voice ?? "미선택 (연결 검사 후 활성 모델 선택)"} ·
                    스트리밍: {item.capability.supports_streaming ? "지원" : "미확인/미지원"} ·
                    원격 취소 확인: {item.capability.supports_remote_cancel ? "지원" : "미지원"}
                  </p>
                  {item.capability.last_test_error_code && (
                    <p className="notice" role="alert">
                      최근 검사 오류: {ERROR_LABELS[item.capability.last_test_error_code] ?? item.capability.last_test_error_code}
                    </p>
                  )}
                  {item.capability.text_models.length > 0 && (
                    <div className="provider-models">
                      <span>발견된 활성 모델:</span>
                      <div className="provider-model-chips">
                        {item.capability.text_models.map((model) => (
                          <button
                            key={model}
                            type="button"
                            className="chip chip-sm"
                            aria-pressed={item.model_or_voice === model}
                            disabled={busyId !== null}
                            onClick={() => void handleSelectModel(item, model)}
                          >
                            {model}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}
                  <div className="provider-actions">
                    <button
                      type="button"
                      disabled={busyId !== null}
                      onClick={() => void handleTest(item)}
                    >
                      {busyId === item.id ? "검사 중" : "연결·모델 검사"}
                    </button>
                    {item.kind === "llm" && (
                      <button
                        type="button"
                        disabled={busyId !== null}
                        onClick={() => void handleCheckSlot(item)}
                      >
                        슬롯 상태 확인
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={busyId !== null}
                      onClick={() => void handleDelete(item)}
                    >
                      삭제
                    </button>
                  </div>
                  {slot && (
                    <div className="slot-panel">
                      <p className="provider-meta">
                        슬롯 상태: <strong>{slot.lifecycle_state}</strong> (epoch {slot.owner_epoch})
                        {slot.request_id ? ` · 요청 ${slot.request_id}` : ""}
                        {slot.unknown_reason ? ` · 사유: ${slot.unknown_reason}` : ""}
                      </p>
                      {slot.lifecycle_state === "unknown" && slot.request_id && (
                        <div className="slot-release-form">
                          <label htmlFor={`release-${item.id}`}>운영자 해제 사유</label>
                          <input
                            id={`release-${item.id}`}
                            value={releaseReasons[item.id] ?? ""}
                            onChange={(event) =>
                              setReleaseReasons((prev) => ({
                                ...prev,
                                [item.id]: event.target.value,
                              }))
                            }
                            placeholder="원격 요청 종료 확인 사유 입력"
                            maxLength={200}
                          />
                          <button
                            type="button"
                            disabled={busyId !== null}
                            onClick={() => void handleReleaseSlot(item, slot)}
                          >
                            불명 슬롯 운영자 해제
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section aria-label="사용량 및 오류 요약" className="provider-section">
        <h2>사용량 · 오류 추적</h2>
        {usage ? (
          <>
            <p className="provider-meta">
              총 요청 {usage.total_requests} · 성공 {usage.succeeded_count} ·
              오류 {usage.failed_count} · 속도제한 {usage.rate_limited_count} ·
              타임아웃 {usage.timeout_count} · 한도차단 {usage.quota_blocked_count}
            </p>
            <p className="provider-meta">
              측정 토큰 {usage.measured_tokens} · 추정 토큰 {usage.estimated_tokens} ·
              추정 비용 {usage.estimated_cost} {usage.currency}
            </p>
          </>
        ) : (
          <p className="provider-meta">사용량 기록이 없습니다.</p>
        )}
      </section>
    </div>
  );
}
