import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

const LOCALES: readonly SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];
const HANGUL = /[\uac00-\ud7af]/;

const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const catalogModules = await Promise.all([
  vite.ssrLoadModule("/src/i18n/catalogs/ko.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/ja.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-CN.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-TW.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/en.ts"),
]);
const notificationsCatalogModule = await vite.ssrLoadModule(
  "/src/i18n/catalogs/domains/notifications.ts",
);
const inboxModule = await vite.ssrLoadModule("/src/InboxView.tsx");
const settingsModule = await vite.ssrLoadModule("/src/NotificationSettings.tsx");
const pushModule = await vite.ssrLoadModule("/src/PushSubscriptionsSection.tsx");
const policyModule = await vite.ssrLoadModule("/src/notificationPolicy.ts");
const notificationSettingsModule = await vite.ssrLoadModule(
  "/src/notificationSettings.ts",
);
const notificationsModule = await vite.ssrLoadModule("/src/notifications.ts");
const chatModule = await vite.ssrLoadModule("/src/chat.ts");
const timezoneContextModule = await vite.ssrLoadModule(
  "/src/ServerTimezoneContext.tsx",
);

const { setLocale, t: translate } = storeModule as {
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (key: string, params?: Record<string, string | number>) => string;
};

const fullCatalogs: Record<SupportedLocale, Record<string, string>> = {
  ko: (catalogModules[0] as { ko: Record<string, string> }).ko,
  ja: (catalogModules[1] as { ja: Record<string, string> }).ja,
  "zh-CN": (catalogModules[2] as { zhCN: Record<string, string> }).zhCN,
  "zh-TW": (catalogModules[3] as { zhTW: Record<string, string> }).zhTW,
  en: (catalogModules[4] as { en: Record<string, string> }).en,
};

const { notificationsCatalogs } = notificationsCatalogModule as {
  notificationsCatalogs: Record<SupportedLocale, Record<string, string>>;
};

const { InboxView } = inboxModule as {
  InboxView: React.ComponentType<{
    notificationId?: string;
    online?: boolean;
    backendMode?: "normal" | "degraded" | "unknown";
  }>;
};

const { NotificationSettings } = settingsModule as {
  NotificationSettings: React.ComponentType<Record<string, unknown>>;
};

const { PushSubscriptionsSection } = pushModule as {
  PushSubscriptionsSection: React.ComponentType<Record<string, unknown>>;
};

const { readPushSupport } = policyModule as {
  readPushSupport: () => {
    permission: "granted" | "denied" | "default" | "unsupported";
    supported: boolean;
    reason: string;
  };
};

const {
  CHANNEL_KINDS,
  CHANNEL_LABELS,
  ROUTING_FIELD_RULES,
  TEST_STATUS_LABELS,
  WEBHOOK_AUTH_LABELS,
  buildChannelUpdate,
  buildRouting,
  channelDraftsFrom,
  defaultRouting,
} = notificationSettingsModule as {
  CHANNEL_KINDS: readonly string[];
  CHANNEL_LABELS: Record<string, string>;
  ROUTING_FIELD_RULES: Record<
    string,
    { readonly label: string; readonly min: number; readonly max: number; readonly integer: boolean }
  >;
  TEST_STATUS_LABELS: Record<string, string>;
  WEBHOOK_AUTH_LABELS: Record<string, string>;
  buildChannelUpdate: (
    channel: Record<string, unknown>,
    draft: Record<string, unknown>,
    clearSecret: boolean,
  ) => { ok: true; payload: unknown } | { ok: false; errors: Record<string, string> };
  buildRouting: (
    draft: Record<string, string>,
    matrix: unknown,
  ) => { ok: true; routing: unknown } | { ok: false; errors: Record<string, string> };
  channelDraftsFrom: (channels: Record<string, unknown>) => Record<string, Record<string, unknown>>;
  defaultRouting: () => unknown;
};

const { describeError, subscribeForWebPush } = notificationsModule as {
  describeError: (reason: unknown) => string;
  subscribeForWebPush: (
    registration: ServiceWorkerRegistration | null,
    deviceId: string,
  ) => Promise<unknown>;
};

const { ChatRequestError } = chatModule as {
  ChatRequestError: new (
    status: number,
    message: string,
    code?: string,
    reason?: string | null,
  ) => Error & { status: number; code: string; message: string };
};

const { ServerTimezoneProvider } = timezoneContextModule as {
  ServerTimezoneProvider: React.ComponentType<{
    mode: "authenticated" | "unavailable";
    initialState?: {
      status: string;
      timezone: string | null;
      version: number | null;
      error: string | null;
    };
    children: React.ReactNode;
  }>;
};

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function assertNoHangul(value: string, label: string): void {
  const match = HANGUL.exec(value);
  assert.equal(
    match,
    null,
    `${label} must not contain Korean: ${
      match ? value.slice(Math.max(0, match.index - 60), match.index + 60) : ""
    }`,
  );
}

function assertIncludes(markup: string, value: string, label: string): void {
  assert.ok(
    markup.includes(escapeHtml(value)),
    `${label} must render "${value}": ${markup.slice(0, 600)}`,
  );
}

function assertIncludesAll(
  markup: string,
  keys: readonly string[],
  label: string,
): void {
  for (const key of keys) {
    assertIncludes(markup, translate(key), `${label} ${key}`);
  }
}

function withTimezone(element: React.ReactNode): string {
  return renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      {
        mode: "authenticated",
        initialState: {
          status: "ready",
          timezone: "Asia/Seoul",
          version: 1,
          error: null,
        },
      },
      element,
    ),
  );
}

function renderInbox(
  props: { online?: boolean; backendMode?: "normal" | "degraded" | "unknown" } = {},
): string {
  return withTimezone(React.createElement(InboxView, props));
}

function renderNotificationSettings(): string {
  return renderToStaticMarkup(React.createElement(NotificationSettings));
}

function renderPushSection(): string {
  return renderToStaticMarkup(React.createElement(PushSubscriptionsSection));
}

function placeholderSets(value: string): string[] {
  return [...value.matchAll(/\{([A-Za-z0-9_]+)\}/g)]
    .map((match) => match[1])
    .sort();
}

function smtpView(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    kind: "smtp",
    enabled: true,
    configured: true,
    host: "smtp.example.test",
    port: 587,
    tls: true,
    username: "mailer",
    from_address: "bot@example.test",
    include_summary: true,
    allow_private_network: false,
    has_password: true,
    version: 1,
    updated_at: null,
    ...overrides,
  };
}

function webhookView(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    kind: "webhook",
    enabled: true,
    configured: true,
    url: "https://hooks.example.test/notify",
    auth_type: "bearer",
    header_name: null,
    include_summary: true,
    allow_private_network: false,
    has_secret: true,
    version: 1,
    updated_at: null,
    ...overrides,
  };
}

function mqttView(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    kind: "mqtt",
    enabled: true,
    configured: true,
    host: "mqtt.example.test",
    port: 1883,
    tls: true,
    topic: "pda/notifications",
    qos: 1,
    retain: false,
    client_id: "pda-client",
    username: null,
    include_summary: true,
    allow_private_network: false,
    has_password: true,
    version: 1,
    updated_at: null,
    ...overrides,
  };
}

function drafts(): Record<string, Record<string, unknown>> {
  return channelDraftsFrom({
    smtp: smtpView(),
    webhook: webhookView(),
    mqtt: mqttView(),
  });
}

function setGlobal(name: string, value: unknown): void {
  if (value === undefined) {
    delete (globalThis as Record<string, unknown>)[name];
    return;
  }
  Object.defineProperty(globalThis, name, {
    configurable: true,
    writable: true,
    value,
  });
}

function saveGlobal(name: string): PropertyDescriptor | undefined {
  return Object.getOwnPropertyDescriptor(globalThis, name);
}

function restoreGlobal(name: string, descriptor: PropertyDescriptor | undefined): void {
  if (descriptor) {
    Object.defineProperty(globalThis, name, descriptor);
  } else {
    delete (globalThis as Record<string, unknown>)[name];
  }
}

test("notifications catalogs share keys and placeholders and contain no Hangul outside ko", () => {
  const baseKeys = Object.keys(notificationsCatalogs.ko).sort();
  assert.ok(baseKeys.length > 0);
  for (const key of baseKeys) {
    assert.ok(
      key.startsWith("inbox.") ||
        key.startsWith("notifications.") ||
        key.startsWith("push."),
      `key must be namespaced: ${key}`,
    );
  }
  for (const locale of LOCALES) {
    const catalog = notificationsCatalogs[locale];
    assert.deepEqual(Object.keys(catalog).sort(), baseKeys, `${locale} keys`);
    for (const key of baseKeys) {
      const value = catalog[key];
      assert.equal(typeof value, "string", `${locale}.${key} type`);
      assert.ok(value.trim().length > 0, `${locale}.${key} must not be empty`);
      assert.equal(value, value.trim(), `${locale}.${key} must be trimmed`);
      if (locale !== "ko") {
        assertNoHangul(value, `${locale}.${key}`);
      }
      assert.deepEqual(
        placeholderSets(value),
        placeholderSets(notificationsCatalogs.ko[key]),
        `${locale}.${key} placeholders`,
      );
    }
  }
});

test("notification domain keys are wired into all locale catalogs and t()", () => {
  const keys = Object.keys(notificationsCatalogs.ko);
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    for (const key of keys) {
      const expected = notificationsCatalogs[locale][key];
      assert.equal(fullCatalogs[locale][key], expected, `${locale} full catalog ${key}`);
      assert.equal(translate(key), expected, `${locale} t(${key})`);
      if (locale !== "ko") {
        assertNoHangul(translate(key), `${locale} t(${key})`);
      }
    }
  }
});

test("notificationSettings label helpers and validation errors localize at call time", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    assert.equal(CHANNEL_LABELS.smtp, translate("notifications.channel.smtp"));
    assert.equal(CHANNEL_LABELS.webhook, translate("notifications.channel.webhook"));
    assert.equal(CHANNEL_LABELS.mqtt, translate("notifications.channel.mqtt"));
    assert.equal(WEBHOOK_AUTH_LABELS.none, translate("notifications.webhookAuth.none"));
    assert.equal(WEBHOOK_AUTH_LABELS.bearer, translate("notifications.webhookAuth.bearer"));
    assert.equal(WEBHOOK_AUTH_LABELS.header, translate("notifications.webhookAuth.header"));
    assert.equal(TEST_STATUS_LABELS.sent, translate("notifications.testStatus.sent"));
    assert.equal(TEST_STATUS_LABELS.failed, translate("notifications.testStatus.failed"));
    assert.equal(TEST_STATUS_LABELS.timeout, translate("notifications.testStatus.timeout"));
    assert.equal(TEST_STATUS_LABELS.rejected, translate("notifications.testStatus.rejected"));
    assert.equal(TEST_STATUS_LABELS.unknown, translate("notifications.testStatus.unknown"));

    const routingLabelKeys: Record<string, string> = {
      timeout_seconds: "notifications.routing.timeoutSeconds",
      max_attempts: "notifications.routing.maxAttempts",
      base_delay_seconds: "notifications.routing.baseDelaySeconds",
      max_delay_seconds: "notifications.routing.maxDelaySeconds",
      expires_after_seconds: "notifications.routing.expiresAfterSeconds",
      jitter_ratio: "notifications.routing.jitterRatio",
    };
    for (const [field, key] of Object.entries(routingLabelKeys)) {
      assert.equal(ROUTING_FIELD_RULES[field].label, translate(key), label(`routing ${field}`));
      if (locale !== "ko") assertNoHangul(ROUTING_FIELD_RULES[field].label, label(field));
    }
    for (const channel of CHANNEL_KINDS) {
      if (locale !== "ko") assertNoHangul(CHANNEL_LABELS[channel], label(channel));
    }
    for (const value of [
      ...Object.values(WEBHOOK_AUTH_LABELS),
      ...Object.values(TEST_STATUS_LABELS),
    ]) {
      if (locale !== "ko") assertNoHangul(value, label("label value"));
    }

    const requiredDraft = {
      timeout_seconds: "",
      max_attempts: "",
      base_delay_seconds: "",
      max_delay_seconds: "",
      expires_after_seconds: "",
      jitter_ratio: "",
    };
    const emptyResult = buildRouting(requiredDraft, defaultRouting());
    assert.equal(emptyResult.ok, false);
    if (!emptyResult.ok) {
      for (const [field, key] of Object.entries(routingLabelKeys)) {
        const expected = translate("notifications.routing.error.required", {
          label: translate(key),
        });
        assert.equal(emptyResult.errors[field], expected, label(`required ${field}`));
        if (locale !== "ko") assertNoHangul(emptyResult.errors[field], label(field));
      }
    }

    const validDraft = {
      timeout_seconds: "10",
      max_attempts: "3",
      base_delay_seconds: "30",
      max_delay_seconds: "900",
      expires_after_seconds: "3600",
      jitter_ratio: "0.2",
    };
    const invalid = buildRouting(
      { ...validDraft, timeout_seconds: "abc" },
      defaultRouting(),
    );
    assert.equal(invalid.ok, false);
    if (!invalid.ok) {
      const expected = translate("notifications.routing.error.invalid", {
        label: translate("notifications.routing.timeoutSeconds"),
      });
      assert.equal(invalid.errors.timeout_seconds, expected);
      if (locale !== "ko") assertNoHangul(expected, label("routing invalid"));
    }
    const nonInteger = buildRouting(
      { ...validDraft, timeout_seconds: "1.5" },
      defaultRouting(),
    );
    assert.equal(nonInteger.ok, false);
    if (!nonInteger.ok) {
      const expected = translate("notifications.routing.error.integer", {
        label: translate("notifications.routing.timeoutSeconds"),
      });
      assert.equal(nonInteger.errors.timeout_seconds, expected);
      if (locale !== "ko") assertNoHangul(expected, label("routing integer"));
    }
    const outOfRange = buildRouting(
      { ...validDraft, timeout_seconds: "121" },
      defaultRouting(),
    );
    assert.equal(outOfRange.ok, false);
    if (!outOfRange.ok) {
      const expected = translate("notifications.routing.error.range", {
        label: translate("notifications.routing.timeoutSeconds"),
        min: 1,
        max: 120,
      });
      assert.equal(outOfRange.errors.timeout_seconds, expected);
      if (locale !== "ko") assertNoHangul(expected, label("routing range"));
    }
    const inconsistent = buildRouting(
      { ...validDraft, base_delay_seconds: "100", max_delay_seconds: "99" },
      defaultRouting(),
    );
    assert.equal(inconsistent.ok, false);
    if (!inconsistent.ok) {
      const expected = translate("notifications.routing.error.maxDelay");
      assert.equal(inconsistent.errors.max_delay_seconds, expected);
      if (locale !== "ko") assertNoHangul(expected, label("routing maxDelay"));
    }

    const smtp = smtpView();
    const smtpDraft = drafts().smtp;
    const emptyHost = buildChannelUpdate(smtp, { ...smtpDraft, host: " " }, false);
    assert.equal(emptyHost.ok, false);
    if (!emptyHost.ok) {
      assert.equal(emptyHost.errors.host, translate("notifications.channel.error.hostRequired"));
      if (locale !== "ko") assertNoHangul(emptyHost.errors.host, label("smtp host"));
    }
    const emptyPort = buildChannelUpdate(smtp, { ...smtpDraft, port: "" }, false);
    assert.equal(emptyPort.ok, false);
    if (!emptyPort.ok) {
      assert.equal(emptyPort.errors.port, translate("notifications.channel.error.portRequired"));
      if (locale !== "ko") assertNoHangul(emptyPort.errors.port, label("smtp port required"));
    }
    const badPort = buildChannelUpdate(smtp, { ...smtpDraft, port: "0" }, false);
    assert.equal(badPort.ok, false);
    if (!badPort.ok) {
      assert.equal(badPort.errors.port, translate("notifications.channel.error.portRange"));
      if (locale !== "ko") assertNoHangul(badPort.errors.port, label("smtp port range"));
    }

    const webhook = webhookView();
    const webhookDraft = drafts().webhook;
    const emptyUrl = buildChannelUpdate(webhook, { ...webhookDraft, url: " " }, false);
    assert.equal(emptyUrl.ok, false);
    if (!emptyUrl.ok) {
      assert.equal(emptyUrl.errors.url, translate("notifications.channel.error.urlRequired"));
      if (locale !== "ko") assertNoHangul(emptyUrl.errors.url, label("webhook url"));
    }
    const emptyHeader = buildChannelUpdate(
      webhook,
      { ...webhookDraft, authType: "header", headerName: " " },
      false,
    );
    assert.equal(emptyHeader.ok, false);
    if (!emptyHeader.ok) {
      assert.equal(
        emptyHeader.errors.header_name,
        translate("notifications.channel.error.headerNameRequired"),
      );
      if (locale !== "ko") assertNoHangul(emptyHeader.errors.header_name, label("webhook header"));
    }

    const mqtt = mqttView();
    const mqttDraft = drafts().mqtt;
    const emptyTopic = buildChannelUpdate(mqtt, { ...mqttDraft, topic: " " }, false);
    assert.equal(emptyTopic.ok, false);
    if (!emptyTopic.ok) {
      assert.equal(emptyTopic.errors.topic, translate("notifications.channel.error.topicRequired"));
      if (locale !== "ko") assertNoHangul(emptyTopic.errors.topic, label("mqtt topic"));
    }
    const badQos = buildChannelUpdate(mqtt, { ...mqttDraft, qos: 2 }, false);
    assert.equal(badQos.ok, false);
    if (!badQos.ok) {
      assert.equal(badQos.errors.qos, translate("notifications.channel.error.qosInvalid"));
      if (locale !== "ko") assertNoHangul(badQos.errors.qos, label("mqtt qos"));
    }
  }

  setLocale("ko", { persistCache: false });
  assert.deepEqual(CHANNEL_LABELS, { smtp: "SMTP", webhook: "Webhook", mqtt: "MQTT" });
  assert.deepEqual(WEBHOOK_AUTH_LABELS, { none: "없음", bearer: "Bearer", header: "헤더" });
  assert.deepEqual(TEST_STATUS_LABELS, {
    sent: "발송됨",
    failed: "실패",
    timeout: "시간 초과",
    rejected: "거부됨",
    unknown: "결과 불명",
  });
  assert.deepEqual(
    Object.fromEntries(
      Object.entries(ROUTING_FIELD_RULES).map(([field, rule]) => [field, rule.label]),
    ),
    {
      timeout_seconds: "응답 제한(초)",
      max_attempts: "최대 시도",
      base_delay_seconds: "기본 간격(초)",
      max_delay_seconds: "최대 간격(초)",
      expires_after_seconds: "만료(초)",
      jitter_ratio: "지터 비율",
    },
  );
  const koRequired = buildRouting(
    {
      timeout_seconds: "",
      max_attempts: "3",
      base_delay_seconds: "30",
      max_delay_seconds: "900",
      expires_after_seconds: "3600",
      jitter_ratio: "0.2",
    },
    defaultRouting(),
  );
  assert.equal(koRequired.ok, false);
  if (!koRequired.ok) {
    assert.equal(koRequired.errors.timeout_seconds, "응답 제한(초) 값을 입력해 주세요.");
  }
});

test("notificationPolicy push support reasons localize in every branch", () => {
  const descriptors = {
    window: saveGlobal("window"),
    navigator: saveGlobal("navigator"),
    Notification: saveGlobal("Notification"),
  };
  try {
    for (const locale of LOCALES) {
      setLocale(locale, { persistCache: false });
      const label = (name: string) => `${locale} ${name}`;

      setGlobal("window", undefined);
      setGlobal("navigator", undefined);
      setGlobal("Notification", undefined);
      const notBrowser = readPushSupport();
      assert.equal(notBrowser.reason, translate("push.reason.notBrowser"));
      assert.equal(notBrowser.supported, false);
      if (locale !== "ko") assertNoHangul(notBrowser.reason, label("notBrowser"));

      setGlobal("window", { isSecureContext: true });
      setGlobal("navigator", { serviceWorker: {} });
      setGlobal("Notification", undefined);
      const unsupported = readPushSupport();
      assert.equal(unsupported.reason, translate("push.reason.unsupported"));
      if (locale !== "ko") assertNoHangul(unsupported.reason, label("unsupported"));

      setGlobal("window", {
        Notification: function Notification() {},
        isSecureContext: true,
      });
      const noPushManager = readPushSupport();
      assert.equal(noPushManager.reason, translate("push.reason.noPushManager"));
      if (locale !== "ko") assertNoHangul(noPushManager.reason, label("noPushManager"));

      setGlobal("window", {
        Notification: function Notification() {},
        PushManager: function PushManager() {},
        isSecureContext: false,
      });
      const insecure = readPushSupport();
      assert.equal(insecure.reason, translate("push.reason.insecure"));
      if (locale !== "ko") assertNoHangul(insecure.reason, label("insecure"));

      const secureWindow = {
        Notification: function Notification() {},
        PushManager: function PushManager() {},
        isSecureContext: true,
      };
      setGlobal("window", secureWindow);
      for (const [permission, key] of [
        ["granted", "push.reason.granted"],
        ["denied", "push.reason.denied"],
        ["default", "push.reason.default"],
      ] as const) {
        setGlobal("Notification", { permission });
        const support = readPushSupport();
        assert.equal(support.supported, true, label(`supported ${permission}`));
        assert.equal(support.permission, permission, label(`permission ${permission}`));
        assert.equal(support.reason, translate(key), label(`reason ${permission}`));
        if (locale !== "ko") assertNoHangul(support.reason, label(`reason ${permission}`));
      }
    }
  } finally {
    restoreGlobal("window", descriptors.window);
    restoreGlobal("navigator", descriptors.navigator);
    restoreGlobal("Notification", descriptors.Notification);
  }
});

test("notifications client errors localize fallbacks and preserve server messages verbatim", async () => {
  const descriptors = {
    window: saveGlobal("window"),
    navigator: saveGlobal("navigator"),
    Notification: saveGlobal("Notification"),
  };
  try {
    for (const locale of LOCALES) {
      setLocale(locale, { persistCache: false });
      const label = (name: string) => `${locale} ${name}`;

      const fallback = describeError(null);
      assert.equal(fallback, translate("notifications.error.loadFallback"));
      if (locale !== "ko") assertNoHangul(fallback, label("describeError fallback"));

      assert.equal(describeError(new Error("server error text")), "server error text");
      const requestError = new ChatRequestError(
        500,
        "server failure text",
        "internal_error",
      );
      assert.equal(
        describeError(requestError),
        "internal_error: server failure text",
        label("server message verbatim"),
      );

      setGlobal("window", undefined);
      setGlobal("navigator", undefined);
      setGlobal("Notification", undefined);
      await assert.rejects(
        subscribeForWebPush(null, "device-1"),
        (error: unknown) =>
          error instanceof Error &&
          error.message === translate("push.reason.notBrowser"),
        label("subscribeForWebPush unsupported"),
      );

      setGlobal("window", {
        Notification: function Notification() {},
        PushManager: function PushManager() {},
        isSecureContext: true,
      });
      setGlobal("navigator", { serviceWorker: {} });
      setGlobal("Notification", {
        permission: "granted",
        requestPermission: async () => "granted",
      });
      await assert.rejects(
        subscribeForWebPush(null, "device-1"),
        (error: unknown) =>
          error instanceof Error &&
          error.message === translate("push.error.serviceWorker"),
        label("subscribeForWebPush serviceWorker"),
      );

      setGlobal("Notification", {
        permission: "granted",
        requestPermission: async () => "denied",
      });
      const fakeRegistration = {
        pushManager: {
          getSubscription: async () => null,
          subscribe: async () => {
            throw new Error("unused");
          },
        },
      } as unknown as ServiceWorkerRegistration;
      await assert.rejects(
        subscribeForWebPush(fakeRegistration, "device-1"),
        (error: unknown) =>
          error instanceof Error &&
          error.message === translate("push.error.permissionDenied"),
        label("subscribeForWebPush permissionDenied"),
      );
    }
  } finally {
    restoreGlobal("window", descriptors.window);
    restoreGlobal("navigator", descriptors.navigator);
    restoreGlobal("Notification", descriptors.Notification);
  }
});

test("InboxView renders localized copy in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const inbox = renderInbox();
    assertIncludesAll(
      inbox,
      [
        "inbox.title",
        "inbox.refresh",
        "inbox.filter.label",
        "inbox.filter.title",
        "inbox.filter.severity",
        "inbox.filter.all",
        "inbox.filter.readStatus",
        "inbox.status.unread",
        "inbox.status.read",
        "inbox.filter.ackStatus",
        "inbox.unacked",
        "inbox.status.acked",
        "inbox.devicePushTitle",
        "inbox.devicePushNote",
        "inbox.policyTitle",
        "inbox.policyLoading",
        "inbox.testTitle",
        "inbox.loading",
        "inbox.selectHint",
        "inbox.detailTitle",
        "push.reason.notBrowser",
      ],
      label("InboxView"),
    );

    const offline = renderInbox({ online: false, backendMode: "degraded" });
    assertIncludesAll(
      offline,
      [
        "inbox.offlineNotice",
        "inbox.reconnect",
        "inbox.degradedNotice",
        "inbox.viewRecovery",
        "inbox.title",
      ],
      label("InboxView offline/degraded"),
    );

    if (locale === "ko") {
      assert.ok(inbox.includes("인박스"));
      assert.ok(inbox.includes("알림을 불러오는 중…"));
      assert.ok(offline.includes("복구 상태 보기"));
    } else {
      assertNoHangul(inbox, label("InboxView"));
      assertNoHangul(offline, label("InboxView offline/degraded"));
    }
  }
});

test("NotificationSettings and PushSubscriptionsSection render localized copy in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const settings = renderNotificationSettings();
    assertIncludesAll(
      settings,
      [
        "notifications.pageTitle",
        "notifications.loading",
        "push.permission.unsupported",
        "push.reason.notBrowser",
        "push.listLoading",
        "push.enable",
        "push.fallbackBefore",
        "push.fallbackAfter",
      ],
      label("NotificationSettings"),
    );

    const push = renderPushSection();
    assertIncludesAll(
      push,
      [
        "push.permission.unsupported",
        "push.reason.notBrowser",
        "push.listLoading",
        "push.enable",
        "push.fallbackBefore",
        "push.fallbackAfter",
      ],
      label("PushSubscriptionsSection"),
    );

    if (locale === "ko") {
      assert.ok(settings.includes("알림 및 Web Push"));
      assert.ok(push.includes("구독 목록을 불러오는 중입니다."));
    } else {
      assertNoHangul(settings, label("NotificationSettings"));
      assertNoHangul(push, label("PushSubscriptionsSection"));
    }
  }
});

test("notification UI and helper sources contain no hardcoded Korean literals", () => {
  for (const file of [
    "InboxView.tsx",
    "NotificationSettings.tsx",
    "PushSubscriptionsSection.tsx",
    "notificationSettings.ts",
    "notificationPolicy.ts",
    "notifications.ts",
  ]) {
    const source = fs.readFileSync(
      path.resolve(import.meta.dirname, "../src", file),
      "utf8",
    );
    assertNoHangul(source, file);
  }
});
