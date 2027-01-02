import type { ChildProcess } from "node:child_process";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import type { Locator, Page } from "@playwright/test";
import {
  completeRealSetup,
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

const EVIDENCE_DIR = path.resolve("../../test-results/settings-ui");

async function expectRowAligned(row: Locator, control: Locator) {
  await expect(row).toBeVisible();
  expect(await row.evaluate((element) => getComputedStyle(element).display)).toBe("grid");
  const rowBox = await row.boundingBox();
  const controlBox = await control.boundingBox();
  expect(rowBox).not.toBeNull();
  expect(controlBox).not.toBeNull();
  if (!rowBox || !controlBox) return;
  expect(Math.abs(controlBox.x + controlBox.width - (rowBox.x + rowBox.width))).toBeLessThan(2);
  expect(controlBox.width).toBeGreaterThanOrEqual(160);
  expect(controlBox.width).toBeLessThanOrEqual(200);
}

async function expectNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
}

async function screenshot(page: Page, name: string) {
  mkdirSync(EVIDENCE_DIR, { recursive: true });
  await page.screenshot({ path: path.join(EVIDENCE_DIR, name), fullPage: true });
}

test("settings cards align fields and preserve appearance modal, timezone overlay, and Web Push button", async ({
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

    await page.goto(`${meta.origin}/settings/character`);
    await expect(page.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible();
    const grid = page.locator(".character-grid");
    await expect(grid).toHaveCount(1);
    const columnCount = await grid.evaluate(
      (element) => getComputedStyle(element).gridTemplateColumns.split(" ").length,
    );
    expect(columnCount).toBe(3);
    await expectNoHorizontalOverflow(page);
    await screenshot(page, "character-grid.png");

    await page.goto(`${meta.origin}/settings/appearance`);
    await expect(page.getByRole("heading", { name: "화면 설정" })).toBeVisible();
    await page.getByRole("button", { name: "새 커스텀 컬러 스킴 추가" }).click();
    const dialog = page.getByRole("dialog", { name: "커스텀 컬러 스킴 추가" });
    await expect(dialog).toBeVisible();
    await expectRowAligned(
      dialog.locator(".appearance-form-field").filter({ hasText: "스킴 이름" }),
      dialog.locator("#custom-skin-scheme"),
    );
    await screenshot(page, "appearance-modal.png");
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();

    await page.goto(`${meta.origin}/settings/automation`);
    const globalCard = page.locator('section[aria-label="전역"]');
    await expect(globalCard).toBeVisible({ timeout: 20_000 });
    await expectRowAligned(
      globalCard.locator(".settings-field-row").filter({ hasText: "전체 일일 상한" }),
      globalCard.locator('input[type="number"]').first(),
    );
    const checkRow = globalCard.locator(".settings-check-row").first();
    const checkBox = checkRow.locator('input[type="checkbox"]');
    const checkLabel = checkRow.locator("span");
    const checkBoxRect = await checkBox.boundingBox();
    const checkLabelRect = await checkLabel.boundingBox();
    expect(checkBoxRect).not.toBeNull();
    expect(checkLabelRect).not.toBeNull();
    if (checkBoxRect && checkLabelRect) {
      expect(
        Math.abs(
          checkBoxRect.y + checkBoxRect.height / 2 - (checkLabelRect.y + checkLabelRect.height / 2),
        ),
      ).toBeLessThan(2);
    }
    await expectNoHorizontalOverflow(page);
    await screenshot(page, "automation-fields.png");

    await page.goto(`${meta.origin}/settings/server`);
    await expect(page.getByRole("heading", { name: "DB/Redis 연결 설정", exact: true })).toBeVisible();
    const timezoneSection = page.locator('section[aria-label="서버 시간대"]');
    await expect(timezoneSection).toContainText("현재 시간대: Asia/Seoul", { timeout: 20_000 });
    const timezoneRow = timezoneSection.locator(".provider-form-row").filter({ hasText: "시간대" });
    await expectRowAligned(timezoneRow, timezoneSection.locator(".timezone-combobox"));
    const timezoneInput = timezoneSection.locator("#server-timezone");
    await timezoneInput.focus();
    const listbox = timezoneSection.getByRole("listbox", { name: "시간대 목록" });
    await expect(listbox).toBeVisible();
    const inputRect = await timezoneInput.boundingBox();
    const listboxRect = await listbox.boundingBox();
    expect(inputRect).not.toBeNull();
    expect(listboxRect).not.toBeNull();
    if (inputRect && listboxRect) {
      expect(Math.abs(listboxRect.x - inputRect.x)).toBeLessThan(2);
      expect(Math.abs(listboxRect.width - inputRect.width)).toBeLessThan(2);
      expect(listboxRect.y).toBeGreaterThanOrEqual(inputRect.y + inputRect.height - 1);
    }
    await screenshot(page, "server-timezone-overlay.png");
    await page.keyboard.press("Escape");
    await expect(listbox).toHaveCount(0);
    await page.getByRole("button", { name: "서버 연결 변경" }).click();
    await expectRowAligned(
      page.locator(".provider-form-row").filter({ has: page.locator("#connection-postgres-host") }),
      page.locator("#connection-postgres-host"),
    );
    await expectRowAligned(
      page.locator(".provider-form-row").filter({ has: page.locator("#connection-redis-host") }),
      page.locator("#connection-redis-host"),
    );

    await page.goto(`${meta.origin}/settings/notifications`);
    await expect(page.getByRole("heading", { name: "알림 및 Web Push" })).toBeVisible();
    const webPushButton = page.getByRole("button", { name: "이 기기에서 Web Push 켜기" });
    await expect(webPushButton).toBeVisible();
    await expect(webPushButton).toHaveClass(/ui-button/);
    await expect(webPushButton).toHaveClass(/ui-button-primary/);
    await expect(page.getByRole("heading", { name: "알림 정책" })).toBeVisible({ timeout: 20_000 });
    await expectRowAligned(
      page.locator(".notification-settings-field").first(),
      page.locator(".notification-settings-field input").first(),
    );
    const smtpHostRow = page
      .locator(".notification-settings-channel-card .provider-form-row")
      .filter({ hasText: "호스트" })
      .first();
    await expectRowAligned(smtpHostRow, smtpHostRow.locator("input").first());
    await expectNoHorizontalOverflow(page);
    await screenshot(page, "notifications-web-push.png");

    await page.goto(`${meta.origin}/settings/providers`);
    await expect(page.getByRole("heading", { name: "AI Provider" })).toBeVisible();
    await page.getByRole("button", { name: "설정·키 편집" }).first().click();
    const providerForm = page.locator(".provider-edit-form");
    await expect(providerForm).toBeVisible();
    await expectRowAligned(
      providerForm.locator(".provider-form-row").first(),
      providerForm.locator('input[type="url"]').first(),
    );

    await page.goto(`${meta.origin}/settings/integrations`);
    await expect(page.getByRole("heading", { name: "연동 · MCP" })).toBeVisible();
    await page.getByRole("button", { name: "새 MCP 등록" }).click();
    const integrationDialog = page.getByRole("dialog", { name: "새 MCP 등록" });
    await expect(integrationDialog).toBeVisible();
    await expectRowAligned(
      integrationDialog.locator(".provider-form-row").filter({ hasText: "이름" }),
      integrationDialog.locator("#integration-label"),
    );
    await integrationDialog.getByRole("button", { name: "새 MCP 등록 닫기" }).click();
    await expect(integrationDialog).toBeHidden();

    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${meta.origin}/settings/server`);
    await expect(page.getByRole("heading", { name: "DB/Redis 연결 설정", exact: true })).toBeVisible();
    await expectNoHorizontalOverflow(page);
    await page.setViewportSize({ width: 1024, height: 768 });
    await page.goto(`${meta.origin}/settings/automation`);
    await expect(page.locator('section[aria-label="전역"]')).toBeVisible({ timeout: 20_000 });
    await expectNoHorizontalOverflow(page);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("provider model labels stack only below 768px", async ({ page }) => {
  const { child, meta } = await startRealServerHarness();
  try {
    const capabilities = ["llm", "stt", "tts", "embedding", "vision"];
    const providerId = await prepareOwnerAndProvider(page, meta, { capabilities });
    await completeRealSetup(page, providerId);
    await page.goto(`${meta.origin}/settings/providers`);
    const list = page.locator(".provider-list");
    const rows = list.locator(".provider-models .provider-form-row");
    await expect(rows).toHaveCount(capabilities.length);

    for (const [width, height] of [[390, 844], [767, 844], [768, 1024], [1024, 768], [1280, 900]] as const) {
      await test.step(`${width}px`, async () => {
        await page.setViewportSize({ width, height });
        await expectNoHorizontalOverflow(page);
        const columns = await list.evaluate((el) => getComputedStyle(el).gridTemplateColumns);
        expect(columns.split(" ")).toHaveLength(1);
        if (width < 768) {
          expect(await list.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
        }
        for (const cap of capabilities) {
          const control = page.locator(`[id="model-${providerId}-${cap}"]`);
          const row = rows.filter({ has: control });
          await expect(control).toBeVisible();
          const label = await row.locator("label").boundingBox();
          const field = await control.boundingBox();
          if (!label || !field) throw new Error(`Missing ${cap} label or control`);
          if (width < 768) {
            expect(label.y + label.height).toBeLessThanOrEqual(field.y);
            expect(Math.abs(label.width - (await row.evaluate((el) => el.clientWidth)))).toBeLessThan(2);
          } else {
            expect(label.x + label.width).toBeLessThanOrEqual(field.x);
            expect(field.width).toBeGreaterThanOrEqual(160);
            if (width >= 1024) await expectRowAligned(row, control);
          }
        }
        if (width === 390) await screenshot(page, "providers-mobile.png");
      });
    }
  } finally {
    stopRealServerHarness(child, meta.workdir);
  }
});
