import { chatRequest, ChatRequestError } from "./chat.ts";
import { readPushSupport, urlBase64ToUint8Array } from "./notificationPolicy.ts";
import { t } from "./i18n/store.ts";
import type {
  ChannelKind,
  ChannelTestStatus,
  ChannelUpdatePayload,
  NotificationChannelView,
  NotificationChannelsView,
  NotificationRouting,
  Severity,
} from "./notificationSettings.ts";
export {
  isAllowlistedDeepLink,
  readPushSupport,
  urlBase64ToUint8Array,
} from "./notificationPolicy.ts";
export type { PushPermissionState, PushSupport } from "./notificationPolicy.ts";
export type {
  ChannelKind,
  ChannelTestStatus,
  NotificationChannelView,
  NotificationChannelsView,
  NotificationRouting,
  Severity,
} from "./notificationSettings.ts";

export type NotificationStatus = "unread" | "read" | "acked";

export type Notification = {
  id: string;
  owner_id: string;
  severity: Severity;
  type: string;
  source_ref: string;
  summary: string;
  dedup_key: string;
  deep_link: string | null;
  status: NotificationStatus;
  created_at: string;
  read_at: string | null;
  ack_at: string | null;
  delivered_at: string | null;
  renotify_count: number;
};

export type DeliveryRecord = {
  id: string;
  notification_id: string;
  owner_id: string;
  channel: string;
  destination_ref: string | null;
  attempt: number;
  status: string;
  provider_id: string | null;
  sent_at: string | null;
  retry_at: string | null;
  error_redacted: string | null;
};

export type SidechannelMailOutcome = {
  status: "sent" | "failed" | "timeout" | "rejected";
  error: string | null;
  message_id: string | null;
  recipient_count: number;
};

export type ChannelTestResult = {
  notification: Notification;
  channel: ChannelKind;
  status: ChannelTestStatus;
  error: string | null;
  recipient_count: number;
  sent_count: number;
};

export type NotificationTestResult = {
  notification: Notification;
  routing: NotificationDetail["routing"];
  push: { sent: number; failed: number; deactivated: number };
  mail: SidechannelMailOutcome | null;
  scheduled_channels?: ChannelKind[];
};

export type QuietHours = {
  enabled: boolean;
  start: string;
  end: string;
};

export type NotificationPolicyView = {
  quiet_hours: QuietHours;
  quiet_exempt: Severity[];
  renotify_seconds: number;
  renotify_limit: number;
  push_opt_in: Severity[];
  version: number;
};

export type NotificationPolicyInput = {
  expected_version: number;
  quiet_hours: QuietHours;
  quiet_exempt: Severity[];
  renotify_seconds: number;
  renotify_limit: number;
  push_opt_in: Severity[];
};

export type NotificationDetail = {
  notification: Notification;
  deliveries: DeliveryRecord[];
  routing: {
    severity: Severity;
    channels: string[];
    require_ack: boolean;
    push_silent: boolean;
    push_allowed: boolean;
    deferred_by_quiet_hours: boolean;
    generic_payload: boolean;
    renotify_seconds: number | null;
  };
};

export type PushSubscriptionView = {
  id: string;
  device_id: string;
  endpoint: string;
  active: boolean;
  last_error: string | null;
  failure_count: number;
  created_at: string;
  updated_at: string;
};

export type VapidView = {
  public_key: string;
  configured: boolean;
};

export async function readNotifications(
  signal: AbortSignal,
  filters?: { status?: NotificationStatus; severity?: Severity; after?: number },
): Promise<{ items: Notification[]; next_cursor: number | null }> {
  const params = new URLSearchParams();
  if (filters?.status) params.set("status", filters.status);
  if (filters?.severity) params.set("severity", filters.severity);
  if (filters?.after !== undefined) params.set("after", String(filters.after));
  const query = params.toString();
  return chatRequest(`/notifications${query ? `?${query}` : ""}`, { signal });
}

export async function readNotificationDetail(
  id: string,
  signal: AbortSignal,
): Promise<NotificationDetail> {
  return chatRequest(`/notifications/${encodeURIComponent(id)}`, { signal });
}

export async function markNotificationRead(id: string): Promise<Notification> {
  return chatRequest(`/notifications/${encodeURIComponent(id)}/read`, { method: "POST" });
}

export async function ackNotification(id: string): Promise<Notification> {
  return chatRequest(`/notifications/${encodeURIComponent(id)}/ack`, { method: "POST" });
}

export async function readNotificationPolicy(
  signal: AbortSignal,
): Promise<NotificationPolicyView> {
  return chatRequest("/settings/notifications", { signal });
}

export async function saveNotificationPolicy(
  input: NotificationPolicyInput,
): Promise<NotificationPolicyView> {
  return chatRequest("/settings/notifications", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function readVapid(signal: AbortSignal): Promise<VapidView> {
  return chatRequest("/push/vapid", { signal });
}

export async function listPushSubscriptions(
  signal: AbortSignal,
): Promise<{ items: PushSubscriptionView[] }> {
  return chatRequest("/push/subscriptions", { signal });
}

export async function subscribePush(input: {
  device_id: string;
  endpoint: string;
  p256dh: string;
  auth: string;
}): Promise<PushSubscriptionView> {
  return chatRequest("/push/subscriptions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function deletePushSubscription(id: string): Promise<{ deleted: boolean }> {
  return chatRequest(`/push/subscriptions/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function sendTestNotification(input: {
  severity?: Severity;
  summary?: string;
  deep_link?: string;
  mail_account_id?: string;
  mail_to?: string[];
}): Promise<NotificationTestResult> {
  return chatRequest("/notifications/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function readNotificationChannels(
  signal: AbortSignal,
): Promise<NotificationChannelsView> {
  return chatRequest("/settings/notifications/channels", { signal });
}

export async function saveNotificationChannel(
  kind: ChannelKind,
  input: ChannelUpdatePayload,
): Promise<NotificationChannelView> {
  return chatRequest(`/settings/notifications/channels/${kind}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function readNotificationRouting(
  signal: AbortSignal,
): Promise<{ routing: NotificationRouting; version: number }> {
  return chatRequest("/settings/notifications/routing", { signal });
}

export async function saveNotificationRouting(input: {
  expected_version: number;
  routing: NotificationRouting;
}): Promise<{ routing: NotificationRouting; version: number }> {
  return chatRequest("/settings/notifications/routing", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function testNotificationChannel(
  kind: ChannelKind,
  input: { severity?: Severity } = {},
): Promise<ChannelTestResult> {
  return chatRequest(
    `/settings/notifications/channels/${kind}/test`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    },
    30_000,
  );
}

export async function readMailAllowlist(signal: AbortSignal): Promise<{ addresses: string[] }> {
  return chatRequest("/mail/allowlist", { signal });
}

export async function addMailAllowlist(address: string): Promise<{ addresses: string[] }> {
  return chatRequest("/mail/allowlist", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ address }),
  });
}

export async function removeMailAllowlist(address: string): Promise<{ addresses: string[] }> {
  const params = new URLSearchParams({ address });
  return chatRequest(`/mail/allowlist?${params.toString()}`, { method: "DELETE" });
}

export async function subscribeForWebPush(
  registration: ServiceWorkerRegistration | null,
  deviceId: string,
): Promise<PushSubscriptionView> {
  const support = readPushSupport();
  if (!support.supported) {
    throw new Error(support.reason);
  }
  if (!registration) {
    throw new Error(t("push.error.serviceWorker"));
  }
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    throw new Error(t("push.error.permissionDenied"));
  }
  const controller = new AbortController();
  const vapid = await readVapid(controller.signal);
  if (!vapid.configured || !vapid.public_key) {
    throw new Error(t("push.error.vapidMissing"));
  }
  const existing = await registration.pushManager.getSubscription();
  const subscription =
    existing ??
    (await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlBase64ToUint8Array(vapid.public_key),
    }));
  const json = subscription.toJSON();
  const keys = json.keys ?? {};
  if (!json.endpoint || !keys.p256dh || !keys.auth) {
    throw new Error(t("push.error.noSubscription"));
  }
  return subscribePush({
    device_id: deviceId,
    endpoint: json.endpoint,
    p256dh: keys.p256dh,
    auth: keys.auth,
  });
}

export function describeError(reason: unknown): string {
  if (reason instanceof ChatRequestError) return `${reason.code}: ${reason.message}`;
  if (reason instanceof Error) return reason.message;
  return t("notifications.error.loadFallback");
}
