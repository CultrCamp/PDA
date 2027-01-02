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

export type OperationsTab = "overview" | "logs";

export function OperationsTabs({ active }: { readonly active: OperationsTab }) {
  return (
    <nav className="operations-tabs" aria-label="운영 보기">
      <a
        href="/settings/operations"
        className="operations-tab"
        aria-current={active === "overview" ? "page" : undefined}
        onClick={linkClickHandler("/settings/operations", navigateTo)}
      >
        개요
      </a>
      <a
        href="/settings/operations/logs"
        className="operations-tab"
        aria-current={active === "logs" ? "page" : undefined}
        onClick={linkClickHandler("/settings/operations/logs", navigateTo)}
      >
        로그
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

const UNKNOWN_LABEL = "알 수 없음";

const UNKNOWN_SLOT_REASON_LABELS: Record<string, string> = {
  timeout: "시간 초과",
  stream_aborted: "스트림 중단",
  partial_failure: "부분 실패",
  incomplete_stream: "스트림 미완료",
  consumer_cancelled: "처리 취소",
  provider_error: "Provider 오류",
  mismatched_event: "이벤트 불일치",
  unconfirmed_after_restart: "재시작 후 미확인",
  owner_process_dead: "소유 프로세스 종료",
  unknown: UNKNOWN_LABEL,
};

function unknownSlotReasonLabel(reason: string | null | undefined): string {
  const key = typeof reason === "string" ? reason.trim().toLowerCase() : "";
  return UNKNOWN_SLOT_REASON_LABELS[key] ?? UNKNOWN_LABEL;
}

function databaseStateLabel(state: string | null | undefined): string {
  switch ((state ?? "").trim().toLowerCase()) {
    case "ok":
      return "정상";
    case "unavailable":
      return "사용 불가";
    default:
      return UNKNOWN_LABEL;
  }
}

function redisStateLabel(state: string): string {
  switch ((state ?? "").trim().toLowerCase()) {
    case "ok":
      return "정상";
    case "unavailable":
      return "사용 불가";
    case "unconfigured":
      return "미설정";
    default:
      return UNKNOWN_LABEL;
  }
}

function AuditMetadata({ audit }: { readonly audit: OperationsAuditItem }) {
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
          <dt>변경 항목</dt>
          <dd>{changedFields}</dd>
        </div>
      )}
      {previousText && (
        <div>
          <dt>이전 버전</dt>
          <dd>{previousText}</dd>
        </div>
      )}
    </dl>
  );
}

export function OperationsSettings() {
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
        setDiagnosticsFailure(classifyOperationsFailure(failure, "상태를 불러올 수 없습니다."));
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
        setProvidersFailure(classifyOperationsFailure(failure, "큐 상태를 불러올 수 없습니다."));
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
        setUsageFailure(classifyOperationsFailure(failure, "사용량을 불러올 수 없습니다."));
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
          classifyOperationsFailure(failure, "감사 무결성을 불러올 수 없습니다."),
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
        setAuditFailure(classifyOperationsFailure(failure, "감사 로그를 불러올 수 없습니다."));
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
            <h2>상태</h2>
            <Button size="sm" variant="ghost" onClick={refresh}>
              새로고침
            </Button>
          </div>
          {diagnosticsFailure && <OperationsFailureNotice failure={diagnosticsFailure} />}
          {diagnostics === undefined && !diagnosticsFailure && (
            <p role="status" data-state="loading">
              상태 불러오는 중
            </p>
          )}
          {diagnostics === null && !diagnosticsFailure && (
            <p role="status" data-state="unavailable">
              상태 정보를 사용할 수 없습니다.
            </p>
          )}
          {diagnostics && (
            <dl className="operations-definition">
              <div>
                <dt>작업 상태</dt>
                <dd>{workerStateLabel(diagnostics.worker.readiness_state)}</dd>
              </div>
              <div>
                <dt>하트비트</dt>
                <dd>{formatHeartbeatAge(diagnostics.worker.heartbeat_age_seconds)}</dd>
              </div>
              <div>
                <dt>데이터베이스</dt>
                <dd>{databaseStateLabel(diagnostics.database)}</dd>
              </div>
              <div>
                <dt>Redis</dt>
                <dd>{redisStateLabel(diagnostics.redis_wakeup)}</dd>
              </div>
              <div>
                <dt>활성 슬롯</dt>
                <dd>{activeSlots}</dd>
              </div>
              <div>
                <dt>불명 슬롯</dt>
                <dd>{unknownSlots}</dd>
              </div>
            </dl>
          )}
          {diagnostics && unknownReasons.length > 0 && (
            <div className="operations-badges" aria-label="불명 슬롯 사유">
              {unknownReasons.map(([reason, count]) => (
                <Badge key={reason} tone="warning">
                  {unknownSlotReasonLabel(reason)} · {count}
                </Badge>
              ))}
            </div>
          )}
        </section>

        <section className="ui-card settings-card operations-providers-card">
          <div className="settings-card-head">
            <h2>큐 · Provider</h2>
          </div>
          {providersFailure && <OperationsFailureNotice failure={providersFailure} />}
          {providersLoading && providers === null && !providersFailure && (
            <p role="status" data-state="loading">
              큐 상태 불러오는 중
            </p>
          )}
          {!providersLoading && providers !== null && providers.length === 0 && (
            <p role="status" data-state="empty">
              Provider가 없습니다.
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
                        {provider.enabled ? "활성" : "비활성"}
                      </Badge>
                      <Badge tone={quotaStateTone(quota?.state)}>
                        {operationsQuotaStateLabel(quota?.state)}
                      </Badge>
                    </div>
                    <dl className="operations-definition operations-provider-metrics">
                      <div>
                        <dt>대기</dt>
                        <dd>{provider.queue?.depth ?? 0}</dd>
                      </div>
                      <div>
                        <dt>사용 중</dt>
                        <dd>{provider.queue?.inflight ?? 0}</dd>
                      </div>
                      <div>
                        <dt>거부</dt>
                        <dd>{provider.queue?.rejected ?? 0}</dd>
                      </div>
                      <div>
                        <dt>슬롯</dt>
                        <dd>
                          {slotText}
                          {provider.slot?.unknown_reason
                            ? ` · ${unknownSlotReasonLabel(provider.slot.unknown_reason)}`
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
            <h2>사용량 · 비용</h2>
          </div>
          {usageFailure && <OperationsFailureNotice failure={usageFailure} />}
          {usageLoading && usage === null && !usageFailure && (
            <p role="status" data-state="loading">
              사용량 불러오는 중
            </p>
          )}
          {!usageLoading && usage === null && !usageFailure && (
            <p role="status" data-state="empty">
              사용량 기록이 없습니다.
            </p>
          )}
          {usage?.summary && (
            <dl className="operations-definition">
              <div>
                <dt>총 요청</dt>
                <dd>{usage.summary.total_requests}</dd>
              </div>
              <div>
                <dt>성공</dt>
                <dd>{usage.summary.succeeded_count}</dd>
              </div>
              <div>
                <dt>오류</dt>
                <dd>{usage.summary.failed_count}</dd>
              </div>
              <div>
                <dt>속도 제한</dt>
                <dd>{usage.summary.rate_limited_count}</dd>
              </div>
              <div>
                <dt>타임아웃</dt>
                <dd>{usage.summary.timeout_count}</dd>
              </div>
              <div>
                <dt>한도 차단</dt>
                <dd>{usage.summary.quota_blocked_count}</dd>
              </div>
              <div>
                <dt>실측 토큰</dt>
                <dd>{usage.summary.measured_tokens}</dd>
              </div>
              <div>
                <dt>추정 토큰</dt>
                <dd>{usage.summary.estimated_tokens}</dd>
              </div>
              <div>
                <dt>실측 오디오(초)</dt>
                <dd>{usage.summary.measured_audio_seconds ?? 0}</dd>
              </div>
              <div>
                <dt>추정 오디오(초)</dt>
                <dd>{usage.summary.estimated_audio_seconds ?? 0}</dd>
              </div>
              <div>
                <dt>추정 비용</dt>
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
                          과금 단위 {metric}/{window}
                        </span>
                      ) : null}
                      {typeof version === "number" ? (
                        <span>가격표 버전 {version}</span>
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
            <h2>감사 무결성</h2>
            {integrity && !integrity.unavailable && (
              <Badge tone={auditIntegrityTone(integrity.append_only)}>
                {integrity.append_only === true
                  ? "append-only 유지"
                  : integrity.append_only === false
                    ? "권한 회귀"
                    : "점검 불가"}
              </Badge>
            )}
          </div>
          {integrityFailure && <OperationsFailureNotice failure={integrityFailure} />}
          {integrityLoading && integrity === null && !integrityFailure && (
            <p role="status" data-state="loading">
              감사 무결성 불러오는 중
            </p>
          )}
          {integrity?.unavailable && (
            <p role="status" className="operations-unavailable" data-state="unavailable">
              감사 무결성 정보를 사용할 수 없습니다.
            </p>
          )}
          {integrity && !integrity.unavailable && integrity.tables.length === 0 && (
            <p role="status" data-state="empty">
              감사 테이블 정보가 없습니다.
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
                        {table.append_only ? "append-only" : "쓰기 허용"}
                      </Badge>
                      <span className="operations-meta">행 {table.rows}</span>
                    </div>
                    {!table.append_only && privileges.length > 0 && (
                      <p className="operations-meta">
                        허용 권한: {privileges.join(" · ")}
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
            <h2>감사 로그</h2>
            <form className="operations-audit-filter" onSubmit={submitTraceFilter}>
              <label className="operations-filter-field">
                <span>구분</span>
                <select value={domain} onChange={(event) => setDomain(event.target.value)}>
                  {OPERATIONS_AUDIT_DOMAINS.map((item) => (
                    <option key={item.value || "all"} value={item.value}>
                      {item.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="operations-filter-field">
                <span>추적 ID</span>
                <input
                  type="search"
                  value={traceInput}
                  onChange={(event) => setTraceInput(event.target.value)}
                />
              </label>
              <Button type="submit" size="sm" variant="secondary">
                조회
              </Button>
            </form>
          </div>
          {auditFailure && <OperationsFailureNotice failure={auditFailure} />}
          {auditLoading && audits === null && !auditFailure && (
            <p role="status" data-state="loading">
              감사 로그 불러오는 중
            </p>
          )}
          {audits?.operational_log_unavailable && (
            <p role="status" className="operations-unavailable" data-state="unavailable">
              운영 로그를 사용할 수 없습니다.
            </p>
          )}
          {audits !== null && audits.audits.length === 0 && (
            <p role="status" data-state="empty">
              감사 기록이 없습니다.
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
                      추적 ID <code>{audit.trace_id}</code>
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
