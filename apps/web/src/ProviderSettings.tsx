import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ProviderCard } from "./ProviderCard";
import { ERROR_LABELS, KIND_LABELS, providerApiFetch } from "./providersApi";
import type {
  AdapterType,
  LimitMode,
  ProviderCapability,
  ProviderItem,
  ProviderKind,
  ProviderList,
  SlotStatus,
  UsageMetric,
  UsageSummary,
  UsageWindow,
} from "./providersApi";

export function ProviderSettings() {
  const [list, setList] = useState<ProviderList | null>(null);
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [slots, setSlots] = useState<Record<string, SlotStatus>>({});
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
        providerApiFetch<ProviderList>(""),
        providerApiFetch<UsageSummary>("/usage"),
      ]);
      setList(providersData);
      setUsage(usageData);
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : "Provider 목록을 불러올 수 없습니다.",
      );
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
      await providerApiFetch<ProviderItem>("", {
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
      const result = await providerApiFetch<{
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
        setNotice(
          `${provider.provider_key}: ${ERROR_LABELS[result.error_code ?? ""] ?? "지원되지 않는 어댑터입니다."}`,
        );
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
      await providerApiFetch<ProviderItem>(`/${provider.id}`, {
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

  async function handleUpdate(provider: ProviderItem, patch: Record<string, unknown>) {
    setBusyId(provider.id);
    setError("");
    setNotice("");
    try {
      await providerApiFetch<ProviderItem>(`/${provider.id}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      });
      setNotice(`${provider.provider_key} 설정을 업데이트했습니다.`);
      await refresh();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Provider 수정에 실패했습니다.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleCheckSlot(provider: ProviderItem) {
    setBusyId(provider.id);
    setError("");
    try {
      const slot = await providerApiFetch<SlotStatus>(`/${provider.id}/slot`);
      setSlots((prev) => ({ ...prev, [provider.id]: slot }));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "슬롯 상태를 확인할 수 없습니다.");
    } finally {
      setBusyId(null);
    }
  }

  async function handleReleaseSlot(provider: ProviderItem, slot: SlotStatus, reason: string) {
    if (!slot.request_id) return;
    const cleanReason = reason.trim();
    if (cleanReason.length < 3) {
      setError("운영자 해제 사유를 3자 이상 입력해 주세요.");
      return;
    }
    setBusyId(provider.id);
    setError("");
    setNotice("");
    try {
      const updated = await providerApiFetch<SlotStatus>(`/${provider.id}/slot/release`, {
        method: "POST",
        body: JSON.stringify({
          request_id: slot.request_id,
          expected_epoch: slot.owner_epoch,
          reason: cleanReason,
        }),
      });
      setSlots((prev) => ({ ...prev, [provider.id]: updated }));
      setNotice(
        `${provider.provider_key} 슬롯을 안전하게 해제했습니다 (epoch ${updated.owner_epoch}).`,
      );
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
      await providerApiFetch<void>(`/${provider.id}`, { method: "DELETE" });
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
                <option value="openai_compatible">OpenAI-compatible HTTP</option>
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
          <p className="provider-meta">
            등록된 Provider가 없습니다. OpenAI-compatible source를 먼저 추가해 주세요.
          </p>
        ) : (
          <ul className="provider-list">
            {list.items.map((item) => (
              <ProviderCard
                key={item.id}
                item={item}
                slot={slots[item.id]}
                busy={busyId !== null}
                onTest={handleTest}
                onSelectModel={handleSelectModel}
                onUpdate={handleUpdate}
                onCheckSlot={handleCheckSlot}
                onReleaseSlot={handleReleaseSlot}
                onDelete={handleDelete}
              />
            ))}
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
