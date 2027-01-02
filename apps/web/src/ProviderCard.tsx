import { Fragment, useEffect, useState } from "react";
import { DecisionOptionsFields } from "./DecisionOptionsFields";
import type { FormEvent } from "react";
import {
  ALL_AI_CAPABILITIES,
  ADAPTER_LABELS,
  CAPABILITY_LABELS,
  ERROR_LABELS,
  STATUS_LABELS,
  TYPECAST_TTS_MODELS,
  defaultDecisionOptions,
  defaultDecisionPath,
  isDecisionAdapter,
  parseProviderQueueSettings,
} from "./providersApi";
import type {
  AICapability,
  DecisionAdapterType,
  DecisionProviderOptions,
  LimitMode,
  ProviderCapability,
  ProviderCapabilitySettings,
  ProviderItem,
  ProviderQueueSettings,
  SlotStatus,
  SpeechOptions,
  STTSpeechOptions,
  UsageMetric,
  UsageWindow,
} from "./providersApi";
import { Button } from "./ui/primitives";

type ProviderCardProps = {
  item: ProviderItem;
  implementedCapabilities: ProviderCapability[];
  slot?: SlotStatus;
  busy: boolean;
  onTest: (item: ProviderItem) => Promise<void>;
  onSelectModel: (item: ProviderItem, capability: AICapability, model: string) => Promise<void>;
  onUpdate: (
    item: ProviderItem,
    patch: {
      endpoint: string;
      speech_options: SpeechOptions;
      capabilities: ProviderCapability[];
      capability_settings: ProviderCapabilitySettings;
      api_key?: string;
      timeout_seconds: number;
      queue: ProviderQueueSettings;
      is_default: boolean;
      enabled: boolean;
      allow_fallback: boolean;
      fallback_order: number;
      decision_options?: DecisionProviderOptions | null;
      usage_policy: {
        mode: LimitMode;
        metric: UsageMetric;
        window: UsageWindow;
        threshold: number | null;
      };
    },
  ) => Promise<void>;
  onCheckSlot: (item: ProviderItem) => Promise<void>;
  onReleaseSlot: (item: ProviderItem, slot: SlotStatus, reason: string) => Promise<void>;
  onDelete: (item: ProviderItem) => Promise<void>;
};

export function ProviderCard({
  item,
  implementedCapabilities,
  slot,
  busy,
  onTest,
  onSelectModel,
  onUpdate,
  onCheckSlot,
  onReleaseSlot,
  onDelete,
}: ProviderCardProps) {
  const [editing, setEditing] = useState(false);
  const [capabilitySettings, setCapabilitySettings] = useState(item.capability.settings);
  const [speech, setSpeech] = useState<SpeechOptions>(item.speech_options);
  const [endpoint, setEndpoint] = useState(item.endpoint);
  const [capabilities, setCapabilities] = useState<ProviderCapability[]>(item.capabilities);
  const [newApiKey, setNewApiKey] = useState("");
  const [timeoutSeconds, setTimeoutSeconds] = useState(String(item.timeout_seconds));
  const [queueConcurrency, setQueueConcurrency] = useState(
    String(item.queue.concurrency),
  );
  const [queueBufferSize, setQueueBufferSize] = useState(
    String(item.queue.buffer_size),
  );
  const [isDefault, setIsDefault] = useState(item.is_default);
  const [enabled, setEnabled] = useState(item.enabled);
  const [allowFallback, setAllowFallback] = useState(item.allow_fallback);
  const [fallbackOrder, setFallbackOrder] = useState(String(item.fallback_order));
  const [decisionOptions, setDecisionOptions] = useState<DecisionProviderOptions>(() =>
    item.decision_options ??
    defaultDecisionOptions(
      isDecisionAdapter(item.adapter_type) ? item.adapter_type : "rest_decisions_v1",
    ),
  );
  const [limitMode, setLimitMode] = useState<LimitMode>(item.usage_policy.mode);
  const [limitMetric, setLimitMetric] = useState<UsageMetric>(item.usage_policy.metric);
  const [limitWindow, setLimitWindow] = useState<UsageWindow>(item.usage_policy.window);
  const [limitThreshold, setLimitThreshold] = useState(
    item.usage_policy.threshold !== null ? String(item.usage_policy.threshold) : "",
  );
  const [releaseReason, setReleaseReason] = useState("");
  const [manualModels, setManualModels] = useState<Partial<Record<ProviderCapability, string>>>(
    item.capability_models,
  );
  const [customMode, setCustomMode] = useState<Partial<Record<ProviderCapability, boolean>>>({});
  const [typecastTtsModel, setTypecastTtsModel] = useState(
    item.capability_models.tts ?? TYPECAST_TTS_MODELS[0],
  );
  const decisionProtocol: DecisionAdapterType = isDecisionAdapter(item.adapter_type)
    ? item.adapter_type
    : "rest_decisions_v1";
  const isDecision = isDecisionAdapter(item.adapter_type);

  useEffect(() => {
    const saved = item.capability_models.tts;
    setTypecastTtsModel(
      saved && (TYPECAST_TTS_MODELS as readonly string[]).includes(saved)
        ? saved
        : (saved || TYPECAST_TTS_MODELS[0]),
    );
  }, [item.capability_models.tts]);

  const savedTypecastModel = item.capability_models.tts ?? "";
  const typecastModelOptions =
    savedTypecastModel && !(TYPECAST_TTS_MODELS as readonly string[]).includes(savedTypecastModel)
      ? [savedTypecastModel, ...TYPECAST_TTS_MODELS]
      : [...TYPECAST_TTS_MODELS];

  function openEdit() {
    setCapabilitySettings(item.capability.settings);
    setSpeech(item.speech_options);
    setEndpoint(item.endpoint);
    setCapabilities(item.capabilities);
    setNewApiKey("");
    setTimeoutSeconds(String(item.timeout_seconds));
    setQueueConcurrency(String(item.queue.concurrency));
    setQueueBufferSize(String(item.queue.buffer_size));
    setIsDefault(item.is_default);
    setEnabled(item.enabled);
    setAllowFallback(item.allow_fallback);
    setFallbackOrder(String(item.fallback_order));
    setDecisionOptions(item.decision_options ?? defaultDecisionOptions(decisionProtocol));
    setLimitMode(item.usage_policy.mode);
    setLimitMetric(item.usage_policy.metric);
    setLimitWindow(item.usage_policy.window);
    setLimitThreshold(
      item.usage_policy.threshold !== null ? String(item.usage_policy.threshold) : "",
    );
    setEditing(true);
  }

  const supportedCapabilities: readonly ProviderCapability[] = isDecision
    ? ["decision"]
    : item.adapter_type === "typecast"
      ? ["tts"]
      : ALL_AI_CAPABILITIES;

  function toggleCap(cap: AICapability) {
    if (!supportedCapabilities.includes(cap)) return;
    setCapabilities((prev) => {
      if (prev.includes(cap)) {
        return prev.length > 1 ? prev.filter((c) => c !== cap) : prev;
      }
      return [...prev, cap];
    });
  }

  function updateSttLanguage(language: string | null) {
    setSpeech((prev) => ({
      ...prev,
      stt: { ...(prev.stt ?? { language: "ko" }), language },
    }));
  }

  const sttOptions: STTSpeechOptions = speech.stt ?? { language: "ko" };

  async function handleSaveEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const keyClean = newApiKey.trim();
    const effectiveCapabilities: ProviderCapability[] = isDecision
      ? item.capabilities
      : capabilities.filter((cap) => supportedCapabilities.includes(cap));
    if (!isDecision && effectiveCapabilities.length === 0) {
      effectiveCapabilities.push("tts");
    }
    try {
      await onUpdate(item, {
        capability_settings: capabilitySettings,
        endpoint: endpoint.trim(),
        speech_options: {
          schema_version: 1,
          stt: effectiveCapabilities.includes("stt")
            ? { language: sttOptions.language }
            : null,
        },
        capabilities: effectiveCapabilities,
        ...(keyClean ? { api_key: keyClean } : {}),
        timeout_seconds: Number(timeoutSeconds) || item.timeout_seconds,
        queue: parseProviderQueueSettings(queueConcurrency, queueBufferSize, item.queue),
        is_default: isDecision ? false : isDefault,
        enabled,
        allow_fallback: isDecision ? false : allowFallback,
        fallback_order: isDecision ? 0 : Number(fallbackOrder) || 0,
        ...(isDecision ? { decision_options: decisionOptions } : {}),
        usage_policy: {
          mode: limitMode,
          metric: limitMetric,
          window: limitWindow,
          threshold: limitMode === "unlimited" ? null : Number(limitThreshold),
        },
      });
    } catch {
      return;
    }
    setNewApiKey("");
    setEditing(false);
  }

  const hasLlm = item.capabilities.includes("llm");

  return (
    <li className="provider-card" data-provider-id={item.id}>
      <div className="provider-card-header">
        <strong>{item.provider_key}</strong>
        <div className="provider-badges">
          {item.capabilities.map((cap) => (
            <span key={cap} className="badge">{cap.toUpperCase()}</span>
          ))}
          {hasLlm && <span className="badge">LLM 슬롯 1</span>}
          {item.is_default && <span className="badge badge-primary">기본</span>}
          {!item.enabled && <span className="badge">비활성</span>}
          <span className="badge">{STATUS_LABELS[item.capability.last_test_status]}</span>
        </div>
      </div>
      <p className="provider-meta">Provider Type: {ADAPTER_LABELS[item.adapter_type]}</p>
      <p className="provider-meta">Endpoint: {item.endpoint}</p>
      <p className="provider-meta">
        요청 큐: 동시 {item.queue.concurrency}요청 · 대기 버퍼 {item.queue.buffer_size}
      </p>
      <p className="provider-meta">
        비밀 참조: {item.has_secret ? `${item.secret_ref} (write-only 저장됨)` : "미설정"} ·
        정책: {item.usage_policy.mode}
        {item.usage_policy.threshold !== null
          ? ` (${item.usage_policy.threshold} ${item.usage_policy.metric}/${item.usage_policy.window})`
          : ""}
      </p>
      {isDecision ? (
        <p className="provider-meta">
          Decision 경로: {item.decision_options?.path ?? defaultDecisionPath(decisionProtocol)} ·
          평가 모드: {item.decision_options?.evaluate_mode ?? "evaluate"} ·
          인증: {item.decision_options?.auth_type ?? "bearer_token"} ·
          Fallback: {item.decision_options?.fallback_strategy ?? "default_outcome"}
        </p>
      ) : (
        <>
          <p className="provider-meta">
            스트리밍 어댑터: {item.capability.supports_streaming ? "지원" : "미확인"} ·
            원격 취소 확인: {item.capability.supports_remote_cancel ? "지원" : "미지원"}
          </p>
          <p className="provider-meta">
            LLM 스트리밍 설정: {item.capability.settings.supports_streaming ? "사용" : "사용 안 함"} ·
            사용량 보고 요청: {item.capability.settings.supports_usage_reporting ? "사용" : "사용 안 함"}
          </p>
        </>
      )}
      {item.capability.last_test_error_code && (
        <p className="notice" role="alert">
          최근 검사 오류:{" "}
          {ERROR_LABELS[item.capability.last_test_error_code] ??
            item.capability.last_test_error_code}
        </p>
      )}

      {isDecision ? (
        <div className="provider-meta">
          <p>
            Decision Provider는 서버 런타임의 DecisionClient에 등록되어 판정 요청을 처리합니다.
            평가 경로·인증·Fallback 전략은 설정·키 편집에서 변경할 수 있습니다.
          </p>
        </div>
      ) : (
      <div className="provider-models">
        {item.capabilities
          .filter((cap): cap is AICapability => cap !== "decision")
          .map((cap) => {
          const selected = item.capability_models[cap] ?? "";
          const ready = implementedCapabilities.includes(cap);
          const discovered = item.capability.text_models;
          const isTypecastTts = item.adapter_type === "typecast" && cap === "tts";
          const useManual =
            discovered.length === 0 ||
            customMode[cap] === true ||
            (selected !== "" && !discovered.includes(selected));
          const draftVal = manualModels[cap] ?? selected;

          return (
            <Fragment key={cap}>
              <div
                className={
                  isTypecastTts
                    ? "provider-form-row provider-model-inline"
                    : "provider-form-row"
                }
              >
                <label htmlFor={`model-${item.id}-${cap}`}>
                  {CAPABILITY_LABELS[cap]} 모델
                  {!ready ? " (Phase 2+ 파이프라인 연결 예정)" : ""}
                </label>
                {isTypecastTts ? (
                  <>
                    <select
                      id={`model-${item.id}-${cap}`}
                      value={typecastTtsModel}
                      disabled={busy}
                      onChange={(event) => setTypecastTtsModel(event.target.value)}
                    >
                      {typecastModelOptions.map((model) => (
                        <option key={model} value={model}>{model}</option>
                      ))}
                    </select>
                    <Button
                      type="button"
                      size="sm"
                      hug
                      disabled={busy}
                      onClick={() => void onSelectModel(item, cap, typecastTtsModel)}
                    >
                      모델 저장
                    </Button>
                  </>
                ) : !useManual ? (
                  <select
                    id={`model-${item.id}-${cap}`}
                    value={selected}
                    disabled={busy}
                    onChange={(event) => {
                      const value = event.target.value;
                      if (value === "__custom__") {
                        setCustomMode((prev) => ({ ...prev, [cap]: true }));
                        setManualModels((prev) => ({ ...prev, [cap]: selected }));
                        return;
                      }
                      void onSelectModel(item, cap, value);
                    }}
                  >
                    <option value="">-- 활성 모델 선택 --</option>
                    {discovered.map((model) => (
                      <option key={model} value={model}>{model}</option>
                    ))}
                    <option value="__custom__">-- 직접 입력 --</option>
                  </select>
                ) : (
                  <div className="slot-release-form">
                    <input
                      id={`model-${item.id}-${cap}`}
                      value={draftVal}
                      disabled={busy}
                      onChange={(event) =>
                        setManualModels((prev) => ({ ...prev, [cap]: event.target.value }))
                      }
                      placeholder="모델 ID 입력 또는 연결·모델 검사 실행"
                      maxLength={128}
                    />
                    <Button
                      type="button"
                      size="sm"
                      disabled={busy}
                      onClick={() => {
                        setCustomMode((prev) => ({ ...prev, [cap]: false }));
                        void onSelectModel(item, cap, draftVal);
                      }}
                    >
                      모델 저장
                    </Button>
                    {discovered.length > 0 && (
                      <Button
                        type="button"
                        size="sm"
                        disabled={busy}
                        onClick={() => setCustomMode((prev) => ({ ...prev, [cap]: false }))}
                      >
                        목록에서 선택
                      </Button>
                    )}
                  </div>
                )}
              </div>
              {editing && cap === "stt" && (
                <div className="provider-form-row">
                  <label htmlFor={`speech-language-${item.id}`}>STT 인식 언어</label>
                  <select
                    id={`speech-language-${item.id}`}
                    value={sttOptions.language ?? ""}
                    onChange={(event) => updateSttLanguage(event.target.value || null)}
                  >
                    <option value="">자동 감지</option>
                    <option value="ko">한국어</option>
                    <option value="en">영어</option>
                  </select>
                </div>
              )}
            </Fragment>
          );
        })}
      </div>
      )}

      {!item.enabled && (
        <p className="provider-meta" role="note">
          비활성화된 Provider는 테스트 및 실행되지 않습니다. 활성화 후 즉시 테스트·사용할 수 있습니다.
        </p>
      )}

      <div className="provider-actions">
        <Button
          type="button"
          variant="primary"
          size="sm"
          disabled={busy || !item.enabled}
          onClick={() => void onTest(item)}
        >
          {busy ? "처리 중" : isDecision ? "설정 검사" : "연결·모델 검사"}
        </Button>
        <Button
          type="button"
          size="sm"
          disabled={busy}
          onClick={() => (editing ? setEditing(false) : openEdit())}
        >
          {editing ? "편집 닫기" : "설정·키 편집"}
        </Button>
        {hasLlm && (
          <Button type="button" size="sm" disabled={busy} onClick={() => void onCheckSlot(item)}>
            슬롯 상태 확인
          </Button>
        )}
        <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => void onDelete(item)}>
          삭제
        </Button>
      </div>

      {editing && (
        <form onSubmit={(event) => void handleSaveEdit(event)} className="provider-edit-form">
          <div className="provider-form-row">
            <label htmlFor={`edit-endpoint-${item.id}`}>Endpoint URL</label>
            <input
              id={`edit-endpoint-${item.id}`}
              type="url"
              required
              value={endpoint}
              onChange={(event) => setEndpoint(event.target.value)}
            />
          </div>
          {isDecision && (
            <DecisionOptionsFields
              idPrefix={`edit-${item.id}`}
              protocol={decisionProtocol}
              options={decisionOptions}
              onChange={setDecisionOptions}
              disabled={busy}
            />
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
                        checked={capabilities.includes(cap)}
                        disabled={!supportedCapabilities.includes(cap)}
                        onChange={() => toggleCap(cap)}
                      />
                      {CAPABILITY_LABELS[cap]}
                    </label>
                  ))}
                </div>
              </fieldset>
              <fieldset className="provider-cap-fieldset" disabled={busy}>
                <legend>세부 capability 설정</legend>
                <div className="provider-checkboxes">
                  <label>
                    <input type="checkbox" checked={capabilitySettings.supports_streaming}
                      onChange={(event) => setCapabilitySettings((prev) => ({ ...prev, supports_streaming: event.target.checked }))} />
                    LLM 스트리밍 사용
                  </label>
                  <label>
                    <input type="checkbox" checked={capabilitySettings.supports_usage_reporting}
                      onChange={(event) => setCapabilitySettings((prev) => ({ ...prev, supports_usage_reporting: event.target.checked }))} />
                    LLM 스트리밍 사용량 보고 요청
                  </label>
                </div>
                <p className="provider-meta">저장 후 다음 요청부터 적용합니다. 스트리밍을 끄면 이 소스의 텍스트 대화를 사용할 수 없습니다. 원격 취소 확인은 현재 어댑터에서 지원하지 않습니다.</p>
                <Button type="button" variant="ghost" size="sm" hug onClick={() => setCapabilitySettings({ supports_streaming: true, supports_usage_reporting: true, supports_remote_cancel: false })}>capability 기본값 복원</Button>
              </fieldset>
            </>
          )}
          <div className="provider-form-row">
            <label htmlFor={`edit-key-${item.id}`}>새 API Key (비워두면 기존 키 유지)</label>
            <input
              id={`edit-key-${item.id}`}
              type="password"
              autoComplete="off"
              value={newApiKey}
              onChange={(event) => setNewApiKey(event.target.value)}
              placeholder="키 회전 시에만 입력"
            />
          </div>
          {!isDecision && (
            <div className="provider-form-grid">
              <div className="provider-form-row">
                <label htmlFor={`edit-mode-${item.id}`}>사용량 정책</label>
                <select
                  id={`edit-mode-${item.id}`}
                  value={limitMode}
                  onChange={(event) => setLimitMode(event.target.value as LimitMode)}
                >
                  <option value="unlimited">Unlimited (무제한)</option>
                  <option value="soft">Soft (초과 경고)</option>
                  <option value="hard">Hard (초과 차단)</option>
                </select>
              </div>
              <div className="provider-form-row">
                <label htmlFor={`edit-metric-${item.id}`}>단위</label>
                <select
                  id={`edit-metric-${item.id}`}
                  value={limitMetric}
                  onChange={(event) => setLimitMetric(event.target.value as UsageMetric)}
                >
                  <option value="requests">요청 수 (requests)</option>
                  <option value="tokens">토큰 (tokens)</option>
                  <option value="audio_seconds">오디오 (audio_seconds)</option>
                  <option value="cost">비용 (cost)</option>
                </select>
              </div>
              <div className="provider-form-row">
                <label htmlFor={`edit-window-${item.id}`}>기간</label>
                <select
                  id={`edit-window-${item.id}`}
                  value={limitWindow}
                  onChange={(event) => setLimitWindow(event.target.value as UsageWindow)}
                >
                  <option value="day">일간 (day)</option>
                  <option value="month">월간 (month)</option>
                </select>
              </div>
              {limitMode !== "unlimited" && (
                <div className="provider-form-row">
                  <label htmlFor={`edit-threshold-${item.id}`}>임계치</label>
                  <input
                    id={`edit-threshold-${item.id}`}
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
          <div className="provider-form-grid">
            <div className="provider-form-row">
              <label htmlFor={`edit-timeout-${item.id}`}>타임아웃 (초)</label>
              <input
                id={`edit-timeout-${item.id}`}
                type="number"
                min="1"
                max="600"
                value={timeoutSeconds}
                onChange={(event) => setTimeoutSeconds(event.target.value)}
              />
            </div>
            <div className="provider-form-row">
              <label htmlFor={`edit-queue-concurrency-${item.id}`}>동시 요청 상한</label>
              <input
                id={`edit-queue-concurrency-${item.id}`}
                type="number"
                min="1"
                step="1"
                required
                value={queueConcurrency}
                onChange={(event) => setQueueConcurrency(event.target.value)}
              />
            </div>
            <div className="provider-form-row">
              <label htmlFor={`edit-queue-buffer-${item.id}`}>대기 큐 크기</label>
              <input
                id={`edit-queue-buffer-${item.id}`}
                type="number"
                min="0"
                step="1"
                required
                value={queueBufferSize}
                onChange={(event) => setQueueBufferSize(event.target.value)}
              />
            </div>
            {!isDecision && (
              <div className="provider-form-row">
                <label htmlFor={`edit-fallback-order-${item.id}`}>Fallback 순서</label>
                <input
                  id={`edit-fallback-order-${item.id}`}
                  type="number"
                  min="0"
                  max="100"
                  value={fallbackOrder}
                  onChange={(event) => setFallbackOrder(event.target.value)}
                />
              </div>
            )}
          </div>
          <p className="provider-meta">
            요청 큐: 동시 실행 상한과 대기 버퍼 크기입니다. 저장 후 다음 요청부터 적용되며 대기 중인
            요청은 유지됩니다.
          </p>
          <div className="provider-checkboxes">
            <label>
              <input
                type="checkbox"
                checked={enabled}
                onChange={(event) => setEnabled(event.target.checked)}
              />
              활성화
            </label>
            {!isDecision && (
              <>
                <label>
                  <input
                    type="checkbox"
                    checked={isDefault}
                    onChange={(event) => setIsDefault(event.target.checked)}
                  />
                  기본 Provider
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={allowFallback}
                    onChange={(event) => setAllowFallback(event.target.checked)}
                  />
                  Fallback 허용
                </label>
              </>
            )}
          </div>
          <Button type="submit" variant="primary" size="sm" disabled={busy}>변경 저장</Button>
        </form>
      )}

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
                value={releaseReason}
                onChange={(event) => setReleaseReason(event.target.value)}
                placeholder="원격 요청 종료 확인 사유 입력"
                maxLength={200}
              />
              <Button
                type="button"
                size="sm"
                disabled={busy}
                onClick={() =>
                  void onReleaseSlot(item, slot, releaseReason).then(() => setReleaseReason(""))
                }
              >
                불명 슬롯 운영자 해제
              </Button>
            </div>
          )}
        </div>
      )}
    </li>
  );
}
