import { expect, test } from "@playwright/test";

test("inbox lists severity-routed notifications, detail shows delivery history, and status panel reports push state", async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  // The inbox preview runs with auth disabled (Passkey is covered by auth.spec.ts).
  await page.goto("/app");
  await expect(page.getByRole("status")).toHaveText("정상 · WS", { timeout: 15000 });

  const origin = baseURL ?? "https://localhost:9447";
  // Send a CRITICAL test notification through the real API (ADR-017 immediate test).
  const created = await page.request.post("/api/v1/notifications/test", {
    headers: { Origin: origin },
    data: {
      severity: "CRITICAL",
      summary: "합성 긴급 알림",
      deep_link: "/app/inbox",
    },
  });
  expect(created.status()).toBe(201);
  const body = (await created.json()) as {
    notification: { id: string };
    routing: { channels: string[]; require_ack: boolean; generic_payload: boolean };
  };
  expect(body.routing.channels).toEqual(["inbox", "push"]);
  expect(body.routing.require_ack).toBe(true);
  expect(body.routing.generic_payload).toBe(true);

  // Navigate to the inbox via the nav link.
  await page.getByRole("link", { name: "인박스" }).click();
  await expect(page.getByRole("heading", { name: "인박스" })).toBeVisible();
  await expect(page.locator(".inbox-item")).toHaveCount(1);
  await expect(page.locator(".inbox-item")).toContainText("합성 긴급 알림");
  await expect(page.locator(".inbox-item")).toHaveAttribute("data-severity", "CRITICAL");
  await page.screenshot({ path: "test-results/inbox-list.png", fullPage: true });

  // Read then ack through the UI.
  await page.getByRole("button", { name: "읽음", exact: true }).click();
  await expect(page.locator(".inbox-item")).toHaveAttribute("data-status", "read");
  await page.getByRole("button", { name: "확인", exact: true }).click();
  await expect(page.locator(".inbox-item")).toHaveAttribute("data-status", "acked");

  // Open the detail view with delivery history and routing summary.
  await page.locator(".inbox-item-open").click();
  await expect(page.getByRole("heading", { name: "합성 긴급 알림" })).toBeVisible();
  await expect(page.locator(".inbox-detail")).toContainText("라우팅");
  await expect(page.locator(".inbox-detail")).toContainText("확인 필요 예");
  await page.screenshot({ path: "test-results/inbox-detail.png", fullPage: true });

  // Status panel reports push permission state and inbox fallback guidance.
  await page.getByRole("button", { name: "앱·연결" }).click();
  await expect(page.getByRole("heading", { name: "알림 및 Web Push" })).toBeVisible();
  await expect(page.locator(".pwa-drawer")).toContainText("인박스");
  await page.screenshot({ path: "test-results/pwa-notifications.png", fullPage: true });
});
