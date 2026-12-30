import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import {
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

async function openCompanion(page: Page, meta: RealServerMeta) {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto(`${meta.origin}/app`);
  await expect(
    page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
  ).toHaveText(/정상/, { timeout: 20_000 });
  await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", {
    timeout: 20_000,
  });
}

async function sendMessage(page: Page, text: string) {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "전송", exact: true }).click();
}

test("SFW mode hides the avatar and voice, submits sfw turns, persists on reload, and restores Normal", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await prepareOwnerAndProvider(page, meta);
    await openCompanion(page, meta);

    await page.getByRole("button", { name: "SFW", exact: true }).click();
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "sfw");
    await expect(page.locator(".avatar-pane")).toHaveCount(0);
    await expect(page.locator(".companion-stage")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "음성 녹음 시작", exact: true })).toBeDisabled();
    await expect(page.locator(".audio-mute-button")).toBeDisabled();
    await expect(page.getByRole("button", { name: "SFW", exact: true })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    const turnRequestPromise = page.waitForRequest(
      (request) =>
        request.method() === "POST" && new URL(request.url()).pathname === "/api/v1/turns",
    );
    await sendMessage(page, "SFW 모드 메시지");
    const payload = (await turnRequestPromise).postDataJSON() as {
      mode?: string;
      speech?: boolean;
    };
    expect(payload.mode).toBe("sfw");
    expect(payload.speech).toBe(false);
    await expect(
      page.getByText("확인 응답입니다.", { exact: true }),
    ).toBeVisible({ timeout: 20_000 });

    await expect
      .poll(() => page.evaluate(() => window.localStorage.getItem("pda:chat-mode")))
      .toBe("sfw");
    await page.reload();
    await expect(
      page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
    ).toHaveText(/정상/, { timeout: 20_000 });
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "sfw");
    await expect(page.locator(".avatar-pane")).toHaveCount(0);
    await expect(page.locator(".companion-stage")).toHaveCount(0);

    await page.getByRole("button", { name: "Normal", exact: true }).click();
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "normal");
    await expect(page.locator(".avatar-pane")).toHaveCount(1);
    await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", {
      timeout: 20_000,
    });
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("voice assistant mode keeps only the PTT input, persists, and restores Normal composer", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await prepareOwnerAndProvider(page, meta);
    await openCompanion(page, meta);

    await page.getByRole("button", { name: "음성 어시스턴트 모드", exact: true }).click();
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "voice");
    await expect(page.locator(".avatar-pane")).toHaveCount(1);
    await expect(page.getByRole("textbox", { name: "메시지" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "첨부", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "카메라", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "화면 공유", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "전송", exact: true })).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "음성 녹음 시작", exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText("음성 인식을 사용할 수 없습니다. Normal 모드에서 텍스트를 사용하세요."),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "음성 어시스턴트 모드", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect
      .poll(() => page.evaluate(() => window.localStorage.getItem("pda:chat-mode")))
      .toBe("voice");
    await page.screenshot({ path: "test-results/voice-assistant-mode.png", fullPage: true });

    await page.setViewportSize({ width: 1024, height: 768 });
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "voice");
    await expect(page.getByRole("textbox", { name: "메시지" })).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "음성 녹음 시작", exact: true }),
    ).toBeVisible();
    await page.screenshot({ path: "test-results/voice-assistant-mode-fold.png", fullPage: true });

    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "voice");
    await expect(page.getByRole("textbox", { name: "메시지" })).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "음성 녹음 시작", exact: true }),
    ).toBeVisible();
    await page.screenshot({ path: "test-results/voice-assistant-mode-mobile.png", fullPage: true });
    await page.setViewportSize({ width: 1280, height: 900 });

    await page.reload();
    await expect(
      page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
    ).toHaveText(/정상/, { timeout: 20_000 });
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "voice");
    await expect(page.getByRole("textbox", { name: "메시지" })).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "음성 녹음 시작", exact: true }),
    ).toBeVisible();

    await page.getByRole("button", { name: "Normal", exact: true }).click();
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "normal");
    await expect(page.getByRole("textbox", { name: "메시지" })).toBeVisible();
    await expect(page.getByRole("button", { name: "첨부", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "카메라", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "화면 공유", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "전송", exact: true })).toBeVisible();
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("voice assistant mode discards an attachment upload that completes after switching", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await prepareOwnerAndProvider(page, meta);
    await openCompanion(page, meta);

    let releaseUpload!: () => void;
    const uploadGate = new Promise<void>((resolve) => {
      releaseUpload = resolve;
    });
    await page.route("**/api/v1/attachments", async (route) => {
      if (route.request().method() === "POST") {
        await uploadGate;
      }
      await route.continue();
    });
    const uploadStarted = page.waitForRequest(
      (request) =>
        request.method() === "POST" &&
        new URL(request.url()).pathname === "/api/v1/attachments",
    );
    await page.locator('input[type="file"]').setInputFiles({
      name: "race.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("race"),
    });
    await uploadStarted;

    await page.getByRole("button", { name: "음성 어시스턴트 모드", exact: true }).click();
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "voice");
    const deleted = page.waitForRequest(
      (request) =>
        request.method() === "DELETE" &&
        new URL(request.url()).pathname.startsWith("/api/v1/attachments/"),
    );
    releaseUpload();
    await deleted;

    await page.getByRole("button", { name: "Normal", exact: true }).click();
    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "normal");
    await expect(page.locator(".attachment-list")).toHaveCount(0);
    await expect(page.getByText("race.txt")).toHaveCount(0);
  } finally {
    await page.unroute("**/api/v1/attachments").catch(() => {});
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("avatar viewport controls zoom, pan, persist per device, and reset", async ({ page }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await prepareOwnerAndProvider(page, meta);
    await openCompanion(page, meta);
    const pane = page.locator(".avatar-pane");
    const controls = page.locator(".avatar-viewport-controls");
    await expect(controls).toBeVisible();
    await expect(controls.getByRole("button")).toHaveCount(3);
    for (const name of ["아바타 축소", "아바타 확대", "아바타 위치 초기화"]) {
      const button = controls.getByRole("button", { name, exact: true });
      await expect(button).toBeVisible();
      expect((await button.innerText()).trim()).toBe("");
    }

    const initialZoom = Number(await pane.getAttribute("data-avatar-zoom"));
    await controls.getByRole("button", { name: "아바타 확대", exact: true }).click();
    await expect(pane).toHaveAttribute("data-avatar-viewport-source", "stored");
    await expect
      .poll(async () => Number(await pane.getAttribute("data-avatar-zoom")))
      .toBeGreaterThan(initialZoom);
    const zoomed = Number(await pane.getAttribute("data-avatar-zoom"));
    const storedAfterZoom = await page.evaluate(() =>
      window.localStorage.getItem("pda:avatar-viewport"),
    );
    expect(storedAfterZoom).not.toBeNull();
    const parsedZoom = JSON.parse(storedAfterZoom ?? "{}") as { zoom?: number };
    expect(parsedZoom.zoom).toBeCloseTo(zoomed, 5);

    const panXBefore = Number(await pane.getAttribute("data-avatar-pan-x"));
    const panYBefore = Number(await pane.getAttribute("data-avatar-pan-y"));
    const stageBox = await page.locator(".avatar-stage").boundingBox();
    if (!stageBox) throw new Error("avatar stage must be visible");
    const startX = stageBox.x + stageBox.width / 2;
    const startY = stageBox.y + stageBox.height / 2;
    await page.mouse.move(startX, startY);
    await page.mouse.down();
    await page.mouse.move(startX + 70, startY + 50, { steps: 6 });
    await page.mouse.up();
    await expect
      .poll(async () => Number(await pane.getAttribute("data-avatar-pan-x")))
      .not.toBe(panXBefore);
    await expect
      .poll(async () => Number(await pane.getAttribute("data-avatar-pan-y")))
      .not.toBe(panYBefore);

    const storedBeforeReload = {
      zoom: Number(await pane.getAttribute("data-avatar-zoom")),
      panX: Number(await pane.getAttribute("data-avatar-pan-x")),
      panY: Number(await pane.getAttribute("data-avatar-pan-y")),
    };
    const storedAfterPan = await page.evaluate(() =>
      window.localStorage.getItem("pda:avatar-viewport"),
    );
    expect(storedAfterPan).not.toBeNull();
    const parsedPan = JSON.parse(storedAfterPan ?? "{}") as {
      zoom?: number;
      panX?: number;
      panY?: number;
    };
    expect(parsedPan.zoom).toBeCloseTo(storedBeforeReload.zoom, 5);
    expect(parsedPan.panX).toBeCloseTo(storedBeforeReload.panX, 5);
    expect(parsedPan.panY).toBeCloseTo(storedBeforeReload.panY, 5);

    await page.reload();
    await expect(
      page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
    ).toHaveText(/정상/, { timeout: 20_000 });
    await expect(pane).toHaveAttribute("data-avatar-status", "ready", { timeout: 20_000 });
    await expect(pane).toHaveAttribute("data-avatar-viewport-source", "stored");
    expect(Number(await pane.getAttribute("data-avatar-zoom"))).toBeCloseTo(
      storedBeforeReload.zoom,
      5,
    );
    expect(Number(await pane.getAttribute("data-avatar-pan-x"))).toBeCloseTo(
      storedBeforeReload.panX,
      5,
    );
    expect(Number(await pane.getAttribute("data-avatar-pan-y"))).toBeCloseTo(
      storedBeforeReload.panY,
      5,
    );

    await controls.getByRole("button", { name: "아바타 위치 초기화", exact: true }).click();
    await expect
      .poll(() => page.evaluate(() => window.localStorage.getItem("pda:avatar-viewport")))
      .toBeNull();
    await expect(pane).toHaveAttribute("data-avatar-viewport-source", /^(default|none)$/);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
