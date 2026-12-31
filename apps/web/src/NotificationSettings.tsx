import { useCallback, useEffect, useId, useState } from "react";
import type { FormEvent } from "react";
import { ChatRequestError } from "./chat.ts";
import { navigateTo } from "./navigation.ts";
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

function isAuthDenied(reason: unknown): boolean {
  return reason instanceof ChatRequestError && (reason.status === 401 || reason.status === 403);
}

function ChannelBadges({
  configured,
  hasSecret,
}: {
  readonly configured: boolean;
  readonly hasSecret: boolean;
}) {
  return (
    <div className="provider-badges">
      <Badge tone={configured ? "success" : "neutral"}>
        {configured ? "설정됨" : "미설정"}
      </Badge>
      {hasSecret && <Badge tone="info">비밀값 저장됨</Badge>}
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
            사용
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
            요약 포함
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.allowPrivateNetwork}
              disabled={busy}
              onChange={(event) => onChange({ allowPrivateNetwork: event.target.checked })}
            />
            사설 네트워크 허용
          </label>
        </div>
        <div className="provider-form-grid">
          <label className="provider-form-row">
            호스트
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
            포트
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
            사용자 이름
            <input
              type="text"
              autoComplete="off"
              value={draft.username}
              disabled={busy}
              onChange={(event) => onChange({ username: event.target.value })}
            />
          </label>
          <label className="provider-form-row">
            보낸 주소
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
            비밀번호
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
            비밀값 지우기
          </Button>
        </div>
      </div>
      <div className="provider-actions">
        <Button type="submit" size="sm" variant="primary" disabled={busy}>
          저장
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={onTest}>
          테스트 발송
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
            사용
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.includeSummary}
              disabled={busy}
              onChange={(event) => onChange({ includeSummary: event.target.checked })}
            />
            요약 포함
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.allowPrivateNetwork}
              disabled={busy}
              onChange={(event) => onChange({ allowPrivateNetwork: event.target.checked })}
            />
            사설 네트워크 허용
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
            인증 방식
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
              헤더 이름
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
            비밀값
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
            비밀값 지우기
          </Button>
        </div>
      </div>
      <div className="provider-actions">
        <Button type="submit" size="sm" variant="primary" disabled={busy}>
          저장
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={onTest}>
          테스트 발송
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
            사용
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
            유지
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.includeSummary}
              disabled={busy}
              onChange={(event) => onChange({ includeSummary: event.target.checked })}
            />
            요약 포함
          </label>
          <label>
            <input
              type="checkbox"
              checked={draft.allowPrivateNetwork}
              disabled={busy}
              onChange={(event) => onChange({ allowPrivateNetwork: event.target.checked })}
            />
            사설 네트워크 허용
          </label>
        </div>
        <div className="provider-form-grid">
          <label className="provider-form-row">
            호스트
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
            포트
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
            토픽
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
            클라이언트 ID
            <input
              type="text"
              autoComplete="off"
              value={draft.clientId}
              disabled={busy}
              onChange={(event) => onChange({ clientId: event.target.value })}
            />
          </label>
          <label className="provider-form-row">
            사용자 이름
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
            비밀번호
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
            비밀값 지우기
          </Button>
        </div>
      </div>
      <div className="provider-actions">
        <Button type="submit" size="sm" variant="primary" disabled={busy}>
          저장
        </Button>
        <Button size="sm" variant="secondary" disabled={busy} onClick={onTest}>
          테스트 발송
        </Button>
      </div>
      <ChannelTestOutput result={testResult} error={testError} />
    </form>
  );
}

export function NotificationSettings() {
  const idPrefix = useId();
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
        setError("로그인이 필요합니다.");
        setData(null);
        setDrafts(null);
        return;
      }
      setError(describeError(reason));
      setData(null);
      setDrafts(null);
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, []);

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
      setFeedback(`${CHANNEL_LABELS[kind]} 채널을 저장했습니다.`);
    } catch (reason) {
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError("로그인이 필요합니다.");
        return;
      }
      setActionError(describeError(reason));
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
        setError("로그인이 필요합니다.");
        return;
      }
      setTestErrors((prev) => ({ ...prev, [kind]: describeError(reason) }));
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
        source === "policy" ? "알림 정책을 저장했습니다." : "등급별 전달을 저장했습니다.",
      );
    } catch (reason) {
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError("로그인이 필요합니다.");
        return;
      }
      setActionError(describeError(reason));
    } finally {
      setBusy(null);
    }
  }

  async function addAllowlist(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const address = normalizeAllowlistAddress(allowlistInput);
    if (address === "") {
      setAllowlistError("이메일 주소를 입력해 주세요.");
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
      setFeedback("화이트리스트에 주소를 추가했습니다.");
    } catch (reason) {
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError("로그인이 필요합니다.");
        return;
      }
      setAllowlistError(describeError(reason));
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
      setFeedback("화이트리스트에서 주소를 삭제했습니다.");
    } catch (reason) {
      if (isAuthDenied(reason)) {
        setDenied(true);
        setError("로그인이 필요합니다.");
        return;
      }
      setAllowlistError(describeError(reason));
    } finally {
      setBusy(null);
    }
  }

  const asyncState = loading
    ? "loading"
    : denied
      ? "denied"
      : error
        ? "error"
        : data && drafts
          ? "ready"
          : "loading";

  return (
    <div className="notification-settings" data-async-state={asyncState}>
      <section
        className="ui-card notification-settings-section"
        aria-labelledby="notification-push-heading"
      >
        <h2 id="notification-push-heading">알림 및 Web Push</h2>
        <PushSubscriptionsSection />
      </section>
      {loading && (
        <div className="state-box" role="status">
          <p>알림 설정을 불러오는 중입니다.</p>
        </div>
      )}
      {!loading && denied && (
        <div className="state-box state-box-denied" role="alert">
          <p>로그인이 필요합니다.</p>
          <Button size="sm" onClick={() => navigateTo("/login")}>
            로그인
          </Button>
        </div>
      )}
      {!loading && !denied && error && (
        <div className="state-box state-box-error" role="alert">
          <p>알림 설정을 불러오지 못했습니다.</p>
          <p className="pwa-note">{error}</p>
          <Button size="sm" onClick={() => setReloadNonce((value) => value + 1)}>
            다시 시도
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
            <h2 id="notification-policy-heading">알림 정책</h2>
            <form
              className="notification-settings-form"
              onSubmit={(event) => {
                event.preventDefault();
                void saveRouting("policy");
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
                          updateRoutingField(field, event.target.value)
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
                  저장
                </Button>
              </div>
            </form>
          </section>

          <section
            className="ui-card notification-settings-section"
            aria-labelledby="notification-channels-heading"
          >
            <h2 id="notification-channels-heading">채널</h2>
            <div className="notification-settings-channel-grid">
              <SmtpChannelCard
                view={data.channels.smtp}
                draft={drafts.smtp}
                errors={channelErrors.smtp}
                clearSecret={clearSecrets.smtp}
                busy={busy !== null}
                testResult={testResults.smtp}
                testError={testErrors.smtp}
                onChange={updateSmtp}
                onClearSecret={clearSmtpSecret}
                onSave={() => void saveChannel("smtp")}
                onTest={() => void testChannel("smtp")}
              />
              <WebhookChannelCard
                view={data.channels.webhook}
                draft={drafts.webhook}
                errors={channelErrors.webhook}
                clearSecret={clearSecrets.webhook}
                busy={busy !== null}
                testResult={testResults.webhook}
                testError={testErrors.webhook}
                onChange={updateWebhook}
                onClearSecret={clearWebhookSecret}
                onSave={() => void saveChannel("webhook")}
                onTest={() => void testChannel("webhook")}
              />
              <MqttChannelCard
                view={data.channels.mqtt}
                draft={drafts.mqtt}
                errors={channelErrors.mqtt}
                clearSecret={clearSecrets.mqtt}
                busy={busy !== null}
                testResult={testResults.mqtt}
                testError={testErrors.mqtt}
                onChange={updateMqtt}
                onClearSecret={clearMqttSecret}
                onSave={() => void saveChannel("mqtt")}
                onTest={() => void testChannel("mqtt")}
              />
            </div>
          </section>

          <section
            className="ui-card notification-settings-section"
            aria-labelledby="notification-routing-heading"
          >
            <h2 id="notification-routing-heading">등급별 전달</h2>
            <form
              className="notification-settings-form"
              onSubmit={(event) => {
                event.preventDefault();
                void saveRouting("matrix");
              }}
            >
              <div className="notification-settings-matrix-wrap">
                <table className="notification-settings-matrix">
                  <thead>
                    <tr>
                      <th scope="col" rowSpan={2}>
                        등급
                      </th>
                      <th scope="colgroup" colSpan={CHANNEL_KINDS.length}>
                        직접
                      </th>
                      <th scope="colgroup" colSpan={CHANNEL_KINDS.length}>
                        대체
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
                              aria-label={`${severity} 직접 ${CHANNEL_LABELS[channel]}`}
                              disabled={busy !== null}
                              onChange={(event) =>
                                toggleMatrix(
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
                              aria-label={`${severity} 대체 ${CHANNEL_LABELS[channel]}`}
                              disabled={busy !== null}
                              onChange={(event) =>
                                toggleMatrix(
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
                  저장
                </Button>
              </div>
            </form>
          </section>

          <section
            className="ui-card notification-settings-section"
            aria-labelledby="notification-allowlist-heading"
          >
            <h2 id="notification-allowlist-heading">수신자 화이트리스트</h2>
            {(data.allowlist_empty || data.allowlist.length === 0) && (
              <p className="notification-settings-warning" role="alert">
                화이트리스트가 비어 있어 메일을 보낼 수 없습니다.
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
                      aria-label={`${address} 삭제`}
                      onClick={() => void removeAllowlist(address)}
                    >
                      삭제
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            <form
              className="notification-settings-allowlist-form"
              onSubmit={(event) => void addAllowlist(event)}
            >
              <label className="notification-settings-field">
                이메일 주소
                <input
                  type="email"
                  autoComplete="off"
                  value={allowlistInput}
                  disabled={busy !== null}
                  onChange={(event) => {
                    setAllowlistInput(event.target.value);
                    setAllowlistError("");
                  }}
                />
              </label>
              <Button
                type="submit"
                size="sm"
                variant="primary"
                disabled={busy !== null}
              >
                주소 추가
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
