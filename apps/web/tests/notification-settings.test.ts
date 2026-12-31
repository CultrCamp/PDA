import assert from "node:assert/strict";
import test from "node:test";
import {
  CHANNEL_KINDS,
  CHANNEL_LABELS,
  ROUTING_FIELD_RULES,
  SEVERITIES,
  TEST_STATUS_LABELS,
  WEBHOOK_AUTH_LABELS,
  allowlistEmpty,
  buildChannelUpdate,
  buildRouting,
  channelDraftsFrom,
  channelHasSecret,
  channelTestTone,
  defaultRouting,
  normalizeAllowlistAddress,
  routingDraftFrom,
  routingMatrixFrom,
  updateChannelDraftFromView,
  withRoutingChannel,
} from "../src/notificationSettings.ts";
import type {
  MqttChannelUpdate,
  MqttChannelView,
  RoutingDraft,
  SmtpChannelUpdate,
  SmtpChannelView,
  WebhookChannelUpdate,
  WebhookChannelView,
} from "../src/notificationSettings.ts";

function smtpView(overrides: Partial<SmtpChannelView> = {}): SmtpChannelView {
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

function webhookView(overrides: Partial<WebhookChannelView> = {}): WebhookChannelView {
  return {
    kind: "webhook",
    enabled: true,
    configured: true,
    url: "https://hooks.example.test/notify",
    auth_type: "bearer",
    header_name: null,
    include_summary: false,
    allow_private_network: true,
    has_secret: true,
    version: 2,
    updated_at: "2026-12-25T00:00:00Z",
    ...overrides,
  };
}

function mqttView(overrides: Partial<MqttChannelView> = {}): MqttChannelView {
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

test("labels and status tones match the canonical channel contract", () => {
  assert.deepEqual(SEVERITIES, ["CRITICAL", "HIGH", "NORMAL", "LOW", "SILENT"]);
  assert.deepEqual(CHANNEL_KINDS, ["smtp", "webhook", "mqtt"]);
  assert.deepEqual(CHANNEL_LABELS, { smtp: "SMTP", webhook: "Webhook", mqtt: "MQTT" });
  assert.deepEqual(WEBHOOK_AUTH_LABELS, { none: "없음", bearer: "Bearer", header: "헤더" });
  assert.deepEqual(TEST_STATUS_LABELS, {
    sent: "발송됨",
    failed: "실패",
    timeout: "시간 초과",
    rejected: "거부됨",
    unknown: "결과 불명",
  });
  assert.equal(channelTestTone("sent"), "success");
  assert.equal(channelTestTone("unknown"), "warning");
  assert.equal(channelTestTone("failed"), "danger");
  assert.equal(channelTestTone("timeout"), "danger");
  assert.equal(channelTestTone("rejected"), "danger");
});

test("channelHasSecret reads the kind-specific secret flag", () => {
  assert.equal(channelHasSecret(smtpView()), true);
  assert.equal(channelHasSecret(smtpView({ has_password: false })), false);
  assert.equal(channelHasSecret(webhookView()), true);
  assert.equal(channelHasSecret(webhookView({ has_secret: false })), false);
  assert.equal(channelHasSecret(mqttView()), false);
  assert.equal(channelHasSecret(mqttView({ has_password: true })), true);
});

test("channelDraftsFrom maps views to editable drafts without exposing secrets", () => {
  const drafts = channelDraftsFrom({
    smtp: smtpView(),
    webhook: webhookView(),
    mqtt: mqttView(),
  });
  assert.deepEqual(drafts.smtp, {
    enabled: true,
    host: "smtp.example.test",
    port: "587",
    tls: true,
    username: "mailer",
    fromAddress: "bot@example.test",
    includeSummary: true,
    allowPrivateNetwork: false,
    password: "",
  });
  assert.deepEqual(drafts.webhook, {
    enabled: true,
    url: "https://hooks.example.test/notify",
    authType: "bearer",
    headerName: "",
    includeSummary: false,
    allowPrivateNetwork: true,
    secret: "",
  });
  assert.deepEqual(drafts.mqtt, {
    enabled: false,
    host: "mqtt.example.test",
    port: "1883",
    tls: false,
    topic: "pda/notifications",
    qos: 1,
    retain: false,
    clientId: "pda-client",
    username: "",
    includeSummary: true,
    allowPrivateNetwork: false,
    password: "",
  });

  const withNulls = channelDraftsFrom({
    smtp: smtpView({ username: null, from_address: null }),
    webhook: webhookView({ header_name: "X-API-Key" }),
    mqtt: mqttView({ client_id: null, username: null }),
  });
  assert.equal(withNulls.smtp.username, "");
  assert.equal(withNulls.smtp.fromAddress, "");
  assert.equal(withNulls.webhook.headerName, "X-API-Key");
  assert.equal(withNulls.mqtt.clientId, "");
  assert.equal(withNulls.mqtt.username, "");
});

test("updateChannelDraftFromView replaces only the updated kind and clears its secret input", () => {
  const original = channelDraftsFrom({
    smtp: smtpView(),
    webhook: webhookView(),
    mqtt: mqttView(),
  });
  const edited = {
    ...original,
    smtp: { ...original.smtp, password: "typed-secret" },
  };
  const updated = updateChannelDraftFromView(
    edited,
    smtpView({ version: 5, host: "smtp2.example.test", port: 465, has_password: false }),
  );
  assert.equal(updated.smtp.host, "smtp2.example.test");
  assert.equal(updated.smtp.port, "465");
  assert.equal(updated.smtp.password, "");
  assert.deepEqual(updated.webhook, edited.webhook);
  assert.deepEqual(updated.mqtt, edited.mqtt);
});

test("buildChannelUpdate omits untouched SMTP password and includes only non-empty secrets", () => {
  const channel = smtpView();
  const draft = channelDraftsFrom({
    smtp: channel,
    webhook: webhookView(),
    mqtt: mqttView(),
  }).smtp;

  const untouched = buildChannelUpdate(channel, draft, false);
  assert.equal(untouched.ok, true);
  if (!untouched.ok) return;
  assert.equal("password" in untouched.payload, false);
  assert.equal("clear_credentials" in untouched.payload, false);
  assert.deepEqual(untouched.payload, {
    expected_version: 4,
    enabled: true,
    host: "smtp.example.test",
    port: 587,
    tls: true,
    username: "mailer",
    from_address: "bot@example.test",
    include_summary: true,
    allow_private_network: false,
  });

  const typed = buildChannelUpdate(channel, { ...draft, password: "  raw-secret  " }, false);
  assert.equal(typed.ok, true);
  if (typed.ok) {
    const payload = typed.payload as SmtpChannelUpdate;
    assert.equal(payload.password, "  raw-secret  ");
    assert.equal("clear_credentials" in payload, false);
  }

  const cleared = buildChannelUpdate(channel, { ...draft, password: "ignored" }, true);
  assert.equal(cleared.ok, true);
  if (cleared.ok) {
    const payload = cleared.payload as SmtpChannelUpdate;
    assert.equal("password" in payload, false);
    assert.equal(payload.clear_credentials, true);
  }
});

test("buildChannelUpdate trims SMTP text fields and maps blank optional fields to null", () => {
  const channel = smtpView();
  const draft = channelDraftsFrom({
    smtp: channel,
    webhook: webhookView(),
    mqtt: mqttView(),
  }).smtp;
  const result = buildChannelUpdate(
    channel,
    {
      ...draft,
      host: "  smtp2.example.test  ",
      port: " 2525 ",
      username: "   ",
      fromAddress: "  sender@example.test ",
      enabled: false,
      tls: false,
      includeSummary: false,
      allowPrivateNetwork: true,
    },
    false,
  );
  assert.equal(result.ok, true);
  if (result.ok) {
    const payload = result.payload as SmtpChannelUpdate;
    assert.equal(payload.host, "smtp2.example.test");
    assert.equal(payload.port, 2525);
    assert.equal(payload.username, null);
    assert.equal(payload.from_address, "sender@example.test");
    assert.equal(payload.enabled, false);
    assert.equal(payload.tls, false);
    assert.equal(payload.include_summary, false);
    assert.equal(payload.allow_private_network, true);
  }
});

test("buildChannelUpdate validates SMTP host and port", () => {
  const channel = smtpView();
  const draft = channelDraftsFrom({
    smtp: channel,
    webhook: webhookView(),
    mqtt: mqttView(),
  }).smtp;

  const emptyHost = buildChannelUpdate(channel, { ...draft, host: "  " }, false);
  assert.equal(emptyHost.ok, false);
  if (!emptyHost.ok) assert.ok(emptyHost.errors.host);

  for (const port of ["", "0", "70000", "abc", "25.5"]) {
    const result = buildChannelUpdate(channel, { ...draft, port }, false);
    assert.equal(result.ok, false);
    if (!result.ok) assert.ok(result.errors.port, `port ${port} should fail`);
  }
});

test("buildChannelUpdate builds Webhook payloads with auth type and write-only secret rules", () => {
  const channel = webhookView();
  const draft = channelDraftsFrom({
    smtp: smtpView(),
    webhook: channel,
    mqtt: mqttView(),
  }).webhook;

  const none = buildChannelUpdate(
    channel,
    { ...draft, url: "  https://hooks.example.test/new  ", authType: "none", headerName: "X-Ignored" },
    false,
  );
  assert.equal(none.ok, true);
  if (none.ok) {
    assert.deepEqual(none.payload, {
      expected_version: 2,
      enabled: true,
      url: "https://hooks.example.test/new",
      auth_type: "none",
      header_name: null,
      include_summary: false,
      allow_private_network: true,
    });
    assert.equal("secret" in none.payload, false);
    assert.equal("clear_secret" in none.payload, false);
  }

  const header = buildChannelUpdate(
    channel,
    { ...draft, authType: "header", headerName: "  X-API-Key  ", secret: "token-1" },
    false,
  );
  assert.equal(header.ok, true);
  if (header.ok) {
    const payload = header.payload as WebhookChannelUpdate;
    assert.equal(payload.auth_type, "header");
    assert.equal(payload.header_name, "X-API-Key");
    assert.equal(payload.secret, "token-1");
    assert.equal("clear_secret" in payload, false);
  }

  const missingHeader = buildChannelUpdate(
    channel,
    { ...draft, authType: "header", headerName: "   " },
    false,
  );
  assert.equal(missingHeader.ok, false);
  if (!missingHeader.ok) assert.ok(missingHeader.errors.header_name);

  const missingUrl = buildChannelUpdate(channel, { ...draft, url: "   " }, false);
  assert.equal(missingUrl.ok, false);
  if (!missingUrl.ok) assert.ok(missingUrl.errors.url);

  const cleared = buildChannelUpdate(channel, { ...draft, secret: "ignored" }, true);
  assert.equal(cleared.ok, true);
  if (cleared.ok) {
    const payload = cleared.payload as WebhookChannelUpdate;
    assert.equal("secret" in payload, false);
    assert.equal(payload.clear_secret, true);
  }
});

test("buildChannelUpdate builds MQTT payloads with optional fields and write-only password rules", () => {
  const channel = mqttView({ has_password: true });
  const draft = channelDraftsFrom({
    smtp: smtpView(),
    webhook: webhookView(),
    mqtt: channel,
  }).mqtt;

  const untouched = buildChannelUpdate(channel, draft, false);
  assert.equal(untouched.ok, true);
  if (untouched.ok) {
    assert.deepEqual(untouched.payload, {
      expected_version: 1,
      enabled: false,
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
    });
    assert.equal("password" in untouched.payload, false);
  }

  const setPassword = buildChannelUpdate(
    channel,
    {
      ...draft,
      host: "  broker.example.test ",
      port: " 8883 ",
      tls: true,
      topic: " pda/test ",
      qos: 0,
      retain: true,
      clientId: " ",
      username: " mqtt-user ",
      enabled: true,
      password: "secret-2",
    },
    false,
  );
  assert.equal(setPassword.ok, true);
  if (setPassword.ok) {
    const payload = setPassword.payload as MqttChannelUpdate;
    assert.equal(payload.host, "broker.example.test");
    assert.equal(payload.port, 8883);
    assert.equal(payload.tls, true);
    assert.equal(payload.topic, "pda/test");
    assert.equal(payload.qos, 0);
    assert.equal(payload.retain, true);
    assert.equal(payload.client_id, null);
    assert.equal(payload.username, "mqtt-user");
    assert.equal(payload.enabled, true);
    assert.equal(payload.password, "secret-2");
  }

  const cleared = buildChannelUpdate(channel, { ...draft, password: "ignored" }, true);
  assert.equal(cleared.ok, true);
  if (cleared.ok) {
    const payload = cleared.payload as MqttChannelUpdate;
    assert.equal("password" in payload, false);
    assert.equal(payload.clear_credentials, true);
  }

  const invalidHost = buildChannelUpdate(channel, { ...draft, host: " " }, false);
  assert.equal(invalidHost.ok, false);
  if (!invalidHost.ok) assert.ok(invalidHost.errors.host);

  const invalidTopic = buildChannelUpdate(channel, { ...draft, topic: " " }, false);
  assert.equal(invalidTopic.ok, false);
  if (!invalidTopic.ok) assert.ok(invalidTopic.errors.topic);

  const invalidPort = buildChannelUpdate(channel, { ...draft, port: "99999" }, false);
  assert.equal(invalidPort.ok, false);
  if (!invalidPort.ok) assert.ok(invalidPort.errors.port);
});

test("defaultRouting and routing draft helpers use canonical bounds and defaults", () => {
  assert.deepEqual(ROUTING_FIELD_RULES, {
    timeout_seconds: { label: "응답 제한(초)", min: 1, max: 120, integer: true },
    max_attempts: { label: "최대 시도", min: 1, max: 10, integer: true },
    base_delay_seconds: { label: "기본 간격(초)", min: 1, max: 3600, integer: true },
    max_delay_seconds: { label: "최대 간격(초)", min: 1, max: 86400, integer: true },
    expires_after_seconds: { label: "만료(초)", min: 60, max: 604800, integer: true },
    jitter_ratio: { label: "지터 비율", min: 0, max: 1, integer: false },
  });

  const routing = defaultRouting();
  assert.equal(routing.timeout_seconds, 10);
  assert.equal(routing.max_attempts, 3);
  assert.equal(routing.base_delay_seconds, 30);
  assert.equal(routing.max_delay_seconds, 900);
  assert.equal(routing.expires_after_seconds, 3600);
  assert.equal(routing.jitter_ratio, 0.2);
  for (const severity of SEVERITIES) {
    assert.deepEqual(routing.direct[severity], []);
  }
  for (const severity of ["CRITICAL", "HIGH", "NORMAL"] as const) {
    assert.deepEqual(routing.fallback[severity], ["smtp", "webhook", "mqtt"]);
  }
  for (const severity of ["LOW", "SILENT"] as const) {
    assert.deepEqual(routing.fallback[severity], []);
  }

  assert.deepEqual(routingDraftFrom(routing), {
    timeout_seconds: "10",
    max_attempts: "3",
    base_delay_seconds: "30",
    max_delay_seconds: "900",
    expires_after_seconds: "3600",
    jitter_ratio: "0.2",
  });

  const matrix = routingMatrixFrom(routing);
  matrix.direct.CRITICAL.push("smtp");
  assert.deepEqual(routing.direct.CRITICAL, []);
  matrix.fallback.LOW.push("mqtt");
  assert.deepEqual(routing.fallback.LOW, []);
});

test("buildRouting parses numeric fields and sanitizes channel matrices", () => {
  const draft: RoutingDraft = {
    timeout_seconds: " 15 ",
    max_attempts: "4",
    base_delay_seconds: "45",
    max_delay_seconds: "1800",
    expires_after_seconds: "7200",
    jitter_ratio: "0.35",
  };
  const matrix = defaultRouting();
  matrix.direct.CRITICAL = ["mqtt", "smtp", "mqtt"];
  matrix.fallback.HIGH = ["webhook", "smtp"];
  const result = buildRouting(draft, matrix);
  assert.equal(result.ok, true);
  if (result.ok) {
    assert.deepEqual(result.routing, {
      direct: {
        CRITICAL: ["smtp", "mqtt"],
        HIGH: [],
        NORMAL: [],
        LOW: [],
        SILENT: [],
      },
      fallback: {
        CRITICAL: ["smtp", "webhook", "mqtt"],
        HIGH: ["smtp", "webhook"],
        NORMAL: ["smtp", "webhook", "mqtt"],
        LOW: [],
        SILENT: [],
      },
      timeout_seconds: 15,
      max_attempts: 4,
      base_delay_seconds: 45,
      max_delay_seconds: 1800,
      expires_after_seconds: 7200,
      jitter_ratio: 0.35,
    });
  }

  const boundaries = buildRouting(
    {
      timeout_seconds: "1",
      max_attempts: "1",
      base_delay_seconds: "1",
      max_delay_seconds: "1",
      expires_after_seconds: "60",
      jitter_ratio: "1",
    },
    defaultRouting(),
  );
  assert.equal(boundaries.ok, true);
  if (boundaries.ok) {
    assert.equal(boundaries.routing.jitter_ratio, 1);
  }
});

test("buildRouting rejects missing, non-integer, out-of-range, and inconsistent values", () => {
  const valid: RoutingDraft = {
    timeout_seconds: "10",
    max_attempts: "3",
    base_delay_seconds: "30",
    max_delay_seconds: "900",
    expires_after_seconds: "3600",
    jitter_ratio: "0.2",
  };

  const cases: Array<[Partial<RoutingDraft>, string]> = [
    [{ timeout_seconds: "" }, "timeout_seconds"],
    [{ timeout_seconds: "121" }, "timeout_seconds"],
    [{ timeout_seconds: "1.5" }, "timeout_seconds"],
    [{ max_attempts: "0" }, "max_attempts"],
    [{ max_attempts: "11" }, "max_attempts"],
    [{ max_attempts: "2.5" }, "max_attempts"],
    [{ base_delay_seconds: "0" }, "base_delay_seconds"],
    [{ base_delay_seconds: "3601" }, "base_delay_seconds"],
    [{ max_delay_seconds: "86401" }, "max_delay_seconds"],
    [{ expires_after_seconds: "59" }, "expires_after_seconds"],
    [{ expires_after_seconds: "604801" }, "expires_after_seconds"],
    [{ jitter_ratio: "-0.1" }, "jitter_ratio"],
    [{ jitter_ratio: "1.1" }, "jitter_ratio"],
    [{ timeout_seconds: "abc" }, "timeout_seconds"],
    [{ base_delay_seconds: "100", max_delay_seconds: "99" }, "max_delay_seconds"],
  ];
  for (const [patch, field] of cases) {
    const result = buildRouting({ ...valid, ...patch }, defaultRouting());
    assert.equal(result.ok, false, `expected ${field} to fail`);
    if (!result.ok) assert.ok(result.errors[field], `expected error for ${field}`);
  }
});

test("withRoutingChannel toggles direct and fallback matrices immutably in canonical order", () => {
  const initial = routingMatrixFrom(defaultRouting());
  const withMqtt = withRoutingChannel(initial, "direct", "CRITICAL", "mqtt", true);
  const withSmtp = withRoutingChannel(withMqtt, "direct", "CRITICAL", "smtp", true);
  assert.deepEqual(withSmtp.direct.CRITICAL, ["smtp", "mqtt"]);
  assert.deepEqual(initial.direct.CRITICAL, []);
  assert.deepEqual(withMqtt.direct.CRITICAL, ["mqtt"]);

  const withoutMqtt = withRoutingChannel(withSmtp, "direct", "CRITICAL", "mqtt", false);
  assert.deepEqual(withoutMqtt.direct.CRITICAL, ["smtp"]);
  assert.deepEqual(withSmtp.direct.CRITICAL, ["smtp", "mqtt"]);

  const clearedFallback = {
    direct: withoutMqtt.direct,
    fallback: { ...withoutMqtt.fallback, CRITICAL: [] },
  };
  const fallback = withRoutingChannel(clearedFallback, "fallback", "CRITICAL", "webhook", true);
  assert.deepEqual(fallback.fallback.CRITICAL, ["webhook"]);
  assert.deepEqual(fallback.direct.CRITICAL, ["smtp"]);
  assert.deepEqual(clearedFallback.fallback.CRITICAL, []);

  const removedMissing = withRoutingChannel(fallback, "fallback", "CRITICAL", "smtp", false);
  assert.deepEqual(removedMissing.fallback.CRITICAL, ["webhook"]);
});

test("routing round-trips from built routing back into an editable draft", () => {
  const built = buildRouting(
    {
      timeout_seconds: "20",
      max_attempts: "5",
      base_delay_seconds: "60",
      max_delay_seconds: "1200",
      expires_after_seconds: "5400",
      jitter_ratio: "0.25",
    },
    defaultRouting(),
  );
  assert.equal(built.ok, true);
  if (!built.ok) return;
  const draft = routingDraftFrom(built.routing);
  assert.deepEqual(draft, {
    timeout_seconds: "20",
    max_attempts: "5",
    base_delay_seconds: "60",
    max_delay_seconds: "1200",
    expires_after_seconds: "5400",
    jitter_ratio: "0.25",
  });
  const rebuilt = buildRouting(draft, routingMatrixFrom(built.routing));
  assert.equal(rebuilt.ok, true);
  if (rebuilt.ok) assert.deepEqual(rebuilt.routing, built.routing);
});

test("allowlist helpers trim input and report emptiness", () => {
  assert.equal(normalizeAllowlistAddress("  user@example.test  "), "user@example.test");
  assert.equal(normalizeAllowlistAddress("   "), "");
  assert.equal(allowlistEmpty([]), true);
  assert.equal(allowlistEmpty(["user@example.test"]), false);
});
