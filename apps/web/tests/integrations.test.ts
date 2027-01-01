import assert from "node:assert/strict";
import test from "node:test";
import {
  INTEGRATION_ERROR_LABELS,
  KIND_LABELS,
  POST_CREATE_FAILURE_CODES,
  IntegrationRequestError,
  authFormFromIntegration,
  authPayloadFromForm,
  authSummary,
  classifyLoadFailure,
  emptyAuthForm,
  effectLabel,
  formatArgsInput,
  integrationErrorMessage,
  parseArgsInput,
  summarizeToolEffects,
  transportSummary,
} from "../src/integrations.ts";
import type {
  IntegrationItem,
  IntegrationToolItem,
  WidgetSpecItem,
} from "../src/integrations.ts";

function integration(overrides: Partial<IntegrationItem> = {}): IntegrationItem {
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
    created_at: "2026-12-25T00:00:00Z",
    updated_at: "2026-12-25T00:00:00Z",
    ...overrides,
  };
}

function tool(name: string, effect: string): IntegrationToolItem {
  return {
    integration_id: "00000000-0000-0000-0000-000000000001",
    name,
    description: "",
    schema_hash: "",
    effect,
    enabled: true,
  };
}

test("parseArgsInput trims lines and drops blanks", () => {
  assert.deepEqual(parseArgsInput(""), []);
  assert.deepEqual(parseArgsInput("  -m \n\n  server.py  \r\n--port\n"), [
    "-m",
    "server.py",
    "--port",
  ]);
});

test("formatArgsInput round-trips through parseArgsInput", () => {
  const args = ["-m", "mcp_server", "--transport", "stdio"];
  assert.deepEqual(parseArgsInput(formatArgsInput(args)), args);
});

test("transportSummary distinguishes HTTP, STDIO and native adapters", () => {
  assert.equal(transportSummary(integration()), "https://mcp.example.test/mcp");
  assert.equal(transportSummary(integration({ kind: "mcp_http", endpoint: null })), "(서버 주소 미설정)");
  assert.equal(
    transportSummary(
      integration({ kind: "mcp_stdio", endpoint: null, command: "python", args: ["-m", "server"] }),
    ),
    "python -m server",
  );
  assert.equal(
    transportSummary(integration({ kind: "mcp_stdio", command: null, args: [] })),
    "(실행 명령 미설정)",
  );
  assert.equal(transportSummary(integration({ kind: "native", endpoint: null })), "서버 내장 어댑터");
});

test("effectLabel maps known effects and preserves unknown values", () => {
  assert.equal(effectLabel("server_read"), "서버 읽기");
  assert.equal(effectLabel("calendar_write"), "일정 쓰기");
  assert.equal(effectLabel("user_mcp"), "사용자 MCP");
  assert.equal(effectLabel("future_effect"), "future_effect");
});

test("summarizeToolEffects lists unique permission labels", () => {
  assert.equal(summarizeToolEffects([]), "도구 없음");
  assert.equal(
    summarizeToolEffects([tool("status", "server_read"), tool("metrics", "server_read")]),
    "2개 도구 · 서버 읽기",
  );
  assert.equal(
    summarizeToolEffects([tool("status", "server_read"), tool("restart", "server_write")]),
    "2개 도구 · 서버 읽기, 서버 쓰기",
  );
  assert.equal(
    summarizeToolEffects([
      tool("custom_a", "user_mcp"),
      tool("custom_b", "user_mcp"),
      tool("status", "server_read"),
    ]),
    "3개 도구 · 사용자 MCP, 서버 읽기",
  );
});

test("authSummary shows the selected auth mode details", () => {
  assert.equal(authSummary(integration()), "인증 없음");
  assert.equal(authSummary(integration({ auth_type: "bearer" })), "Bearer 토큰");
  assert.equal(
    authSummary(integration({ auth_type: "header", auth_header: "X-API-Key" })),
    "사용자 Header (X-API-Key)",
  );
  assert.equal(
    authSummary(integration({ auth_type: "query", auth_query_param: "api_key" })),
    "쿼리 파라미터 (api_key)",
  );
  assert.equal(
    authSummary(integration({ auth_type: "oauth2", oauth2_client_id: "client-id" })),
    "OAuth2 (Client Credentials) · client-id",
  );
  assert.equal(
    authSummary(
      integration({
        auth_type: "oauth2",
        oauth2_flow: "authorization_code",
        oauth2_client_id: "client-id",
      }),
    ),
    "OAuth2 (Authorization Code (PKCE)) · client-id",
  );
});

test("authPayloadFromForm maps auth fields and omits irrelevant ones", () => {
  assert.deepEqual(authPayloadFromForm(emptyAuthForm(), "mcp_stdio"), {
    auth_type: "none",
  });
  const header = emptyAuthForm("header");
  header.authHeader = " X-API-Key ";
  header.oauth2ClientId = "ignored";
  assert.deepEqual(authPayloadFromForm(header, "mcp_http"), {
    auth_type: "header",
    auth_header: "X-API-Key",
  });
  const oauth = emptyAuthForm("oauth2");
  oauth.oauth2Flow = "authorization_code";
  oauth.oauth2AuthorizationUrl = " https://auth.example.test/authorize ";
  oauth.oauth2TokenUrl = " https://auth.example.test/token ";
  oauth.oauth2ClientId = " client-id ";
  oauth.oauth2Scope = " mcp.read ";
  assert.deepEqual(authPayloadFromForm(oauth, "mcp_http"), {
    auth_type: "oauth2",
    oauth2_flow: "authorization_code",
    oauth2_authorization_url: "https://auth.example.test/authorize",
    oauth2_token_url: "https://auth.example.test/token",
    oauth2_client_id: "client-id",
    oauth2_scope: "mcp.read",
  });
});

test("authFormFromIntegration round-trips OAuth2 flow settings", () => {
  const item = integration({
    auth_type: "oauth2",
    oauth2_flow: "authorization_code",
    oauth2_authorization_url: "https://auth.example.test/authorize",
    oauth2_token_url: "https://auth.example.test/token",
    oauth2_client_id: "client-id",
    oauth2_scope: "mcp.read",
  });
  const form = authFormFromIntegration(item);
  assert.equal(form.oauth2Flow, "authorization_code");
  assert.equal(form.oauth2AuthorizationUrl, "https://auth.example.test/authorize");
  assert.deepEqual(authPayloadFromForm(form, "mcp_http"), {
    auth_type: "oauth2",
    oauth2_flow: "authorization_code",
    oauth2_authorization_url: "https://auth.example.test/authorize",
    oauth2_token_url: "https://auth.example.test/token",
    oauth2_client_id: "client-id",
    oauth2_scope: "mcp.read",
  });
});

test("classifyLoadFailure distinguishes denied, degraded, stale and error", () => {
  assert.equal(
    classifyLoadFailure(new IntegrationRequestError("unauthenticated", "denied", 401), false),
    "denied",
  );
  assert.equal(
    classifyLoadFailure(new IntegrationRequestError("forbidden", "denied", 403), true),
    "denied",
  );
  assert.equal(
    classifyLoadFailure(new IntegrationRequestError("unavailable", "down", 503), true),
    "degraded",
  );
  assert.equal(
    classifyLoadFailure(new IntegrationRequestError("failed", "failed", 500), true),
    "stale",
  );
  assert.equal(
    classifyLoadFailure(new IntegrationRequestError("failed", "failed", 500), false),
    "error",
  );
  assert.equal(classifyLoadFailure(new TypeError("network"), true), "stale");
  assert.equal(classifyLoadFailure(new TypeError("network"), false), "error");
});

test("integrationErrorMessage prefers mapped Korean messages and falls back safely", () => {
  const mapped = integrationErrorMessage(
    { code: "endpoint_not_allowed", message: "raw server text" },
    "fallback",
  );
  assert.equal(mapped.code, "endpoint_not_allowed");
  assert.equal(mapped.message, INTEGRATION_ERROR_LABELS.endpoint_not_allowed);

  const unknown = integrationErrorMessage(
    { code: "unknown_code", message: "서버가 알려 준 메시지" },
    "fallback",
  );
  assert.equal(unknown.code, "unknown_code");
  assert.equal(unknown.message, "서버가 알려 준 메시지");

  assert.deepEqual(integrationErrorMessage(null, "fallback"), {
    code: "integration_request_failed",
    message: "fallback",
  });
  assert.deepEqual(integrationErrorMessage({ detail: [] }, "fallback"), {
    code: "integration_request_failed",
    message: "fallback",
  });
});

test("post-create discovery failures are classified so the UI can keep the saved integration", () => {
  assert.equal(POST_CREATE_FAILURE_CODES.has("discovery_failed"), true);
  assert.equal(POST_CREATE_FAILURE_CODES.has("widget_discovery_failed"), false);
  assert.equal(POST_CREATE_FAILURE_CODES.has("integration_label_conflict"), false);
  assert.equal(POST_CREATE_FAILURE_CODES.has("endpoint_not_allowed"), false);
});

test("kind labels cover every supported transport", () => {
  assert.deepEqual(Object.keys(KIND_LABELS).sort(), ["mcp_http", "mcp_stdio", "native"]);
});

test("WidgetSpecItem carries mode, version and enabled without placement", () => {
  const widget: WidgetSpecItem = {
    widget_id: "clock.time",
    mode: "template",
    template: "<p>{{ local }}</p>",
    guideline: null,
    params_schema: {},
    version: 1,
    template_hash: "a".repeat(64),
    enabled: false,
  };
  assert.equal(Object.hasOwn(widget, "placement"), false);
  assert.deepEqual(Object.keys(widget).sort(), [
    "enabled",
    "guideline",
    "mode",
    "params_schema",
    "template",
    "template_hash",
    "version",
    "widget_id",
  ]);
});
