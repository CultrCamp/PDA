import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { DecisionOptionsFields } from "./DecisionOptionsFields";
import { ProviderCard } from "./ProviderCard";
import { useI18n } from "./i18n/store.ts";
import { useModalFocusTrap } from "./useModalFocusTrap";
import { integrationApiFetch } from "./integrationsApi";
import { resolveIntegrationLabel } from "./integrations";
import type { IntegrationItem } from "./integrations";
import { Badge, Button } from "./ui/primitives";
import {
  ALL_AI_CAPABILITIES,
  CAPABILITY_LABELS,
  DEFAULT_PROVIDER_QUEUE,
  ERROR_LABELS,
  TYPECAST_TTS_MODELS,
  defaultDecisionOptions,
  defaultDecisionPath,
  isDecisionAdapter,
  parseProviderQueueSettings,
  providerApiFetch,
} from "./providersApi";
import type {
  AICapability,
  AdapterType,
  DecisionAdapterType,
  DecisionProviderOptions,
  LimitMode,
  ProviderCapability,
  ProviderCapabilitySummary,
  ProviderItem,
  ProviderList,
  SlotStatus,
  UsageMetric,
  UsageSummary,
  UsageWindow,
} from "./providersApi";

type ProviderTypeSelection = "openai_compatible" | "typecast" | "decision";

export function ProviderSettings({
  onListChange,
}: {
  onListChange?: (list: ProviderList) => void;
}) {
  const { t } = useI18n();
  const [list, setList] = useState<ProviderList | null>(null);
  const onListChangeRef = useRef(onListChange);
  onListChangeRef.current = onListChange;
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [slots, setSlots] = useState<Record<string, SlotStatus>>({});
  const [bundles, setBundles] = useState<IntegrationItem[] | null>(null);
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
  const [capabilityModels, setCapabilityModels] = useState<Partial<Record<ProviderCapability, string>>>(
    {},
  );
  const [timeoutSeconds, setTimeoutSeconds] = useState("60");
  const [queueConcurrency, setQueueConcurrency] = useState(
    String(DEFAULT_PROVIDER_QUEUE.concurrency),
  );
  const [queueBufferSize, setQueueBufferSize] = useState(
    String(DEFAULT_PROVIDER_QUEUE.buffer_size),
  );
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
      onListChangeRef.current?.(providersData);
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : t("providers.settings.loadFallback"),
      );
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const showBundles = !onListChange;
  useEffect(() => {
    if (!showBundles) return;
    const controller = new AbortController();
    void integrationApiFetch<{ items: IntegrationItem[] }>("", { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) {
          setBundles(data.items.filter((item) => item.source === "bundled"));
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setBundles([]);
      });
    return () => controller.abort();
  }, [showBundles]);

  const closeCreate = useCallback(() => {
    setCreateOpen(false);
  }, []);

  useModalFocusTrap(createOpen, createDialogRef, createCloseButtonRef, closeCreate);

  const isTypecast = adapterType === "typecast";
  const isDecision = adapterType === "decision";
  const effectiveAdapterType: AdapterType = isDecision ? decisionProtocol : adapterType;
  const effectiveCapabilities: ProviderCapability[] = isTypecast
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
    const cleanedModels: Partial<Record<ProviderCapability, string>> = {};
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
      queue: parseProviderQueueSettings(
        queueConcurrency,
        queueBufferSize,
        DEFAULT_PROVIDER_QUEUE,
      ),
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
      setQueueConcurrency(String(DEFAULT_PROVIDER_QUEUE.concurrency));
      setQueueBufferSize(String(DEFAULT_PROVIDER_QUEUE.buffer_size));
      if (isDecision) {
        setDecisionOptions(defaultDecisionOptions(decisionProtocol));
      }
      setNotice(t("providers.settings.createNotice"));
      setCreateOpen(false);
      await refresh();
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : t("providers.settings.createFallback"),
      );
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
        status: ProviderCapabilitySummary["last_test_status"];
        models: string[];
        voices?: string[];
        latency_ms: number;
        error_code: string | null;
      }>(`/${provider.id}/test`, { method: "POST" });
      if (result.status === "ok") {
        if (isDecisionAdapter(provider.adapter_type)) {
          setNotice(
            t("providers.settings.decisionTestOk", {
              key: provider.provider_key,
              latency: result.latency_ms,
            }),
          );
        } else {
          const countLabel =
            provider.adapter_type === "typecast"
              ? t("providers.settings.voiceCount", { count: result.voices?.length ?? 0 })
              : t("providers.settings.modelCount", { count: result.models.length });
          setNotice(
            t("providers.settings.connectionTestOk", {
              key: provider.provider_key,
              count: countLabel,
              latency: result.latency_ms,
            }),
          );
        }
      } else {
        setError(
          t("providers.settings.testError", {
            key: provider.provider_key,
            detail:
              ERROR_LABELS[result.error_code ?? ""] ??
              result.error_code ??
              t("providers.error.testFailed"),
          }),
        );
      }
      await refresh();
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : t("providers.settings.testFallback"),
      );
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
          ? t("providers.settings.modelSaved", {
              key: provider.provider_key,
              capability: capability.toUpperCase(),
              model,
            })
          : t("providers.settings.modelCleared", {
              key: provider.provider_key,
              capability: capability.toUpperCase(),
            }),
      );
      await refresh();
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : t("providers.settings.modelSaveFallback"),
      );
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
      setNotice(t("providers.settings.updated", { key: provider.provider_key }));
      await refresh();
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : t("providers.settings.updateFallback"),
      );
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
      setError(
        failure instanceof Error ? failure.message : t("providers.settings.slotFallback"),
      );
    } finally {
      setBusyId(null);
    }
  }

  async function handleReleaseSlot(provider: ProviderItem, slot: SlotStatus, reason: string) {
    if (!slot.request_id) return;
    const cleanReason = reason.trim();
    if (cleanReason.length < 3) {
      setError(t("providers.settings.releaseReasonRequired"));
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
        t("providers.settings.releaseNotice", {
          key: provider.provider_key,
          epoch: updated.owner_epoch,
        }),
      );
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : t("providers.settings.releaseFallback"),
      );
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
      setNotice(t("providers.settings.deleteNotice", { key: provider.provider_key }));
      await refresh();
    } catch (failure) {
      setError(
        failure instanceof Error ? failure.message : t("providers.settings.deleteFallback"),
      );
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="provider-settings">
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
              <h2 id="provider-create-title">{t("providers.create.title")}</h2>
              <Button
                ref={createCloseButtonRef}
                type="button"
                size="sm"
                className="chip"
                onClick={closeCreate}
                aria-label={t("providers.create.closeAria")}
              >
                {t("providers.create.close")}
              </Button>
            </div>
            {error && <p className="notice" role="alert">{error}</p>}
            <form onSubmit={(event) => void handleCreate(event)} className="provider-form">
          <div className="provider-form-row">
            <label htmlFor="provider-type">{t("providers.create.typeLabel")}</label>
            <select
              id="provider-type"
              value={adapterType}
              onChange={(event) => changeAdapterType(event.target.value as ProviderTypeSelection)}
            >
              <option value="openai_compatible">{t("providers.create.typeOpenai")}</option>
              <option value="typecast">{t("providers.create.typeTypecast")}</option>
              <option value="decision">{t("providers.create.typeDecision")}</option>
            </select>
          </div>
          {isDecision && (
            <div className="provider-form-row">
              <label htmlFor="decision-protocol">{t("providers.create.protocolLabel")}</label>
              <select
                id="decision-protocol"
                value={decisionProtocol}
                onChange={(event) =>
                  changeDecisionProtocol(event.target.value as DecisionAdapterType)
                }
              >
                <option value="rest_decisions_v1">{t("providers.create.protocolRest")}</option>
                <option value="typesafe_systemone_v1">
                  {t("providers.create.protocolSystemone")}
                </option>
              </select>
            </div>
          )}
          <div className="provider-form-row">
            <label htmlFor="provider-key">{t("providers.create.keyLabel")}</label>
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
            <label htmlFor="provider-endpoint">{t("providers.create.endpointLabel")}</label>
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
              <p className="provider-meta">{t("providers.create.typecastEndpointNote")}</p>
            )}
            {isDecision && (
              <p className="provider-meta">{t("providers.create.decisionEndpointNote")}</p>
            )}
          </div>
          <div className="provider-form-row">
            <label htmlFor="provider-api-key">{t("providers.create.apiKeyLabel")}</label>
            <input
              id="provider-api-key"
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              placeholder={t("providers.create.apiKeyPlaceholder")}
              maxLength={1024}
            />
          </div>
          {isDecision && (
            <DecisionOptionsFields
              idPrefix="create"
              protocol={decisionProtocol}
              options={decisionOptions}
              onChange={setDecisionOptions}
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
                <legend>{t("providers.create.modelsLegend")}</legend>
                <div className="provider-form-grid">
                  {effectiveCapabilities.map((cap) => (
                    <div key={cap} className="provider-form-row">
                      <label htmlFor={`create-model-${cap}`}>
                        {t("providers.modelLabel", { capability: CAPABILITY_LABELS[cap] })}
                      </label>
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
                          placeholder={t("providers.create.modelPlaceholder")}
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
              <label htmlFor="provider-timeout">{t("providers.create.timeoutLabel")}</label>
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
              <label htmlFor="provider-queue-concurrency">
                {t("providers.create.queueConcurrencyLabel")}
              </label>
              <input
                id="provider-queue-concurrency"
                type="number"
                min="1"
                step="1"
                required
                value={queueConcurrency}
                onChange={(event) => setQueueConcurrency(event.target.value)}
              />
            </div>
            <div className="provider-form-row">
              <label htmlFor="provider-queue-buffer">{t("providers.create.queueBufferLabel")}</label>
              <input
                id="provider-queue-buffer"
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
                <label htmlFor="provider-fallback-order">
                  {t("providers.create.fallbackOrderLabel")}
                </label>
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
          <p className="provider-meta">{t("providers.create.queueNote")}</p>
          {!isDecision && (
            <div className="provider-form-grid">
              <div className="provider-form-row">
                <label htmlFor="provider-limit-mode">{t("providers.limit.modeLabel")}</label>
                <select
                  id="provider-limit-mode"
                  value={limitMode}
                  onChange={(event) => setLimitMode(event.target.value as LimitMode)}
                >
                  <option value="unlimited">{t("providers.limit.modeUnlimited")}</option>
                  <option value="soft">{t("providers.limit.modeSoft")}</option>
                  <option value="hard">{t("providers.limit.modeHard")}</option>
                </select>
              </div>
              <div className="provider-form-row">
                <label htmlFor="provider-limit-metric">{t("providers.limit.metricLabel")}</label>
                <select
                  id="provider-limit-metric"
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
                <label htmlFor="provider-limit-window">{t("providers.limit.windowLabel")}</label>
                <select
                  id="provider-limit-window"
                  value={limitWindow}
                  onChange={(event) => setLimitWindow(event.target.value as UsageWindow)}
                >
                  <option value="day">{t("providers.limit.windowDay")}</option>
                  <option value="month">{t("providers.limit.windowMonth")}</option>
                </select>
              </div>
              {limitMode !== "unlimited" && (
                <div className="provider-form-row">
                  <label htmlFor="provider-limit-threshold">
                    {t("providers.limit.thresholdLabel")}
                  </label>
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
                {t("providers.create.defaultLlm")}
              </label>
              <label>
                <input
                  type="checkbox"
                  checked={allowFallback}
                  onChange={(event) => setAllowFallback(event.target.checked)}
                />
                {t("providers.create.allowFallback")}
              </label>
            </div>
          )}
          <Button type="submit" variant="primary" size="sm" hug disabled={busyId !== null}>
            {busyId === "create"
              ? t("providers.create.saving")
              : t("providers.create.save")}
          </Button>
        </form>
          </section>
        </div>
      )}

      <section aria-label={t("providers.list.aria")} className="provider-section">
        <div className="provider-section-header">
          <h2>{t("providers.list.title")}</h2>
          <Button
            type="button"
            variant="primary"
            size="sm"
            className="provider-add-button"
            onClick={() => {
              setError("");
              setNotice("");
              setCreateOpen(true);
            }}
            aria-label={t("providers.create.title")}
            title={t("providers.create.title")}
          >
            +
          </Button>
        </div>
        {loading ? (
          <p role="status">{t("providers.list.loading")}</p>
        ) : !list || list.items.length === 0 ? (
          <p className="provider-meta">{t("providers.list.empty")}</p>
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

      {showBundles && (
        <section aria-label={t("providers.bundles.aria")} className="provider-section">
          <h2>{t("providers.bundles.title")}</h2>
          {bundles === null ? (
            <p role="status">{t("providers.bundles.loading")}</p>
          ) : bundles.length === 0 ? (
            <p className="provider-meta">{t("providers.bundles.empty")}</p>
          ) : (
            <ul className="bundle-mcp-list">
              {bundles.map((item) => (
                <li key={item.id}>
                  <Badge tone={item.enabled ? "success" : "neutral"}>
                    {t("providers.bundles.badge", {
                      label: resolveIntegrationLabel(item),
                      state: item.enabled
                        ? t("providers.bundles.active")
                        : t("providers.bundles.inactive"),
                    })}
                  </Badge>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <section aria-label={t("providers.usage.aria")} className="provider-section">
        <h2>{t("providers.usage.title")}</h2>
        {usage ? (
          <>
            <p className="provider-meta">
              {t("providers.usage.requests", {
                total: usage.total_requests,
                succeeded: usage.succeeded_count,
                failed: usage.failed_count,
                rateLimited: usage.rate_limited_count,
                timeout: usage.timeout_count,
                quotaBlocked: usage.quota_blocked_count,
              })}
            </p>
            <p className="provider-meta">
              {t("providers.usage.tokens", {
                measured: usage.measured_tokens,
                estimated: usage.estimated_tokens,
                cost: usage.estimated_cost,
                currency: usage.currency,
              })}
            </p>
          </>
        ) : (
          <p className="provider-meta">{t("providers.usage.empty")}</p>
        )}
      </section>
    </div>
  );
}
