import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

// PushSubscriptionsSection is localized separately (out of scope for this
// wave); isolate NotificationSettings' own copy so the no-Hangul checks cover
// this component.
function stubPushSubscriptionsSection() {
  const virtualId = "\0virtual:push-subscriptions-stub";
  return {
    name: "stub-push-subscriptions",
    enforce: "pre" as const,
    resolveId(source: string, importer: string | undefined) {
      if (
        importer !== undefined &&
        importer.replaceAll("\\", "/").endsWith("/src/NotificationSettings.tsx") &&
        (source === "./PushSubscriptionsSection" ||
          source.endsWith("/PushSubscriptionsSection"))
      ) {
        return virtualId;
      }
      return null;
    },
    load(id: string) {
      if (id !== virtualId) return null;
      return [
        'import React from "react";',
        "export function PushSubscriptionsSection() {",
        '  return React.createElement("div", { "data-test-stub": "push-subscriptions" });',
        "}",
      ].join("\n");
    },
  };
}

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
  plugins: [stubPushSubscriptionsSection()],
});

after(async () => {
  await vite.close();
});

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

const LOCALES: readonly SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];
const HANGUL = /[\uac00-\ud7af]/;

const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const notificationSettingsModule = await vite.ssrLoadModule("/src/notificationSettings.ts");
const notificationSettingsViewModule = await vite.ssrLoadModule(
  "/src/NotificationSettings.tsx",
);
const notificationsDomainModule = await vite.ssrLoadModule(
  "/src/i18n/catalogs/domains/notifications.ts",
);

const { setLocale, t: translate } = storeModule as {
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (key: string, params?: Record<string, string | number>) => string;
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
  routingDraftFrom,
  routingMatrixFrom,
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
  ) => { ok: true; payload: Record<string, unknown> } | { ok: false; errors: Record<string, string> };
  buildRouting: (
    draft: Record<string, string>,
    matrix: Record<string, unknown>,
  ) => { ok: true; routing: Record<string, unknown> } | { ok: false; errors: Record<string, string> };
  channelDraftsFrom: (channels: Record<string, unknown>) => Record<string, Record<string, unknown>>;
  defaultRouting: () => Record<string, unknown>;
  routingDraftFrom: (routing: Record<string, unknown>) => Record<string, string>;
  routingMatrixFrom: (routing: Record<string, unknown>) => Record<string, unknown>;
};

const { NotificationSettings, NotificationSettingsView } =
  notificationSettingsViewModule as {
    NotificationSettings: React.ComponentType<Record<string, never>>;
    NotificationSettingsView: React.ComponentType<Record<string, unknown>>;
  };

const { notificationsCatalogs } = notificationsDomainModule as {
  notificationsCatalogs: Record<SupportedLocale, Record<string, string>>;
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

function assertNoHangul(markup: string, label: string): void {
  const match = HANGUL.exec(markup);
  assert.equal(
    match,
    null,
    `${label} must not render hardcoded Korean: ${
      match ? markup.slice(Math.max(0, match.index - 80), match.index + 80) : ""
    }`,
  );
}

function assertIncludes(markup: string, value: string, label: string): void {
  assert.ok(
    markup.includes(escapeHtml(value)),
    `${label} must render "${value}": ${markup.slice(0, 600)}`,
  );
}

function smtpView(overrides: Record<string, unknown> = {}) {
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
    version: 4,
    updated_at: "2026-12-25T00:00:00Z",
    ...overrides,
  };
}

function webhookView(overrides: Record<string, unknown> = {}) {
  return {
    kind: "webhook",
    enabled: true,
    configured: true,
    url: "https://hooks.example.test/notify",
    auth_type: "header",
    header_name: "X-API-Key",
    include_summary: false,
    allow_private_network: true,
    has_secret: true,
    version: 2,
    updated_at: "2026-12-25T00:00:00Z",
    ...overrides,
  };
}

function mqttView(overrides: Record<string, unknown> = {}) {
  return {
    kind: "mqtt",
    enabled: false,
    configured: false,
    host: "mqtt.example.test",
    port: 1883,
    tls: false,
    topic: "pda/notifications",
    qos: 1,
    retain: false,
    client_id: "pda-client",
    username: null,
    include_summary: true,
    allow_private_network: false,
    has_password: false,
    version: 1,
    updated_at: null,
    ...overrides,
  };
}

function channelsView(overrides: Record<string, unknown> = {}) {
  return {
    channels: {
      smtp: smtpView(),
      webhook: webhookView(),
      mqtt: mqttView(),
    },
    routing: defaultRouting(),
    routing_version: 3,
    allowlist: ["ops@example.test"],
    allowlist_empty: false,
    ...overrides,
  };
}

function viewProps(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const data = channelsView();
  return {
    asyncState: "ready",
    error: "",
    data,
    drafts: channelDraftsFrom(data.channels),
    routingDraft: routingDraftFrom(data.routing),
    matrix: routingMatrixFrom(data.routing),
    busy: null,
    feedback: "",
    actionError: "",
    routingErrors: {},
    channelErrors: {},
    clearSecrets: { smtp: false, webhook: false, mqtt: false },
    testResults: {},
    testErrors: {},
    allowlistInput: "",
    allowlistError: "",
    onRetry: () => {},
    onSaveRouting: () => {},
    onRoutingFieldChange: () => {},
    onToggleMatrix: () => {},
    onSmtpChange: () => {},
    onWebhookChange: () => {},
    onMqttChange: () => {},
    onClearSmtpSecret: () => {},
    onClearWebhookSecret: () => {},
    onClearMqttSecret: () => {},
    onSaveChannel: () => {},
    onTestChannel: () => {},
    onAllowlistInputChange: () => {},
    onAddAllowlist: () => {},
    onRemoveAllowlist: () => {},
    ...overrides,
  };
}

function renderView(overrides: Record<string, unknown> = {}): string {
  return renderToStaticMarkup(
    React.createElement(NotificationSettingsView, viewProps(overrides)),
  );
}

const USED_KEYS: readonly string[] = [
  "notifications.pageTitle",
  "notifications.loading",
  "notifications.authRequired",
  "notifications.login",
  "notifications.loadError",
  "notifications.retry",
  "notifications.policyTitle",
  "notifications.channelsTitle",
  "notifications.routingTitle",
  "notifications.allowlistTitle",
  "notifications.allowlistEmptyWarning",
  "notifications.allowlistEmailLabel",
  "notifications.allowlistEmailRequired",
  "notifications.allowlistAdd",
  "notifications.allowlistAdded",
  "notifications.allowlistRemoved",
  "notifications.allowlistRemove",
  "notifications.allowlistRemoveAria",
  "notifications.configured",
  "notifications.unconfigured",
  "notifications.secretSaved",
  "notifications.form.enabled",
  "notifications.form.includeSummary",
  "notifications.form.allowPrivateNetwork",
  "notifications.form.host",
  "notifications.form.port",
  "notifications.form.username",
  "notifications.form.fromAddress",
  "notifications.form.password",
  "notifications.form.clearSecret",
  "notifications.form.save",
  "notifications.form.testSend",
  "notifications.form.authType",
  "notifications.form.headerName",
  "notifications.form.secret",
  "notifications.form.retain",
  "notifications.form.topic",
  "notifications.form.clientId",
  "notifications.matrix.severity",
  "notifications.matrix.direct",
  "notifications.matrix.fallback",
  "notifications.matrix.directAria",
  "notifications.matrix.fallbackAria",
  "notifications.channelSaved",
  "notifications.policySaved",
  "notifications.routingSaved",
  "notifications.channel.smtp",
  "notifications.channel.webhook",
  "notifications.channel.mqtt",
  "notifications.webhookAuth.none",
  "notifications.webhookAuth.bearer",
  "notifications.webhookAuth.header",
  "notifications.testStatus.sent",
  "notifications.testStatus.failed",
  "notifications.testStatus.timeout",
  "notifications.testStatus.rejected",
  "notifications.testStatus.unknown",
  "notifications.routing.timeoutSeconds",
  "notifications.routing.maxAttempts",
  "notifications.routing.baseDelaySeconds",
  "notifications.routing.maxDelaySeconds",
  "notifications.routing.expiresAfterSeconds",
  "notifications.routing.jitterRatio",
  "notifications.routing.error.required",
  "notifications.routing.error.invalid",
  "notifications.routing.error.integer",
  "notifications.routing.error.range",
  "notifications.routing.error.maxDelay",
  "notifications.channel.error.portRequired",
  "notifications.channel.error.portRange",
  "notifications.channel.error.hostRequired",
  "notifications.channel.error.urlRequired",
  "notifications.channel.error.headerNameRequired",
  "notifications.channel.error.topicRequired",
  "notifications.channel.error.qosInvalid",
  "notifications.error.loadFallback",
];

test("notifications catalogs contain no Hangul outside ko and cover every NotificationSettings key", () => {
  for (const locale of LOCALES) {
    const catalog = notificationsCatalogs[locale];
    assert.ok(Object.keys(catalog).length > 0, `${locale} catalog must not be empty`);
    for (const key of USED_KEYS) {
      const value = catalog[key];
      assert.equal(typeof value, "string", `${locale} ${key} must exist`);
      assert.ok(value.trim().length > 0, `${locale} ${key} must not be empty`);
      if (locale !== "ko") {
        assert.equal(
          HANGUL.test(value),
          false,
          `${locale} ${key} must not contain Korean: ${value}`,
        );
      }
    }
    if (locale !== "ko") {
      for (const [key, value] of Object.entries(catalog)) {
        assert.equal(
          HANGUL.test(value),
          false,
          `${locale} ${key} must not contain Korean: ${value}`,
        );
      }
    }
  }
});

test("NotificationSettings.tsx contains no hardcoded Hangul and references handler feedback keys", () => {
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/NotificationSettings.tsx"),
    "utf8",
  );
  assert.equal(HANGUL.test(source), false, "NotificationSettings.tsx must not hardcode Korean");
  for (const key of [
    "notifications.channelSaved",
    "notifications.policySaved",
    "notifications.routingSaved",
    "notifications.allowlistAdded",
    "notifications.allowlistRemoved",
    "notifications.allowlistEmailRequired",
    "notifications.authRequired",
    "notifications.error.loadFallback",
  ]) {
    assert.ok(
      source.includes(key),
      `NotificationSettings.tsx must reference ${key}`,
    );
  }
});

test("NotificationSettings renders loading and ready states in all five locales", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const loading = renderToStaticMarkup(React.createElement(NotificationSettings));
    assert.ok(
      loading.includes('data-test-stub="push-subscriptions"'),
      `${locale} NotificationSettings isolates the out-of-scope PushSubscriptionsSection copy`,
    );
    assert.ok(loading.includes('data-async-state="loading"'), label("loading async state"));
    assertIncludes(loading, translate("notifications.pageTitle"), label("loading pageTitle"));
    assertIncludes(loading, translate("notifications.loading"), label("loading text"));

    const ready = renderView({
      feedback: translate("notifications.channelSaved", {
        channel: translate("notifications.channel.smtp"),
      }),
      actionError: "notification_policy_conflict: server message verbatim",
      routingErrors: {
        timeout_seconds: translate("notifications.routing.error.range", {
          label: translate("notifications.routing.timeoutSeconds"),
          min: 1,
          max: 120,
        }),
      },
      channelErrors: {
        smtp: { host: translate("notifications.channel.error.hostRequired") },
      },
      testResults: {
        smtp: {
          notification: { id: "notification-1" },
          channel: "smtp",
          status: "sent",
          error: "smtp relay rejected the message",
          recipient_count: 1,
          sent_count: 1,
        },
      },
      testErrors: { mqtt: "channel_test_timeout: upstream timed out" },
      allowlistError: "mail_allowlist_forbidden: server rejected the address",
    });

    for (const key of [
      "notifications.pageTitle",
      "notifications.policyTitle",
      "notifications.channelsTitle",
      "notifications.routingTitle",
      "notifications.allowlistTitle",
      "notifications.form.enabled",
      "notifications.form.includeSummary",
      "notifications.form.allowPrivateNetwork",
      "notifications.form.host",
      "notifications.form.port",
      "notifications.form.username",
      "notifications.form.fromAddress",
      "notifications.form.password",
      "notifications.form.clearSecret",
      "notifications.form.save",
      "notifications.form.testSend",
      "notifications.form.authType",
      "notifications.form.headerName",
      "notifications.form.secret",
      "notifications.form.retain",
      "notifications.form.topic",
      "notifications.form.clientId",
      "notifications.configured",
      "notifications.unconfigured",
      "notifications.secretSaved",
      "notifications.matrix.severity",
      "notifications.matrix.direct",
      "notifications.matrix.fallback",
      "notifications.routing.timeoutSeconds",
      "notifications.routing.maxAttempts",
      "notifications.routing.baseDelaySeconds",
      "notifications.routing.maxDelaySeconds",
      "notifications.routing.expiresAfterSeconds",
      "notifications.routing.jitterRatio",
      "notifications.allowlistEmailLabel",
      "notifications.allowlistAdd",
      "notifications.allowlistRemove",
      "notifications.testStatus.sent",
      "notifications.channel.smtp",
      "notifications.channel.webhook",
      "notifications.channel.mqtt",
      "notifications.webhookAuth.none",
      "notifications.webhookAuth.bearer",
      "notifications.webhookAuth.header",
    ]) {
      assertIncludes(ready, translate(key), label(`ready ${key}`));
    }

    assertIncludes(
      ready,
      translate("notifications.matrix.directAria", {
        severity: "CRITICAL",
        channel: translate("notifications.channel.smtp"),
      }),
      label("ready direct aria"),
    );
    assertIncludes(
      ready,
      translate("notifications.matrix.fallbackAria", {
        severity: "HIGH",
        channel: translate("notifications.channel.mqtt"),
      }),
      label("ready fallback aria"),
    );
    assertIncludes(
      ready,
      translate("notifications.allowlistRemoveAria", { address: "ops@example.test" }),
      label("ready allowlist remove aria"),
    );
    assertIncludes(
      ready,
      translate("notifications.channelSaved", {
        channel: translate("notifications.channel.smtp"),
      }),
      label("ready channel saved feedback"),
    );
    assertIncludes(
      ready,
      translate("notifications.routing.error.range", {
        label: translate("notifications.routing.timeoutSeconds"),
        min: 1,
        max: 120,
      }),
      label("ready routing error"),
    );
    assertIncludes(
      ready,
      translate("notifications.channel.error.hostRequired"),
      label("ready channel error"),
    );
    // Server-supplied messages stay verbatim in every locale.
    for (const serverMessage of [
      "notification_policy_conflict: server message verbatim",
      "smtp relay rejected the message",
      "channel_test_timeout: upstream timed out",
      "mail_allowlist_forbidden: server rejected the address",
    ]) {
      assertIncludes(ready, serverMessage, label("ready server message"));
    }

    const denied = renderView({
      asyncState: "denied",
      error: translate("notifications.authRequired"),
    });
    assertIncludes(denied, translate("notifications.authRequired"), label("denied authRequired"));
    assertIncludes(denied, translate("notifications.login"), label("denied login"));

    const loadError = renderView({
      asyncState: "error",
      error: "notification_channels_unavailable: server message verbatim",
    });
    assertIncludes(loadError, translate("notifications.loadError"), label("error loadError"));
    assertIncludes(loadError, translate("notifications.retry"), label("error retry"));
    assertIncludes(
      loadError,
      "notification_channels_unavailable: server message verbatim",
      label("error server message"),
    );

    const emptyAllowlistData = channelsView({ allowlist: [], allowlist_empty: true });
    const emptyAllowlist = renderView({
      data: emptyAllowlistData,
      drafts: channelDraftsFrom(emptyAllowlistData.channels),
      routingDraft: routingDraftFrom(emptyAllowlistData.routing),
      matrix: routingMatrixFrom(emptyAllowlistData.routing),
    });
    assertIncludes(
      emptyAllowlist,
      translate("notifications.allowlistEmptyWarning"),
      label("empty allowlist warning"),
    );

    if (locale === "ko") {
      assert.ok(ready.includes("알림 정책"));
      assert.ok(ready.includes("채널"));
      assert.ok(ready.includes("등급별 전달"));
      assert.ok(ready.includes("수신자 화이트리스트"));
      assert.ok(ready.includes("저장"));
      assert.ok(ready.includes("테스트 발송"));
      assert.ok(ready.includes("삭제"));
      assert.ok(ready.includes("설정됨"));
      assert.ok(ready.includes("미설정"));
      assert.ok(ready.includes("비밀값 저장됨"));
      assert.ok(loading.includes("알림 및 Web Push"));
      assert.ok(loading.includes("알림 설정을 불러오는 중입니다."));
    } else {
      assertNoHangul(loading, label("NotificationSettings loading"));
      assertNoHangul(ready, label("NotificationSettings ready"));
      assertNoHangul(denied, label("NotificationSettings denied"));
      assertNoHangul(loadError, label("NotificationSettings loadError"));
      assertNoHangul(emptyAllowlist, label("NotificationSettings emptyAllowlist"));
    }
  }
});

test("notificationSettings.ts helpers localize across all five locales", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    const expectNoHangul = (value: string, name: string) => {
      if (locale !== "ko") {
        assert.equal(HANGUL.test(value), false, `${locale} ${name} must not contain Korean: ${value}`);
      }
    };

    assert.deepEqual(
      CHANNEL_LABELS,
      {
        smtp: translate("notifications.channel.smtp"),
        webhook: translate("notifications.channel.webhook"),
        mqtt: translate("notifications.channel.mqtt"),
      },
      label("CHANNEL_LABELS"),
    );
    assert.deepEqual(
      WEBHOOK_AUTH_LABELS,
      {
        none: translate("notifications.webhookAuth.none"),
        bearer: translate("notifications.webhookAuth.bearer"),
        header: translate("notifications.webhookAuth.header"),
      },
      label("WEBHOOK_AUTH_LABELS"),
    );
    assert.deepEqual(
      TEST_STATUS_LABELS,
      {
        sent: translate("notifications.testStatus.sent"),
        failed: translate("notifications.testStatus.failed"),
        timeout: translate("notifications.testStatus.timeout"),
        rejected: translate("notifications.testStatus.rejected"),
        unknown: translate("notifications.testStatus.unknown"),
      },
      label("TEST_STATUS_LABELS"),
    );
    for (const [key, value] of [
      ...Object.values(CHANNEL_LABELS),
      ...Object.values(WEBHOOK_AUTH_LABELS),
      ...Object.values(TEST_STATUS_LABELS),
    ].entries()) {
      expectNoHangul(value, `label ${key}`);
    }

    const routingKeyByField: Record<string, string> = {
      timeout_seconds: "notifications.routing.timeoutSeconds",
      max_attempts: "notifications.routing.maxAttempts",
      base_delay_seconds: "notifications.routing.baseDelaySeconds",
      max_delay_seconds: "notifications.routing.maxDelaySeconds",
      expires_after_seconds: "notifications.routing.expiresAfterSeconds",
      jitter_ratio: "notifications.routing.jitterRatio",
    };
    for (const [field, key] of Object.entries(routingKeyByField)) {
      const labelValue = ROUTING_FIELD_RULES[field].label;
      assert.equal(labelValue, translate(key), label(`ROUTING_FIELD_RULES.${field}`));
      expectNoHangul(labelValue, `routing field ${field}`);
    }

    const channels = {
      smtp: smtpView(),
      webhook: webhookView(),
      mqtt: mqttView(),
    };
    const drafts = channelDraftsFrom(channels);

    const smtpHost = buildChannelUpdate(
      channels.smtp,
      { ...drafts.smtp, host: "   ", port: "" },
      false,
    );
    assert.equal(smtpHost.ok, false);
    if (!smtpHost.ok) {
      assert.equal(
        smtpHost.errors.host,
        translate("notifications.channel.error.hostRequired"),
        label("smtp hostRequired"),
      );
      assert.equal(
        smtpHost.errors.port,
        translate("notifications.channel.error.portRequired"),
        label("smtp portRequired"),
      );
      expectNoHangul(smtpHost.errors.host, "smtp hostRequired");
      expectNoHangul(smtpHost.errors.port, "smtp portRequired");
    }
    const smtpPort = buildChannelUpdate(
      channels.smtp,
      { ...drafts.smtp, port: "99999" },
      false,
    );
    assert.equal(smtpPort.ok, false);
    if (!smtpPort.ok) {
      assert.equal(
        smtpPort.errors.port,
        translate("notifications.channel.error.portRange"),
        label("smtp portRange"),
      );
      expectNoHangul(smtpPort.errors.port, "smtp portRange");
    }

    const webhookUrl = buildChannelUpdate(
      channels.webhook,
      { ...drafts.webhook, url: "   ", authType: "header", headerName: "  " },
      false,
    );
    assert.equal(webhookUrl.ok, false);
    if (!webhookUrl.ok) {
      assert.equal(
        webhookUrl.errors.url,
        translate("notifications.channel.error.urlRequired"),
        label("webhook urlRequired"),
      );
      assert.equal(
        webhookUrl.errors.header_name,
        translate("notifications.channel.error.headerNameRequired"),
        label("webhook headerNameRequired"),
      );
      expectNoHangul(webhookUrl.errors.url, "webhook urlRequired");
      expectNoHangul(webhookUrl.errors.header_name, "webhook headerNameRequired");
    }

    const mqttErrors = buildChannelUpdate(
      channels.mqtt,
      { ...drafts.mqtt, host: "  ", topic: "  ", port: "0", qos: 2 },
      false,
    );
    assert.equal(mqttErrors.ok, false);
    if (!mqttErrors.ok) {
      assert.equal(
        mqttErrors.errors.host,
        translate("notifications.channel.error.hostRequired"),
        label("mqtt hostRequired"),
      );
      assert.equal(
        mqttErrors.errors.topic,
        translate("notifications.channel.error.topicRequired"),
        label("mqtt topicRequired"),
      );
      assert.equal(
        mqttErrors.errors.port,
        translate("notifications.channel.error.portRange"),
        label("mqtt portRange"),
      );
      assert.equal(
        mqttErrors.errors.qos,
        translate("notifications.channel.error.qosInvalid"),
        label("mqtt qosInvalid"),
      );
      for (const [field, message] of Object.entries(mqttErrors.errors)) {
        expectNoHangul(message, `mqtt ${field}`);
      }
    }

    const validRoutingDraft = {
      timeout_seconds: "10",
      max_attempts: "3",
      base_delay_seconds: "30",
      max_delay_seconds: "900",
      expires_after_seconds: "3600",
      jitter_ratio: "0.2",
    };
    const timeoutLabel = translate("notifications.routing.timeoutSeconds");
    const routingCases: Array<[Record<string, string>, string, string]> = [
      [
        { timeout_seconds: "" },
        "timeout_seconds",
        translate("notifications.routing.error.required", { label: timeoutLabel }),
      ],
      [
        { timeout_seconds: "abc" },
        "timeout_seconds",
        translate("notifications.routing.error.invalid", { label: timeoutLabel }),
      ],
      [
        { timeout_seconds: "1.5" },
        "timeout_seconds",
        translate("notifications.routing.error.integer", { label: timeoutLabel }),
      ],
      [
        { timeout_seconds: "121" },
        "timeout_seconds",
        translate("notifications.routing.error.range", {
          label: timeoutLabel,
          min: 1,
          max: 120,
        }),
      ],
      [
        { base_delay_seconds: "100", max_delay_seconds: "99" },
        "max_delay_seconds",
        translate("notifications.routing.error.maxDelay"),
      ],
    ];
    for (const [patch, field, expected] of routingCases) {
      const result = buildRouting(
        { ...validRoutingDraft, ...patch },
        routingMatrixFrom(defaultRouting()),
      );
      assert.equal(result.ok, false, label(`routing ${field} must fail`));
      if (!result.ok) {
        assert.equal(result.errors[field], expected, label(`routing ${field} message`));
        expectNoHangul(result.errors[field], `routing ${field}`);
      }
    }
  }
});

test("switching locale re-renders NotificationSettings without stale copy", () => {
  setLocale("ko", { persistCache: false });
  const korean = renderToStaticMarkup(React.createElement(NotificationSettings));
  assert.ok(korean.includes("알림 설정을 불러오는 중입니다."));

  setLocale("en", { persistCache: false });
  const english = renderToStaticMarkup(React.createElement(NotificationSettings));
  assert.ok(english.includes("Loading notification settings."));
  assertNoHangul(english, "en NotificationSettings after locale switch");

  setLocale("ja", { persistCache: false });
  const japanese = renderToStaticMarkup(React.createElement(NotificationSettings));
  assert.ok(japanese.includes("通知設定を読み込み中です。"));
  assertNoHangul(japanese, "ja NotificationSettings after locale switch");

  assert.notEqual(korean, english);
  assert.notEqual(english, japanese);
});

// Keep CHANNEL_KINDS referenced so the fixture and canonical contract stay in sync.
test("canonical channel kinds match the rendered channel cards", () => {
  assert.deepEqual([...CHANNEL_KINDS], ["smtp", "webhook", "mqtt"]);
});
