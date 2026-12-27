import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import {
  apiRequest,
  prepareOwnerAndProvider,
  seedAgenticJob,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

async function expectNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
}

test("Fold layout keeps history and inbox columns readable and pads job lists", async ({
  page,
}) => {
  test.setTimeout(180_000);
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    await page.setViewportSize({ width: 1024, height: 768 });
    await prepareOwnerAndProvider(page, meta);

    const created = await apiRequest(page, "/api/v1/notifications/test", {
      method: "POST",
      body: {
        severity: "NORMAL",
        summary: "Fold 레이아웃 점검 알림",
        deep_link: "/app/inbox",
      },
    });
    expect(created.status).toBe(201);
    const jobId = seedAgenticJob(meta);

    // History: filter rail (276px) + 32px hinge gutter + readable list column.
    await page.goto(`${meta.origin}/app/history`);
    await expect(page.locator(".history-page")).not.toHaveAttribute(
      "data-async-state",
      "loading",
      { timeout: 20_000 },
    );
    const filterBox = await page.locator(".filter-rail").boundingBox();
    const historyBox = await page.locator(".history-list-column").boundingBox();
    expect(filterBox).not.toBeNull();
    expect(historyBox).not.toBeNull();
    if (filterBox && historyBox) {
      expect(historyBox.width).toBeGreaterThanOrEqual(400);
      expect(historyBox.x - (filterBox.x + filterBox.width)).toBeCloseTo(32, 0);
    }
    await expectNoHorizontalOverflow(page);
    await page.screenshot({
      path: "test-results/responsive-history-fold.png",
      fullPage: true,
    });

    // Inbox: same two-column Fold split, list content fits without horizontal scroll.
    await page.goto(`${meta.origin}/app/inbox`);
    await expect(page.locator(".inbox-view")).not.toHaveAttribute(
      "data-async-state",
      "loading",
      { timeout: 20_000 },
    );
    await expect(page.locator(".inbox-item")).toBeVisible();
    const inboxList = page.locator(".inbox-list-column");
    const inboxBox = await inboxList.boundingBox();
    expect(inboxBox).not.toBeNull();
    if (inboxBox) {
      expect(inboxBox.width).toBeGreaterThanOrEqual(400);
    }
    expect(
      await inboxList.evaluate((element) => element.scrollWidth - element.clientWidth),
    ).toBeLessThanOrEqual(1);
    await expectNoHorizontalOverflow(page);
    await page.screenshot({
      path: "test-results/responsive-inbox-fold.png",
      fullPage: true,
    });

    // Jobs: list and detail cards stay inset from the main edges and the body scrolls.
    await page.goto(`${meta.origin}/app/agentic-tasks`);
    const jobsView = page.locator(".jobs-view");
    await expect(jobsView).toHaveAttribute("data-async-state", "ready", {
      timeout: 20_000,
    });
    expect(
      await page.locator(".jobs-body").evaluate((element) => getComputedStyle(element).overflowY),
    ).toBe("auto");
    const viewBox = await jobsView.boundingBox();
    const itemBox = await page.locator(".job-item").first().boundingBox();
    expect(viewBox).not.toBeNull();
    expect(itemBox).not.toBeNull();
    if (viewBox && itemBox) {
      expect(itemBox.x).toBeGreaterThanOrEqual(viewBox.x + 16);
      expect(itemBox.x + itemBox.width).toBeLessThanOrEqual(viewBox.x + viewBox.width - 16);
    }
    await expectNoHorizontalOverflow(page);
    await page.screenshot({
      path: "test-results/responsive-jobs-fold.png",
      fullPage: true,
    });

    await page.goto(`${meta.origin}/app/agentic-tasks/${jobId}`);
    await expect(page.locator(".job-detail")).toBeVisible({ timeout: 20_000 });
    const detailViewBox = await jobsView.boundingBox();
    const detailBox = await page.locator(".job-detail").boundingBox();
    expect(detailViewBox).not.toBeNull();
    expect(detailBox).not.toBeNull();
    if (detailViewBox && detailBox) {
      expect(detailBox.x).toBeGreaterThanOrEqual(detailViewBox.x + 16);
      expect(detailBox.x + detailBox.width).toBeLessThanOrEqual(
        detailViewBox.x + detailViewBox.width - 16,
      );
    }
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
