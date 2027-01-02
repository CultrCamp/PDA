import assert from "node:assert/strict";
import test from "node:test";
import { INTEGRATION_ERROR_LABELS } from "../src/integrations.ts";
import type { IntegrationItem } from "../src/integrations.ts";
import {
  MAIL_MCP_DISCOVERY_FAILED_MESSAGE,
  buildMailMCPCreatePayload,
  buildMailMCPUpdatePayload,
  createInitialMailMCPForm,
  isMailMCPDiscoveryFailure,
  isMailMCPIntegration,
  mailMCPAccountIds,
  mailMCPErrorMessage,
  summarizeMailMCPs,
  suggestMailMCPLabel,
  validateMailMCPForm,
} from "../src/mailMcp.ts";
import type { MailMCPFormState } from "../src/mailMcp.ts";
import {
  MailRequestError,
  createMailMCP,
  setMailReauthHandler,
  updateMailMCP,
} from "../src/mailApi.ts";

function integration(overrides: Partial<IntegrationItem> = {}): IntegrationItem {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    owner_id: "00000000-0000-0000-0000-000000000002",
    label: "메일 MCP",
    kind: "mcp_stdio",
    source: "user",
    endpoint: null,
    command: "/opt/pda/bin/pda-mail-mcp",
    args: ["--transport", "stdio", "--config", "/opt/pda/config.yaml"],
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
    config_schema: {
      mail_mcp: true,
      widget_enabled: false,
      account_ids: [],
    },
    server_fingerprint: null,
    created_at: "2026-12-27T00:00:00Z",
    updated_at: "2026-12-27T00:00:00Z",
    ...overrides,
  };
}

function plainIntegration(overrides: Partial<IntegrationItem> = {}): IntegrationItem {
  return integration({
    id: "00000000-0000-0000-0000-000000000003",
    label: "monitoring",
    kind: "mcp_http",
    endpoint: "https://mcp.example.test/mcp",
    command: null,
    args: [],
    config_schema: {},
    ...overrides,
  });
}

function form(overrides: Partial<MailMCPFormState> = {}): MailMCPFormState {
  return {
    label: "메일 MCP",
    scopeMode: "all",
    accountIds: [],
    enabled: true,
    ...overrides,
  };
}

test("integration error labels cover mail MCP server errors without paths or secrets", () => {
  for (const code of [
    "mail_mcp_executable_unavailable",
    "mail_mcp_config_unavailable",
    "mail_mcp_managed_fields_immutable",
    "not_mail_mcp_integration",
  ]) {
    const message = INTEGRATION_ERROR_LABELS[code];
    assert.ok(message && message.length > 0, `missing label for ${code}`);
    assert.equal(message.includes("/"), false);
    assert.equal(message.includes("secret"), false);
  }
});

test("isMailMCPIntegration and mailMCPAccountIds read config_schema safely", () => {
  const item = integration({
    config_schema: {
      mail_mcp: true,
      account_ids: ["acc-1", "acc-2"],
    },
  });
  assert.equal(isMailMCPIntegration(item), true);
  assert.deepEqual(mailMCPAccountIds(item), ["acc-1", "acc-2"]);

  assert.equal(isMailMCPIntegration(integration({ config_schema: {} })), false);
  assert.equal(
    isMailMCPIntegration(integration({ config_schema: { mail_mcp: "yes" } })),
    false,
  );
  assert.deepEqual(mailMCPAccountIds(integration({ config_schema: {} })), []);
  assert.deepEqual(
    mailMCPAccountIds(
      integration({
        config_schema: { account_ids: "acc-1" },
      }),
    ),
    [],
  );
  assert.deepEqual(
    mailMCPAccountIds(
      integration({
        config_schema: { account_ids: ["acc-1", 42, null, "  ", "acc-2"] },
      }),
    ),
    ["acc-1", "acc-2"],
  );
});

test("summarizeMailMCPs counts only mail MCP integrations and active ones", () => {
  assert.deepEqual(summarizeMailMCPs([]), {
    total: 0,
    active: 0,
    text: "메일 MCP 통합 0개 · 활성 0개",
  });

  const items = [
    integration({ id: "a", enabled: true }),
    integration({ id: "b", enabled: true }),
    plainIntegration(),
  ];
  assert.deepEqual(summarizeMailMCPs(items), {
    total: 2,
    active: 2,
    text: "메일 MCP 통합 2개 · 활성 2개",
  });

  const mixed = [
    integration({ id: "a", enabled: true }),
    integration({ id: "b", enabled: false }),
    plainIntegration(),
  ];
  assert.deepEqual(summarizeMailMCPs(mixed), {
    total: 2,
    active: 1,
    text: "메일 MCP 통합 2개 · 활성 1개",
  });
});

test("suggestMailMCPLabel proposes unique names based on existing mail MCP count", () => {
  assert.equal(suggestMailMCPLabel([]), "메일 MCP");

  assert.equal(
    suggestMailMCPLabel([integration({ label: "메일 MCP" })]),
    "메일 MCP 2",
  );
  assert.equal(
    suggestMailMCPLabel([
      integration({ label: "메일 MCP" }),
      integration({ label: "메일 MCP 2" }),
    ]),
    "메일 MCP 3",
  );

  // Any existing integration label blocks a candidate regardless of case/trim.
  assert.equal(
    suggestMailMCPLabel([plainIntegration({ label: "  메일 mcp " })]),
    "메일 MCP 2",
  );
  assert.equal(
    suggestMailMCPLabel([
      plainIntegration({ label: "메일 MCP" }),
      plainIntegration({ label: "메일 MCP 2" }),
    ]),
    "메일 MCP 3",
  );
  assert.equal(
    suggestMailMCPLabel([
      integration({ label: "메일 MCP" }),
      plainIntegration({ label: "메일 MCP 2" }),
    ]),
    "메일 MCP 3",
  );
});

test("createInitialMailMCPForm builds create and edit state", () => {
  assert.deepEqual(createInitialMailMCPForm([]), {
    label: "메일 MCP",
    scopeMode: "all",
    accountIds: [],
    enabled: true,
  });

  assert.deepEqual(
    createInitialMailMCPForm([integration({ label: "메일 MCP" })]),
    {
      label: "메일 MCP 2",
      scopeMode: "all",
      accountIds: [],
      enabled: true,
    },
  );

  const allAccounts = integration({
    label: "전체",
    enabled: false,
    config_schema: { mail_mcp: true, account_ids: [] },
  });
  assert.deepEqual(createInitialMailMCPForm([allAccounts], allAccounts), {
    label: "전체",
    scopeMode: "all",
    accountIds: [],
    enabled: false,
  });

  const selected = integration({
    label: "선택",
    enabled: true,
    config_schema: { mail_mcp: true, account_ids: ["acc-1", "acc-2"] },
  });
  assert.deepEqual(createInitialMailMCPForm([selected], selected), {
    label: "선택",
    scopeMode: "selected",
    accountIds: ["acc-1", "acc-2"],
    enabled: true,
  });
});

test("validateMailMCPForm requires a trimmed label and selected accounts when scoped", () => {
  assert.deepEqual(validateMailMCPForm(form({ label: "" })), {
    label: "이름을 입력해 주세요.",
  });
  assert.deepEqual(validateMailMCPForm(form({ label: "   " })), {
    label: "이름을 입력해 주세요.",
  });
  assert.deepEqual(validateMailMCPForm(form({ label: "a".repeat(64) })), {});
  assert.deepEqual(validateMailMCPForm(form({ label: "a".repeat(65) })), {
    label: "이름은 64자 이하로 입력해 주세요.",
  });
  assert.deepEqual(validateMailMCPForm(form()), {});
  assert.deepEqual(
    validateMailMCPForm(form({ scopeMode: "selected", accountIds: [] })),
    { accountIds: "메일 계정을 하나 이상 선택해 주세요." },
  );
  assert.deepEqual(
    validateMailMCPForm(form({ scopeMode: "selected", accountIds: ["  "] })),
    { accountIds: "메일 계정을 하나 이상 선택해 주세요." },
  );
  assert.deepEqual(
    validateMailMCPForm(form({ scopeMode: "selected", accountIds: ["acc-1"] })),
    {},
  );
});

test("buildMailMCPCreatePayload trims the label and dedupes selected accounts", () => {
  assert.deepEqual(
    buildMailMCPCreatePayload(
      form({ label: "  메일 MCP  ", scopeMode: "all", accountIds: ["acc-1"] }),
    ),
    { label: "메일 MCP", account_ids: [], enabled: true },
  );

  assert.deepEqual(
    buildMailMCPCreatePayload(
      form({
        label: " 업무 메일 ",
        scopeMode: "selected",
        accountIds: [" acc-1 ", "acc-2", "acc-1", "", "   "],
        enabled: false,
      }),
    ),
    {
      label: "업무 메일",
      account_ids: ["acc-1", "acc-2"],
      enabled: false,
    },
  );
});

test("buildMailMCPUpdatePayload sends only changed fields and clears scope when switching to all", () => {
  const original = integration({
    label: "메일 MCP",
    enabled: true,
    config_schema: { mail_mcp: true, account_ids: ["acc-1", "acc-2"] },
  });
  const initial = createInitialMailMCPForm([original], original);
  assert.deepEqual(buildMailMCPUpdatePayload(initial, original), {});

  // Reordering the same account set is not a change.
  assert.deepEqual(
    buildMailMCPUpdatePayload(
      { ...initial, accountIds: ["acc-2", "acc-1"] },
      original,
    ),
    {},
  );

  assert.deepEqual(
    buildMailMCPUpdatePayload({ ...initial, label: "  새 이름  " }, original),
    { label: "새 이름" },
  );
  assert.deepEqual(
    buildMailMCPUpdatePayload({ ...initial, enabled: false }, original),
    { enabled: false },
  );
  assert.deepEqual(
    buildMailMCPUpdatePayload(
      { ...initial, scopeMode: "selected", accountIds: ["acc-2"] },
      original,
    ),
    { account_ids: ["acc-2"] },
  );

  // Switching from specific accounts to "all" must send an explicit empty array.
  assert.deepEqual(
    buildMailMCPUpdatePayload(
      { ...initial, scopeMode: "all", accountIds: ["acc-1", "acc-2"] },
      original,
    ),
    { account_ids: [] },
  );

  const allAccounts = integration({
    label: "메일 MCP",
    enabled: true,
    config_schema: { mail_mcp: true, account_ids: [] },
  });
  const allInitial = createInitialMailMCPForm([allAccounts], allAccounts);
  assert.deepEqual(buildMailMCPUpdatePayload(allInitial, allAccounts), {});
  assert.deepEqual(
    buildMailMCPUpdatePayload(
      { ...allInitial, scopeMode: "selected", accountIds: ["acc-1"] },
      allAccounts,
    ),
    { account_ids: ["acc-1"] },
  );
});

test("isMailMCPDiscoveryFailure recognizes discovery_failed errors", () => {
  assert.equal(
    isMailMCPDiscoveryFailure(
      new MailRequestError("discovery_failed", "failed", 503),
    ),
    true,
  );
  assert.equal(isMailMCPDiscoveryFailure({ code: "discovery_failed" }), true);
  assert.equal(
    isMailMCPDiscoveryFailure(
      new MailRequestError("integration_label_conflict", "conflict", 409),
    ),
    false,
  );
  assert.equal(isMailMCPDiscoveryFailure(new Error("discovery_failed")), false);
  assert.equal(isMailMCPDiscoveryFailure(null), false);
});

test("mailMCPErrorMessage maps errors to safe Korean copy", () => {
  assert.equal(
    mailMCPErrorMessage(
      new MailRequestError("integration_label_conflict", "conflict", 409),
    ),
    "같은 이름의 MCP 통합이 이미 있습니다.",
  );
  assert.equal(
    mailMCPErrorMessage(
      new MailRequestError("discovery_failed", "failed", 503),
    ),
    MAIL_MCP_DISCOVERY_FAILED_MESSAGE,
  );
  assert.equal(MAIL_MCP_DISCOVERY_FAILED_MESSAGE, "통합은 저장되었지만 도구 발견을 완료하지 못했습니다");
  assert.equal(
    mailMCPErrorMessage(
      new MailRequestError("mail_mcp_executable_unavailable", "raw", 503),
    ),
    "메일 MCP 실행 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  );
  assert.equal(
    mailMCPErrorMessage(
      new MailRequestError("mail_mcp_config_unavailable", "raw", 503),
    ),
    "메일 MCP 설정 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  );
  assert.equal(
    mailMCPErrorMessage(
      new MailRequestError("mail_mcp_managed_fields_immutable", "raw", 422),
    ),
    "메일 MCP 통합의 실행 설정은 서버가 관리하므로 변경할 수 없습니다.",
  );
  assert.equal(
    mailMCPErrorMessage(
      new MailRequestError("not_mail_mcp_integration", "raw", 422),
    ),
    "메일 MCP 통합만 수정할 수 있습니다.",
  );
  assert.equal(
    mailMCPErrorMessage(
      new MailRequestError("step_up_required", "raw", 403),
    ),
    "본인 확인이 필요합니다. Passkey로 다시 확인해 주세요.",
  );
  assert.equal(
    mailMCPErrorMessage(new MailRequestError("unknown", "raw", 401)),
    "로그인이 필요합니다. 다시 로그인해 주세요.",
  );
  assert.equal(
    mailMCPErrorMessage(new MailRequestError("forbidden", "raw", 403)),
    "이 작업을 수행할 권한이 없습니다.",
  );
  assert.equal(
    mailMCPErrorMessage(new MailRequestError("unknown", "raw", 404)),
    "요청한 메일 MCP 통합을 찾을 수 없습니다.",
  );
  assert.equal(
    mailMCPErrorMessage(new MailRequestError("unknown", "raw", 409)),
    "같은 이름의 MCP 통합이 이미 있습니다.",
  );
  assert.equal(
    mailMCPErrorMessage(new MailRequestError("unknown", "raw", 422)),
    "입력값을 확인해 주세요.",
  );
  assert.equal(
    mailMCPErrorMessage(new MailRequestError("unknown", "raw", 503)),
    "메일 MCP 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
  );
  assert.equal(
    mailMCPErrorMessage(new MailRequestError("unknown", "raw", 500)),
    "메일 MCP 요청을 처리할 수 없습니다.",
  );
  assert.equal(mailMCPErrorMessage(null), "메일 MCP 요청을 처리할 수 없습니다.");

  const secret = "super-secret-token";
  const path = "/opt/pda/private/config.yaml";
  for (const error of [
    new MailRequestError("unknown", `${secret} ${path}`, 500),
    new MailRequestError("mail_mcp_config_unavailable", `${secret} ${path}`, 503),
    new Error(`${secret} ${path}`),
  ]) {
    const message = mailMCPErrorMessage(error);
    assert.equal(message.includes(secret), false);
    assert.equal(message.includes(path), false);
  }
});

type RecordedCall = {
  url: string;
  init: RequestInit;
  headers: Headers;
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function withFetchStub<T>(
  handler: (call: RecordedCall) => Response | Promise<Response>,
  run: (calls: RecordedCall[], setCookie: (value: string) => void) => Promise<T>,
): Promise<T> {
  const originalFetch = globalThis.fetch;
  const originalDocument = (globalThis as { document?: unknown }).document;
  const calls: RecordedCall[] = [];
  let cookie = "__Host-pda-csrf=test-csrf";
  const setCookie = (value: string) => {
    cookie = value;
  };
  (globalThis as { document?: unknown }).document = {
    get cookie() {
      return cookie;
    },
  };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : input.url;
    const call: RecordedCall = {
      url,
      init: init ?? {},
      headers: new Headers(init?.headers),
    };
    calls.push(call);
    return handler(call);
  }) as typeof fetch;
  try {
    return await run(calls, setCookie);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: unknown }).document;
    } else {
      (globalThis as { document?: unknown }).document = originalDocument;
    }
  }
}

test("mail MCP API client posts create and patches update with CSRF and no-store", async () => {
  const item = integration({
    config_schema: { mail_mcp: true, account_ids: ["acc-1"] },
  });
  await withFetchStub(
    (call) => {
      const method = (call.init.method ?? "GET").toUpperCase();
      if (call.url === "/api/v1/mail/mcp" && method === "POST") {
        return jsonResponse(item, 201);
      }
      if (call.url === "/api/v1/mail/mcp/integration%2F1" && method === "PATCH") {
        return jsonResponse(item);
      }
      return jsonResponse({ code: "not_found", message: "missing" }, 404);
    },
    async (calls) => {
      const created = await createMailMCP({
        label: "메일 MCP",
        account_ids: ["acc-1"],
        enabled: true,
      });
      assert.deepEqual(created, item);
      const createCall = calls[0];
      assert.equal(createCall.init.method, "POST");
      assert.equal(createCall.init.cache, "no-store");
      assert.equal(createCall.headers.get("X-CSRF-Token"), "test-csrf");
      assert.equal(createCall.headers.get("Content-Type"), "application/json");
      assert.deepEqual(JSON.parse(String(createCall.init.body)), {
        label: "메일 MCP",
        account_ids: ["acc-1"],
        enabled: true,
      });

      const updated = await updateMailMCP("integration/1", {
        enabled: false,
        account_ids: [],
      });
      assert.deepEqual(updated, item);
      const updateCall = calls[1];
      assert.equal(updateCall.init.method, "PATCH");
      assert.equal(updateCall.init.cache, "no-store");
      assert.equal(updateCall.headers.get("X-CSRF-Token"), "test-csrf");
      assert.equal(updateCall.headers.get("Content-Type"), "application/json");
      assert.deepEqual(JSON.parse(String(updateCall.init.body)), {
        enabled: false,
        account_ids: [],
      });
    },
  );
});

test("mail MCP API client runs Passkey step-up once and retries with the rotated CSRF token", async () => {
  const item = integration();
  let stepUpCalls = 0;
  let createAttempts = 0;
  let updateAttempts = 0;
  await withFetchStub(
    (call) => {
      const method = (call.init.method ?? "GET").toUpperCase();
      if (call.url === "/api/v1/mail/mcp" && method === "POST") {
        createAttempts += 1;
        if (createAttempts === 1) {
          return jsonResponse(
            { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
            403,
          );
        }
        return jsonResponse(item, 201);
      }
      if (call.url === "/api/v1/mail/mcp/integration%2F1" && method === "PATCH") {
        updateAttempts += 1;
        if (updateAttempts === 1) {
          return jsonResponse(
            { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
            403,
          );
        }
        return jsonResponse(item);
      }
      return jsonResponse({ code: "not_found", message: "missing" }, 404);
    },
    async (calls, setCookie) => {
      setMailReauthHandler(async () => {
        stepUpCalls += 1;
        setCookie(`__Host-pda-csrf=csrf-new-${stepUpCalls}`);
      });
      try {
        assert.deepEqual(
          await createMailMCP({ label: "메일 MCP", account_ids: [], enabled: true }),
          item,
        );
        assert.deepEqual(
          await updateMailMCP("integration/1", { enabled: false }),
          item,
        );
        assert.equal(stepUpCalls, 2);
        assert.deepEqual(
          calls.map((call) => `${call.init.method} ${call.url}`),
          [
            "POST /api/v1/mail/mcp",
            "POST /api/v1/mail/mcp",
            "PATCH /api/v1/mail/mcp/integration%2F1",
            "PATCH /api/v1/mail/mcp/integration%2F1",
          ],
        );
        assert.equal(calls[0].headers.get("X-CSRF-Token"), "test-csrf");
        assert.equal(calls[1].headers.get("X-CSRF-Token"), "csrf-new-1");
        assert.equal(calls[2].headers.get("X-CSRF-Token"), "csrf-new-1");
        assert.equal(calls[3].headers.get("X-CSRF-Token"), "csrf-new-2");
      } finally {
        setMailReauthHandler(null);
      }
    },
  );
});

test("mail MCP API client surfaces a persistent step_up_required after one retry", async () => {
  let stepUpCalls = 0;
  await withFetchStub(
    (call) => {
      const method = (call.init.method ?? "GET").toUpperCase();
      if (call.url === "/api/v1/mail/mcp" && method === "POST") {
        return jsonResponse(
          { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
          403,
        );
      }
      return jsonResponse({ code: "not_found", message: "missing" }, 404);
    },
    async (calls, setCookie) => {
      setMailReauthHandler(async () => {
        stepUpCalls += 1;
        setCookie(`__Host-pda-csrf=csrf-new-${stepUpCalls}`);
      });
      try {
        await assert.rejects(
          createMailMCP({ label: "메일 MCP", account_ids: [], enabled: true }),
          (error: unknown) => {
            assert.ok(error instanceof MailRequestError);
            assert.equal(error.code, "step_up_required");
            assert.equal(error.status, 403);
            return true;
          },
        );
        assert.equal(stepUpCalls, 1);
        assert.equal(calls.length, 2);
      } finally {
        setMailReauthHandler(null);
      }
    },
  );
});
