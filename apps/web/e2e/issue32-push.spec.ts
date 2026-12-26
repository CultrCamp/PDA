import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import {
  apiRequest,
  openCompanion,
  prepareOwnerAndProvider,
  seedPushSubscription,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

test("desktop status panel lists and deletes a push subscription without exposing endpoint", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    await page.setViewportSize({ width: 1280, height: 900 });
    await prepareOwnerAndProvider(page, meta);
    await page.goto(`${meta.origin}/app`);
    await openCompanion(page);

    const seeded = await seedPushSubscription(page, {
      deviceId: "e2e-panel-device",
    });

    await page.getByRole("button", { name: "앱·연결" }).click();
    const dialog = page.getByRole("dialog", { name: "앱 설치 및 연결 상태" });
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByRole("heading", { name: "알림 및 Web Push" }),
    ).toBeVisible();

    const row = dialog.locator(`[data-subscription-id="${seeded.id}"]`);
    await expect(row).toBeVisible();
    await expect(row).toContainText("활성");
    await expect(dialog).not.toContainText("push.example.test");

    await row.getByRole("button", { name: /구독 삭제$/ }).click();
    await expect(dialog.locator(".pwa-subscription-row")).toHaveCount(0);
    await expect(dialog).toContainText("등록된 Web Push 구독이 없습니다.");
    await expect(dialog).toContainText("구독을 삭제했습니다.");

    const listed = await apiRequest<{ items: { id: string }[] }>(
      page,
      "/api/v1/push/subscriptions",
    );
    expect(listed.status).toBe(200);
    expect(listed.body.items.some((item) => item.id === seeded.id)).toBe(false);
  } finally {
    if (child && meta) stopRealServerHarness(child, meta.workdir);
  }
});

test("mobile notification settings deletes a push subscription and security sign-out works", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    await page.setViewportSize({ width: 390, height: 844 });
    await prepareOwnerAndProvider(page, meta);
    await page.goto(`${meta.origin}/app`);
    await openCompanion(page);

    const seeded = await seedPushSubscription(page, {
      deviceId: "e2e-mobile-device",
    });

    const tabNav = page.getByRole("navigation", { name: "주 메뉴" });
    await tabNav.getByRole("link", { name: "더보기" }).click();
    await expect(page).toHaveURL(/\/settings$/);
    await page.getByRole("link", { name: "알림", exact: true }).click();
    await expect(page).toHaveURL(/\/settings\/notifications$/);

    await expect(
      page.getByRole("heading", { name: "알림 및 Web Push" }),
    ).toBeVisible();
    const row = page.locator(`[data-subscription-id="${seeded.id}"]`);
    await expect(row).toBeVisible();
    await expect(row).toContainText("활성");

    await row.getByRole("button", { name: /구독 삭제$/ }).click();
    await expect(page.locator(".pwa-subscription-row")).toHaveCount(0);
    const section = page.locator(".push-subscriptions");
    await expect(section).toContainText("등록된 Web Push 구독이 없습니다.");
    await expect(section).toContainText("구독을 삭제했습니다.");

    const listed = await apiRequest<{ items: { id: string }[] }>(
      page,
      "/api/v1/push/subscriptions",
    );
    expect(listed.status).toBe(200);
    expect(listed.body.items).toHaveLength(0);

    await page
      .locator(".mobile-top-bar")
      .getByRole("link", { name: "설정", exact: true })
      .click();
    await expect(page).toHaveURL(/\/settings$/);
    await page.getByRole("link", { name: "보안 · 인증", exact: true }).click();
    await expect(page).toHaveURL(/\/settings\/security$/);
    await expect(page.getByText("현재 세션")).toBeVisible();
    await expect(
      page.getByRole("button", { name: "세션 삭제" }).first(),
    ).toBeVisible();

    await page.getByRole("button", { name: "모든 기기에서 로그아웃" }).click();
    await expect(
      page.getByRole("button", { name: "Passkey로 로그인", exact: true }),
    ).toBeVisible();
    const denied = await apiRequest(page, "/api/v1/conversations");
    expect(denied.status).toBe(401);

    await page.screenshot({
      path: "test-results/issue32-mobile-settings.png",
      fullPage: true,
    });
  } finally {
    if (child && meta) stopRealServerHarness(child, meta.workdir);
  }
});
