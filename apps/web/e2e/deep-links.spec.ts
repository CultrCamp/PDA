import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

const JOB_ID = "job-1";

function jobFixture(overrides: Record<string, unknown> = {}) {
  return {
    id: JOB_ID,
    kind: "agentic.task",
    state: "running",
    priority: "normal",
    attempts: 1,
    lease_epoch: 1,
    created_at: "2026-12-20T00:00:00Z",
    updated_at: "2026-12-20T00:01:00Z",
    next_attempt_at: null,
    paused_reason: null,
    cancel_reason: null,
    last_error_code: null,
    budget: null,
    usage: { tokens: 0, time_ms: 0, cost_micros: 0, calls: 0 },
    version: 1,
    ...overrides,
  };
}

async function waitConnected(page: Page) {
  await expect(
    page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
  ).toHaveText(/정상 · (WS|SSE)/, { timeout: 15000 });
}

test("agentic task and infra deep links render their screens and support back navigation", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/v1/jobs", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: [jobFixture()] }),
    }),
  );
  await page.route("**/api/v1/jobs/job-1", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(jobFixture()),
    }),
  );

  await page.goto("/app/agentic-tasks");
  await waitConnected(page);
  await expect(page).toHaveURL(/\/app\/agentic-tasks$/);
  await expect(page.locator("#jobs-heading")).toHaveText("작업");
  const jobsView = page.locator(".jobs-view");
  await expect(jobsView).toHaveAttribute("data-view", "list");
  await expect(jobsView).toHaveAttribute("data-async-state", "ready", { timeout: 15000 });
  await expect(page.locator(".job-item")).toHaveCount(1);
  await expect(page.locator(".job-item")).toContainText("진행 중");
  await expect(page.locator(".job-item")).toContainText("agentic.task");

  await page.goto("/app/agentic-tasks/job-1");
  await expect(page).toHaveURL(/\/app\/agentic-tasks\/job-1$/);
  await expect(page.locator("#jobs-heading")).toHaveText("작업 상세");
  await expect(jobsView).toHaveAttribute("data-view", "detail");
  await expect(jobsView).toHaveAttribute("data-async-state", "ready", { timeout: 15000 });
  await expect(page.locator(".job-detail")).toContainText("진행 중");
  await expect(page.locator(".job-detail")).toContainText("agentic.task");
  await expect(page.locator(".job-detail")).not.toContainText("job-1");
  const taskBack = page.locator(".mobile-back-link");
  await expect(taskBack).toHaveAttribute("aria-label", "작업");
  await taskBack.click();
  await expect(page).toHaveURL(/\/app\/agentic-tasks$/);
  await expect(page.locator("#jobs-heading")).toHaveText("작업");
  await expect(jobsView).toHaveAttribute("data-view", "list");

  await page.goto("/app/infra");
  await expect(page).toHaveURL(/\/app\/infra$/);
  await expect(page.locator("#infra-heading")).toHaveText("서버");
  const infraView = page.locator(".infra-view");
  await expect(infraView).toHaveAttribute("data-view", "list");
  await expect(infraView).toHaveAttribute("data-async-state", "empty");
  await expect(page.getByText("모니터링 데이터가 없습니다.")).toBeVisible();

  await page.goto("/app/infra/incidents/inc-1");
  await expect(page).toHaveURL(/\/app\/infra\/incidents\/inc-1$/);
  await expect(page.locator("#infra-heading")).toHaveText("인시던트 상세");
  await expect(infraView).toHaveAttribute("data-view", "detail");
  await expect(infraView).toHaveAttribute("data-incident-id", "inc-1");
  await expect(page.getByText("인시던트 정보를 아직 사용할 수 없습니다.")).toBeVisible();
  const infraBack = page.locator(".mobile-back-link");
  await expect(infraBack).toHaveAttribute("aria-label", "서버");
  await infraBack.click();
  await expect(page).toHaveURL(/\/app\/infra$/);
  await expect(page.locator("#infra-heading")).toHaveText("서버");
  await expect(infraView).toHaveAttribute("data-view", "list");

  await page.goto("/app/infra/targets/target-1");
  await expect(page).toHaveURL(/\/app\/infra\/targets\/target-1$/);
  await expect(page.locator("#infra-heading")).toHaveText("대상 상세");
  await expect(infraView).toHaveAttribute("data-view", "detail");
  await expect(infraView).toHaveAttribute("data-target-id", "target-1");
  await expect(infraView).toHaveAttribute("data-async-state", "empty");
  await expect(page.getByText("대상 정보를 아직 사용할 수 없습니다.")).toBeVisible();
  const targetBack = page.locator(".mobile-back-link");
  await expect(targetBack).toHaveAttribute("aria-label", "서버");
  await targetBack.click();
  await expect(page).toHaveURL(/\/app\/infra$/);
  await expect(page.locator("#infra-heading")).toHaveText("서버");
  await expect(infraView).toHaveAttribute("data-view", "list");
});

test("jobs view renders list, empty, error with retry, and denied states", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  let mode: "list" | "empty" | "error" | "denied" = "list";
  await page.route("**/api/v1/jobs", (route) => {
    if (mode === "list") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [jobFixture()] }),
      });
    }
    if (mode === "empty") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [] }),
      });
    }
    if (mode === "error") {
      return route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({
          code: "storage_unavailable",
          message: "작업 저장소에 연결할 수 없습니다.",
        }),
      });
    }
    return route.fulfill({
      status: 401,
      contentType: "application/json",
      body: JSON.stringify({ code: "auth_required", message: "인증이 필요합니다." }),
    });
  });

  await page.goto("/app/agentic-tasks");
  await waitConnected(page);
  const jobsView = page.locator(".jobs-view");
  await expect(jobsView).toHaveAttribute("data-async-state", "ready", { timeout: 15000 });
  await expect(page.locator(".job-item")).toHaveCount(1);
  await expect(page.locator(".job-item")).toContainText("진행 중");

  mode = "empty";
  await page.getByRole("button", { name: "새로고침", exact: true }).click();
  await expect(jobsView).toHaveAttribute("data-async-state", "empty", { timeout: 15000 });
  await expect(page.getByText("작업이 없습니다.")).toBeVisible();

  mode = "error";
  await page.getByRole("button", { name: "새로고침", exact: true }).click();
  await expect(jobsView).toHaveAttribute("data-async-state", "error", { timeout: 15000 });
  await expect(page.getByRole("alert")).toContainText("작업을 불러오지 못했습니다.");
  await expect(page.getByRole("button", { name: "다시 시도", exact: true })).toBeVisible();

  mode = "list";
  await page.getByRole("button", { name: "다시 시도", exact: true }).click();
  await expect(jobsView).toHaveAttribute("data-async-state", "ready", { timeout: 15000 });
  await expect(page.locator(".job-item")).toHaveCount(1);

  mode = "denied";
  await page.getByRole("button", { name: "새로고침", exact: true }).click();
  await expect(jobsView).toHaveAttribute("data-async-state", "denied", { timeout: 15000 });
  await expect(page.getByRole("alert")).toContainText("로그인이 필요합니다.");
  await expect(page.getByRole("button", { name: "로그인", exact: true })).toBeVisible();
});

test("notification deep link opens the incident screen and disallowed deep links are rejected", async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const origin = baseURL ?? "http://localhost:8080";

  for (const deepLink of ["/settings/appearance", "//evil.test/x"]) {
    const rejected = await page.request.post("/api/v1/notifications/test", {
      headers: { Origin: origin },
      data: {
        severity: "NORMAL",
        summary: `허용되지 않은 deep-link ${deepLink}`,
        deep_link: deepLink,
      },
    });
    expect(rejected.status()).toBe(422);
  }

  const summary = `인시던트 deep-link ${Date.now()}`;
  const created = await page.request.post("/api/v1/notifications/test", {
    headers: { Origin: origin },
    data: {
      severity: "HIGH",
      summary,
      deep_link: "/app/infra/incidents/inc-1",
    },
  });
  expect(created.status()).toBe(201);

  await page.goto("/app/inbox");
  await waitConnected(page);
  await expect(page.locator(".inbox-view")).not.toHaveAttribute("data-async-state", "loading");
  const item = page.locator(".inbox-item").filter({ hasText: summary });
  await expect(item).toBeVisible({ timeout: 15000 });
  await item.locator(".inbox-item-open").click();
  await expect(page).toHaveURL(/\/app\/inbox\/notifications\//);
  await expect(page.locator(".inbox-detail h3")).toHaveText(summary);
  await page.getByRole("button", { name: "연결 화면으로 이동", exact: true }).click();
  await expect(page).toHaveURL(/\/app\/infra\/incidents\/inc-1$/);
  await expect(page.locator("#infra-heading")).toHaveText("인시던트 상세");
  await expect(page.locator(".infra-view")).toHaveAttribute("data-incident-id", "inc-1");
});
