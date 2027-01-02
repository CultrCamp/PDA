import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import {
  freshContextFromSession,
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

async function waitForConnection(page: Page) {
  await expect(
    page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
  ).toHaveText(/정상/, { timeout: 20_000 });
}

async function openAppearanceSettings(page: Page, meta: RealServerMeta) {
  await page.goto(`${meta.origin}/settings/appearance`);
  await expect(page.getByRole("heading", { name: "화면 설정" })).toBeVisible();
  await expect(page).toHaveURL(/\/settings\/appearance$/);
}

test("Affection layout pack applies immediately, persists per device, and falls back safely", async ({
  page,
  browser,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await page.setViewportSize({ width: 1280, height: 860 });
    await prepareOwnerAndProvider(page, meta);
    await openAppearanceSettings(page, meta);

  // Affection is the only built-in layout pack and active without any stored record.
  await expect(page.locator("html")).toHaveAttribute("data-layout", "affection");
  await expect(page.getByRole("region", { name: "레이아웃" }).getByRole("radio", { name: /Affection/ })).toBeChecked();
  await expect(page.getByRole("radio", { name: /topbar|split/ })).toHaveCount(0);

  // Sidebar navigation and the main panel form the Affection app shell.
  await page.getByRole("link", { name: "대화", exact: true }).click();
  await waitForConnection(page);
  const nav = await page.locator(".app-sidebar").boundingBox();
  const main = await page.locator("main.companion").boundingBox();
  expect(nav).not.toBeNull();
  expect(main).not.toBeNull();
  expect(nav!.x + nav!.width).toBeLessThanOrEqual(main!.x + 1);
  expect(nav!.height).toBeGreaterThan(main!.height * 0.9);

  // Reload keeps the layout pack.
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "affection");

  // Mobile keeps the bottom navigation and hides the sidebar.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "affection");
  await waitForConnection(page);
  const mobileNav = await page.locator(".mobile-tab-bar").boundingBox();
  const mobileMain = await page.locator("main.companion").boundingBox();
  expect(mobileNav).not.toBeNull();
  expect(mobileMain).not.toBeNull();
  expect(mobileNav!.y).toBeGreaterThanOrEqual(mobileMain!.y + mobileMain!.height - 1);
  await expect(page.locator(".app-sidebar")).toBeHidden();

  // Corrupted or unknown stored values fall back to Affection without errors.
  await page.setViewportSize({ width: 1280, height: 860 });
  await page.evaluate(() => localStorage.setItem("pda:appearance", "{broken"));
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "affection");
  await page.evaluate(() =>
    localStorage.setItem("pda:appearance", JSON.stringify({ version: 1, layout: "removed" })),
  );
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "affection");
  await page.evaluate(() =>
    localStorage.setItem("pda:appearance", JSON.stringify({ version: 1, layout: "topbar" })),
  );
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "affection");

  // Reset restores the default Affection layout pack.
  await page.getByRole("link", { name: "설정", exact: true }).click();
  await page.getByRole("link", { name: "화면 설정", exact: true }).click();
  await page.getByRole("button", { name: "기본값으로 되돌리기" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-layout", "affection");
  await expect(page.getByRole("region", { name: "레이아웃" }).getByRole("radio", { name: /Affection/ })).toBeChecked();

  // A different browser context (device) keeps its own default selection.
  const other = await freshContextFromSession(browser, page.context(), {
    ignoreHTTPSErrors: true,
  });
  try {
    const otherPage = await other.newPage();
    await otherPage.goto(`${meta.origin}/app`);
    await expect(otherPage.locator("html")).toHaveAttribute("data-layout", "affection");
  } finally {
    await other.close();
  }
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("Catppuccin palettes apply app-wide with color-scheme, persist, and fall back to Latte", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await page.setViewportSize({ width: 1280, height: 860 });
    await prepareOwnerAndProvider(page, meta);
    await openAppearanceSettings(page, meta);

  // Default selection is Catppuccin/Latte with light color-scheme.
  await expect(page.getByRole("radio", { name: /Catppuccin\/Latte/ })).toBeChecked();
  await expect(page.getByRole("status").filter({ hasText: "현재 컬러 스킴" })).toContainText(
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

  // The default Latte theme drives the browser theme-color and all 41 semantic tokens.
  await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute("content", "#dce0e8");
  expect(await rootColorTokenNames(page)).toHaveLength(41);
  expect(await cssToken(page, "--color-text-subtle")).toBe("#85889a");
  expect(await cssToken(page, "--color-text-disabled")).toBe("#adafbc");
  expect(await cssToken(page, "--color-primary-hover")).toBe("#534c79");
  expect(await cssToken(page, "--color-primary-active")).toBe("#5a4a89");
  expect(await cssToken(page, "--color-success-border")).toBe("#a0cd9a");
  expect(await cssToken(page, "--color-on-danger")).toBe("#eff1f5");
  expect(await cssToken(page, "--color-on-warning")).toBe("#4c4f69");
  expect(await cssToken(page, "--color-on-success")).toBe("#eff1f5");
  expect(await cssToken(page, "--color-on-info")).toBe("#eff1f5");
  expect(await cssToken(page, "--color-input-border")).toBe("#9ca0b099");
  for (const legacy of ["--green", "--muted", "--line", "--stage-bg", "--panel"]) {
    expect(
      await page.evaluate(
        (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim(),
        legacy,
      ),
      legacy,
    ).toBe("");
  }
  const latteSwatch = page
    .locator("label.appearance-skin-option")
    .filter({ has: page.getByRole("radio", { name: /Catppuccin\/Latte/ }) })
    .locator(".appearance-skin-swatch span");
  expect(
    await latteSwatch.evaluateAll((spans) =>
      spans.map((span) => getComputedStyle(span).backgroundColor),
    ),
  ).toEqual(["rgb(239, 241, 245)", "rgb(76, 79, 105)", "rgb(136, 57, 239)"]);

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
  await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute("content", "#11111b");
  expect(await rootColorTokenNames(page)).toHaveLength(41);
  expect(await cssToken(page, "--color-input-border")).toBe("#6c708699");
  expect(
    await page.evaluate(() => getComputedStyle(document.documentElement).backgroundColor),
  ).toBe("rgb(17, 17, 27)");
  expect(await page.evaluate(() => getComputedStyle(document.body).color)).toBe(
    "rgb(205, 214, 244)",
  );

  // Persists after reload and applies to conversation and history screens.
  await page.reload();
  await expect(page.getByRole("radio", { name: /Catppuccin\/Mocha/ })).toBeChecked();
  await page.getByRole("link", { name: "대화", exact: true }).click();
  await waitForConnection(page);
  expect(
    await page.locator("main.companion").evaluate((element) => getComputedStyle(element).color),
  ).toBe("rgb(205, 214, 244)");
  await page.getByRole("link", { name: "대화 이력", exact: true }).click();
  await expect(page.locator(".history-page")).toBeVisible();
  expect(
    await page.locator(".history-page").evaluate((element) => getComputedStyle(element).color),
  ).toBe("rgb(205, 214, 244)");

  // Frappé and Macchiato are selectable from the same scheme group.
  await page.getByRole("link", { name: "설정", exact: true }).click();
  await page.getByRole("link", { name: "화면 설정", exact: true }).click();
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
  await expect(page.locator("html")).toHaveAttribute("data-layout", "affection");
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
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

const REQUIRED_TOKEN_LABELS = [
  "bg",
  "base",
  "surface",
  "surface-2",
  "text",
  "text-muted",
  "on-primary",
  "primary",
  "focus",
  "danger",
  "warning",
  "success",
  "info",
  "border",
  "border-strong",
] as const;

type RequiredTokenLabel = (typeof REQUIRED_TOKEN_LABELS)[number];

const DERIVED_TOKEN_LABELS = [
  "text-subtle",
  "text-disabled",
  "primary-hover",
  "primary-active",
  "primary-soft",
  "danger-bg",
  "danger-border",
  "on-danger",
  "warning-bg",
  "warning-border",
  "on-warning",
  "success-bg",
  "success-border",
  "on-success",
  "info-bg",
  "info-border",
  "on-info",
  "input-bg",
  "input-border",
  "overlay-bg",
  "backdrop",
  "scrim",
  "scrim-end",
  "shadow",
  "text-shadow",
] as const;

const LATTE_V2_TOKENS: Record<RequiredTokenLabel, string> = {
  bg: LATTE_COLORS.crust,
  base: LATTE_COLORS.base,
  surface: LATTE_COLORS.mantle,
  "surface-2": LATTE_COLORS.surface0,
  text: LATTE_COLORS.text,
  "text-muted": LATTE_COLORS.subtext1,
  "on-primary": LATTE_COLORS.base,
  primary: LATTE_COLORS.mauve,
  focus: LATTE_COLORS.blue,
  danger: LATTE_COLORS.red,
  warning: LATTE_COLORS.yellow,
  success: LATTE_COLORS.green,
  info: LATTE_COLORS.blue,
  border: LATTE_COLORS.surface1,
  "border-strong": LATTE_COLORS.surface2,
};

const MOCHA_V2_TOKENS: Record<RequiredTokenLabel, string> = {
  bg: MOCHA_COLORS.crust,
  base: MOCHA_COLORS.base,
  surface: MOCHA_COLORS.mantle,
  "surface-2": MOCHA_COLORS.surface0,
  text: MOCHA_COLORS.text,
  "text-muted": MOCHA_COLORS.subtext1,
  "on-primary": MOCHA_COLORS.base,
  primary: MOCHA_COLORS.mauve,
  focus: MOCHA_COLORS.blue,
  danger: MOCHA_COLORS.red,
  warning: MOCHA_COLORS.yellow,
  success: MOCHA_COLORS.green,
  info: MOCHA_COLORS.blue,
  border: MOCHA_COLORS.surface1,
  "border-strong": MOCHA_COLORS.surface2,
};

async function openCustomSkinModal(page: Page) {
  const dialog = page.getByRole("dialog", { name: /커스텀 컬러 스킴 (추가|수정)/ });
  if (!(await dialog.isVisible())) {
    await page.getByRole("button", { name: "새 커스텀 컬러 스킴 추가" }).click();
  }
  await expect(dialog).toBeVisible();
}

async function fillCustomSkinForm(
  page: Page,
  options: {
    scheme: string;
    palette: string;
    brightness: "light" | "dark";
    tokens: Record<RequiredTokenLabel, string>;
  },
) {
  await openCustomSkinModal(page);
  await page.getByLabel("스킴 이름", { exact: true }).fill(options.scheme);
  await page.getByLabel("팔레트 이름", { exact: true }).fill(options.palette);
  await page.getByLabel("밝기 구분", { exact: true }).selectOption(options.brightness);
  for (const key of REQUIRED_TOKEN_LABELS) {
    await page.getByLabel(key, { exact: true }).fill(options.tokens[key]);
  }
}

async function cssToken(page: Page, name: string): Promise<string> {
  return page.evaluate(
    (token) => document.documentElement.style.getPropertyValue(token).trim(),
    name,
  );
}

async function rootColorTokenNames(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const names: string[] = [];
    const style = document.documentElement.style;
    for (let index = 0; index < style.length; index += 1) {
      const name = style.item(index);
      if (name.startsWith("--color-")) names.push(name);
    }
    return names;
  });
}

test("custom skins can be added, grouped, edited, deleted, validated, and synced across tabs", async ({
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
    await openAppearanceSettings(page, meta);

  // The custom skin form lives in a modal opened from the skin section header.
  const addSkinButton = page.getByRole("button", { name: "새 커스텀 컬러 스킴 추가" });
  await addSkinButton.click();
  const createDialog = page.getByRole("dialog", { name: "커스텀 컬러 스킴 추가" });
  await expect(createDialog).toBeVisible();
  // The editor exposes all 15 required semantic tokens by exact label.
  for (const key of REQUIRED_TOKEN_LABELS) {
    await expect(createDialog.getByLabel(key, { exact: true })).toBeVisible();
  }
  await page.keyboard.press("Escape");
  await expect(createDialog).toBeHidden();
  await expect(addSkinButton).toBeFocused();

  // Built-in preset copy, scoped preview, and advanced derived-token overrides.
  await addSkinButton.click();
  const dialog = page.getByRole("dialog", { name: "커스텀 컬러 스킴 추가" });
  await expect(dialog).toBeVisible();
  const presetSelect = dialog.locator("#theme-editor-preset");
  await expect(presetSelect).toBeVisible();
  await presetSelect.selectOption("Catppuccin/Mocha");
  await expect(dialog.getByLabel("밝기 구분", { exact: true })).toHaveValue("dark");
  await expect(dialog.getByLabel("base", { exact: true })).toHaveValue("#1e1e2e");
  await expect(presetSelect).toHaveValue("");

  // The preview is scoped to .theme-preview and does not touch the root tokens.
  const preview = dialog.locator(".theme-preview");
  await expect(preview).toBeVisible();
  expect(
    await preview.evaluate((element) => element.style.getPropertyValue("--color-base").trim()),
  ).toBe("#1e1e2e");
  expect(await cssToken(page, "--color-base")).toBe("#eff1f5");

  // The advanced section lists all 25 derived color tokens with per-token overrides.
  const advanced = dialog.locator("details.appearance-advanced");
  await expect(advanced.locator("summary")).toHaveText("고급 설정");
  await advanced.locator("summary").click();
  for (const key of DERIVED_TOKEN_LABELS) {
    await expect(advanced.getByLabel(key, { exact: true })).toBeVisible();
  }

  // The preset copied the built-in's input-border override.
  const inputBorder = advanced.getByLabel("input-border", { exact: true });
  await expect(inputBorder).toHaveValue("#6c708699");
  await expect(advanced.locator(".appearance-override-marker")).toHaveCount(1);
  expect(
    await preview.evaluate((element) =>
      element.style.getPropertyValue("--color-input-border").trim(),
    ),
  ).toBe("#6c708699");

  // A per-token override shows the marker and drives the preview.
  const shadow = advanced.getByLabel("shadow", { exact: true });
  await expect(shadow).toHaveValue("");
  await shadow.fill("#0000ff");
  await expect(advanced.locator(".appearance-override-marker")).toHaveCount(2);
  const shadowRow = advanced
    .locator(".appearance-derived-row")
    .filter({ has: page.locator("#theme-override-shadow") });
  await expect(shadowRow.getByText("오버라이드 적용됨")).toBeVisible();
  expect(
    await preview.evaluate((element) => element.style.getPropertyValue("--color-shadow").trim()),
  ).toBe("#0000ff");

  // Per-token reset clears one override and disables its reset button.
  await advanced.getByRole("button", { name: "shadow 오버라이드 초기화" }).click();
  await expect(advanced.locator(".appearance-override-marker")).toHaveCount(1);
  await expect(shadow).toHaveValue("");
  await expect(advanced.getByRole("button", { name: "shadow 오버라이드 초기화" })).toBeDisabled();

  // Global reset clears every remaining override at once.
  await inputBorder.fill("#00ff00");
  await shadow.fill("#0000ff");
  await expect(advanced.locator(".appearance-override-marker")).toHaveCount(2);
  await advanced.getByRole("button", { name: "전체 오버라이드 초기화" }).click();
  await expect(advanced.locator(".appearance-override-marker")).toHaveCount(0);
  await expect(inputBorder).toHaveValue("");
  await expect(shadow).toHaveValue("");
  await expect(advanced.getByRole("button", { name: "전체 오버라이드 초기화" })).toBeDisabled();

  // Close the dirty editor without saving.
  await dialog.getByRole("button", { name: "커스텀 컬러 스킴 닫기" }).click();
  await expect(dialog).toBeHidden();

  // Add a custom skin: immediately selected and applied.
  await fillCustomSkinForm(page, {
    scheme: "MyScheme",
    palette: "Dawn",
    brightness: "light",
    tokens: { ...LATTE_V2_TOKENS, base: "#fafafa" },
  });
  await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
  await expect(page.getByRole("radio", { name: /MyScheme\/Dawn/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#fafafa");
  await expect(page.getByRole("button", { name: "MyScheme/Dawn 수정" })).toBeVisible();
  await expect(page.getByRole("button", { name: "MyScheme/Dawn 삭제" })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "커스텀 컬러 스킴을 추가하고 선택했습니다" })).toContainText(
    "MyScheme/Dawn",
  );

  // Add a second palette under the same scheme name.
  await fillCustomSkinForm(page, {
    scheme: "MyScheme",
    palette: "Dusk",
    brightness: "dark",
    tokens: { ...MOCHA_V2_TOKENS, base: "#181a2a" },
  });
  await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
  await expect(page.getByRole("radio", { name: /MyScheme\/Dawn/ })).toBeVisible();
  await expect(page.getByRole("radio", { name: /MyScheme\/Dusk/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#181a2a");
  expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe(
    "dark",
  );
  await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute("content", "#11111b");

  // Duplicate canonical name is rejected at the palette field and nothing changes.
  await fillCustomSkinForm(page, {
    scheme: "MyScheme",
    palette: "Dawn",
    brightness: "light",
    tokens: LATTE_V2_TOKENS,
  });
  await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "이미 존재하는 스킨입니다: MyScheme/Dawn" })).toBeVisible();
  await expect(page.getByLabel("팔레트 이름", { exact: true })).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByLabel("팔레트 이름", { exact: true })).toHaveAttribute(
    "aria-describedby",
    "custom-skin-palette-error",
  );
  await expect(page.getByRole("radio", { name: /MyScheme\/Dusk/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#181a2a");

  // Reserved scheme, slash in name, overlong name, and empty name are rejected.
  await fillCustomSkinForm(page, {
    scheme: "Catppuccin",
    palette: "Fake",
    brightness: "light",
    tokens: LATTE_V2_TOKENS,
  });
  await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "내장 스킴 이름" })).toBeVisible();

  await page.getByLabel("스킴 이름", { exact: true }).fill("Bad/Scheme");
  await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "'/'를 사용할 수 없습니다" })).toBeVisible();

  await page.getByLabel("스킴 이름", { exact: true }).fill("x".repeat(33));
  await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "32자 이하여야 합니다" })).toBeVisible();

  await page.getByLabel("스킴 이름", { exact: true }).fill("");
  await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "스킴 이름을 입력해 주세요" })).toBeVisible();

  // Invalid color is rejected at the field and never saved or applied.
  await fillCustomSkinForm(page, {
    scheme: "Bad",
    palette: "Color",
    brightness: "light",
    tokens: { ...LATTE_V2_TOKENS, base: "#12345" },
  });
  await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: "6자리 또는 8자리 16진수 색 값이어야 합니다" }),
  ).toBeVisible();
  await expect(page.getByLabel("base", { exact: true })).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByLabel("base", { exact: true })).toHaveAttribute(
    "aria-describedby",
    "theme-token-base-error",
  );
  await expect(page.getByRole("radio", { name: /Bad\/Color/ })).toHaveCount(0);
  expect(await cssToken(page, "--color-base")).toBe("#181a2a");

  // Low-contrast custom palette warns but still saves and selects.
  await fillCustomSkinForm(page, {
    scheme: "Low",
    palette: "Contrast",
    brightness: "light",
    tokens: { ...LATTE_V2_TOKENS, text: "#777777", base: "#777777" },
  });
  await expect(page.getByRole("note").filter({ hasText: "대비가 낮습니다" }).first()).toBeVisible();
  await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
  await expect(page.getByRole("radio", { name: /Low\/Contrast/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#777777");
  await expect(page.getByRole("note").filter({ hasText: "대비가 낮습니다" }).first()).toBeVisible();

  // Deleting the active custom skin falls back to Catppuccin/Latte.
  await page.getByRole("button", { name: "Low/Contrast 삭제" }).click();
  await expect(page.getByRole("radio", { name: /Low\/Contrast/ })).toHaveCount(0);
  await expect(page.getByRole("radio", { name: /Catppuccin\/Latte/ })).toBeChecked();
  expect(await cssToken(page, "--color-base")).toBe("#eff1f5");
  await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute("content", "#dce0e8");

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
    await secondTab.goto(`${meta.origin}/app`);
    await waitForConnection(secondTab);
    expect(await cssToken(secondTab, "--color-base")).toBe("#f0f0ff");

    await page.getByRole("radio", { name: /Catppuccin\/Mocha/ }).check();
    await expect.poll(() => cssToken(secondTab, "--color-base")).toBe("#1e1e2e");

    await fillCustomSkinForm(page, {
      scheme: "Sync",
      palette: "Skin",
      brightness: "dark",
      tokens: { ...MOCHA_V2_TOKENS, base: "#abcdef" },
    });
    await page.getByRole("button", { name: "커스텀 컬러 스킴 추가", exact: true }).click();
    await expect.poll(() => cssToken(secondTab, "--color-base")).toBe("#abcdef");
    await page.getByRole("button", { name: "Sync/Skin 삭제" }).click();
    await expect.poll(() => cssToken(secondTab, "--color-base")).toBe("#eff1f5");
  } finally {
    await secondTab.close();
  }

  // Corrupted v1 records keep valid custom skins and ignore invalid entries.
  await page.evaluate(
    ({ colors }) => {
      localStorage.removeItem("pda:appearance:v1-backup");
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

  // v1 record migrated to v2 on reload, preserving the original under the backup key.
  const migration = await page.evaluate(() => {
    const raw = localStorage.getItem("pda:appearance");
    let version: unknown = null;
    if (raw !== null) {
      const parsed: unknown = JSON.parse(raw);
      if (typeof parsed === "object" && parsed !== null && "version" in parsed) {
        version = parsed.version;
      }
    }
    return { version, backup: localStorage.getItem("pda:appearance:v1-backup") };
  });
  expect(migration.version).toBe(2);
  expect(migration.backup).not.toBeNull();
  expect(JSON.parse(migration.backup ?? "null")).toMatchObject({
    version: 1,
    skin: "Kept/Good",
  });
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

// ---------------------------------------------------------------------------
// #138 migration, regression, and visual coverage
// ---------------------------------------------------------------------------

const SAMPLE_DUSK_COLORS: Record<(typeof PALETTE_KEYS)[number], string> = {
  ...MOCHA_COLORS,
  overlay0: "#4b5563",
  surface1: "#374151",
  surface2: "#1f2937",
};

const V1_TOKEN_NAMES = [
  "--color-bg",
  "--color-base",
  "--color-surface",
  "--color-surface-2",
  "--color-border",
  "--color-border-strong",
  "--color-text",
  "--color-text-muted",
  "--color-primary",
  "--color-on-primary",
  "--color-primary-soft",
  "--color-focus",
  "--color-danger",
  "--color-danger-bg",
  "--color-danger-border",
  "--color-warning",
  "--color-warning-bg",
  "--color-warning-border",
  "--color-success",
  "--color-success-bg",
  "--color-info",
  "--color-info-bg",
  "--color-info-border",
  "--color-stage-bg",
  "--color-overlay-bg",
  "--color-backdrop",
  "--color-shadow",
  "--color-text-shadow",
  "--color-input-bg",
  "--color-input-border",
  "--color-scrim",
  "--color-scrim-end",
] as const;

// Frozen literal values aligned with V1_TOKEN_NAMES (docs/COLOR_SCHEME.md §9).
const V1_TOKEN_EXPECTATIONS: Record<string, readonly string[]> = {
  "Catppuccin/Latte": [
    "#dce0e8",
    "#eff1f5",
    "#e6e9ef",
    "#ccd0da",
    "#bcc0cc",
    "#acb0be",
    "#4c4f69",
    "#5c5f77",
    "#8839ef",
    "#eff1f5",
    "#dcd0f4",
    "#1e66f5",
    "#d20f39",
    "#eacdd7",
    "#e28ba0",
    "#df8e1d",
    "#ebdbc5",
    "#e7c089",
    "#40a02b",
    "#d0e2d1",
    "#1e66f5",
    "#cedbf5",
    "#91b2f5",
    "radial-gradient(circle at 50% 24%, #eaecf1 0%, #e6e9ef 100%)",
    "rgba(239, 241, 245, 0.92)",
    "rgba(220, 224, 232, 0.5)",
    "rgba(220, 224, 232, 0.35)",
    "rgba(239, 241, 245, 0.85)",
    "rgba(239, 241, 245, 0.55)",
    "rgba(156, 160, 176, 0.6)",
    "rgba(220, 224, 232, 0.72)",
    "rgba(220, 224, 232, 0)",
  ],
  "Catppuccin/Frappé": [
    "#232634",
    "#303446",
    "#292c3c",
    "#414559",
    "#51576d",
    "#626880",
    "#c6d0f5",
    "#b5bfe2",
    "#ca9ee6",
    "#303446",
    "#4c4763",
    "#8caaee",
    "#e78284",
    "#4d4050",
    "#825762",
    "#e5c890",
    "#585556",
    "#8b7e6b",
    "#a6d189",
    "#455052",
    "#8caaee",
    "#3f4761",
    "#596992",
    "radial-gradient(circle at 50% 24%, #333749 0%, #292c3c 100%)",
    "rgba(48, 52, 70, 0.92)",
    "rgba(35, 38, 52, 0.5)",
    "rgba(35, 38, 52, 0.35)",
    "rgba(48, 52, 70, 0.85)",
    "rgba(48, 52, 70, 0.55)",
    "rgba(115, 121, 148, 0.6)",
    "rgba(35, 38, 52, 0.72)",
    "rgba(35, 38, 52, 0)",
  ],
  "Catppuccin/Macchiato": [
    "#181926",
    "#24273a",
    "#1e2030",
    "#363a4f",
    "#494d64",
    "#5b6078",
    "#cad3f5",
    "#b8c0e0",
    "#c6a0f6",
    "#24273a",
    "#413d5c",
    "#8aadf4",
    "#ed8796",
    "#443649",
    "#7e5263",
    "#eed49f",
    "#504d50",
    "#897e6d",
    "#a6da95",
    "#3b474a",
    "#8aadf4",
    "#343c58",
    "#52638e",
    "radial-gradient(circle at 50% 24%, #272a3d 0%, #1e2030 100%)",
    "rgba(36, 39, 58, 0.92)",
    "rgba(24, 25, 38, 0.5)",
    "rgba(24, 25, 38, 0.35)",
    "rgba(36, 39, 58, 0.85)",
    "rgba(36, 39, 58, 0.55)",
    "rgba(110, 115, 141, 0.6)",
    "rgba(24, 25, 38, 0.72)",
    "rgba(24, 25, 38, 0)",
  ],
  "Catppuccin/Mocha": [
    "#11111b",
    "#1e1e2e",
    "#181825",
    "#313244",
    "#45475a",
    "#585b70",
    "#cdd6f4",
    "#bac2de",
    "#cba6f7",
    "#1e1e2e",
    "#3d3652",
    "#89b4fa",
    "#f38ba8",
    "#402f42",
    "#7e4f65",
    "#f9e2af",
    "#4e494a",
    "#8c806f",
    "#a6e3a1",
    "#364143",
    "#89b4fa",
    "#2f364f",
    "#4e628a",
    "radial-gradient(circle at 50% 24%, #212131 0%, #181825 100%)",
    "rgba(30, 30, 46, 0.92)",
    "rgba(17, 17, 27, 0.5)",
    "rgba(17, 17, 27, 0.35)",
    "rgba(30, 30, 46, 0.85)",
    "rgba(30, 30, 46, 0.55)",
    "rgba(108, 112, 134, 0.6)",
    "rgba(17, 17, 27, 0.72)",
    "rgba(17, 17, 27, 0)",
  ],
  "Sample/Dusk": [
    "#11111b",
    "#1e1e2e",
    "#181825",
    "#313244",
    "#374151",
    "#1f2937",
    "#cdd6f4",
    "#bac2de",
    "#cba6f7",
    "#1e1e2e",
    "#3d3652",
    "#89b4fa",
    "#f38ba8",
    "#402f42",
    "#7e4f65",
    "#f9e2af",
    "#4e494a",
    "#8c806f",
    "#a6e3a1",
    "#364143",
    "#89b4fa",
    "#2f364f",
    "#4e628a",
    "radial-gradient(circle at 50% 24%, #212131 0%, #181825 100%)",
    "rgba(30, 30, 46, 0.92)",
    "rgba(17, 17, 27, 0.5)",
    "rgba(17, 17, 27, 0.35)",
    "rgba(30, 30, 46, 0.85)",
    "rgba(30, 30, 46, 0.55)",
    "rgba(75, 85, 99, 0.6)",
    "rgba(17, 17, 27, 0.72)",
    "rgba(17, 17, 27, 0)",
  ],
};

const V1_SKIN_META: Record<string, { brightness: "light" | "dark"; screenshot: string }> = {
  "Catppuccin/Latte": { brightness: "light", screenshot: "latte" },
  "Catppuccin/Frappé": { brightness: "dark", screenshot: "frappe" },
  "Catppuccin/Macchiato": { brightness: "dark", screenshot: "macchiato" },
  "Catppuccin/Mocha": { brightness: "dark", screenshot: "mocha" },
  "Sample/Dusk": { brightness: "dark", screenshot: "sample-dusk" },
};

const ADDITIVE_TOKEN_NAMES = [
  "--color-text-subtle",
  "--color-text-disabled",
  "--color-primary-hover",
  "--color-primary-active",
  "--color-success-border",
  "--color-on-danger",
  "--color-on-warning",
  "--color-on-success",
  "--color-on-info",
] as const;

// The 9 additive v2 tokens that complete the 41-token root inventory.
const CATPPUCCIN_ADDITIVE_TOKEN_VALUES: Record<string, readonly string[]> = {
  "Catppuccin/Latte": [
    "#85889a",
    "#adafbc",
    "#534c79",
    "#5a4a89",
    "#a0cd9a",
    "#eff1f5",
    "#4c4f69",
    "#eff1f5",
    "#eff1f5",
  ],
  "Catppuccin/Frappé": [
    "#9098b6",
    "#6c738c",
    "#c6caf3",
    "#c7c4f1",
    "#657b64",
    "#232634",
    "#232634",
    "#232634",
    "#232634",
  ],
  "Catppuccin/Macchiato": [
    "#8f95b2",
    "#676c85",
    "#cacdf5",
    "#c9c7f5",
    "#5f7863",
    "#181926",
    "#181926",
    "#181926",
    "#181926",
  ],
  "Catppuccin/Mocha": [
    "#8e94ad",
    "#64687d",
    "#cdd0f4",
    "#cdcaf5",
    "#5b7762",
    "#11111b",
    "#11111b",
    "#11111b",
    "#11111b",
  ],
};

function skinRadio(page: Page, skinId: string) {
  const escaped = skinId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return page.getByRole("radio", { name: new RegExp(escaped) });
}

function colorChannels(value: string): [number, number, number, number] {
  const trimmed = value.trim();
  const hex = /^#([0-9a-f]{6})([0-9a-f]{2})?$/i.exec(trimmed);
  if (hex) {
    const rgb = hex[1];
    return [
      Number.parseInt(rgb.slice(0, 2), 16),
      Number.parseInt(rgb.slice(2, 4), 16),
      Number.parseInt(rgb.slice(4, 6), 16),
      hex[2] === undefined ? 255 : Number.parseInt(hex[2], 16),
    ];
  }
  const rgba = /^rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*([0-9]*\.?[0-9]+)\s*\)$/i.exec(
    trimmed,
  );
  if (rgba) {
    return [
      Number(rgba[1]),
      Number(rgba[2]),
      Number(rgba[3]),
      Math.round(Number(rgba[4]) * 255),
    ];
  }
  throw new Error(`unsupported color value: ${value}`);
}

async function rootColorTokenValues(page: Page): Promise<Record<string, string>> {
  return page.evaluate(() => {
    const values: Record<string, string> = {};
    const style = document.documentElement.style;
    for (let index = 0; index < style.length; index += 1) {
      const name = style.item(index);
      if (name.startsWith("--color-")) values[name] = style.getPropertyValue(name).trim();
    }
    return values;
  });
}

async function expectV1TokenParity(
  page: Page,
  skinId: string,
): Promise<Record<string, string>> {
  const expected = V1_TOKEN_EXPECTATIONS[skinId];
  if (!expected) throw new Error(`missing v1 token expectation: ${skinId}`);
  const values = await rootColorTokenValues(page);
  expect(Object.keys(values), skinId).toHaveLength(41);
  for (let index = 0; index < V1_TOKEN_NAMES.length; index += 1) {
    const name = V1_TOKEN_NAMES[index];
    const expectedValue = expected[index];
    if (name === "--color-input-border") {
      // v1 renders rgba(overlay0, 0.6); v2 stores the equal #rrggbb99 override.
      expect(colorChannels(values[name] ?? ""), `${skinId} ${name}`).toEqual(
        colorChannels(expectedValue),
      );
    } else {
      expect(values[name], `${skinId} ${name}`).toBe(expectedValue);
    }
  }
  return values;
}

test("#138 E1 seeded v1 record migrates to v2 with backup preservation and 32-token parity", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await page.setViewportSize({ width: 1280, height: 860 });
    await prepareOwnerAndProvider(page, meta);
    await openAppearanceSettings(page, meta);

    const v1Raw = JSON.stringify({
      version: 1,
      layout: "affection",
      skin: "Sample/Dusk",
      customSkins: [
        {
          id: "Sample/Dusk",
          scheme: "Sample",
          palette: "Dusk",
          brightness: "dark",
          colors: SAMPLE_DUSK_COLORS,
        },
      ],
    });
    await page.evaluate((raw) => {
      localStorage.removeItem("pda:appearance:v1-backup");
      localStorage.setItem("pda:appearance", raw);
    }, v1Raw);
    await page.reload();
    await expect(page.getByRole("heading", { name: "화면 설정" })).toBeVisible();
    await expect(skinRadio(page, "Sample/Dusk")).toBeChecked();

    const migrated = await page.evaluate(() => {
      const raw = localStorage.getItem("pda:appearance");
      const parsed: unknown = raw === null ? null : JSON.parse(raw);
      return {
        record: parsed,
        backup: localStorage.getItem("pda:appearance:v1-backup"),
      };
    });
    expect(migrated.backup).toBe(v1Raw);
    const record = migrated.record as {
      version: number;
      layout: string;
      skin: string;
      customSkins: Array<Record<string, unknown>>;
    };
    expect(record.version).toBe(2);
    expect(record.layout).toBe("affection");
    expect(record.skin).toBe("Sample/Dusk");
    expect(record.customSkins).toHaveLength(1);
    expect(record.customSkins[0]).toMatchObject({
      schemaVersion: 2,
      id: "Sample/Dusk",
      scheme: "Sample",
      palette: "Dusk",
      brightness: "dark",
      overrides: { "input-border": "#4b556399" },
    });
    expect(Object.hasOwn(record.customSkins[0], "colors")).toBe(false);

    // Catppuccin 4 built-ins and the converted Sample/Dusk keep exact parity.
    for (const skinId of [
      "Catppuccin/Latte",
      "Catppuccin/Frappé",
      "Catppuccin/Macchiato",
      "Catppuccin/Mocha",
      "Sample/Dusk",
    ]) {
      await skinRadio(page, skinId).check();
      await expect(skinRadio(page, skinId)).toBeChecked();
      await expectV1TokenParity(page, skinId);
      expect(
        await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme),
        skinId,
      ).toBe(V1_SKIN_META[skinId].brightness);
      await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute(
        "content",
        V1_TOKEN_EXPECTATIONS[skinId][0],
      );
    }

    // Reload is idempotent: the v2 record and v1 backup stay byte-identical.
    const beforeReload = await page.evaluate(() => ({
      record: localStorage.getItem("pda:appearance"),
      backup: localStorage.getItem("pda:appearance:v1-backup"),
    }));
    expect(beforeReload.backup).toBe(v1Raw);
    await page.reload();
    await expect(page.getByRole("heading", { name: "화면 설정" })).toBeVisible();
    await expect(skinRadio(page, "Sample/Dusk")).toBeChecked();
    const afterReload = await page.evaluate(() => ({
      record: localStorage.getItem("pda:appearance"),
      backup: localStorage.getItem("pda:appearance:v1-backup"),
    }));
    expect(afterReload).toEqual(beforeReload);
    await expectV1TokenParity(page, "Sample/Dusk");
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("#138 E2 unconvertible v1 record is preserved with no backup and Latte fallback", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await page.setViewportSize({ width: 1280, height: 860 });
    await prepareOwnerAndProvider(page, meta);
    await openAppearanceSettings(page, meta);

    const pageErrors: string[] = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));

    const v1Raw = JSON.stringify({
      version: 1,
      layout: "affection",
      skin: "Catppuccin/Mocha",
      customSkins: [
        {
          id: "Bad<Scheme>/Dusk",
          scheme: "Bad<Scheme>",
          palette: "Dusk",
          brightness: "dark",
          colors: { ...LATTE_COLORS },
        },
      ],
    });
    await page.evaluate((raw) => {
      localStorage.removeItem("pda:appearance:v1-backup");
      localStorage.setItem("pda:appearance", raw);
    }, v1Raw);
    await page.reload();
    await expect(page.getByRole("heading", { name: "화면 설정" })).toBeVisible();
    await expect(skinRadio(page, "Catppuccin/Latte")).toBeChecked();
    expect(await cssToken(page, "--color-base")).toBe("#eff1f5");
    expect(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme)).toBe(
      "light",
    );
    await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute("content", "#dce0e8");

    const storage = await page.evaluate(() => ({
      record: localStorage.getItem("pda:appearance"),
      backup: localStorage.getItem("pda:appearance:v1-backup"),
    }));
    expect(storage.record).toBe(v1Raw);
    expect(storage.backup).toBeNull();
    expect(pageErrors).toEqual([]);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("#138 E3 v1 migration in one tab syncs the migrated skin to another open tab", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await page.setViewportSize({ width: 1280, height: 860 });
    await prepareOwnerAndProvider(page, meta);
    await openAppearanceSettings(page, meta);
    expect(await cssToken(page, "--color-base")).toBe("#eff1f5");

    const secondTab = await page.context().newPage();
    try {
      await secondTab.goto(`${meta.origin}/app`);
      await waitForConnection(secondTab);
      expect(await cssToken(secondTab, "--color-base")).toBe("#eff1f5");

      const v1Raw = JSON.stringify({
        version: 1,
        layout: "affection",
        skin: "Catppuccin/Mocha",
        customSkins: [],
      });
      await page.evaluate((raw) => {
        localStorage.removeItem("pda:appearance:v1-backup");
        localStorage.setItem("pda:appearance", raw);
      }, v1Raw);
      await page.reload();
      await expect(skinRadio(page, "Catppuccin/Mocha")).toBeChecked();
      expect(await cssToken(page, "--color-base")).toBe("#1e1e2e");

      // The v2 record written by tab A's startup migration reaches tab B.
      await expect.poll(() => cssToken(secondTab, "--color-base")).toBe("#1e1e2e");
      expect(
        await secondTab.evaluate(() => localStorage.getItem("pda:appearance:v1-backup")),
      ).toBe(v1Raw);
    } finally {
      await secondTab.close();
    }
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("#453 appearance sections stack on mobile/fold and keep the 2-column layout on desktop", async ({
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
    await openAppearanceSettings(page, meta);

    const layoutSection = page.locator(".appearance-layout-section");
    const skinSection = page.locator(".appearance-skin-section");
    const appearanceGrid = page.locator(".appearance-grid");
    const layoutHeading = layoutSection.getByRole("heading", { name: "레이아웃", exact: true });

    const sectionBoxes = async () => {
      const [layoutBox, skinBox, gridBox] = await Promise.all([
        layoutSection.boundingBox(),
        skinSection.boundingBox(),
        appearanceGrid.boundingBox(),
      ]);
      expect(layoutBox).not.toBeNull();
      expect(skinBox).not.toBeNull();
      expect(gridBox).not.toBeNull();
      return { layoutBox: layoutBox!, skinBox: skinBox!, gridBox: gridBox! };
    };
    const expectNoHorizontalOverflow = async () => {
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(1);
    };

    // Mobile (390×844): stacked in one column, layout card fills the container,
    // the heading stays on one line, and nothing overflows horizontally.
    await expect(layoutSection).toBeVisible();
    await expect(skinSection).toBeVisible();
    {
      const { layoutBox, skinBox, gridBox } = await sectionBoxes();
      expect(layoutBox.y + layoutBox.height).toBeLessThanOrEqual(skinBox.y + 1);
      expect(Math.abs(layoutBox.width - gridBox.width)).toBeLessThanOrEqual(2);
      const headingBox = await layoutHeading.boundingBox();
      expect(headingBox).not.toBeNull();
      expect(headingBox!.width).toBeGreaterThan(headingBox!.height);
      expect(headingBox!.height).toBeLessThanOrEqual(30);
      await expectNoHorizontalOverflow();
      await page.screenshot({ path: "test-results/appearance-mobile.png", fullPage: true });
    }

    // Fold (1024×768): one-column stacked layout is preserved.
    await page.setViewportSize({ width: 1024, height: 768 });
    await openAppearanceSettings(page, meta);
    await expect(layoutSection).toBeVisible();
    await expect(skinSection).toBeVisible();
    {
      const { layoutBox, skinBox } = await sectionBoxes();
      expect(layoutBox.y + layoutBox.height).toBeLessThanOrEqual(skinBox.y + 1);
      await expectNoHorizontalOverflow();
    }

    // Desktop (1280×900): 320px + 1fr two-column layout is preserved.
    await page.setViewportSize({ width: 1280, height: 900 });
    await openAppearanceSettings(page, meta);
    await expect(layoutSection).toBeVisible();
    await expect(skinSection).toBeVisible();
    {
      const { layoutBox, skinBox } = await sectionBoxes();
      expect(layoutBox.x + layoutBox.width).toBeLessThanOrEqual(skinBox.x + 1);
      expect(Math.abs(layoutBox.width - 320)).toBeLessThanOrEqual(2);
      await expectNoHorizontalOverflow();
    }
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("#138 E4 Catppuccin 4 presets render exact root tokens and pinned visual baselines", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await page.setViewportSize({ width: 1280, height: 860 });
    await prepareOwnerAndProvider(page, meta);
    await page.emulateMedia({ reducedMotion: "reduce" });

    // Visual baseline pinning: the Live2D avatar animates and loads
    // asynchronously, so `.avatar-pane` is masked; animations are disabled,
    // the caret hidden and CSS-pixel scaling is fixed by
    // playwright.appearance.config.ts, and the 0.2% diff / 0.008 channel
    // tolerances follow docs/COLOR_SCHEME.md §9. Snapshots are isolated per
    // platform by snapshotPathTemplate.
    for (const skinId of [
      "Catppuccin/Latte",
      "Catppuccin/Frappé",
      "Catppuccin/Macchiato",
      "Catppuccin/Mocha",
    ]) {
      await openAppearanceSettings(page, meta);
      await skinRadio(page, skinId).check();
      await expect(skinRadio(page, skinId)).toBeChecked();

      await page.goto(`${meta.origin}/app`);
      await waitForConnection(page);
      const values = await expectV1TokenParity(page, skinId);
      const additive = CATPPUCCIN_ADDITIVE_TOKEN_VALUES[skinId];
      if (!additive) throw new Error(`missing additive token expectation: ${skinId}`);
      for (let index = 0; index < ADDITIVE_TOKEN_NAMES.length; index += 1) {
        expect(values[ADDITIVE_TOKEN_NAMES[index]], `${skinId} ${ADDITIVE_TOKEN_NAMES[index]}`).toBe(
          additive[index],
        );
      }
      expect(
        await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme),
        skinId,
      ).toBe(V1_SKIN_META[skinId].brightness);
      await expect(page.locator('meta[name="theme-color"]')).toHaveAttribute(
        "content",
        V1_TOKEN_EXPECTATIONS[skinId][0],
      );
      await expect(page).toHaveScreenshot(`catppuccin-${V1_SKIN_META[skinId].screenshot}.png`, {
        mask: [page.locator(".avatar-pane")],
      });
    }
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
