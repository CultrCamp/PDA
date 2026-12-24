import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ProviderCard } from "./ProviderCard";
import {
  ALL_AI_CAPABILITIES,
  CAPABILITY_LABELS,
  ERROR_LABELS,
  TYPECAST_TTS_MODELS,
  defaultDecisionOptions,
  defaultDecisionPath,
  isDecisionAdapter,
  providerApiFetch,
} from "./providersApi";
import type {
  AICapability,
  AdapterType,
  DecisionAdapterType,
  DecisionAuthType,
  DecisionEvaluateMode,
  DecisionFallbackStrategy,
  DecisionOutcome,
  DecisionProviderOptions,
  LimitMode,
  ProviderCapability,
  ProviderFeature,
  ProviderItem,
  ProviderList,
  SlotStatus,
  UsageMetric,
  UsageSummary,
  UsageWindow,
} from "./providersApi";

type ProviderTypeSelection = "openai_compatible" | "typecast" | "decision";

export function ProviderSettings() {
  const [list, setList] = useState<ProviderList | null>(null);
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [slots, setSlots] = useState<Record<string, SlotStatus>>({});
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const createDialogRef = useRef<HTMLElement>(null);
  const createCloseButtonRef = useRef<HTMLButtonElement>(null);

  // Form state (API key is strictly write-only and cleared immediately on submit).
  const [providerKey, setProviderKey] = useState("");
  const [adapterType, setAdapterType] = useState<ProviderTypeSelection>("openai_compatible");
  const [decisionProtocol, setDecisionProtocol] =
    useState<DecisionAdapterType>("rest_decisions_v1");
  const [decisionOptions, setDecisionOptions] = useState<DecisionProviderOptions>(() =>
    defaultDecisionOptions("rest_decisions_v1"),
  );
  const [endpoint, setEndpoint] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [capabilities, setCapabilities] = useState<AICapability[]>([
    "llm",
    "stt",
    "tts",
    "embedding",
  ]);
  const [capabilityModels, setCapabilityModels] = useState<Partial<Record<ProviderFeature, string>>>(
    {},
  );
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

  const closeCreate = useCallback(() => {
    setCreateOpen(false);
  }, []);

  useEffect(() => {
    if (!createOpen) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    createCloseButtonRef.current?.focus();

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeCreate();
        return;
      }
      if (event.key !== "Tab") return;
      const container = createDialogRef.current;
      if (!container) return;
      const focusables = Array.from(
        container.querySelectorAll<HTMLElement>(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      );
      if (focusables.length === 0) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      opener?.focus();
    };
  }, [createOpen, closeCreate]);

  const isTypecast = adapterType === "typecast";
  const isDecision = adapterType === "decision";
  const effectiveAdapterType: AdapterType = isDecision ? decisionProtocol : adapterType;
  const effectiveCapabilities: ProviderFeature[] = isTypecast
    ? ["tts"]
    : isDecision
      ? ["decision"]
      : capabilities;

  function changeAdapterType(next: ProviderTypeSelection) {
    setAdapterType(next);
    if (next === "typecast") {
      setCapabilities(["tts"]);
      setCapabilityModels((prev) => {
        const current = prev.tts ?? "";
        return {
          tts: (TYPECAST_TTS_MODELS as readonly string[]).includes(current)
            ? current
            : TYPECAST_TTS_MODELS[0],
        };
      });
    } else if (next === "decision") {
      setCapabilityModels({});
      setTimeoutSeconds("5");
      setIsDefault(false);
      setAllowFallback(false);
      setDecisionOptions(defaultDecisionOptions(decisionProtocol));
    } else {
      setCapabilityModels({});
    }
  }

  function changeDecisionProtocol(next: DecisionAdapterType) {
    setDecisionProtocol(next);
    setDecisionOptions((prev) => ({
      ...prev,
      path: defaultDecisionPath(next),
      evaluate_mode: "evaluate",
    }));
  }

  function toggleCapability(cap: AICapability) {
    if (isTypecast || isDecision) return;
    setCapabilities((prev) => {
      if (prev.includes(cap)) {
        return prev.length > 1 ? prev.filter((item) => item !== cap) : prev;
      }
      return [...prev, cap];
    });
  }

  async function handleCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusyId("create");
    setError("");
    setNotice("");
    const parsedThreshold = limitMode === "unlimited" ? null : Number(limitThreshold);
    const keyToSend = apiKey.trim() || null;
    const cleanedModels: Partial<Record<ProviderFeature, string>> = {};
    for (const cap of effectiveCapabilities) {
      const val = (capabilityModels[cap] ?? "").trim();
      if (val) cleanedModels[cap] = val;
    }
    const payload: Record<string, unknown> = {
      provider_key: providerKey.trim(),
      adapter_type: effectiveAdapterType,
      endpoint: endpoint.trim(),
      capabilities: effectiveCapabilities,
      capability_models: cleanedModels,
      api_key: keyToSend,
      max_concurrent_requests: 1,
      timeout_seconds: Number(timeoutSeconds) || 60,
      is_default: isDecision ? false : isDefault,
      enabled: true,
      allow_fallback: isDecision ? false : allowFallback,
      fallback_order: isDecision ? 0 : Number(fallbackOrder) || 0,
      usage_policy: {
        mode: limitMode,
        metric: limitMetric,
        window: limitWindow,
        threshold: parsedThreshold,
      },
    };
    if (isDecision) {
      payload.decision_options = decisionOptions;
    }
    try {
      await providerApiFetch<ProviderItem>("", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setApiKey("");
      setProviderKey("");
      setEndpoint("");
      setCapabilityModels({});
      if (isDecision) {
        setDecisionOptions(defaultDecisionOptions(decisionProtocol));
      }
      setNotice("Provider를 등록했습니다. API 키는 서버에만 암호화 저장되었습니다.");
      setCreateOpen(false);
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
        voices?: string[];
        latency_ms: number;
        error_code: string | null;
      }>(`/${provider.id}/test`, { method: "POST" });
      if (result.status === "ok") {
        if (isDecisionAdapter(provider.adapter_type)) {
          setNotice(
            `${provider.provider_key}: Decision Provider 설정 검증 완료 (${result.latency_ms}ms)`,
          );
        } else {
          const countLabel =
            provider.adapter_type === "typecast"
              ? `${result.voices?.length ?? 0}개 보이스`
              : `${result.models.length}개 활성 모델`;
          setNotice(
            `${provider.provider_key}: 연결 확인 완료 (${countLabel}, ${result.latency_ms}ms)`,
          );
        }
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

  async function handleSelectModel(
    provider: ProviderItem,
    capability: AICapability,
    model: string,
  ) {
    setBusyId(provider.id);
    setError("");
    setNotice("");
    const nextModels = { ...provider.capability_models };
    if (model.trim()) {
      nextModels[capability] = model.trim();
    } else {
      delete nextModels[capability];
    }
    try {
      await providerApiFetch<ProviderItem>(`/${provider.id}`, {
        method: "PATCH",
        body: JSON.stringify({ capability_models: nextModels }),
      });
      setNotice(
        model.trim()
          ? `${provider.provider_key}의 ${capability.toUpperCase()} 모델을 ${model}로 저장했습니다.`
          : `${provider.provider_key}의 ${capability.toUpperCase()} 모델 선택을 해제했습니다.`,
      );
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
      throw failure;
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
      setNotice(`${provider.provider_key} 소스를 삭제했습니다.`);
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
        Provider Type을 선택하고 LLM·STT·TTS·Embedding·Vision 기능 또는 Decision Provider를
        연결할 수 있습니다. 모든 AI 요청은 서버 Gateway(동시 1요청 슬롯)에서 처리되며, API 키는
        write-only로 서버에만 암호화 저장됩니다.
      </p>
      {error && !createOpen && <p className="notice" role="alert">{error}</p>}
      {notice && <p className="provider-notice" role="status">{notice}</p>}

      {createOpen && (
        <div
          className="provider-modal-backdrop"
          role="presentation"
          onClick={(event) => {
            if (event.target === event.currentTarget) closeCreate();
          }}
        >
          <section
            ref={createDialogRef}
            className="provider-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="provider-create-title"
          >
            <div className="provider-modal-header">
              <h2 id="provider-create-title">새 Provider 등록</h2>
              <button
                ref={createCloseButtonRef}
                type="button"
                className="chip"
                onClick={closeCreate}
                aria-label="새 Provider 등록 닫기"
              >
                닫기
              </button>
            </div>
            {error && <p className="notice" role="alert">{error}</p>}
            <form onSubmit={(event) => void handleCreate(event)} className="provider-form">
          <div className="provider-form-row">
            <label htmlFor="provider-type">Provider Type</label>
            <select
              id="provider-type"
              value={adapterType}
              onChange={(event) => changeAdapterType(event.target.value as ProviderTypeSelection)}
            >
              <option value="openai_compatible">OpenAI(호환)</option>
              <option value="typecast">TypeCast TTS</option>
              <option value="decision">Decision Provider</option>
            </select>
          </div>
          {isDecision && (
            <div className="provider-form-row">
              <label htmlFor="decision-protocol">Decision 프로토콜</label>
              <select
                id="decision-protocol"
                value={decisionProtocol}
                onChange={(event) =>
                  changeDecisionProtocol(event.target.value as DecisionAdapterType)
                }
              >
                <option value="rest_decisions_v1">REST (/v1/decisions)</option>
                <option value="typesafe_systemone_v1">SystemOne (/typesafe/v1/systemone)</option>
              </select>
            </div>
          )}
          <div className="provider-form-row">
            <label htmlFor="provider-key">식별자 (Provider Key)</label>
            <input
              id="provider-key"
              value={providerKey}
              onChange={(event) => setProviderKey(event.target.value)}
              placeholder="homelab-ai"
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
              placeholder={
                isDecision
                  ? "https://decisions.example.test"
                  : isTypecast
                    ? "https://api.typecast.ai"
                    : "https://api.example.test/v1"
              }
              required
              maxLength={512}
            />
            {isTypecast && (
              <p className="provider-meta">
                TypeCast는 경로를 포함하지 않은 호스트 URL만 입력하세요 (예: https://api.typecast.ai).
              </p>
            )}
            {isDecision && (
              <p className="provider-meta">
                Decision Provider의 Base URL은 서버에서 호출하며 사설·로컬 주소는 보안 정책으로 차단됩니다.
              </p>
            )}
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
          {isDecision && (
            <>
              <div className="provider-form-row">
                <label htmlFor="decision-auth-type">인증 방식</label>
                <select
                  id="decision-auth-type"
                  value={decisionOptions.auth_type}
                  onChange={(event) =>
                    setDecisionOptions((prev) => ({
                      ...prev,
                      auth_type: event.target.value as DecisionAuthType,
                    }))
                  }
                >
                  <option value="bearer_token">Bearer Token</option>
                  <option value="service_token">Service Token</option>
                  <option value="none">없음</option>
                </select>
              </div>
              <div className="provider-form-row">
                <label htmlFor="decision-path">평가 경로</label>
                <input
                  id="decision-path"
                  value={decisionOptions.path}
                  onChange={(event) =>
                    setDecisionOptions((prev) => ({ ...prev, path: event.target.value }))
                  }
                  placeholder={defaultDecisionPath(decisionProtocol)}
                  pattern="^/.*"
                  required
                  maxLength={256}
                />
              </div>
              {decisionProtocol === "rest_decisions_v1" && (
                <div className="provider-form-row">
                  <label htmlFor="decision-evaluate-mode">평가 모드</label>
                  <select
                    id="decision-evaluate-mode"
                    value={decisionOptions.evaluate_mode}
                    onChange={(event) =>
                      setDecisionOptions((prev) => ({
                        ...prev,
                        evaluate_mode: event.target.value as DecisionEvaluateMode,
                      }))
                    }
                  >
                    <option value="evaluate">단순 평가 (:evaluate)</option>
                    <option value="record">이력 저장 (/v1/decisions)</option>
                  </select>
                </div>
              )}
              <div className="provider-form-grid">
                <div className="provider-form-row">
                  <label htmlFor="decision-fallback-strategy">Fallback 전략</label>
                  <select
                    id="decision-fallback-strategy"
                    value={decisionOptions.fallback_strategy}
                    onChange={(event) =>
                      setDecisionOptions((prev) => ({
                        ...prev,
                        fallback_strategy: event.target.value as DecisionFallbackStrategy,
                        secondary_provider_key:
                          event.target.value === "secondary_provider"
                            ? prev.secondary_provider_key
                            : null,
                      }))
                    }
                  >
                    <option value="default_outcome">기본 안전 결과</option>
                    <option value="secondary_provider">보조 프로바이더</option>
                    <option value="fail_fast">즉시 실패</option>
                  </select>
                </div>
                {decisionOptions.fallback_strategy === "default_outcome" && (
                  <div className="provider-form-row">
                    <label htmlFor="decision-default-outcome">기본 결과</label>
                    <select
                      id="decision-default-outcome"
                      value={decisionOptions.default_outcome}
                      onChange={(event) =>
                        setDecisionOptions((prev) => ({
                          ...prev,
                          default_outcome: event.target.value as DecisionOutcome,
                        }))
                      }
                    >
                      {(["MANUAL_REVIEW", "ALLOW", "BLOCK", "QUARANTINE", "APPROVE", "DENY"] as const).map(
                        (outcome) => (
                          <option key={outcome} value={outcome}>{outcome}</option>
                        ),
                      )}
                    </select>
                  </div>
                )}
              </div>
              {decisionOptions.fallback_strategy === "secondary_provider" && (
                <div className="provider-form-row">
                  <label htmlFor="decision-secondary-provider">보조 Provider Key</label>
                  <input
                    id="decision-secondary-provider"
                    value={decisionOptions.secondary_provider_key ?? ""}
                    onChange={(event) =>
                      setDecisionOptions((prev) => ({
                        ...prev,
                        secondary_provider_key: event.target.value || null,
                      }))
                    }
                    placeholder="보조 Decision Provider의 Provider Key"
                    pattern="^[a-zA-Z0-9._-]+$"
                    required
                    maxLength={64}
                  />
                </div>
              )}
            </>
          )}
          {!isDecision && (
            <>
              <fieldset className="provider-cap-fieldset">
                <legend>이 소스에서 사용할 AI 기능</legend>
                <div className="provider-checkboxes">
                  {ALL_AI_CAPABILITIES.map((cap) => (
                    <label key={cap}>
                      <input
                        type="checkbox"
                        checked={effectiveCapabilities.includes(cap)}
                        disabled={isTypecast}
                        onChange={() => toggleCapability(cap)}
                      />
                      {CAPABILITY_LABELS[cap]}
                    </label>
                  ))}
                </div>
              </fieldset>
              <fieldset className="provider-cap-fieldset">
                <legend>기능별 모델 ID (비워두고 등록 후 연결·모델 검사에서 선택 가능)</legend>
                <div className="provider-form-grid">
                  {effectiveCapabilities.map((cap) => (
                    <div key={cap} className="provider-form-row">
                      <label htmlFor={`create-model-${cap}`}>{CAPABILITY_LABELS[cap]} 모델</label>
                      {isTypecast && cap === "tts" ? (
                        <select
                          id={`create-model-${cap}`}
                          value={capabilityModels[cap] ?? ""}
                          onChange={(event) =>
                            setCapabilityModels((prev) => ({ ...prev, [cap]: event.target.value }))
                          }
                        >
                          {TYPECAST_TTS_MODELS.map((model) => (
                            <option key={model} value={model}>{model}</option>
                          ))}
                        </select>
                      ) : (
                        <input
                          id={`create-model-${cap}`}
                          value={capabilityModels[cap] ?? ""}
                          onChange={(event) =>
                            setCapabilityModels((prev) => ({ ...prev, [cap]: event.target.value }))
                          }
                          placeholder="등록 후 연결 검사로 조회 또는 직접 입력"
                          maxLength={128}
                        />
                      )}
                    </div>
                  ))}
                </div>
              </fieldset>
            </>
          )}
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
            {!isDecision && (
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
            )}
          </div>
          {!isDecision && (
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
          )}
          {!isDecision && (
            <div className="provider-checkboxes">
              <label>
                <input
                  type="checkbox"
                  checked={isDefault}
                  onChange={(event) => setIsDefault(event.target.checked)}
                />
                기본 LLM 소스로 지정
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
          )}
          <button type="submit" disabled={busyId !== null}>
            {busyId === "create" ? "저장 중" : "Provider 저장"}
          </button>
        </form>
          </section>
        </div>
      )}

      <section aria-label="등록된 AI 소스 목록" className="provider-section">
        <div className="provider-section-header">
          <h2>등록된 AI 소스</h2>
          <button
            type="button"
            className="provider-add-button"
            onClick={() => {
              setError("");
              setNotice("");
              setCreateOpen(true);
            }}
            aria-label="새 Provider 등록"
            title="새 Provider 등록"
          >
            +
          </button>
        </div>
        {loading ? (
          <p role="status">Provider 목록을 불러오는 중</p>
        ) : !list || list.items.length === 0 ? (
          <p className="provider-meta">
            등록된 소스가 없습니다. OpenAI-compatible 소스를 추가해 주세요.
          </p>
        ) : (
          <ul className="provider-list">
            {list.items.map((item) => (
              <ProviderCard
                key={item.id}
                item={item}
                implementedCapabilities={list.implemented_capabilities}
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
