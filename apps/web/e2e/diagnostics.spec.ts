import { readFileSync } from "node:fs";
import { expect, test as base } from "@playwright/test";
import type { BrowserContext, Page } from "@playwright/test";
import {
  registerOwnerAndProvider,
  startHarnessServer,
  stopHarnessServer,
} from "./harness";
import type { Harness } from "./harness";

const LLM_MODEL = "synthetic-chat";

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
        const providerId = await registerOwnerAndProvider(context, meta, {
          providerKey: "diagnostics-e2e",
          capabilities: ["llm"],
          capabilityModels: { llm: LLM_MODEL },
        });
        await use({
          origin: meta.origin,
          providerEndpoint: meta.providerEndpoint,
          providerId,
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
