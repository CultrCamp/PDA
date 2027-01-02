import { Fragment, useEffect, useState } from "react";
import { DecisionOptionsFields } from "./DecisionOptionsFields";
import { useI18n } from "./i18n/store.ts";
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
  const { t } = useI18n();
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
          {hasLlm && <span className="badge">{t("providers.card.llmSlot")}</span>}
          {item.is_default && (
            <span className="badge badge-primary">{t("providers.card.default")}</span>
          )}
          {!item.enabled && <span className="badge">{t("providers.card.inactive")}</span>}
          <span className="badge">{STATUS_LABELS[item.capability.last_test_status]}</span>
        </div>
      </div>
      <p className="provider-meta">
        {t("providers.card.type", { type: ADAPTER_LABELS[item.adapter_type] })}
      </p>
      <p className="provider-meta">
        {t("providers.card.endpoint", { endpoint: item.endpoint })}
      </p>
      <p className="provider-meta">
        {t("providers.card.queue", {
          concurrency: item.queue.concurrency,
          buffer: item.queue.buffer_size,
        })}
      </p>
      <p className="provider-meta">
        {t("providers.card.secret", {
          secret: item.has_secret
            ? t("providers.card.secretSet", { secretRef: item.secret_ref ?? "" })
            : t("providers.card.secretUnset"),
        })}{" "}
        ·{" "}
        {item.usage_policy.threshold !== null
          ? t("providers.card.policyWithThreshold", {
              mode: item.usage_policy.mode,
              threshold: item.usage_policy.threshold,
              metric: item.usage_policy.metric,
              window: item.usage_policy.window,
            })
          : t("providers.card.policy", { mode: item.usage_policy.mode })}
      </p>
      {isDecision ? (
        <p className="provider-meta">
          {t("providers.card.decisionMeta", {
            path: item.decision_options?.path ?? defaultDecisionPath(decisionProtocol),
            mode: item.decision_options?.evaluate_mode ?? "evaluate",
            auth: item.decision_options?.auth_type ?? "bearer_token",
            strategy: item.decision_options?.fallback_strategy ?? "default_outcome",
          })}
        </p>
      ) : (
        <>
          <p className="provider-meta">
            {t("providers.card.streamingAdapter", {
              streaming: item.capability.supports_streaming
                ? t("providers.card.supported")
                : t("providers.card.unknown"),
              remoteCancel: item.capability.supports_remote_cancel
                ? t("providers.card.supported")
                : t("providers.card.unsupported"),
            })}
          </p>
          <p className="provider-meta">
            {t("providers.card.llmStreaming", {
              streaming: item.capability.settings.supports_streaming
                ? t("providers.card.on")
                : t("providers.card.off"),
              usageReporting: item.capability.settings.supports_usage_reporting
                ? t("providers.card.on")
                : t("providers.card.off"),
            })}
          </p>
        </>
      )}
      {item.capability.last_test_error_code && (
        <p className="notice" role="alert">
          {t("providers.card.lastError", {
            error:
              ERROR_LABELS[item.capability.last_test_error_code] ??
              item.capability.last_test_error_code,
          })}
        </p>
      )}

      {isDecision ? (
        <div className="provider-meta">
          <p>{t("providers.card.decisionNote")}</p>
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
                  {ready
                    ? t("providers.modelLabel", { capability: CAPABILITY_LABELS[cap] })
                    : t("providers.card.modelNotReady", {
                        capability: CAPABILITY_LABELS[cap],
                      })}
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
                      {t("providers.card.saveModel")}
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
                    <option value="">{t("providers.card.selectModelOption")}</option>
                    {discovered.map((model) => (
                      <option key={model} value={model}>{model}</option>
                    ))}
                    <option value="__custom__">{t("providers.card.customOption")}</option>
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
                      placeholder={t("providers.card.modelPlaceholder")}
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
                      {t("providers.card.saveModel")}
                    </Button>
                    {discovered.length > 0 && (
                      <Button
                        type="button"
                        size="sm"
                        disabled={busy}
                        onClick={() => setCustomMode((prev) => ({ ...prev, [cap]: false }))}
                      >
                        {t("providers.card.selectFromList")}
                      </Button>
                    )}
                  </div>
                )}
              </div>
              {editing && cap === "stt" && (
                <div className="provider-form-row">
                  <label htmlFor={`speech-language-${item.id}`}>
                    {t("providers.card.sttLanguageLabel")}
                  </label>
                  <select
                    id={`speech-language-${item.id}`}
                    value={sttOptions.language ?? ""}
                    onChange={(event) => updateSttLanguage(event.target.value || null)}
                  >
                    <option value="">{t("providers.card.sttLanguageAuto")}</option>
                    <option value="ko">{t("providers.card.sttLanguageKo")}</option>
                    <option value="en">{t("providers.card.sttLanguageEn")}</option>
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
          {t("providers.card.disabledNote")}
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
          {busy
            ? t("providers.card.busy")
            : isDecision
              ? t("providers.card.testDecision")
              : t("providers.card.test")}
        </Button>
        <Button
          type="button"
          size="sm"
          disabled={busy}
          onClick={() => (editing ? setEditing(false) : openEdit())}
        >
          {editing ? t("providers.card.editClose") : t("providers.card.editOpen")}
        </Button>
        {hasLlm && (
          <Button type="button" size="sm" disabled={busy} onClick={() => void onCheckSlot(item)}>
            {t("providers.card.checkSlot")}
          </Button>
        )}
        <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => void onDelete(item)}>
          {t("providers.card.delete")}
        </Button>
      </div>

      {editing && (
        <form onSubmit={(event) => void handleSaveEdit(event)} className="provider-edit-form">
          <div className="provider-form-row">
            <label htmlFor={`edit-endpoint-${item.id}`}>
              {t("providers.card.endpointUrlLabel")}
            </label>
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
                <legend>{t("providers.create.capabilitiesLegend")}</legend>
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
                <legend>{t("providers.card.capabilitySettingsLegend")}</legend>
                <div className="provider-checkboxes">
                  <label>
                    <input type="checkbox" checked={capabilitySettings.supports_streaming}
                      onChange={(event) => setCapabilitySettings((prev) => ({ ...prev, supports_streaming: event.target.checked }))} />
                    {t("providers.card.streamingEnabled")}
                  </label>
                  <label>
                    <input type="checkbox" checked={capabilitySettings.supports_usage_reporting}
                      onChange={(event) => setCapabilitySettings((prev) => ({ ...prev, supports_usage_reporting: event.target.checked }))} />
                    {t("providers.card.usageReportingEnabled")}
                  </label>
                </div>
                <p className="provider-meta">{t("providers.card.capabilityNote")}</p>
                <Button type="button" variant="ghost" size="sm" hug onClick={() => setCapabilitySettings({ supports_streaming: true, supports_usage_reporting: true, supports_remote_cancel: false })}>{t("providers.card.restoreDefaults")}</Button>
              </fieldset>
            </>
          )}
          <div className="provider-form-row">
            <label htmlFor={`edit-key-${item.id}`}>{t("providers.card.newKeyLabel")}</label>
            <input
              id={`edit-key-${item.id}`}
              type="password"
              autoComplete="off"
              value={newApiKey}
              onChange={(event) => setNewApiKey(event.target.value)}
              placeholder={t("providers.card.newKeyPlaceholder")}
            />
          </div>
          {!isDecision && (
            <div className="provider-form-grid">
              <div className="provider-form-row">
                <label htmlFor={`edit-mode-${item.id}`}>{t("providers.limit.modeLabel")}</label>
                <select
                  id={`edit-mode-${item.id}`}
                  value={limitMode}
                  onChange={(event) => setLimitMode(event.target.value as LimitMode)}
                >
                  <option value="unlimited">{t("providers.limit.modeUnlimited")}</option>
                  <option value="soft">{t("providers.limit.modeSoft")}</option>
                  <option value="hard">{t("providers.limit.modeHard")}</option>
                </select>
              </div>
              <div className="provider-form-row">
                <label htmlFor={`edit-metric-${item.id}`}>
                  {t("providers.limit.metricLabel")}
                </label>
                <select
                  id={`edit-metric-${item.id}`}
                  value={limitMetric}
                  onChange={(event) => setLimitMetric(event.target.value as UsageMetric)}
                >
                  <option value="requests">{t("providers.limit.metricRequests")}</option>
                  <option value="tokens">{t("providers.limit.metricTokens")}</option>
                  <option value="audio_seconds">{t("providers.limit.metricAudioSeconds")}</option>
                  <option value="cost">{t("providers.limit.metricCost")}</option>
                </select>
              </div>
              <div className="provider-form-row">
                <label htmlFor={`edit-window-${item.id}`}>
                  {t("providers.limit.windowLabel")}
                </label>
                <select
                  id={`edit-window-${item.id}`}
                  value={limitWindow}
                  onChange={(event) => setLimitWindow(event.target.value as UsageWindow)}
                >
                  <option value="day">{t("providers.limit.windowDay")}</option>
                  <option value="month">{t("providers.limit.windowMonth")}</option>
                </select>
              </div>
              {limitMode !== "unlimited" && (
                <div className="provider-form-row">
                  <label htmlFor={`edit-threshold-${item.id}`}>
                    {t("providers.limit.thresholdLabel")}
                  </label>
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
              <label htmlFor={`edit-timeout-${item.id}`}>
                {t("providers.create.timeoutLabel")}
              </label>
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
              <label htmlFor={`edit-queue-concurrency-${item.id}`}>
                {t("providers.create.queueConcurrencyLabel")}
              </label>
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
              <label htmlFor={`edit-queue-buffer-${item.id}`}>
                {t("providers.create.queueBufferLabel")}
              </label>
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
                <label htmlFor={`edit-fallback-order-${item.id}`}>
                  {t("providers.create.fallbackOrderLabel")}
                </label>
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
          <p className="provider-meta">{t("providers.card.queueEditNote")}</p>
          <div className="provider-checkboxes">
            <label>
              <input
                type="checkbox"
                checked={enabled}
                onChange={(event) => setEnabled(event.target.checked)}
              />
              {t("providers.card.enabled")}
            </label>
            {!isDecision && (
              <>
                <label>
                  <input
                    type="checkbox"
                    checked={isDefault}
                    onChange={(event) => setIsDefault(event.target.checked)}
                  />
                  {t("providers.card.defaultProvider")}
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={allowFallback}
                    onChange={(event) => setAllowFallback(event.target.checked)}
                  />
                  {t("providers.card.allowFallback")}
                </label>
              </>
            )}
          </div>
          <Button type="submit" variant="primary" size="sm" disabled={busy}>
            {t("providers.card.saveChanges")}
          </Button>
        </form>
      )}

      {slot && (
        <div className="slot-panel">
          <p className="provider-meta">
            {t("providers.card.slotStatus")} <strong>{slot.lifecycle_state}</strong>{" "}
            {t("providers.card.slotEpoch", { epoch: slot.owner_epoch })}
            {slot.request_id
              ? ` · ${t("providers.card.slotRequest", { id: slot.request_id })}`
              : ""}
            {slot.unknown_reason
              ? ` · ${t("providers.card.slotReason", { reason: slot.unknown_reason })}`
              : ""}
          </p>
          {slot.lifecycle_state === "unknown" && slot.request_id && (
            <div className="slot-release-form">
              <label htmlFor={`release-${item.id}`}>
                {t("providers.card.releaseReasonLabel")}
              </label>
              <input
                id={`release-${item.id}`}
                value={releaseReason}
                onChange={(event) => setReleaseReason(event.target.value)}
                placeholder={t("providers.card.releaseReasonPlaceholder")}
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
                {t("providers.card.releaseButton")}
              </Button>
            </div>
          )}
        </div>
      )}
    </li>
  );
}
