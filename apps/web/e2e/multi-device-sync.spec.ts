import { devices, expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

async function waitConnected(page: Page) {
  await expect(
    page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
  ).toHaveText(/정상 · (WS|SSE)/, { timeout: 15000 });
}

async function send(page: Page, text: string) {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "전송", exact: true }).click();
}

function userCaption(page: Page, text: string) {
  return page.locator(".user-caption-text", { hasText: text });
}

function assistantCaption(page: Page, text: string) {
  return page.locator(".chat-bubble-assistant").getByText(text, { exact: true });
}

async function sendAndWaitForTurn(page: Page, text: string) {
  await send(page, text);
  await expect(userCaption(page, text)).toBeVisible({ timeout: 15000 });
  await expect
    .poll(
      async () => {
        const response = await page.request.get(
          `/api/v1/messages?scope=active&q=${encodeURIComponent(text)}`,
        );
        if (!response.ok()) return null;
        const body = (await response.json()) as {
          items: Array<{ role: string; text: string; state: string }>;
        };
        const match = body.items.find((item) => item.role === "user" && item.text === text);
        return match?.state ?? null;
      },
      { timeout: 15000 },
    )
    .toBe("succeeded");
}

test("SFW mode is device-local and does not change the other device", async ({
  page,
  browser,
  baseURL,
  httpCredentials,
}) => {
  const phone = await browser.newContext({ ...devices["Pixel 7"], baseURL, httpCredentials });
  try {
    const mobile = await phone.newPage();
    await Promise.all([page.goto("/app"), mobile.goto("/app")]);
    await Promise.all([waitConnected(page), waitConnected(mobile)]);
    await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", {
      timeout: 20000,
    });

    await mobile.getByRole("button", { name: "SFW", exact: true }).click();
    await expect(mobile.locator(".chat-workspace")).toHaveAttribute("data-mode", "sfw");
    await expect(mobile.locator(".avatar-pane")).toHaveCount(0);
    await expect(mobile.getByRole("button", { name: "Normal", exact: true })).toHaveAttribute(
      "aria-pressed",
      "false",
    );

    await expect(page.locator(".chat-workspace")).toHaveAttribute("data-mode", "normal");
    await expect(page.getByRole("button", { name: "Normal", exact: true })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expect(page.locator(".avatar-pane")).toHaveCount(1);
    expect(await page.evaluate(() => window.localStorage.getItem("pda:chat-mode"))).toBeNull();
    expect(await mobile.evaluate(() => window.localStorage.getItem("pda:chat-mode"))).toBe("sfw");
  } finally {
    await phone.close();
  }
});

test("notification create, read, and ack sync across two devices without manual reload", async ({
  page,
  browser,
  baseURL,
  httpCredentials,
}) => {
  const phone = await browser.newContext({ ...devices["Pixel 7"], baseURL, httpCredentials });
  try {
    const mobile = await phone.newPage();
    await Promise.all([page.goto("/app/inbox"), mobile.goto("/app/inbox")]);
    await Promise.all([waitConnected(page), waitConnected(mobile)]);
    await expect(page.locator(".inbox-view")).toBeVisible();
    await expect(mobile.locator(".inbox-view")).toBeVisible();
    await expect(page.locator(".inbox-view")).not.toHaveAttribute("data-async-state", "loading");
    await expect(mobile.locator(".inbox-view")).not.toHaveAttribute("data-async-state", "loading");

    const origin = baseURL ?? "http://localhost:8080";
    const summary = `기기 간 알림 동기화 ${Date.now()}`;
    const created = await page.request.post("/api/v1/notifications/test", {
      headers: { Origin: origin },
      data: { severity: "NORMAL", summary, deep_link: "/app/inbox" },
    });
    expect(created.status()).toBe(201);

    const itemA = page.locator(".inbox-item").filter({ hasText: summary });
    const itemB = mobile.locator(".inbox-item").filter({ hasText: summary });
    await expect(itemA).toBeVisible({ timeout: 15000 });
    await expect(itemB).toBeVisible({ timeout: 15000 });
    await expect(itemA).toHaveAttribute("data-status", "unread");

    await itemA.getByRole("button", { name: "읽음", exact: true }).click();
    await expect(itemB).toHaveAttribute("data-status", "read", { timeout: 15000 });

    await itemB.getByRole("button", { name: "확인", exact: true }).click();
    await expect(itemA).toHaveAttribute("data-status", "acked", { timeout: 15000 });
  } finally {
    await phone.close();
  }
});

test("both devices receive the same server emotion expression after a turn", async ({
  page,
  browser,
  baseURL,
  httpCredentials,
}) => {
  const phone = await browser.newContext({ ...devices["Pixel 7"], baseURL, httpCredentials });
  try {
    const mobile = await phone.newPage();
    await Promise.all([page.goto("/app"), mobile.goto("/app")]);
    await Promise.all([waitConnected(page), waitConnected(mobile)]);
    await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", {
      timeout: 20000,
    });
    await expect(mobile.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", {
      timeout: 20000,
    });

    const beforeResponse = await page.request.get("/api/v1/emotion/state");
    expect(beforeResponse.status()).toBe(200);
    const before = (await beforeResponse.json()) as { version: number };

    const text = `고마워 정말 기뻐 ${Date.now()}`;
    await send(page, text);
    for (const client of [page, mobile]) {
      await expect(userCaption(client, text)).toBeVisible({ timeout: 15000 });
      await expect(assistantCaption(client, "모의 응답입니다. 메시지를 받았어요.")).toBeVisible({
        timeout: 15000,
      });
    }

    await expect
      .poll(
        async () => {
          const response = await page.request.get("/api/v1/emotion/state");
          if (!response.ok()) return -1;
          const body = (await response.json()) as { version: number };
          return body.version;
        },
        { timeout: 15000 },
      )
      .toBeGreaterThan(before.version);

    const stateResponse = await page.request.get("/api/v1/emotion/state");
    expect(stateResponse.status()).toBe(200);
    const state = (await stateResponse.json()) as { expression: { expression: string } };
    const expectedExpression = state.expression.expression;
    for (const client of [page, mobile]) {
      await expect(client.locator(".avatar-pane")).toHaveAttribute(
        "data-avatar-expression",
        expectedExpression,
        { timeout: 15000 },
      );
    }
  } finally {
    await phone.close();
  }
});

test("offline device resyncs to the replacement active conversation after archive", async ({
  page,
  browser,
  baseURL,
  httpCredentials,
}) => {
  const phone = await browser.newContext({ ...devices["Pixel 7"], baseURL, httpCredentials });
  try {
    const mobile = await phone.newPage();
    await Promise.all([page.goto("/app"), mobile.goto("/app")]);
    await Promise.all([waitConnected(page), waitConnected(mobile)]);

    const oldPc = `오프라인 전 PC 메시지 ${Date.now()}`;
    const oldMobile = `오프라인 전 모바일 메시지 ${Date.now()}`;
    await sendAndWaitForTurn(page, oldPc);
    await expect(userCaption(mobile, oldPc)).toBeVisible({ timeout: 15000 });
    await sendAndWaitForTurn(mobile, oldMobile);
    await expect(userCaption(page, oldMobile)).toBeVisible({ timeout: 15000 });

    const activeBeforeResponse = await page.request.get("/api/v1/conversations/active");
    expect(activeBeforeResponse.status()).toBe(200);
    const activeBefore = (await activeBeforeResponse.json()) as { id: string };

    await phone.setOffline(true);
    await expect(
      mobile.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
    ).toHaveText("오프라인", { timeout: 15000 });

    const origin = baseURL ?? "http://localhost:8080";
    const archived = await page.request.post(
      `/api/v1/conversations/${encodeURIComponent(activeBefore.id)}/archive`,
      { headers: { Origin: origin } },
    );
    expect(archived.status()).toBe(200);

    await phone.setOffline(false);
    await waitConnected(mobile);
    await expect(page.locator(".user-caption")).toHaveCount(0, { timeout: 15000 });
    await expect(mobile.locator(".user-caption")).toHaveCount(0, { timeout: 15000 });
    await expect(userCaption(page, oldMobile)).toHaveCount(0);
    await expect(userCaption(mobile, oldMobile)).toHaveCount(0);

    const activeAfterResponse = await page.request.get("/api/v1/conversations/active");
    expect(activeAfterResponse.status()).toBe(200);
    const activeAfter = (await activeAfterResponse.json()) as { id: string };
    expect(activeAfter.id).not.toBe(activeBefore.id);

    const fresh = `새 대화 메시지 ${Date.now()}`;
    await sendAndWaitForTurn(page, fresh);
    for (const client of [page, mobile]) {
      await expect(userCaption(client, fresh)).toHaveCount(1, {
        timeout: 15000,
      });
      await expect(assistantCaption(client, "모의 응답입니다. 메시지를 받았어요.")).toHaveCount(1, {
        timeout: 15000,
      });
    }
  } finally {
    await phone.close();
  }
});
