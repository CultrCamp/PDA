import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { readDiagnostics } from "./chat";
import { linkClickHandler, navigateTo } from "./navigation";
import {
  OPERATIONS_AUDIT_DOMAINS,
  auditIntegrityGrantedPrivileges,
  auditIntegrityTone,
  auditOutcomeTone,
  classifyOperationsFailure,
  formatChangedFields,
  formatEstimatedCost,
  formatHeartbeatAge,
  operationsAuditDomainLabel,
  operationsProviderId,
  operationsQuotaStateLabel,
  quotaStateTone,
  readOperationsAudit,
  readOperationsAuditIntegrity,
  readOperationsProviders,
  readOperationsUsage,
  slotStateLabel,
  workerStateLabel,
} from "./operations";
import type {
  OperationsAuditIntegrityResponse,
  OperationsAuditItem,
  OperationsAuditResponse,
  OperationsDiagnostics,
  OperationsFailure,
  OperationsProviderItem,
  OperationsQuotaItem,
  OperationsUsageResponse,
} from "./operations";
import { useDisplayTimezone } from "./ServerTimezoneContext";
import { formatDateTimeInZone } from "./serverTimezoneFormat";
import { Badge, Button } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

type Translate = (key: MessageKey, params?: Record<string, string | number>) => string;

export type OperationsTab = "overview" | "logs";

export function OperationsTabs({ active }: { readonly active: OperationsTab }) {
  const { t } = useI18n();
  return (
    <nav className="operations-tabs" aria-label={t("operations.tabs.aria")}>
      <a
        href="/settings/operations"
        className="operations-tab"
        aria-current={active === "overview" ? "page" : undefined}
        onClick={linkClickHandler("/settings/operations", navigateTo)}
      >
        {t("operations.tabs.overview")}
      </a>
      <a
        href="/settings/operations/logs"
        className="operations-tab"
        aria-current={active === "logs" ? "page" : undefined}
        onClick={linkClickHandler("/settings/operations/logs", navigateTo)}
      >
        {t("operations.tabs.logs")}
      </a>
    </nav>
  );
}

export function OperationsFailureNotice({ failure }: { readonly failure: OperationsFailure }) {
  if (failure.kind === "unavailable") {
    return (
      <p role="alert" className="notice operations-unavailable" data-state="unavailable">
        {failure.message}
      </p>
    );
  }
  if (failure.kind === "denied") {
    return (
      <p role="alert" className="notice operations-denied" data-state="denied">
        {failure.message}
      </p>
    );
  }
  return (
    <p role="alert" className="notice" data-state="error">
      {failure.message}
    </p>
  );
}

const UNKNOWN_SLOT_REASON_KEYS: Record<string, MessageKey> = {
  timeout: "operations.unknownSlotReason.timeout",
  stream_aborted: "operations.unknownSlotReason.streamAborted",
  partial_failure: "operations.unknownSlotReason.partialFailure",
  incomplete_stream: "operations.unknownSlotReason.incompleteStream",
  consumer_cancelled: "operations.unknownSlotReason.consumerCancelled",
  provider_error: "operations.unknownSlotReason.providerError",
  mismatched_event: "operations.unknownSlotReason.mismatchedEvent",
  unconfirmed_after_restart: "operations.unknownSlotReason.unconfirmedAfterRestart",
  owner_process_dead: "operations.unknownSlotReason.ownerProcessDead",
  unknown: "operations.common.unknown",
};

function unknownSlotReasonLabel(
  reason: string | null | undefined,
  translate: Translate,
): string {
  const key = typeof reason === "string" ? reason.trim().toLowerCase() : "";
  const messageKey = UNKNOWN_SLOT_REASON_KEYS[key];
  return messageKey ? translate(messageKey) : translate("operations.common.unknown");
}

function databaseStateLabel(
  state: string | null | undefined,
  translate: Translate,
): string {
  switch ((state ?? "").trim().toLowerCase()) {
    case "ok":
      return translate("operations.database.ok");
    case "unavailable":
      return translate("operations.database.unavailable");
    default:
      return translate("operations.common.unknown");
  }
}

function redisStateLabel(state: string, translate: Translate): string {
  switch ((state ?? "").trim().toLowerCase()) {
    case "ok":
      return translate("operations.redis.ok");
    case "unavailable":
      return translate("operations.redis.unavailable");
    case "unconfigured":
      return translate("operations.redis.unconfigured");
    default:
      return translate("operations.common.unknown");
  }
}

function AuditMetadata({ audit }: { readonly audit: OperationsAuditItem }) {
  const { t } = useI18n();
  const metadata = audit.metadata ?? null;
  if (!metadata) return null;
  const changedFields = formatChangedFields(metadata.changed_fields);
  const previous = metadata.previous_version;
  const previousText =
    typeof previous === "string" || typeof previous === "number" ? String(previous) : "";
  if (!changedFields && !previousText) return null;
  return (
    <dl className="operations-definition operations-audit-meta">
      {changedFields && (
        <div>
          <dt>{t("operations.audit.changedFields")}</dt>
          <dd>{changedFields}</dd>
        </div>
      )}
      {previousText && (
        <div>
          <dt>{t("operations.audit.previousVersion")}</dt>
          <dd>{previousText}</dd>
        </div>
      )}
    </dl>
  );
}

export function OperationsSettings() {
  const { t } = useI18n();
  const timeZone = useDisplayTimezone();
  const [reloadKey, setReloadKey] = useState(0);
  const [diagnostics, setDiagnostics] = useState<OperationsDiagnostics | null | undefined>(
    undefined,
  );
  const [diagnosticsFailure, setDiagnosticsFailure] = useState<OperationsFailure | null>(null);
  const [providers, setProviders] = useState<OperationsProviderItem[] | null>(null);
  const [providersFailure, setProvidersFailure] = useState<OperationsFailure | null>(null);
  const [providersLoading, setProvidersLoading] = useState(true);
  const [usage, setUsage] = useState<OperationsUsageResponse | null>(null);
  const [usageFailure, setUsageFailure] = useState<OperationsFailure | null>(null);
  const [usageLoading, setUsageLoading] = useState(true);
  const [integrity, setIntegrity] = useState<OperationsAuditIntegrityResponse | null>(null);
  const [integrityFailure, setIntegrityFailure] = useState<OperationsFailure | null>(null);
  const [integrityLoading, setIntegrityLoading] = useState(true);
  const [audits, setAudits] = useState<OperationsAuditResponse | null>(null);
  const [auditFailure, setAuditFailure] = useState<OperationsFailure | null>(null);
  const [auditLoading, setAuditLoading] = useState(true);
  const [domain, setDomain] = useState("");
  const [traceInput, setTraceInput] = useState("");
  const [traceFilter, setTraceFilter] = useState("");

  const refresh = useCallback(() => {
    setReloadKey((key) => key + 1);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setDiagnosticsFailure(null);
    setProvidersFailure(null);
    setUsageFailure(null);
    setIntegrityFailure(null);
    setProvidersLoading(true);
    setUsageLoading(true);
    setIntegrityLoading(true);

    void readDiagnostics(signal).then(
      (value) => {
        if (signal.aborted) return;
        setDiagnostics(value);
      },
      (failure: unknown) => {
        if (signal.aborted) return;
        setDiagnostics(null);
        setDiagnosticsFailure(
          classifyOperationsFailure(failure, t("operations.error.loadStatus")),
        );
      },
    );
    void readOperationsProviders(signal).then(
      (value) => {
        if (signal.aborted) return;
        setProviders(value.items ?? []);
        setProvidersLoading(false);
      },
      (failure: unknown) => {
        if (signal.aborted) return;
        setProviders(null);
        setProvidersFailure(
          classifyOperationsFailure(failure, t("operations.error.loadQueue")),
        );
        setProvidersLoading(false);
      },
    );
    void readOperationsUsage(signal).then(
      (value) => {
        if (signal.aborted) return;
        setUsage(value);
        setUsageLoading(false);
      },
      (failure: unknown) => {
        if (signal.aborted) return;
        setUsage(null);
        setUsageFailure(
          classifyOperationsFailure(failure, t("operations.error.loadUsage")),
        );
        setUsageLoading(false);
      },
    );
    void readOperationsAuditIntegrity(signal).then(
      (value) => {
        if (signal.aborted) return;
        setIntegrity(value);
        setIntegrityLoading(false);
      },
      (failure: unknown) => {
        if (signal.aborted) return;
        setIntegrity(null);
        setIntegrityFailure(
          classifyOperationsFailure(failure, t("operations.error.loadIntegrity")),
        );
        setIntegrityLoading(false);
      },
    );

    return () => controller.abort();
  }, [reloadKey]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setAuditLoading(true);
    setAuditFailure(null);
    void readOperationsAudit(
      { domain: domain || undefined, trace_id: traceFilter || undefined },
      signal,
    ).then(
      (value) => {
        if (signal.aborted) return;
        setAudits(value);
        setAuditLoading(false);
      },
      (failure: unknown) => {
        if (signal.aborted) return;
        setAudits(null);
        setAuditFailure(
          classifyOperationsFailure(failure, t("operations.error.loadAudit")),
        );
        setAuditLoading(false);
      },
    );
    return () => controller.abort();
  }, [domain, traceFilter, reloadKey]);

  const quotaByProvider = useMemo(() => {
    const map = new Map<string, OperationsQuotaItem>();
    for (const quota of usage?.quotas ?? []) {
      if (quota.provider_key) map.set(quota.provider_key, quota);
      if (quota.provider_id) map.set(quota.provider_id, quota);
    }
    return map;
  }, [usage]);

  function submitTraceFilter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTraceFilter(traceInput.trim());
  }

  const slots = diagnostics?.slots ?? [];
  const activeSlots = slots.filter((slot) => slot.lifecycle_state === "active").length;
  const unknownSlots = slots.filter((slot) => slot.lifecycle_state === "unknown").length;
  const unknownReasons = Object.entries(diagnostics?.unknown_slot_reasons ?? {}).filter(
    ([, count]) => typeof count === "number" && count > 0,
  );

  return (
    <div className="operations-page">
      <OperationsTabs active="overview" />
      <div className="settings-grid operations-settings">
        <section className="ui-card settings-card operations-status-card">
          <div className="settings-card-head">
            <h2>{t("operations.status.title")}</h2>
            <Button size="sm" variant="ghost" onClick={refresh}>
              {t("operations.common.refresh")}
            </Button>
          </div>
          {diagnosticsFailure && <OperationsFailureNotice failure={diagnosticsFailure} />}
          {diagnostics === undefined && !diagnosticsFailure && (
            <p role="status" data-state="loading">
              {t("operations.status.loading")}
            </p>
          )}
          {diagnostics === null && !diagnosticsFailure && (
            <p role="status" data-state="unavailable">
              {t("operations.status.unavailable")}
            </p>
          )}
          {diagnostics && (
            <dl className="operations-definition">
              <div>
                <dt>{t("operations.status.workerState")}</dt>
                <dd>{workerStateLabel(diagnostics.worker.readiness_state)}</dd>
              </div>
              <div>
                <dt>{t("operations.status.heartbeat")}</dt>
                <dd>{formatHeartbeatAge(diagnostics.worker.heartbeat_age_seconds)}</dd>
              </div>
              <div>
                <dt>{t("operations.status.database")}</dt>
                <dd>{databaseStateLabel(diagnostics.database, t)}</dd>
              </div>
              <div>
                <dt>Redis</dt>
                <dd>{redisStateLabel(diagnostics.redis_wakeup, t)}</dd>
              </div>
              <div>
                <dt>{t("operations.status.activeSlots")}</dt>
                <dd>{activeSlots}</dd>
              </div>
              <div>
                <dt>{t("operations.status.unknownSlots")}</dt>
                <dd>{unknownSlots}</dd>
              </div>
            </dl>
          )}
          {diagnostics && unknownReasons.length > 0 && (
            <div className="operations-badges" aria-label={t("operations.status.unknownReasonsAria")}>
              {unknownReasons.map(([reason, count]) => (
                <Badge key={reason} tone="warning">
                  {unknownSlotReasonLabel(reason, t)} · {count}
                </Badge>
              ))}
            </div>
          )}
        </section>

        <section className="ui-card settings-card operations-providers-card">
          <div className="settings-card-head">
            <h2>{t("operations.queue.title")}</h2>
          </div>
          {providersFailure && <OperationsFailureNotice failure={providersFailure} />}
          {providersLoading && providers === null && !providersFailure && (
            <p role="status" data-state="loading">
              {t("operations.queue.loading")}
            </p>
          )}
          {!providersLoading && providers !== null && providers.length === 0 && (
            <p role="status" data-state="empty">
              {t("operations.queue.empty")}
            </p>
          )}
          {providers !== null && providers.length > 0 && (
            <ul className="operations-provider-list">
              {providers.map((provider) => {
                const providerId = operationsProviderId(provider, provider.provider_key);
                const quota =
                  provider.quota ??
                  quotaByProvider.get(providerId) ??
                  quotaByProvider.get(provider.provider_key) ??
                  null;
                const slotText = slotStateLabel(provider.slot?.lifecycle_state);
                return (
                  <li key={providerId} className="operations-provider">
                    <div className="operations-provider-head">
                      <strong>{provider.provider_key}</strong>
                      <Badge tone={provider.enabled ? "success" : "neutral"}>
                        {provider.enabled
                          ? t("operations.queue.enabled")
                          : t("operations.queue.disabled")}
                      </Badge>
                      <Badge tone={quotaStateTone(quota?.state)}>
                        {operationsQuotaStateLabel(quota?.state)}
                      </Badge>
                    </div>
                    <dl className="operations-definition operations-provider-metrics">
                      <div>
                        <dt>{t("operations.queue.depth")}</dt>
                        <dd>{provider.queue?.depth ?? 0}</dd>
                      </div>
                      <div>
                        <dt>{t("operations.queue.inflight")}</dt>
                        <dd>{provider.queue?.inflight ?? 0}</dd>
                      </div>
                      <div>
                        <dt>{t("operations.queue.rejected")}</dt>
                        <dd>{provider.queue?.rejected ?? 0}</dd>
                      </div>
                      <div>
                        <dt>{t("operations.queue.slot")}</dt>
                        <dd>
                          {slotText}
                          {provider.slot?.unknown_reason
                            ? ` · ${unknownSlotReasonLabel(provider.slot.unknown_reason, t)}`
                            : ""}
                        </dd>
                      </div>
                    </dl>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <section className="ui-card settings-card operations-usage-card">
          <div className="settings-card-head">
            <h2>{t("operations.usage.title")}</h2>
          </div>
          {usageFailure && <OperationsFailureNotice failure={usageFailure} />}
          {usageLoading && usage === null && !usageFailure && (
            <p role="status" data-state="loading">
              {t("operations.usage.loading")}
            </p>
          )}
          {!usageLoading && usage === null && !usageFailure && (
            <p role="status" data-state="empty">
              {t("operations.usage.empty")}
            </p>
          )}
          {usage?.summary && (
            <dl className="operations-definition">
              <div>
                <dt>{t("operations.usage.totalRequests")}</dt>
                <dd>{usage.summary.total_requests}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.succeeded")}</dt>
                <dd>{usage.summary.succeeded_count}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.failed")}</dt>
                <dd>{usage.summary.failed_count}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.rateLimited")}</dt>
                <dd>{usage.summary.rate_limited_count}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.timeout")}</dt>
                <dd>{usage.summary.timeout_count}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.quotaBlocked")}</dt>
                <dd>{usage.summary.quota_blocked_count}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.measuredTokens")}</dt>
                <dd>{usage.summary.measured_tokens}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.estimatedTokens")}</dt>
                <dd>{usage.summary.estimated_tokens}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.measuredAudioSeconds")}</dt>
                <dd>{usage.summary.measured_audio_seconds ?? 0}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.estimatedAudioSeconds")}</dt>
                <dd>{usage.summary.estimated_audio_seconds ?? 0}</dd>
              </div>
              <div>
                <dt>{t("operations.usage.estimatedCost")}</dt>
                <dd>{formatEstimatedCost(usage.summary.estimated_cost, usage.summary.currency)}</dd>
              </div>
            </dl>
          )}
          {usage && (usage.quotas ?? []).length > 0 && (
            <ul className="operations-quota-list">
              {usage.quotas.map((quota) => {
                const metric = quota.policy?.metric;
                const window = quota.policy?.window;
                const version = quota.policy?.version;
                return (
                  <li
                    key={quota.provider_id || quota.provider_key}
                    className="operations-quota"
                  >
                    <div className="operations-quota-head">
                      <strong>{quota.provider_key}</strong>
                      <Badge tone={quotaStateTone(quota.state)}>
                        {operationsQuotaStateLabel(quota.state)}
                      </Badge>
                    </div>
                    <div className="operations-meta">
                      {metric && window ? (
                        <span>
                          {t("operations.usage.metricUnit", { metric, window })}
                        </span>
                      ) : null}
                      {typeof version === "number" ? (
                        <span>
                          {t("operations.usage.pricingVersion", { version })}
                        </span>
                      ) : null}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <section className="ui-card settings-card operations-integrity-card">
          <div className="settings-card-head">
            <h2>{t("operations.integrity.title")}</h2>
            {integrity && !integrity.unavailable && (
              <Badge tone={auditIntegrityTone(integrity.append_only)}>
                {integrity.append_only === true
                  ? t("operations.integrity.appendOnlyOk")
                  : integrity.append_only === false
                    ? t("operations.integrity.appendOnlyBroken")
                    : t("operations.integrity.appendOnlyUnknown")}
              </Badge>
            )}
          </div>
          {integrityFailure && <OperationsFailureNotice failure={integrityFailure} />}
          {integrityLoading && integrity === null && !integrityFailure && (
            <p role="status" data-state="loading">
              {t("operations.integrity.loading")}
            </p>
          )}
          {integrity?.unavailable && (
            <p role="status" className="operations-unavailable" data-state="unavailable">
              {t("operations.integrity.unavailable")}
            </p>
          )}
          {integrity && !integrity.unavailable && integrity.tables.length === 0 && (
            <p role="status" data-state="empty">
              {t("operations.integrity.empty")}
            </p>
          )}
          {integrity && !integrity.unavailable && integrity.tables.length > 0 && (
            <ul className="operations-audit-list">
              {integrity.tables.map((table) => {
                const privileges = auditIntegrityGrantedPrivileges(table);
                return (
                  <li key={table.table} className="operations-audit-item">
                    <div className="operations-audit-head">
                      <Badge tone="info">{operationsAuditDomainLabel(table.domain)}</Badge>
                      <code>{table.table}</code>
                      <Badge tone={auditIntegrityTone(table.append_only)}>
                        {table.append_only
                          ? "append-only"
                          : t("operations.integrity.writesAllowed")}
                      </Badge>
                      <span className="operations-meta">
                        {t("operations.integrity.rows", { rows: table.rows })}
                      </span>
                    </div>
                    {!table.append_only && privileges.length > 0 && (
                      <p className="operations-meta">
                        {t("operations.integrity.grantedPrivileges", {
                          privileges: privileges.join(" · "),
                        })}
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <section className="ui-card settings-card settings-grid-span operations-audit-card">
          <div className="settings-card-head">
            <h2>{t("operations.audit.title")}</h2>
            <form className="operations-audit-filter" onSubmit={submitTraceFilter}>
              <label className="operations-filter-field">
                <span>{t("operations.audit.domain")}</span>
                <select value={domain} onChange={(event) => setDomain(event.target.value)}>
                  {OPERATIONS_AUDIT_DOMAINS.map((item) => (
                    <option key={item.value || "all"} value={item.value}>
                      {item.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="operations-filter-field">
                <span>{t("operations.common.traceId")}</span>
                <input
                  type="search"
                  value={traceInput}
                  onChange={(event) => setTraceInput(event.target.value)}
                />
              </label>
              <Button type="submit" size="sm" variant="secondary">
                {t("operations.common.search")}
              </Button>
            </form>
          </div>
          {auditFailure && <OperationsFailureNotice failure={auditFailure} />}
          {auditLoading && audits === null && !auditFailure && (
            <p role="status" data-state="loading">
              {t("operations.audit.loading")}
            </p>
          )}
          {audits?.operational_log_unavailable && (
            <p role="status" className="operations-unavailable" data-state="unavailable">
              {t("operations.logs.unavailable")}
            </p>
          )}
          {audits !== null && audits.audits.length === 0 && (
            <p role="status" data-state="empty">
              {t("operations.audit.empty")}
            </p>
          )}
          {audits !== null && audits.audits.length > 0 && (
            <ol className="operations-audit-list">
              {audits.audits.map((audit, index) => (
                <li
                  key={
                    audit.event_id ??
                    audit.id ??
                    `${audit.domain}:${audit.action}:${audit.occurred_at ?? ""}:${index}`
                  }
                  className="operations-audit-item"
                >
                  <div className="operations-audit-head">
                    <time dateTime={audit.occurred_at ?? undefined}>
                      {formatDateTimeInZone(audit.occurred_at, timeZone)}
                    </time>
                    <Badge tone="info">{operationsAuditDomainLabel(audit.domain)}</Badge>
                    <span className="operations-audit-action">{audit.action}</span>
                    <Badge tone={auditOutcomeTone(audit.outcome)}>{audit.outcome}</Badge>
                  </div>
                  {audit.trace_id && (
                    <p className="operations-meta">
                      {t("operations.common.traceId")} <code>{audit.trace_id}</code>
                    </p>
                  )}
                  <AuditMetadata audit={audit} />
                </li>
              ))}
            </ol>
          )}
        </section>
      </div>
    </div>
  );
}
