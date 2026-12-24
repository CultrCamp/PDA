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

test("Catppuccin palettes apply app-wide with color-scheme, persist, and fall back to Latte", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 860 });
  await openAppearanceSettings(page);

  // Default selection is Catppuccin/Latte with light color-scheme.
  await expect(page.getByRole("radio", { name: /Catppuccin\/Latte/ })).toBeChecked();
  await expect(page.getByRole("status").filter({ hasText: "현재 컬러 스킨" })).toContainText(
    "Catppuccin/Latte",
  );
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe(
    "light",
  );
  expect(
    await page.evaluate(() =>
      document.documentElement.style.getPropertyValue("--color-base").trim(),
    ),
  ).toBe("#eff1f5");

  // Select Mocha: dark palette applies immediately to the whole document.
  await page.getByRole("radio", { name: /Catppuccin\/Mocha/ }).check();
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe(
    "dark",
  );
  expect(
    await page.evaluate(() =>
      document.documentElement.style.getPropertyValue("--color-base").trim(),
    ),
  ).toBe("#1e1e2e");
  expect(
    await page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor),
  ).toBe("rgb(17, 17, 27)");
  expect(await page.evaluate(() => getComputedStyle(document.body).color)).toBe(
    "rgb(205, 214, 244)",
  );

  // Persists after reload and applies to conversation and history screens.
  await page.reload();
  await expect(page.getByRole("radio", { name: /Catppuccin\/Mocha/ })).toBeChecked();
  await page.getByRole("button", { name: "대화로 돌아가기" }).click();
  await expect(page.getByRole("status")).toHaveText("연결됨", { timeout: 15000 });
  expect(
    await page.locator("main.companion").evaluate((element) => getComputedStyle(element).color),
  ).toBe("rgb(205, 214, 244)");
  await page.getByRole("link", { name: "이력", exact: true }).click();
  await expect(page.locator(".history-page")).toBeVisible();
  expect(
    await page.locator(".history-page").evaluate((element) => getComputedStyle(element).color),
  ).toBe("rgb(205, 214, 244)");

  // Frappé and Macchiato are selectable from the same scheme group.
  await page.getByRole("button", { name: "설정", exact: true }).click();
  await page.getByRole("button", { name: "화면 설정", exact: true }).click();
  await page.getByRole("radio", { name: /Catppuccin\/Frappé/ }).check();
  expect(
    await page.evaluate(() =>
      document.documentElement.style.getPropertyValue("--color-base").trim(),
    ),
  ).toBe("#303446");
  await page.getByRole("radio", { name: /Catppuccin\/Macchiato/ }).check();
  expect(
    await page.evaluate(() =>
      document.documentElement.style.getPropertyValue("--color-base").trim(),
    ),
  ).toBe("#24273a");
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe(
    "dark",
  );

  // Built-in palettes are read-only: no edit or delete controls for them.
  await expect(page.getByRole("button", { name: /Catppuccin.*삭제/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Catppuccin.*수정/ })).toHaveCount(0);

  // Unknown stored skin falls back to Catppuccin/Latte without errors.
  await page.evaluate(() =>
    localStorage.setItem(
      "pda:appearance",
      JSON.stringify({ version: 1, layout: "default", skin: "Catppuccin/Unknown" }),
    ),
  );
  await page.reload();
  await expect(page.getByRole("radio", { name: /Catppuccin\/Latte/ })).toBeChecked();
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe(
    "light",
  );

  // Keyboard selection within the skin radio group.
  await page.getByRole("radio", { name: /Catppuccin\/Latte/ }).focus();
  await page.keyboard.press("ArrowDown");
  await expect(page.getByRole("radio", { name: /Catppuccin\/Frappé/ })).toBeChecked();
  expect(
    await page.evaluate(() =>
      document.documentElement.style.getPropertyValue("--color-base").trim(),
    ),
  ).toBe("#303446");

  // Reset restores both layout and the default Latte skin.
  await page.getByRole("button", { name: "기본값으로 되돌리기" }).click();
  await expect(page.getByRole("radio", { name: /Catppuccin\/Latte/ })).toBeChecked();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "default");
});
