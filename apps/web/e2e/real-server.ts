import { spawn, spawnSync } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { createECDH, randomBytes } from "node:crypto";
import { rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect } from "@playwright/test";
import type {
  Browser,
  BrowserContext,
  Locator,
  Page,
} from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../../..");

export type RealServerMeta = {
  readonly origin: string;
  readonly providerEndpoint: string;
  readonly workdir: string;
  readonly setupToken: string;
  readonly mcpFixtureCommand?: string;
  readonly mcpFixtureScript?: string;
};

export type RealServerHarnessOptions = {
  readonly mcpFixture?: boolean;
};

export const REAL_LLM_MODEL = "synthetic-chat";
export const REAL_VISION_MODEL = "synthetic-vision";

export type ScriptedProvider = {
  readonly endpoint: string;
  readonly stop: () => void;
};

function redactLogs(lines: string[]): string {
  return lines
    .join("\n")
    .replace(/setup_token=\S+/g, "setup_token=<redacted>");
}

function stopChild(child: ChildProcess): void {
  if (child.pid === undefined) return;
  if (process.platform === "win32") {
    spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], {
      stdio: "ignore",
    });
  } else {
    child.kill("SIGTERM");
  }
}

/**
 * Starts the loopback scripted OpenAI-compatible provider from
 * `tests/chat_fixture.py` for specs that need deterministic scenario replies.
 */
export async function startScriptedProvider(): Promise<ScriptedProvider> {
  const child = spawn(
    "uv",
    ["run", "--locked", "python", "tests/chat_fixture.py", "provider"],
    {
      cwd: REPO_ROOT,
      env: {
        ...process.env,
        UV_CACHE_DIR: path.join(REPO_ROOT, ".uv-cache"),
        PYTHONUNBUFFERED: "1",
      },
      stdio: ["ignore", "pipe", "pipe"],
    },
  );
  const logs: string[] = [];
  let buffer = "";
  let settled = false;
  const endpoint = await new Promise<string>((resolve, reject) => {
    const timeout = setTimeout(() => {
      if (settled) return;
      settled = true;
      stopChild(child);
      reject(new Error(`scripted provider timed out:\n${logs.join("\n")}`));
    }, 60_000);
    const fail = (message: string) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      stopChild(child);
      reject(new Error(`${message}\n${logs.join("\n")}`));
    };
    const onData = (chunk: string) => {
      buffer += chunk;
      let newline = buffer.indexOf("\n");
      while (newline >= 0) {
        const line = buffer.slice(0, newline).replace(/\r$/, "");
        buffer = buffer.slice(newline + 1);
        logs.push(line);
        if (line.startsWith("chat_fixture_provider=") && !settled) {
          settled = true;
          clearTimeout(timeout);
          resolve(line.slice("chat_fixture_provider=".length));
        }
        newline = buffer.indexOf("\n");
      }
    };
    child.stdout?.setEncoding("utf8");
    child.stderr?.setEncoding("utf8");
    child.stdout?.on("data", onData);
    child.stderr?.on("data", onData);
    child.once("error", (error) =>
      fail(`scripted provider failed to spawn: ${error.message}`),
    );
    child.once("exit", (code, signal) => {
      if (!settled) {
        fail(
          `scripted provider exited before ready (code=${code}, signal=${signal})`,
        );
      }
    });
  });
  return { endpoint, stop: () => stopChild(child) };
}

export async function startRealServerHarness(
  options: RealServerHarnessOptions = {},
): Promise<{
  child: ChildProcess;
  meta: RealServerMeta;
}> {
  const child = spawn(
    "uv",
    [
      "run",
      "--locked",
      "python",
      "tests/capture_e2e_server.py",
      ...(options.mcpFixture ? ["--mcp-fixture"] : []),
    ],
    {
      cwd: REPO_ROOT,
      env: {
        ...process.env,
        UV_CACHE_DIR: path.join(REPO_ROOT, ".uv-cache"),
        PYTHONUNBUFFERED: "1",
      },
      stdio: ["ignore", "pipe", "pipe"],
    },
  );
  const logs: string[] = [];
  let origin = "";
  let providerEndpoint = "";
  let workdir = "";
  let setupToken = "";
  let mcpFixtureCommand = "";
  let mcpFixtureScript = "";
  let ready = false;
  let buffer = "";
  let settled = false;

  const metaReady = new Promise<RealServerMeta>((resolve, reject) => {
    const timeout = setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error(`real E2E server timed out:\n${redactLogs(logs)}`));
    }, 120_000);

    const fail = (message: string) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      reject(new Error(`${message}\n${redactLogs(logs)}`));
    };

    const finish = () => {
      if (
        settled ||
        !ready ||
        !origin ||
        !providerEndpoint ||
        !workdir ||
        !setupToken ||
        (options.mcpFixture && (!mcpFixtureCommand || !mcpFixtureScript))
      ) {
        return;
      }
      settled = true;
      clearTimeout(timeout);
      resolve({
        origin,
        providerEndpoint,
        workdir,
        setupToken,
        ...(mcpFixtureCommand ? { mcpFixtureCommand } : {}),
        ...(mcpFixtureScript ? { mcpFixtureScript } : {}),
      });
    };

    const handleLine = (raw: string) => {
      const line = raw.replace(/\r$/, "");
      logs.push(line);
      if (logs.length > 300) logs.shift();
      if (line.startsWith("capture_e2e_origin=")) {
        origin = line.slice("capture_e2e_origin=".length);
      } else if (line.startsWith("capture_e2e_provider=")) {
        providerEndpoint = line.slice("capture_e2e_provider=".length);
      } else if (line.startsWith("capture_e2e_workdir=")) {
        workdir = line.slice("capture_e2e_workdir=".length);
      } else if (line.startsWith("setup_token=")) {
        setupToken = line.slice("setup_token=".length);
      } else if (line.startsWith("capture_e2e_mcp_fixture_command=")) {
        mcpFixtureCommand = line.slice(
          "capture_e2e_mcp_fixture_command=".length,
        );
      } else if (line.startsWith("capture_e2e_mcp_fixture_script=")) {
        mcpFixtureScript = line.slice(
          "capture_e2e_mcp_fixture_script=".length,
        );
      } else if (line === "capture_e2e_ready=1") {
        ready = true;
      } else if (line.startsWith("capture_e2e_error=")) {
        fail(line);
        return;
      } else if (line.startsWith("capture_e2e_server_exit=")) {
        fail(line);
        return;
      }
      finish();
    };

    const onData = (chunk: string) => {
      buffer += chunk;
      let newline = buffer.indexOf("\n");
      while (newline >= 0) {
        const line = buffer.slice(0, newline);
        buffer = buffer.slice(newline + 1);
        handleLine(line);
        newline = buffer.indexOf("\n");
      }
    };

    child.stdout?.setEncoding("utf8");
    child.stderr?.setEncoding("utf8");
    child.stdout?.on("data", onData);
    child.stderr?.on("data", onData);
    child.once("error", (error) =>
      fail(`real E2E server failed to spawn: ${error.message}`),
    );
    child.once("exit", (code, signal) => {
      if (!settled) {
        fail(
          `real E2E server exited before ready (code=${code}, signal=${signal})`,
        );
      }
    });
  });

  const meta = await metaReady;
  return { child, meta };
}

export function stopRealServerHarness(
  child: ChildProcess,
  workdir: string,
): void {
  if (child.pid !== undefined) {
    if (process.platform === "win32") {
      spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], {
        stdio: "ignore",
      });
    } else {
      child.kill("SIGTERM");
    }
  }
  if (workdir) {
    try {
      rmSync(workdir, {
        recursive: true,
        force: true,
        maxRetries: 10,
        retryDelay: 200,
      });
    } catch {
      // Best-effort temp cleanup after the server tree exits.
    }
  }
}

export async function addVirtualAuthenticator(page: Page): Promise<void> {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  await cdp.send("WebAuthn.addVirtualAuthenticator", {
    options: {
      protocol: "ctap2",
      transport: "internal",
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
}

export type ProviderSetupOptions = {
  readonly providerKey?: string;
  readonly endpoint?: string;
  readonly capabilities?: readonly string[];
  readonly capabilityModels?: Readonly<Record<string, string>>;
  readonly apiKey?: string | null;
  readonly timeoutSeconds?: number;
  readonly isDefault?: boolean;
  readonly speechOptions?: Record<string, unknown>;
};

export async function createProvider(
  page: Page,
  meta: RealServerMeta,
  options: ProviderSetupOptions = {},
): Promise<string> {
  const response = await apiRequest<{ id: string }>(page, "/api/v1/providers", {
    method: "POST",
    body: {
      provider_key: options.providerKey ?? "issue32-e2e",
      adapter_type: "openai_compatible",
      endpoint: options.endpoint ?? meta.providerEndpoint,
      capabilities: options.capabilities ?? ["llm", "vision"],
      capability_models: options.capabilityModels ?? {
        llm: REAL_LLM_MODEL,
        vision: REAL_VISION_MODEL,
      },
      api_key:
        options.apiKey === undefined
          ? "synthetic-provider-key-not-a-real-secret"
          : options.apiKey,
      timeout_seconds: options.timeoutSeconds ?? 10,
      is_default: options.isDefault ?? true,
      enabled: true,
      ...(options.speechOptions ? { speech_options: options.speechOptions } : {}),
    },
  });
  if (response.status < 200 || response.status >= 300) {
    throw new Error(
      `provider create failed: ${response.status} ${JSON.stringify(response.body)}`,
    );
  }
  return response.body.id;
}

export async function prepareOwnerAndProvider(
  page: Page,
  meta: RealServerMeta,
  options: ProviderSetupOptions = {},
): Promise<string> {
  await page.goto(`${meta.origin}/setup`);
  await expect(
    page.getByRole("heading", { name: "최초 소유자 등록" }),
  ).toBeVisible({
    timeout: 30_000,
  });
  await addVirtualAuthenticator(page);
  await page.getByLabel("Setup Token", { exact: true }).fill(meta.setupToken);
  await page.getByRole("button", { name: "소유자 Passkey 등록" }).click();
  await expect(page.getByRole("heading", { name: "초기 설정" })).toBeVisible({
    timeout: 30_000,
  });
  return createProvider(page, meta, options);
}

export async function completeRealSetup(
  page: Page,
  providerId: string,
): Promise<void> {
  const tested = await apiRequest<{ status?: string }>(
    page,
    `/api/v1/providers/${encodeURIComponent(providerId)}/test`,
    { method: "POST" },
  );
  if (tested.status !== 200 || tested.body.status !== "ok") {
    throw new Error(
      `provider test failed: ${tested.status} ${JSON.stringify(tested.body)}`,
    );
  }
  const completed = await apiRequest(page, "/api/v1/setup/complete", {
    method: "POST",
  });
  if (completed.status !== 200) {
    throw new Error(
      `setup complete failed: ${completed.status} ${JSON.stringify(completed.body)}`,
    );
  }
}

export async function apiRequest<T = unknown>(
  page: Page,
  requestPath: string,
  options: {
    method?: string;
    body?: unknown;
    headers?: Record<string, string>;
  } = {},
): Promise<{ status: number; body: T }> {
  const method = (options.method ?? "GET").toUpperCase();
  const hasBody = options.body !== undefined && method !== "GET";
  const result = await page.evaluate(
    async ({
      path: pathValue,
      method: methodValue,
      includeBody,
      body,
      extraHeaders,
    }) => {
      const headers: Record<string, string> = { ...extraHeaders };
      if (methodValue !== "GET") {
        const csrf =
          document.cookie
            .split("; ")
            .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
            ?.split("=")[1] ?? "";
        headers["X-CSRF-Token"] = csrf;
      }
      if (includeBody) {
        headers["Content-Type"] = "application/json";
      }
      const response = await fetch(pathValue, {
        method: methodValue,
        cache: "no-store",
        headers,
        body: includeBody ? JSON.stringify(body) : undefined,
      });
      const text = await response.text();
      let parsed: unknown = null;
      if (text.length > 0) {
        try {
          parsed = JSON.parse(text);
        } catch {
          parsed = null;
        }
      }
      return { status: response.status, body: parsed };
    },
    {
      path: requestPath,
      method,
      includeBody: hasBody,
      body: options.body ?? null,
      extraHeaders: options.headers ?? {},
    },
  );
  return { status: result.status, body: result.body as T };
}

export async function uploadAttachment<T = unknown>(
  page: Page,
  input: {
    filename: string;
    content: string;
    contentType?: string;
    persist?: boolean;
  },
): Promise<{ status: number; body: T }> {
  const result = await page.evaluate(
    async ({ filename, content, contentType, persist }) => {
      const csrf =
        document.cookie
          .split("; ")
          .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
          ?.split("=")[1] ?? "";
      const form = new FormData();
      form.set("file", new File([content], filename, { type: contentType }));
      form.set("consent", "true");
      form.set("persist", persist ? "true" : "false");
      const response = await fetch("/api/v1/attachments", {
        method: "POST",
        cache: "no-store",
        headers: { "X-CSRF-Token": csrf },
        body: form,
      });
      const text = await response.text();
      let parsed: unknown = null;
      if (text.length > 0) {
        try {
          parsed = JSON.parse(text);
        } catch {
          parsed = null;
        }
      }
      return { status: response.status, body: parsed };
    },
    {
      filename: input.filename,
      content: input.content,
      contentType: input.contentType ?? "text/plain",
      persist: input.persist ?? true,
    },
  );
  return { status: result.status, body: result.body as T };
}

export async function seedPushSubscription(
  page: Page,
  input: { deviceId: string; endpoint?: string },
): Promise<{ id: string; device_id: string; active: boolean }> {
  const ecdh = createECDH("prime256v1");
  ecdh.generateKeys();
  const p256dh = ecdh.getPublicKey().toString("base64url");
  const auth = randomBytes(16).toString("base64url");
  const endpoint =
    input.endpoint ??
    `https://push.example.test/send/${encodeURIComponent(input.deviceId)}`;
  const response = await apiRequest<{
    id: string;
    device_id: string;
    active: boolean;
  }>(page, "/api/v1/push/subscriptions", {
    method: "POST",
    body: {
      device_id: input.deviceId,
      endpoint,
      p256dh,
      auth,
    },
  });
  if (response.status !== 201) {
    throw new Error(
      `push subscription create failed: ${response.status} ${JSON.stringify(response.body)}`,
    );
  }
  return {
    id: response.body.id,
    device_id: response.body.device_id,
    active: response.body.active,
  };
}

export function seedAgenticJob(meta: RealServerMeta): string {
  const result = spawnSync(
    "uv",
    ["run", "--locked", "python", "tests/seed_agentic_job.py", meta.workdir],
    {
      cwd: REPO_ROOT,
      encoding: "utf8",
      env: {
        ...process.env,
        UV_CACHE_DIR: path.join(REPO_ROOT, ".uv-cache"),
        PYTHONUNBUFFERED: "1",
      },
    },
  );
  const stdout = result.stdout ?? "";
  const stderr = result.stderr ?? "";
  if (result.error !== undefined || result.status !== 0) {
    throw new Error(
      `seed_agentic_job failed (status=${String(result.status)}, error=${result.error?.message ?? "none"}):\n${stdout}\n${stderr}`,
    );
  }
  const line = stdout
    .split(/\r?\n/)
    .find((candidate) => candidate.startsWith("job_id="));
  const jobId = line?.slice("job_id=".length).trim() ?? "";
  if (!jobId) {
    throw new Error(
      `seed_agentic_job did not report job_id:\n${stdout}\n${stderr}`,
    );
  }
  return jobId;
}

export async function freshContextFromSession(
  browser: Browser,
  context: BrowserContext,
  options?: Parameters<Browser["newContext"]>[0],
): Promise<BrowserContext> {
  const state = await context.storageState();
  return browser.newContext({
    ...options,
    storageState: { cookies: state.cookies, origins: [] },
  });
}

export async function openCompanion(page: Page): Promise<void> {
  await expect(
    page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
  ).toHaveText(/정상/, { timeout: 20_000 });
  await expect(
    page.locator('.avatar-pane[data-avatar-status="ready"]'),
  ).toBeVisible({ timeout: 20_000 });
}

export async function sendMessage(page: Page, text: string): Promise<void> {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "전송", exact: true }).click();
}

export function userCaption(page: Page, text: string): Locator {
  return page.locator(".user-caption-text", { hasText: text });
}

export function assistantCaption(page: Page, text: string): Locator {
  return page.locator(".chat-bubble-assistant").getByText(text, { exact: true });
}
