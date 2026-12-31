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

const STUB_CHARACTER_ID = "11111111-1111-4111-8111-000000000001";

async function stubStandaloneChatApi(page: Page) {
  await page.route("**/api/v1/auth/status", (route) => route.fulfill({ status: 404, json: {} }));
  await page.route("**/api/v1/setup/bootstrap/status", (route) =>
    route.fulfill({ status: 404, json: {} }),
  );
  let nextId = 0;
  const bundles: Record<string, Record<string, unknown>> = {};
  let activeId: string | null = null;
  let activeVersion = 1;
  let activeEpoch = 1;
  let activeBundleVersion = 1;
  let generationSeq = 0;
  let activeGeneration = "gen-0";
  const activations = new Map<string, { body: string; response: Record<string, unknown> }>();
  const current = () => (activeId ? bundles[activeId] ?? null : null);
  const activeView = () => {
    const active = current();
    if (!active) return null;
    return {
      ...active,
      active: {
        character_id: activeId,
        bundle_version: activeBundleVersion,
        generation_id: activeGeneration,
        epoch: activeEpoch,
        version: activeVersion,
      },
    };
  };
  const newId = () => `11111111-1111-4111-8111-${String(++nextId).padStart(12, "0")}`;
  let memories: Record<string, unknown>[] = [];
  await page.route("**/api/v1/providers", (route) => route.fulfill({ json: { items: [] } }));
  await page.route("**/api/v1/memories**", async (route) => {
    const url = new URL(route.request().url());
    if (route.request().method() === "GET" && url.pathname.endsWith("/export")) {
      return route.fulfill({ json: { exported_at: "2026-12-20T00:00:00Z", memories, revisions: [], links: [], tombstones: [] } });
    }
    if (route.request().method() === "GET") {
      const characterId = url.searchParams.get("character_id");
      const scope = url.searchParams.get("scope");
      const filtered = memories.filter((item) => {
        if (characterId) return item.scope_kind === "character" && item.character_id === characterId;
        if (scope === "owner_shared") return item.scope_kind === "owner_shared";
        return true;
      });
      return route.fulfill({ json: { items: filtered } });
    }
    if (route.request().method() === "POST" && url.pathname.endsWith("/pin")) {
      const input = route.request().postDataJSON();
      const id = url.pathname.split("/").slice(-2)[0];
      memories = memories.map((item) => (item.id === id ? { ...item, pinned: input.pinned, version: Number(item.version) + 1 } : item));
      return route.fulfill({ json: memories.find((item) => item.id === id) });
    }
    if (route.request().method() === "PATCH") {
      const input = route.request().postDataJSON();
      const id = url.pathname.split("/").pop();
      memories = memories.map((item) => (item.id === id ? { ...item, ...input, version: Number(item.version) + 1 } : item));
      return route.fulfill({ json: memories.find((item) => item.id === id) });
    }
    if (route.request().method() === "DELETE") {
      const id = url.pathname.split("/").pop();
      memories = memories.filter((item) => item.id !== id);
      return route.fulfill({ json: { id } });
    }
    return route.fulfill({ json: { items: [] } });
  });
  await page.route("**/api/v1/memories/*/history", (route) => route.fulfill({ json: { items: [] } }));
  await page.route("**/api/v1/memories/*/links", (route) => route.fulfill({ json: { items: [] } }));
  await page.route("**/api/v1/characters", async (route) => {
    if (route.request().method() === "POST") {
      const input = route.request().postDataJSON();
      const id = newId();
      const rigPath = input.rig_path ?? `/models/${input.model_id}/rig.json`;
      const created = { id, name: input.name, version: 1,
        persona_id: `22222222-2222-4222-8222-${id.slice(-12)}`,
        live2d: { character_id: id, model_id: input.model_id, rig_path: rigPath },
        personality: { character_id: id, core_version: 1, tone: input.tone },
        voice: { character_id: id, provider_id: null, voice: null, style: null } };
      bundles[id] = created;
      if (activeId === null) {
        activeId = id;
        activeVersion = 1;
        activeEpoch = 1;
        activeBundleVersion = Number(created.version ?? 1);
        activeGeneration = `gen-${++generationSeq}`;
      }
      await route.fulfill({ status: 201, json: created });
    } else await route.fulfill({ json: Object.values(bundles) });
  });
  await page.route("**/api/v1/characters/*/activate", async (route) => {
    const id = route.request().url().split("/characters/")[1].split("/")[0];
    const target = bundles[id];
    if (!target) return route.fulfill({ status: 404, json: { code: "not_found", message: "요청한 항목을 찾을 수 없습니다." } });
    const idempotencyKey = route.request().headers()["idempotency-key"];
    if (!idempotencyKey || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(idempotencyKey)) {
      return route.fulfill({ status: 422, json: { code: "validation_error", message: "Idempotency-Key 헤더가 필요합니다." } });
    }
    const bodyText = route.request().postData() ?? "";
    let input: Record<string, unknown> | null = null;
    try {
      const parsed: unknown = JSON.parse(bodyText);
      input = typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
        ? (parsed as Record<string, unknown>)
        : null;
    } catch {
      input = null;
    }
    if (
      !input ||
      typeof input.expected_version !== "number" ||
      typeof input.expected_epoch !== "number" ||
      typeof input.expected_bundle_version !== "number"
    ) {
      return route.fulfill({ status: 422, json: { code: "validation_error", message: "전환 본문이 올바르지 않습니다." } });
    }
    const prior = activations.get(idempotencyKey);
    if (prior) {
      if (prior.body !== bodyText) {
        return route.fulfill({ status: 409, json: { code: "character_request_conflict", message: "같은 요청 키에 다른 본문을 사용할 수 없습니다." } });
      }
      return route.fulfill({ json: prior.response });
    }
    if (input.expected_version !== activeVersion || input.expected_epoch !== activeEpoch) {
      return route.fulfill({ status: 409, json: { code: "active_character_conflict", message: "활성 캐릭터 상태가 변경되었습니다." } });
    }
    if (input.expected_bundle_version !== Number(target.version ?? 1)) {
      return route.fulfill({ status: 409, json: { code: "character_version_conflict", message: "캐릭터 묶음 버전이 변경되었습니다." } });
    }
    if (activeId === id && activeBundleVersion === Number(target.version ?? 1)) {
      const response = activeView() ?? {};
      activations.set(idempotencyKey, { body: bodyText, response });
      return route.fulfill({ json: response });
    }
    activeId = id;
    activeVersion += 1;
    activeEpoch += 1;
    activeBundleVersion = Number(target.version ?? 1);
    activeGeneration = `gen-${++generationSeq}`;
    const response = activeView() ?? {};
    activations.set(idempotencyKey, { body: bodyText, response });
    await route.fulfill({ json: response });
  });
  await page.route("**/api/v1/characters/*/personality/traits", (route) =>
    route.fulfill({
      json: {
        persona_id: "22222222-2222-4222-8222-222222222222", version: 1, updated_at: "2026-12-20T00:00:00Z",
        traits: { tone_tags: [], tastes: [], habits: [], relationship: { warmth: 0.5, playfulness: 0.3, formality: 0.5 } },
      },
    }),
  );
  await page.route("**/api/v1/characters/*/personality/traits/history", (route) => route.fulfill({ json: { items: [] } }));
  await page.route("**/api/v1/characters/*/personality/base/history", (route) => route.fulfill({ json: { items: [] } }));
  await page.route("**/api/v1/characters/*/personality/calibrations", (route) => route.fulfill({ json: { items: [] } }));
  await page.route("**/api/v1/characters/*/personality", async (route) => {
    const id = route.request().url().split("/characters/")[1].split("/")[0];
    const target = bundles[id];
    if (target && route.request().method() === "PATCH") {
      const input = route.request().postDataJSON();
      bundles[id] = {
        ...target,
        version: Number(target.version ?? 1) + 1,
        personality: { ...(target.personality as Record<string, unknown>), tone: input.tone, system_prompt: input.system_prompt },
      };
    }
    await route.fulfill({ json: bundles[id] ?? {} });
  });
  await page.route("**/api/v1/characters/*/voice", async (route) => {
    const id = route.request().url().split("/characters/")[1].split("/")[0];
    const target = bundles[id];
    if (target && route.request().method() === "PATCH") {
      const input = route.request().postDataJSON();
      bundles[id] = {
        ...target,
        version: Number(target.version ?? 1) + 1,
        voice: { character_id: id, provider_id: input.provider_id, voice: input.voice, style: input.style },
      };
    }
    await route.fulfill({ json: bundles[id] ?? {} });
  });
  await page.route("**/api/v1/characters/*/model", async (route) => {
    const id = route.request().url().split("/characters/")[1].split("/")[0];
    const target = bundles[id];
    if (target && route.request().method() === "PATCH") {
      const input = route.request().postDataJSON();
      bundles[id] = {
        ...target,
        version: Number(target.version ?? 1) + 1,
        live2d: {
          character_id: id,
          model_id: input.model_id,
          rig_path: input.rig_path ?? `/models/${input.model_id}/rig.json`,
        },
      };
    }
    await route.fulfill({ json: bundles[id] ?? {} });
  });
  await page.route("**/api/v1/characters/*", (route) => {
    const id = route.request().url().split("/characters/")[1].split("/")[0];
    return route.fulfill({ json: bundles[id] ?? {} });
  });
  // Registered after the wildcard detail route so /characters/active wins.
  await page.route("**/api/v1/characters/active", (route) => {
    const view = activeView();
    if (!view) {
      return route.fulfill({ status: 409, json: { code: "character_mapping_required", message: "활성 캐릭터가 없습니다." } });
    }
    return route.fulfill({ json: view });
  });
  // Expose a helper to seed memories for the memory-view tests.
  (page as Page & { __seedMemories?: (items: Record<string, unknown>[]) => void }).__seedMemories = (items) => {
    memories = items;
  };
  await page.route("**/api/v1/conversations/active", (route) => {
    const active = current();
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ id: "conv-avatar-e2e", persona_id: active?.persona_id ?? "22222222-2222-4222-8222-222222222222", persona_name: active?.name ?? "Main", character: active, character_id: active?.id, bundle_version: active?.version }),
    });
  });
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
    const content = page.locator(".chat-drawer");
    await content.focus();
    await content.press("End");
    await expect.poll(() => content.evaluate((element) => {
      const scroller = element.closest(".pane-scroll");
      const target = scroller instanceof HTMLElement && scroller.scrollHeight > scroller.clientHeight ? scroller : element;
      return target.scrollTop;
    })).toBeGreaterThan(0);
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
  await expect(page.locator(".avatar-error")).toHaveAttribute("data-error-code", "ASSET_LOAD_FAILED");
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
    await reducedPage.getByRole("link", { name: "설정", exact: true }).click();
    await expect(reducedPage.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible();
    await expect(reducedPage.getByRole("button", { name: "모션 감소 켜짐" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expect(reducedPage.getByRole("button", { name: "새 캐릭터 등록" })).toBeVisible();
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

  await page.getByRole("link", { name: "설정", exact: true }).click();
  await expect(page.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible();
  await page.getByRole("button", { name: "새 캐릭터 등록" }).click();
  const createDialog = page.getByRole("dialog", { name: "캐릭터 등록" });
  await expect(createDialog).toBeVisible();
  await createDialog.getByLabel("이름", { exact: true }).fill("커스텀 캐릭터");
  await createDialog.getByLabel("아바타 모델", { exact: true }).selectOption("__custom__");
  await createDialog.getByLabel("캐릭터팩 모델 ID", { exact: true }).fill("custom-pack-01");
  await createDialog.getByLabel("모델 경로").fill(rigPath);
  await createDialog.getByRole("button", { name: "캐릭터 저장", exact: true }).click();
  // Saving does not close the create modal; the close button does.
  await expect(createDialog).toBeVisible();
  await createDialog.getByRole("button", { name: "캐릭터 등록 닫기" }).click();
  await expect(createDialog).toBeHidden();

  // The created character is shown in the grid card; open it to verify details.
  await page.getByRole("button", { name: "커스텀 캐릭터 수정" }).click();
  const editDialog = page.getByRole("dialog", { name: /캐릭터 수정/ });
  await expect(editDialog).toBeVisible();
  await expect(editDialog).toContainText(rigPath);
  await expect(editDialog).toContainText("custom-pack-01 · 사용자 설정 캐릭터팩");
  await editDialog.getByRole("button", { name: "캐릭터 수정 닫기" }).click();
  await expect(editDialog).toBeHidden();

  await page.getByRole("button", { name: "돌아가기" }).click();
  const pane = page.locator(".avatar-pane");
  await expect(pane).toHaveAttribute("data-avatar-model", "custom-pack-01");
  await expect(pane).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
  await assertCanvasDrawsVisiblePixels(page);

  if (EVIDENCE_DIR) {
    mkdirSync(EVIDENCE_DIR, { recursive: true });
    writeFileSync(path.join(EVIDENCE_DIR, "desktop-custom-pack.png"), await page.screenshot());
  }

  // Invalid model id is rejected before the request is sent.
  await page.getByRole("link", { name: "설정", exact: true }).click();
  await page.getByRole("button", { name: "새 캐릭터 등록" }).click();
  const invalidDialog = page.getByRole("dialog", { name: "캐릭터 등록" });
  await invalidDialog.getByLabel("이름", { exact: true }).fill("잘못된 캐릭터");
  await invalidDialog.getByLabel("아바타 모델", { exact: true }).selectOption("__custom__");
  await invalidDialog.getByLabel("캐릭터팩 모델 ID", { exact: true }).fill("../escape");
  await invalidDialog.getByRole("button", { name: "캐릭터 저장", exact: true }).click();
  await expect(invalidDialog.getByRole("alert")).toContainText("모델 ID는 소문자, 숫자, 하이픈만 사용할 수 있으며");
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
  await page.getByRole("link", { name: "설정", exact: true }).click();
  await expect(page.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible();
  await page.getByRole("button", { name: "새 캐릭터 등록" }).click();
  const createDialog = page.getByRole("dialog", { name: "캐릭터 등록" });
  await createDialog.getByLabel("이름", { exact: true }).fill("Synthetic iRUKA");
  await createDialog.getByLabel("아바타 모델", { exact: true }).selectOption("iruka");
  await createDialog.getByRole("checkbox").check();
  await createDialog.getByRole("button", { name: "캐릭터 저장", exact: true }).click();
  await expect(createDialog).toBeVisible();
  await createDialog.getByRole("button", { name: "캐릭터 등록 닫기" }).click();
  await expect(createDialog).toBeHidden();
  const card = page.getByRole("button", { name: "Synthetic iRUKA 수정" });
  await expect(card).toBeVisible();
  await expect(card.locator(".character-thumb-overlay")).toHaveText("Synthetic iRUKA (v1)");
  // The active character is marked by the green dot overlay.
  await expect(card.locator(".character-active-dot")).toBeVisible();
  const detailSummary = page.locator("[data-character-id][data-bundle-version]");
  await expect(detailSummary).toHaveAttribute("data-bundle-version", "1");
  await expect(detailSummary).toHaveAttribute("data-character-id", STUB_CHARACTER_ID);
  if (EVIDENCE_DIR) {
    writeFileSync(
      path.join(EVIDENCE_DIR, "desktop-character-settings.png"),
      await page.screenshot({ fullPage: true }),
    );
  }

  await page.getByRole("button", { name: "돌아가기" }).click();
  await expect(pane).toHaveAttribute("data-avatar-model", "iruka");
  await expect(pane).toHaveAttribute("data-character-id", STUB_CHARACTER_ID);
  await expect(pane).toHaveAttribute("data-bundle-version", "1");
  await page.reload();
  await expect(pane).toHaveAttribute("data-character-id", STUB_CHARACTER_ID);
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

test("character grid uses thumbnail cards with overlay and a green active dot", async ({ page }) => {
  await stubStandaloneChatApi(page);
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.goto("/");
  await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
  await page.getByRole("link", { name: "설정", exact: true }).click();
  await expect(page.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible();

  // Register one character so the grid has a card.
  await page.getByRole("button", { name: "새 캐릭터 등록" }).click();
  const createDialog = page.getByRole("dialog", { name: "캐릭터 등록" });
  await createDialog.getByLabel("이름", { exact: true }).fill("그리드 캐릭터");
  await createDialog.getByRole("button", { name: "캐릭터 저장", exact: true }).click();
  await expect(createDialog).toBeVisible();
  await createDialog.getByRole("button", { name: "캐릭터 등록 닫기" }).click();
  await expect(createDialog).toBeHidden();

  const grid = page.locator(".character-grid");
  await expect(grid).toBeVisible();
  await expect(grid).toHaveCSS("display", "grid");
  const card = page.getByRole("button", { name: "그리드 캐릭터 수정" });
  await expect(card).toBeVisible();
  await expect(card.locator(".character-thumb-overlay")).toHaveText("그리드 캐릭터 (v1)");
  // Thumbnail image (bundled model) is rendered in the card.
  await expect(card.locator(".character-thumb-image")).toBeVisible();
  // The active character shows the green dot overlay in the top-right corner of the thumbnail.
  const dot = card.locator(".character-active-dot");
  await expect(dot).toBeVisible();
  const thumbBox = await card.locator(".character-thumb").boundingBox();
  const dotBox = await dot.boundingBox();
  expect(thumbBox).not.toBeNull();
  expect(dotBox).not.toBeNull();
  if (thumbBox && dotBox) {
    expect(dotBox.x + dotBox.width).toBeGreaterThan(thumbBox.x + thumbBox.width * 0.6);
    expect(dotBox.y).toBeLessThan(thumbBox.y + thumbBox.height * 0.4);
  }
});

test("character edit modal saves on button click without closing and closes via the close button", async ({ page }) => {
  await stubStandaloneChatApi(page);
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.goto("/");
  await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
  await page.getByRole("link", { name: "설정", exact: true }).click();

  // Create a character first.
  await page.getByRole("button", { name: "새 캐릭터 등록" }).click();
  const createDialog = page.getByRole("dialog", { name: "캐릭터 등록" });
  await createDialog.getByLabel("이름", { exact: true }).fill("수정 캐릭터");
  await createDialog.getByRole("button", { name: "캐릭터 저장", exact: true }).click();
  await expect(createDialog).toBeVisible();
  await createDialog.getByRole("button", { name: "캐릭터 등록 닫기" }).click();
  await expect(createDialog).toBeHidden();

  // Open the edit modal from the grid card.
  await page.getByRole("button", { name: "수정 캐릭터 수정" }).click();
  const editDialog = page.getByRole("dialog", { name: /캐릭터 수정/ });
  await expect(editDialog).toBeVisible();

  // Saving does NOT close the modal.
  await editDialog.getByLabel("성격 말투 수정").fill("updated tone");
  await editDialog.getByRole("button", { name: "성격 설정 저장", exact: true }).click();
  await expect(editDialog).toBeVisible();
  await expect(editDialog.getByRole("status")).toContainText("성격 설정을 저장했습니다.");

  // The close button closes the modal.
  await editDialog.getByRole("button", { name: "캐릭터 수정 닫기" }).click();
  await expect(editDialog).toBeHidden();
});

test("the active character can be switched from the character edit modal", async ({ page }) => {
  await stubStandaloneChatApi(page);
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.goto("/");
  await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
  await page.getByRole("link", { name: "설정", exact: true }).click();

  // Register two characters; the first created one starts active.
  for (const name of ["첫 캐릭터", "둘째 캐릭터"]) {
    await page.getByRole("button", { name: "새 캐릭터 등록" }).click();
    const createDialog = page.getByRole("dialog", { name: "캐릭터 등록" });
    await createDialog.getByLabel("이름", { exact: true }).fill(name);
    await createDialog.getByRole("button", { name: "캐릭터 저장", exact: true }).click();
    await expect(createDialog).toBeVisible();
    await createDialog.getByRole("button", { name: "캐릭터 등록 닫기" }).click();
    await expect(createDialog).toBeHidden();
  }
  const firstCard = page.getByRole("button", { name: "첫 캐릭터 수정" });
  const secondCard = page.getByRole("button", { name: "둘째 캐릭터 수정" });
  await expect(firstCard.locator(".character-active-dot")).toBeVisible();
  await expect(secondCard.locator(".character-active-dot")).toHaveCount(0);

  // Open the second character's edit modal and switch it to active.
  await secondCard.click();
  const editDialog = page.getByRole("dialog", { name: /캐릭터 수정/ });
  await expect(editDialog).toBeVisible();
  const activateButton = editDialog.getByRole("button", { name: "활성 캐릭터로 설정", exact: true });
  await expect(activateButton).toBeEnabled();
  await activateButton.click();
  await expect(editDialog.getByRole("status")).toContainText("활성 캐릭터로 설정했습니다.");
  // The modal stays open and the button reflects the active state.
  await expect(editDialog).toBeVisible();
  await expect(editDialog.getByRole("button", { name: "현재 활성 캐릭터", exact: true })).toBeDisabled();
  await editDialog.getByRole("button", { name: "캐릭터 수정 닫기" }).click();
  await expect(editDialog).toBeHidden();

  // The active dot moved to the second character.
  await expect(secondCard.locator(".character-active-dot")).toBeVisible();
  await expect(firstCard.locator(".character-active-dot")).toHaveCount(0);

  // The active character is also used by the conversation screen.
  await page.getByRole("button", { name: "돌아가기" }).click();
  await expect(page.locator(".avatar-pane")).toHaveAttribute("data-character-id", "11111111-1111-4111-8111-000000000002");
});

test("memory is moved to settings: shared memory globally and character memory inside the character modal", async ({
  page,
}) => {
  await stubStandaloneChatApi(page);
  const characterId = STUB_CHARACTER_ID;
  (page as Page & { __seedMemories?: (items: Record<string, unknown>[]) => void }).__seedMemories?.([
    {
      id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", scope_kind: "owner_shared", character_id: null,
      area: "personal", type: "semantic", layer: "long_term", content: "공통 기억 항목",
      fact_kind: "explicit", confidence: 0.8, importance: 0.5, valid_from: null, valid_to: null,
      pinned: false, status: "active", version: 1, sources: [], updated_at: "2026-12-20T00:00:00Z",
    },
    {
      id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", scope_kind: "character", character_id: characterId,
      area: "self", type: "episodic", layer: "recent", content: "캐릭터 기억 항목",
      fact_kind: "explicit", confidence: 0.8, importance: 0.5, valid_from: null, valid_to: null,
      pinned: false, status: "active", version: 1, sources: [], updated_at: "2026-12-20T00:00:00Z",
    },
  ]);
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.goto("/");
  await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
  await page.getByRole("link", { name: "설정", exact: true }).click();

  // Create a character so the active id and the character modal are available.
  await page.getByRole("button", { name: "새 캐릭터 등록" }).click();
  const createDialog = page.getByRole("dialog", { name: "캐릭터 등록" });
  await createDialog.getByLabel("이름", { exact: true }).fill("기억 캐릭터");
  await createDialog.getByRole("button", { name: "캐릭터 저장", exact: true }).click();
  await expect(createDialog).toBeVisible();
  await createDialog.getByRole("button", { name: "캐릭터 등록 닫기" }).click();
  await expect(createDialog).toBeHidden();

  // 1. Shared memory appears in the global settings page.
  const sharedSection = page.getByRole("region", { name: "공통 기억" });
  await expect(sharedSection).toBeVisible();
  await expect(sharedSection.getByRole("button", { name: /공통 기억 항목/ })).toBeVisible();
  await expect(sharedSection.getByRole("button", { name: /캐릭터 기억 항목/ })).toHaveCount(0);

  // 2. Character memory appears inside the character modal, not on the settings page.
  await page.getByRole("button", { name: "기억 캐릭터 수정" }).click();
  const editDialog = page.getByRole("dialog", { name: /캐릭터 수정/ });
  await expect(editDialog).toBeVisible();
  const characterMemory = editDialog.getByRole("region", { name: "캐릭터 기억" });
  await expect(characterMemory).toBeVisible();
  await expect(characterMemory.getByRole("button", { name: /캐릭터 기억 항목/ })).toBeVisible();
  await expect(characterMemory.getByRole("button", { name: /공통 기억 항목/ })).toHaveCount(0);

  await editDialog.getByRole("button", { name: "캐릭터 수정 닫기" }).click();
  await expect(editDialog).toBeHidden();
});
