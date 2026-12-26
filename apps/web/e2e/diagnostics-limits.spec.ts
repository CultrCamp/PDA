import { readFileSync } from "node:fs";
import { expect, test as base } from "@playwright/test";
import type { Browser, BrowserContext, Page } from "@playwright/test";
import {
  registerOwnerAndProvider,
  startHarnessServer,
  stopHarnessServer,
} from "./harness";
import type { Harness } from "./harness";

const LLM_MODEL = "synthetic-chat";
const STEP_MAX_BYTES = 4096;
const TOTAL_MAX_BYTES = 4600;

type DiagnosticsHarness = Harness & { readonly controlUrl: string };

type ExportComponent = {
  kind: string;
  chars: number;
  truncated: boolean;
  body: unknown;
};

type ExportStep = {
  request_id: string;
  outcome: string;
  capture_status: string;
  missing_reason: string | null;
  truncated: boolean;
  truncation_reason: string | null;
  stored_bytes: number;
  components: ExportComponent[];
};

type ExportDocument = {
  format_version: number;
  redacted: boolean;
  stream: {
    stream_id: string;
    step_count: number;
  };
  steps: ExportStep[];
};

async function launchHarness(
  browser: Browser,
  args: string[] = [],
): Promise<{ value: DiagnosticsHarness; stop: () => Promise<void> }> {
  const { child, meta } = await startHarnessServer(
    "tests/capture_e2e_server.py",
    "capture_e2e",
    args,
  );
  let context: BrowserContext | undefined;
  const stop = async () => {
    await context?.close().catch(() => {});
    stopHarnessServer(child, meta.workdir);
  };
  try {
    context = await browser.newContext({
      ignoreHTTPSErrors: true,
      viewport: { width: 1280, height: 860 },
      acceptDownloads: true,
    });
    const providerId = await registerOwnerAndProvider(context, meta, {
      providerKey: "diagnostics-limits-e2e",
      capabilities: ["llm"],
      capabilityModels: { llm: LLM_MODEL },
    });
    return {
      value: {
        origin: meta.origin,
        providerEndpoint: meta.providerEndpoint,
        providerId,
        workdir: meta.workdir,
        context,
        controlUrl: meta.controlUrl,
      },
      stop,
    };
  } catch (error) {
    await stop();
    throw error;
  }
}

const test = base.extend<
  Record<string, never>,
  {
    limitedHarness: DiagnosticsHarness;
    defaultHarness: DiagnosticsHarness;
  }
>({
  limitedHarness: [
    async ({ browser }, use) => {
      const launched = await launchHarness(browser, [
        "--step-max-bytes",
        String(STEP_MAX_BYTES),
        "--total-max-bytes",
        String(TOTAL_MAX_BYTES),
      ]);
      try {
        await use(launched.value);
      } finally {
        await launched.stop();
      }
    },
    { scope: "worker" },
  ],
  defaultHarness: [
    async ({ browser }, use) => {
      const launched = await launchHarness(browser);
      try {
        await use(launched.value);
      } finally {
        await launched.stop();
      }
    },
    { scope: "worker" },
  ],
});

async function control(
  harness: DiagnosticsHarness,
  path: string,
  body?: Record<string, unknown>,
): Promise<void> {
  const response = await fetch(`${harness.controlUrl}${path}`, {
    method: "POST",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    throw new Error(
      `control ${path} failed: ${response.status} ${await response.text()}`,
    );
  }
}

async function gotoApp(page: Page, harness: DiagnosticsHarness): Promise<void> {
  await page.goto(`${harness.origin}/app`);
  await expect(page.getByRole("status")).toHaveText("정상 · WS", { timeout: 30_000 });
  await expect(page.getByRole("textbox", { name: "메시지" })).toBeEnabled({
    timeout: 20_000,
  });
}

async function openApp(harness: DiagnosticsHarness): Promise<Page> {
  const page = await harness.context.newPage();
  await gotoApp(page, harness);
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
  // The composer clears the submitted draft only after the new turn succeeds,
  // which also guarantees the previous turn's reply cannot satisfy the checks above.
  await expect(page.getByRole("textbox", { name: "메시지" })).toHaveValue("", {
    timeout: 20_000,
  });
}

async function downloadExport(
  page: Page,
  redacted: boolean,
): Promise<{ document: ExportDocument; filename: string }> {
  await page.getByRole("radio", { name: redacted ? "본문 가림" : "원본" }).check();
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "JSON 내보내기" }).click();
  const download = await downloadPromise;
  const filename = download.suggestedFilename();
  const filePath = await download.path();
  if (!filePath) throw new Error("download path is unavailable");
  return {
    document: JSON.parse(readFileSync(filePath, "utf8")) as ExportDocument,
    filename,
  };
}

async function tabTo(page: Page, selector: string, maxPresses = 300): Promise<void> {
  for (let index = 0; index < maxPresses; index += 1) {
    await page.keyboard.press("Tab");
    const matched = await page.evaluate((target) => {
      const active = document.activeElement;
      return active instanceof Element && active.matches(target);
    }, selector);
    if (matched) return;
  }
  throw new Error(`Tab navigation did not reach ${selector}`);
}

test("diagnostics truncation and oldest-first eviction are visible and exported", async ({
  limitedHarness,
}) => {
  const page = await openApp(limitedHarness);
  const longText = `${"가".repeat(3850)}-${crypto.randomUUID()}`;
  await sendAndAwaitReply(page, longText);

  await page.goto(`${limitedHarness.origin}/settings/diagnostics`);
  await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
  const streamList = page.locator(".diagnostics-stream-list");
  await expect(streamList).toBeVisible({ timeout: 15_000 });
  const streamButton = streamList.locator(".diagnostics-stream-item").first();
  await expect(streamButton).toContainText("1단계");
  await streamButton.click();

  const stepList = page.locator(".diagnostics-step-list");
  await expect(stepList).toBeVisible({ timeout: 15_000 });
  const stepButton = stepList.locator(".diagnostics-step-item").first();
  await expect(stepButton.locator('[data-state="truncated"]')).toContainText(
    "잘림 · 단계 크기 상한",
  );
  await stepButton.click();

  const detailCard = page.locator(".diagnostics-detail-card");
  await expect(detailCard).toBeVisible();
  await expect(
    detailCard.locator('.diagnostics-status[data-state="truncated"]'),
  ).toContainText("잘림 · 단계 크기 상한");
  await expect(
    detailCard
      .locator(".diagnostics-component .diagnostics-badge")
      .filter({ hasText: "잘림" })
      .first(),
  ).toBeVisible({ timeout: 15_000 });

  const raw = await downloadExport(page, false);
  expect(raw.filename).toMatch(/-raw\.json$/);
  expect(raw.document.format_version).toBe(1);
  expect(raw.document.redacted).toBe(false);
  expect(raw.document.steps).toHaveLength(1);
  const rawStep = raw.document.steps[0];
  expect(rawStep.capture_status).toBe("captured");
  expect(rawStep.truncated).toBe(true);
  expect(rawStep.truncation_reason).toBe("step_size_limit");
  expect(rawStep.stored_bytes).toBeGreaterThan(0);
  expect(rawStep.stored_bytes).toBeLessThanOrEqual(STEP_MAX_BYTES);
  expect(rawStep.components.some((component) => component.truncated)).toBe(true);
  const step1RequestId = rawStep.request_id;

  const redacted = await downloadExport(page, true);
  expect(redacted.filename).toMatch(/-redacted\.json$/);
  expect(redacted.document.redacted).toBe(true);
  const redactedText = JSON.stringify(redacted.document);
  expect(redactedText).not.toContain(longText.slice(0, 100));
  expect(redactedText).not.toContain(longText.slice(-36));
  for (const step of redacted.document.steps) {
    for (const component of step.components) {
      if (component.body === null) continue;
      const body = component.body as Record<string, unknown>;
      expect(Object.keys(body).sort()).toEqual(["length", "sha256"]);
      expect(body.length).toBeLessThanOrEqual(component.chars);
      expect(body.sha256).toMatch(/^[0-9a-f]{64}$/);
    }
  }
  const truncatedComponents = redacted.document.steps[0].components.filter(
    (component) => component.truncated,
  );
  expect(truncatedComponents.length).toBeGreaterThan(0);
  expect(
    (truncatedComponents[0].body as { length: number }).length,
  ).toBeLessThan(truncatedComponents[0].chars);

  await page.screenshot({
    path: "test-results/diagnostics-truncated.png",
    fullPage: true,
  });
  await test.info().attach("diagnostics-truncated", {
    body: await page.screenshot({ fullPage: true }),
    contentType: "image/png",
  });

  await gotoApp(page, limitedHarness);
  await sendAndAwaitReply(page, `두 번째 진단 메시지 ${crypto.randomUUID()}`);
  await page.goto(`${limitedHarness.origin}/settings/diagnostics`);
  await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
  const streamListAfterEviction = page.locator(".diagnostics-stream-list");
  await expect(streamListAfterEviction).toBeVisible({ timeout: 15_000 });
  const streamButtonAfterEviction = streamListAfterEviction
    .locator(".diagnostics-stream-item")
    .first();
  await expect(streamButtonAfterEviction).toContainText("1단계");
  await streamButtonAfterEviction.click();
  await expect(page.locator(".diagnostics-step-list")).toBeVisible({
    timeout: 15_000,
  });

  const afterEviction = await downloadExport(page, false);
  expect(afterEviction.document.steps).toHaveLength(1);
  expect(afterEviction.document.steps[0].request_id).not.toBe(step1RequestId);
  expect(afterEviction.document.steps[0].stored_bytes).toBeLessThanOrEqual(
    TOTAL_MAX_BYTES,
  );
  expect(JSON.stringify(afterEviction.document)).not.toContain(step1RequestId);
  await page.close();
});

test("diagnostics empty, loading, missing, keyboard, mobile, error and unavailable states", async ({
  defaultHarness,
}) => {
  const page = await defaultHarness.context.newPage();
  try {
    await page.goto(`${defaultHarness.origin}/settings/diagnostics`);
    await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
    const emptyNotice = page.locator('[data-state="empty"]');
    await expect(emptyNotice).toBeVisible({ timeout: 15_000 });
    await expect(emptyNotice).toContainText("캡처된 스트림이 없습니다.");
    await page.screenshot({
      path: "test-results/diagnostics-empty.png",
      fullPage: true,
    });
    await test.info().attach("diagnostics-empty", {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });

    const streamsPattern = "**/api/v1/diagnostics/context/streams*";
    let releaseRoute: (() => void) | undefined;
    const routeGate = new Promise<void>((resolve) => {
      releaseRoute = resolve;
    });
    await page.route(streamsPattern, async (route) => {
      await routeGate;
      await route.continue();
    });
    await page.reload();
    await expect(page.locator('[data-state="loading"]')).toBeVisible();
    releaseRoute?.();
    await expect(page.locator('[data-state="empty"]')).toBeVisible({
      timeout: 15_000,
    });
    await page.unroute(streamsPattern);

    await control(defaultHarness, "/block_captured_inserts");
    await gotoApp(page, defaultHarness);
    await sendAndAwaitReply(
      page,
      `저장소 차단 중 대화 ${crypto.randomUUID()}`,
    );
    await control(defaultHarness, "/unblock_captured_inserts");

    await page.goto(`${defaultHarness.origin}/settings/diagnostics`);
    await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
    const streamList = page.locator(".diagnostics-stream-list");
    await expect(streamList).toBeVisible({ timeout: 15_000 });
    await streamList.locator(".diagnostics-stream-item").first().click();
    const stepList = page.locator(".diagnostics-step-list");
    await expect(stepList).toBeVisible({ timeout: 15_000 });
    const missingStep = stepList.locator(".diagnostics-step-item").first();
    await expect(missingStep).toContainText("캡처 없음 · 저장소 사용 불가");
    await missingStep.click();
    const detailCard = page.locator(".diagnostics-detail-card");
    await expect(detailCard).toBeVisible();
    await expect(detailCard.locator('[data-state="missing"]')).toContainText(
      "캡처 없음 · 저장소 사용 불가",
    );
    await expect(detailCard.locator(".diagnostics-component-list")).toHaveCount(0);

    const missingRaw = await downloadExport(page, false);
    expect(missingRaw.document.steps).toHaveLength(1);
    expect(missingRaw.document.steps[0].capture_status).toBe("missing");
    expect(missingRaw.document.steps[0].missing_reason).toBe("store_unavailable");
    expect(missingRaw.document.steps[0].components).toEqual([]);
    expect(missingRaw.document.steps[0].stored_bytes).toBe(0);
    const streamId = missingRaw.document.stream.stream_id;

    const missingRedacted = await downloadExport(page, true);
    expect(missingRedacted.document.steps[0].capture_status).toBe("missing");
    expect(missingRedacted.document.steps[0].missing_reason).toBe(
      "store_unavailable",
    );
    expect(missingRedacted.document.steps[0].components).toEqual([]);

    await page.screenshot({
      path: "test-results/diagnostics-missing.png",
      fullPage: true,
    });
    await test.info().attach("diagnostics-missing", {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });

    await gotoApp(page, defaultHarness);
    await sendAndAwaitReply(page, `정상 캡처 대화 ${crypto.randomUUID()}`);
    await page.goto(`${defaultHarness.origin}/settings/diagnostics`);
    await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
    await expect(page.locator(".diagnostics-stream-list")).toBeVisible({
      timeout: 15_000,
    });

    await page.evaluate(() => {
      const active = document.activeElement;
      if (active instanceof HTMLElement) active.blur();
    });
    await tabTo(page, ".diagnostics-stream-item");
    await page.keyboard.press("Enter");
    const keyboardSteps = page.locator(".diagnostics-step-item");
    await expect(keyboardSteps).toHaveCount(2, { timeout: 15_000 });

    await tabTo(page, 'input[name="diagnostics-export-mode"]');
    const radioValue = await page.evaluate(() => {
      const active = document.activeElement;
      return active instanceof HTMLInputElement ? active.value : "";
    });
    if (radioValue === "raw") {
      await page.keyboard.press("ArrowRight");
    }
    await expect(page.getByRole("radio", { name: "본문 가림" })).toBeChecked();

    await tabTo(page, ".diagnostics-export-controls button");
    const keyboardDownloadPromise = page.waitForEvent("download");
    await page.keyboard.press("Enter");
    const keyboardDownload = await keyboardDownloadPromise;
    expect(keyboardDownload.suggestedFilename()).toMatch(/-redacted\.json$/);
    const keyboardDownloadPath = await keyboardDownload.path();
    expect(keyboardDownloadPath).not.toBeNull();
    if (!keyboardDownloadPath) throw new Error("download path is unavailable");
    const keyboardExport = JSON.parse(
      readFileSync(keyboardDownloadPath, "utf8"),
    ) as ExportDocument;
    expect(keyboardExport.redacted).toBe(true);
    expect(keyboardExport.steps).toHaveLength(2);

    await tabTo(page, ".diagnostics-step-item");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { name: "구성 요소" })).toBeVisible();
    await expect(page.locator(".diagnostics-detail-card")).toBeVisible();

    await page.setViewportSize({ width: 390, height: 844 });
    const fitsViewport = await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    );
    expect(fitsViewport).toBe(true);
    const exportControls = page.locator(".diagnostics-export-controls");
    await exportControls.scrollIntoViewIfNeeded();
    await expect(exportControls).toBeInViewport();
    const controlsBox = await exportControls.boundingBox();
    expect(controlsBox).not.toBeNull();
    if (!controlsBox) throw new Error("export controls are not visible");
    expect(controlsBox.x).toBeGreaterThanOrEqual(0);
    expect(controlsBox.x + controlsBox.width).toBeLessThanOrEqual(390);
    const stepButtonBox = await page
      .locator(".diagnostics-step-item")
      .first()
      .boundingBox();
    const exportButtonBox = await page
      .locator(".diagnostics-export-controls button")
      .boundingBox();
    expect(stepButtonBox?.height ?? 0).toBeGreaterThanOrEqual(44);
    expect(exportButtonBox?.height ?? 0).toBeGreaterThanOrEqual(44);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({
      path: "test-results/diagnostics-mobile.png",
      fullPage: true,
    });
    await test.info().attach("diagnostics-mobile", {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });
    await page.setViewportSize({ width: 1280, height: 860 });

    await page.goto(`${defaultHarness.origin}/settings/diagnostics`);
    await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
    const refreshButton = page.getByRole("button", { name: "새로고침" });
    const errorStreamList = page.locator(".diagnostics-stream-list");
    await expect(errorStreamList).toBeVisible({ timeout: 15_000 });
    await control(defaultHarness, "/delete_stream_rows", {
      stream_id: streamId,
    });
    await errorStreamList.locator(".diagnostics-stream-item").first().click();
    const errorNotice = page.locator('[role="alert"][data-state="error"]');
    await expect(errorNotice).toBeVisible({ timeout: 15_000 });
    await expect(errorNotice).toContainText("요청한 항목을 찾을 수 없습니다.");

    await gotoApp(page, defaultHarness);
    await sendAndAwaitReply(page, `오류 후 새 대화 ${crypto.randomUUID()}`);
    await page.goto(`${defaultHarness.origin}/settings/diagnostics`);
    await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
    const selectedStreamButton = errorStreamList
      .locator(".diagnostics-stream-item")
      .first();
    await expect(selectedStreamButton).toBeVisible({ timeout: 15_000 });
    await selectedStreamButton.click();
    await expect(selectedStreamButton).toHaveAttribute("aria-pressed", "true");
    const selectedStepList = page.locator(".diagnostics-step-list");
    await expect(selectedStepList).toBeVisible({ timeout: 15_000 });
    const selectedStepButton = selectedStepList
      .locator(".diagnostics-step-item")
      .first();
    await selectedStepButton.click();
    await expect(selectedStepButton).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator(".diagnostics-detail-card")).toBeVisible({
      timeout: 15_000,
    });
    await expect(page.locator(".diagnostics-component-list")).toBeVisible({
      timeout: 15_000,
    });

    await control(defaultHarness, "/rename_capture_table");
    await refreshButton.click();
    const unavailableNotice = page.locator('[role="alert"][data-state="unavailable"]');
    await expect(unavailableNotice).toBeVisible({ timeout: 15_000 });
    await expect(unavailableNotice).toContainText("사용 불가");
    await expect(unavailableNotice).toContainText("데이터베이스 연결 불가");
    await expect(page.locator('[data-state="empty"]')).toHaveCount(0);
    await expect(page.locator(".diagnostics-stream-list")).toHaveCount(0);
    await expect(page.locator(".diagnostics-stream-item")).toHaveCount(0);
    await expect(page.locator(".diagnostics-step-list")).toHaveCount(0);
    await expect(page.locator(".diagnostics-detail-card")).toHaveCount(0);
    await page.screenshot({
      path: "test-results/diagnostics-unavailable.png",
      fullPage: true,
    });
    await test.info().attach("diagnostics-unavailable", {
      body: await page.screenshot({ fullPage: true }),
      contentType: "image/png",
    });

    const chatPage = await defaultHarness.context.newPage();
    try {
      await gotoApp(chatPage, defaultHarness);
      await sendAndAwaitReply(
        chatPage,
        `저장소 불가 중 대화 ${crypto.randomUUID()}`,
      );
    } finally {
      await chatPage.close();
    }

    await control(defaultHarness, "/restore_capture_table");
    await refreshButton.click();
    await expect(
      page.locator('[role="alert"][data-state="unavailable"]'),
    ).toHaveCount(0);
    await expect(page.locator(".diagnostics-stream-list")).toBeVisible({
      timeout: 15_000,
    });
    await expect(
      page.locator(".diagnostics-stream-item").first(),
    ).toBeVisible();

    await gotoApp(page, defaultHarness);
    await sendAndAwaitReply(page, `복구 후 대화 ${crypto.randomUUID()}`);
    await page.goto(`${defaultHarness.origin}/settings/diagnostics`);
    await expect(page.getByRole("heading", { name: "진단 설정" })).toBeVisible();
    await expect(page.locator(".diagnostics-stream-list")).toBeVisible({
      timeout: 15_000,
    });
    await expect(
      page.locator('[role="alert"][data-state="unavailable"]'),
    ).toHaveCount(0);
  } finally {
    await page.close();
  }
});
