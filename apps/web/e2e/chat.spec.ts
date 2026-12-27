import { devices, expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

test("desktop and mobile can share a conversation, observe failure and stop a reply", async ({
  page,
  browser,
  baseURL,
  httpCredentials,
}) => {
  const phone = await browser.newContext({ ...devices["Pixel 7"], baseURL, httpCredentials });
  try {
    await page.route("**/api/v1/events/stream", (route) => route.fulfill({ status: 503 }), { times: 1 });
    const mobile = await phone.newPage();
    await Promise.all([page.goto("/"), mobile.goto("/")]);
    await expect(page.getByRole("status")).toHaveText("정상 · WS");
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
    await phone.close();
  }
});

test("keeps the previous reply visible while a new reply is pending", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("status")).toHaveText("정상 · WS");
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
});

test("assistant reply renders LaTeX math while preserving surrounding plain text", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.getByRole("status")).toHaveText("정상 · WS");
  await send(page, "/math");
  await expect(page.locator("main")).toHaveAttribute("data-reply-state", "final");
  const caption = page.getByRole("region", { name: "에이전트 응답" });
  await expect(caption.locator(".caption-text .katex")).toHaveCount(2);
  await expect(caption.locator(".caption-text")).toContainText("리만 제타 함수는");
  await expect(caption.locator(".caption-text")).toContainText("로 정의됩니다.");
  await expect(caption.locator(".caption-text")).toContainText("로 알려져 있습니다.");
});

test("widget parts render only in WidgetRail on both devices, after reload, and in history detail", async ({
  page,
  browser,
  baseURL,
  httpCredentials,
}) => {
  const phone = await browser.newContext({ ...devices["Pixel 7"], baseURL, httpCredentials });
  try {
    const mobile = await phone.newPage();
    await Promise.all([page.goto("/"), mobile.goto("/")]);
    await expect(page.getByRole("status")).toHaveText("정상 · WS");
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
      await expect(client.getByRole("status")).toHaveText("정상 · WS");
      await assertRailWidgets(client);
    }

    // History detail shows text in the message body and widgets in a separate section.
    const activeResponse = await page.request.get("/api/v1/conversations/active");
    expect(activeResponse.ok()).toBe(true);
    const active = (await activeResponse.json()) as { id: string };
    for (const client of [page, mobile]) {
      await client.goto(`/app/chat/${encodeURIComponent(active.id)}`);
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
    await phone.close();
  }
});

test("single placement-free generated widget renders only in WidgetRail", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("status")).toHaveText("정상 · WS");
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
});

async function send(page: Page, text: string) {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "전송" }).click();
}
