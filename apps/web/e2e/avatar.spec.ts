import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { devices, expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { assertInputInsideScene, assertSubtitlePlacement } from "./helpers";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SYNTHETIC_DIR = path.resolve(__dirname, "../../../packages/live2d-adapter/fixtures/synthetic");
const SYNTHETIC_RIG = readFileSync(path.join(SYNTHETIC_DIR, "rig.json"));
const SYNTHETIC_PNG = readFileSync(path.join(SYNTHETIC_DIR, "parts/face_base.png"));
const EVIDENCE_DIR = process.env.PDA_CAPTURE_EVIDENCE_DIR;

async function stubStandaloneChatApi(page: Page) {
  await page.route("**/api/v1/auth/status", (route) => route.fulfill({ status: 404, json: {} }));
  let bundle: Record<string, unknown> | null = null;
  await page.route("**/api/v1/providers", (route) => route.fulfill({ json: { items: [] } }));
  await page.route("**/api/v1/characters", async (route) => {
    if (route.request().method() === "POST") {
      const input = route.request().postDataJSON();
      const rigPath = input.rig_path ?? `/models/${input.model_id}/rig.json`;
      bundle = { id: "11111111-1111-4111-8111-111111111111", name: input.name, version: 1,
        persona_id: "22222222-2222-4222-8222-222222222222",
        live2d: { character_id: "11111111-1111-4111-8111-111111111111", model_id: input.model_id, rig_path: rigPath },
        personality: { character_id: "11111111-1111-4111-8111-111111111111", core_version: 1, tone: input.tone },
        voice: { character_id: "11111111-1111-4111-8111-111111111111", provider_id: null, voice: null, style: null } };
      await route.fulfill({ status: 201, json: bundle });
    } else await route.fulfill({ json: bundle ? [bundle] : [] });
  });
  await page.route("**/api/v1/characters/*/model", async (route) => {
    if (bundle && route.request().method() === "PATCH") {
      const input = route.request().postDataJSON();
      bundle = {
        ...bundle,
        version: Number(bundle.version ?? 1) + 1,
        live2d: {
          character_id: bundle.id as string,
          model_id: input.model_id,
          rig_path: input.rig_path ?? `/models/${input.model_id}/rig.json`,
        },
      };
    }
    await route.fulfill({ json: bundle ?? {} });
  });
  await page.route("**/api/v1/characters/*", (route) => route.fulfill({ json: bundle ?? {} }));
  await page.route("**/api/v1/conversations/active", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ id: "conv-avatar-e2e", persona_id: "22222222-2222-4222-8222-222222222222", persona_name: bundle?.name ?? "Main", character: bundle, character_id: bundle?.id, bundle_version: bundle?.version }),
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

test("only the latest utterance and response appear above and below the character", async ({ page }) => {
  await stubStandaloneChatApi(page);
  const latestUser = "최근 사용자 발화 ".repeat(80);
  const latestReply = "긴 응답도 캐릭터를 가리지 않고 위에서 읽을 수 있습니다. ".repeat(100);
  const items = [
    ["user", "이전 사용자 발화", "old"], ["assistant", "이전 응답", "old"],
    ["user", latestUser, "latest"], ["assistant", latestReply, "latest"],
  ].map(([role, text, turn_id], index) => ({
    id: String(index), turn_id, role, text, state: "succeeded", error_code: null,
    sequence: index + 1, created_at: "2026-12-20T00:00:00Z",
  }));
  await page.route("**/api/v1/messages**", (route) => route.fulfill({ json: { items, next_cursor: null } }));
  await page.goto("/");
  await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", { timeout: 20000 });
  await expect(page.getByText("이전 사용자 발화", { exact: true })).toHaveCount(0);
  await expect(page.getByText("이전 응답", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "내 발화" }).locator("p")).toHaveCount(1);
  await expect(page.getByRole("region", { name: "에이전트 응답" }).locator("p")).toHaveCount(1);
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    await assertSubtitlePlacement(page);
    const content = page.getByLabel("응답 내용", { exact: true });
    await content.focus();
    await content.press("End");
    await expect.poll(() => content.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
    await assertInputInsideScene(page);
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
    await reducedPage.getByRole("button", { name: "설정", exact: true }).click();
    await expect(reducedPage.getByRole("heading", { name: "캐릭터 설정" })).toBeVisible();
    await expect(reducedPage.getByRole("button", { name: "모션 감소 켜짐" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  } finally {
    await reducedContext.close();
  }
});

test("S5: non-bundled character pack can be entered directly and rendered without hanaka-haru fallback", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.goto("/");
  await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });

  const rigPath = "/models/custom-pack-01/rig.json";
  await page.route("**/models/custom-pack-01/rig.json", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: SYNTHETIC_RIG }),
  );
  await page.route("**/models/custom-pack-01/parts/face_base.png", (route) =>
    route.fulfill({ status: 200, contentType: "image/png", body: SYNTHETIC_PNG }),
  );

  await page.getByRole("button", { name: "설정", exact: true }).click();
  await expect(page.getByRole("heading", { name: "캐릭터 설정" })).toBeVisible();
  await page.getByLabel("이름", { exact: true }).fill("커스텀 캐릭터");
  await page.getByLabel("Live2D 모델", { exact: true }).selectOption("__custom__");
  await page.getByLabel("캐릭터팩 모델 ID", { exact: true }).fill("custom-pack-01");
  await page.getByLabel("리깅 경로").fill(rigPath);
  await page.getByRole("button", { name: "캐릭터 저장", exact: true }).click();

  const detail = page.getByRole("article", { name: "캐릭터 상세" });
  await expect(detail).toBeVisible();
  await expect(detail).toContainText(rigPath);
  await expect(detail).toContainText("custom-pack-01 · 사용자 설정 캐릭터팩");

  await page.getByRole("button", { name: "대화로 돌아가기" }).click();
  const pane = page.locator(".avatar-pane");
  await expect(pane).toHaveAttribute("data-avatar-model", "custom-pack-01");
  await expect(pane).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
  await assertCanvasDrawsVisiblePixels(page);

  if (EVIDENCE_DIR) {
    mkdirSync(EVIDENCE_DIR, { recursive: true });
    writeFileSync(path.join(EVIDENCE_DIR, "desktop-custom-pack.png"), await page.screenshot());
  }

  // Invalid model id is rejected before the request is sent.
  await page.getByRole("button", { name: "설정", exact: true }).click();
  await page.getByLabel("이름", { exact: true }).fill("잘못된 캐릭터");
  await page.getByLabel("Live2D 모델", { exact: true }).selectOption("__custom__");
  await page.getByLabel("캐릭터팩 모델 ID", { exact: true }).fill("../escape");
  await page.getByRole("button", { name: "캐릭터 저장", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("모델 ID는 소문자·숫자·하이픈 형식");
});

test("S4: character registration preserves its bundle across reconnect and renders the server model", async ({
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
  await assertInputInsideScene(page);
  await assertCanvasDrawsVisiblePixels(page);

  // Top bar, bottom bar, chat toggle, and emotion/expression selector are removed from main view.
  await expect(page.locator('[data-chrome="top"]')).toHaveCount(0);
  await expect(page.locator(".app-header")).toHaveCount(0);
  await expect(page.locator(".reply-state-pill")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "대화 숨기기" })).toHaveCount(0);
  await expect(page.locator('[data-chrome="bottom"]')).toHaveCount(0);
  await expect(page.locator(".avatar-controls")).toHaveCount(0);
  await expect(page.getByRole("group", { name: "기본 표정" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "기쁨" })).toHaveCount(0);

  // Connection status lives in sidebar.
  const nav = page.getByRole("navigation", { name: "주 메뉴" });
  await expect(nav.getByRole("status")).toBeVisible();

  if (EVIDENCE_DIR) {
    mkdirSync(EVIDENCE_DIR, { recursive: true });
    writeFileSync(path.join(EVIDENCE_DIR, "desktop-hanaka-haru.png"), await page.screenshot());
  }

  // Character registration replaces the old device-local appearance switch (#11).
  await page.getByRole("button", { name: "설정", exact: true }).click();
  await expect(page.getByRole("heading", { name: "캐릭터 설정" })).toBeVisible();
  await page.getByLabel("이름", { exact: true }).fill("Synthetic iRUKA");
  await page.getByLabel("Live2D 모델", { exact: true }).selectOption("iruka");
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: "캐릭터 저장", exact: true }).click();
  const detail = page.getByRole("article", { name: "캐릭터 상세" });
  await expect(detail).toHaveAttribute("data-bundle-version", "1");
  await expect(detail).toHaveAttribute("data-character-id", "11111111-1111-4111-8111-111111111111");
  await expect(page.getByRole("button", { name: "Synthetic iRUKA · v1 · 활성" })).toBeVisible();
  if (EVIDENCE_DIR) {
    writeFileSync(
      path.join(EVIDENCE_DIR, "desktop-character-settings.png"),
      await page.screenshot({ fullPage: true }),
    );
  }

  await page.getByRole("button", { name: "대화로 돌아가기" }).click();
  await expect(pane).toHaveAttribute("data-avatar-model", "iruka");
  await expect(pane).toHaveAttribute("data-character-id", "11111111-1111-4111-8111-111111111111");
  await expect(pane).toHaveAttribute("data-bundle-version", "1");
  await page.reload();
  await expect(pane).toHaveAttribute("data-character-id", "11111111-1111-4111-8111-111111111111");
  await expect(pane).toHaveAttribute("data-bundle-version", "1");
  await expect(pane).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
  await assertCanvasDrawsVisiblePixels(page);

  if (EVIDENCE_DIR) {
    writeFileSync(path.join(EVIDENCE_DIR, "desktop-iruka.png"), await page.screenshot());
  }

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
    await assertInputInsideScene(mobile);
    await assertCanvasDrawsVisiblePixels(mobile);
    await expect(mobile.locator('[data-chrome="top"]')).toHaveCount(0);
    await expect(mobile.locator(".app-header")).toHaveCount(0);
    await expect(mobile.locator('[data-chrome="bottom"]')).toHaveCount(0);
    await expect(mobile.getByRole("group", { name: "기본 표정" })).toHaveCount(0);
    await expect(mobile.getByRole("navigation", { name: "주 메뉴" }).getByRole("status")).toBeVisible();
    if (EVIDENCE_DIR) {
      writeFileSync(path.join(EVIDENCE_DIR, "mobile-hanaka-haru.png"), await mobile.screenshot());
    }
  } finally {
    await phone.close();
  }
});
