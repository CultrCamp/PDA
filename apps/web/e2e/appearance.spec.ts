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

const PALETTE_KEYS = [
  "rosewater", "flamingo", "pink", "mauve", "red", "maroon", "peach", "yellow",
  "green", "teal", "sky", "sapphire", "blue", "lavender", "text", "subtext1",
  "subtext0", "overlay2", "overlay1", "overlay0", "surface2", "surface1",
  "surface0", "base", "mantle", "crust",
] as const;

const LATTE_COLORS: Record<(typeof PALETTE_KEYS)[number], string> = {
  rosewater: "#dc8a78", flamingo: "#dd7878", pink: "#ea76cb", mauve: "#8839ef",
  red: "#d20f39", maroon: "#e64553", peach: "#fe640b", yellow: "#df8e1d",
  green: "#40a02b", teal: "#179299", sky: "#04a5e5", sapphire: "#209fb5",
  blue: "#1e66f5", lavender: "#7287fd", text: "#4c4f69", subtext1: "#5c5f77",
  subtext0: "#6c6f85", overlay2: "#7c7f93", overlay1: "#8c8fa1", overlay0: "#9ca0b0",
  surface2: "#acb0be", surface1: "#bcc0cc", surface0: "#ccd0da", base: "#eff1f5",
  mantle: "#e6e9ef", crust: "#dce0e8",
};

const MOCHA_COLORS: Record<(typeof PALETTE_KEYS)[number], string> = {
  rosewater: "#f5e0dc", flamingo: "#f2cdcd", pink: "#f5c2e7", mauve: "#cba6f7",
  red: "#f38ba8", maroon: "#eba0ac", peach: "#fab387", yellow: "#f9e2af",
  green: "#a6e3a1", teal: "#94e2d5", sky: "#89dceb", sapphire: "#74c7ec",
  blue: "#89b4fa", lavender: "#b4befe", text: "#cdd6f4", subtext1: "#bac2de",
  subtext0: "#a6adc8", overlay2: "#9399b2", overlay1: "#7f849c", overlay0: "#6c7086",
  surface2: "#585b70", surface1: "#45475a", surface0: "#313244", base: "#1e1e2e",
  mantle: "#181825", crust: "#11111b",
};

async function fillCustomSkinForm(
  page: Page,
  options: {
    scheme: string;
    palette: string;
    brightness: "light" | "dark";
    colors: Record<(typeof PALETTE_KEYS)[number], string>;
  },
) {
  await page.getByLabel("스킴 이름", { exact: true }).fill(options.scheme);
  await page.getByLabel("팔레트 이름", { exact: true }).fill(options.palette);
  await page.getByLabel("밝기 구분", { exact: true }).selectOption(options.brightness);
  for (const key of PALETTE_KEYS) {
    await page.getByLabel(key, { exact: true }).fill(options.colors[key]);
  }
}

async function cssToken(page: Page, name: string): Promise<string> {
  return page.evaluate(
    (token) => document.documentElement.style.getPropertyValue(token).trim(),
    name,
  );
}

test("custom skins can be added, grouped, edited, deleted, validated, and synced across tabs", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await openAppearanceSettings(page);

  // Add a custom skin: immediately selected and applied.
  await fillCustomSkinForm(page, {
    scheme: "MyScheme",
    palette: "Dawn",
    brightness: "light",
    colors: { ...LATTE_COLORS, base: "#fafafa" },
  });
  await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
  await expect(page.getByRole("radio", { name: /MyScheme\/Dawn/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#fafafa");
  await expect(page.getByRole("button", { name: "MyScheme/Dawn 수정" })).toBeVisible();
  await expect(page.getByRole("button", { name: "MyScheme/Dawn 삭제" })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "커스텀 스킨을 추가하고 선택했습니다" })).toContainText(
    "MyScheme/Dawn",
  );

  // Add a second palette under the same scheme name.
  await fillCustomSkinForm(page, {
    scheme: "MyScheme",
    palette: "Dusk",
    brightness: "dark",
    colors: { ...MOCHA_COLORS, base: "#181a2a" },
  });
  await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
  await expect(page.getByRole("radio", { name: /MyScheme\/Dawn/ })).toBeVisible();
  await expect(page.getByRole("radio", { name: /MyScheme\/Dusk/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#181a2a");
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe(
    "dark",
  );

  // Duplicate canonical name is rejected at the palette field and nothing changes.
  await fillCustomSkinForm(page, {
    scheme: "MyScheme",
    palette: "Dawn",
    brightness: "light",
    colors: LATTE_COLORS,
  });
  await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "이미 존재하는 스킨입니다: MyScheme/Dawn" })).toBeVisible();
  await expect(page.getByLabel("팔레트 이름", { exact: true })).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByRole("radio", { name: /MyScheme\/Dusk/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#181a2a");

  // Reserved scheme, slash in name, overlong name, and empty name are rejected.
  await fillCustomSkinForm(page, {
    scheme: "Catppuccin",
    palette: "Fake",
    brightness: "light",
    colors: LATTE_COLORS,
  });
  await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "내장 스킴 이름" })).toBeVisible();

  await page.getByLabel("스킴 이름", { exact: true }).fill("Bad/Scheme");
  await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "'/'를 사용할 수 없습니다" })).toBeVisible();

  await page.getByLabel("스킴 이름", { exact: true }).fill("x".repeat(33));
  await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "32자 이하여야 합니다" })).toBeVisible();

  await page.getByLabel("스킴 이름", { exact: true }).fill("");
  await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "스킴 이름을 입력해 주세요" })).toBeVisible();

  // Invalid color is rejected at the field and never saved or applied.
  await fillCustomSkinForm(page, {
    scheme: "Bad",
    palette: "Color",
    brightness: "light",
    colors: { ...LATTE_COLORS, base: "#12345" },
  });
  await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "6자리 16진수 색 값이어야 합니다" })).toBeVisible();
  await expect(page.getByLabel("base", { exact: true })).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByRole("radio", { name: /Bad\/Color/ })).toHaveCount(0);
  expect(await cssToken(page, "--color-base")).toBe("#181a2a");

  // Low-contrast custom palette warns but still saves and selects.
  await fillCustomSkinForm(page, {
    scheme: "Low",
    palette: "Contrast",
    brightness: "light",
    colors: { ...LATTE_COLORS, text: "#777777", base: "#777777" },
  });
  await expect(page.getByRole("note").filter({ hasText: "대비가 낮습니다" }).first()).toBeVisible();
  await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
  await expect(page.getByRole("radio", { name: /Low\/Contrast/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#777777");
  await expect(page.getByRole("note").filter({ hasText: "대비가 낮습니다" }).first()).toBeVisible();

  // Deleting the active custom skin falls back to Catppuccin/Latte.
  await page.getByRole("button", { name: "Low/Contrast 삭제" }).click();
  await expect(page.getByRole("radio", { name: /Low\/Contrast/ })).toHaveCount(0);
  await expect(page.getByRole("radio", { name: /Catppuccin\/Latte/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#eff1f5");

  // Editing the active custom skin applies immediately.
  await page.getByRole("radio", { name: /MyScheme\/Dawn/ }).check();
  await page.getByRole("button", { name: "MyScheme/Dawn 수정" }).click();
  await expect(page.getByLabel("스킴 이름", { exact: true })).toHaveValue("MyScheme");
  await expect(page.getByLabel("팔레트 이름", { exact: true })).toHaveValue("Dawn");
  await page.getByLabel("base", { exact: true }).fill("#f0f0ff");
  await page.getByRole("button", { name: "변경 저장" }).click();
  await expect(page.getByRole("radio", { name: /MyScheme\/Dawn/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#f0f0ff");

  // Another tab in the same browser context syncs via storage events.
  const secondTab = await page.context().newPage();
  try {
    await secondTab.goto("/app");
    await expect(secondTab.getByRole("status")).toHaveText("연결됨", { timeout: 15000 });
    expect(await cssToken(secondTab, "--color-base")).toBe("#f0f0ff");

    await page.getByRole("radio", { name: /Catppuccin\/Mocha/ }).check();
    await expect.poll(() => cssToken(secondTab, "--color-base")).toBe("#1e1e2e");

    await fillCustomSkinForm(page, {
      scheme: "Sync",
      palette: "Skin",
      brightness: "dark",
      colors: { ...MOCHA_COLORS, base: "#abcdef" },
    });
    await page.getByRole("button", { name: "커스텀 스킨 추가" }).click();
    await expect.poll(() => cssToken(secondTab, "--color-base")).toBe("#abcdef");
    await page.getByRole("button", { name: "Sync/Skin 삭제" }).click();
    await expect.poll(() => cssToken(secondTab, "--color-base")).toBe("#eff1f5");
  } finally {
    await secondTab.close();
  }

  // Corrupted stored records keep valid custom skins and ignore invalid entries.
  await page.evaluate(
    ({ colors }) => {
      localStorage.setItem(
        "pda:appearance",
        JSON.stringify({
          version: 1,
          layout: "default",
          skin: "Kept/Good",
          customSkins: [
            { scheme: "Kept", palette: "Good", brightness: "light", colors },
            { scheme: "Broken", palette: "Color", brightness: "light", colors: { ...colors, base: "oops" } },
            { scheme: "Catppuccin", palette: "Fake", brightness: "light", colors },
          ],
        }),
      );
    },
    { colors: { ...LATTE_COLORS, base: "#eeeeee" } },
  );
  await page.reload();
  await expect(page.getByRole("radio", { name: /Kept\/Good/ })).toBeChecked();
  await expect(page.getByRole("radio", { name: /Broken\/Color/ })).toHaveCount(0);
  await expect(page.getByRole("radio", { name: /Catppuccin\/Fake/ })).toHaveCount(0);
  expect(await cssToken(page, "--color-base")).toBe("#eeeeee");
});
