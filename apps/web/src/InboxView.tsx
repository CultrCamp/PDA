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
import { useI18n } from "./i18n/store.ts";
import type { I18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

const SEVERITIES: Severity[] = ["CRITICAL", "HIGH", "NORMAL", "LOW", "SILENT"];
const STATUS_LABEL_KEYS: Record<NotificationStatus, MessageKey> = {
  unread: "inbox.status.unread",
  read: "inbox.status.read",
  acked: "inbox.status.acked",
};
const SEVERITY_LABEL: Record<Severity, string> = {
  CRITICAL: "CRITICAL",
  HIGH: "HIGH",
  NORMAL: "NORMAL",
  LOW: "LOW",
  SILENT: "SILENT",
};
const DELIVERY_STATUS_LABEL_KEYS: Record<string, MessageKey> = {
  pending: "inbox.delivery.pending",
  sent: "inbox.delivery.sent",
  failed: "inbox.delivery.failed",
  timeout: "inbox.delivery.timeout",
  rejected: "inbox.delivery.rejected",
  unknown: "inbox.delivery.unknown",
  deferred: "inbox.delivery.deferred",
};
const CHANNEL_LABEL_KEYS: Record<string, MessageKey> = {
  inbox: "inbox.channel.inbox",
  push: "inbox.channel.push",
  smtp: "inbox.channel.smtp",
  webhook: "inbox.channel.webhook",
  mqtt: "inbox.channel.mqtt",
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

function deliveryLabel(delivery: DeliveryRecord, t: I18n["t"]): string {
  const key = DELIVERY_STATUS_LABEL_KEYS[delivery.status];
  return key ? t(key) : delivery.status;
}

function channelLabel(channel: string, t: I18n["t"]): string {
  const key = CHANNEL_LABEL_KEYS[channel];
  return key ? t(key) : channel;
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
  const { t } = useI18n();
  const timeZone = resolveDisplayTimezone(timezoneState);
  const timezoneUnconfirmed = isTimezoneUnconfirmed(timezoneState);
  const unconfirmedLabel = timezoneUnconfirmed
    ? unconfirmedDateGroupLabel(timezoneState.status)
    : t("inbox.noDate");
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

  const handleFailure = useCallback(
    (reason: unknown) => {
      if (reason instanceof ChatRequestError && (reason.status === 401 || reason.status === 403)) {
        setDenied(true);
        setError(t("inbox.authRequired"));
        return;
      }
      setError(describeError(reason));
    },
    [t],
  );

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
          setDetailError(t("inbox.authRequired"));
          return;
        }
        setDetailError(describeError(reason));
      },
    );
    return () => controller.abort();
  }, [notificationId, online, reloadNonce, syncRevision, t]);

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
        summary: t("inbox.testSummary", { severity: SEVERITY_LABEL[severity] }),
        deep_link: "/app/inbox",
      });
      const feedback = t("inbox.testFeedback", {
        sent: result.push.sent,
        failed: result.push.failed,
        deactivated: result.push.deactivated,
      });
      const scheduled = result.scheduled_channels?.length ?? 0;
      setTestFeedback(
        scheduled > 0
          ? t("inbox.testFeedbackScheduled", { feedback, scheduled })
          : feedback,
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
            {t("inbox.action.read")}
          </Button>
        )}
        {item.status !== "acked" && (
          <Button size="sm" variant="ghost" onClick={() => void onAck(item.id)}>
            {t("inbox.action.ack")}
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
        title={notificationId ? t("inbox.detailTitle") : t("inbox.title")}
        backHref={notificationId ? "/app/inbox" : undefined}
        backLabel={t("inbox.title")}
        onNavigate={navigateTo}
      />
      <header className="inbox-top-bar">
        <div className="inbox-title-group">
          <h2 id="inbox-heading">
            {notificationId ? t("inbox.detailTitle") : t("inbox.title")}
          </h2>
          {!notificationId && unackedCritical > 0 && (
            <Badge tone="danger">
              {t("inbox.unackedCritical", { count: unackedCritical })}
            </Badge>
          )}
        </div>
        <div className="inbox-top-actions">
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setReloadNonce((value) => value + 1)}
          >
            {t("inbox.refresh")}
          </Button>
        </div>
      </header>

      <TimezoneUnconfirmedNotice
        state={timezoneState}
        onRetry={() => void refreshTimezone()}
      />
      {!online && (
        <div className="state-banner state-banner-stale" role="alert">
          <span>{t("inbox.offlineNotice")}</span>
          <Button size="sm" onClick={() => setReloadNonce((value) => value + 1)}>
            {t("inbox.reconnect")}
          </Button>
        </div>
      )}
      {degraded && (
        <div className="state-banner state-banner-degraded" role="alert">
          <span>{t("inbox.degradedNotice")}</span>
          <a href="/settings/backup" onClick={linkClickHandler("/settings/backup")}>
            {t("inbox.viewRecovery")}
          </a>
        </div>
      )}
      {loading && items.length > 0 && lastSyncedAt && (
        <div className="state-banner state-banner-stale" role="status">
          <span>
            {t("inbox.staleSync", {
              time: formatTimeInZone(lastSyncedAt.toISOString(), timeZone),
            })}
          </span>
          <Button size="sm" onClick={() => setReloadNonce((value) => value + 1)}>
            {t("inbox.refresh")}
          </Button>
        </div>
      )}
      {recovered && (
        <p className="inbox-toast" role="status">
          {t("inbox.recovered")}
        </p>
      )}
      {actionError && (
        <p className="notice" role="alert">
          {actionError}
        </p>
      )}

      <div className="inbox-body">
        <aside className="filter-rail inbox-filter-rail" aria-label={t("inbox.filter.label")}>
          <div className="ui-card inbox-filter-card">
            <div className="inbox-filter-head">
              <h3>{t("inbox.filter.title")}</h3>
              {activeFilterCount > 0 && (
                <Button size="sm" variant="ghost" onClick={resetFilters}>
                  {t("inbox.filter.resetCount", { count: activeFilterCount })}
                </Button>
              )}
            </div>
            <label>
              {t("inbox.filter.severity")}
              <select
                value={severityFilter}
                disabled={degraded}
                onChange={(event) => setSeverityFilter(event.target.value as Severity | "")}
              >
                <option value="">{t("inbox.filter.all")}</option>
                {SEVERITIES.map((severity) => (
                  <option key={severity} value={severity}>
                    {SEVERITY_LABEL[severity]}
                  </option>
                ))}
              </select>
            </label>
            <label>
              {t("inbox.filter.readStatus")}
              <select
                value={readFilter}
                disabled={degraded}
                onChange={(event) => setReadFilter(event.target.value as ReadFilter)}
              >
                <option value="">{t("inbox.filter.all")}</option>
                <option value="unread">{t("inbox.status.unread")}</option>
                <option value="read">{t("inbox.status.read")}</option>
              </select>
            </label>
            <label>
              {t("inbox.filter.ackStatus")}
              <select
                value={ackFilter}
                disabled={degraded}
                onChange={(event) => setAckFilter(event.target.value as AckFilter)}
              >
                <option value="">{t("inbox.filter.all")}</option>
                <option value="unacked">{t("inbox.unacked")}</option>
                <option value="acked">{t("inbox.status.acked")}</option>
              </select>
            </label>
            <p className="pwa-note" data-push-permission={pushSupport.permission}>
              {pushSupport.reason}
            </p>
          </div>

          <div className="ui-card inbox-controls">
            <h3>{t("inbox.devicePushTitle")}</h3>
            <p className="pwa-note">{t("inbox.devicePushNote")}</p>
            <h3>{t("inbox.policyTitle")}</h3>
            {policy ? (
              <p>
                {t("inbox.policySummary", {
                  state: policy.quiet_hours.enabled
                    ? t("inbox.quietOn")
                    : t("inbox.quietOff"),
                  start: policy.quiet_hours.start.slice(0, 5),
                  end: policy.quiet_hours.end.slice(0, 5),
                  seconds: policy.renotify_seconds,
                  limit: policy.renotify_limit,
                  version: policy.version,
                })}
              </p>
            ) : (
              <p role="status">{t("inbox.policyLoading")}</p>
            )}
            {policyError && <p role="alert">{policyError}</p>}
            <Button size="sm" disabled={!policy} onClick={() => void onToggleQuietHours()}>
              {policy?.quiet_hours.enabled
                ? t("inbox.quietToggleOff")
                : t("inbox.quietToggleOn")}
            </Button>

            <h3>{t("inbox.testTitle")}</h3>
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
              <p>{t("inbox.authRequired")}</p>
              <Button size="sm" onClick={() => navigateTo("/login")}>
                {t("inbox.login")}
              </Button>
            </div>
          ) : error && online ? (
            <div className="state-box state-box-error" role="alert">
              <p>{t("inbox.loadError")}</p>
              <p className="pwa-note">{error}</p>
              <Button size="sm" onClick={() => setReloadNonce((value) => value + 1)}>
                {t("inbox.retry")}
              </Button>
            </div>
          ) : loading && items.length === 0 ? (
            <div className="inbox-skeleton" role="status">
              <span className="sr-only">{t("inbox.loading")}</span>
              {[0, 1, 2].map((key) => (
                <span key={key} className="inbox-skeleton-card" aria-hidden="true" />
              ))}
            </div>
          ) : !online ? null : items.length === 0 ? (
            <div className="inbox-empty ui-card">
              <p>{t("inbox.empty")}</p>
              <a href="/settings/notifications" onClick={linkClickHandler("/settings/notifications")}>
                {t("inbox.settingsLink")}
              </a>
            </div>
          ) : filtered.length === 0 ? (
            <div className="inbox-empty ui-card">
              <p>{t("inbox.filterEmpty")}</p>
              <p className="pwa-note">
                {t("inbox.filter.active", { count: activeFilterCount })}
                {severityFilter ? ` · ${t("inbox.filter.severity")} ${severityFilter}` : ""}
                {readFilter
                  ? ` · ${readFilter === "unread" ? t("inbox.status.unread") : t("inbox.status.read")}`
                  : ""}
                {ackFilter
                  ? ` · ${ackFilter === "acked" ? t("inbox.status.acked") : t("inbox.unacked")}`
                  : ""}
              </p>
              <Button size="sm" variant="ghost" onClick={resetFilters}>
                {t("inbox.filter.reset")}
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
                          <Badge tone={statusTone(item.status)}>
                            {t(STATUS_LABEL_KEYS[item.status])}
                          </Badge>
                          {item.severity === "CRITICAL" && item.status !== "acked" && (
                            <>
                              <Badge tone="danger">{t("inbox.unacked")}</Badge>
                              <Badge tone="warning">{t("inbox.renotifyScheduled")}</Badge>
                            </>
                          )}
                          {item.delivered_at ? (
                            <Badge tone="success">{t("inbox.delivered")}</Badge>
                          ) : (
                            <Badge tone="neutral">{t("inbox.undelivered")}</Badge>
                          )}
                          <span className="inbox-meta">
                            {formatTimeInZone(item.created_at, timeZone)}
                          </span>
                        </span>
                        <span className="inbox-summary">{item.summary}</span>
                        <span className="inbox-item-foot">
                          <span className="inbox-meta">
                            {t("inbox.source", { source: item.source_ref })}
                          </span>
                          {isAllowlistedDeepLink(item.deep_link) && (
                            <span className="inbox-meta">{t("inbox.relatedRecord")}</span>
                          )}
                          <span className="inbox-meta">
                            {t("inbox.deliveryMeta", {
                              delivered: item.delivered_at
                                ? formatTimeInZone(item.delivered_at, timeZone)
                                : t("inbox.none"),
                              count: item.renotify_count,
                            })}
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
              {t("inbox.loadMore")}
            </Button>
          )}
        </div>

        <article className="inbox-detail" aria-label={t("inbox.detailTitle")}>
          {denied ? (
            <div className="state-box state-box-denied" role="alert">
              <p>{t("inbox.authRequired")}</p>
              <Button size="sm" onClick={() => navigateTo("/login")}>
                {t("inbox.login")}
              </Button>
            </div>
          ) : detailLoading ? (
            <p role="status">{t("inbox.loading")}</p>
          ) : detailError ? (
            <div className="state-box state-box-error" role="alert">
              <p>{detailError}</p>
              <Button size="sm" onClick={() => setReloadNonce((value) => value + 1)}>
                {t("inbox.retry")}
              </Button>
            </div>
          ) : selected ? (
            <div className="inbox-detail-grid">
              <section className="inbox-detail-main" aria-label={t("inbox.detail.contentLabel")}>
                <header className="inbox-detail-head">
                  <Button size="sm" variant="ghost" onClick={() => navigateTo("/app/inbox")}>
                    {t("inbox.backToInbox")}
                  </Button>
                  <div className="inbox-detail-badges">
                    <Badge tone={severityTone(selected.severity)}>
                      {SEVERITY_LABEL[selected.severity]}
                    </Badge>
                    <Badge tone={statusTone(selected.status)}>
                      {t(STATUS_LABEL_KEYS[selected.status])}
                    </Badge>
                    {selected.severity === "CRITICAL" && selected.status !== "acked" && (
                      <>
                        <Badge tone="danger">{t("inbox.unacked")}</Badge>
                        <Badge tone="warning">{t("inbox.renotifyScheduled")}</Badge>
                      </>
                    )}
                  </div>
                </header>
                <h3>{selected.summary}</h3>
                {detail?.routing && (
                  <p className="pwa-note">
                    {t("inbox.detail.routing", {
                      channels: detail.routing.channels.join(", "),
                      requireAck: detail.routing.require_ack
                        ? t("inbox.yes")
                        : t("inbox.no"),
                      quietDelayed: detail.routing.deferred_by_quiet_hours
                        ? t("inbox.yes")
                        : t("inbox.no"),
                    })}
                  </p>
                )}
                <h4>{t("inbox.deliveriesTitle")}</h4>
                {detail?.deliveries.length ? (
                  <ul className="inbox-deliveries">
                    {detail.deliveries.map((delivery) => (
                      <li key={delivery.id} className="inbox-delivery-row">
                        <Badge tone={deliveryTone(delivery.status)}>
                          {deliveryLabel(delivery, t)}
                        </Badge>
                        <span>
                          {channelLabel(delivery.channel, t)}
                          {delivery.destination_ref ? ` · ${delivery.destination_ref}` : ""} ·{" "}
                          {t("inbox.deliveryAttempt")} {delivery.attempt} ·{" "}
                          {formatDateTimeInZone(delivery.sent_at, timeZone)}
                          {delivery.retry_at
                            ? ` · ${t("inbox.deliveryRetry")} ${formatDateTimeInZone(delivery.retry_at, timeZone)}`
                            : ""}
                          {delivery.error_redacted ? ` · ${delivery.error_redacted}` : ""}
                        </span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p role="status">{t("inbox.noDeliveries")}</p>
                )}
              </section>
              <aside className="inbox-detail-side" aria-label={t("inbox.statusPanelLabel")}>
                <h4>{t("inbox.statusTitle")}</h4>
                <dl className="pwa-kv">
                  <dt>{t("inbox.filter.severity")}</dt>
                  <dd>{SEVERITY_LABEL[selected.severity]}</dd>
                  <dt>{t("inbox.statusField")}</dt>
                  <dd>{t(STATUS_LABEL_KEYS[selected.status])}</dd>
                  <dt>{t("inbox.createdField")}</dt>
                  <dd>{formatDateTimeInZone(selected.created_at, timeZone)}</dd>
                  <dt>{t("inbox.status.read")}</dt>
                  <dd>{formatDateTimeInZone(selected.read_at, timeZone)}</dd>
                  <dt>{t("inbox.ackField")}</dt>
                  <dd>{formatDateTimeInZone(selected.ack_at, timeZone)}</dd>
                  <dt>{t("inbox.deliveredField")}</dt>
                  <dd>{formatDateTimeInZone(selected.delivered_at, timeZone)}</dd>
                  <dt>{t("inbox.renotifyField")}</dt>
                  <dd>{t("inbox.renotifyCount", { count: selected.renotify_count })}</dd>
                  <dt>{t("inbox.sourceField")}</dt>
                  <dd>{selected.source_ref}</dd>
                </dl>
                <div className="inbox-detail-actions">
                  {selected.status === "unread" && (
                    <Button size="sm" onClick={() => void onRead(selected.id)}>
                      {t("inbox.action.read")}
                    </Button>
                  )}
                  {selected.status !== "acked" && (
                    <Button size="sm" variant="primary" onClick={() => void onAck(selected.id)}>
                      {t("inbox.action.ack")}
                    </Button>
                  )}
                  {isAllowlistedDeepLink(selected.deep_link) && (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => navigateTo(selected.deep_link!)}
                    >
                      {t("inbox.openDeepLink")}
                    </Button>
                  )}
                </div>
              </aside>
            </div>
          ) : (
            <div className="inbox-detail-empty">
              <p>{t("inbox.selectHint")}</p>
            </div>
          )}
        </article>
      </div>
    </section>
  );
}

