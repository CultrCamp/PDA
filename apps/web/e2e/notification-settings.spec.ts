import { spawn, spawnSync } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { mkdirSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test as base } from "@playwright/test";
import type { BrowserContext, Locator, Page } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../../..");
const SCREENSHOT_PATH = path.resolve(
  __dirname,
  "..",
  "test-results",
  "notification-settings.png",
);
const WEBHOOK_SECRET = "test-webhook-secret-value";

type HarnessMeta = {
  origin: string;
  webhookUrl: string;
  webhookCountUrl: string;
  workdir: string;
  setupToken: string;
};

type Harness = HarnessMeta & { context: BrowserContext };

type ConsoleErrorRecord = {
  text: string;
  url: string;
};

function redactLogs(lines: string[]): string {
  return lines
    .join("\n")
    .replace(/setup_token=\S+/g, "setup_token=<redacted>");
}

async function startHarnessServer(): Promise<{
  child: ChildProcess;
  meta: HarnessMeta;
}> {
  const child = spawn(
    "uv",
    ["run", "--locked", "python", "tests/notifications_e2e_server.py"],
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
  let webhookUrl = "";
  let webhookCountUrl = "";
  let workdir = "";
  let setupToken = "";
  let ready = false;
  let buffer = "";
  let settled = false;

  const metaReady = new Promise<HarnessMeta>((resolve, reject) => {
    const timeout = setTimeout(() => {
      if (settled) return;
      settled = true;
      reject(new Error(`notifications E2E server timed out:\n${redactLogs(logs)}`));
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
        !webhookUrl ||
        !webhookCountUrl ||
        !workdir ||
        !setupToken
      ) {
        return;
      }
      settled = true;
      clearTimeout(timeout);
      resolve({ origin, webhookUrl, webhookCountUrl, workdir, setupToken });
    };

    const handleLine = (raw: string) => {
      const line = raw.replace(/\r$/, "");
      logs.push(line);
      if (logs.length > 300) logs.shift();
      if (line.startsWith("notifications_e2e_origin=")) {
        origin = line.slice("notifications_e2e_origin=".length);
      } else if (line.startsWith("notifications_e2e_webhook=")) {
        webhookUrl = line.slice("notifications_e2e_webhook=".length);
      } else if (line.startsWith("notifications_e2e_webhook_count=")) {
        webhookCountUrl = line.slice("notifications_e2e_webhook_count=".length);
      } else if (line.startsWith("notifications_e2e_workdir=")) {
        workdir = line.slice("notifications_e2e_workdir=".length);
      } else if (line.startsWith("setup_token=")) {
        setupToken = line.slice("setup_token=".length);
      } else if (line === "notifications_e2e_ready=1") {
        ready = true;
      } else if (line.startsWith("notifications_e2e_error=")) {
        fail(line);
        return;
      } else if (line.startsWith("notifications_e2e_server_exit=")) {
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
      fail(`notifications E2E server failed to spawn: ${error.message}`),
    );
    child.once("exit", (code, signal) => {
      if (!settled) {
        fail(
          `notifications E2E server exited before ready (code=${code}, signal=${signal})`,
        );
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

async function registerOwner(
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
  } finally {
    await page.close();
  }
}

async function readWebhookCount(countUrl: string): Promise<number> {
  const response = await fetch(countUrl, { cache: "no-store" });
  expect(response.ok).toBe(true);
  const payload = (await response.json()) as { count: number };
  return payload.count;
}

function sectionByHeading(page: Page, heading: string): Locator {
  return page.locator("section.notification-settings-section").filter({
    has: page.getByRole("heading", { name: heading, exact: true }),
  });
}

async function waitForReady(page: Page): Promise<void> {
  await expect(page.locator(".notification-settings")).toHaveAttribute(
    "data-async-state",
    "ready",
    { timeout: 30_000 },
  );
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
        });
        await registerOwner(context, meta);
        await use({ ...meta, context });
      } finally {
        await context?.close().catch(() => {});
        stopHarnessServer(child, meta.workdir);
      }
    },
    { scope: "worker" },
  ],
});

test("notification settings manage allowlist, webhook secret, SSRF guard, and routing", async ({
  harness,
}) => {
  const page = await harness.context.newPage();
  const consoleErrors: ConsoleErrorRecord[] = [];
  const unexpectedFailures: string[] = [];
  let expectedSsrfRejections = 0;

  page.on("console", (message) => {
    if (message.type() !== "error") return;
    consoleErrors.push({ text: message.text(), url: message.location().url });
  });
  page.on("requestfailed", (request) => {
    const pathname = new URL(request.url()).pathname;
    if (pathname === "/api/v1/setup/bootstrap/status") {
      // Navigation aborts the optional bootstrap probe; the app already treats 404 as absent.
      return;
    }
    unexpectedFailures.push(
      `requestfailed ${request.method()} ${request.url()} ${request.failure()?.errorText ?? ""}`,
    );
  });
  page.on("response", (response) => {
    const status = response.status();
    if (status < 400) return;
    const request = response.request();
    const pathname = new URL(response.url()).pathname;
    if (
      status === 404 &&
      request.method() === "GET" &&
      pathname === "/api/v1/setup/bootstrap/status"
    ) {
      // The app probes this optional bootstrap route and treats 404 as "not required".
      return;
    }
    if (
      status === 422 &&
      request.method() === "PUT" &&
      pathname === "/api/v1/settings/notifications/channels/webhook"
    ) {
      expectedSsrfRejections += 1;
      return;
    }
    unexpectedFailures.push(`${status} ${request.method()} ${response.url()}`);
  });

  try {
    await page.goto(`${harness.origin}/settings/notifications`);
    await waitForReady(page);

    for (const heading of ["알림 정책", "채널", "등급별 전달", "수신자 화이트리스트"]) {
      await expect(page.getByRole("heading", { name: heading, exact: true })).toBeVisible();
    }
    await expect(page.locator("body")).not.toContainText(
      /테스트\s*모드|시험\s*모드|test\s*mode/i,
    );

    const policySection = sectionByHeading(page, "알림 정책");
    const matrixSection = sectionByHeading(page, "등급별 전달");
    const allowlistSection = sectionByHeading(page, "수신자 화이트리스트");
    const webhookCard = page.locator('form[aria-label="Webhook"]');

    const emptyWarning = allowlistSection.getByText(
      "화이트리스트가 비어 있어 메일을 보낼 수 없습니다.",
    );
    await expect(emptyWarning).toBeVisible();
    await allowlistSection
      .getByLabel("이메일 주소", { exact: true })
      .fill("alerts@example.test");
    await allowlistSection
      .getByRole("button", { name: "주소 추가", exact: true })
      .click();
    await expect(
      allowlistSection.getByText("alerts@example.test", { exact: true }),
    ).toBeVisible();
    await expect(emptyWarning).toHaveCount(0);
    await allowlistSection
      .getByRole("button", { name: "alerts@example.test 삭제", exact: true })
      .click();
    await expect(
      allowlistSection.getByText("alerts@example.test", { exact: true }),
    ).toHaveCount(0);
    await expect(emptyWarning).toBeVisible();

    await webhookCard.getByLabel("URL", { exact: true }).fill(harness.webhookUrl);
    await webhookCard
      .getByRole("checkbox", { name: "사설 네트워크 허용", exact: true })
      .check();
    await webhookCard.getByLabel("비밀값", { exact: true }).fill(WEBHOOK_SECRET);
    await webhookCard.getByRole("button", { name: "저장", exact: true }).click();
    await expect(
      page.getByRole("status").filter({ hasText: "Webhook 채널을 저장했습니다." }),
    ).toBeVisible();
    await expect(webhookCard.getByText("설정됨", { exact: true })).toBeVisible();
    await expect(webhookCard.getByText("비밀값 저장됨", { exact: true })).toBeVisible();

    await page.reload();
    await waitForReady(page);
    await expect(webhookCard.getByText("설정됨", { exact: true })).toBeVisible();
    await expect(webhookCard.getByText("비밀값 저장됨", { exact: true })).toBeVisible();
    expect(await page.content()).not.toContain(WEBHOOK_SECRET);
    await expect(webhookCard.getByLabel("비밀값", { exact: true })).toHaveValue("");

    expect(await readWebhookCount(harness.webhookCountUrl)).toBe(0);
    await webhookCard
      .getByRole("button", { name: "테스트 발송", exact: true })
      .click();
    await expect(webhookCard.getByRole("status")).toContainText("발송됨", {
      timeout: 30_000,
    });
    await expect
      .poll(() => readWebhookCount(harness.webhookCountUrl), { timeout: 15_000 })
      .toBe(1);

    await webhookCard
      .getByRole("checkbox", { name: "사설 네트워크 허용", exact: true })
      .uncheck();
    const loopbackHttpsUrl = harness.webhookUrl.replace(/^http:/, "https:");
    await webhookCard.getByLabel("URL", { exact: true }).fill(loopbackHttpsUrl);
    await webhookCard.getByRole("button", { name: "저장", exact: true }).click();
    const ssrfAlert = page.getByRole("alert").filter({ hasText: "unsafe_destination" });
    await expect(ssrfAlert).toBeVisible();
    await expect(ssrfAlert).toHaveText(
      "unsafe_destination: 허용되지 않은 대상 주소입니다.",
    );

    await webhookCard
      .getByRole("checkbox", { name: "사설 네트워크 허용", exact: true })
      .check();
    await webhookCard.getByLabel("URL", { exact: true }).fill(harness.webhookUrl);
    await webhookCard
      .getByRole("button", { name: "비밀값 지우기", exact: true })
      .click();
    await webhookCard.getByRole("button", { name: "저장", exact: true }).click();
    await expect(
      page.getByRole("status").filter({ hasText: "Webhook 채널을 저장했습니다." }),
    ).toBeVisible();
    await expect(webhookCard.getByText("비밀값 저장됨", { exact: true })).toHaveCount(0);
    await expect(webhookCard.getByText("설정됨", { exact: true })).toBeVisible();

    const criticalFallbackWebhook = matrixSection.getByRole("checkbox", {
      name: "CRITICAL 대체 Webhook",
      exact: true,
    });
    await expect(criticalFallbackWebhook).toBeChecked();
    await criticalFallbackWebhook.uncheck();
    await policySection.getByLabel("최대 시도", { exact: true }).fill("5");
    await matrixSection
      .getByRole("button", { name: "저장", exact: true })
      .click();
    await expect(
      page.getByRole("status").filter({ hasText: "등급별 전달을 저장했습니다." }),
    ).toBeVisible();

    await page.reload();
    await waitForReady(page);
    await expect(policySection.getByLabel("최대 시도", { exact: true })).toHaveValue("5");
    await expect(criticalFallbackWebhook).not.toBeChecked();
    await expect(
      matrixSection.getByRole("checkbox", {
        name: "CRITICAL 대체 SMTP",
        exact: true,
      }),
    ).toBeChecked();
    await expect(webhookCard.getByText("비밀값 저장됨", { exact: true })).toHaveCount(0);

    await page.setViewportSize({ width: 390, height: 844 });
    await waitForReady(page);
    await page.evaluate(() => window.scrollTo(0, 0));
    mkdirSync(path.dirname(SCREENSHOT_PATH), { recursive: true });
    await page.screenshot({ path: SCREENSHOT_PATH, fullPage: true });

    expect(expectedSsrfRejections).toBe(1);
    const unexpectedConsoleErrors = consoleErrors.filter(
      (entry) =>
        !(
          (entry.text.includes("404") &&
            entry.url.includes("/api/v1/setup/bootstrap/status")) ||
          (entry.text.includes("422") &&
            (entry.url.includes("/api/v1/settings/notifications/channels/webhook") ||
              entry.text.includes("/api/v1/settings/notifications/channels/webhook")))
        ),
    );
    expect(unexpectedConsoleErrors).toEqual([]);
    expect(unexpectedFailures).toEqual([]);
  } finally {
    await page.close();
  }
});
