import type { ChildProcess } from "node:child_process";
import { devices, expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import {
  apiRequest,
  freshContextFromSession,
  prepareOwnerAndProvider,
  startRealServerHarness,
  startScriptedProvider,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta, ScriptedProvider } from "./real-server";

let scriptedProvider: ScriptedProvider | undefined;

test.beforeAll(async () => {
  scriptedProvider = await startScriptedProvider();
});

test.afterAll(() => {
  scriptedProvider?.stop();
});

async function startOwnerPage(
  page: Page,
): Promise<{ child: ChildProcess; meta: RealServerMeta }> {
  const harness = await startRealServerHarness();
  await prepareOwnerAndProvider(page, harness.meta, {
    endpoint: scriptedProvider!.endpoint,
  });
  await page.goto(`${harness.meta.origin}/app`);
  await expect(page.getByRole("status")).toHaveText("정상", { timeout: 30_000 });
  return harness;
}

test("desktop and mobile can share a conversation, observe failure and stop a reply", async ({
  page,
  browser,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  let phone: Awaited<ReturnType<typeof page.context>> | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await prepareOwnerAndProvider(page, meta, {
      endpoint: scriptedProvider!.endpoint,
    });
    phone = await freshContextFromSession(browser, page.context(), {
      ...devices["Pixel 7"],
      ignoreHTTPSErrors: true,
    });
    await page.route("**/api/v1/events/stream", (route) => route.fulfill({ status: 503 }), { times: 1 });
    const mobile = await phone.newPage();
    await Promise.all([
      page.goto(`${meta.origin}/app`),
      mobile.goto(`${meta.origin}/app`),
    ]);
    await expect(page.getByRole("status")).toHaveText("정상", { timeout: 30_000 });
    await Promise.all([send(page, "PC 메시지"), send(mobile, "모바일 메시지")]);

    await expect(page.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true })).toHaveCount(1);
    const latest = await page.getByRole("region", { name: "내 발화" }).innerText();
    expect(["PC 메시지", "모바일 메시지"]).toContain(latest);
    for (const client of [page, mobile]) {
      await expect(client.getByRole("region", { name: "내 발화" })).toHaveText(latest);
      await expect(client.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true })).toHaveCount(1);
    }

    await send(mobile, "/fail");
    const rateLimited = "요청이 많아 응답을 만들지 못했습니다. 잠시 후 다시 시도해 주세요.";
    await expect(page.getByText(rateLimited)).toBeVisible();
    await expect(mobile.getByText(rateLimited)).toBeVisible();

    await send(page, "/slow");
    await expect(mobile.getByText("응답 작성 중")).toBeVisible();
    await mobile.getByRole("button", { name: "응답 중지" }).click();
    await expect(page.getByText("응답이 중지되었습니다.")).toBeVisible();

    await mobile.reload();
    await expect(mobile.getByText("응답이 중지되었습니다.")).toBeVisible();
    await expect(mobile.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true })).toHaveCount(0);
  } finally {
    await phone?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("keeps the previous reply visible while a new reply is pending", async ({ page }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startOwnerPage(page);
    child = harness.child;
    meta = harness.meta;
    const turnRequestPromise = page.waitForRequest(
      (request) =>
        request.method() === "POST" && new URL(request.url()).pathname === "/api/v1/turns",
    );
    await send(page, "첫 번째 메시지");
    const payload = (await turnRequestPromise).postDataJSON() as { mode?: string };
    expect(payload.mode).toBe("normal");
    await expect(
      page.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true }),
    ).toBeVisible();

    await send(page, "/delayed");
    await expect(page.getByText("응답 작성 중")).toBeVisible();
    await expect(
      page.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true }),
    ).toBeVisible();
    await expect(page.getByText("지연 응답입니다.", { exact: true })).toBeVisible();
    await expect(
      page.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true }),
    ).toHaveCount(0);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("assistant reply renders LaTeX math while preserving surrounding plain text", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startOwnerPage(page);
    child = harness.child;
    meta = harness.meta;
    await send(page, "/math");
    await expect(page.locator("main")).toHaveAttribute("data-reply-state", "final");
    const caption = page.getByRole("region", { name: "에이전트 응답" });
    await expect(caption.locator(".caption-text .katex")).toHaveCount(2);
    await expect(caption.locator(".caption-text")).toContainText("리만 제타 함수는");
    await expect(caption.locator(".caption-text")).toContainText("로 정의됩니다.");
    await expect(caption.locator(".caption-text")).toContainText("로 알려져 있습니다.");
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("assistant reply renders markdown blocks with internal horizontal scrolling", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startOwnerPage(page);
    child = harness.child;
    meta = harness.meta;
    await send(page, "/markdown");
    await expect(page.locator("main")).toHaveAttribute("data-reply-state", "final");
    const caption = page.getByRole("region", { name: "에이전트 응답" });

    await expect(caption.locator(".markdown-body h1")).toHaveText("점검 결과");
    await expect(caption.locator(".markdown-body h2")).toHaveText("요약");
    await expect(caption.locator(".markdown-body ul li")).toHaveCount(3);
    await expect(caption.locator(".markdown-body hr")).toHaveCount(1);
    await expect(caption.locator(".markdown-body strong")).toHaveText("굵게");
    await expect(caption.locator(".markdown-inline-code")).toHaveText("인라인 코드");

    const tableScroll = caption.locator(".markdown-table-scroll");
    await expect(tableScroll.locator("table th")).toHaveCount(7);
    await expect(tableScroll.locator("tbody tr")).toHaveCount(3);
    expect(
      await tableScroll.evaluate((node) => node.scrollWidth > node.clientWidth),
    ).toBe(true);

    await expect(caption.locator(".markdown-code-scroll .hljs-keyword").first()).toBeVisible();
    await expect(caption.locator(".markdown-code-scroll .hljs-string").first()).toBeVisible();

    const mermaid = caption.locator(".markdown-mermaid");
    await expect(mermaid).toHaveAttribute("data-mermaid-state", "ready", { timeout: 30_000 });
    await expect(mermaid.locator("svg")).toBeVisible();
    const mermaidScroll = mermaid.locator(".markdown-mermaid-scroll");
    expect(
      await mermaidScroll.evaluate((node) => node.scrollWidth > node.clientWidth),
    ).toBe(true);

    const bubble = caption.locator(".chat-bubble-assistant");
    expect(
      await bubble.evaluate((node) => node.scrollWidth <= node.clientWidth + 1),
    ).toBe(true);
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth + 1,
      ),
    ).toBe(true);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("cancelled slow widget turn leaves no widget in WidgetRail or bubble (US-14.20)", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await prepareOwnerAndProvider(page, meta, {
      endpoint: scriptedProvider!.endpoint,
    });

    // The real backend emits widget parts only when a turn finishes, and only
    // when the turn was not cancelled. So the cancelled `/widget-slow` turn must
    // leave the WidgetRail empty throughout, including after cancellation.
    // Client-side removal of an already-rendered mid-turn widget on cancel is
    // unit-tested in apps/web/tests/widgets.test.ts.
    await page.goto(`${meta.origin}/app`);
    await expect(page.getByRole("status")).toHaveText("정상", { timeout: 30_000 });
    await expect(page.locator("main")).toHaveAttribute("data-async-state", /^(ready|empty)$/);
    await expect(page.locator(".widget-rail .widget-frame")).toHaveCount(0);

    await send(page, "/widget-slow");
    await expect(page.locator("main")).toHaveAttribute("data-reply-state", "partial");
    await expect(page.locator(".caption-text.partial")).toBeVisible();
    await expect(page.getByRole("button", { name: "응답 중지" })).toBeVisible();
    await expect(page.locator(".widget-rail .widget-frame")).toHaveCount(0);
    await page.getByRole("button", { name: "응답 중지" }).click();
    await expect(page.getByText("응답이 중지되었습니다.")).toBeVisible();
    await expect(page.locator("main")).toHaveAttribute("data-reply-state", "cancelled");
    await expect(page.locator(".widget-rail .widget-frame")).toHaveCount(0);
    await expect(page.locator(".widget-frame")).toHaveCount(0);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("widget parts render only in WidgetRail on both devices, after reload, and in history detail", async ({
  page,
  browser,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  let phone: Awaited<ReturnType<typeof page.context>> | undefined;
  try {
    const harness = await startOwnerPage(page);
    child = harness.child;
    meta = harness.meta;
    phone = await freshContextFromSession(browser, page.context(), {
      ...devices["Pixel 7"],
      ignoreHTTPSErrors: true,
    });
    const mobile = await phone.newPage();
    await mobile.goto(`${meta.origin}/app`);
    await expect(mobile.getByRole("status")).toHaveText("정상", { timeout: 30_000 });
    await send(page, "/widget");

    const assertRailWidgets = async (client: Page) => {
      const caption = client.getByRole("region", { name: "에이전트 응답" });
      await expect(caption.locator(".widget-frame")).toHaveCount(0);
      await expect(caption.locator(".caption-text").first()).toContainText("위젯 응답");
      const rail = client.locator(".widget-rail .widget-screen");
      await expect(rail.locator(".widget-frame")).toHaveCount(2);
      await expect(client.locator(".widget-frame")).toHaveCount(2);
      await expect(
        client
          .frameLocator(".widget-rail .widget-screen .widget-frame:nth-child(1) iframe")
          .locator(".inline-widget"),
      ).toHaveText("위젯 데이터");
      await expect(
        client
          .frameLocator(".widget-rail .widget-screen .widget-frame:nth-child(2) iframe")
          .locator(".screen-widget"),
      ).toHaveText("전용 화면 데이터");
    };

    for (const client of [page, mobile]) {
      await assertRailWidgets(client);
    }

    // Reloading fetches stored parts for history replay on both devices without duplication.
    for (const client of [page, mobile]) {
      await client.reload();
      await expect(client.getByRole("status")).toHaveText("정상", { timeout: 30_000 });
      await assertRailWidgets(client);
    }

    // History detail shows text in the message body and widgets in a separate section.
    const activeResponse = await apiRequest<{ id: string }>(
      page,
      "/api/v1/conversations/active",
    );
    expect(activeResponse.status).toBe(200);
    const active = activeResponse.body;
    for (const client of [page, mobile]) {
      await client.goto(`${meta.origin}/app/chat/${encodeURIComponent(active.id)}`);
      const message = client
        .locator(".history-message")
        .filter({ hasText: "위젯 응답" })
        .first();
      await expect(message).toBeVisible();
      await expect(message.locator(".history-message-text")).toContainText("위젯 응답");
      await expect(message.locator(".history-message-text .widget-frame")).toHaveCount(0);
      await expect(message.locator(".widget-screen .widget-frame")).toHaveCount(2);
      await expect(
        message
          .frameLocator(".widget-screen .widget-frame:nth-child(1) iframe")
          .locator(".inline-widget"),
      ).toHaveText("위젯 데이터");
      await expect(
        message
          .frameLocator(".widget-screen .widget-frame:nth-child(2) iframe")
          .locator(".screen-widget"),
      ).toHaveText("전용 화면 데이터");
    }
  } finally {
    await phone?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("single placement-free generated widget renders only in WidgetRail", async ({ page }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startOwnerPage(page);
    child = harness.child;
    meta = harness.meta;
    await send(page, "/widget-single");

    const caption = page.getByRole("region", { name: "에이전트 응답" });
    await expect(caption.locator(".widget-frame")).toHaveCount(0);
    await expect(caption.locator(".caption-text").first()).toContainText("단일 위젯 응답");
    const rail = page.locator(".widget-rail .widget-screen");
    await expect(rail.locator(".widget-frame")).toHaveCount(1);
    await expect(page.locator(".widget-frame")).toHaveCount(1);
    await expect(
      page
        .frameLocator(".widget-rail .widget-screen .widget-frame iframe")
        .locator(".single-widget"),
    ).toHaveText("단일 위젯 데이터");
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("manual widget close hides one or all widgets until a new widget set arrives", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startOwnerPage(page);
    child = harness.child;
    meta = harness.meta;
    await send(page, "/widget");
    const rail = page.locator(".widget-rail .widget-screen");
    await expect(rail.locator(".widget-frame")).toHaveCount(2);

    await page.getByRole("button", { name: "모두 닫기" }).click();
    await expect(page.locator(".widget-rail .widget-frame")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "모두 닫기" })).toHaveCount(0);

    // A new turn is a new widget set even when the rendered widgets are identical.
    await send(page, "/widget");
    await expect(rail.locator(".widget-frame")).toHaveCount(2);

    await page.getByRole("button", { name: "위젯 1 닫기" }).click();
    await expect(rail.locator(".widget-frame")).toHaveCount(1);
    await expect(
      page
        .frameLocator(".widget-rail .widget-screen .widget-frame iframe")
        .locator(".screen-widget"),
    ).toHaveText("전용 화면 데이터");

    // A text-only follow-up keeps the sticky widget set and its dismissed state.
    await send(page, "후속 메시지");
    await expect(
      page.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true }),
    ).toBeVisible();
    await expect(rail.locator(".widget-frame")).toHaveCount(1);

    // A newer widget set replaces the rail and clears manual dismissal.
    await send(page, "/widget-single");
    await expect(rail.locator(".widget-frame")).toHaveCount(1);
    await expect(
      page
        .frameLocator(".widget-rail .widget-screen .widget-frame iframe")
        .locator(".single-widget"),
    ).toHaveText("단일 위젯 데이터");
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("legacy placement widget parts render only in WidgetRail", async ({ page }) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startOwnerPage(page);
    child = harness.child;
    meta = harness.meta;
    await send(page, "/widget-legacy");
    await expect(page.locator("main")).toHaveAttribute("data-reply-state", "final");

    const caption = page.getByRole("region", { name: "에이전트 응답" });
    await expect(caption.locator(".widget-frame")).toHaveCount(0);
    await expect(caption.locator(".caption-text").first()).toContainText("레거시 위젯 응답");
    const rail = page.locator(".widget-rail .widget-screen");
    await expect(rail.locator(".widget-frame")).toHaveCount(2);
    await expect(page.locator(".widget-frame")).toHaveCount(2);
    await expect(
      page
        .frameLocator(".widget-rail .widget-screen .widget-frame:nth-child(1) iframe")
        .locator(".legacy-inline-widget"),
    ).toHaveText("레거시 인라인 데이터");
    await expect(
      page
        .frameLocator(".widget-rail .widget-screen .widget-frame:nth-child(2) iframe")
        .locator(".legacy-screen-widget"),
    ).toHaveText("레거시 화면 데이터");
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

async function send(page: Page, text: string) {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "전송" }).click();
}
