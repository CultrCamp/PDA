import { spawn, spawnSync } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { readFileSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test as base } from "@playwright/test";
import type { BrowserContext, Page } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../../..");
const LLM_MODEL = "synthetic-chat";

type Harness = {
  origin: string;
  providerEndpoint: string;
  workdir: string;
  context: BrowserContext;
};

type HarnessMeta = {
  origin: string;
  providerEndpoint: string;
  workdir: string;
  setupToken: string;
};

function redactLogs(lines: string[]): string {
  return lines.join("\n").replace(/setup_token=\S+/g, "setup_token=<redacted>");
}

async function startHarnessServer(): Promise<{ child: ChildProcess; meta: HarnessMeta }> {
  const child = spawn("uv", ["run", "--locked", "python", "tests/capture_e2e_server.py"], {
    cwd: REPO_ROOT,
    env: {
      ...process.env,
      UV_CACHE_DIR: path.join(REPO_ROOT, ".uv-cache"),
      PYTHONUNBUFFERED: "1",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  const logs: string[] = [];
  let origin = "";
  let providerEndpoint = "";
  let workdir = "";
  let setupToken = "";
  let ready = false;
  let buffer = "";
  let settled = false;

  const metaReady = new Promise<HarnessMeta>((resolve, reject) => {
    const timeout = setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error(`diagnostics E2E server timed out:\n${redactLogs(logs)}`));
    }, 120_000);

    const fail = (message: string) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      reject(new Error(`${message}\n${redactLogs(logs)}`));
    };

    const finish = () => {
      if (settled || !ready || !origin || !providerEndpoint || !workdir || !setupToken) {
        return;
      }
      settled = true;
      clearTimeout(timeout);
      resolve({ origin, providerEndpoint, workdir, setupToken });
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
      fail(`diagnostics E2E server failed to spawn: ${error.message}`),
    );
    child.once("exit", (code, signal) => {
      if (!settled) {
        fail(`diagnostics E2E server exited before ready (code=${code}, signal=${signal})`);
      }
    });
  });

  const meta = await metaReady;
  return { child, meta };
}

function stopHarnessServer(child: ChildProcess, workdir: string): void {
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
      rmSync(workdir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
    } catch {
      // Best-effort temp cleanup after the server tree exits.
    }
  }
}

async function registerOwnerAndProvider(
  context: BrowserContext,
  meta: HarnessMeta,
): Promise<void> {
  const page = await context.newPage();
  try {
    await page.goto(`${meta.origin}/setup`);
    await expect(page.getByRole("heading", { name: "최초 소유자 등록" })).toBeVisible({
      timeout: 30_000,
    });
    const cdp = await context.newCDPSession(page);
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
    await page.getByLabel("Setup Token", { exact: true }).fill(meta.setupToken);
    await page.getByRole("button", { name: "소유자 Passkey 등록" }).click();
    await expect(page.getByRole("heading", { name: "초기 설정" })).toBeVisible({
      timeout: 30_000,
    });
    await page.evaluate(
      async ({ endpoint, llmModel }) => {
        const csrf =
          document.cookie
            .split("; ")
            .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
            ?.split("=")[1] ?? "";
        const response = await fetch("/api/v1/providers", {
          method: "POST",
          cache: "no-store",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": csrf,
          },
          body: JSON.stringify({
            provider_key: "diagnostics-e2e",
            adapter_type: "openai_compatible",
            endpoint,
            capabilities: ["llm"],
            capability_models: { llm: llmModel },
            api_key: "synthetic-provider-key-not-a-real-secret",
            timeout_seconds: 10,
            is_default: true,
            enabled: true,
          }),
        });
        if (!response.ok) {
          throw new Error(
            `provider create failed: ${response.status} ${await response.text()}`,
          );
        }
      },
      { endpoint: meta.providerEndpoint, llmModel: LLM_MODEL },
    );
  } finally {
    await page.close();
  }
}

const test = base.extend<Record<string, never>, { harness: Harness }>({
  harness: [
    async ({ browser }, use) => {
      const { child, meta } = await startHarnessServer();
      let context: BrowserContext | undefined;
      try {
        context = await browser.newContext({
          ignoreHTTPSErrors: true,
          viewport: { width: 1280, height: 860 },
          acceptDownloads: true,
        });
        await registerOwnerAndProvider(context, meta);
        await use({
          origin: meta.origin,
          providerEndpoint: meta.providerEndpoint,
          workdir: meta.workdir,
          context,
        });
      } finally {
        await context?.close().catch(() => {});
        stopHarnessServer(child, meta.workdir);
      }
    },
    { scope: "worker" },
  ],
});

async function openApp(harness: Harness): Promise<Page> {
  const page = await harness.context.newPage();
  await page.goto(`${harness.origin}/app`);
  await expect(page.getByRole("status")).toHaveText("정상 · WS", { timeout: 30_000 });
  await expect(page.getByRole("textbox", { name: "메시지" })).toBeEnabled({
    timeout: 20_000,
  });
  return page;
}

async function sendAndAwaitReply(page: Page, text: string): Promise<void> {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "전송", exact: true }).click();
  await expect(page.getByRole("region", { name: "내 발화" })).toHaveText(text, {
    timeout: 15_000,
  });
  await expect(page.getByRole("region", { name: "에이전트 응답" })).toContainText(
    "확인 응답입니다.",
    { timeout: 20_000 },
  );
  await expect(page.locator("main")).toHaveAttribute("data-reply-state", "final", {
    timeout: 20_000,
  });
}

test("owner inspects captured conversation context and exports raw JSON", async ({
  harness,
}) => {
  const page = await openApp(harness);
  const userText = `합성 진단 메시지 ${crypto.randomUUID()}`;
  await sendAndAwaitReply(page, userText);

  await page.goto(`${harness.origin}/settings/diagnostics`);
  await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
  const streamList = page.locator(".diagnostics-stream-list");
  await expect(streamList).toBeVisible({ timeout: 15_000 });
  const streamButton = streamList.locator(".diagnostics-stream-item").first();
  await expect(streamButton).toContainText("1단계");
  await streamButton.click();

  const stepList = page.locator(".diagnostics-step-list");
  await expect(stepList).toBeVisible({ timeout: 15_000 });
  const stepButton = stepList.locator(".diagnostics-step-item").first();
  await expect(stepButton).toContainText("성공");
  await expect(stepButton).toContainText("구성 요소");
  await stepButton.click();

  await expect(page.getByRole("heading", { name: "구성 요소" })).toBeVisible();
  await expect(page.locator(".diagnostics-component-list")).toContainText(
    "핵심 프롬프트",
  );
  await expect(page.locator(".diagnostics-component-list")).toContainText("대화 이력");
  await expect(page.locator(".diagnostics-component-list")).toContainText(userText);
  await page.screenshot({
    path: "test-results/diagnostics-settings.png",
    fullPage: true,
  });
  await test.info().attach("diagnostics-settings", {
    body: await page.screenshot({ fullPage: true }),
    contentType: "image/png",
  });

  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "JSON 내보내기" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(
    /^context-conversation-[0-9a-f-]+-\d{8}-raw\.json$/,
  );
  const downloadedPath = await download.path();
  expect(downloadedPath).not.toBeNull();
  if (!downloadedPath) throw new Error("download path is unavailable");
  const document = JSON.parse(readFileSync(downloadedPath, "utf8")) as {
    format_version: number;
    exported_at: string;
    redacted: boolean;
    stream: { kind: string; stream_id: string; step_count: number };
    steps: Array<{
      turn_id: string;
      outcome: string;
      settings: { core_prompt_version: number; model: string };
      components: Array<{ kind: string; body: unknown }>;
    }>;
  };
  expect(document.format_version).toBe(1);
  expect(document.redacted).toBe(false);
  expect(document.exported_at).toMatch(/Z$/);
  expect(document.stream.kind).toBe("conversation");
  expect(document.stream.step_count).toBe(1);
  expect(document.steps[0].outcome).toBe("succeeded");
  expect(document.steps[0].settings.core_prompt_version).toBe(1);
  expect(document.steps[0].settings.model).toBe(LLM_MODEL);
  expect(
    document.steps[0].components.some(
      (component) =>
        component.kind === "conversation_history" && component.body === userText,
    ),
  ).toBe(true);
});
