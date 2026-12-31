import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ChatRequestError } from "./chat.ts";
import { groupByDate, unconfirmedDateGroupLabel } from "./dateGroups";
import { linkClickHandler, navigateTo } from "./navigation.ts";
import { TimezoneUnconfirmedNotice, useServerTimezone } from "./ServerTimezoneContext";
import {
  formatDateTimeInZone,
  formatTimeInZone,
  isTimezoneUnconfirmed,
  resolveDisplayTimezone,
} from "./serverTimezoneFormat";
import {
  ackNotification,
  describeError,
  isAllowlistedDeepLink,
  markNotificationRead,
  readNotificationDetail,
  readNotificationPolicy,
  readNotifications,
  readPushSupport,
  saveNotificationPolicy,
  sendTestNotification,
} from "./notifications.ts";
import type {
  DeliveryRecord,
  Notification,
  NotificationDetail,
  NotificationPolicyView,
  NotificationStatus,
  Severity,
} from "./notifications.ts";
import { MobileTopBar } from "./ui/shell";
import { Badge, Button } from "./ui/primitives";

const SEVERITIES: Severity[] = ["CRITICAL", "HIGH", "NORMAL", "LOW", "SILENT"];
const STATUS_LABEL: Record<NotificationStatus, string> = {
  unread: "읽지 않음",
  read: "읽음",
  acked: "확인됨",
};
const SEVERITY_LABEL: Record<Severity, string> = {
  CRITICAL: "CRITICAL",
  HIGH: "HIGH",
  NORMAL: "NORMAL",
  LOW: "LOW",
  SILENT: "SILENT",
};
const DELIVERY_STATUS_LABEL: Record<string, string> = {
  pending: "대기",
  sent: "발송됨",
  failed: "실패",
  timeout: "시간 초과",
  rejected: "거부됨",
  unknown: "결과 불명",
  deferred: "재시도 예정",
};
const CHANNEL_LABEL: Record<string, string> = {
  inbox: "인박스",
  push: "Push",
  smtp: "메일",
  webhook: "Webhook",
  mqtt: "MQTT",
};

type ReadFilter = "" | "unread" | "read";
type AckFilter = "" | "unacked" | "acked";

function severityTone(severity: Severity): "danger" | "warning" | "info" | "neutral" {
  switch (severity) {
    case "CRITICAL":
      return "danger";
    case "HIGH":
      return "warning";
    case "NORMAL":
      return "info";
    default:
      return "neutral";
  }
}

function statusTone(status: NotificationStatus): "info" | "neutral" | "success" {
  if (status === "acked") return "success";
  if (status === "read") return "neutral";
  return "info";
}

function deliveryTone(status: string): "success" | "danger" | "warning" | "neutral" {
  if (status === "sent") return "success";
  if (status === "failed" || status === "timeout" || status === "rejected") return "danger";
  if (status === "pending" || status === "deferred" || status === "unknown") return "warning";
  return "neutral";
}

function deliveryLabel(delivery: DeliveryRecord): string {
  return DELIVERY_STATUS_LABEL[delivery.status] ?? delivery.status;
}

export interface InboxViewProps {
  readonly notificationId?: string;
  readonly online?: boolean;
  readonly backendMode?: "normal" | "degraded" | "unknown";
  readonly syncRevision?: number;
}

export function InboxView({
  notificationId,
  online = true,
  backendMode = "unknown",
  syncRevision = 0,
}: InboxViewProps) {
  const { state: timezoneState, refresh: refreshTimezone } = useServerTimezone();
  const timeZone = resolveDisplayTimezone(timezoneState);
  const timezoneUnconfirmed = isTimezoneUnconfirmed(timezoneState);
  const unconfirmedLabel = timezoneUnconfirmed
    ? unconfirmedDateGroupLabel(timezoneState.status)
    : "날짜 없음";
  const [items, setItems] = useState<Notification[]>([]);
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  const [severityFilter, setSeverityFilter] = useState<Severity | "">("");
  const [readFilter, setReadFilter] = useState<ReadFilter>("");
  const [ackFilter, setAckFilter] = useState<AckFilter>("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [denied, setDenied] = useState(false);
  const [detail, setDetail] = useState<NotificationDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [policy, setPolicy] = useState<NotificationPolicyView | null>(null);
  const [policyError, setPolicyError] = useState("");
  const [testFeedback, setTestFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [reloadNonce, setReloadNonce] = useState(0);
  const [lastSyncedAt, setLastSyncedAt] = useState<Date | null>(null);
  const [recovered, setRecovered] = useState(false);
  const previousOnline = useRef(online);
  const previousSyncRevision = useRef(syncRevision);
  const detailRef = useRef<NotificationDetail | null>(null);
  const pushSupport = readPushSupport();
  const degraded = backendMode === "degraded";

  const handleFailure = useCallback((reason: unknown) => {
    if (reason instanceof ChatRequestError && (reason.status === 401 || reason.status === 403)) {
      setDenied(true);
      setError("로그인이 필요합니다.");
      return;
    }
    setError(describeError(reason));
  }, []);

  const refresh = useCallback(async (silent = false) => {
    if (!online) {
      if (!silent) setLoading(false);
      return;
    }
    const controller = new AbortController();
    if (!silent) setLoading(true);
    try {
      const page = await readNotifications(controller.signal);
      setItems(page.items);
      setNextCursor(page.next_cursor);
      setError("");
      setDenied(false);
      setLastSyncedAt(new Date());
    } catch (reason) {
      if (!silent) handleFailure(reason);
    } finally {
      if (!silent) setLoading(false);
    }
  }, [handleFailure, online]);

  const loadMore = useCallback(async () => {
    if (nextCursor === null) return;
    const controller = new AbortController();
    try {
      const page = await readNotifications(controller.signal, { after: nextCursor });
      setItems((previous) => [...previous, ...page.items]);
      setNextCursor(page.next_cursor);
    } catch (reason) {
      handleFailure(reason);
    }
  }, [handleFailure, nextCursor]);

  useEffect(() => {
    void refresh();
  }, [refresh, reloadNonce]);

  useEffect(() => {
    if (previousSyncRevision.current === syncRevision) return;
    previousSyncRevision.current = syncRevision;
    void refresh(true);
  }, [refresh, syncRevision]);

  useEffect(() => {
    const wasOnline = previousOnline.current;
    previousOnline.current = online;
    if (wasOnline || !online) return;
    setRecovered(true);
    const timer = window.setTimeout(() => setRecovered(false), 3000);
    return () => window.clearTimeout(timer);
  }, [online]);

  useEffect(() => {
    if (!online) return;
    const controller = new AbortController();
    void readNotificationPolicy(controller.signal).then(
      (value) => setPolicy(value),
      (reason) => setPolicyError(describeError(reason)),
    );
    return () => controller.abort();
  }, [online]);

  useEffect(() => {
    if (!notificationId || !online) {
      detailRef.current = null;
      setDetail(null);
      setDetailError("");
      return;
    }
    const controller = new AbortController();
    const silent = detailRef.current?.notification.id === notificationId;
    if (!silent) {
      setDetailLoading(true);
      setDetailError("");
    }
    void readNotificationDetail(notificationId, controller.signal).then(
      (value) => {
        if (controller.signal.aborted) return;
        detailRef.current = value;
        setDetail(value);
        setDetailError("");
        setDetailLoading(false);
      },
      (reason) => {
        if (controller.signal.aborted) return;
        setDetailLoading(false);
        if (silent) return;
        detailRef.current = null;
        setDetail(null);
        if (reason instanceof ChatRequestError && (reason.status === 401 || reason.status === 403)) {
          setDenied(true);
          setDetailError("로그인이 필요합니다.");
          return;
        }
        setDetailError(describeError(reason));
      },
    );
    return () => controller.abort();
  }, [notificationId, online, reloadNonce, syncRevision]);

  async function onRead(id: string) {
    setActionError("");
    try {
      await markNotificationRead(id);
      await refresh();
      if (notificationId === id) {
        setDetail((previous) =>
          previous
            ? { ...previous, notification: { ...previous.notification, status: "read" } }
            : previous,
        );
      }
    } catch (reason) {
      setActionError(describeError(reason));
    }
  }

  async function onAck(id: string) {
    setActionError("");
    try {
      await ackNotification(id);
      await refresh();
      if (notificationId === id) {
        setDetail((previous) =>
          previous
            ? { ...previous, notification: { ...previous.notification, status: "acked" } }
            : previous,
        );
      }
    } catch (reason) {
      setActionError(describeError(reason));
    }
  }

  async function onSendTest(severity: Severity) {
    setBusy(true);
    try {
      const result = await sendTestNotification({
        severity,
        summary: `테스트 ${SEVERITY_LABEL[severity]} 알림`,
        deep_link: "/app/inbox",
      });
      const feedback = `테스트 알림을 만들었습니다. Push 전송 ${result.push.sent}, 실패 ${result.push.failed}, 비활성화 ${result.push.deactivated}.`;
      const scheduled = result.scheduled_channels?.length ?? 0;
      setTestFeedback(
        scheduled > 0 ? `${feedback} 대체 채널 예약 ${scheduled}건.` : feedback,
      );
      await refresh();
    } catch (reason) {
      setTestFeedback(describeError(reason));
    } finally {
      setBusy(false);
    }
  }

  async function onToggleQuietHours() {
    if (!policy) return;
    try {
      const saved = await saveNotificationPolicy({
        expected_version: policy.version,
        quiet_hours: {
          enabled: !policy.quiet_hours.enabled,
          start: policy.quiet_hours.start.slice(0, 5),
          end: policy.quiet_hours.end.slice(0, 5),
        },
        quiet_exempt: policy.quiet_exempt,
        renotify_seconds: policy.renotify_seconds,
        renotify_limit: policy.renotify_limit,
        push_opt_in: policy.push_opt_in,
      });
      setPolicy(saved);
      setPolicyError("");
    } catch (reason) {
      setPolicyError(describeError(reason));
    }
  }

  const activeFilterCount =
    (severityFilter ? 1 : 0) + (readFilter ? 1 : 0) + (ackFilter ? 1 : 0);

  const filtered = useMemo(
    () =>
      items.filter((item) => {
        if (severityFilter && item.severity !== severityFilter) return false;
        if (readFilter === "unread" && item.status !== "unread") return false;
        if (readFilter === "read" && item.status === "unread") return false;
        if (ackFilter === "acked" && item.status !== "acked") return false;
        if (ackFilter === "unacked" && item.status === "acked") return false;
        return true;
      }),
    [ackFilter, items, readFilter, severityFilter],
  );
  const groups = useMemo(
    () =>
      groupByDate(
        filtered,
        (item) => item.created_at,
        timeZone,
        new Date(),
        unconfirmedLabel,
      ),
    [filtered, timeZone, unconfirmedLabel],
  );
  const unackedCritical = useMemo(
    () => items.filter((item) => item.severity === "CRITICAL" && item.status !== "acked").length,
    [items],
  );
  const selected = detail?.notification ?? null;

  function resetFilters() {
    setSeverityFilter("");
    setReadFilter("");
    setAckFilter("");
  }

  function renderActions(item: Notification) {
    return (
      <div className="inbox-item-actions">
        {item.status === "unread" && (
          <Button size="sm" variant="ghost" onClick={() => void onRead(item.id)}>
            읽음
          </Button>
        )}
        {item.status !== "acked" && (
          <Button size="sm" variant="ghost" onClick={() => void onAck(item.id)}>
            확인
          </Button>
        )}
      </div>
    );
  }

  return (
    <section
      className="inbox-view"
      aria-labelledby="inbox-heading"
      data-view={notificationId ? "detail" : "list"}
      data-async-state={loading ? "loading" : error ? "error" : filtered.length === 0 ? "empty" : "ready"}
    >
      <MobileTopBar
        title={notificationId ? "알림 상세" : "인박스"}
        backHref={notificationId ? "/app/inbox" : undefined}
        backLabel="인박스"
        onNavigate={navigateTo}
      />
      <header className="inbox-top-bar">
        <div className="inbox-title-group">
          <h2 id="inbox-heading">{notificationId ? "알림 상세" : "인박스"}</h2>
          {!notificationId && unackedCritical > 0 && (
            <Badge tone="danger">미확인 CRITICAL {unackedCritical}</Badge>
          )}
        </div>
        <div className="inbox-top-actions">
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setReloadNonce((value) => value + 1)}
          >
            새로고침
          </Button>
        </div>
      </header>

      <TimezoneUnconfirmedNotice
        state={timezoneState}
        onRetry={() => void refreshTimezone()}
      />
      {!online && (
        <div className="state-banner state-banner-stale" role="alert">
          <span>서버에 연결할 수 없습니다. 연결이 복구되면 알림을 다시 불러옵니다.</span>
          <Button size="sm" onClick={() => setReloadNonce((value) => value + 1)}>
            다시 연결
          </Button>
        </div>
      )}
      {degraded && (
        <div className="state-banner state-banner-degraded" role="alert">
          <span>비상·저하 모드에서는 전체 알림과 본문을 불러올 수 없습니다.</span>
          <a href="/settings/backup" onClick={linkClickHandler("/settings/backup")}>
            복구 상태 보기
          </a>
        </div>
      )}
      {loading && items.length > 0 && lastSyncedAt && (
        <div className="state-banner state-banner-stale" role="status">
          <span>
            마지막 동기화: {formatTimeInZone(lastSyncedAt.toISOString(), timeZone)} · 일부 알림이 지연 표시될
            수 있습니다.
          </span>
          <Button size="sm" onClick={() => setReloadNonce((value) => value + 1)}>
            새로고침
          </Button>
        </div>
      )}
      {recovered && (
        <p className="inbox-toast" role="status">
          다시 연결되어 알림을 갱신했습니다.
        </p>
      )}
      {actionError && (
        <p className="notice" role="alert">
          {actionError}
        </p>
      )}

      <div className="inbox-body">
        <aside className="filter-rail inbox-filter-rail" aria-label="알림 필터">
          <div className="ui-card inbox-filter-card">
            <div className="inbox-filter-head">
              <h3>필터</h3>
              {activeFilterCount > 0 && (
                <Button size="sm" variant="ghost" onClick={resetFilters}>
                  초기화 ({activeFilterCount})
                </Button>
              )}
            </div>
            <label>
              등급
              <select
                value={severityFilter}
                disabled={degraded}
                onChange={(event) => setSeverityFilter(event.target.value as Severity | "")}
              >
                <option value="">전체</option>
                {SEVERITIES.map((severity) => (
                  <option key={severity} value={severity}>
                    {SEVERITY_LABEL[severity]}
                  </option>
                ))}
              </select>
            </label>
            <label>
              읽음 상태
              <select
                value={readFilter}
                disabled={degraded}
                onChange={(event) => setReadFilter(event.target.value as ReadFilter)}
              >
                <option value="">전체</option>
                <option value="unread">읽지 않음</option>
                <option value="read">읽음</option>
              </select>
            </label>
            <label>
              확인 상태
              <select
                value={ackFilter}
                disabled={degraded}
                onChange={(event) => setAckFilter(event.target.value as AckFilter)}
              >
                <option value="">전체</option>
                <option value="unacked">미확인</option>
                <option value="acked">확인됨</option>
              </select>
            </label>
            <p className="pwa-note" data-push-permission={pushSupport.permission}>
              {pushSupport.reason}
            </p>
          </div>

          <div className="ui-card inbox-controls">
            <h3>이 기기의 Push</h3>
            <p className="pwa-note">
              Push가 거부되거나 지원되지 않아도 인박스에서 모든 알림을 확인할 수 있습니다.
            </p>
            <h3>알림 정책</h3>
            {policy ? (
              <p>
                방해금지 {policy.quiet_hours.enabled ? "켜짐" : "꺼짐"} (
                {policy.quiet_hours.start.slice(0, 5)}–{policy.quiet_hours.end.slice(0, 5)}) · 재통지{" "}
                {policy.renotify_seconds}초 · 최대 {policy.renotify_limit}회 · 버전{" "}
                {policy.version}
              </p>
            ) : (
              <p role="status">알림 정책을 불러오는 중입니다.</p>
            )}
            {policyError && <p role="alert">{policyError}</p>}
            <Button size="sm" disabled={!policy} onClick={() => void onToggleQuietHours()}>
              방해금지 {policy?.quiet_hours.enabled ? "끄기" : "켜기"}
            </Button>

            <h3>테스트 알림</h3>
            <div className="inbox-test-buttons">
              {SEVERITIES.map((severity) => (
                <Button
                  key={severity}
                  size="sm"
                  variant="ghost"
                  disabled={busy}
                  onClick={() => void onSendTest(severity)}
                >
                  {SEVERITY_LABEL[severity]}
                </Button>
              ))}
            </div>
            {testFeedback && <p role="status">{testFeedback}</p>}
          </div>
        </aside>

        <div className="inbox-list-column">
          {denied ? (
            <div className="state-box state-box-denied" role="alert">
              <p>로그인이 필요합니다.</p>
              <Button size="sm" onClick={() => navigateTo("/login")}>
                로그인
              </Button>
            </div>
          ) : error && online ? (
            <div className="state-box state-box-error" role="alert">
              <p>알림을 불러오지 못했습니다.</p>
              <p className="pwa-note">{error}</p>
              <Button size="sm" onClick={() => setReloadNonce((value) => value + 1)}>
                다시 시도
              </Button>
            </div>
          ) : loading && items.length === 0 ? (
            <div className="inbox-skeleton" role="status">
              <span className="sr-only">알림을 불러오는 중…</span>
              {[0, 1, 2].map((key) => (
                <span key={key} className="inbox-skeleton-card" aria-hidden="true" />
              ))}
            </div>
          ) : !online ? null : items.length === 0 ? (
            <div className="inbox-empty ui-card">
              <p>알림이 없습니다.</p>
              <a href="/settings/notifications" onClick={linkClickHandler("/settings/notifications")}>
                알림 설정
              </a>
            </div>
          ) : filtered.length === 0 ? (
            <div className="inbox-empty ui-card">
              <p>조건에 맞는 알림이 없습니다.</p>
              <p className="pwa-note">
                활성 필터 {activeFilterCount}개
                {severityFilter ? ` · 등급 ${severityFilter}` : ""}
                {readFilter ? ` · ${readFilter === "unread" ? "읽지 않음" : "읽음"}` : ""}
                {ackFilter ? ` · ${ackFilter === "acked" ? "확인됨" : "미확인"}` : ""}
              </p>
              <Button size="sm" variant="ghost" onClick={resetFilters}>
                필터 초기화
              </Button>
            </div>
          ) : (
            groups.map(([label, group]) => (
              <section key={label} className="inbox-date-group" aria-label={label}>
                <h3 className="inbox-date-heading">{label}</h3>
                <ul className="inbox-list">
                  {group.map((item) => (
                    <li
                      key={item.id}
                      className={`inbox-item severity-${item.severity.toLowerCase()} status-${item.status}`}
                      data-severity={item.severity}
                      data-status={item.status}
                    >
                      <button
                        type="button"
                        className="inbox-item-open"
                        onClick={() => navigateTo(`/app/inbox/notifications/${item.id}`)}
                      >
                        <span className="inbox-item-head">
                          <Badge tone={severityTone(item.severity)}>
                            {SEVERITY_LABEL[item.severity]}
                          </Badge>
                          <Badge tone={statusTone(item.status)}>{STATUS_LABEL[item.status]}</Badge>
                          {item.severity === "CRITICAL" && item.status !== "acked" && (
                            <>
                              <Badge tone="danger">미확인</Badge>
                              <Badge tone="warning">재통지 예약</Badge>
                            </>
                          )}
                          {item.delivered_at ? (
                            <Badge tone="success">전달됨</Badge>
                          ) : (
                            <Badge tone="neutral">미전달</Badge>
                          )}
                          <span className="inbox-meta">
                            {formatTimeInZone(item.created_at, timeZone)}
                          </span>
                        </span>
                        <span className="inbox-summary">{item.summary}</span>
                        <span className="inbox-item-foot">
                          <span className="inbox-meta">출처 {item.source_ref}</span>
                          {isAllowlistedDeepLink(item.deep_link) && (
                            <span className="inbox-meta">관련 기록</span>
                          )}
                          <span className="inbox-meta">
                            전달 {item.delivered_at ? formatTimeInZone(item.delivered_at, timeZone) : "없음"} ·
                            재통지 {item.renotify_count}회
                          </span>
                        </span>
                      </button>
                      {renderActions(item)}
                    </li>
                  ))}
                </ul>
              </section>
            ))
          )}

          {nextCursor !== null && online && (
            <Button size="sm" onClick={() => void loadMore()}>
              더 불러오기
            </Button>
          )}
        </div>

        <article className="inbox-detail" aria-label="알림 상세">
          {denied ? (
            <div className="state-box state-box-denied" role="alert">
              <p>로그인이 필요합니다.</p>
              <Button size="sm" onClick={() => navigateTo("/login")}>
                로그인
              </Button>
            </div>
          ) : detailLoading ? (
            <p role="status">알림을 불러오는 중…</p>
          ) : detailError ? (
            <div className="state-box state-box-error" role="alert">
              <p>{detailError}</p>
              <Button size="sm" onClick={() => setReloadNonce((value) => value + 1)}>
                다시 시도
              </Button>
            </div>
          ) : selected ? (
            <div className="inbox-detail-grid">
              <section className="inbox-detail-main" aria-label="알림 내용">
                <header className="inbox-detail-head">
                  <Button size="sm" variant="ghost" onClick={() => navigateTo("/app/inbox")}>
                    ‹ 인박스
                  </Button>
                  <div className="inbox-detail-badges">
                    <Badge tone={severityTone(selected.severity)}>
                      {SEVERITY_LABEL[selected.severity]}
                    </Badge>
                    <Badge tone={statusTone(selected.status)}>
                      {STATUS_LABEL[selected.status]}
                    </Badge>
                    {selected.severity === "CRITICAL" && selected.status !== "acked" && (
                      <>
                        <Badge tone="danger">미확인</Badge>
                        <Badge tone="warning">재통지 예약</Badge>
                      </>
                    )}
                  </div>
                </header>
                <h3>{selected.summary}</h3>
                {detail?.routing && (
                  <p className="pwa-note">
                    라우팅: {detail.routing.channels.join(", ")} · 확인 필요{" "}
                    {detail.routing.require_ack ? "예" : "아니오"} · 방해금지 지연{" "}
                    {detail.routing.deferred_by_quiet_hours ? "예" : "아니오"}
                  </p>
                )}
                <h4>전달 이력</h4>
                {detail?.deliveries.length ? (
                  <ul className="inbox-deliveries">
                    {detail.deliveries.map((delivery) => (
                      <li key={delivery.id} className="inbox-delivery-row">
                        <Badge tone={deliveryTone(delivery.status)}>
                          {deliveryLabel(delivery)}
                        </Badge>
                        <span>
                          {CHANNEL_LABEL[delivery.channel] ?? delivery.channel}
                          {delivery.destination_ref ? ` · ${delivery.destination_ref}` : ""} · 시도{" "}
                          {delivery.attempt} · {formatDateTimeInZone(delivery.sent_at, timeZone)}
                          {delivery.retry_at ? ` · 재시도 ${formatDateTimeInZone(delivery.retry_at, timeZone)}` : ""}
                          {delivery.error_redacted ? ` · ${delivery.error_redacted}` : ""}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p role="status">기록된 전달 이력이 없습니다.</p>
                )}
              </section>
              <aside className="inbox-detail-side" aria-label="알림 상태">
                <h4>알림 상태</h4>
                <dl className="pwa-kv">
                  <dt>등급</dt>
                  <dd>{SEVERITY_LABEL[selected.severity]}</dd>
                  <dt>상태</dt>
                  <dd>{STATUS_LABEL[selected.status]}</dd>
                  <dt>생성</dt>
                  <dd>{formatDateTimeInZone(selected.created_at, timeZone)}</dd>
                  <dt>읽음</dt>
                  <dd>{formatDateTimeInZone(selected.read_at, timeZone)}</dd>
                  <dt>확인</dt>
                  <dd>{formatDateTimeInZone(selected.ack_at, timeZone)}</dd>
                  <dt>전달</dt>
                  <dd>{formatDateTimeInZone(selected.delivered_at, timeZone)}</dd>
                  <dt>재통지</dt>
                  <dd>{selected.renotify_count}회</dd>
                  <dt>출처</dt>
                  <dd>{selected.source_ref}</dd>
                </dl>
                <div className="inbox-detail-actions">
                  {selected.status === "unread" && (
                    <Button size="sm" onClick={() => void onRead(selected.id)}>
                      읽음
                    </Button>
                  )}
                  {selected.status !== "acked" && (
                    <Button size="sm" variant="primary" onClick={() => void onAck(selected.id)}>
                      확인
                    </Button>
                  )}
                  {isAllowlistedDeepLink(selected.deep_link) && (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => navigateTo(selected.deep_link!)}
                    >
                      연결 화면으로 이동
                    </Button>
                  )}
                </div>
              </aside>
            </div>
          ) : (
            <div className="inbox-detail-empty">
              <p>알림을 선택하면 상태와 전달 이력을 확인할 수 있습니다.</p>
            </div>
          )}
        </article>
      </div>
    </section>
  );
}

