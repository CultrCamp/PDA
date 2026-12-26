import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { BrowserContext, Page } from "@playwright/test";
import {
  apiRequest,
  prepareOwnerAndProvider,
  seedAgenticJob,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

async function waitForConnected(page: Page): Promise<void> {
  await expect(
    page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
  ).toHaveText(/정상 · (WS|SSE)/, { timeout: 20_000 });
}

async function openNotificationFromInbox(
  page: Page,
  origin: string,
  summary: string,
): Promise<void> {
  await page.goto(`${origin}/app/inbox`);
  await waitForConnected(page);
  const inboxView = page.locator(".inbox-view");
  await expect(inboxView).toBeVisible({ timeout: 15_000 });
  await expect(inboxView).not.toHaveAttribute("data-async-state", "loading", {
    timeout: 15_000,
  });
  const item = page.locator(".inbox-item").filter({ hasText: summary });
  await expect(item).toBeVisible({ timeout: 15_000 });
  await item.locator(".inbox-item-open").click();
  await expect(page).toHaveURL(/\/app\/inbox\/notifications\//);
  await expect(page.locator(".inbox-detail h3")).toHaveText(summary);
}

test("inbox notification deep link opens the agentic task detail and back returns to the task list", async ({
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
      viewport: { width: 390, height: 844 },
    });
    const page = await context.newPage();
    await prepareOwnerAndProvider(page, meta);

    const jobId = seedAgenticJob(meta);
    const summary = `작업 deep-link ${Date.now()}`;
    const created = await apiRequest(page, "/api/v1/notifications/test", {
      method: "POST",
      body: {
        severity: "NORMAL",
        summary,
        deep_link: `/app/agentic-tasks/${jobId}`,
      },
    });
    expect(created.status).toBe(201);

    await openNotificationFromInbox(page, meta.origin, summary);

    await page.getByRole("button", { name: "연결 화면으로 이동", exact: true }).click();
    await expect(page).toHaveURL(new RegExp(`/app/agentic-tasks/${jobId}$`));
    await expect(page.locator("#jobs-heading")).toHaveText("작업 상세");
    const jobsView = page.locator(".jobs-view");
    await expect(jobsView).toHaveAttribute("data-view", "detail");
    await expect(jobsView).toHaveAttribute("data-async-state", "ready", {
      timeout: 15_000,
    });

    const jobDetail = page.locator(".job-detail");
    await expect(jobDetail).toBeVisible();
    // The worker may claim the seeded job, so the status badge text varies.
    const badge = jobDetail.locator(".ui-badge").first();
    await expect(badge).toBeVisible();
    await expect(badge).toHaveText(
      /^(대기|진행 중|일시정지|재시도 대기|취소 중|취소됨|완료|실패)$/,
    );
    await expect(jobDetail.locator(".job-kind")).toHaveText("agentic.task");
    await expect(jobDetail).toContainText("보통");
    await expect(jobDetail).toContainText("토큰 0");

    const backLink = page.locator(".mobile-back-link");
    await expect(backLink).toHaveAttribute("aria-label", "작업");
    await backLink.click();
    await expect(page).toHaveURL(/\/app\/agentic-tasks$/);
    await expect(page.locator("#jobs-heading")).toHaveText("작업");
    await expect(jobsView).toHaveAttribute("data-view", "list");
  } finally {
    await context?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("inbox notification deep link opens an infra target detail and back returns to the server list", async ({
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
      viewport: { width: 390, height: 844 },
    });
    const page = await context.newPage();
    await prepareOwnerAndProvider(page, meta);

    const summary = `대상 deep-link ${Date.now()}`;
    const created = await apiRequest(page, "/api/v1/notifications/test", {
      method: "POST",
      body: {
        severity: "NORMAL",
        summary,
        deep_link: "/app/infra/targets/target-1",
      },
    });
    // The server deep-link allowlist accepts /app paths.
    expect(created.status).toBe(201);

    await openNotificationFromInbox(page, meta.origin, summary);

    await page.getByRole("button", { name: "연결 화면으로 이동", exact: true }).click();
    await expect(page).toHaveURL(/\/app\/infra\/targets\/target-1$/);
    await expect(page.locator("#infra-heading")).toHaveText("대상 상세");
    const infraView = page.locator(".infra-view");
    await expect(infraView).toHaveAttribute("data-view", "detail");
    await expect(infraView).toHaveAttribute("data-target-id", "target-1");
    await expect(infraView).toHaveAttribute("data-async-state", "empty");
    await expect(page.getByText("대상 정보를 아직 사용할 수 없습니다.")).toBeVisible();
    await expect(infraView).not.toContainText("인시던트");

    const backLink = page.locator(".mobile-back-link");
    await expect(backLink).toHaveAttribute("aria-label", "서버");
    await backLink.click();
    await expect(page).toHaveURL(/\/app\/infra$/);
    await expect(page.locator("#infra-heading")).toHaveText("서버");
    await expect(infraView).toHaveAttribute("data-view", "list");
    await expect(page.getByText("모니터링 데이터가 없습니다.")).toBeVisible();
  } finally {
    await context?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
