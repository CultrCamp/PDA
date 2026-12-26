import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { BrowserContext } from "@playwright/test";
import {
  apiRequest,
  assistantCaption,
  freshContextFromSession,
  openCompanion,
  prepareOwnerAndProvider,
  sendMessage,
  startRealServerHarness,
  stopRealServerHarness,
  userCaption,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

test("new session joining with only session cookies restores latest conversation, notification, and emotion", async ({
  browser,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  let contextA: BrowserContext | undefined;
  let contextB: BrowserContext | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    contextA = await browser.newContext({
      ignoreHTTPSErrors: true,
      viewport: { width: 1280, height: 900 },
    });
    const pageA = await contextA.newPage();
    await prepareOwnerAndProvider(pageA, meta);
    await pageA.goto(`${meta.origin}/app`);
    await openCompanion(pageA);

    const before = await apiRequest<{
      version: number;
      expression: { expression: string };
    }>(pageA, "/api/v1/emotion/state");
    expect(before.status).toBe(200);

    const text = `늦게 합류 동기화 ${Date.now()} 고마워 정말 기뻐`;
    await sendMessage(pageA, text);
    await expect(userCaption(pageA, text)).toBeVisible({ timeout: 15_000 });
    await expect(assistantCaption(pageA, "확인 응답입니다.")).toBeVisible({
      timeout: 20_000,
    });

    let expectedExpression = "";
    await expect
      .poll(
        async () => {
          const state = await apiRequest<{
            version: number;
            expression: { expression: string };
          }>(pageA, "/api/v1/emotion/state");
          if (state.status !== 200 || state.body.version <= before.body.version) {
            return -1;
          }
          expectedExpression = state.body.expression.expression;
          return state.body.version;
        },
        { timeout: 15_000 },
      )
      .toBeGreaterThan(before.body.version);
    expect(expectedExpression.length).toBeGreaterThan(0);

    const summary = `새 세션 알림 ${Date.now()}`;
    const created = await apiRequest<{ notification: { id: string } }>(
      pageA,
      "/api/v1/notifications/test",
      {
        method: "POST",
        body: { severity: "NORMAL", summary, deep_link: "/app/inbox" },
      },
    );
    expect(created.status).toBe(201);
    const notificationId = created.body.notification.id;

    const read = await apiRequest(
      pageA,
      `/api/v1/notifications/${encodeURIComponent(notificationId)}/read`,
      { method: "POST" },
    );
    expect(read.status).toBe(200);
    const acked = await apiRequest(
      pageA,
      `/api/v1/notifications/${encodeURIComponent(notificationId)}/ack`,
      { method: "POST" },
    );
    expect(acked.status).toBe(200);

    await expect(pageA.locator(".avatar-pane")).toHaveAttribute(
      "data-avatar-expression",
      expectedExpression,
      { timeout: 15_000 },
    );

    contextB = await freshContextFromSession(browser, contextA, {
      ignoreHTTPSErrors: true,
      viewport: { width: 1280, height: 900 },
    });
    const pageB = await contextB.newPage();
    await pageB.goto(`${meta.origin}/app`);
    await openCompanion(pageB);

    await expect(userCaption(pageB, text)).toHaveCount(1, { timeout: 15_000 });
    await expect(userCaption(pageB, text)).toBeVisible({ timeout: 15_000 });
    await expect(assistantCaption(pageB, "확인 응답입니다.")).toBeVisible({
      timeout: 15_000,
    });
    await expect(pageB.locator(".avatar-pane")).toHaveAttribute(
      "data-avatar-expression",
      expectedExpression,
      { timeout: 15_000 },
    );

    await pageB.goto(`${meta.origin}/app/inbox`);
    await expect(
      pageB.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
    ).toHaveText(/정상 · (WS|SSE)/, { timeout: 20_000 });
    await expect(pageB.locator(".inbox-view")).toBeVisible({ timeout: 15_000 });
    await expect(pageB.locator(".inbox-view")).not.toHaveAttribute(
      "data-async-state",
      "loading",
      { timeout: 15_000 },
    );

    const item = pageB.locator(".inbox-item").filter({ hasText: summary });
    await expect(item).toBeVisible({ timeout: 15_000 });
    await expect(item).toHaveAttribute("data-status", "acked");

    await pageB.screenshot({
      path: "test-results/issue32-new-session-sync.png",
      fullPage: true,
    });
  } finally {
    await contextB?.close();
    await contextA?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
