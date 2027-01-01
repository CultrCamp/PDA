import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import type {
  IntegrationItem,
  IntegrationPromptItem,
  IntegrationResourceItem,
  IntegrationResourceTemplateItem,
  WidgetSpecItem,
} from "../src/integrations.ts";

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

const cardModule = await vite.ssrLoadModule("/src/IntegrationCard.tsx");
const { IntegrationCard, IntegrationPromptList, IntegrationResourceLists, IntegrationWidgetList } =
  cardModule as {
    IntegrationCard: React.ComponentType<{
      item: IntegrationItem;
      busy: boolean;
      onUpdate: (id: string, patch: Record<string, unknown>) => Promise<IntegrationItem>;
      onDelete: (item: IntegrationItem) => Promise<void>;
      onRefreshManifest: (item: IntegrationItem) => Promise<void>;
    }>;
    IntegrationPromptList: React.ComponentType<{
      prompts: readonly IntegrationPromptItem[];
    }>;
    IntegrationResourceLists: React.ComponentType<{
      resources: readonly IntegrationResourceItem[];
      templates: readonly IntegrationResourceTemplateItem[];
    }>;
    IntegrationWidgetList: React.ComponentType<{
      widgets: readonly WidgetSpecItem[];
    }>;
  };

function integrationItem(overrides: Partial<IntegrationItem> = {}): IntegrationItem {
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

test("IntegrationWidgetList keeps mode, version and disabled badges without placement", () => {
  const widgets: WidgetSpecItem[] = [
    {
      widget_id: "clock.time",
      mode: "template",
      template: "<p>{{ local }}</p>",
      guideline: null,
      params_schema: {},
      version: 2,
      template_hash: "a".repeat(64),
      enabled: true,
    },
    {
      widget_id: "legacy-card",
      mode: "guideline",
      template: null,
      guideline: "show a table",
      params_schema: {},
      version: 1,
      template_hash: "b".repeat(64),
      enabled: false,
    },
  ];
  const legacyPayloads = widgets.map((widget, index) => ({
    ...widget,
    ...(index === 0 ? { placement: "screen" } : { placement: "inline" }),
  }));

  const html = renderToStaticMarkup(
    React.createElement(IntegrationWidgetList, { widgets: legacyPayloads }),
  );

  assert.match(html, /clock\.time/);
  assert.match(html, /<span class="badge">템플릿<\/span>/);
  assert.match(html, /<span class="badge">v2<\/span>/);
  assert.match(html, /<span class="badge">가이드라인<\/span>/);
  assert.match(html, /<span class="badge">v1<\/span>/);
  assert.match(html, /<span class="badge">비활성<\/span>/);
  assert.doesNotMatch(html, /화면/);
  assert.doesNotMatch(html, /인라인/);
});

function manifestButton(html: string): string {
  const match = html.match(
    /<button[^>]*aria-label="monitoring 매니페스트 다시 읽기"[^>]*>[\s\S]*?<\/button>/,
  );
  assert.ok(match, "manifest refresh button should render");
  return match[0];
}

test("IntegrationCard puts the manifest refresh button in the header next to the name", () => {
  const html = renderToStaticMarkup(
    React.createElement(IntegrationCard, {
      item: integrationItem(),
      busy: false,
      onUpdate: async () => integrationItem(),
      onDelete: async () => {},
      onRefreshManifest: async () => {},
    }),
  );
  const header = html.indexOf('class="provider-card-header"');
  const titleRow = html.indexOf('class="provider-card-title-row"');
  const name = html.indexOf("<strong>monitoring</strong>");
  const button = html.indexOf("매니페스트 다시 읽기");
  const badges = html.indexOf('class="provider-badges"');
  const actions = html.indexOf('class="provider-actions"');
  assert.ok(
    header >= 0 &&
      header < titleRow &&
      titleRow < name &&
      name < button &&
      button < badges &&
      badges < actions,
  );
  const markup = manifestButton(html);
  assert.match(markup, /<svg[^>]*aria-hidden="true"[^>]*>[\s\S]*?<\/svg><\/button>/);
  assert.doesNotMatch(markup, /disabled/);
  assert.doesNotMatch(markup, /integration-manifest-spin/);
});

test("IntegrationCard disables the manifest refresh button when the integration is inactive", () => {
  const html = renderToStaticMarkup(
    React.createElement(IntegrationCard, {
      item: integrationItem({ enabled: false }),
      busy: false,
      onUpdate: async () => integrationItem(),
      onDelete: async () => {},
      onRefreshManifest: async () => {},
    }),
  );
  assert.match(manifestButton(html), /disabled=""/);
});

test("IntegrationPromptList renders prompt name, arguments and disabled badge", () => {
  const prompts: IntegrationPromptItem[] = [
    {
      integration_id: "00000000-0000-0000-0000-000000000001",
      name: "review",
      title: "Code review",
      description: "Review the code",
      arguments: [
        { name: "code", description: "Code", required: true },
        { name: "language", description: "Language", required: false },
      ],
      enabled: true,
    },
    {
      integration_id: "00000000-0000-0000-0000-000000000001",
      name: "draft",
      title: "",
      description: "",
      arguments: [],
      enabled: false,
    },
  ];
  const html = renderToStaticMarkup(
    React.createElement(IntegrationPromptList, { prompts }),
  );
  assert.match(html, /<strong>review<\/strong>/);
  assert.match(html, /Code review/);
  assert.match(html, /Review the code/);
  assert.match(html, /code\*, language/);
  assert.match(html, /<span class="badge">비활성<\/span>/);
});

test("IntegrationResourceLists renders resources and resource templates", () => {
  const resources: IntegrationResourceItem[] = [
    {
      integration_id: "00000000-0000-0000-0000-000000000001",
      uri: "contained://servers",
      name: "Managed servers",
      title: "",
      description: "Server list",
      mime_type: "application/json",
      enabled: true,
    },
  ];
  const templates: IntegrationResourceTemplateItem[] = [
    {
      integration_id: "00000000-0000-0000-0000-000000000001",
      uri_template: "contained://servers/{name}",
      name: "Server detail",
      title: "",
      description: "",
      mime_type: "application/json",
      enabled: false,
    },
  ];
  const html = renderToStaticMarkup(
    React.createElement(IntegrationResourceLists, { resources, templates }),
  );
  assert.match(html, /Managed servers/);
  assert.match(html, /contained:\/\/servers/);
  assert.match(html, /application\/json/);
  assert.match(html, /리소스 템플릿/);
  assert.match(html, /Server detail/);
  assert.match(html, /contained:\/\/servers\/\{name\}/);
  assert.match(html, /<span class="badge">비활성<\/span>/);
});

test("IntegrationCard renders the user_mcp effect label badge for a user MCP tool", async () => {
  const toolsServer = await createServer({
    configFile: false,
    root: path.resolve(import.meta.dirname, ".."),
    logLevel: "error",
    server: { middlewareMode: true, watch: null, ws: false, hmr: false },
    optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
    plugins: [
      {
        name: "stub-integration-resource",
        enforce: "pre",
        resolveId(source: string) {
          if (source.endsWith("useIntegrationResource")) {
            return "\0stub:useIntegrationResource";
          }
          return null;
        },
        load(id: string) {
          if (id !== "\0stub:useIntegrationResource") return null;
          return `
const tools = [
  {
    integration_id: "00000000-0000-0000-0000-000000000001",
    name: "custom_tool",
    description: "",
    schema_hash: "",
    effect: "user_mcp",
    enabled: true,
  },
];
export function useIntegrationResourceResponse(_id, endpoint) {
  const data =
    endpoint === "resources"
      ? { items: [], templates: [] }
      : { items: endpoint === "tools" ? tools : [] };
  return {
    open: endpoint === "tools",
    loading: false,
    error: "",
    data,
    toggle() {},
    reload: async () => {},
  };
}
export function useIntegrationResource(id, endpoint) {
  const response = useIntegrationResourceResponse(id, endpoint);
  return { ...response, items: response.data.items };
}
`;
        },
      },
    ],
  });
  try {
    const module = await toolsServer.ssrLoadModule("/src/IntegrationCard.tsx");
    const { IntegrationCard: MockedIntegrationCard } = module as {
      IntegrationCard: React.ComponentType<{
        item: IntegrationItem;
        busy: boolean;
        onUpdate: (id: string, patch: Record<string, unknown>) => Promise<IntegrationItem>;
        onDelete: (item: IntegrationItem) => Promise<void>;
        onRefreshManifest: (item: IntegrationItem) => Promise<void>;
      }>;
    };
    const html = renderToStaticMarkup(
      React.createElement(MockedIntegrationCard, {
        item: integrationItem(),
        busy: false,
        onUpdate: async () => integrationItem(),
        onDelete: async () => {},
        onRefreshManifest: async () => {},
      }),
    );
    assert.match(
      html,
      /<strong>custom_tool<\/strong><span class="badge">사용자 MCP<\/span>/,
    );
  } finally {
    await toolsServer.close();
  }
});
