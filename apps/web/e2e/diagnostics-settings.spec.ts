import { expect, test as base } from "@playwright/test";
import type { BrowserContext, Locator, Page } from "@playwright/test";
import {
  registerOwnerAndProvider,
  startHarnessServer,
  stopHarnessServer,
} from "./harness";
import type { Harness } from "./harness";

const LLM_MODEL = "synthetic-chat";

const test = base.extend<{ harness: Harness }>({
  harness: async ({ browser }, use) => {
    const { child, meta } = await startHarnessServer();
    let context: BrowserContext | undefined;
    try {
      context = await browser.newContext({
        ignoreHTTPSErrors: true,
        viewport: { width: 1280, height: 860 },
        acceptDownloads: true,
      });
      const providerId = await registerOwnerAndProvider(context, meta, {
        providerKey: "diagnostics-settings-e2e",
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
});

function captureCard(page: Page): Locator {
  return page.locator(".diagnostics-capture-card");
}

function captureSwitch(page: Page): Locator {
  return captureCard(page).getByRole("switch", { name: "콘텍스트 캡처" });
}

function retentionInput(page: Page): Locator {
  return captureCard(page).getByLabel("보존 기간 (일)");
}

function saveButton(page: Page): Locator {
  return captureCard(page).getByRole("button", { name: "저장", exact: true });
}

function captureSummary(page: Page): Locator {
  return captureCard(page).locator(".diagnostics-capture-summary");
}

function summaryValue(page: Page, label: string): Locator {
  return captureSummary(page).locator("div").filter({ hasText: label }).locator("dd");
}

async function openApp(page: Page, harness: Harness): Promise<void> {
  await page.goto(`${harness.origin}/app`);
  await expect(page.getByRole("status")).toHaveText("정상 · WS", { timeout: 30_000 });
  await expect(page.getByRole("textbox", { name: "메시지" })).toBeEnabled({
    timeout: 20_000,
  });
}

async function sendAndAwaitReply(page: Page, text: string): Promise<void> {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "전송", exact: true }).click();
  await expect(page.getByRole("region", { name: "내 발화" }).last()).toHaveText(text, {
    timeout: 15_000,
  });
  await expect(page.getByRole("region", { name: "에이전트 응답" }).last()).toContainText(
    "확인 응답입니다.",
    { timeout: 20_000 },
  );
  await expect(page.locator("main")).toHaveAttribute("data-reply-state", "final", {
    timeout: 20_000,
  });
}

async function openDiagnostics(page: Page, harness: Harness): Promise<void> {
  await page.goto(`${harness.origin}/settings/diagnostics`);
  await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "캡처", exact: true })).toBeVisible();
  await expect(captureSwitch(page)).toBeEnabled();
  await expect(retentionInput(page)).toBeEnabled();
  await expect(captureSummary(page)).toBeVisible({ timeout: 15_000 });
}

async function saveCapture(page: Page): Promise<void> {
  const responsePromise = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/v1/diagnostics/context/settings") &&
      response.request().method() === "PUT",
  );
  await saveButton(page).click();
  const response = await responsePromise;
  expect(response.ok()).toBe(true);
  await expect(saveButton(page)).toBeEnabled();
}

async function readConversationStreams(page: Page): Promise<{
  items: Array<{ stream_id: string }>;
}> {
  return page.evaluate(async () => {
    const response = await fetch(
      "/api/v1/diagnostics/context/streams?kind=conversation",
      { cache: "no-store" },
    );
    if (!response.ok) {
      throw new Error(`streams request failed: ${response.status}`);
    }
    return (await response.json()) as { items: Array<{ stream_id: string }> };
  });
}

test("owner manages capture settings, retention, storage summary and delete all", async ({
  harness,
}) => {
  const page = await harness.context.newPage();

  await openApp(page, harness);
  await sendAndAwaitReply(page, `합성 캡처 메시지 1 ${crypto.randomUUID()}`);

  await openDiagnostics(page, harness);
  await expect(captureSwitch(page)).toBeChecked();
  const retention = retentionInput(page);
  await expect(retention).toHaveValue("7");
  await expect(retention).toHaveAttribute("min", "1");
  await expect(retention).toHaveAttribute("max", "30");
  await expect(summaryValue(page, "캡처 개수")).toHaveText("1개");
  await expect(summaryValue(page, "저장 크기")).not.toHaveText("0 B");
  await expect(summaryValue(page, "가장 오래된 기록")).not.toHaveText("없음");
  await expect(page.locator(".diagnostics-capture-notice")).toHaveText(
    "임시 대화는 캡처되지 않습니다.",
  );
  await page.screenshot({
    path: "test-results/diagnostics-capture-settings.png",
    fullPage: true,
  });
  await test.info().attach("diagnostics-capture-settings", {
    body: await page.screenshot({ fullPage: true }),
    contentType: "image/png",
  });

  await captureSwitch(page).uncheck();
  await saveCapture(page);
  await openApp(page, harness);
  await sendAndAwaitReply(page, `합성 캡처 메시지 2 ${crypto.randomUUID()}`);
  await openDiagnostics(page, harness);
  await expect(page.locator(".diagnostics-stream-item").first()).toContainText("1단계");
  await expect(summaryValue(page, "캡처 개수")).toHaveText("1개");

  await captureSwitch(page).check();
  await saveCapture(page);
  await openApp(page, harness);
  await sendAndAwaitReply(page, `합성 캡처 메시지 3 ${crypto.randomUUID()}`);
  await openDiagnostics(page, harness);
  await expect(captureSwitch(page)).toBeChecked();
  await expect(page.locator(".diagnostics-stream-item").first()).toContainText("2단계");
  await expect(summaryValue(page, "캡처 개수")).toHaveText("2개");

  await retentionInput(page).fill("31");
  await saveButton(page).click();
  await expect(page.getByRole("alert")).toHaveText(
    "보존 기간은 1일에서 30일 사이여야 합니다.",
  );
  await page.reload();
  await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
  await expect(retentionInput(page)).toHaveValue("7");
  await expect(retentionInput(page)).toBeEnabled();
  await retentionInput(page).fill("14");
  await saveCapture(page);
  await page.reload();
  await expect(retentionInput(page)).toHaveValue("14");

  const streamItem = page.locator(".diagnostics-stream-item").first();
  await expect(streamItem).toContainText("2단계");
  await streamItem.click();
  await expect(page.getByRole("button", { name: "JSON 내보내기" })).toBeVisible({
    timeout: 15_000,
  });

  const streams = await readConversationStreams(page);
  const streamId = streams.items[0]?.stream_id;
  expect(streamId).toBeTruthy();
  if (!streamId) throw new Error("captured stream id is unavailable");

  const deleteButton = captureCard(page).getByRole("button", {
    name: "캡처 전체 삭제",
    exact: true,
  });
  const confirmButton = captureCard(page).getByRole("button", {
    name: "전체 삭제 확인",
    exact: true,
  });
  const cancelButton = captureCard(page).getByRole("button", {
    name: "취소",
    exact: true,
  });

  await deleteButton.click();
  await expect(confirmButton).toBeVisible();
  await expect(cancelButton).toBeVisible();
  await cancelButton.click();
  await expect(confirmButton).toBeHidden();
  await expect(page.locator(".diagnostics-stream-item").first()).toContainText("2단계");
  await expect(page.getByRole("button", { name: "JSON 내보내기" })).toBeVisible();

  await deleteButton.click();
  const deleteResponsePromise = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/v1/diagnostics/context/captures") &&
      response.request().method() === "DELETE",
  );
  await confirmButton.click();
  const deleteResponse = await deleteResponsePromise;
  expect(deleteResponse.ok()).toBe(true);

  await expect(summaryValue(page, "캡처 개수")).toHaveText("0개");
  await expect(summaryValue(page, "저장 크기")).toHaveText("0 B");
  await expect(summaryValue(page, "가장 오래된 기록")).toHaveText("없음");
  await expect(page.getByText("캡처된 스트림이 없습니다.")).toBeVisible();
  await expect(page.getByRole("button", { name: "JSON 내보내기" })).toHaveCount(0);

  const remaining = await readConversationStreams(page);
  expect(remaining.items).toEqual([]);
  const exportStatus = await page.evaluate(async (id) => {
    const csrf =
      document.cookie
        .split("; ")
        .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
        ?.split("=")[1] ?? "";
    const response = await fetch(
      `/api/v1/diagnostics/context/streams/conversation/${encodeURIComponent(id)}/export?redacted=false`,
      {
        cache: "no-store",
        headers: { "X-CSRF-Token": csrf },
      },
    );
    return response.status;
  }, streamId);
  expect(exportStatus).toBe(404);

  await page.screenshot({
    path: "test-results/diagnostics-capture-settings-deleted.png",
    fullPage: true,
  });
  await test.info().attach("diagnostics-capture-settings-deleted", {
    body: await page.screenshot({ fullPage: true }),
    contentType: "image/png",
  });
});
