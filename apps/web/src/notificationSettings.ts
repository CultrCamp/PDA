// Pure notification channel, routing, and allowlist helpers shared by UI and tests.

import { t } from "./i18n/store.ts";

export type Severity = "CRITICAL" | "HIGH" | "NORMAL" | "LOW" | "SILENT";
export type ChannelKind = "smtp" | "webhook" | "mqtt";
export type WebhookAuthType = "none" | "bearer" | "header";
export type ChannelTestStatus = "sent" | "failed" | "timeout" | "rejected" | "unknown";

export const SEVERITIES: readonly Severity[] = [
  "CRITICAL",
  "HIGH",
  "NORMAL",
  "LOW",
  "SILENT",
];

export const CHANNEL_KINDS: readonly ChannelKind[] = ["smtp", "webhook", "mqtt"];

export const CHANNEL_LABELS: Record<ChannelKind, string> = {
  get smtp() {
    return t("notifications.channel.smtp");
  },
  get webhook() {
    return t("notifications.channel.webhook");
  },
  get mqtt() {
    return t("notifications.channel.mqtt");
  },
};

export const WEBHOOK_AUTH_TYPES: readonly WebhookAuthType[] = ["none", "bearer", "header"];

export const WEBHOOK_AUTH_LABELS: Record<WebhookAuthType, string> = {
  get none() {
    return t("notifications.webhookAuth.none");
  },
  get bearer() {
    return t("notifications.webhookAuth.bearer");
  },
  get header() {
    return t("notifications.webhookAuth.header");
  },
};

export const TEST_STATUS_LABELS: Record<ChannelTestStatus, string> = {
  get sent() {
    return t("notifications.testStatus.sent");
  },
  get failed() {
    return t("notifications.testStatus.failed");
  },
  get timeout() {
    return t("notifications.testStatus.timeout");
  },
  get rejected() {
    return t("notifications.testStatus.rejected");
  },
  get unknown() {
    return t("notifications.testStatus.unknown");
  },
};

export type SmtpChannelView = {
  kind: "smtp";
  enabled: boolean;
  configured: boolean;
  host: string;
  port: number;
  tls: boolean;
  username: string | null;
  from_address: string | null;
  include_summary: boolean;
  allow_private_network: boolean;
  has_password: boolean;
  version: number;
  updated_at: string | null;
};

export type WebhookChannelView = {
  kind: "webhook";
  enabled: boolean;
  configured: boolean;
  url: string;
  auth_type: WebhookAuthType;
  header_name: string | null;
  include_summary: boolean;
  allow_private_network: boolean;
  has_secret: boolean;
  version: number;
  updated_at: string | null;
};

export type MqttChannelView = {
  kind: "mqtt";
  enabled: boolean;
  configured: boolean;
  host: string;
  port: number;
  tls: boolean;
  topic: string;
  qos: 0 | 1;
  retain: boolean;
  client_id: string | null;
  username: string | null;
  include_summary: boolean;
  allow_private_network: boolean;
  has_password: boolean;
  version: number;
  updated_at: string | null;
};

export type NotificationChannelView =
  | SmtpChannelView
  | WebhookChannelView
  | MqttChannelView;

export type NotificationRouting = {
  direct: Record<Severity, ChannelKind[]>;
  fallback: Record<Severity, ChannelKind[]>;
  timeout_seconds: number;
  max_attempts: number;
  base_delay_seconds: number;
  max_delay_seconds: number;
  expires_after_seconds: number;
  jitter_ratio: number;
};

export type NotificationChannelsView = {
  channels: {
    smtp: SmtpChannelView;
    webhook: WebhookChannelView;
    mqtt: MqttChannelView;
  };
  routing: NotificationRouting;
  routing_version: number;
  allowlist: string[];
  allowlist_empty: boolean;
};

export type SmtpChannelUpdate = {
  expected_version: number;
  enabled: boolean;
  host: string;
  port: number;
  tls: boolean;
  username: string | null;
  from_address: string | null;
  include_summary: boolean;
  allow_private_network: boolean;
  password?: string;
  clear_credentials?: boolean;
};

export type WebhookChannelUpdate = {
  expected_version: number;
  enabled: boolean;
  url: string;
  auth_type: WebhookAuthType;
  header_name: string | null;
  include_summary: boolean;
  allow_private_network: boolean;
  secret?: string;
  clear_secret?: boolean;
};

export type MqttChannelUpdate = {
  expected_version: number;
  enabled: boolean;
  host: string;
  port: number;
  tls: boolean;
  topic: string;
  qos: 0 | 1;
  retain: boolean;
  client_id: string | null;
  username: string | null;
  include_summary: boolean;
  allow_private_network: boolean;
  password?: string;
  clear_credentials?: boolean;
};

export type ChannelUpdatePayload =
  | SmtpChannelUpdate
  | WebhookChannelUpdate
  | MqttChannelUpdate;

export type SmtpChannelDraft = {
  enabled: boolean;
  host: string;
  port: string;
  tls: boolean;
  username: string;
  fromAddress: string;
  includeSummary: boolean;
  allowPrivateNetwork: boolean;
  password: string;
};

export type WebhookChannelDraft = {
  enabled: boolean;
  url: string;
  authType: WebhookAuthType;
  headerName: string;
  includeSummary: boolean;
  allowPrivateNetwork: boolean;
  secret: string;
};

export type MqttChannelDraft = {
  enabled: boolean;
  host: string;
  port: string;
  tls: boolean;
  topic: string;
  qos: 0 | 1;
  retain: boolean;
  clientId: string;
  username: string;
  includeSummary: boolean;
  allowPrivateNetwork: boolean;
  password: string;
};

export type ChannelDraftMap = {
  smtp: SmtpChannelDraft;
  webhook: WebhookChannelDraft;
  mqtt: MqttChannelDraft;
};

export type ChannelDraft = SmtpChannelDraft | WebhookChannelDraft | MqttChannelDraft;

export type RoutingDraft = {
  timeout_seconds: string;
  max_attempts: string;
  base_delay_seconds: string;
  max_delay_seconds: string;
  expires_after_seconds: string;
  jitter_ratio: string;
};

export type RoutingMatrix = Pick<NotificationRouting, "direct" | "fallback">;

export type FieldErrors = Record<string, string>;

export type RoutingFieldRule = {
  readonly label: string;
  readonly min: number;
  readonly max: number;
  readonly integer: boolean;
};

export type RoutingField = keyof RoutingDraft;

export const ROUTING_FIELD_RULES: Record<RoutingField, RoutingFieldRule> = {
  timeout_seconds: {
    get label() {
      return t("notifications.routing.timeoutSeconds");
    },
    min: 1,
    max: 120,
    integer: true,
  },
  max_attempts: {
    get label() {
      return t("notifications.routing.maxAttempts");
    },
    min: 1,
    max: 10,
    integer: true,
  },
  base_delay_seconds: {
    get label() {
      return t("notifications.routing.baseDelaySeconds");
    },
    min: 1,
    max: 3600,
    integer: true,
  },
  max_delay_seconds: {
    get label() {
      return t("notifications.routing.maxDelaySeconds");
    },
    min: 1,
    max: 86400,
    integer: true,
  },
  expires_after_seconds: {
    get label() {
      return t("notifications.routing.expiresAfterSeconds");
    },
    min: 60,
    max: 604800,
    integer: true,
  },
  jitter_ratio: {
    get label() {
      return t("notifications.routing.jitterRatio");
    },
    min: 0,
    max: 1,
    integer: false,
  },
};

export function emptyChannelMap(): Record<Severity, ChannelKind[]> {
  return {
    CRITICAL: [],
    HIGH: [],
    NORMAL: [],
    LOW: [],
    SILENT: [],
  };
}

export function defaultRouting(): NotificationRouting {
  const fallback = emptyChannelMap();
  fallback.CRITICAL = [...CHANNEL_KINDS];
  fallback.HIGH = [...CHANNEL_KINDS];
  fallback.NORMAL = [...CHANNEL_KINDS];
  return {
    direct: emptyChannelMap(),
    fallback,
    timeout_seconds: 10,
    max_attempts: 3,
    base_delay_seconds: 30,
    max_delay_seconds: 900,
    expires_after_seconds: 3600,
    jitter_ratio: 0.2,
  };
}

export function routingMatrixFrom(routing: NotificationRouting): RoutingMatrix {
  const direct = emptyChannelMap();
  const fallback = emptyChannelMap();
  for (const severity of SEVERITIES) {
    direct[severity] = [...(routing.direct[severity] ?? [])];
    fallback[severity] = [...(routing.fallback[severity] ?? [])];
  }
  return { direct, fallback };
}

export function routingDraftFrom(routing: NotificationRouting): RoutingDraft {
  return {
    timeout_seconds: String(routing.timeout_seconds),
    max_attempts: String(routing.max_attempts),
    base_delay_seconds: String(routing.base_delay_seconds),
    max_delay_seconds: String(routing.max_delay_seconds),
    expires_after_seconds: String(routing.expires_after_seconds),
    jitter_ratio: String(routing.jitter_ratio),
  };
}

function sanitizeChannelMap(
  input: Record<Severity, ChannelKind[]>,
): Record<Severity, ChannelKind[]> {
  const result = emptyChannelMap();
  for (const severity of SEVERITIES) {
    const seen = new Set<ChannelKind>();
    for (const channel of input[severity] ?? []) {
      if (!CHANNEL_KINDS.includes(channel)) continue;
      seen.add(channel);
    }
    result[severity] = CHANNEL_KINDS.filter((channel) => seen.has(channel));
  }
  return result;
}

function parseRoutingField(
  raw: string,
  rule: RoutingFieldRule,
): { ok: true; value: number } | { ok: false; message: string } {
  const trimmed = raw.trim();
  if (trimmed === "") {
    return {
      ok: false,
      message: t("notifications.routing.error.required", { label: rule.label }),
    };
  }
  const value = Number(trimmed);
  if (!Number.isFinite(value)) {
    return {
      ok: false,
      message: t("notifications.routing.error.invalid", { label: rule.label }),
    };
  }
  if (rule.integer && !Number.isInteger(value)) {
    return {
      ok: false,
      message: t("notifications.routing.error.integer", { label: rule.label }),
    };
  }
  if (value < rule.min || value > rule.max) {
    return {
      ok: false,
      message: t("notifications.routing.error.range", {
        label: rule.label,
        min: rule.min,
        max: rule.max,
      }),
    };
  }
  return { ok: true, value };
}

export function buildRouting(
  draft: RoutingDraft,
  matrix: RoutingMatrix,
): { ok: true; routing: NotificationRouting } | { ok: false; errors: FieldErrors } {
  const errors: FieldErrors = {};
  const parsed: Partial<Record<RoutingField, number>> = {};
  for (const field of Object.keys(ROUTING_FIELD_RULES) as RoutingField[]) {
    const result = parseRoutingField(draft[field], ROUTING_FIELD_RULES[field]);
    if (!result.ok) errors[field] = result.message;
    else parsed[field] = result.value;
  }
  if (!errors.base_delay_seconds && !errors.max_delay_seconds) {
    const base = parsed.base_delay_seconds;
    const max = parsed.max_delay_seconds;
    if (base !== undefined && max !== undefined && max < base) {
      errors.max_delay_seconds = t("notifications.routing.error.maxDelay");
    }
  }
  if (Object.keys(errors).length > 0) return { ok: false, errors };
  return {
    ok: true,
    routing: {
      direct: sanitizeChannelMap(matrix.direct),
      fallback: sanitizeChannelMap(matrix.fallback),
      timeout_seconds: parsed.timeout_seconds!,
      max_attempts: parsed.max_attempts!,
      base_delay_seconds: parsed.base_delay_seconds!,
      max_delay_seconds: parsed.max_delay_seconds!,
      expires_after_seconds: parsed.expires_after_seconds!,
      jitter_ratio: parsed.jitter_ratio!,
    },
  };
}

export function withRoutingChannel(
  matrix: RoutingMatrix,
  mode: "direct" | "fallback",
  severity: Severity,
  channel: ChannelKind,
  enabled: boolean,
): RoutingMatrix {
  const current = matrix[mode][severity] ?? [];
  const nextSet = new Set(current);
  if (enabled) nextSet.add(channel);
  else nextSet.delete(channel);
  const ordered = CHANNEL_KINDS.filter((item) => nextSet.has(item));
  const nextDirect =
    mode === "direct" ? { ...matrix.direct, [severity]: ordered } : matrix.direct;
  const nextFallback =
    mode === "fallback" ? { ...matrix.fallback, [severity]: ordered } : matrix.fallback;
  return { direct: nextDirect, fallback: nextFallback };
}

export function smtpDraftFromView(channel: SmtpChannelView): SmtpChannelDraft {
  return {
    enabled: channel.enabled,
    host: channel.host,
    port: String(channel.port),
    tls: channel.tls,
    username: channel.username ?? "",
    fromAddress: channel.from_address ?? "",
    includeSummary: channel.include_summary,
    allowPrivateNetwork: channel.allow_private_network,
    password: "",
  };
}

export function webhookDraftFromView(channel: WebhookChannelView): WebhookChannelDraft {
  return {
    enabled: channel.enabled,
    url: channel.url,
    authType: channel.auth_type,
    headerName: channel.header_name ?? "",
    includeSummary: channel.include_summary,
    allowPrivateNetwork: channel.allow_private_network,
    secret: "",
  };
}

export function mqttDraftFromView(channel: MqttChannelView): MqttChannelDraft {
  return {
    enabled: channel.enabled,
    host: channel.host,
    port: String(channel.port),
    tls: channel.tls,
    topic: channel.topic,
    qos: channel.qos,
    retain: channel.retain,
    clientId: channel.client_id ?? "",
    username: channel.username ?? "",
    includeSummary: channel.include_summary,
    allowPrivateNetwork: channel.allow_private_network,
    password: "",
  };
}

export function channelDraftsFrom(
  channels: NotificationChannelsView["channels"],
): ChannelDraftMap {
  return {
    smtp: smtpDraftFromView(channels.smtp),
    webhook: webhookDraftFromView(channels.webhook),
    mqtt: mqttDraftFromView(channels.mqtt),
  };
}

export function updateChannelDraftFromView(
  drafts: ChannelDraftMap,
  channel: NotificationChannelView,
): ChannelDraftMap {
  switch (channel.kind) {
    case "smtp":
      return { ...drafts, smtp: smtpDraftFromView(channel) };
    case "webhook":
      return { ...drafts, webhook: webhookDraftFromView(channel) };
    case "mqtt":
      return { ...drafts, mqtt: mqttDraftFromView(channel) };
  }
}

export function channelHasSecret(channel: NotificationChannelView): boolean {
  return channel.kind === "webhook" ? channel.has_secret : channel.has_password;
}

export function channelTestTone(
  status: ChannelTestStatus,
): "success" | "danger" | "warning" {
  if (status === "sent") return "success";
  if (status === "unknown") return "warning";
  return "danger";
}

function trimmedOrNull(value: string): string | null {
  const trimmed = value.trim();
  return trimmed === "" ? null : trimmed;
}

function parsePort(raw: string, errors: FieldErrors): number | null {
  const trimmed = raw.trim();
  if (trimmed === "") {
    errors.port = t("notifications.channel.error.portRequired");
    return null;
  }
  const value = Number(trimmed);
  if (!Number.isInteger(value) || value < 1 || value > 65535) {
    errors.port = t("notifications.channel.error.portRange");
    return null;
  }
  return value;
}

function buildSmtpUpdate(
  channel: SmtpChannelView,
  draft: SmtpChannelDraft,
  clearSecret: boolean,
): ChannelUpdateResult {
  const errors: FieldErrors = {};
  const host = draft.host.trim();
  if (host === "") errors.host = t("notifications.channel.error.hostRequired");
  const port = parsePort(draft.port, errors);
  if (Object.keys(errors).length > 0 || port === null) return { ok: false, errors };
  const payload: SmtpChannelUpdate = {
    expected_version: channel.version,
    enabled: draft.enabled,
    host,
    port,
    tls: draft.tls,
    username: trimmedOrNull(draft.username),
    from_address: trimmedOrNull(draft.fromAddress),
    include_summary: draft.includeSummary,
    allow_private_network: draft.allowPrivateNetwork,
  };
  if (clearSecret) payload.clear_credentials = true;
  else if (draft.password !== "") payload.password = draft.password;
  return { ok: true, payload };
}

function buildWebhookUpdate(
  channel: WebhookChannelView,
  draft: WebhookChannelDraft,
  clearSecret: boolean,
): ChannelUpdateResult {
  const errors: FieldErrors = {};
  const url = draft.url.trim();
  if (url === "") errors.url = t("notifications.channel.error.urlRequired");
  let headerName: string | null = null;
  if (draft.authType === "header") {
    headerName = trimmedOrNull(draft.headerName);
    if (headerName === null) {
      errors.header_name = t("notifications.channel.error.headerNameRequired");
    }
  }
  if (Object.keys(errors).length > 0) return { ok: false, errors };
  const payload: WebhookChannelUpdate = {
    expected_version: channel.version,
    enabled: draft.enabled,
    url,
    auth_type: draft.authType,
    header_name: headerName,
    include_summary: draft.includeSummary,
    allow_private_network: draft.allowPrivateNetwork,
  };
  if (clearSecret) payload.clear_secret = true;
  else if (draft.secret !== "") payload.secret = draft.secret;
  return { ok: true, payload };
}

function buildMqttUpdate(
  channel: MqttChannelView,
  draft: MqttChannelDraft,
  clearSecret: boolean,
): ChannelUpdateResult {
  const errors: FieldErrors = {};
  const host = draft.host.trim();
  if (host === "") errors.host = t("notifications.channel.error.hostRequired");
  const port = parsePort(draft.port, errors);
  const topic = draft.topic.trim();
  if (topic === "") errors.topic = t("notifications.channel.error.topicRequired");
  if (draft.qos !== 0 && draft.qos !== 1) {
    errors.qos = t("notifications.channel.error.qosInvalid");
  }
  if (Object.keys(errors).length > 0 || port === null) return { ok: false, errors };
  const payload: MqttChannelUpdate = {
    expected_version: channel.version,
    enabled: draft.enabled,
    host,
    port,
    tls: draft.tls,
    topic,
    qos: draft.qos,
    retain: draft.retain,
    client_id: trimmedOrNull(draft.clientId),
    username: trimmedOrNull(draft.username),
    include_summary: draft.includeSummary,
    allow_private_network: draft.allowPrivateNetwork,
  };
  if (clearSecret) payload.clear_credentials = true;
  else if (draft.password !== "") payload.password = draft.password;
  return { ok: true, payload };
}

export type ChannelUpdateResult =
  | { ok: true; payload: ChannelUpdatePayload }
  | { ok: false; errors: FieldErrors };

export function buildChannelUpdate(
  channel: NotificationChannelView,
  draft: ChannelDraft,
  clearSecret: boolean,
): ChannelUpdateResult {
  switch (channel.kind) {
    case "smtp":
      return buildSmtpUpdate(channel, draft as SmtpChannelDraft, clearSecret);
    case "webhook":
      return buildWebhookUpdate(channel, draft as WebhookChannelDraft, clearSecret);
    case "mqtt":
      return buildMqttUpdate(channel, draft as MqttChannelDraft, clearSecret);
  }
}

export function normalizeAllowlistAddress(value: string): string {
  return value.trim();
}

export function allowlistEmpty(addresses: readonly string[]): boolean {
  return addresses.length === 0;
}
