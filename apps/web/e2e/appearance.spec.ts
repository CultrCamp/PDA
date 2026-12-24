import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

async function openAppearanceSettings(page: Page) {
  await page.goto("/app");
  await expect(page.getByRole("status")).toHaveText("연결됨", { timeout: 15000 });
  await page.getByRole("button", { name: "설정", exact: true }).click();
  await page.getByRole("button", { name: "화면 설정", exact: true }).click();
  await expect(page.getByRole("heading", { name: "화면 설정" })).toBeVisible();
  await expect(page).toHaveURL(/\/settings\/appearance$/);
}

test("built-in layout presets apply immediately, persist per device, and fall back safely", async ({
  page,
  browser,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  await openAppearanceSettings(page);

  // Default layout is active without any stored record.
  await expect(page.locator("html")).toHaveAttribute("data-layout", "default");

  // Switch to topbar: applied immediately and navigation moves to the top row.
  await page.getByRole("radio", { name: /topbar/ }).check();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "topbar");
  await page.getByRole("button", { name: "대화로 돌아가기" }).click();
  await expect(page.getByRole("status")).toHaveText("연결됨", { timeout: 15000 });
  const topbarNav = await page.locator(".app-nav").boundingBox();
  const topbarMain = await page.locator("main.companion").boundingBox();
  expect(topbarNav).not.toBeNull();
  expect(topbarMain).not.toBeNull();
  expect(topbarNav!.y + topbarNav!.height).toBeLessThanOrEqual(topbarMain!.y + 1);
  expect(topbarNav!.width).toBeGreaterThan(topbarMain!.width * 0.9);

  // Reload keeps the selection.
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "topbar");

  // Switch to split via keyboard and verify avatar and dialogue sit side by side on PC.
  await page.getByRole("button", { name: "설정", exact: true }).click();
  await page.getByRole("button", { name: "화면 설정", exact: true }).click();
  const splitRadio = page.getByRole("radio", { name: /split/ });
  await splitRadio.focus();
  await page.keyboard.press("Space");
  await expect(page.locator("html")).toHaveAttribute("data-layout", "split");
  await page.getByRole("button", { name: "대화로 돌아가기" }).click();
  await expect(page.getByRole("status")).toHaveText("연결됨", { timeout: 15000 });
  const avatar = await page.locator(".avatar-render-area").boundingBox();
  const response = await page.getByRole("region", { name: "에이전트 응답" }).boundingBox();
  expect(avatar).not.toBeNull();
  expect(response).not.toBeNull();
  expect(response!.x).toBeGreaterThanOrEqual(avatar!.x + avatar!.width - 1);

  // Mobile keeps the bottom navigation for every layout and split falls back vertically.
  for (const layout of ["default", "topbar", "split"]) {
    await page.evaluate((value) => {
      localStorage.setItem("pda:appearance", JSON.stringify({ version: 1, layout: value }));
    }, layout);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-layout", layout);
    await expect(page.getByRole("status")).toHaveText("연결됨", { timeout: 15000 });
    const nav = await page.locator(".app-nav").boundingBox();
    const main = await page.locator("main.companion").boundingBox();
    expect(nav).not.toBeNull();
    expect(main).not.toBeNull();
    expect(nav!.y).toBeGreaterThanOrEqual(main!.y + main!.height - 1);
    if (layout === "split") {
      const avatarBox = await page.locator(".avatar-render-area").boundingBox();
      const responseBox = await page.getByRole("region", { name: "에이전트 응답" }).boundingBox();
      expect(avatarBox).not.toBeNull();
      expect(responseBox).not.toBeNull();
      expect(responseBox!.y).toBeLessThan(avatarBox!.y);
    }
  }

  // Corrupted or unknown stored values fall back to default without errors.
  await page.setViewportSize({ width: 1280, height: 860 });
  await page.evaluate(() => localStorage.setItem("pda:appearance", "{broken"));
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "default");
  await page.evaluate(() =>
    localStorage.setItem("pda:appearance", JSON.stringify({ version: 1, layout: "removed" })),
  );
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "default");

  // Reset restores the default layout.
  await page.getByRole("button", { name: "설정", exact: true }).click();
  await page.getByRole("button", { name: "화면 설정", exact: true }).click();
  await page.getByRole("radio", { name: /topbar/ }).check();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "topbar");
  await page.getByRole("button", { name: "기본값으로 되돌리기" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "default");
  await expect(page.getByRole("radio", { name: /default/ })).toBeChecked();

  // A different browser context (device) keeps its own default selection.
  const other = await browser.newContext({
    baseURL,
    ignoreHTTPSErrors: true,
  });
  try {
    const otherPage = await other.newPage();
    await otherPage.goto("/app");
    await expect(otherPage.locator("html")).toHaveAttribute("data-layout", "default");
  } finally {
    await other.close();
  }
});
