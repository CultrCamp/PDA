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
const integrationsDomainModule = await vite.ssrLoadModule(
  "/src/i18n/catalogs/domains/integrations.ts",
);
const integrationsModule = await vite.ssrLoadModule("/src/integrations.ts");
const settingsModule = await vite.ssrLoadModule("/src/IntegrationsSettings.tsx");
const cardModule = await vite.ssrLoadModule("/src/IntegrationCard.tsx");
const createDialogModule = await vite.ssrLoadModule("/src/IntegrationCreateDialog.tsx");
const editFormModule = await vite.ssrLoadModule("/src/IntegrationEditForm.tsx");
const authFieldsModule = await vite.ssrLoadModule("/src/MCPServerAuthFields.tsx");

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

const { integrationsCatalogs } = integrationsDomainModule as {
  integrationsCatalogs: Record<SupportedLocale, Record<string, string>>;
};

const integrations = integrationsModule as {
  KIND_LABELS: Record<string, string>;
  AUTH_TYPE_LABELS: Record<string, string>;
  OAUTH2_FLOW_LABELS: Record<string, string>;
  EFFECT_LABELS: Record<string, string>;
  INTEGRATION_ERROR_LABELS: Record<string, string>;
  effectLabel: (effect: string) => string;
  summarizeToolEffects: (tools: readonly unknown[]) => string;
  authSummary: (item: unknown) => string;
  transportSummary: (item: unknown) => string;
  resolveIntegrationLabel: (item: { source?: string; label: string }) => string;
  integrationErrorMessage: (
    payload: unknown,
    fallback: string,
  ) => { code: string; message: string };
};

const { IntegrationsSettings } = settingsModule as {
  IntegrationsSettings: React.ComponentType<Record<string, never>>;
};
const {
  IntegrationCard,
  IntegrationWidgetList,
  IntegrationPromptList,
  IntegrationResourceLists,
} = cardModule as {
  IntegrationCard: React.ComponentType<{
    item: unknown;
    busy: boolean;
    onUpdate: (id: string, patch: Record<string, unknown>) => Promise<unknown>;
    onDelete: (item: unknown) => Promise<void>;
    onRefreshManifest: (item: unknown) => Promise<void>;
  }>;
  IntegrationWidgetList: React.ComponentType<{ widgets: readonly unknown[] }>;
  IntegrationPromptList: React.ComponentType<{ prompts: readonly unknown[] }>;
  IntegrationResourceLists: React.ComponentType<{
    resources: readonly unknown[];
    templates: readonly unknown[];
  }>;
};
const { IntegrationCreateDialog } = createDialogModule as {
  IntegrationCreateDialog: React.ComponentType<{
    error: string;
    busy: boolean;
    onClose: () => void;
    onCreate: (payload: unknown) => Promise<void>;
  }>;
};
const { IntegrationEditForm } = editFormModule as {
  IntegrationEditForm: React.ComponentType<{
    item: unknown;
    busy: boolean;
    onSave: (patch: Record<string, unknown>) => Promise<void>;
  }>;
};
const { MCPServerAuthFields } = authFieldsModule as {
  MCPServerAuthFields: React.ComponentType<Record<string, unknown>>;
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

function integrationItem(overrides: Record<string, unknown> = {}) {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    owner_id: "00000000-0000-0000-0000-000000000002",
    label: "monitoring",
    kind: "mcp_http",
    source: "user",
    endpoint: "https://mcp.example.test/mcp",
    command: null,
    args: [],
    cwd: null,
    secret_ref: null,
    has_secret: false,
    auth_type: "none",
    auth_header: null,
    auth_query_param: null,
    oauth2_flow: "client_credentials",
    oauth2_authorization_url: null,
    oauth2_token_url: null,
    oauth2_client_id: null,
    oauth2_scope: null,
    enabled: true,
    config_schema: {},
    server_fingerprint: null,
    created_at: "2026-12-30T00:00:00Z",
    updated_at: "2026-12-30T00:00:00Z",
    ...overrides,
  };
}

function oauth2Item(overrides: Record<string, unknown> = {}) {
  return integrationItem({
    has_secret: true,
    auth_type: "oauth2",
    oauth2_flow: "authorization_code",
    oauth2_authorization_url: "https://auth.example.test/authorize",
    oauth2_token_url: "https://auth.example.test/token",
    oauth2_client_id: "client",
    ...overrides,
  });
}

function renderCard(item: unknown): string {
  return renderToStaticMarkup(
    React.createElement(IntegrationCard, {
      item,
      busy: false,
      onUpdate: async () => item,
      onDelete: async () => {},
      onRefreshManifest: async () => {},
    }),
  );
}

test("integrations catalogs share keys, placeholders and no Hangul outside ko", () => {
  const baseKeys = Object.keys(integrationsCatalogs.ko).sort();
  assert.ok(baseKeys.length > 0);
  for (const key of baseKeys) {
    assert.ok(key.startsWith("integrations."), `key must be namespaced: ${key}`);
  }
  const placeholderSets = (value: string): string[] =>
    [...value.matchAll(/\{([A-Za-z0-9_]+)\}/g)].map((match) => match[1]).sort();
  for (const locale of LOCALES) {
    const catalog = integrationsCatalogs[locale];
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
        placeholderSets(integrationsCatalogs.ko[key]),
        `${locale}.${key} placeholders`,
      );
    }
  }
});

test("integrations keys are wired into all locale catalogs and t()", () => {
  const keys = Object.keys(integrationsCatalogs.ko);
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    for (const key of keys) {
      const expected = integrationsCatalogs[locale][key];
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

test("integration helpers localize at call time in all five locales", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    for (const [kind, value] of Object.entries(integrations.KIND_LABELS)) {
      assert.ok(value.length > 0, label(`kind ${kind}`));
      if (locale !== "ko") assertNoHangul(value, label(`kind ${kind}`));
    }
    for (const [authType, value] of Object.entries(integrations.AUTH_TYPE_LABELS)) {
      assert.ok(value.length > 0, label(`auth ${authType}`));
      if (locale !== "ko") assertNoHangul(value, label(`auth ${authType}`));
    }
    for (const [flow, value] of Object.entries(integrations.OAUTH2_FLOW_LABELS)) {
      assert.ok(value.length > 0, label(`flow ${flow}`));
      if (locale !== "ko") assertNoHangul(value, label(`flow ${flow}`));
    }
    for (const [effect, value] of Object.entries(integrations.EFFECT_LABELS)) {
      assert.ok(value.length > 0, label(`effect ${effect}`));
      if (locale !== "ko") assertNoHangul(value, label(`effect ${effect}`));
    }
    for (const [code, value] of Object.entries(integrations.INTEGRATION_ERROR_LABELS)) {
      assert.ok(value.length > 0, label(`error ${code}`));
      if (locale !== "ko") assertNoHangul(value, label(`error ${code}`));
    }

    assert.equal(
      integrations.effectLabel("calendar_write"),
      translate("integrations.effect.calendarWrite"),
      label("effectLabel"),
    );
    assert.equal(
      integrations.effectLabel("future_effect"),
      "future_effect",
      label("unknown effect"),
    );

    assert.equal(
      integrations.summarizeToolEffects([]),
      translate("integrations.tools.none"),
      label("summarize empty"),
    );
    const summary = integrations.summarizeToolEffects([
      { effect: "server_read" },
      { effect: "server_write" },
    ]);
    assert.equal(
      summary,
      translate("integrations.tools.summary", {
        count: 2,
        effects: `${translate("integrations.effect.serverRead")}, ${translate(
          "integrations.effect.serverWrite",
        )}`,
      }),
      label("summarize tools"),
    );
    if (locale !== "ko") assertNoHangul(summary, label("summarize tools"));

    const authSummary = integrations.authSummary(
      oauth2Item({ oauth2_flow: "authorization_code", oauth2_client_id: "client-id" }),
    );
    assert.ok(authSummary.includes("client-id"), label("authSummary client id"));
    assert.ok(
      authSummary.includes(translate("integrations.authType.oauth2")),
      label("authSummary oauth2"),
    );
    assert.ok(
      authSummary.includes(translate("integrations.oauthFlow.authorizationCode")),
      label("authSummary flow"),
    );
    if (locale !== "ko") assertNoHangul(authSummary, label("authSummary"));

    assert.equal(
      integrations.transportSummary(integrationItem({ endpoint: null })),
      translate("integrations.transport.endpointUnset"),
      label("transport http unset"),
    );
    assert.equal(
      integrations.transportSummary(
        integrationItem({ kind: "mcp_stdio", command: null, args: [] }),
      ),
      translate("integrations.transport.commandUnset"),
      label("transport stdio unset"),
    );
    assert.equal(
      integrations.transportSummary(integrationItem({ kind: "native" })),
      translate("integrations.transport.nativeAdapter"),
      label("transport native"),
    );
    for (const transport of [
      integrations.transportSummary(integrationItem({ endpoint: null })),
      integrations.transportSummary(
        integrationItem({ kind: "mcp_stdio", command: null, args: [] }),
      ),
      integrations.transportSummary(integrationItem({ kind: "native" })),
    ]) {
      if (locale !== "ko") assertNoHangul(transport, label("transport"));
    }
  }
});

test("bundled integration labels translate while user-defined names stay verbatim", () => {
  const bundledLabels: Array<[string, string]> = [
    ["시계", "integrations.bundled.clock"],
    ["clock", "integrations.bundled.clock"],
    ["달력", "integrations.bundled.calendar"],
    ["calendar", "integrations.bundled.calendar"],
    ["일정", "integrations.bundled.schedule"],
    ["schedule", "integrations.bundled.schedule"],
  ];
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;
    for (const [stored, key] of bundledLabels) {
      const resolved = integrations.resolveIntegrationLabel({
        source: "bundled",
        label: stored,
      });
      assert.equal(resolved, translate(key), label(`bundled ${stored}`));
      if (locale !== "ko") assertNoHangul(resolved, label(`bundled ${stored}`));
    }
    assert.equal(
      integrations.resolveIntegrationLabel({
        source: "bundled",
        label: "custom bundled name",
      }),
      "custom bundled name",
      label("unknown bundled label"),
    );
    // User-defined integration names are never translated.
    for (const stored of ["시계", "달력", "일정", "clock", "monitoring"]) {
      assert.equal(
        integrations.resolveIntegrationLabel({ source: "user", label: stored }),
        stored,
        label(`user label ${stored}`),
      );
    }
    assert.equal(
      integrations.resolveIntegrationLabel({ label: "시계" }),
      "시계",
      label("missing source stays verbatim"),
    );
  }
});

test("integrationErrorMessage localizes mapped codes and preserves server details", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const mapped = integrations.integrationErrorMessage(
      { code: "endpoint_not_allowed" },
      "fallback",
    );
    assert.equal(mapped.code, "endpoint_not_allowed", label("mapped code"));
    assert.equal(
      mapped.message,
      translate("integrations.errorCode.endpointNotAllowed"),
      label("mapped message"),
    );
    if (locale !== "ko") assertNoHangul(mapped.message, label("mapped message"));

    const unknown = integrations.integrationErrorMessage(
      { code: "unknown_code", message: "Server supplied detail" },
      "fallback",
    );
    assert.equal(unknown.code, "unknown_code", label("unknown code"));
    assert.equal(unknown.message, "Server supplied detail", label("server detail"));

    const blank = integrations.integrationErrorMessage(
      { code: "unknown_code", message: "   " },
      "fallback",
    );
    assert.equal(blank.message, "fallback", label("blank message fallback"));

    assert.deepEqual(
      integrations.integrationErrorMessage(null, "fallback"),
      { code: "integration_request_failed", message: "fallback" },
      label("null payload"),
    );
  }
});

test("ProviderSettings renders bundled MCP labels through resolveIntegrationLabel", () => {
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/ProviderSettings.tsx"),
    "utf8",
  );
  assert.ok(
    source.includes('import { resolveIntegrationLabel } from "./integrations"'),
    "ProviderSettings must import resolveIntegrationLabel",
  );
  assert.match(
    source,
    /t\("providers\.bundles\.badge",\s*\{\s*label:\s*resolveIntegrationLabel\(item\)/,
    "bundled MCP badge must resolve the localized integration label",
  );
});

test("integration UI and helper sources contain no hardcoded Korean literals", () => {
  for (const file of [
    "integrations.ts",
    "integrationsApi.ts",
    "IntegrationsSettings.tsx",
    "IntegrationCard.tsx",
    "IntegrationCreateDialog.tsx",
    "IntegrationEditForm.tsx",
    "MCPServerAuthFields.tsx",
  ]) {
    const source = fs.readFileSync(
      path.resolve(import.meta.dirname, "../src", file),
      "utf8",
    );
    assertNoHangul(source, file);
  }
});

test("integration screens render localized copy in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const createMarkup = renderToStaticMarkup(
      React.createElement(IntegrationCreateDialog, {
        error: "",
        busy: false,
        onClose: () => {},
        onCreate: async () => {},
      }),
    );
    assertRendered(createMarkup, translate("integrations.create.title"), label("create title"));
    assertRendered(
      createMarkup,
      translate("integrations.create.note"),
      label("create note"),
    );
    if (locale !== "ko") assertNoHangul(createMarkup, label("IntegrationCreateDialog"));

    const editMarkup = renderToStaticMarkup(
      React.createElement(IntegrationEditForm, {
        item: oauth2Item(),
        busy: false,
        onSave: async () => {},
      }),
    );
    assertRendered(editMarkup, translate("integrations.edit.save"), label("edit save"));
    assertRendered(
      editMarkup,
      translate("integrations.edit.secretLabel"),
      label("edit secret label"),
    );
    if (locale !== "ko") assertNoHangul(editMarkup, label("IntegrationEditForm"));

    const authMarkup = renderToStaticMarkup(
      React.createElement(MCPServerAuthFields, {
        idPrefix: "test",
        value: {
          authType: "oauth2",
          authHeader: "",
          authQueryParam: "",
          oauth2Flow: "authorization_code",
          oauth2AuthorizationUrl: "",
          oauth2TokenUrl: "",
          oauth2ClientId: "",
          oauth2Scope: "",
        },
        onChange: () => {},
        secret: "",
        onSecretChange: () => {},
        secretLabel: translate("integrations.create.secretLabel"),
        secretRequired: false,
        secretPlaceholder: translate("integrations.create.secretPlaceholder"),
        hasStoredSecret: true,
        clearSecret: false,
        onClearSecretChange: () => {},
      }),
    );
    assertRendered(
      authMarkup,
      translate("integrations.auth.summary"),
      label("auth summary"),
    );
    assertRendered(
      authMarkup,
      translate("integrations.auth.noteOAuth2"),
      label("auth oauth2 note"),
    );
    if (locale !== "ko") assertNoHangul(authMarkup, label("MCPServerAuthFields"));

    const cardMarkup = renderCard(oauth2Item());
    assertRendered(cardMarkup, translate("integrations.card.secretStored"), label("card secret"));
    assertRendered(
      cardMarkup,
      translate("integrations.card.manifestRefreshTitle"),
      label("card manifest title"),
    );
    if (locale !== "ko") assertNoHangul(cardMarkup, label("IntegrationCard"));

    const bundledMarkup = renderCard(
      integrationItem({ source: "bundled", label: "시계", auth_type: "none" }),
    );
    const localizedClock = translate("integrations.bundled.clock");
    assertRendered(bundledMarkup, localizedClock, label("bundled clock"));
    assertRendered(
      bundledMarkup,
      translate("integrations.card.bundledNote"),
      label("bundled note"),
    );
    if (locale !== "ko") assertNoHangul(bundledMarkup, label("bundled IntegrationCard"));

    const userNamedMarkup = renderCard(
      integrationItem({ source: "user", label: "시계", auth_type: "none" }),
    );
    assertRendered(userNamedMarkup, "시계", label("user integration name"));
    if (locale !== "ko") {
      assert.ok(
        !userNamedMarkup.includes(escapeHtml(localizedClock)),
        label("user integration name must not be translated"),
      );
    }

    const widgetMarkup = renderToStaticMarkup(
      React.createElement(IntegrationWidgetList, {
        widgets: [
          {
            widget_id: "clock.time",
            mode: "template",
            template: null,
            guideline: null,
            params_schema: {},
            version: 1,
            template_hash: "a".repeat(64),
            enabled: false,
            origin: "neutral",
          },
        ],
      }),
    );
    assertRendered(
      widgetMarkup,
      translate("integrations.widget.modeTemplate"),
      label("widget template"),
    );
    assertRendered(
      widgetMarkup,
      translate("integrations.card.badgeDisabled"),
      label("widget disabled"),
    );
    if (locale !== "ko") assertNoHangul(widgetMarkup, label("IntegrationWidgetList"));

    const promptMarkup = renderToStaticMarkup(
      React.createElement(IntegrationPromptList, {
        prompts: [
          {
            integration_id: "int-1",
            name: "review",
            title: "",
            description: "",
            arguments: [{ name: "code", description: "", required: true }],
            enabled: false,
          },
        ],
      }),
    );
    assertRendered(
      promptMarkup,
      translate("integrations.prompt.arguments", { arguments: "code*" }),
      label("prompt arguments"),
    );
    if (locale !== "ko") assertNoHangul(promptMarkup, label("IntegrationPromptList"));

    const resourceMarkup = renderToStaticMarkup(
      React.createElement(IntegrationResourceLists, {
        resources: [
          {
            integration_id: "int-1",
            uri: "contained://servers",
            name: "Managed servers",
            title: "",
            description: "",
            mime_type: "application/json",
            enabled: true,
          },
        ],
        templates: [
          {
            integration_id: "int-1",
            uri_template: "contained://servers/{name}",
            name: "Server detail",
            title: "",
            description: "",
            mime_type: "application/json",
            enabled: false,
          },
        ],
      }),
    );
    assertRendered(
      resourceMarkup,
      translate("integrations.card.resourceTemplates"),
      label("resource templates"),
    );
    if (locale !== "ko") assertNoHangul(resourceMarkup, label("IntegrationResourceLists"));

    const settingsMarkup = renderToStaticMarkup(
      React.createElement(IntegrationsSettings, {}),
    );
    assertRendered(
      settingsMarkup,
      translate("integrations.settings.listTitle"),
      label("settings title"),
    );
    assertRendered(
      settingsMarkup,
      translate("integrations.settings.loading"),
      label("settings loading"),
    );
    if (locale !== "ko") assertNoHangul(settingsMarkup, label("IntegrationsSettings"));
  }
});
