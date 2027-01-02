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
const providerSecurityDomainModule = await vite.ssrLoadModule(
  "/src/i18n/catalogs/domains/providerSecurity.ts",
);
const providersApiModule = await vite.ssrLoadModule("/src/providersApi.ts");
const providerSettingsModule = await vite.ssrLoadModule("/src/ProviderSettings.tsx");
const providerCardModule = await vite.ssrLoadModule("/src/ProviderCard.tsx");
const decisionOptionsModule = await vite.ssrLoadModule("/src/DecisionOptionsFields.tsx");
const securitySettingsModule = await vite.ssrLoadModule("/src/SecuritySettings.tsx");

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

const { providerSecurityCatalogs } = providerSecurityDomainModule as {
  providerSecurityCatalogs: Record<SupportedLocale, Record<string, string>>;
};

const {
  ADAPTER_LABELS,
  CAPABILITY_LABELS,
  ERROR_LABELS,
  STATUS_LABELS,
  ProviderRequestError,
  defaultDecisionOptions,
  providerApiFetch,
} = providersApiModule as {
  ADAPTER_LABELS: Record<string, string>;
  CAPABILITY_LABELS: Record<string, string>;
  ERROR_LABELS: Record<string, string>;
  STATUS_LABELS: Record<string, string>;
  ProviderRequestError: new (code: string, message: string, status: number) => Error & {
    code: string;
    message: string;
    status: number;
  };
  defaultDecisionOptions: (adapterType: string) => Record<string, unknown>;
  providerApiFetch: <T>(path: string, init?: RequestInit) => Promise<T>;
};

const { ProviderSettings } = providerSettingsModule as {
  ProviderSettings: React.ComponentType<Record<string, unknown>>;
};
const { ProviderCard } = providerCardModule as {
  ProviderCard: React.ComponentType<Record<string, unknown>>;
};
const { DecisionOptionsFields } = decisionOptionsModule as {
  DecisionOptionsFields: React.ComponentType<Record<string, unknown>>;
};
const { SecuritySettings } = securitySettingsModule as {
  SecuritySettings: React.ComponentType<Record<string, unknown>>;
};

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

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

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function assertRendered(markup: string, value: string, label: string): void {
  assert.ok(
    markup.includes(escapeHtml(value)),
    `${label} must render "${value}": ${markup.slice(0, 1200)}`,
  );
}

function stripComments(source: string): string {
  return source
    .replace(/\{\/\*[\s\S]*?\*\/\}/g, "")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/(^|[^:])\/\/[^\n]*/g, "$1");
}

function jsonResponse(body: unknown, status = 400): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function providerItem(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    speech_options: { schema_version: 1, stt: { language: "ko" } },
    id: "provider-1",
    provider_key: "homelab-ai",
    adapter_type: "openai_compatible",
    endpoint: "https://api.example.test/v1",
    capabilities: ["llm", "stt"],
    capability_models: { llm: "gpt-mini" },
    secret_ref: "secret://provider/homelab-ai",
    has_secret: true,
    secret_rotated_at: null,
    max_concurrent_requests: 1,
    timeout_seconds: 60,
    is_default: true,
    enabled: true,
    allow_fallback: false,
    fallback_order: 0,
    capability: {
      settings: {
        supports_streaming: true,
        supports_usage_reporting: false,
        supports_remote_cancel: false,
      },
      schema_version: 1,
      text_models: ["gpt-mini", "gpt-other"],
      supports_streaming: true,
      supports_remote_cancel: false,
      supports_usage_reporting: false,
      last_tested_at: null,
      last_test_status: "ok",
      last_test_error_code: "auth_failed",
      last_test_latency_ms: 120,
    },
    usage_policy: {
      mode: "soft",
      metric: "requests",
      window: "day",
      threshold: 50,
      currency: "USD",
      version: 1,
    },
    queue: { concurrency: 2, buffer_size: 5 },
    decision_options: null,
    policy_version: 1,
    ...overrides,
  };
}

function decisionItem(): Record<string, unknown> {
  return providerItem({
    id: "provider-decision",
    provider_key: "decision-rest",
    adapter_type: "rest_decisions_v1",
    capabilities: ["decision"],
    capability_models: {},
    is_default: false,
    allow_fallback: false,
    capability: {
      settings: {
        supports_streaming: false,
        supports_usage_reporting: false,
        supports_remote_cancel: false,
      },
      schema_version: 1,
      text_models: [],
      supports_streaming: false,
      supports_remote_cancel: false,
      supports_usage_reporting: false,
      last_tested_at: null,
      last_test_status: "untested",
      last_test_error_code: null,
      last_test_latency_ms: null,
    },
    decision_options: {
      ...defaultDecisionOptions("rest_decisions_v1"),
      path: "/v1/decisions",
    },
  });
}

function renderProviderCard(item: Record<string, unknown>, extra: Record<string, unknown> = {}): string {
  return renderToStaticMarkup(
    React.createElement(ProviderCard, {
      item,
      implementedCapabilities: ["llm", "stt", "tts", "embedding", "vision"],
      slot: {
        provider_id: String(item.id),
        lifecycle_state: "active",
        request_id: "req-1",
        owner_epoch: 3,
        unknown_reason: null,
        started_at: null,
        updated_at: null,
      },
      busy: false,
      onTest: async () => {},
      onSelectModel: async () => {},
      onUpdate: async () => {},
      onCheckSlot: async () => {},
      onReleaseSlot: async () => {},
      onDelete: async () => {},
      ...extra,
    }),
  );
}

test("provider and security catalogs share keys, placeholders and no Hangul outside ko", () => {
  const baseKeys = Object.keys(providerSecurityCatalogs.ko).sort();
  assert.ok(baseKeys.length > 0);
  for (const key of baseKeys) {
    assert.ok(
      key.startsWith("providers.") || key.startsWith("security."),
      `key must be namespaced: ${key}`,
    );
  }
  const placeholderSets = (value: string): string[] =>
    [...value.matchAll(/\{([A-Za-z0-9_]+)\}/g)]
      .map((match) => match[1])
      .sort();
  for (const locale of LOCALES) {
    const catalog = providerSecurityCatalogs[locale];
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
        placeholderSets(providerSecurityCatalogs.ko[key]),
        `${locale}.${key} placeholders`,
      );
    }
  }
});

test("provider and security keys are wired into all locale catalogs and t()", () => {
  const keys = Object.keys(providerSecurityCatalogs.ko);
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    for (const key of keys) {
      const expected = providerSecurityCatalogs[locale][key];
      assert.equal(
        fullCatalogs[locale][key],
        expected,
        `${locale} full catalog ${key}`,
      );
      assert.equal(translate(key), expected, `${locale} t(${key})`);
      if (locale !== "ko") {
        assertNoHangul(translate(key), `${locale} t(${key})`);
      }
    }
  }
});

test("providersApi label getters and security label helpers localize at call time", () => {
  const adapterKeys: Record<string, string> = {
    openai_compatible: "providers.adapter.openaiCompatible",
    typecast: "providers.adapter.typecast",
    rest_decisions_v1: "providers.adapter.restDecisions",
    typesafe_systemone_v1: "providers.adapter.typesafeSystemone",
  };
  const capabilityKeys: Record<string, string> = {
    llm: "providers.capability.llm",
    stt: "providers.capability.stt",
    tts: "providers.capability.tts",
    embedding: "providers.capability.embedding",
    vision: "providers.capability.vision",
    decision: "providers.capability.decision",
  };
  const statusKeys: Record<string, string> = {
    untested: "providers.status.untested",
    ok: "providers.status.ok",
    error: "providers.status.error",
    unsupported: "providers.status.unsupported",
  };
  const errorKeys: Record<string, string> = {
    auth_failed: "providers.error.authFailed",
    rate_limited: "providers.error.rateLimited",
    timeout: "providers.error.timeout",
    endpoint_blocked: "providers.error.endpointBlocked",
    endpoint_unresolved: "providers.error.endpointUnresolved",
    provider_error: "providers.error.providerError",
    duplicate_key_scope: "providers.error.duplicateKeyScope",
    provider_disabled: "providers.error.providerDisabled",
  };

  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    for (const [code, key] of Object.entries(adapterKeys)) {
      assert.equal(ADAPTER_LABELS[code], translate(key), label(`adapter ${code}`));
      if (locale !== "ko") assertNoHangul(ADAPTER_LABELS[code], label(`adapter ${code}`));
    }
    for (const [code, key] of Object.entries(capabilityKeys)) {
      assert.equal(CAPABILITY_LABELS[code], translate(key), label(`capability ${code}`));
      if (locale !== "ko") {
        assertNoHangul(CAPABILITY_LABELS[code], label(`capability ${code}`));
      }
    }
    for (const [code, key] of Object.entries(statusKeys)) {
      assert.equal(STATUS_LABELS[code], translate(key), label(`status ${code}`));
      if (locale !== "ko") assertNoHangul(STATUS_LABELS[code], label(`status ${code}`));
    }
    for (const [code, key] of Object.entries(errorKeys)) {
      assert.equal(ERROR_LABELS[code], translate(key), label(`error ${code}`));
      if (locale !== "ko") assertNoHangul(ERROR_LABELS[code], label(`error ${code}`));
    }
    assert.equal(ERROR_LABELS.some_unknown_code, undefined, label("unknown error code"));
  }

  setLocale("ko", { persistCache: false });
  assert.deepEqual(ADAPTER_LABELS, {
    openai_compatible: "OpenAI(호환)",
    typecast: "TypeCast TTS",
    rest_decisions_v1: "Decision Provider (REST)",
    typesafe_systemone_v1: "Decision Provider (SystemOne)",
  });
  assert.deepEqual(CAPABILITY_LABELS, {
    llm: "LLM (텍스트 대화)",
    stt: "STT (음성 인식)",
    tts: "TTS (음성 합성)",
    embedding: "Embedding (검색 벡터)",
    vision: "Vision (이미지 분석)",
    decision: "Decision (판정)",
  });
  assert.deepEqual(STATUS_LABELS, {
    untested: "미검사",
    ok: "연결·모델 확인됨",
    error: "연결 오류",
    unsupported: "미지원",
  });
  assert.deepEqual(ERROR_LABELS, {
    auth_failed: "인증 키가 거부되었습니다.",
    rate_limited: "속도 제한(429)에 도달했습니다.",
    timeout: "엔드포인트 응답 시간이 초과되었습니다.",
    endpoint_blocked: "보안 정책상 허용되지 않는 엔드포인트입니다.",
    endpoint_unresolved:
      "Provider 호스트를 찾을 수 없습니다. 엔드포인트 주소를 확인해 주세요.",
    provider_error: "엔드포인트에 연결할 수 없습니다.",
    duplicate_key_scope: "동일한 API 키와 엔드포인트 조합은 중복 등록할 수 없습니다.",
    provider_disabled:
      "비활성화된 Provider는 테스트할 수 없습니다. Provider를 활성화한 뒤 다시 테스트해 주세요.",
  });
});

test("providersApi displays the server message verbatim and localizes only fallbacks", async () => {
  const originalFetch = globalThis.fetch;
  const serverMessage = "Server supplied message: API key rejected by upstream";
  try {
    for (const locale of LOCALES) {
      setLocale(locale, { persistCache: false });
      const label = (name: string) => `${locale} ${name}`;

      // A non-empty server message is displayed verbatim, even when the code
      // has a localized client fallback label (no Korean override).
      globalThis.fetch = (async () =>
        jsonResponse({ code: "auth_failed", message: serverMessage })) as typeof fetch;
      await assert.rejects(
        providerApiFetch("/providers"),
        (failure: unknown) => {
          assert.ok(failure instanceof ProviderRequestError, label("verbatim error type"));
          assert.equal(failure.code, "auth_failed", label("verbatim error code"));
          assert.equal(failure.message, serverMessage, label("verbatim server message"));
          assert.notEqual(
            failure.message,
            translate("providers.error.authFailed"),
            label("server message must not be overridden by the client label"),
          );
          return true;
        },
      );

      // When the server message is absent, the localized client label is used.
      globalThis.fetch = (async () =>
        jsonResponse({ code: "auth_failed" })) as typeof fetch;
      await assert.rejects(
        providerApiFetch("/providers"),
        (failure: unknown) => {
          assert.ok(failure instanceof ProviderRequestError, label("fallback error type"));
          assert.equal(failure.message, translate("providers.error.authFailed"), label("fallback label"));
          if (locale !== "ko") assertNoHangul(failure.message, label("fallback label"));
          return true;
        },
      );

      // A whitespace-only server message is treated as absent.
      globalThis.fetch = (async () =>
        jsonResponse({ code: "timeout", message: "   " })) as typeof fetch;
      await assert.rejects(
        providerApiFetch("/providers"),
        (failure: unknown) => {
          assert.ok(failure instanceof ProviderRequestError, label("blank message type"));
          assert.equal(failure.message, translate("providers.error.timeout"), label("blank message fallback"));
          return true;
        },
      );

      // A non-JSON body falls back to the localized generic request error.
      globalThis.fetch = (async () =>
        new Response("not json", { status: 500 })) as typeof fetch;
      await assert.rejects(
        providerApiFetch("/providers"),
        (failure: unknown) => {
          assert.ok(failure instanceof ProviderRequestError, label("generic error type"));
          assert.equal(failure.code, "provider_request_failed", label("generic error code"));
          assert.equal(
            failure.message,
            translate("providers.error.requestFailed"),
            label("generic fallback"),
          );
          if (locale !== "ko") assertNoHangul(failure.message, label("generic fallback"));
          return true;
        },
      );
    }
  } finally {
    globalThis.fetch = originalFetch;
    setLocale("ko", { persistCache: false });
  }
});

test("ProviderSettings, ProviderCard, DecisionOptionsFields and SecuritySettings render localized copy in all five languages", () => {
  const deviceStatus = {
    deviceTrusted: true,
    assuranceLevel: 1,
    stepUpRequired: false,
    deviceKeyState: "active",
    deviceId: "device-1",
    sessionId: "session-1",
  };
  const devices = [
    {
      id: "device-1",
      name: "Laptop",
      client_type: "web",
      trust_state: "trusted",
      assurance_level: 1,
      last_seen_at: "2026-12-31T09:00:00Z",
      key_state: "active",
    },
    {
      id: "device-2",
      name: "Phone",
      client_type: "pwa",
      trust_state: "expired",
      assurance_level: 0,
      last_seen_at: "2026-12-30T09:00:00Z",
      key_state: "revoked",
    },
    {
      id: "device-3",
      name: "Tablet",
      client_type: "web",
      trust_state: "pending",
      assurance_level: 0,
      key_state: "none",
    },
    {
      id: "device-4",
      name: "Lost device",
      client_type: "web",
      trust_state: "revoked",
      assurance_level: 0,
      key_state: "revoked",
    },
  ];
  const passkeys = [
    {
      id: "passkey-1",
      label: "iPhone",
      sync_kind: "synced",
      created_at: "2026-12-01T00:00:00Z",
      last_used_at: "2026-12-31T08:00:00Z",
    },
    {
      id: "passkey-2",
      label: "Work key",
      sync_kind: "device_bound",
      created_at: "2026-12-02T00:00:00Z",
      last_used_at: null,
    },
    {
      id: "passkey-3",
      label: "Unknown key",
      sync_kind: "unknown",
      created_at: "2026-12-03T00:00:00Z",
      last_used_at: null,
    },
  ];

  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    const assertClean = (markup: string, name: string) => {
      if (locale !== "ko") assertNoHangul(markup, label(name));
    };

    // ProviderSettings initial render (list loading, bundles, usage summary).
    const providerSettings = renderToStaticMarkup(
      React.createElement(ProviderSettings, {}),
    );
    assertClean(providerSettings, "ProviderSettings");
    for (const key of [
      "providers.list.aria",
      "providers.list.title",
      "providers.list.loading",
      "providers.bundles.title",
      "providers.bundles.loading",
      "providers.usage.title",
      "providers.usage.empty",
      "providers.create.title",
    ]) {
      assertRendered(providerSettings, translate(key), label(`ProviderSettings ${key}`));
    }

    // ProviderCard (OpenAI-compatible) renders localized badges, meta and actions.
    const card = renderProviderCard(providerItem());
    assertClean(card, "ProviderCard");
    for (const [key, params] of [
      ["providers.card.llmSlot", undefined],
      ["providers.card.default", undefined],
      ["providers.card.type", { type: translate("providers.adapter.openaiCompatible") }],
      ["providers.card.endpoint", { endpoint: "https://api.example.test/v1" }],
      ["providers.card.queue", { concurrency: 2, buffer: 5 }],
      [
        "providers.card.secret",
        {
          secret: translate("providers.card.secretSet", {
            secretRef: "secret://provider/homelab-ai",
          }),
        },
      ],
      [
        "providers.card.policyWithThreshold",
        { mode: "soft", threshold: 50, metric: "requests", window: "day" },
      ],
      [
        "providers.card.streamingAdapter",
        {
          streaming: translate("providers.card.supported"),
          remoteCancel: translate("providers.card.unsupported"),
        },
      ],
      [
        "providers.card.llmStreaming",
        {
          streaming: translate("providers.card.on"),
          usageReporting: translate("providers.card.off"),
        },
      ],
      ["providers.card.lastError", { error: translate("providers.error.authFailed") }],
      [
        "providers.modelLabel",
        { capability: translate("providers.capability.llm") },
      ],
      ["providers.card.selectModelOption", undefined],
      ["providers.card.customOption", undefined],
      ["providers.card.test", undefined],
      ["providers.card.editOpen", undefined],
      ["providers.card.checkSlot", undefined],
      ["providers.card.delete", undefined],
      ["providers.card.slotStatus", undefined],
    ] as const) {
      assertRendered(
        card,
        translate(key, params as Record<string, string | number> | undefined),
        label(`ProviderCard ${key}`),
      );
    }
    assertRendered(
      card,
      translate("providers.card.slotEpoch", { epoch: 3 }),
      label("ProviderCard slot epoch"),
    );
    assertRendered(
      card,
      translate("providers.card.slotRequest", { id: "req-1" }),
      label("ProviderCard slot request"),
    );

    // ProviderCard without discovered models renders the manual model entry copy.
    const manualCard = renderProviderCard(
      providerItem({
        capability: {
          settings: {
            supports_streaming: true,
            supports_usage_reporting: false,
            supports_remote_cancel: false,
          },
          schema_version: 1,
          text_models: [],
          supports_streaming: true,
          supports_remote_cancel: false,
          supports_usage_reporting: false,
          last_tested_at: null,
          last_test_status: "untested",
          last_test_error_code: null,
          last_test_latency_ms: null,
        },
      }),
    );
    assertClean(manualCard, "ProviderCard(manual)");
    for (const key of ["providers.card.modelPlaceholder", "providers.card.saveModel"]) {
      assertRendered(manualCard, translate(key), label(`ProviderCard(manual) ${key}`));
    }

    // Disabled ProviderCard exposes the localized inactive badge and note.
    const disabledCard = renderProviderCard(providerItem({ enabled: false }));
    assertClean(disabledCard, "ProviderCard(disabled)");
    assertRendered(disabledCard, translate("providers.card.inactive"), label("disabled badge"));
    assertRendered(
      disabledCard,
      translate("providers.card.disabledNote"),
      label("disabled note"),
    );

    // Decision ProviderCard exposes the localized decision meta, note and button.
    const decisionCard = renderProviderCard(decisionItem());
    assertClean(decisionCard, "ProviderCard(decision)");
    for (const [key, params] of [
      [
        "providers.card.decisionMeta",
        {
          path: "/v1/decisions",
          mode: "evaluate",
          auth: "bearer_token",
          strategy: "default_outcome",
        },
      ],
      ["providers.card.decisionNote", undefined],
      ["providers.card.testDecision", undefined],
      ["providers.card.editOpen", undefined],
    ] as const) {
      assertRendered(
        decisionCard,
        translate(key, params as Record<string, string | number> | undefined),
        label(`Decision ProviderCard ${key}`),
      );
    }

    // DecisionOptionsFields renders localized labels and option copy.
    const decisionFields = renderToStaticMarkup(
      React.createElement(DecisionOptionsFields, {
        idPrefix: "create",
        protocol: "rest_decisions_v1",
        options: {
          ...defaultDecisionOptions("rest_decisions_v1"),
          auth_type: "mtls",
          fallback_strategy: "secondary_provider",
          secondary_provider_key: "backup-provider",
        },
        onChange: () => {},
      }),
    );
    assertClean(decisionFields, "DecisionOptionsFields");
    for (const key of [
      "providers.decision.authTypeLabel",
      "providers.decision.authBearer",
      "providers.decision.authService",
      "providers.decision.authNone",
      "providers.decision.authMtls",
      "providers.decision.caCertLabel",
      "providers.decision.clientCertLabel",
      "providers.decision.clientKeyLabel",
      "providers.decision.pathLabel",
      "providers.decision.evaluateModeLabel",
      "providers.decision.evaluateModeEvaluate",
      "providers.decision.evaluateModeRecord",
      "providers.decision.fallbackStrategyLabel",
      "providers.decision.fallbackDefaultOutcome",
      "providers.decision.fallbackSecondary",
      "providers.decision.fallbackFailFast",
      "providers.decision.secondaryProviderLabel",
      "providers.decision.shadowProviderLabel",
      "providers.decision.piiLabel",
      "providers.decision.routesLabel",
    ]) {
      assertRendered(decisionFields, translate(key), label(`DecisionOptionsFields ${key}`));
    }

    // SecuritySettings renders localized device trust, Passkey, session and recovery copy.
    const security = renderToStaticMarkup(
      React.createElement(SecuritySettings, {
        onChanged: async () => {},
        deviceKeySupported: true,
        deviceStatus,
        initialDevices: devices,
        initialPasskeys: passkeys,
      }),
    );
    assertClean(security, "SecuritySettings");
    for (const key of [
      "security.device.title",
      "security.device.trusted",
      "security.device.assuranceHigh",
      "security.device.stepUpDone",
      "security.device.register",
      "security.passkey.addTitle",
      "security.passkey.nameLabel",
      "security.passkey.addButton",
      "security.devices.title",
      "security.device.state.trusted",
      "security.device.state.expired",
      "security.device.state.pending",
      "security.device.state.revoked",
      "security.device.key.active",
      "security.device.key.revoked",
      "security.device.key.missing",
      "security.device.rename",
      "security.device.revoke",
      "security.passkey.listTitle",
      "security.passkey.refresh",
      "security.passkey.sync.synced",
      "security.passkey.sync.deviceBound",
      "security.passkey.sync.unknown",
      "security.passkey.delete",
      "security.sessions.title",
      "security.actions.logoutAll",
      "security.actions.newRecoveryCodes",
      "security.actions.logout",
    ]) {
      assertRendered(security, translate(key), label(`SecuritySettings ${key}`));
    }
    assertRendered(
      security,
      translate("security.device.lastUsed").split("{time}")[0],
      label("SecuritySettings lastUsed prefix"),
    );
    assertRendered(
      security,
      translate("security.passkey.lastUsed", {
        time: translate("security.passkey.lastUsedNone"),
      }),
      label("SecuritySettings passkey lastUsed"),
    );

    // Other device trust states render localized copy with no Korean leakage.
    const untrusted = renderToStaticMarkup(
      React.createElement(SecuritySettings, {
        onChanged: async () => {},
        deviceKeySupported: true,
        deviceStatus: {
          deviceTrusted: false,
          assuranceLevel: 0,
          stepUpRequired: true,
          deviceKeyState: "none",
        },
      }),
    );
    assertClean(untrusted, "SecuritySettings(untrusted)");
    for (const key of [
      "security.device.untrusted",
      "security.device.assuranceBasic",
      "security.device.stepUpRequired",
    ]) {
      assertRendered(untrusted, translate(key), label(`SecuritySettings(untrusted) ${key}`));
    }

    const unsupported = renderToStaticMarkup(
      React.createElement(SecuritySettings, {
        onChanged: async () => {},
        deviceKeySupported: false,
        deviceStatus: {
          deviceTrusted: false,
          assuranceLevel: 0,
          deviceKeyState: "missing",
        },
      }),
    );
    assertClean(unsupported, "SecuritySettings(unsupported)");
    assertRendered(
      unsupported,
      translate("security.device.unsupported"),
      label("SecuritySettings(unsupported) label"),
    );
    assertRendered(
      unsupported,
      translate("auth.device.unsupported"),
      label("SecuritySettings(unsupported) note"),
    );

    const revoked = renderToStaticMarkup(
      React.createElement(SecuritySettings, {
        onChanged: async () => {},
        deviceKeySupported: true,
        deviceStatus: {
          deviceTrusted: false,
          assuranceLevel: 1,
          deviceKeyState: "revoked",
        },
      }),
    );
    assertClean(revoked, "SecuritySettings(revoked)");
    assertRendered(
      revoked,
      translate("security.device.revoked"),
      label("SecuritySettings(revoked) label"),
    );
    assertRendered(
      revoked,
      translate("security.device.reloginNote"),
      label("SecuritySettings(revoked) note"),
    );

    const missing = renderToStaticMarkup(
      React.createElement(SecuritySettings, {
        onChanged: async () => {},
        deviceKeySupported: true,
        deviceStatus: {
          deviceTrusted: false,
          assuranceLevel: 0,
          deviceKeyState: "missing",
        },
      }),
    );
    assertClean(missing, "SecuritySettings(missing)");
    assertRendered(
      missing,
      translate("security.device.missing"),
      label("SecuritySettings(missing) label"),
    );
    assertRendered(
      missing,
      translate("auth.device.missing"),
      label("SecuritySettings(missing) note"),
    );
  }
});

test("provider and security UI sources contain no hardcoded Korean and keep server messages", () => {
  for (const file of [
    "ProviderSettings.tsx",
    "ProviderCard.tsx",
    "DecisionOptionsFields.tsx",
    "SecuritySettings.tsx",
    "providersApi.ts",
  ]) {
    const source = fs.readFileSync(
      path.resolve(import.meta.dirname, "../src", file),
      "utf8",
    );
    assertNoHangul(stripComments(source), file);
  }

  const providersApiSource = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/providersApi.ts"),
    "utf8",
  );
  assert.ok(
    providersApiSource.includes("payload.message"),
    "providersApi must read the server error message",
  );
  assert.ok(
    !providersApiSource.includes("ERROR_LABELS[payload.code]"),
    "providersApi must not override the server message with a client error label",
  );
});
