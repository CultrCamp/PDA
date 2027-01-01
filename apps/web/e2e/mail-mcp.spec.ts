import { createHash, randomUUID } from "node:crypto";
import { createServer } from "node:http";
import type { IncomingMessage, Server, ServerResponse } from "node:http";
import type { ChildProcess } from "node:child_process";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import type { Locator, Page, Response } from "@playwright/test";
import {
  apiRequest,
  completeRealSetup,
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

const WORK_USERNAME = "work-secret-user@example.test";
const WORK_PASSWORD = "WorkSuperSecret!99";
const NOTIFY_USERNAME = "notify-secret-user@example.test";
const NOTIFY_PASSWORD = "NotifySuperSecret!88";
const SECRET_VALUES = [
  WORK_USERNAME,
  WORK_PASSWORD,
  NOTIFY_USERNAME,
  NOTIFY_PASSWORD,
] as const;
const ALLOWLIST_ADDRESS = "trusted@example.test";
const MAIL_TOOL_NAMES = [
  "mail_list_accounts",
  "mail_search",
  "mail_get",
  "mail_mark_read",
  "mail_send",
] as const;

const DESKTOP_SCREENSHOT = "test-results/mail-mcp-desktop.png";
const MOBILE_SCREENSHOT = "test-results/mail-mcp-mobile.png";

type ChatMessage = {
  role?: string;
  content?: unknown;
  tool_call_id?: string;
  tool_calls?: unknown;
};

type ChatToolDefinition = {
  type?: string;
  function?: {
    name?: string;
    parameters?: unknown;
  };
};

type ChatRequestBody = {
  model?: string;
  stream?: boolean;
  messages?: ChatMessage[];
  tools?: ChatToolDefinition[];
};

type CapturedChatRequest = {
  model: string;
  stream: boolean;
  toolNames: string[];
  messages: Array<{ role: string; content: string; toolCallId: string | null }>;
};

type ToolTrigger = {
  alias: string;
  arguments: Record<string, unknown>;
};

type ToolCallProvider = {
  endpoint: string;
  requests: CapturedChatRequest[];
  toolResults: string[];
  configureTrigger: (trigger: ToolTrigger) => void;
  waitForToolResult: (timeoutMs?: number) => Promise<string>;
  waitForFinalReply: (timeoutMs?: number) => Promise<void>;
  stop: () => Promise<void>;
};

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function toolAlias(toolId: string): string {
  const digest = createHash("sha256")
    .update(toolId, "utf8")
    .digest("hex")
    .slice(0, 12);
  const prefix =
    toolId
      .replace(/[^A-Za-z0-9_-]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 40) || "tool";
  return `${prefix}_${digest}`.slice(0, 64);
}

function messageText(content: unknown): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    return content
      .map((part) => {
        if (typeof part === "string") return part;
        if (part !== null && typeof part === "object") {
          const text = (part as { text?: unknown }).text;
          if (typeof text === "string") return text;
        }
        return "";
      })
      .join("");
  }
  return "";
}

function readRequestBody(request: IncomingMessage): Promise<string> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    request.on("data", (chunk: Buffer) => chunks.push(chunk));
    request.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    request.on("error", reject);
  });
}

function withTimeout<T>(
  promise: Promise<T>,
  timeoutMs: number,
  label: string,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error(`timed out waiting for ${label}`));
    }, timeoutMs);
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      (error: unknown) => {
        clearTimeout(timer);
        reject(error);
      },
    );
  });
}

/**
 * Loopback OpenAI-compatible provider used as the external AI service stand-in
 * (the real server always requires a configured provider). It records the
 * model-facing tool catalog and can emit one scripted tool call so the real
 * chat worker exercises the server tool policy path.
 */
async function startToolCallProvider(): Promise<ToolCallProvider> {
  const requests: CapturedChatRequest[] = [];
  const toolResults: string[] = [];
  let trigger: ToolTrigger | null = null;
  let triggered = false;
  let toolCallReplies = 0;
  let finalReplySent = false;
  const toolResultWaiters: Array<(value: string) => void> = [];
  const finalReplyWaiters: Array<() => void> = [];

  function writeTextReply(response: ServerResponse, body: ChatRequestBody): void {
    const model =
      typeof body.model === "string" && body.model !== ""
        ? body.model
        : "synthetic-chat";
    const text = "확인 응답입니다.";
    if (body.stream !== true) {
      const payload = {
        id: "chatcmpl-mail-mcp-e2e",
        object: "chat.completion",
        model,
        choices: [
          {
            index: 0,
            message: { role: "assistant", content: text },
            finish_reason: "stop",
          },
        ],
        usage: { prompt_tokens: 3, completion_tokens: 2, total_tokens: 5 },
      };
      const encoded = JSON.stringify(payload);
      response.writeHead(200, {
        "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(encoded),
        Connection: "close",
      });
      response.end(encoded);
      return;
    }
    response.writeHead(200, {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache",
      Connection: "close",
    });
    const chunks = [
      {
        id: "chatcmpl-mail-mcp-e2e",
        object: "chat.completion.chunk",
        model,
        choices: [{ index: 0, delta: { content: "확인 " }, finish_reason: null }],
      },
      {
        id: "chatcmpl-mail-mcp-e2e",
        object: "chat.completion.chunk",
        model,
        choices: [
          { index: 0, delta: { content: "응답입니다." }, finish_reason: null },
        ],
      },
      {
        id: "chatcmpl-mail-mcp-e2e",
        object: "chat.completion.chunk",
        model,
        choices: [{ index: 0, delta: {}, finish_reason: "stop" }],
        usage: { prompt_tokens: 3, completion_tokens: 2, total_tokens: 5 },
      },
    ];
    for (const chunk of chunks) {
      response.write(`data: ${JSON.stringify(chunk)}\n\n`);
    }
    response.write("data: [DONE]\n\n");
    response.end();
  }

  function writeToolCallReply(
    response: ServerResponse,
    body: ChatRequestBody,
    call: ToolTrigger,
  ): void {
    const model =
      typeof body.model === "string" && body.model !== ""
        ? body.model
        : "synthetic-chat";
    response.writeHead(200, {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache",
      Connection: "close",
    });
    const first = {
      id: "chatcmpl-mail-mcp-e2e",
      object: "chat.completion.chunk",
      model,
      choices: [
        {
          index: 0,
          delta: {
            role: "assistant",
            tool_calls: [
              {
                index: 0,
                id: "call_mail_scope_1",
                type: "function",
                function: {
                  name: call.alias,
                  arguments: JSON.stringify(call.arguments),
                },
              },
            ],
          },
          finish_reason: null,
        },
      ],
    };
    const second = {
      id: "chatcmpl-mail-mcp-e2e",
      object: "chat.completion.chunk",
      model,
      choices: [{ index: 0, delta: {}, finish_reason: "tool_calls" }],
      usage: { prompt_tokens: 3, completion_tokens: 2, total_tokens: 5 },
    };
    response.write(`data: ${JSON.stringify(first)}\n\n`);
    response.write(`data: ${JSON.stringify(second)}\n\n`);
    response.write("data: [DONE]\n\n");
    response.end();
  }

  async function handle(
    request: IncomingMessage,
    response: ServerResponse,
  ): Promise<void> {
    const url = request.url ?? "/";
    if (request.method === "GET" && url.startsWith("/v1/models")) {
      const payload = {
        object: "list",
        data: [
          { id: "synthetic-chat", object: "model" },
          { id: "synthetic-vision", object: "model" },
        ],
      };
      const encoded = JSON.stringify(payload);
      response.writeHead(200, {
        "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(encoded),
        Connection: "close",
      });
      response.end(encoded);
      return;
    }
    if (request.method === "POST" && url.startsWith("/v1/chat/completions")) {
      const raw = await readRequestBody(request);
      let body: ChatRequestBody = {};
      try {
        const parsed: unknown = JSON.parse(raw);
        if (parsed !== null && typeof parsed === "object") {
          body = parsed as ChatRequestBody;
        }
      } catch {
        body = {};
      }
      const messages = Array.isArray(body.messages) ? body.messages : [];
      const toolNames = Array.isArray(body.tools)
        ? body.tools
            .map((tool) => tool.function?.name ?? "")
            .filter((name): name is string => name !== "")
        : [];
      const capturedMessages = messages.map((message) => ({
        role: typeof message.role === "string" ? message.role : "",
        content: messageText(message.content),
        toolCallId:
          typeof message.tool_call_id === "string" ? message.tool_call_id : null,
      }));
      requests.push({
        model: typeof body.model === "string" ? body.model : "",
        stream: body.stream === true,
        toolNames,
        messages: capturedMessages,
      });
      const toolMessages = capturedMessages.filter(
        (message) => message.role === "tool",
      );
      for (const message of toolMessages) {
        if (!toolResults.includes(message.content)) {
          toolResults.push(message.content);
        }
      }
      if (toolMessages.length > 0) {
        const latest = toolResults[toolResults.length - 1] ?? "";
        while (toolResultWaiters.length > 0) {
          toolResultWaiters.shift()?.(latest);
        }
      }
      const hasToolMessage = toolMessages.length > 0;
      if (
        !hasToolMessage &&
        body.stream === true &&
        trigger !== null &&
        !triggered &&
        toolNames.includes(trigger.alias)
      ) {
        triggered = true;
        toolCallReplies += 1;
        writeToolCallReply(response, body, trigger);
        return;
      }
      writeTextReply(response, body);
      if (hasToolMessage) {
        finalReplySent = true;
        while (finalReplyWaiters.length > 0) {
          finalReplyWaiters.shift()?.();
        }
      }
      return;
    }
    response.writeHead(404, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ error: { message: "not found" } }));
  }

  const server: Server = createServer((request, response) => {
    void handle(request, response).catch(() => {
      response.writeHead(500, { "Content-Type": "application/json" });
      response.end(JSON.stringify({ error: { message: "provider error" } }));
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  if (address === null || typeof address === "string") {
    throw new Error("tool-call provider did not bind a TCP port");
  }
  const endpoint = `http://127.0.0.1:${address.port}/v1`;

  return {
    endpoint,
    requests,
    toolResults,
    configureTrigger(next: ToolTrigger) {
      trigger = next;
      triggered = false;
    },
    waitForToolResult(timeoutMs = 60_000) {
      if (toolResults.length > 0) {
        return Promise.resolve(toolResults[toolResults.length - 1] ?? "");
      }
      return withTimeout(
        new Promise<string>((resolve) => {
          toolResultWaiters.push(resolve);
        }),
        timeoutMs,
        "chat tool result",
      ).catch((error: unknown) => {
        const summary = requests.map((request) => ({
          stream: request.stream,
          toolCount: request.toolNames.length,
          toolNames: request.toolNames.length > 0 ? request.toolNames : undefined,
          roles: request.messages.map((message) => message.role),
        }));
        throw new Error(
          `${error instanceof Error ? error.message : String(error)}; toolCallReplies=${toolCallReplies}; triggerAlias=${trigger?.alias ?? "none"}; providerRequests=${JSON.stringify(summary)}`,
        );
      });
    },
    waitForFinalReply(timeoutMs = 60_000) {
      if (finalReplySent) return Promise.resolve();
      return withTimeout(
        new Promise<void>((resolve) => {
          finalReplyWaiters.push(resolve);
        }),
        timeoutMs,
        "chat final reply",
      );
    },
    async stop() {
      server.closeAllConnections();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    },
  };
}

function bodyCode(bodyText: string | null): string | null {
  if (bodyText === null || bodyText === "") return null;
  try {
    const parsed: unknown = JSON.parse(bodyText);
    if (parsed !== null && typeof parsed === "object") {
      const code = (parsed as { code?: unknown }).code;
      return typeof code === "string" ? code : null;
    }
  } catch {
    return null;
  }
  return null;
}

function mailAccountsSection(page: Page): Locator {
  return page.locator('section[aria-label="메일 계정"]');
}

function allowlistSection(page: Page): Locator {
  return page.locator('section[aria-label="수신자 화이트리스트"]');
}

function mailMcpSection(page: Page): Locator {
  return page.locator('section[aria-label="메일 MCP"]');
}

function accountCard(page: Page, label: string): Locator {
  return page.locator(".mail-account-card").filter({
    has: page
      .locator("strong")
      .filter({ hasText: new RegExp(`^${escapeRegExp(label)}$`) }),
  });
}

function integrationCard(page: Page, label: string): Locator {
  return page.locator(".integration-card").filter({
    has: page
      .locator(".provider-card-title-row strong")
      .filter({ hasText: new RegExp(`^${escapeRegExp(label)}$`) }),
  });
}

function accountDialog(page: Page, title: "메일 계정 추가" | "메일 계정 수정"): Locator {
  return page.getByRole("dialog", { name: title, exact: true });
}

function mailMcpDialog(page: Page, title: "메일 MCP 추가" | "메일 MCP 수정"): Locator {
  return page.getByRole("dialog", { name: title, exact: true });
}

type EndpointFormInput = {
  host: string;
  port: string;
  tls?: boolean;
  username?: string;
  password?: string;
};

type AccountFormInput = {
  label: string;
  mode: "smtp_imap" | "smtp" | "imap";
  read?: boolean;
  write?: boolean;
  smtp?: EndpointFormInput;
  imap?: EndpointFormInput;
};

async function fillEndpointGroup(
  dialog: Locator,
  legend: "SMTP" | "IMAP",
  input: EndpointFormInput,
): Promise<void> {
  const group = dialog.getByRole("group", { name: legend, exact: true });
  await expect(group).toBeVisible();
  await group.getByLabel("호스트", { exact: true }).fill(input.host);
  await group.getByLabel("포트", { exact: true }).fill(input.port);
  const tls = group.getByLabel("TLS", { exact: true });
  if (input.tls === false) {
    await tls.uncheck();
  } else if (input.tls === true) {
    await tls.check();
  }
  if (input.username !== undefined) {
    await group.getByLabel("사용자 이름", { exact: true }).fill(input.username);
  }
  if (input.password !== undefined) {
    await group.getByLabel("비밀번호", { exact: true }).fill(input.password);
  }
}

async function fillAccountDialog(
  dialog: Locator,
  input: AccountFormInput,
): Promise<void> {
  await dialog.getByLabel("이름", { exact: true }).fill(input.label);
  await dialog.getByLabel("모드", { exact: true }).selectOption(input.mode);
  if (input.read === true) {
    await dialog.getByLabel("읽기", { exact: true }).check();
  }
  if (input.write === true) {
    await dialog.getByLabel("쓰기", { exact: true }).check();
  }
  if (input.smtp !== undefined) {
    await fillEndpointGroup(dialog, "SMTP", input.smtp);
  }
  if (input.imap !== undefined) {
    await fillEndpointGroup(dialog, "IMAP", input.imap);
  }
}

async function waitForIntegrationsReady(page: Page): Promise<void> {
  await expect(page.getByRole("heading", { name: "연동 · MCP" })).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.locator(".mail-accounts-settings")).toHaveAttribute(
    "data-async-state",
    /^(ready|empty)$/,
    { timeout: 30_000 },
  );
  await expect(page.locator(".integration-settings")).toHaveAttribute(
    "data-async-state",
    "ready",
    { timeout: 30_000 },
  );
}

async function ensureToolsPanel(card: Locator, label: string): Promise<Locator> {
  const region = card.getByRole("region", { name: `${label} 도구 목록` });
  if (!(await region.isVisible().catch(() => false))) {
    const show = card.getByRole("button", { name: "도구 보기", exact: true });
    if ((await show.count()) > 0) {
      await show.click();
    }
  }
  await expect(region).toBeVisible({ timeout: 20_000 });
  return region;
}

async function assertNoHorizontalOverflow(
  page: Page,
  label: string,
): Promise<void> {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(
    metrics.scrollWidth,
    `${label}: scrollWidth ${metrics.scrollWidth} <= innerWidth ${metrics.innerWidth}`,
  ).toBeLessThanOrEqual(metrics.innerWidth);
}

test("owner manages mail accounts, allowlist, and two concurrent mail MCP integrations on the real server", async ({
  page,
}) => {
  test.setTimeout(240_000);
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  let toolProvider: ToolCallProvider | undefined;
  try {
    toolProvider = await startToolCallProvider();
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    const serverLogChunks: string[] = [];
    const captureLog = (chunk: string) => {
      serverLogChunks.push(chunk);
      if (serverLogChunks.length > 4000) serverLogChunks.shift();
    };
    child.stdout?.setEncoding("utf8");
    child.stderr?.setEncoding("utf8");
    child.stdout?.on("data", captureLog);
    child.stderr?.on("data", captureLog);

    const consoleErrors: Array<{ text: string; url: string }> = [];
    const requestFailures: string[] = [];
    const unexpectedResponses: string[] = [];
    const expectedStepUpResponses: string[] = [];
    const expectedDuplicateResponses: string[] = [];
    const responseBodies: Array<{ url: string; status: number; body: string }> = [];
    const pendingResponseTasks: Array<Promise<void>> = [];

    page.on("console", (message) => {
      if (message.type() !== "error") return;
      consoleErrors.push({ text: message.text(), url: message.location().url });
    });
    page.on("requestfailed", (request) => {
      const pathname = new URL(request.url()).pathname;
      if (pathname === "/api/v1/setup/bootstrap/status") {
        // Navigation aborts the optional bootstrap probe; the app treats 404 as absent.
        return;
      }
      requestFailures.push(
        `requestfailed ${request.method()} ${request.url()} ${request.failure()?.errorText ?? ""}`,
      );
    });
    page.on("response", (response: Response) => {
      const task = (async () => {
        const status = response.status();
        const request = response.request();
        const method = request.method();
        const url = response.url();
        const pathname = new URL(url).pathname;
        const contentType = (
          response.headers()["content-type"] ?? ""
        ).toLowerCase();
        const isStream =
          contentType.includes("text/event-stream") ||
          pathname === "/api/v1/events/stream" ||
          pathname === "/api/v1/events/ws";
        const isBinary =
          /^(image|audio|video|font)\//.test(contentType) ||
          /^application\/(octet-stream|wasm|pdf|zip|gzip)/.test(contentType) ||
          pathname.startsWith("/assets/") ||
          pathname === "/sw.js";
        let bodyText: string | null = null;
        if (
          !isBinary &&
          !isStream &&
          method !== "HEAD" &&
          status !== 204 &&
          status !== 304
        ) {
          try {
            bodyText = await response.text();
          } catch {
            bodyText = null;
          }
        }
        if (bodyText !== null) {
          responseBodies.push({ url, status, body: bodyText });
        }
        if (status < 400) return;
        if (
          status === 404 &&
          method === "GET" &&
          pathname === "/api/v1/setup/bootstrap/status"
        ) {
          return;
        }
        const code = bodyCode(bodyText);
        if (
          status === 403 &&
          code !== null &&
          (code === "step_up_required" || code === "reauth_required") &&
          (pathname.startsWith("/api/v1/mail/") ||
            pathname.startsWith("/api/v1/integrations"))
        ) {
          expectedStepUpResponses.push(`${status} ${method} ${pathname}`);
          return;
        }
        if (
          status === 409 &&
          code === "mail_account_label_conflict" &&
          method === "POST" &&
          pathname === "/api/v1/mail/accounts"
        ) {
          expectedDuplicateResponses.push(`${status} ${method} ${pathname}`);
          return;
        }
        unexpectedResponses.push(`${status} ${method} ${url}`);
      })();
      pendingResponseTasks.push(task);
    });

    const providerId = await prepareOwnerAndProvider(page, meta, {
      endpoint: toolProvider.endpoint,
    });
    await completeRealSetup(page, providerId);

    await page.goto(`${meta.origin}/settings/integrations`);
    await expect(page.getByRole("heading", { name: "연동 · MCP" })).toBeVisible();
    await expect(page.locator(".mail-accounts-settings")).toHaveAttribute(
      "data-async-state",
      "empty",
      { timeout: 30_000 },
    );
    await waitForIntegrationsReady(page);
    await expect(page.locator("body")).not.toContainText(
      /테스트\s*모드|시험\s*모드|test\s*mode/i,
    );

    // --- Mail accounts: empty state, empty allowlist warning ---
    const accountsSection = mailAccountsSection(page);
    const allowlist = allowlistSection(page);
    await expect(
      accountsSection.getByText(
        "등록된 메일 계정이 없습니다. + 버튼으로 메일 계정을 추가해 주세요.",
        { exact: true },
      ),
    ).toBeVisible();
    const emptyAllowlistWarning = allowlist.getByText(
      "화이트리스트가 비어 있어 메일을 보낼 수 없습니다.",
      { exact: true },
    );
    await expect(emptyAllowlistWarning).toBeVisible();
    await expect(mailMcpSection(page).getByText("메일 MCP 통합 0개 · 활성 0개", { exact: true })).toBeVisible();

    const addAccountButton = accountsSection.getByRole("button", {
      name: "새 메일 계정 추가",
      exact: true,
    });

    // Account 1: SMTP+IMAP with credentials.
    await addAccountButton.click();
    let createDialog = accountDialog(page, "메일 계정 추가");
    await expect(createDialog).toBeVisible();
    // Field-level input errors stay inside the modal.
    await createDialog.getByLabel("이름", { exact: true }).fill("   ");
    await fillEndpointGroup(createDialog, "SMTP", {
      host: "smtp.work.example.test",
      port: "587",
    });
    await fillEndpointGroup(createDialog, "IMAP", {
      host: "imap.work.example.test",
      port: "993",
    });
    await createDialog.getByRole("button", { name: "추가", exact: true }).click();
    await expect(
      createDialog.getByRole("alert").filter({ hasText: "이름을 입력해 주세요." }),
    ).toBeVisible();
    await expect(createDialog).toBeVisible();
    await fillAccountDialog(createDialog, {
      label: "업무 메일",
      mode: "smtp_imap",
      read: true,
      write: true,
      smtp: {
        host: "smtp.work.example.test",
        port: "587",
        tls: true,
        username: WORK_USERNAME,
        password: WORK_PASSWORD,
      },
      imap: {
        host: "imap.work.example.test",
        port: "993",
        tls: true,
        username: WORK_USERNAME,
        password: WORK_PASSWORD,
      },
    });
    await createDialog.getByRole("button", { name: "추가", exact: true }).click();
    await expect(createDialog).toBeHidden({ timeout: 30_000 });
    await expect(
      page.getByRole("status").filter({ hasText: "업무 메일 메일 계정을 추가했습니다." }),
    ).toBeVisible();
    const workAccountCard = accountCard(page, "업무 메일");
    await expect(workAccountCard).toBeVisible();
    await expect(workAccountCard.getByText("SMTP+IMAP", { exact: true })).toBeVisible();
    await expect(
      workAccountCard.locator(".badge").filter({ hasText: /^활성$/ }),
    ).toBeVisible();
    await expect(workAccountCard.getByText("읽기 허용", { exact: true })).toBeVisible();
    await expect(workAccountCard.getByText("쓰기 허용", { exact: true })).toBeVisible();
    await expect(
      workAccountCard.getByText(
        "SMTP: smtp.work.example.test · 포트 587 · TLS 켜짐 · 자격 증명 저장됨",
        { exact: true },
      ),
    ).toBeVisible();
    await expect(
      workAccountCard.getByText(
        "IMAP: imap.work.example.test · 포트 993 · TLS 켜짐 · 자격 증명 저장됨",
        { exact: true },
      ),
    ).toBeVisible();

    // Account 2: SMTP only.
    await addAccountButton.click();
    createDialog = accountDialog(page, "메일 계정 추가");
    await expect(createDialog).toBeVisible();
    await fillAccountDialog(createDialog, {
      label: "알림 메일",
      mode: "smtp",
      read: true,
      write: true,
      smtp: {
        host: "smtp.notify.example.test",
        port: "587",
        tls: true,
        username: NOTIFY_USERNAME,
        password: NOTIFY_PASSWORD,
      },
    });
    await expect(createDialog.getByRole("group", { name: "IMAP", exact: true })).toHaveCount(0);
    await createDialog.getByRole("button", { name: "추가", exact: true }).click();
    await expect(createDialog).toBeHidden({ timeout: 30_000 });
    await expect(
      page.getByRole("status").filter({ hasText: "알림 메일 메일 계정을 추가했습니다." }),
    ).toBeVisible();
    const notifyAccountCard = accountCard(page, "알림 메일");
    await expect(notifyAccountCard).toBeVisible();
    await expect(notifyAccountCard.getByText("SMTP만", { exact: true })).toBeVisible();
    await expect(
      notifyAccountCard.getByText(
        "SMTP: smtp.notify.example.test · 포트 587 · TLS 켜짐 · 자격 증명 저장됨",
        { exact: true },
      ),
    ).toBeVisible();
    await expect(notifyAccountCard.getByText(/^IMAP:/)).toHaveCount(0);

    // Duplicate name error stays inside the modal; Escape restores focus to the opener.
    await addAccountButton.focus();
    await page.keyboard.press("Enter");
    createDialog = accountDialog(page, "메일 계정 추가");
    await expect(createDialog).toBeVisible();
    await fillAccountDialog(createDialog, {
      label: "업무 메일",
      mode: "smtp_imap",
      smtp: { host: "smtp.duplicate.example.test", port: "587" },
      imap: { host: "imap.duplicate.example.test", port: "993" },
    });
    await createDialog.getByRole("button", { name: "추가", exact: true }).click();
    await expect(
      createDialog
        .getByRole("alert")
        .filter({ hasText: "같은 이름의 메일 계정이 이미 있습니다." }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(createDialog).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(createDialog).toBeHidden();
    await expect(addAccountButton).toBeFocused();
    await expect(accountCard(page, "업무 메일")).toHaveCount(1);

    // Edit Account 2 with blank password: save succeeds and credentials stay stored.
    await notifyAccountCard.getByRole("button", { name: "수정", exact: true }).click();
    const editAccountDialog = accountDialog(page, "메일 계정 수정");
    await expect(editAccountDialog).toBeVisible();
    const editSmtp = editAccountDialog.getByRole("group", { name: "SMTP", exact: true });
    await expect(editSmtp.getByLabel("사용자 이름", { exact: true })).toHaveValue("");
    await expect(editSmtp.getByLabel("비밀번호", { exact: true })).toHaveValue("");
    await expect(editSmtp.getByLabel("비밀번호", { exact: true })).toHaveAttribute(
      "placeholder",
      "변경 시에만 입력",
    );
    await editAccountDialog.getByRole("button", { name: "저장", exact: true }).click();
    await expect(editAccountDialog).toBeHidden({ timeout: 30_000 });
    await expect(
      page.getByRole("status").filter({ hasText: "알림 메일 메일 계정을 수정했습니다." }),
    ).toBeVisible();
    await expect(accountCard(page, "알림 메일")).toContainText("자격 증명 저장됨");

    // Add and delete a temporary third account.
    await addAccountButton.click();
    createDialog = accountDialog(page, "메일 계정 추가");
    await expect(createDialog).toBeVisible();
    await fillAccountDialog(createDialog, {
      label: "임시 메일",
      mode: "smtp",
      smtp: { host: "smtp.temp.example.test", port: "587" },
    });
    await createDialog.getByRole("button", { name: "추가", exact: true }).click();
    await expect(createDialog).toBeHidden({ timeout: 30_000 });
    const tempAccountCard = accountCard(page, "임시 메일");
    await expect(tempAccountCard).toBeVisible();
    await tempAccountCard.getByRole("button", { name: "삭제", exact: true }).click();
    await expect(tempAccountCard).toHaveCount(0, { timeout: 20_000 });
    await expect(
      page.getByRole("status").filter({ hasText: "임시 메일 메일 계정을 삭제했습니다." }),
    ).toBeVisible();
    await expect(accountsSection.locator(".mail-account-card")).toHaveCount(2);

    // Raw credentials never appear in the DOM.
    const accountsHtml = await page.content();
    for (const secret of SECRET_VALUES) {
      expect(accountsHtml).not.toContain(secret);
    }

    // --- Allowlist: add (keyboard) -> warning disappears; delete (keyboard) -> warning returns; re-add ---
    const addressInput = allowlist.getByLabel("이메일 주소", { exact: true });
    await addressInput.focus();
    await page.keyboard.type(ALLOWLIST_ADDRESS);
    await page.keyboard.press("Enter");
    await expect(allowlist.getByText(ALLOWLIST_ADDRESS, { exact: true })).toBeVisible({
      timeout: 20_000,
    });
    await expect(emptyAllowlistWarning).toHaveCount(0);
    const removeAllowlistButton = allowlist.getByRole("button", {
      name: `${ALLOWLIST_ADDRESS} 삭제`,
      exact: true,
    });
    await removeAllowlistButton.focus();
    await page.keyboard.press("Enter");
    await expect(allowlist.getByText(ALLOWLIST_ADDRESS, { exact: true })).toHaveCount(0, {
      timeout: 20_000,
    });
    await expect(emptyAllowlistWarning).toBeVisible();
    await addressInput.fill(ALLOWLIST_ADDRESS);
    await allowlist.getByRole("button", { name: "추가", exact: true }).click();
    await expect(allowlist.getByText(ALLOWLIST_ADDRESS, { exact: true })).toBeVisible({
      timeout: 20_000,
    });
    await expect(emptyAllowlistWarning).toHaveCount(0);

    // --- Mail MCP 1: scoped to 업무 메일 ---
    const addMailMcpButton = mailMcpSection(page).getByRole("button", {
      name: "메일 MCP 추가",
      exact: true,
    });
    await addMailMcpButton.click();
    let createMcpDialog = mailMcpDialog(page, "메일 MCP 추가");
    await expect(createMcpDialog).toBeVisible();
    await expect(createMcpDialog.getByLabel("이름", { exact: true })).toHaveValue("메일 MCP");
    await expect(
      createMcpDialog.getByLabel("모든 메일 계정", { exact: true }),
    ).toBeChecked();
    await expect(createMcpDialog.getByLabel("활성", { exact: true })).toBeChecked();
    await expect(createMcpDialog.getByLabel("실행 명령", { exact: true })).toHaveCount(0);
    await expect(createMcpDialog.getByLabel("인수 (한 줄에 하나)", { exact: true })).toHaveCount(0);
    await expect(createMcpDialog.getByLabel("작업 디렉터리", { exact: true })).toHaveCount(0);
    await expect(createMcpDialog.getByLabel("위젯 사용", { exact: true })).toHaveCount(0);
    await createMcpDialog.getByLabel("이름", { exact: true }).fill("메일 MCP 업무");
    await createMcpDialog.getByLabel("특정 메일 계정 선택", { exact: true }).check();
    const workAccountOption = createMcpDialog.getByLabel("업무 메일 · SMTP+IMAP", {
      exact: true,
    });
    await expect(workAccountOption).toBeVisible();
    await workAccountOption.check();
    await createMcpDialog.getByRole("button", { name: "추가", exact: true }).click();
    await expect(createMcpDialog).toBeHidden({ timeout: 45_000 });
    await expect(
      page
        .getByRole("status")
        .filter({ hasText: "메일 MCP 업무 MCP 설정을 저장했습니다." }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(
      mailMcpSection(page).getByText("메일 MCP 통합 1개 · 활성 1개", { exact: true }),
    ).toBeVisible();

    const workMcpCard = integrationCard(page, "메일 MCP 업무");
    await expect(workMcpCard).toBeVisible();
    await expect(
      workMcpCard.locator(".badge").filter({ hasText: /^메일 MCP$/ }),
    ).toBeVisible();
    await expect(
      workMcpCard.locator(".badge").filter({ hasText: /^활성$/ }),
    ).toBeVisible();
    await expect(workMcpCard.getByText("전송: 메일 MCP", { exact: true })).toBeVisible();
    await expect(workMcpCard.getByLabel("위젯 사용", { exact: true })).toHaveCount(0);
    // Only the active toggle remains as a checkbox on the card.
    await expect(workMcpCard.locator('input[type="checkbox"]')).toHaveCount(1);
    const workCardText = await workMcpCard.innerText();
    expect(workCardText).not.toContain("pda-mail-mcp");
    expect(workCardText).not.toContain("--transport");
    expect(workCardText).not.toContain("--config");
    expect(workCardText).not.toContain("--account-id");
    expect(workCardText).not.toContain("config.yaml");
    expect(workCardText).not.toContain(meta.workdir);
    const workToolsRegion = await ensureToolsPanel(workMcpCard, "메일 MCP 업무");
    for (const toolName of MAIL_TOOL_NAMES) {
      await expect(workToolsRegion.getByText(toolName, { exact: true })).toBeVisible({
        timeout: 20_000,
      });
    }

    // --- Mail MCP 2: all accounts, concurrently active ---
    await addMailMcpButton.click();
    let createAllMcpDialog = mailMcpDialog(page, "메일 MCP 추가");
    await expect(createAllMcpDialog).toBeVisible();
    await expect(createAllMcpDialog.getByLabel("이름", { exact: true })).toHaveValue("메일 MCP 2");
    await expect(
      createAllMcpDialog.getByLabel("모든 메일 계정", { exact: true }),
    ).toBeChecked();
    await expect(createAllMcpDialog.getByLabel("활성", { exact: true })).toBeChecked();
    await createAllMcpDialog.getByLabel("이름", { exact: true }).fill("메일 MCP 전체");
    await createAllMcpDialog.getByRole("button", { name: "추가", exact: true }).click();
    await expect(createAllMcpDialog).toBeHidden({ timeout: 45_000 });
    await expect(
      page
        .getByRole("status")
        .filter({ hasText: "메일 MCP 전체 MCP 설정을 저장했습니다." }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(
      mailMcpSection(page).getByText("메일 MCP 통합 2개 · 활성 2개", { exact: true }),
    ).toBeVisible();
    const allMcpCard = integrationCard(page, "메일 MCP 전체");
    await expect(allMcpCard).toBeVisible();
    await expect(allMcpCard.locator(".badge").filter({ hasText: /^메일 MCP$/ })).toBeVisible();
    await expect(allMcpCard.locator(".badge").filter({ hasText: /^활성$/ })).toBeVisible();
    await expect(allMcpCard.getByLabel("활성", { exact: true })).toBeChecked();
    await expect(workMcpCard.getByLabel("활성", { exact: true })).toBeChecked();
    const allToolsRegion = await ensureToolsPanel(allMcpCard, "메일 MCP 전체");
    for (const toolName of MAIL_TOOL_NAMES) {
      await expect(allToolsRegion.getByText(toolName, { exact: true })).toBeVisible({
        timeout: 20_000,
      });
    }

    // --- Reload: accounts, allowlist, and both active mail MCPs persist ---
    await page.reload();
    await waitForIntegrationsReady(page);
    await expect(
      mailMcpSection(page).getByText("메일 MCP 통합 2개 · 활성 2개", { exact: true }),
    ).toBeVisible({ timeout: 30_000 });
    await expect(accountCard(page, "업무 메일")).toBeVisible();
    await expect(accountCard(page, "알림 메일")).toBeVisible();
    await expect(accountCard(page, "임시 메일")).toHaveCount(0);
    await expect(
      allowlistSection(page).getByText(ALLOWLIST_ADDRESS, { exact: true }),
    ).toBeVisible();
    await expect(integrationCard(page, "메일 MCP 업무")).toBeVisible();
    await expect(integrationCard(page, "메일 MCP 전체")).toBeVisible();

    // --- Chat tool catalog: distinct tool IDs and out-of-scope account denial ---
    const integrationList = await apiRequest<{
      items: Array<{
        id: string;
        label: string;
        enabled: boolean;
        command: string | null;
        args: string[];
        config_schema?: Record<string, unknown>;
      }>;
    }>(page, "/api/v1/integrations");
    expect(integrationList.status).toBe(200);
    const mailMcpItems = integrationList.body.items.filter(
      (item) => item.config_schema?.mail_mcp === true,
    );
    const workMcp = mailMcpItems.find((item) => item.label === "메일 MCP 업무");
    const allMcp = mailMcpItems.find((item) => item.label === "메일 MCP 전체");
    expect(workMcp, "scoped mail MCP integration").toBeTruthy();
    expect(allMcp, "all-accounts mail MCP integration").toBeTruthy();
    if (workMcp === undefined || allMcp === undefined) {
      throw new Error("mail MCP integrations are missing");
    }
    expect(workMcp.enabled).toBe(true);
    expect(allMcp.enabled).toBe(true);
    // Card never exposes the server-owned executable, args, or config path.
    const reloadedWorkCard = integrationCard(page, "메일 MCP 업무");
    const reloadedWorkCardText = await reloadedWorkCard.innerText();
    if (workMcp.command !== null) {
      expect(reloadedWorkCardText).not.toContain(workMcp.command);
    }
    const configFlagIndex = workMcp.args.indexOf("--config");
    if (configFlagIndex >= 0 && configFlagIndex + 1 < workMcp.args.length) {
      expect(reloadedWorkCardText).not.toContain(workMcp.args[configFlagIndex + 1]);
    }
    for (const arg of workMcp.args) {
      expect(reloadedWorkCardText).not.toContain(arg);
    }

    const accountsResponse = await apiRequest<{
      items: Array<{
        id: string;
        label: string;
        smtp: { username_set: boolean; password_set: boolean };
        imap: { username_set: boolean; password_set: boolean };
      }>;
    }>(page, "/api/v1/mail/accounts");
    expect(accountsResponse.status).toBe(200);
    const workAccount = accountsResponse.body.items.find(
      (item) => item.label === "업무 메일",
    );
    const notifyAccount = accountsResponse.body.items.find(
      (item) => item.label === "알림 메일",
    );
    expect(workAccount, "업무 메일 account").toBeTruthy();
    expect(notifyAccount, "알림 메일 account").toBeTruthy();
    if (workAccount === undefined || notifyAccount === undefined) {
      throw new Error("mail accounts are missing");
    }
    expect(workAccount.smtp).toMatchObject({ username_set: true, password_set: true });
    expect(workAccount.imap).toMatchObject({ username_set: true, password_set: true });
    expect(notifyAccount.smtp).toMatchObject({
      username_set: true,
      password_set: true,
    });
    expect(notifyAccount.imap).toMatchObject({
      username_set: false,
      password_set: false,
    });

    for (const mcp of [workMcp, allMcp]) {
      const toolList = await apiRequest<{ items: Array<{ name: string }> }>(
        page,
        `/api/v1/integrations/${encodeURIComponent(mcp.id)}/tools`,
      );
      expect(toolList.status).toBe(200);
      const names = toolList.body.items.map((item) => item.name).sort();
      expect(names).toEqual([...MAIL_TOOL_NAMES].sort());
    }
    const workToolIds = MAIL_TOOL_NAMES.map((name) => `${workMcp.id}.${name}`);
    const allToolIds = MAIL_TOOL_NAMES.map((name) => `${allMcp.id}.${name}`);
    expect(new Set([...workToolIds, ...allToolIds]).size).toBe(
      MAIL_TOOL_NAMES.length * 2,
    );
    const workAliases = workToolIds.map(toolAlias);
    const allAliases = allToolIds.map(toolAlias);
    expect(new Set([...workAliases, ...allAliases]).size).toBe(
      MAIL_TOOL_NAMES.length * 2,
    );

    const scopedSearchToolId = `${workMcp.id}.mail_search`;
    toolProvider.configureTrigger({
      alias: toolAlias(scopedSearchToolId),
      arguments: { account_id: notifyAccount.id },
    });
    // Opening the active conversation provisions the owner conversation that
    // POST /api/v1/turns requires (the chat screen normally does this on load).
    const activeConversation = await apiRequest<{ id: string }>(
      page,
      "/api/v1/conversations/active",
    );
    expect(activeConversation.status).toBe(200);
    const turn = await apiRequest<{ id: string }>(page, "/api/v1/turns", {
      method: "POST",
      headers: { "Idempotency-Key": randomUUID() },
      body: { text: "메일 도구의 계정 범위를 확인해 주세요.", speech: false },
    });
    expect(turn.status).toBe(202);
    let toolResultContent: string;
    try {
      toolResultContent = await toolProvider.waitForToolResult(60_000);
    } catch (error) {
      const relevant = serverLogChunks
        .join("")
        .split(/\r?\n/)
        .filter((line) => /chat_|tool_|mcp_|worker_|provider_/i.test(line))
        .slice(-60);
      throw new Error(
        `${error instanceof Error ? error.message : String(error)}\nSERVER_LOGS:\n${relevant.join("\n")}`,
      );
    }
    expect(toolResultContent).toContain("mail_account_access_denied");
    await toolProvider.waitForFinalReply(60_000);

    const chatCatalogRequest = toolProvider.requests.find((request) =>
      request.toolNames.includes(toolAlias(scopedSearchToolId)),
    );
    expect(chatCatalogRequest, "chat tool catalog request").toBeTruthy();
    if (chatCatalogRequest === undefined) {
      throw new Error("chat tool catalog request was not captured");
    }
    for (const alias of [...workAliases, ...allAliases]) {
      expect(chatCatalogRequest.toolNames).toContain(alias);
    }
    expect(new Set(chatCatalogRequest.toolNames).size).toBe(
      chatCatalogRequest.toolNames.length,
    );

    await expect
      .poll(
        async () => {
          const audit = await apiRequest<{
            items: Array<{ action: string; outcome: string; reason: string | null }>;
          }>(page, "/api/v1/ops/audit?domain=tool&outcome=denied&limit=100");
          if (audit.status !== 200) return false;
          return audit.body.items.some(
            (item) =>
              item.action === scopedSearchToolId &&
              item.outcome === "denied" &&
              item.reason === "mail_account_access_denied",
          );
        },
        { timeout: 30_000 },
      )
      .toBe(true);

    // --- Edit 메일 MCP 업무 through the mail MCP modal (not the generic command form) ---
    const workCardBeforeEdit = integrationCard(page, "메일 MCP 업무");
    await workCardBeforeEdit.getByRole("button", { name: "편집", exact: true }).click();
    const editMcpDialog = mailMcpDialog(page, "메일 MCP 수정");
    await expect(editMcpDialog).toBeVisible();
    await expect(editMcpDialog.getByLabel("실행 명령", { exact: true })).toHaveCount(0);
    await expect(editMcpDialog.getByLabel("인수 (한 줄에 하나)", { exact: true })).toHaveCount(0);
    await expect(editMcpDialog.getByLabel("작업 디렉터리", { exact: true })).toHaveCount(0);
    await expect(editMcpDialog.getByLabel("이름", { exact: true })).toHaveValue("메일 MCP 업무");
    await expect(
      editMcpDialog.getByLabel("특정 메일 계정 선택", { exact: true }),
    ).toBeChecked();
    await expect(
      editMcpDialog.getByLabel("업무 메일 · SMTP+IMAP", { exact: true }),
    ).toBeChecked();
    await editMcpDialog.getByLabel("이름", { exact: true }).fill("메일 MCP 업무 갱신");
    await editMcpDialog.getByLabel("모든 메일 계정", { exact: true }).check();
    await editMcpDialog.getByRole("button", { name: "저장", exact: true }).click();
    await expect(editMcpDialog).toBeHidden({ timeout: 45_000 });
    await expect(
      page
        .getByRole("status")
        .filter({ hasText: "메일 MCP 업무 갱신 MCP 설정을 저장했습니다." }),
    ).toBeVisible({ timeout: 20_000 });
    const updatedWorkCard = integrationCard(page, "메일 MCP 업무 갱신");
    await expect(updatedWorkCard).toBeVisible();
    await expect(
      updatedWorkCard.locator(".badge").filter({ hasText: /^활성$/ }),
    ).toBeVisible();
    const updatedWorkTools = await ensureToolsPanel(updatedWorkCard, "메일 MCP 업무 갱신");
    await expect(updatedWorkTools.getByText("mail_search", { exact: true })).toBeVisible({
      timeout: 20_000,
    });

    // --- Disable 메일 MCP 전체: other integration stays active with tools intact ---
    const allCardBeforeDisable = integrationCard(page, "메일 MCP 전체");
    await allCardBeforeDisable.getByLabel("활성", { exact: true }).uncheck();
    await expect(
      allCardBeforeDisable.locator(".badge").filter({ hasText: /^비활성$/ }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(
      page
        .getByRole("status")
        .filter({ hasText: "메일 MCP 전체 MCP를 비활성화했습니다." }),
    ).toBeVisible();
    await expect(
      mailMcpSection(page).getByText("메일 MCP 통합 2개 · 활성 1개", { exact: true }),
    ).toBeVisible();
    const remainingCard = integrationCard(page, "메일 MCP 업무 갱신");
    await expect(remainingCard).toBeVisible();
    await expect(
      remainingCard.locator(".badge").filter({ hasText: /^활성$/ }),
    ).toBeVisible();
    await expect(remainingCard.getByLabel("활성", { exact: true })).toBeChecked();
    const remainingTools = await ensureToolsPanel(remainingCard, "메일 MCP 업무 갱신");
    await expect(remainingTools.getByText("mail_list_accounts", { exact: true })).toBeVisible({
      timeout: 20_000,
    });

    // --- Delete 메일 MCP 전체: remaining integration stays active ---
    await allCardBeforeDisable.getByRole("button", { name: "삭제", exact: true }).click();
    await expect(integrationCard(page, "메일 MCP 전체")).toHaveCount(0, {
      timeout: 20_000,
    });
    await expect(
      page.getByRole("status").filter({ hasText: "메일 MCP 전체 MCP를 삭제했습니다." }),
    ).toBeVisible();
    await expect(
      mailMcpSection(page).getByText("메일 MCP 통합 1개 · 활성 1개", { exact: true }),
    ).toBeVisible();
    await expect(
      remainingCard.locator(".badge").filter({ hasText: /^활성$/ }),
    ).toBeVisible();
    const remainingToolsAfterDelete = await ensureToolsPanel(
      remainingCard,
      "메일 MCP 업무 갱신",
    );
    await expect(
      remainingToolsAfterDelete.getByText("mail_send", { exact: true }),
    ).toBeVisible({ timeout: 20_000 });

    // --- Responsive: no horizontal overflow at Desktop, Fold, Mobile ---
    for (const viewport of [
      { label: "Desktop", width: 1280, height: 800 },
      { label: "Fold", width: 900, height: 800 },
      { label: "Mobile", width: 390, height: 844 },
    ]) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await waitForIntegrationsReady(page);
      await page.evaluate(() => window.scrollTo(0, 0));
      await assertNoHorizontalOverflow(page, viewport.label);
      if (viewport.label === "Desktop") {
        mkdirSync(path.dirname(DESKTOP_SCREENSHOT), { recursive: true });
        await page.screenshot({ path: DESKTOP_SCREENSHOT, fullPage: true });
      }
      if (viewport.label === "Mobile") {
        mkdirSync(path.dirname(MOBILE_SCREENSHOT), { recursive: true });
        await page.screenshot({ path: MOBILE_SCREENSHOT, fullPage: true });
      }
    }

    // --- Keyboard-only modal open/Tab/Escape/focus restore ---
    await page.setViewportSize({ width: 1280, height: 800 });
    await waitForIntegrationsReady(page);
    const keyboardAddAccount = mailAccountsSection(page).getByRole("button", {
      name: "새 메일 계정 추가",
      exact: true,
    });
    await keyboardAddAccount.focus();
    await page.keyboard.press("Enter");
    const keyboardAccountDialog = accountDialog(page, "메일 계정 추가");
    await expect(keyboardAccountDialog).toBeVisible();
    await expect(
      keyboardAccountDialog.getByRole("button", { name: "취소", exact: true }),
    ).toBeFocused();
    for (let step = 0; step < 14; step += 1) {
      await page.keyboard.press("Tab");
      const focusInside = await page.evaluate(() => {
        const dialog = document.querySelector('[role="dialog"]');
        return dialog !== null && dialog.contains(document.activeElement);
      });
      expect(focusInside, `mail account modal focus trap step ${step}`).toBe(true);
    }
    await page.keyboard.press("Escape");
    await expect(keyboardAccountDialog).toBeHidden();
    await expect(keyboardAddAccount).toBeFocused();

    const keyboardAddMcp = mailMcpSection(page).getByRole("button", {
      name: "메일 MCP 추가",
      exact: true,
    });
    await keyboardAddMcp.focus();
    await page.keyboard.press("Enter");
    const keyboardMcpDialog = mailMcpDialog(page, "메일 MCP 추가");
    await expect(keyboardMcpDialog).toBeVisible();
    await expect(
      keyboardMcpDialog.getByRole("button", { name: "취소", exact: true }),
    ).toBeFocused();
    for (let step = 0; step < 10; step += 1) {
      await page.keyboard.press("Tab");
      const focusInside = await page.evaluate(() => {
        const dialog = document.querySelector('[role="dialog"]');
        return dialog !== null && dialog.contains(document.activeElement);
      });
      expect(focusInside, `mail MCP modal focus trap step ${step}`).toBe(true);
    }
    await page.keyboard.press("Escape");
    await expect(keyboardMcpDialog).toBeHidden();
    await expect(keyboardAddMcp).toBeFocused();

    // --- Hygiene and secret non-leak across DOM, network responses, and logs ---
    await Promise.allSettled(pendingResponseTasks);
    const logsResponse = await apiRequest<{ items: unknown[] }>(
      page,
      "/api/v1/ops/logs?limit=500",
    );
    expect(logsResponse.status).toBe(200);
    const auditResponse = await apiRequest<{
      items: unknown[];
      operational_events: unknown[];
    }>(page, "/api/v1/ops/audit?limit=200");
    expect(auditResponse.status).toBe(200);
    await Promise.allSettled(pendingResponseTasks);

    const finalHtml = await page.content();
    for (const secret of SECRET_VALUES) {
      expect(finalHtml).not.toContain(secret);
    }
    for (const entry of responseBodies) {
      for (const secret of SECRET_VALUES) {
        expect(entry.body, `response body ${entry.status} ${entry.url}`).not.toContain(
          secret,
        );
      }
    }
    const combinedLogs = [
      serverLogChunks.join(""),
      JSON.stringify(logsResponse.body),
      JSON.stringify(auditResponse.body),
    ].join("\n");
    for (const secret of SECRET_VALUES) {
      expect(combinedLogs).not.toContain(secret);
    }

    expect(expectedDuplicateResponses.length).toBe(1);
    expect(unexpectedResponses).toEqual([]);
    const unexpectedConsoleErrors = consoleErrors.filter((entry) => {
      if (
        entry.text.includes("404") &&
        entry.url.includes("/api/v1/setup/bootstrap/status")
      ) {
        return false;
      }
      if (
        entry.text.includes("409") &&
        entry.url.includes("/api/v1/mail/accounts")
      ) {
        return false;
      }
      if (
        entry.text.includes("403") &&
        (entry.url.includes("/api/v1/mail/") ||
          entry.url.includes("/api/v1/integrations"))
      ) {
        return false;
      }
      return true;
    });
    expect(unexpectedConsoleErrors).toEqual([]);
    expect(requestFailures).toEqual([]);
  } finally {
    await toolProvider?.stop().catch(() => {});
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
