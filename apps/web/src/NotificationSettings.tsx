import { useCallback, useEffect, useId, useState } from "react";
import type { FormEvent } from "react";
import { ChatRequestError } from "./chat.ts";
import { navigateTo } from "./navigation.ts";
import { useI18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";
import {
  CHANNEL_KINDS,
  CHANNEL_LABELS,
  ROUTING_FIELD_RULES,
  SEVERITIES,
  TEST_STATUS_LABELS,
  WEBHOOK_AUTH_LABELS,
  WEBHOOK_AUTH_TYPES,
  allowlistEmpty,
  buildChannelUpdate,
  buildRouting,
  channelDraftsFrom,
  channelTestTone,
  defaultRouting,
  normalizeAllowlistAddress,
  routingDraftFrom,
  routingMatrixFrom,
  updateChannelDraftFromView,
  withRoutingChannel,
} from "./notificationSettings.ts";
import type {
  ChannelDraftMap,
  ChannelKind,
  FieldErrors,
  MqttChannelDraft,
  MqttChannelView,
  NotificationChannelsView,
  RoutingDraft,
  RoutingField,
  RoutingMatrix,
  Severity,
  SmtpChannelDraft,
  SmtpChannelView,
  WebhookAuthType,
  WebhookChannelDraft,
  WebhookChannelView,
} from "./notificationSettings.ts";
import {
  addMailAllowlist,
  describeError,
  readNotificationChannels,
  removeMailAllowlist,
  saveNotificationChannel,
  saveNotificationRouting,
  testNotificationChannel,
} from "./notifications.ts";
import type { ChannelTestResult } from "./notifications.ts";
import { PushSubscriptionsSection } from "./PushSubscriptionsSection";
import { Badge, Button } from "./ui/primitives";

const ROUTING_FIELDS = Object.keys(ROUTING_FIELD_RULES) as RoutingField[];

type Translate = (key: MessageKey, params?: Record<string, string | number>) => string;

function isAuthDenied(reason: unknown): boolean {
  return reason instanceof ChatRequestError && (reason.status === 401 || reason.status === 403);
}

// Preserve server-supplied messages verbatim; only the unknown-failure fallback
// is localized.
function errorMessage(reason: unknown, translate: Translate): string {
  if (reason instanceof ChatRequestError || reason instanceof Error) {
    return describeError(reason);
  }
  return translate("notifications.error.loadFallback");
}

function ChannelBadges({
  configured,
  hasSecret,
}: {
  readonly configured: boolean;
  readonly hasSecret: boolean;
}) {
  const { t } = useI18n();
  return (
    <div className="provider-badges">
      <Badge tone={configured ? "success" : "neutral"}>
        {configured ? t("notifications.configured") : t("notifications.unconfigured")}
      </Badge>
      {hasSecret && <Badge tone="info">{t("notifications.secretSaved")}</Badge>}
    </div>
  );
}

function ChannelTestOutput({
  result,
  error,
}: {
  readonly result?: ChannelTestResult;
  readonly error?: string;
}) {
  return (
    <>
      {result && (
        <div className="notification-settings-test-result" role="status" aria-live="polite">
          <Badge tone={channelTestTone(result.status)}>
            {TEST_STATUS_LABELS[result.status]}
          </Badge>
          {result.error && <span className="provider-error">{result.error}</span>}
        </div>
      )}
      {error && (
        <p className="provider-error" role="alert">
          {error}
        </p>
      )}
    </>
  );
}

function SmtpChannelCard({
  view,
  draft,
  errors,
  clearSecret,
  busy,
  testResult,
  testError,
  onChange,
  onClearSecret,
  onSave,
  onTest,
}: {
  readonly view: SmtpChannelView;
  readonly draft: SmtpChannelDraft;
  readonly errors?: FieldErrors;
  readonly clearSecret: boolean;
  readonly busy: boolean;
  readonly testResult?: ChannelTestResult;
  readonly testError?: string;
  readonly onChange: (patch: Partial<SmtpChannelDraft>) => void;
  readonly onClearSecret: () => void;
  readonly onSave: () => void;
  readonly onTest: () => void;
}) {
  const { t } = useI18n();
  return (
    <form
      className="notification-settings-channel-card"
      aria-label={CHANNEL_LABELS.smtp}
      onSubmit={(event) => {
        event.preventDefault();
        onSave();
      }}
    >
      <header className="provider-card-header">
        <h3>{CHANNEL_LABELS.smtp}</h3>
        <ChannelBadges configured={view.configured} hasSecret={view.has_password} />
      </header>
      <div className="provider-form">
        <div className="provider-checkboxes">
          <label>
            <input
              type="checkbox"
              checked={draft.enabled}
              disabled={busy}
              onChange={(event) => onChange({ enabled: event.target.checked })}
            />
            {t("notifications.form.enabled")}
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.tls}
              disabled={busy}
              onChange={(event) => onChange({ tls: event.target.checked })}
            />
            TLS
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.includeSummary}
              disabled={busy}
              onChange={(event) => onChange({ includeSummary: event.target.checked })}
            />
            {t("notifications.form.includeSummary")}
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.allowPrivateNetwork}
              disabled={busy}
              onChange={(event) => onChange({ allowPrivateNetwork: event.target.checked })}
            />
            {t("notifications.form.allowPrivateNetwork")}
          </label>
        </div>
        <div className="provider-form-grid">
          <label className="provider-form-row">
            {t("notifications.form.host")}
            <input
              type="text"
              autoComplete="off"
              value={draft.host}
              disabled={busy}
              aria-invalid={errors?.host ? "true" : undefined}
              onChange={(event) => onChange({ host: event.target.value })}
            />
            {errors?.host && (
              <span className="provider-error" role="alert">
                {errors.host}
              </span>
            )}
          </label>
          <label className="provider-form-row">
            {t("notifications.form.port")}
            <input
              type="number"
              min={1}
              max={65535}
              step={1}
              value={draft.port}
              disabled={busy}
              aria-invalid={errors?.port ? "true" : undefined}
              onChange={(event) => onChange({ port: event.target.value })}
            />
            {errors?.port && (
              <span className="provider-error" role="alert">
                {errors.port}
              </span>
            )}
          </label>
          <label className="provider-form-row">
            {t("notifications.form.username")}
            <input
              type="text"
              autoComplete="off"
              value={draft.username}
              disabled={busy}
              onChange={(event) => onChange({ username: event.target.value })}
            />
          </label>
          <label className="provider-form-row">
            {t("notifications.form.fromAddress")}
            <input
              type="email"
              autoComplete="off"
              value={draft.fromAddress}
              disabled={busy}
              onChange={(event) => onChange({ fromAddress: event.target.value })}
            />
          </label>
        </div>
        <div className="notification-settings-secret-row">
          <label className="provider-form-row">
            {t("notifications.form.password")}
            <input
              type="password"
              autoComplete="off"
              value={draft.password}
              disabled={busy}
              onChange={(event) => onChange({ password: event.target.value })}
            />
          </label>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || !view.has_password || clearSecret}
            onClick={onClearSecret}
          >
            {t("notifications.form.clearSecret")}
          </Button>
        </div>
      </div>
      <div className="provider-actions">
        <Button type="submit" size="sm" variant="primary" disabled={busy}>
          {t("notifications.form.save")}
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={onTest}>
          {t("notifications.form.testSend")}
        </Button>
      </div>
      <ChannelTestOutput result={testResult} error={testError} />
    </form>
  );
}

function WebhookChannelCard({
  view,
  draft,
  errors,
  clearSecret,
  busy,
  testResult,
  testError,
  onChange,
  onClearSecret,
  onSave,
  onTest,
}: {
  readonly view: WebhookChannelView;
  readonly draft: WebhookChannelDraft;
  readonly errors?: FieldErrors;
  readonly clearSecret: boolean;
  readonly busy: boolean;
  readonly testResult?: ChannelTestResult;
  readonly testError?: string;
  readonly onChange: (patch: Partial<WebhookChannelDraft>) => void;
  readonly onClearSecret: () => void;
  readonly onSave: () => void;
  readonly onTest: () => void;
}) {
  const { t } = useI18n();
  return (
    <form
      className="notification-settings-channel-card"
      aria-label={CHANNEL_LABELS.webhook}
      onSubmit={(event) => {
        event.preventDefault();
        onSave();
      }}
    >
      <header className="provider-card-header">
        <h3>{CHANNEL_LABELS.webhook}</h3>
        <ChannelBadges configured={view.configured} hasSecret={view.has_secret} />
      </header>
      <div className="provider-form">
        <div className="provider-checkboxes">
          <label>
            <input
              type="checkbox"
              checked={draft.enabled}
              disabled={busy}
              onChange={(event) => onChange({ enabled: event.target.checked })}
            />
            {t("notifications.form.enabled")}
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.includeSummary}
              disabled={busy}
              onChange={(event) => onChange({ includeSummary: event.target.checked })}
            />
            {t("notifications.form.includeSummary")}
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.allowPrivateNetwork}
              disabled={busy}
              onChange={(event) => onChange({ allowPrivateNetwork: event.target.checked })}
            />
            {t("notifications.form.allowPrivateNetwork")}
          </label>
        </div>
        <div className="provider-form-grid">
          <label className="provider-form-row">
            URL
            <input
              type="url"
              autoComplete="off"
              value={draft.url}
              disabled={busy}
              aria-invalid={errors?.url ? "true" : undefined}
              onChange={(event) => onChange({ url: event.target.value })}
            />
            {errors?.url && (
              <span className="provider-error" role="alert">
                {errors.url}
              </span>
            )}
          </label>
          <label className="provider-form-row">
            {t("notifications.form.authType")}
            <select
              value={draft.authType}
              disabled={busy}
              onChange={(event) =>
                onChange({ authType: event.target.value as WebhookAuthType })
              }
            >
              {WEBHOOK_AUTH_TYPES.map((type) => (
                <option key={type} value={type}>
                  {WEBHOOK_AUTH_LABELS[type]}
                </option>
              ))}
            </select>
          </label>
          {draft.authType === "header" && (
            <label className="provider-form-row">
              {t("notifications.form.headerName")}
              <input
                type="text"
                autoComplete="off"
                value={draft.headerName}
                disabled={busy}
                aria-invalid={errors?.header_name ? "true" : undefined}
                onChange={(event) => onChange({ headerName: event.target.value })}
              />
              {errors?.header_name && (
                <span className="provider-error" role="alert">
                  {errors.header_name}
                </span>
              )}
            </label>
          )}
        </div>
        <div className="notification-settings-secret-row">
          <label className="provider-form-row">
            {t("notifications.form.secret")}
            <input
              type="password"
              autoComplete="off"
              value={draft.secret}
              disabled={busy}
              onChange={(event) => onChange({ secret: event.target.value })}
            />
          </label>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || !view.has_secret || clearSecret}
            onClick={onClearSecret}
          >
            {t("notifications.form.clearSecret")}
          </Button>
        </div>
      </div>
      <div className="provider-actions">
        <Button type="submit" size="sm" variant="primary" disabled={busy}>
          {t("notifications.form.save")}
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={onTest}>
          {t("notifications.form.testSend")}
        </Button>
      </div>
      <ChannelTestOutput result={testResult} error={testError} />
    </form>
  );
}

function MqttChannelCard({
  view,
  draft,
  errors,
  clearSecret,
  busy,
  testResult,
  testError,
  onChange,
  onClearSecret,
  onSave,
  onTest,
}: {
  readonly view: MqttChannelView;
  readonly draft: MqttChannelDraft;
  readonly errors?: FieldErrors;
  readonly clearSecret: boolean;
  readonly busy: boolean;
  readonly testResult?: ChannelTestResult;
  readonly testError?: string;
  readonly onChange: (patch: Partial<MqttChannelDraft>) => void;
  readonly onClearSecret: () => void;
  readonly onSave: () => void;
  readonly onTest: () => void;
}) {
  const { t } = useI18n();
  return (
    <form
      className="notification-settings-channel-card"
      aria-label={CHANNEL_LABELS.mqtt}
      onSubmit={(event) => {
        event.preventDefault();
        onSave();
      }}
    >
      <header className="provider-card-header">
        <h3>{CHANNEL_LABELS.mqtt}</h3>
        <ChannelBadges configured={view.configured} hasSecret={view.has_password} />
      </header>
      <div className="provider-form">
        <div className="provider-checkboxes">
          <label>
            <input
              type="checkbox"
              checked={draft.enabled}
              disabled={busy}
              onChange={(event) => onChange({ enabled: event.target.checked })}
            />
            {t("notifications.form.enabled")}
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.tls}
              disabled={busy}
              onChange={(event) => onChange({ tls: event.target.checked })}
            />
            TLS
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.retain}
              disabled={busy}
              onChange={(event) => onChange({ retain: event.target.checked })}
            />
            {t("notifications.form.retain")}
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.includeSummary}
              disabled={busy}
              onChange={(event) => onChange({ includeSummary: event.target.checked })}
            />
            {t("notifications.form.includeSummary")}
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.allowPrivateNetwork}
              disabled={busy}
              onChange={(event) => onChange({ allowPrivateNetwork: event.target.checked })}
            />
            {t("notifications.form.allowPrivateNetwork")}
          </label>
        </div>
        <div className="provider-form-grid">
          <label className="provider-form-row">
            {t("notifications.form.host")}
            <input
              type="text"
              autoComplete="off"
              value={draft.host}
              disabled={busy}
              aria-invalid={errors?.host ? "true" : undefined}
              onChange={(event) => onChange({ host: event.target.value })}
            />
            {errors?.host && (
              <span className="provider-error" role="alert">
                {errors.host}
              </span>
            )}
          </label>
          <label className="provider-form-row">
            {t("notifications.form.port")}
            <input
              type="number"
              min={1}
              max={65535}
              step={1}
              value={draft.port}
              disabled={busy}
              aria-invalid={errors?.port ? "true" : undefined}
              onChange={(event) => onChange({ port: event.target.value })}
            />
            {errors?.port && (
              <span className="provider-error" role="alert">
                {errors.port}
              </span>
            )}
          </label>
          <label className="provider-form-row">
            {t("notifications.form.topic")}
            <input
              type="text"
              autoComplete="off"
              value={draft.topic}
              disabled={busy}
              aria-invalid={errors?.topic ? "true" : undefined}
              onChange={(event) => onChange({ topic: event.target.value })}
            />
            {errors?.topic && (
              <span className="provider-error" role="alert">
                {errors.topic}
              </span>
            )}
          </label>
          <label className="provider-form-row">
            QoS
            <select
              value={String(draft.qos)}
              disabled={busy}
              onChange={(event) => onChange({ qos: event.target.value === "1" ? 1 : 0 })}
            >
              <option value="0">0</option>
              <option value="1">1</option>
            </select>
          </label>
          <label className="provider-form-row">
            {t("notifications.form.clientId")}
            <input
              type="text"
              autoComplete="off"
              value={draft.clientId}
              disabled={busy}
              onChange={(event) => onChange({ clientId: event.target.value })}
            />
          </label>
          <label className="provider-form-row">
            {t("notifications.form.username")}
            <input
              type="text"
              autoComplete="off"
              value={draft.username}
              disabled={busy}
              onChange={(event) => onChange({ username: event.target.value })}
            />
          </label>
        </div>
        <div className="notification-settings-secret-row">
          <label className="provider-form-row">
            {t("notifications.form.password")}
            <input
              type="password"
              autoComplete="off"
              value={draft.password}
              disabled={busy}
              onChange={(event) => onChange({ password: event.target.value })}
            />
          </label>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy || !view.has_password || clearSecret}
            onClick={onClearSecret}
          >
            {t("notifications.form.clearSecret")}
          </Button>
        </div>
      </div>
      <div className="provider-actions">
        <Button type="submit" size="sm" variant="primary" disabled={busy}>
          {t("notifications.form.save")}
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={onTest}>
          {t("notifications.form.testSend")}
        </Button>
      </div>
      <ChannelTestOutput result={testResult} error={testError} />
    </form>
  );
}

export function NotificationSettings() {
  const { t } = useI18n();
  const [data, setData] = useState<NotificationChannelsView | null>(null);
  const [drafts, setDrafts] = useState<ChannelDraftMap | null>(null);
  const [routingDraft, setRoutingDraft] = useState<RoutingDraft>(() =>
    routingDraftFrom(defaultRouting()),
  );
  const [matrix, setMatrix] = useState<RoutingMatrix>(() =>
    routingMatrixFrom(defaultRouting()),
  );
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [denied, setDenied] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [feedback, setFeedback] = useState("");
  const [actionError, setActionError] = useState("");
  const [routingErrors, setRoutingErrors] = useState<FieldErrors>({});
  const [channelErrors, setChannelErrors] = useState<
    Partial<Record<ChannelKind, FieldErrors>>
  >({});
  const [clearSecrets, setClearSecrets] = useState<Record<ChannelKind, boolean>>({
    smtp: false,
    webhook: false,
    mqtt: false,
  });
  const [testResults, setTestResults] = useState<
    Partial<Record<ChannelKind, ChannelTestResult>>
  >({});
  const [testErrors, setTestErrors] = useState<Partial<Record<ChannelKind, string>>>({});
  const [allowlistInput, setAllowlistInput] = useState("");
  const [allowlistError, setAllowlistError] = useState("");

  const load = useCallback(async (signal: AbortSignal) => {
    setLoading(true);
    try {
      const result = await readNotificationChannels(signal);
      if (signal.aborted) return;
      setData(result);
      setDrafts(channelDraftsFrom(result.channels));
      setRoutingDraft(routingDraftFrom(result.routing));
      setMatrix(routingMatrixFrom(result.routing));
      setClearSecrets({ smtp: false, webhook: false, mqtt: false });
      setChannelErrors({});
      setRoutingErrors({});
      setTestResults({});
      setTestErrors({});
      setAllowlistError("");
      setActionError("");
      setFeedback("");
      setError("");
      setDenied(false);
    } catch (reason) {
      if (signal.aborted) return;
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError(t("notifications.authRequired"));
        setData(null);
        setDrafts(null);
        return;
      }
      setError(errorMessage(reason, t));
      setData(null);
      setDrafts(null);
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load, reloadNonce]);

  function resetFeedback() {
    setFeedback("");
    setActionError("");
  }

  function updateSmtp(patch: Partial<SmtpChannelDraft>) {
    setDrafts((prev) => (prev ? { ...prev, smtp: { ...prev.smtp, ...patch } } : prev));
    if (patch.password !== undefined) {
      setClearSecrets((prev) => ({ ...prev, smtp: false }));
    }
    setChannelErrors((prev) => ({ ...prev, smtp: undefined }));
    setTestResults((prev) => ({ ...prev, smtp: undefined }));
    setTestErrors((prev) => ({ ...prev, smtp: undefined }));
    resetFeedback();
  }

  function updateWebhook(patch: Partial<WebhookChannelDraft>) {
    setDrafts((prev) =>
      prev ? { ...prev, webhook: { ...prev.webhook, ...patch } } : prev,
    );
    if (patch.secret !== undefined) {
      setClearSecrets((prev) => ({ ...prev, webhook: false }));
    }
    setChannelErrors((prev) => ({ ...prev, webhook: undefined }));
    setTestResults((prev) => ({ ...prev, webhook: undefined }));
    setTestErrors((prev) => ({ ...prev, webhook: undefined }));
    resetFeedback();
  }

  function updateMqtt(patch: Partial<MqttChannelDraft>) {
    setDrafts((prev) => (prev ? { ...prev, mqtt: { ...prev.mqtt, ...patch } } : prev));
    if (patch.password !== undefined) {
      setClearSecrets((prev) => ({ ...prev, mqtt: false }));
    }
    setChannelErrors((prev) => ({ ...prev, mqtt: undefined }));
    setTestResults((prev) => ({ ...prev, mqtt: undefined }));
    setTestErrors((prev) => ({ ...prev, mqtt: undefined }));
    resetFeedback();
  }

  function clearSmtpSecret() {
    setDrafts((prev) =>
      prev ? { ...prev, smtp: { ...prev.smtp, password: "" } } : prev,
    );
    setClearSecrets((prev) => ({ ...prev, smtp: true }));
    setChannelErrors((prev) => ({ ...prev, smtp: undefined }));
    setTestResults((prev) => ({ ...prev, smtp: undefined }));
    setTestErrors((prev) => ({ ...prev, smtp: undefined }));
    resetFeedback();
  }

  function clearWebhookSecret() {
    setDrafts((prev) =>
      prev ? { ...prev, webhook: { ...prev.webhook, secret: "" } } : prev,
    );
    setClearSecrets((prev) => ({ ...prev, webhook: true }));
    setChannelErrors((prev) => ({ ...prev, webhook: undefined }));
    setTestResults((prev) => ({ ...prev, webhook: undefined }));
    setTestErrors((prev) => ({ ...prev, webhook: undefined }));
    resetFeedback();
  }

  function clearMqttSecret() {
    setDrafts((prev) =>
      prev ? { ...prev, mqtt: { ...prev.mqtt, password: "" } } : prev,
    );
    setClearSecrets((prev) => ({ ...prev, mqtt: true }));
    setChannelErrors((prev) => ({ ...prev, mqtt: undefined }));
    setTestResults((prev) => ({ ...prev, mqtt: undefined }));
    setTestErrors((prev) => ({ ...prev, mqtt: undefined }));
    resetFeedback();
  }

  async function saveChannel(kind: ChannelKind) {
    if (!data || !drafts) return;
    const result = buildChannelUpdate(
      data.channels[kind],
      drafts[kind],
      clearSecrets[kind],
    );
    if (!result.ok) {
      setChannelErrors((prev) => ({ ...prev, [kind]: result.errors }));
      setFeedback("");
      setActionError("");
      return;
    }
    setChannelErrors((prev) => ({ ...prev, [kind]: undefined }));
    setBusy(`channel:${kind}`);
    resetFeedback();
    try {
      const saved = await saveNotificationChannel(kind, result.payload);
      setData((prev) => {
        if (!prev) return prev;
        const channels = { ...prev.channels };
        if (saved.kind === "smtp") channels.smtp = saved;
        else if (saved.kind === "webhook") channels.webhook = saved;
        else channels.mqtt = saved;
        return { ...prev, channels };
      });
      setDrafts((prev) => (prev ? updateChannelDraftFromView(prev, saved) : prev));
      setClearSecrets((prev) => ({ ...prev, [kind]: false }));
      setTestResults((prev) => ({ ...prev, [kind]: undefined }));
      setTestErrors((prev) => ({ ...prev, [kind]: undefined }));
      setFeedback(
        t("notifications.channelSaved", { channel: CHANNEL_LABELS[kind] }),
      );
    } catch (reason) {
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError(t("notifications.authRequired"));
        return;
      }
      setActionError(errorMessage(reason, t));
    } finally {
      setBusy(null);
    }
  }

  async function testChannel(kind: ChannelKind) {
    setBusy(`test:${kind}`);
    resetFeedback();
    setTestErrors((prev) => ({ ...prev, [kind]: undefined }));
    try {
      const result = await testNotificationChannel(kind);
      setTestResults((prev) => ({ ...prev, [kind]: result }));
    } catch (reason) {
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError(t("notifications.authRequired"));
        return;
      }
      setTestErrors((prev) => ({ ...prev, [kind]: errorMessage(reason, t) }));
    } finally {
      setBusy(null);
    }
  }

  function updateRoutingField(field: RoutingField, value: string) {
    setRoutingDraft((prev) => ({ ...prev, [field]: value }));
    setRoutingErrors((prev) => {
      const next = { ...prev };
      delete next[field];
      if (field === "base_delay_seconds" || field === "max_delay_seconds") {
        delete next.max_delay_seconds;
      }
      return next;
    });
    resetFeedback();
  }

  function toggleMatrix(
    mode: "direct" | "fallback",
    severity: Severity,
    channel: ChannelKind,
    enabled: boolean,
  ) {
    setMatrix((prev) => withRoutingChannel(prev, mode, severity, channel, enabled));
    resetFeedback();
  }

  async function saveRouting(source: "policy" | "matrix") {
    if (!data) return;
    const result = buildRouting(routingDraft, matrix);
    if (!result.ok) {
      setRoutingErrors(result.errors);
      setFeedback("");
      setActionError("");
      return;
    }
    setRoutingErrors({});
    setBusy("routing");
    resetFeedback();
    try {
      const saved = await saveNotificationRouting({
        expected_version: data.routing_version,
        routing: result.routing,
      });
      setData((prev) =>
        prev
          ? { ...prev, routing: saved.routing, routing_version: saved.version }
          : prev,
      );
      setRoutingDraft(routingDraftFrom(saved.routing));
      setMatrix(routingMatrixFrom(saved.routing));
      setFeedback(
        source === "policy"
          ? t("notifications.policySaved")
          : t("notifications.routingSaved"),
      );
    } catch (reason) {
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError(t("notifications.authRequired"));
        return;
      }
      setActionError(errorMessage(reason, t));
    } finally {
      setBusy(null);
    }
  }

  async function addAllowlist(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const address = normalizeAllowlistAddress(allowlistInput);
    if (address === "") {
      setAllowlistError(t("notifications.allowlistEmailRequired"));
      return;
    }
    setAllowlistError("");
    setBusy("allowlist:add");
    resetFeedback();
    try {
      const result = await addMailAllowlist(address);
      setData((prev) =>
        prev
          ? {
              ...prev,
              allowlist: result.addresses,
              allowlist_empty: allowlistEmpty(result.addresses),
            }
          : prev,
      );
      setAllowlistInput("");
      setFeedback(t("notifications.allowlistAdded"));
    } catch (reason) {
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError(t("notifications.authRequired"));
        return;
      }
      setAllowlistError(errorMessage(reason, t));
    } finally {
      setBusy(null);
    }
  }

  async function removeAllowlist(address: string) {
    setAllowlistError("");
    setBusy(`allowlist:remove:${address}`);
    resetFeedback();
    try {
      const result = await removeMailAllowlist(address);
      setData((prev) =>
        prev
          ? {
              ...prev,
              allowlist: result.addresses,
              allowlist_empty: allowlistEmpty(result.addresses),
            }
          : prev,
      );
      setFeedback(t("notifications.allowlistRemoved"));
    } catch (reason) {
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError(t("notifications.authRequired"));
        return;
      }
      setAllowlistError(errorMessage(reason, t));
    } finally {
      setBusy(null);
    }
  }

  const asyncState: NotificationSettingsAsyncState = loading
    ? "loading"
    : denied
      ? "denied"
      : error
        ? "error"
        : data && drafts
          ? "ready"
          : "loading";

  function changeAllowlistInput(value: string) {
    setAllowlistInput(value);
    setAllowlistError("");
  }

  return (
    <NotificationSettingsView
      asyncState={asyncState}
      error={error}
      data={data}
      drafts={drafts}
      routingDraft={routingDraft}
      matrix={matrix}
      busy={busy}
      feedback={feedback}
      actionError={actionError}
      routingErrors={routingErrors}
      channelErrors={channelErrors}
      clearSecrets={clearSecrets}
      testResults={testResults}
      testErrors={testErrors}
      allowlistInput={allowlistInput}
      allowlistError={allowlistError}
      onRetry={() => setReloadNonce((value) => value + 1)}
      onSaveRouting={(source) => void saveRouting(source)}
      onRoutingFieldChange={updateRoutingField}
      onToggleMatrix={toggleMatrix}
      onSmtpChange={updateSmtp}
      onWebhookChange={updateWebhook}
      onMqttChange={updateMqtt}
      onClearSmtpSecret={clearSmtpSecret}
      onClearWebhookSecret={clearWebhookSecret}
      onClearMqttSecret={clearMqttSecret}
      onSaveChannel={(kind) => void saveChannel(kind)}
      onTestChannel={(kind) => void testChannel(kind)}
      onAllowlistInputChange={changeAllowlistInput}
      onAddAllowlist={(event) => void addAllowlist(event)}
      onRemoveAllowlist={(address) => void removeAllowlist(address)}
    />
  );
}

export type NotificationSettingsAsyncState = "loading" | "denied" | "error" | "ready";

export interface NotificationSettingsViewProps {
  readonly asyncState: NotificationSettingsAsyncState;
  readonly error: string;
  readonly data: NotificationChannelsView | null;
  readonly drafts: ChannelDraftMap | null;
  readonly routingDraft: RoutingDraft;
  readonly matrix: RoutingMatrix;
  readonly busy: string | null;
  readonly feedback: string;
  readonly actionError: string;
  readonly routingErrors: FieldErrors;
  readonly channelErrors: Partial<Record<ChannelKind, FieldErrors>>;
  readonly clearSecrets: Record<ChannelKind, boolean>;
  readonly testResults: Partial<Record<ChannelKind, ChannelTestResult>>;
  readonly testErrors: Partial<Record<ChannelKind, string>>;
  readonly allowlistInput: string;
  readonly allowlistError: string;
  readonly onRetry: () => void;
  readonly onSaveRouting: (source: "policy" | "matrix") => void;
  readonly onRoutingFieldChange: (field: RoutingField, value: string) => void;
  readonly onToggleMatrix: (
    mode: "direct" | "fallback",
    severity: Severity,
    channel: ChannelKind,
    enabled: boolean,
  ) => void;
  readonly onSmtpChange: (patch: Partial<SmtpChannelDraft>) => void;
  readonly onWebhookChange: (patch: Partial<WebhookChannelDraft>) => void;
  readonly onMqttChange: (patch: Partial<MqttChannelDraft>) => void;
  readonly onClearSmtpSecret: () => void;
  readonly onClearWebhookSecret: () => void;
  readonly onClearMqttSecret: () => void;
  readonly onSaveChannel: (kind: ChannelKind) => void;
  readonly onTestChannel: (kind: ChannelKind) => void;
  readonly onAllowlistInputChange: (value: string) => void;
  readonly onAddAllowlist: (event: FormEvent<HTMLFormElement>) => void;
  readonly onRemoveAllowlist: (address: string) => void;
}

export function NotificationSettingsView({
  asyncState,
  error,
  data,
  drafts,
  routingDraft,
  matrix,
  busy,
  feedback,
  actionError,
  routingErrors,
  channelErrors,
  clearSecrets,
  testResults,
  testErrors,
  allowlistInput,
  allowlistError,
  onRetry,
  onSaveRouting,
  onRoutingFieldChange,
  onToggleMatrix,
  onSmtpChange,
  onWebhookChange,
  onMqttChange,
  onClearSmtpSecret,
  onClearWebhookSecret,
  onClearMqttSecret,
  onSaveChannel,
  onTestChannel,
  onAllowlistInputChange,
  onAddAllowlist,
  onRemoveAllowlist,
}: NotificationSettingsViewProps) {
  const { t } = useI18n();
  const idPrefix = useId();
  const loading = asyncState === "loading";
  const denied = asyncState === "denied";

  return (
    <div className="notification-settings" data-async-state={asyncState}>
      <section
        className="ui-card notification-settings-section"
        aria-labelledby="notification-push-heading"
      >
        <h2 id="notification-push-heading">{t("notifications.pageTitle")}</h2>
        <PushSubscriptionsSection />
      </section>
      {loading && (
        <div className="state-box" role="status">
          <p>{t("notifications.loading")}</p>
        </div>
      )}
      {!loading && denied && (
        <div className="state-box state-box-denied" role="alert">
          <p>{t("notifications.authRequired")}</p>
          <Button size="sm" onClick={() => navigateTo("/login")}>
            {t("notifications.login")}
          </Button>
        </div>
      )}
      {!loading && !denied && error && (
        <div className="state-box state-box-error" role="alert">
          <p>{t("notifications.loadError")}</p>
          <p className="pwa-note">{error}</p>
          <Button size="sm" onClick={onRetry}>
            {t("notifications.retry")}
          </Button>
        </div>
      )}
      {asyncState === "ready" && data && drafts && (
        <>
          {feedback && (
            <p className="provider-notice" role="status" aria-live="polite">
              {feedback}
            </p>
          )}
          {actionError && (
            <p className="notice" role="alert" aria-live="assertive">
              {actionError}
            </p>
          )}

          <section
            className="ui-card notification-settings-section"
            aria-labelledby="notification-policy-heading"
          >
            <h2 id="notification-policy-heading">{t("notifications.policyTitle")}</h2>
            <form
              className="notification-settings-form"
              onSubmit={(event) => {
                event.preventDefault();
                onSaveRouting("policy");
              }}
            >
              <div className="settings-form-grid notification-settings-policy-grid">
                {ROUTING_FIELDS.map((field) => {
                  const rule = ROUTING_FIELD_RULES[field];
                  const fieldError = routingErrors[field];
                  const errorId = `${idPrefix}-${field}-error`;
                  return (
                    <label key={field} className="notification-settings-field">
                      {rule.label}
                      <input
                        type="number"
                        inputMode={rule.integer ? "numeric" : "decimal"}
                        min={rule.min}
                        max={rule.max}
                        step={rule.integer ? 1 : 0.05}
                        value={routingDraft[field]}
                        disabled={busy !== null}
                        aria-invalid={fieldError ? "true" : undefined}
                        aria-describedby={fieldError ? errorId : undefined}
                        onChange={(event) =>
                          onRoutingFieldChange(field, event.target.value)
                        }
                      />
                      {fieldError && (
                        <span id={errorId} className="provider-error" role="alert">
                          {fieldError}
                        </span>
                      )}
                    </label>
                  );
                })}
              </div>
              <div className="provider-actions">
                <Button
                  type="submit"
                  size="sm"
                  variant="primary"
                  disabled={busy !== null}
                >
                  {t("notifications.form.save")}
                </Button>
              </div>
            </form>
          </section>

          <section
            className="ui-card notification-settings-section"
            aria-labelledby="notification-channels-heading"
          >
            <h2 id="notification-channels-heading">{t("notifications.channelsTitle")}</h2>
            <div className="notification-settings-channel-grid">
              <SmtpChannelCard
                view={data.channels.smtp}
                draft={drafts.smtp}
                errors={channelErrors.smtp}
                clearSecret={clearSecrets.smtp}
                busy={busy !== null}
                testResult={testResults.smtp}
                testError={testErrors.smtp}
                onChange={onSmtpChange}
                onClearSecret={onClearSmtpSecret}
                onSave={() => onSaveChannel("smtp")}
                onTest={() => onTestChannel("smtp")}
              />
              <WebhookChannelCard
                view={data.channels.webhook}
                draft={drafts.webhook}
                errors={channelErrors.webhook}
                clearSecret={clearSecrets.webhook}
                busy={busy !== null}
                testResult={testResults.webhook}
                testError={testErrors.webhook}
                onChange={onWebhookChange}
                onClearSecret={onClearWebhookSecret}
                onSave={() => onSaveChannel("webhook")}
                onTest={() => onTestChannel("webhook")}
              />
              <MqttChannelCard
                view={data.channels.mqtt}
                draft={drafts.mqtt}
                errors={channelErrors.mqtt}
                clearSecret={clearSecrets.mqtt}
                busy={busy !== null}
                testResult={testResults.mqtt}
                testError={testErrors.mqtt}
                onChange={onMqttChange}
                onClearSecret={onClearMqttSecret}
                onSave={() => onSaveChannel("mqtt")}
                onTest={() => onTestChannel("mqtt")}
              />
            </div>
          </section>

          <section
            className="ui-card notification-settings-section"
            aria-labelledby="notification-routing-heading"
          >
            <h2 id="notification-routing-heading">{t("notifications.routingTitle")}</h2>
            <form
              className="notification-settings-form"
              onSubmit={(event) => {
                event.preventDefault();
                onSaveRouting("matrix");
              }}
            >
              <div className="notification-settings-matrix-wrap">
                <table className="notification-settings-matrix">
                  <thead>
                    <tr>
                      <th scope="col" rowSpan={2}>
                        {t("notifications.matrix.severity")}
                      </th>
                      <th scope="colgroup" colSpan={CHANNEL_KINDS.length}>
                        {t("notifications.matrix.direct")}
                      </th>
                      <th scope="colgroup" colSpan={CHANNEL_KINDS.length}>
                        {t("notifications.matrix.fallback")}
                      </th>
                    </tr>
                    <tr>
                      {CHANNEL_KINDS.map((channel) => (
                        <th key={`direct-${channel}`} scope="col">
                          {CHANNEL_LABELS[channel]}
                        </th>
                      ))}
                      {CHANNEL_KINDS.map((channel) => (
                        <th key={`fallback-${channel}`} scope="col">
                          {CHANNEL_LABELS[channel]}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {SEVERITIES.map((severity) => (
                      <tr key={severity}>
                        <th scope="row">{severity}</th>
                        {CHANNEL_KINDS.map((channel) => (
                          <td key={`direct-${channel}`}>
                            <input
                              type="checkbox"
                              checked={matrix.direct[severity].includes(channel)}
                              aria-label={t("notifications.matrix.directAria", {
                                severity,
                                channel: CHANNEL_LABELS[channel],
                              })}
                              disabled={busy !== null}
                              onChange={(event) =>
                                onToggleMatrix(
                                  "direct",
                                  severity,
                                  channel,
                                  event.target.checked,
                                )
                              }
                            />
                          </td>
                        ))}
                        {CHANNEL_KINDS.map((channel) => (
                          <td key={`fallback-${channel}`}>
                            <input
                              type="checkbox"
                              checked={matrix.fallback[severity].includes(channel)}
                              aria-label={t("notifications.matrix.fallbackAria", {
                                severity,
                                channel: CHANNEL_LABELS[channel],
                              })}
                              disabled={busy !== null}
                              onChange={(event) =>
                                onToggleMatrix(
                                  "fallback",
                                  severity,
                                  channel,
                                  event.target.checked,
                                )
                              }
                            />
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="provider-actions">
                <Button
                  type="submit"
                  size="sm"
                  variant="primary"
                  disabled={busy !== null}
                >
                  {t("notifications.form.save")}
                </Button>
              </div>
            </form>
          </section>

          <section
            className="ui-card notification-settings-section"
            aria-labelledby="notification-allowlist-heading"
          >
            <h2 id="notification-allowlist-heading">
              {t("notifications.allowlistTitle")}
            </h2>
            {(data.allowlist_empty || data.allowlist.length === 0) && (
              <p className="notification-settings-warning" role="alert">
                {t("notifications.allowlistEmptyWarning")}
              </p>
            )}
            {data.allowlist.length > 0 && (
              <ul className="notification-settings-allowlist">
                {data.allowlist.map((address) => (
                  <li key={address}>
                    <span>{address}</span>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy !== null}
                      aria-label={t("notifications.allowlistRemoveAria", { address })}
                      onClick={() => onRemoveAllowlist(address)}
                    >
                      {t("notifications.allowlistRemove")}
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            <form
              className="notification-settings-allowlist-form"
              onSubmit={onAddAllowlist}
            >
              <label className="notification-settings-field">
                {t("notifications.allowlistEmailLabel")}
                <input
                  type="email"
                  autoComplete="off"
                  value={allowlistInput}
                  disabled={busy !== null}
                  onChange={(event) => onAllowlistInputChange(event.target.value)}
                />
              </label>
              <Button
                type="submit"
                size="sm"
                variant="primary"
                disabled={busy !== null}
              >
                {t("notifications.allowlistAdd")}
              </Button>
            </form>
            {allowlistError && (
              <p className="provider-error" role="alert">
                {allowlistError}
              </p>
            )}
          </section>
        </>
      )}
    </div>
  );
}
