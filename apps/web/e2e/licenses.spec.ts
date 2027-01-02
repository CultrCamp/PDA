import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";
import {
  completeRealSetup,
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

const LICENSES_HEADING = "라이선스 · 출처 고지";

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function visibleText(page: Page, text: string): Locator {
  return page
    .getByText(new RegExp(escapeRegExp(text), "i"))
    .filter({ visible: true })
    .first();
}

async function expectLicensesPageVisible(page: Page): Promise<void> {
  await expect(
    page.getByRole("heading", { name: LICENSES_HEADING, level: 1 }),
  ).toBeVisible();
}

function backLink(page: Page): Locator {
  return page.getByRole("link", { name: /돌아가기/ }).filter({ visible: true }).first();
}

function licenseSearch(page: Page): Locator {
  return page
    .getByRole("searchbox")
    .or(page.getByPlaceholder(/이름 · 라이선스 검색/))
    .or(page.getByRole("textbox", { name: /검색/ }))
    .first();
}

function licenseEntryLink(page: Page): Locator {
  return page
    .getByRole("link", { name: LICENSES_HEADING, exact: true })
    .filter({ visible: true })
    .first();
}

async function categoryFilter(page: Page, name: string): Promise<Locator> {
  const exact = page
    .getByRole("button", { name, exact: true })
    .or(page.getByRole("tab", { name, exact: true }));
  if ((await exact.count()) > 0) return exact.first();
  const pattern = new RegExp(`^${name}`);
  return page
    .getByRole("button", { name: pattern })
    .or(page.getByRole("tab", { name: pattern }))
    .first();
}

function categorySection(page: Page, label: string): Locator {
  return page
    .locator("section")
    .filter({
      has: page.getByRole("heading", { name: label, level: 2, exact: true }),
    })
    .first();
}

function licenseCard(scope: Locator, page: Page, name: string): Locator {
  return scope
    .locator(".licenses-card")
    .filter({
      has: page.getByRole("heading", { name, level: 3, exact: true }),
    })
    .first();
}

/**
 * Finds the disclosure control whose expanded content is the project's
 * verbatim AGPL-3.0 text, leaving it collapsed again before returning.
 */
async function findProjectLicenseToggle(page: Page): Promise<Locator> {
  const toggles = page.locator("button[aria-expanded]");
  const total = await toggles.count();
  for (let index = 0; index < total; index += 1) {
    const toggle = toggles.nth(index);
    const expanded = (await toggle.getAttribute("aria-expanded")) === "true";
    if (expanded) {
      const shown = await page
        .getByText("GNU AFFERO GENERAL PUBLIC LICENSE")
        .filter({ visible: true })
        .count();
      if (shown > 0) {
        await toggle.click();
        await expect(toggle).toHaveAttribute("aria-expanded", "false");
        return toggle;
      }
      continue;
    }
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    const shown = await page
      .getByText("GNU AFFERO GENERAL PUBLIC LICENSE")
      .filter({ visible: true })
      .count();
    if (shown > 0) {
      await toggle.click();
      await expect(toggle).toHaveAttribute("aria-expanded", "false");
      return toggle;
    }
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
  }
  throw new Error(
    "no license disclosure toggle reveals GNU AFFERO GENERAL PUBLIC LICENSE",
  );
}

function durationSeconds(value: string): number[] {
  return value
    .split(",")
    .map((part) => part.trim())
    .filter((part) => part.length > 0)
    .map((part) =>
      part.endsWith("ms")
        ? Number.parseFloat(part) / 1000
        : Number.parseFloat(part),
    );
}

test("unauthenticated /licenses renders static notices without external requests or popups", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    const sameOrigin = new URL(meta.origin).origin;
    const externalRequests: string[] = [];
    let popups = 0;
    page.on("request", (request) => {
      const url = request.url();
      if (url.startsWith("data:") || url.startsWith("blob:")) return;
      let parsed: URL;
      try {
        parsed = new URL(url);
      } catch {
        externalRequests.push(url);
        return;
      }
      if (parsed.origin !== sameOrigin) externalRequests.push(url);
    });
    page.on("popup", () => {
      popups += 1;
    });

    await page.goto(`${meta.origin}/licenses`);
    await expectLicensesPageVisible(page);

    await expect(visibleText(page, "인증 불필요 · 정적 페이지")).toBeVisible();
    await expect(visibleText(page, "매니페스트 v1")).toBeVisible();
    await expect(visibleText(page, "기준일 2027-01-02")).toBeVisible();
    await expect(visibleText(page, "프로젝트")).toBeVisible();
    await expect(visibleText(page, "웹 런타임 라이브러리")).toBeVisible();
    for (const entry of [
      "PDA",
      "AGPL-3.0",
      "KaTeX",
      "React",
      "Commander.js",
      "banana-live2d-player",
      "@mediapipe/tasks-vision",
      "pinyin-pro",
    ]) {
      await expect(visibleText(page, entry), entry).toBeVisible();
    }

    await expect(
      page.getByRole("heading", {
        name: "서버 런타임 라이브러리",
        level: 2,
        exact: true,
      }),
    ).toBeVisible();
    for (const entry of [
      "fastapi",
      "sqlalchemy",
      "alembic",
      "cryptography",
      "fido2",
    ]) {
      await expect(
        page.getByRole("heading", { name: entry, level: 3, exact: true }),
        entry,
      ).toBeVisible();
    }

    const unauthenticatedBack = backLink(page);
    await expect(unauthenticatedBack).toBeVisible();
    await expect(unauthenticatedBack).toHaveAttribute("href", "/login");

    const blankLinks = page.locator('a[target="_blank"]');
    const blankLinkCount = await blankLinks.count();
    expect(blankLinkCount).toBeGreaterThan(0);
    for (let index = 0; index < blankLinkCount; index += 1) {
      const link = blankLinks.nth(index);
      const href = await link.getAttribute("href");
      const rel = (await link.getAttribute("rel")) ?? "";
      expect(href, `target=_blank href #${index}`).toMatch(/^https:\/\//);
      expect(rel, `target=_blank rel #${index}`).toContain("noopener");
      expect(rel, `target=_blank rel #${index}`).toContain("noreferrer");
    }

    // License text disclosure expands and collapses with aria-expanded.
    const toggle = await findProjectLicenseToggle(page);
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(visibleText(page, "로컬 라이선스 원문 · 원문 무수정")).toBeVisible();
    await expect(visibleText(page, "GNU AFFERO GENERAL PUBLIC LICENSE")).toBeVisible();
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(
      page.getByText("GNU AFFERO GENERAL PUBLIC LICENSE").filter({ visible: true }),
    ).toHaveCount(0);

    // The disclosure is reachable with Tab and toggles with Enter.
    await unauthenticatedBack.focus();
    let reachedToggle = false;
    for (let step = 0; step < 250; step += 1) {
      await page.keyboard.press("Tab");
      const focused = await toggle.evaluate(
        (element) => element === document.activeElement,
      );
      if (focused) {
        reachedToggle = true;
        break;
      }
    }
    expect(reachedToggle).toBe(true);
    await page.keyboard.press("Enter");
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(visibleText(page, "GNU AFFERO GENERAL PUBLIC LICENSE")).toBeVisible();
    await page.keyboard.press("Enter");
    await expect(toggle).toHaveAttribute("aria-expanded", "false");

    // Local search narrows entries and offers a reset when nothing matches.
    const search = licenseSearch(page);
    await expect(search).toBeVisible();
    await search.fill("KaTeX");
    await expect(visibleText(page, "KaTeX")).toBeVisible();
    await expect(
      page.getByText(/commander\.js/i).filter({ visible: true }),
    ).toHaveCount(0);

    await search.fill("zzzz-no-such-license");
    const resetSearch = page.getByRole("button", { name: "검색 초기화", exact: true });
    await expect(resetSearch).toBeVisible();
    await resetSearch.click();
    await expect(search).toHaveValue("");
    await expect(visibleText(page, "KaTeX")).toBeVisible();
    await expect(visibleText(page, "Commander.js")).toBeVisible();

    // Category filter narrows to the project section and "전체" restores all.
    const projectFilter = await categoryFilter(page, "프로젝트");
    await projectFilter.click();
    await expect(visibleText(page, "PDA")).toBeVisible();
    await expect(page.getByText(/katex/i).filter({ visible: true })).toHaveCount(0);

    const allFilter = await categoryFilter(page, "전체");
    await allFilter.click();
    await expect(visibleText(page, "KaTeX")).toBeVisible();

    // Server runtime filter narrows to server entries and "전체" restores all.
    const serverFilter = await categoryFilter(page, "서버 런타임 라이브러리");
    await serverFilter.click();
    await expect(
      page.getByRole("heading", { name: "fastapi", level: 3, exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "sqlalchemy", level: 3, exact: true }),
    ).toBeVisible();
    await expect(page.getByText(/katex/i).filter({ visible: true })).toHaveCount(0);
    await allFilter.click();
    await expect(visibleText(page, "KaTeX")).toBeVisible();

    // A server runtime card expands its verbatim license text.
    const fastapiCard = page
      .locator(".licenses-card")
      .filter({
        has: page.getByRole("heading", { name: "fastapi", level: 3, exact: true }),
      })
      .first();
    await expect(fastapiCard).toBeVisible();
    const fastapiToggle = fastapiCard.locator("button.licenses-toggle");
    const fastapiTextPanel = fastapiCard.locator(".licenses-text-panel");
    await expect(fastapiToggle).toHaveAttribute("aria-expanded", "false");
    await expect(fastapiTextPanel).toBeHidden();
    await fastapiToggle.click();
    await expect(fastapiToggle).toHaveAttribute("aria-expanded", "true");
    await expect(fastapiTextPanel).toBeVisible();
    await expect(
      fastapiCard.getByText("로컬 라이선스 원문 · 원문 무수정", { exact: true }),
    ).toBeVisible();
    await expect(
      visibleText(page, "Copyright (c) 2018 Sebastián Ramírez"),
    ).toBeVisible();
    await fastapiToggle.click();
    await expect(fastapiToggle).toHaveAttribute("aria-expanded", "false");
    await expect(fastapiTextPanel).toBeHidden();

    // Built-in color schemes list every external scheme in notice order.
    const schemeFilter = await categoryFilter(page, "내장 컬러 스킴");
    await schemeFilter.click();
    const schemeSection = categorySection(page, "내장 컬러 스킴");
    await expect(schemeSection).toBeVisible();
    await expect(schemeSection.getByRole("heading", { level: 3 })).toHaveText([
      "Day of Seoul",
      "Catppuccin",
      "Rosé Pine",
      "Flexoki",
      "Tokyo Night",
      "Kanagawa",
    ]);
    await expect(
      schemeSection.getByText("Affection", { exact: true }),
    ).toHaveCount(0);

    const dayOfSeoulCard = licenseCard(schemeSection, page, "Day of Seoul");
    await expect(dayOfSeoulCard).toBeVisible();
    await expect(dayOfSeoulCard.getByText("MIT", { exact: true })).toBeVisible();
    await expect(
      dayOfSeoulCard.getByText("Copyright (c) Cultr.Camp", { exact: true }),
    ).toBeVisible();
    await expect(
      dayOfSeoulCard.getByRole("link", {
        name: "https://cultr.camp/day_of_seoul/",
        exact: true,
      }),
    ).toHaveAttribute("href", "https://cultr.camp/day_of_seoul/");

    // Tokyo Night expands its verbatim Apache-2.0 license text.
    const tokyoCard = licenseCard(schemeSection, page, "Tokyo Night");
    const tokyoToggle = tokyoCard.locator("button.licenses-toggle");
    const tokyoPanel = tokyoCard.locator(".licenses-text-panel");
    await expect(tokyoToggle).toHaveAttribute("aria-expanded", "false");
    await expect(tokyoPanel).toBeHidden();
    await tokyoToggle.click();
    await expect(tokyoToggle).toHaveAttribute("aria-expanded", "true");
    await expect(tokyoPanel).toBeVisible();
    await expect(tokyoPanel).toContainText("Apache License");
    await expect(tokyoPanel).toContainText("Version 2.0, January 2004");
    await tokyoToggle.click();
    await expect(tokyoToggle).toHaveAttribute("aria-expanded", "false");
    await expect(tokyoPanel).toBeHidden();

    await allFilter.click();
    await expect(visibleText(page, "KaTeX")).toBeVisible();

    // Bundled character assets list the three packs with author and license.
    const characterFilter = await categoryFilter(page, "번들 캐릭터 자산");
    await characterFilter.click();
    const characterSection = categorySection(page, "번들 캐릭터 자산");
    await expect(characterSection).toBeVisible();
    await expect(characterSection.getByRole("heading", { level: 3 })).toHaveText([
      "하나카 하루 (Hanaka Haru)",
      "iRUKA (이루카)",
      "백순덕",
    ]);
    for (const [name, modelId, sourceUrl] of [
      [
        "하나카 하루 (Hanaka Haru)",
        "hanaka-haru",
        "https://github.com/fregmented/hanaka_haru",
      ],
      ["iRUKA (이루카)", "iruka", "https://github.com/fregmented/iRUKA"],
      [
        "백순덕",
        "baek-sundeok",
        "https://github.com/fregmented/baek-sundeok",
      ],
    ] as const) {
      const card = licenseCard(characterSection, page, name);
      await expect(card, name).toBeVisible();
      await expect(
        card.getByText("CC-BY-NC-ND-4.0", { exact: true }),
        `${name} license`,
      ).toBeVisible();
      await expect(
        card.getByText("Copyright fregmented", { exact: true }),
        `${name} copyright`,
      ).toBeVisible();
      await expect(
        card.getByText(`모델 ID: ${modelId}`),
        `${name} model id`,
      ).toBeVisible();
      const sourceLink = card.getByRole("link", {
        name: sourceUrl,
        exact: true,
      });
      await expect(sourceLink, `${name} source`).toHaveAttribute(
        "href",
        sourceUrl,
      );
      await expect(sourceLink, `${name} source`).toHaveAttribute(
        "target",
        "_blank",
      );
    }

    // iRUKA expands its verbatim pack license text.
    const irukaCard = licenseCard(characterSection, page, "iRUKA (이루카)");
    const irukaToggle = irukaCard.locator("button.licenses-toggle");
    const irukaPanel = irukaCard.locator(".licenses-text-panel");
    await expect(irukaToggle).toHaveAttribute("aria-expanded", "false");
    await expect(irukaPanel).toBeHidden();
    await irukaToggle.click();
    await expect(irukaToggle).toHaveAttribute("aria-expanded", "true");
    await expect(irukaPanel).toBeVisible();
    await expect(irukaPanel).toContainText("License — iRUKA Character Pack");
    await expect(irukaPanel).toContainText("CC-BY-NC-ND-4.0");
    await irukaToggle.click();
    await expect(irukaToggle).toHaveAttribute("aria-expanded", "false");
    await expect(irukaPanel).toBeHidden();

    await allFilter.click();
    await expect(visibleText(page, "KaTeX")).toBeVisible();

    // Upstream and vendor components are listed with their pinned versions.
    const upstreamFilter = await categoryFilter(
      page,
      "업스트림 · 벤더 구성요소",
    );
    await upstreamFilter.click();
    const upstreamSection = categorySection(page, "업스트림 · 벤더 구성요소");
    await expect(upstreamSection).toBeVisible();
    await expect(upstreamSection.getByRole("heading", { level: 3 })).toHaveText([
      "vendor/langcore-live2d-studio",
      "banana-live2d-player",
    ]);

    const langcoreCard = licenseCard(
      upstreamSection,
      page,
      "vendor/langcore-live2d-studio",
    );
    await expect(langcoreCard).toBeVisible();
    await expect(
      langcoreCard.getByText("AGPL-3.0-only", { exact: true }),
    ).toBeVisible();
    await expect(langcoreCard).toContainText("e49a900");

    const bananaCard = licenseCard(
      upstreamSection,
      page,
      "banana-live2d-player",
    );
    await expect(bananaCard).toBeVisible();
    await expect(
      bananaCard.getByText("AGPL-3.0-only", { exact: true }),
    ).toBeVisible();
    await expect(bananaCard).toContainText("0.8.0");

    const langcoreToggle = langcoreCard.locator("button.licenses-toggle");
    const langcorePanel = langcoreCard.locator(".licenses-text-panel");
    await expect(langcoreToggle).toHaveAttribute("aria-expanded", "false");
    await expect(langcorePanel).toBeHidden();
    await langcoreToggle.click();
    await expect(langcoreToggle).toHaveAttribute("aria-expanded", "true");
    await expect(langcorePanel).toBeVisible();
    await expect(langcorePanel).toContainText(
      "GNU AFFERO GENERAL PUBLIC LICENSE",
    );
    await langcoreToggle.click();
    await expect(langcoreToggle).toHaveAttribute("aria-expanded", "false");
    await expect(langcorePanel).toBeHidden();

    await allFilter.click();
    await expect(visibleText(page, "KaTeX")).toBeVisible();
    await expect(
      page.getByRole("heading", {
        name: "banana-live2d-player",
        level: 3,
        exact: true,
      }),
    ).toHaveCount(1);
    await expect(
      categorySection(page, "웹 런타임 라이브러리").getByRole("heading", {
        name: "banana-live2d-player",
        level: 3,
        exact: true,
      }),
    ).toHaveCount(0);

    expect(externalRequests).toEqual([]);
    expect(popups).toBe(0);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("/licenses stays rendered when the auth API returns 500 or the connection fails", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    await page.route("**/api/v1/auth/status", (route) =>
      route.fulfill({ status: 500, json: { detail: "unavailable" } }),
    );
    await page.goto(`${meta.origin}/licenses`);
    await expectLicensesPageVisible(page);
    await expect(visibleText(page, "PDA")).toBeVisible();
    await expect(visibleText(page, "AGPL-3.0")).toBeVisible();
    await expect(backLink(page)).toHaveAttribute("href", "/login");
    await expect(
      page.getByRole("heading", { name: "연결할 수 없습니다" }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "다시 연결", exact: true }),
    ).toHaveCount(0);

    await page.unroute("**/api/v1/auth/status");
    await page.route("**/api/v1/auth/status", (route) => route.abort("failed"));
    await page.reload();
    await expectLicensesPageVisible(page);
    await expect(visibleText(page, "PDA")).toBeVisible();
    await expect(visibleText(page, "AGPL-3.0")).toBeVisible();
    await expect(backLink(page)).toHaveAttribute("href", "/login");
    await expect(
      page.getByRole("heading", { name: "연결할 수 없습니다" }),
    ).toHaveCount(0);
    await expect(
      page.getByRole("button", { name: "다시 연결", exact: true }),
    ).toHaveCount(0);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("/licenses meets mobile touch targets, reduced motion, and semantic skin tokens", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${meta.origin}/licenses`);
    await expectLicensesPageVisible(page);

    const targets = page.locator(
      '.licenses-page button, .licenses-page input, .licenses-page a:not([target="_blank"])',
    );
    const targetCount = await targets.count();
    expect(targetCount).toBeGreaterThan(0);
    for (let index = 0; index < targetCount; index += 1) {
      const target = targets.nth(index);
      if (!(await target.isVisible())) continue;
      const box = await target.boundingBox();
      const description = await target.evaluate(
        (element) =>
          `${element.tagName.toLowerCase()} "${(element.textContent ?? "").trim().slice(0, 40)}"`,
      );
      expect(box, description).not.toBeNull();
      if (!box) continue;
      expect(box.height, `${description} height`).toBeGreaterThanOrEqual(44 - 0.5);
      expect(box.width, `${description} width`).toBeGreaterThanOrEqual(44 - 0.5);
    }

    const motion = await page.evaluate(() => {
      const pageRoot = document.querySelector(".licenses-page");
      const style = pageRoot ? getComputedStyle(pageRoot) : null;
      return {
        matches: window.matchMedia("(prefers-reduced-motion: reduce)").matches,
        transitionDuration: style?.transitionDuration ?? "",
        animationDuration: style?.animationDuration ?? "",
      };
    });
    expect(motion.matches).toBe(true);
    const durations = [
      ...durationSeconds(motion.transitionDuration),
      ...durationSeconds(motion.animationDuration),
    ];
    expect(durations.length).toBeGreaterThan(0);
    for (const duration of durations) {
      expect(duration).toBeLessThanOrEqual(0.001);
    }

    await expect
      .poll(() =>
        page.evaluate(() =>
          document.documentElement.style.getPropertyValue("--color-bg").trim(),
        ),
      )
      .not.toBe("");
    const before = await page.evaluate(() => {
      const pageRoot = document.querySelector(".licenses-page");
      return {
        background: pageRoot ? getComputedStyle(pageRoot).backgroundColor : "",
        token: document.documentElement.style.getPropertyValue("--color-bg").trim(),
      };
    });
    expect(before.background).not.toBe("");
    expect(before.token).not.toBe("");

    await page.evaluate(() => {
      localStorage.setItem(
        "pda:appearance",
        JSON.stringify({
          version: 2,
          layout: "affection",
          skin: "Tokyo Night/Night",
          customSkins: [],
        }),
      );
    });
    await page.reload();
    await expectLicensesPageVisible(page);

    await expect
      .poll(() =>
        page.evaluate(() => {
          const pageRoot = document.querySelector(".licenses-page");
          const token = document.documentElement.style
            .getPropertyValue("--color-bg")
            .trim();
          const background = pageRoot
            ? getComputedStyle(pageRoot).backgroundColor
            : "";
          return `${token}|${background}`;
        }),
      )
      .not.toBe(`${before.token}|${before.background}`);
    const after = await page.evaluate(() => {
      const pageRoot = document.querySelector(".licenses-page");
      return {
        background: pageRoot ? getComputedStyle(pageRoot).backgroundColor : "",
        token: document.documentElement.style.getPropertyValue("--color-bg").trim(),
      };
    });
    expect(after.token).not.toBe("");
    expect(after.background).not.toBe(before.background);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("authenticated entry links and back links connect /licenses with settings and login", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    await page.setViewportSize({ width: 1280, height: 900 });
    const providerId = await prepareOwnerAndProvider(page, meta);
    await completeRealSetup(page, providerId);

    // Direct /licenses returns to /settings for an authenticated owner.
    await page.goto(`${meta.origin}/licenses`);
    await expectLicensesPageVisible(page);
    const settingsBack = backLink(page);
    await expect(settingsBack).toHaveAttribute("href", "/settings");
    await settingsBack.click();
    await expect(page).toHaveURL(/\/settings(\/character)?$/);

    // Desktop settings subnav links to /licenses.
    await page.goto(`${meta.origin}/settings/character`);
    await expect(page.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible();
    const subnavLink = page
      .getByRole("navigation", { name: "설정 메뉴" })
      .getByRole("link", { name: LICENSES_HEADING, exact: true });
    await expect(subnavLink).toBeVisible();
    await subnavLink.click();
    await expect(page).toHaveURL(/\/licenses$/);
    await expectLicensesPageVisible(page);
    await expect(backLink(page)).toHaveAttribute("href", "/settings");

    // Mobile settings hub links to /licenses and back to /settings.
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${meta.origin}/settings`);
    const hubLink = licenseEntryLink(page);
    await expect(hubLink).toBeVisible();
    await hubLink.click();
    await expect(page).toHaveURL(/\/licenses$/);
    await expectLicensesPageVisible(page);
    const mobileBack = backLink(page);
    await expect(mobileBack).toHaveAttribute("href", "/settings");
    await mobileBack.click();
    await expect(page).toHaveURL(/\/settings$/);
    await expect(licenseEntryLink(page)).toBeVisible();

    // Logout from security settings exposes the login-card entry link.
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto(`${meta.origin}/settings/security`);
    await expect(
      page.getByRole("heading", { name: "보안 · 인증", exact: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: "로그아웃", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "Passkey로 로그인", exact: true }),
    ).toBeVisible();
    const loginLicenseLink = licenseEntryLink(page);
    await expect(loginLicenseLink).toBeVisible();
    await loginLicenseLink.click();
    await expect(page).toHaveURL(/\/licenses$/);
    await expectLicensesPageVisible(page);
    const loginBack = backLink(page);
    await expect(loginBack).toHaveAttribute("href", "/login");
    await loginBack.click();
    await expect(page).toHaveURL(/\/login$/);
    await expect(
      page.getByRole("button", { name: "Passkey로 로그인", exact: true }),
    ).toBeVisible();
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
