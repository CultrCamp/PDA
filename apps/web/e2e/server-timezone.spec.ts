import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { BrowserContext, Page } from "@playwright/test";
import {
  apiRequest,
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

const TIMEZONE_SECTION = 'section[aria-label="서버 시간대"]';

async function openServerSettings(
  page: Page,
  meta: RealServerMeta,
): Promise<void> {
  await page.goto(`${meta.origin}/settings/server`);
  await expect(
    page.getByRole("heading", { name: "DB/Redis 연결 설정", exact: true }),
  ).toBeVisible({ timeout: 30_000 });
  await expect(page.locator(TIMEZONE_SECTION)).toContainText(
    "현재 시간대: Asia/Seoul (UTC+9)",
    { timeout: 30_000 },
  );
}

test("server timezone can be searched, saved, kept across SPA navigation, and persisted after reload", async ({
  browser,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  let context: BrowserContext | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    context = await browser.newContext({
      ignoreHTTPSErrors: true,
      viewport: { width: 1280, height: 900 },
    });
    const page = await context.newPage();
    await prepareOwnerAndProvider(page, meta);
    await openServerSettings(page, meta);

    const section = page.locator(TIMEZONE_SECTION);
    const input = section.locator("#server-timezone");
    const saveButton = section.locator('button[type="submit"]');

    const before = await apiRequest<{ timezone: string; version: number }>(
      page,
      "/api/v1/settings/timezone",
    );
    expect(before.status).toBe(200);
    expect(before.body.timezone).toBe("Asia/Seoul");

    await input.fill("Asia/Kolkata");
    await section
      .getByRole("option", { name: "Asia/Kolkata", exact: true })
      .click();
    await expect(input).toHaveValue("Asia/Kolkata");
    await saveButton.click();

    await expect(section).toContainText(
      "현재 시간대: Asia/Kolkata (UTC+5:30)",
      { timeout: 20_000 },
    );
    await expect(
      section.getByRole("status").filter({ hasText: "저장됨" }),
    ).toBeVisible();

    const saved = await apiRequest<{ timezone: string; version: number }>(
      page,
      "/api/v1/settings/timezone",
    );
    expect(saved.status).toBe(200);
    expect(saved.body.timezone).toBe("Asia/Kolkata");
    expect(saved.body.version).toBeGreaterThan(before.body.version);

    await page.locator('.app-sidebar a[href="/app"]').click();
    await expect(page).toHaveURL(`${meta.origin}/app`);
    await page
      .locator('.app-sidebar a[href="/settings/character"]')
      .click();
    await expect(page).toHaveURL(`${meta.origin}/settings/character`);
    await page
      .locator('.settings-subnav a[href="/settings/server"]')
      .click();
    await expect(page).toHaveURL(`${meta.origin}/settings/server`);
    await expect(section).toContainText(
      "현재 시간대: Asia/Kolkata (UTC+5:30)",
    );

    await page.reload();
    await expect(section).toContainText(
      "현재 시간대: Asia/Kolkata (UTC+5:30)",
      { timeout: 30_000 },
    );
  } finally {
    await context?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("invalid timezone, concurrent updates, and reload recovery keep server state consistent", async ({
  browser,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  let context: BrowserContext | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    context = await browser.newContext({
      ignoreHTTPSErrors: true,
      viewport: { width: 1280, height: 900 },
    });
    const page = await context.newPage();
    await prepareOwnerAndProvider(page, meta);
    await openServerSettings(page, meta);

    const section = page.locator(TIMEZONE_SECTION);
    const input = section.locator("#server-timezone");
    const saveButton = section.locator('button[type="submit"]');

    const initial = await apiRequest<{ timezone: string; version: number }>(
      page,
      "/api/v1/settings/timezone",
    );
    expect(initial.status).toBe(200);
    expect(initial.body.timezone).toBe("Asia/Seoul");

    await input.fill("Mars/Phobos");
    await input.press("Escape");
    await saveButton.click();
    await expect(
      section
        .getByRole("alert")
        .filter({ hasText: "유효한 IANA 시간대를 입력해 주세요." }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(input).toHaveValue("Mars/Phobos");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(section).toContainText("현재 시간대: Asia/Seoul (UTC+9)");

    await input.fill("");
    await input.press("Escape");
    await saveButton.click();
    await expect(
      section
        .getByRole("alert")
        .filter({ hasText: "유효한 IANA 시간대를 입력해 주세요." }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(input).toHaveValue("");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(section).toContainText("현재 시간대: Asia/Seoul (UTC+9)");

    const concurrent = await apiRequest<{ timezone: string; version: number }>(
      page,
      "/api/v1/settings/timezone",
      {
        method: "PUT",
        body: {
          timezone: "Asia/Dubai",
          expected_version: initial.body.version,
        },
      },
    );
    expect(concurrent.status).toBe(200);
    expect(concurrent.body.timezone).toBe("Asia/Dubai");

    await input.fill("Asia/Tokyo");
    await input.press("Escape");
    await saveButton.click();
    await expect(
      section
        .getByRole("alert")
        .filter({
          hasText: "서버 시간대가 변경되었습니다. 최신 값을 확인해 주세요.",
        }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(section).toContainText("현재 시간대: Asia/Seoul (UTC+9)");
    await expect(input).toHaveValue("Asia/Tokyo");

    await section
      .getByRole("button", { name: "최신 값 불러오기", exact: true })
      .click();
    await expect(section).toContainText("현재 시간대: Asia/Dubai (UTC+4)", {
      timeout: 20_000,
    });
    await expect(input).toHaveValue("Asia/Dubai");
    await expect(
      section
        .getByRole("alert")
        .filter({
          hasText: "서버 시간대가 변경되었습니다. 최신 값을 확인해 주세요.",
        }),
    ).toHaveCount(0);
  } finally {
    await context?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
