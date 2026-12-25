import { useCallback, useEffect, useState } from "react";
import { ChatRequestError } from "./chat.ts";
import { navigateTo } from "./navigation.ts";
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
  CRITICAL: "긴급",
  HIGH: "높음",
  NORMAL: "보통",
  LOW: "낮음",
  SILENT: "조용함",
};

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

export function InboxView({ notificationId }: { notificationId?: string }) {
  const [items, setItems] = useState<Notification[]>([]);
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  const [statusFilter, setStatusFilter] = useState<NotificationStatus | "">("");
  const [severityFilter, setSeverityFilter] = useState<Severity | "">("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [detail, setDetail] = useState<NotificationDetail | null>(null);
  const [detailError, setDetailError] = useState("");
  const [policy, setPolicy] = useState<NotificationPolicyView | null>(null);
  const [policyError, setPolicyError] = useState("");
  const [testFeedback, setTestFeedback] = useState("");
  const [busy, setBusy] = useState(false);
  const pushSupport = readPushSupport();

  const refresh = useCallback(async () => {
    const controller = new AbortController();
    setLoading(true);
    try {
      const page = await readNotifications(controller.signal, {
        status: statusFilter || undefined,
        severity: severityFilter || undefined,
      });
      setItems(page.items);
      setNextCursor(page.next_cursor);
      setError("");
    } catch (reason) {
      setError(describeError(reason));
    } finally {
      setLoading(false);
    }
  }, [statusFilter, severityFilter]);

  const loadMore = useCallback(async () => {
    if (nextCursor === null) return;
    const controller = new AbortController();
    try {
      const page = await readNotifications(controller.signal, {
        status: statusFilter || undefined,
        severity: severityFilter || undefined,
        after: nextCursor,
      });
      setItems((previous) => [...previous, ...page.items]);
      setNextCursor(page.next_cursor);
    } catch (reason) {
      setError(describeError(reason));
    }
  }, [nextCursor, statusFilter, severityFilter]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const controller = new AbortController();
    void readNotificationPolicy(controller.signal).then(
      (value) => setPolicy(value),
      (reason) => setPolicyError(describeError(reason)),
    );
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!notificationId) {
      setDetail(null);
      setDetailError("");
      return;
    }
    const controller = new AbortController();
    setDetailError("");
    void readNotificationDetail(notificationId, controller.signal).then(
      (value) => setDetail(value),
      (reason) => {
        setDetail(null);
        setDetailError(describeError(reason));
      },
    );
    return () => controller.abort();
  }, [notificationId]);

  async function onRead(id: string) {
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
      setError(describeError(reason));
    }
  }

  async function onAck(id: string) {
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
      setError(describeError(reason));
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
      setTestFeedback(
        `테스트 알림을 만들었습니다. Push 전송 ${result.push.sent}, 실패 ${result.push.failed}, 비활성화 ${result.push.deactivated}.`,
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

  const selected = detail?.notification ?? null;

  return (
    <section className="inbox-view" aria-labelledby="inbox-heading">
      <MobileTopBar
        title={notificationId ? "알림 상세" : "인박스"}
        backHref={notificationId ? "/app/inbox" : undefined}
        backLabel="인박스"
        onNavigate={navigateTo}
      />
      <header className="inbox-top-bar">
        <div className="inbox-title-group">
          <h2 id="inbox-heading">{notificationId ? "알림 상세" : "인박스"}</h2>
        </div>
        <div className="inbox-top-actions">
          <Button size="sm" variant="ghost" onClick={() => void refresh()}>
            새로고침
          </Button>
        </div>
      </header>

      <div className="inbox-body">
        <aside className="filter-rail inbox-filter-rail" aria-label="알림 필터">
          <div className="ui-card inbox-filter-card">
            <label>
              상태
              <select
                value={statusFilter}
                onChange={(event) =>
                  setStatusFilter(event.target.value as NotificationStatus | "")
                }
              >
                <option value="">전체</option>
                <option value="unread">읽지 않음</option>
                <option value="read">읽음</option>
                <option value="acked">확인됨</option>
              </select>
            </label>
            <label>
              등급
              <select
                value={severityFilter}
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
            <p className="pwa-note" data-push-permission={pushSupport.permission}>
              {pushSupport.reason}
            </p>
          </div>

          <div className="ui-card inbox-controls">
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
          {error && <p role="alert">{error}</p>}
          {loading && items.length === 0 && <p role="status">알림을 불러오는 중입니다.</p>}
          {!loading && !error && items.length === 0 && (
            <p role="status">표시할 알림이 없습니다.</p>
          )}

          <ul className="inbox-list">
            {items.map((item) => (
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
                    <Badge tone={severityTone(item.severity)}>{SEVERITY_LABEL[item.severity]}</Badge>
                    {item.severity === "CRITICAL" && item.status === "unread" && (
                      <Badge tone="danger">미확인</Badge>
                    )}
                    <span className="inbox-meta">
                      {STATUS_LABEL[item.status]} · {new Date(item.created_at).toLocaleString()}
                    </span>
                  </span>
                  <span className="inbox-summary">{item.summary}</span>
                </button>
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
              </li>
            ))}
          </ul>

          {nextCursor !== null && (
            <Button size="sm" onClick={() => void loadMore()}>
              더 불러오기
            </Button>
          )}
        </div>

        {selected ? (
          <article className="inbox-detail" aria-label="알림 상세">
            <h3>{selected.summary}</h3>
            <dl className="pwa-kv">
              <dt>등급</dt>
              <dd>{SEVERITY_LABEL[selected.severity]}</dd>
              <dt>상태</dt>
              <dd>{STATUS_LABEL[selected.status]}</dd>
              <dt>생성</dt>
              <dd>{new Date(selected.created_at).toLocaleString()}</dd>
              <dt>읽음</dt>
              <dd>{selected.read_at ? new Date(selected.read_at).toLocaleString() : "없음"}</dd>
              <dt>확인</dt>
              <dd>{selected.ack_at ? new Date(selected.ack_at).toLocaleString() : "없음"}</dd>
              <dt>전달</dt>
              <dd>
                {selected.delivered_at
                  ? new Date(selected.delivered_at).toLocaleString()
                  : "미전달"}
              </dd>
              <dt>재통지</dt>
              <dd>{selected.renotify_count}회</dd>
            </dl>
            {detail?.routing && (
              <p className="pwa-note">
                라우팅: {detail.routing.channels.join(", ")} · 확인 필요{" "}
                {detail.routing.require_ack ? "예" : "아니오"} · 방해금지 지연{" "}
                {detail.routing.deferred_by_quiet_hours ? "예" : "아니오"}
              </p>
            )}
            {isAllowlistedDeepLink(selected.deep_link) && (
              <Button size="sm" onClick={() => navigateTo(selected.deep_link!)}>
                연결 화면으로 이동
              </Button>
            )}
            <h4>전달 이력</h4>
            {detail?.deliveries.length ? (
              <ul className="inbox-deliveries">
                {detail.deliveries.map((delivery) => (
                  <li key={delivery.id}>
                    {delivery.channel} · {delivery.status} · 시도 {delivery.attempt}
                    {delivery.error_redacted ? ` · ${delivery.error_redacted}` : ""}
                  </li>
                ))}
              </ul>
            ) : (
              <p role="status">기록된 전달 이력이 없습니다.</p>
            )}
          </article>
        ) : (
          <aside className="inbox-detail inbox-detail-empty" aria-label="알림 상세">
            <p>알림을 선택하면 상태와 전달 이력을 확인할 수 있습니다.</p>
          </aside>
        )}
      </div>
      {detailError && <p role="alert">{detailError}</p>}
    </section>
  );
}

export { ChatRequestError };
