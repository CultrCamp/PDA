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
    await expect(page.getByRole("status")).toHaveText("연결됨");
    await Promise.all([send(page, "PC 메시지"), send(mobile, "모바일 메시지")]);

    for (const client of [page, mobile]) {
      await expect(client.getByText("PC 메시지", { exact: true })).toBeVisible();
      await expect(client.getByText("모바일 메시지", { exact: true })).toBeVisible();
      await expect(client.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true })).toHaveCount(2);
    }

    await send(mobile, "/fail");
    await expect(page.getByText("응답을 작성하지 못했습니다. 다시 메시지를 보내 주세요.")).toBeVisible();
    await expect(mobile.getByText("응답을 작성하지 못했습니다. 다시 메시지를 보내 주세요.")).toBeVisible();

    await send(page, "/slow");
    await expect(mobile.getByText("응답 작성 중")).toBeVisible();
    await mobile.getByRole("button", { name: "응답 중지" }).click();
    await expect(page.getByText("응답이 중지되었습니다.")).toBeVisible();

    await mobile.reload();
    await expect(mobile.getByText("응답이 중지되었습니다.")).toBeVisible();
    await expect(mobile.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true })).toHaveCount(2);
  } finally {
    await phone.close();
  }
});

async function send(page: Page, text: string) {
  await page.getByRole("textbox", { name: "메시지" }).fill(text);
  await page.getByRole("button", { name: "보내기" }).click();
}
