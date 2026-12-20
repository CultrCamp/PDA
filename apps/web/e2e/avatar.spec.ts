import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { devices, expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SYNTHETIC_DIR = path.resolve(__dirname, "../../../packages/live2d-adapter/fixtures/synthetic");
const SYNTHETIC_RIG = readFileSync(path.join(SYNTHETIC_DIR, "rig.json"));
const SYNTHETIC_PNG = readFileSync(path.join(SYNTHETIC_DIR, "parts/face_base.png"));
const EVIDENCE_DIR = process.env.PDA_CAPTURE_EVIDENCE_DIR;

async function stubStandaloneChatApi(page: Page) {
  await page.route("**/api/v1/auth/status", (route) => route.fulfill({ status: 404, json: {} }));
  await page.route("**/api/v1/conversations/active", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ id: "conv-avatar-e2e", persona_name: "Main", mock_preview: true }),
    }),
  );
  await page.route("**/api/v1/messages**", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: [], next_cursor: null }),
    }),
  );
  await page.route("**/api/v1/events/stream", (route) =>
    route.fulfill({
      status: 200,
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
      },
      body: ": connected\n\n",
    }),
  );
}

async function assertCanvasDrawsVisiblePixels(page: Page): Promise<Buffer> {
  const stage = page.locator(".avatar-stage");
  const canvas = page.locator(".avatar-canvas");
  await expect(canvas).toBeVisible();
  const box = await canvas.boundingBox();
  expect(box).not.toBeNull();
  expect((box?.width ?? 0) > 100 && (box?.height ?? 0) > 100).toBe(true);

  // Wait two animation frames so WebGL2 presents a fresh composited frame.
  await page.evaluate(
    () => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))),
  );
  const renderedPng = await stage.screenshot();

  await canvas.evaluate((el) => {
    (el as HTMLCanvasElement).style.visibility = "hidden";
  });
  const blankStagePng = await stage.screenshot();
  await canvas.evaluate((el) => {
    (el as HTMLCanvasElement).style.visibility = "";
  });

  expect(Buffer.compare(renderedPng, blankStagePng)).not.toBe(0);
  return renderedPng;
}

const IS_STANDALONE = process.env.PDA_AVATAR_STANDALONE === "1";

async function routeSyntheticFixture(page: Page) {
  await page.route("**/models/hanaka-haru/rig.json", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: SYNTHETIC_RIG }),
  );
  await page.route("**/models/hanaka-haru/parts/face_base.png", (route) =>
    route.fulfill({ status: 200, contentType: "image/png", body: SYNTHETIC_PNG }),
  );
}

test.beforeEach(async ({ page }) => {
  if (IS_STANDALONE) {
    await stubStandaloneChatApi(page);
  }
});

test("S2: synthetic fixture renders in WebGL2, handles init failure with retry, and honors reduced motion", async ({
  page,
  browser,
  baseURL,
  httpCredentials,
}) => {
  // 1. Synthetic fixture WebGL2 render
  await routeSyntheticFixture(page);

  await page.goto("/");
  const pane = page.locator(".avatar-pane");
  await expect(pane).toHaveAttribute("data-avatar-status", "ready", { timeout: 15_000 });
  await assertCanvasDrawsVisiblePixels(page);

  // 2. Initialization failure shows error code + fallback while keeping text chat input usable, then recovers on retry
  let shouldFail = true;
  await page.unroute("**/models/hanaka-haru/rig.json");
  await page.route("**/models/hanaka-haru/rig.json", (route) => {
    if (shouldFail) {
      return route.fulfill({ status: 500, contentType: "text/plain", body: "Simulated rig failure" });
    }
    return route.fulfill({ status: 200, contentType: "application/json", body: SYNTHETIC_RIG });
  });

  await page.reload();
  await expect(pane).toHaveAttribute("data-avatar-status", "error", { timeout: 15_000 });
  await expect(page.getByText("아바타 초기화에 실패했습니다")).toBeVisible();
  await expect(page.locator(".avatar-error-code")).toHaveText("ASSET_LOAD_FAILED");
  await expect(page.getByRole("textbox", { name: "메시지" })).toBeVisible();

  shouldFail = false;
  await page.getByRole("button", { name: "아바타 다시 불러오기" }).click();
  await expect(pane).toHaveAttribute("data-avatar-status", "ready", { timeout: 15_000 });
  await assertCanvasDrawsVisiblePixels(page);

  // 3. prefers-reduced-motion: reduce initializes reducedMotion=true
  const reducedContext = await browser.newContext({
    baseURL,
    httpCredentials,
    reducedMotion: "reduce",
  });
  try {
    const reducedPage = await reducedContext.newPage();
    if (IS_STANDALONE) {
      await stubStandaloneChatApi(reducedPage);
    }
    await routeSyntheticFixture(reducedPage);
    await reducedPage.goto("/");
    const reducedPane = reducedPage.locator(".avatar-pane");
    await expect(reducedPane).toHaveAttribute("data-avatar-status", "ready", { timeout: 15_000 });
    await expect(reducedPane).toHaveAttribute("data-reduced-motion", "true");
    await expect(reducedPage.getByRole("button", { name: "모션 감소 켜짐" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  } finally {
    await reducedContext.close();
  }
});

test("S4: real user-provided models (hanaka-haru and iruka) render on desktop and mobile with expressions", async ({
  page,
  browser,
  baseURL,
  httpCredentials,
}) => {
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.goto("/");

  const pane = page.locator(".avatar-pane");
  await expect(pane).toHaveAttribute("data-avatar-model", "hanaka-haru");
  await expect(pane).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
  await expect(page.locator(".avatar-attribution")).toContainText("fregmented · CC-BY-NC-ND-4.0");
  await assertCanvasDrawsVisiblePixels(page);

  await page.getByRole("button", { name: "기쁨" }).click();
  await expect(page.getByRole("button", { name: "기쁨" })).toHaveAttribute("aria-pressed", "true");

  if (EVIDENCE_DIR) {
    mkdirSync(EVIDENCE_DIR, { recursive: true });
    writeFileSync(path.join(EVIDENCE_DIR, "desktop-hanaka-haru.png"), await page.screenshot());
  }

  await page.getByRole("button", { name: "iRUKA(이루카)" }).click();
  await expect(pane).toHaveAttribute("data-avatar-model", "iruka");
  await expect(pane).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
  await assertCanvasDrawsVisiblePixels(page);

  if (EVIDENCE_DIR) {
    writeFileSync(path.join(EVIDENCE_DIR, "desktop-iruka.png"), await page.screenshot());
  }

  // Verify panel collapse on desktop (IA §3)
  await page.getByRole("button", { name: "대화 패널 접기" }).click();
  await expect(page.locator(".companion")).toHaveAttribute("data-panel-collapsed", "true");
  await page.getByRole("button", { name: "대화 패널 열기" }).click();
  await expect(page.locator(".companion")).toHaveAttribute("data-panel-collapsed", "false");

  // Verify mobile viewport (Pixel 7)
  const phone = await browser.newContext({ ...devices["Pixel 7"], baseURL, httpCredentials });
  try {
    const mobile = await phone.newPage();
    if (IS_STANDALONE) {
      await stubStandaloneChatApi(mobile);
    }
    await mobile.goto("/");
    const mobilePane = mobile.locator(".avatar-pane");
    await expect(mobilePane).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
    await assertCanvasDrawsVisiblePixels(mobile);
    await mobile.getByRole("button", { name: "기쁨" }).click();
    await expect(mobile.getByRole("button", { name: "기쁨" })).toHaveAttribute("aria-pressed", "true");
    if (EVIDENCE_DIR) {
      writeFileSync(path.join(EVIDENCE_DIR, "mobile-hanaka-haru.png"), await mobile.screenshot());
    }
  } finally {
    await phone.close();
  }
});
