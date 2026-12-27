import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { BrowserContext, Page } from "@playwright/test";
import {
  apiRequest,
  freshContextFromSession,
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
  uploadAttachment,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

const TIMEZONE_SECTION = 'section[aria-label="서버 시간대"]';
const SERVER_ZONE = "Asia/Seoul";

function isoDateInZone(iso: string, timeZone: string): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date(iso));
  const year = parts.find((part) => part.type === "year")?.value ?? "";
  const month = parts.find((part) => part.type === "month")?.value ?? "";
  const day = parts.find((part) => part.type === "day")?.value ?? "";
  return `${year}-${month}-${day}`;
}

type FormatKind = "time" | "datetime" | "date";

async function formatInPage(
  page: Page,
  iso: string,
  timeZone: string,
  kind: FormatKind,
): Promise<string> {
  return page.evaluate(
    ({ iso: isoValue, timeZone: zone, kind: formatKind }) => {
      const date = new Date(isoValue);
      if (formatKind === "time") {
        return new Intl.DateTimeFormat("ko-KR", {
          hour: "2-digit",
          minute: "2-digit",
          timeZone: zone,
        }).format(date);
      }
      if (formatKind === "datetime") {
        return new Intl.DateTimeFormat("ko-KR", {
          dateStyle: "medium",
          timeStyle: "short",
          timeZone: zone,
        }).format(date);
      }
      const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: zone,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).formatToParts(date);
      const year = parts.find((part) => part.type === "year")?.value ?? "";
      const month = parts.find((part) => part.type === "month")?.value ?? "";
      const day = parts.find((part) => part.type === "day")?.value ?? "";
      return `${year}-${month}-${day}`;
    },
    { iso, timeZone, kind },
  );
}

async function expectedInZones(
  page: Page,
  iso: string,
  browserZone: string,
  kind: FormatKind,
): Promise<{ server: string; browser: string }> {
  const server = await formatInPage(page, iso, SERVER_ZONE, kind);
  const browser = await formatInPage(page, iso, browserZone, kind);
  expect(server).not.toBe(browser);
  return { server, browser };
}

async function openServerSettings(
  page: Page,
  meta: RealServerMeta,
): Promise<void> {
  await page.goto(`${meta.origin}/settings/server`);
  await expect(
    page.getByRole("heading", { name: "DB/Redis 연결 설정", exact: true }),
  ).toBeVisible({ timeout: 30_000 });
  await expect(page.locator(TIMEZONE_SECTION)).toContainText(
    "현재 시간대: Asia/Seoul (UTC+9)",
    { timeout: 30_000 },
  );
}

test("server timezone can be searched, saved, kept across SPA navigation, and persisted after reload", async ({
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
      viewport: { width: 1280, height: 900 },
    });
    const page = await context.newPage();
    await prepareOwnerAndProvider(page, meta);
    await openServerSettings(page, meta);

    const section = page.locator(TIMEZONE_SECTION);
    const input = section.locator("#server-timezone");
    const saveButton = section.locator('button[type="submit"]');

    const before = await apiRequest<{ timezone: string; version: number }>(
      page,
      "/api/v1/settings/timezone",
    );
    expect(before.status).toBe(200);
    expect(before.body.timezone).toBe("Asia/Seoul");

    await input.fill("Asia/Kolkata");
    await section
      .getByRole("option", { name: "Asia/Kolkata", exact: true })
      .click();
    await expect(input).toHaveValue("Asia/Kolkata");
    await saveButton.click();

    await expect(section).toContainText(
      "현재 시간대: Asia/Kolkata (UTC+5:30)",
      { timeout: 20_000 },
    );
    await expect(
      section.getByRole("status").filter({ hasText: "저장됨" }),
    ).toBeVisible();

    const saved = await apiRequest<{ timezone: string; version: number }>(
      page,
      "/api/v1/settings/timezone",
    );
    expect(saved.status).toBe(200);
    expect(saved.body.timezone).toBe("Asia/Kolkata");
    expect(saved.body.version).toBeGreaterThan(before.body.version);

    await page.locator('.app-sidebar a[href="/app"]').click();
    await expect(page).toHaveURL(`${meta.origin}/app`);
    await page
      .locator('.app-sidebar a[href="/settings/character"]')
      .click();
    await expect(page).toHaveURL(`${meta.origin}/settings/character`);
    await page
      .locator('.settings-subnav a[href="/settings/server"]')
      .click();
    await expect(page).toHaveURL(`${meta.origin}/settings/server`);
    await expect(section).toContainText(
      "현재 시간대: Asia/Kolkata (UTC+5:30)",
    );

    await page.reload();
    await expect(section).toContainText(
      "현재 시간대: Asia/Kolkata (UTC+5:30)",
      { timeout: 30_000 },
    );
  } finally {
    await context?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("invalid timezone, concurrent updates, and reload recovery keep server state consistent", async ({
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
      viewport: { width: 1280, height: 900 },
    });
    const page = await context.newPage();
    await prepareOwnerAndProvider(page, meta);
    await openServerSettings(page, meta);

    const section = page.locator(TIMEZONE_SECTION);
    const input = section.locator("#server-timezone");
    const saveButton = section.locator('button[type="submit"]');

    const initial = await apiRequest<{ timezone: string; version: number }>(
      page,
      "/api/v1/settings/timezone",
    );
    expect(initial.status).toBe(200);
    expect(initial.body.timezone).toBe("Asia/Seoul");

    await input.fill("Mars/Phobos");
    await input.press("Escape");
    await saveButton.click();
    await expect(
      section
        .getByRole("alert")
        .filter({ hasText: "유효한 IANA 시간대를 입력해 주세요." }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(input).toHaveValue("Mars/Phobos");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(section).toContainText("현재 시간대: Asia/Seoul (UTC+9)");

    await input.fill("");
    await input.press("Escape");
    await saveButton.click();
    await expect(
      section
        .getByRole("alert")
        .filter({ hasText: "유효한 IANA 시간대를 입력해 주세요." }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(input).toHaveValue("");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(section).toContainText("현재 시간대: Asia/Seoul (UTC+9)");

    const concurrent = await apiRequest<{ timezone: string; version: number }>(
      page,
      "/api/v1/settings/timezone",
      {
        method: "PUT",
        body: {
          timezone: "Asia/Dubai",
          expected_version: initial.body.version,
        },
      },
    );
    expect(concurrent.status).toBe(200);
    expect(concurrent.body.timezone).toBe("Asia/Dubai");

    await input.fill("Asia/Tokyo");
    await input.press("Escape");
    await saveButton.click();
    await expect(
      section
        .getByRole("alert")
        .filter({
          hasText: "서버 시간대가 변경되었습니다. 최신 값을 확인해 주세요.",
        }),
    ).toBeVisible({ timeout: 20_000 });
    await expect(section).toContainText("현재 시간대: Asia/Seoul (UTC+9)");
    await expect(input).toHaveValue("Asia/Tokyo");

    await section
      .getByRole("button", { name: "최신 값 불러오기", exact: true })
      .click();
    await expect(section).toContainText("현재 시간대: Asia/Dubai (UTC+4)", {
      timeout: 20_000,
    });
    await expect(input).toHaveValue("Asia/Dubai");
    await expect(
      section
        .getByRole("alert")
        .filter({
          hasText: "서버 시간대가 변경되었습니다. 최신 값을 확인해 주세요.",
        }),
    ).toHaveCount(0);
  } finally {
    await context?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("web screens render server timezone timestamps on a browser with a different timezone", async ({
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

    const memoryContent = `시간대 기억 ${Date.now()}-${crypto.randomUUID().slice(0, 8)}`;
    const memoryCreated = await apiRequest<{
      id: string;
      sources: Array<{ source_time?: string | null }>;
    }>(pageA, "/api/v1/memories", {
      method: "POST",
      body: {
        type: "semantic",
        area: "personal",
        layer: "long_term",
        scope_kind: "owner_shared",
        content: memoryContent,
        fact_kind: "explicit",
      },
    });
    expect(memoryCreated.status, JSON.stringify(memoryCreated.body)).toBe(201);
    const memoryId = memoryCreated.body.id;
    const memorySourceTime = memoryCreated.body.sources[0]?.source_time;
    if (!memorySourceTime) {
      throw new Error("memory source_time is missing");
    }
    const memoryHistory = await apiRequest<{
      items: Array<{ created_at: string }>;
    }>(pageA, `/api/v1/memories/${encodeURIComponent(memoryId)}/history`);
    expect(memoryHistory.status).toBe(200);
    const memoryRevisionTime = memoryHistory.body.items[0]?.created_at;
    if (!memoryRevisionTime) {
      throw new Error("memory revision created_at is missing");
    }

    const knowledgeTitle = `시간대 지식 ${Date.now()}-${crypto.randomUUID().slice(0, 8)}`;
    const fixedSourceTime = "2026-06-15T18:30:00Z";
    const fixedExpiresAt = "2027-01-23T02:00:00Z";
    const documentCreated = await apiRequest<{
      document: {
        id: string;
        updated_at: string;
        source_time: string | null;
        expires_at: string | null;
      };
    }>(pageA, "/api/v1/knowledge/documents", {
      method: "POST",
      body: {
        title: knowledgeTitle,
        body: `시간대 검증 문서 본문 ${crypto.randomUUID()}`,
        citation: "시간대 검증",
        area: "knowledge",
        scope_kind: "owner_shared",
        source_time: fixedSourceTime,
        expires_at: fixedExpiresAt,
      },
    });
    expect(
      documentCreated.status,
      JSON.stringify(documentCreated.body),
    ).toBe(201);
    const documentId = documentCreated.body.document.id;
    const documentUpdatedAt = documentCreated.body.document.updated_at;
    const documentSourceTime = documentCreated.body.document.source_time;
    const documentExpiresAt = documentCreated.body.document.expires_at;
    if (!documentSourceTime || !documentExpiresAt) {
      throw new Error("knowledge document timestamps are missing");
    }

    const notificationSummary = `시간대 알림 ${Date.now()}-${crypto.randomUUID().slice(0, 8)}`;
    const notificationCreated = await apiRequest<{
      notification: { id: string };
    }>(pageA, "/api/v1/notifications/test", {
      method: "POST",
      body: {
        severity: "NORMAL",
        summary: notificationSummary,
        deep_link: "/app/inbox",
      },
    });
    expect(
      notificationCreated.status,
      JSON.stringify(notificationCreated.body),
    ).toBe(201);
    const notificationId = notificationCreated.body.notification.id;
    const notificationDetail = await apiRequest<{
      notification: { created_at: string };
      deliveries: Array<{ sent_at?: string | null }>;
    }>(pageA, `/api/v1/notifications/${encodeURIComponent(notificationId)}`);
    expect(notificationDetail.status).toBe(200);
    const notificationCreatedAt =
      notificationDetail.body.notification.created_at;
    const deliverySentAt =
      notificationDetail.body.deliveries.find(
        (delivery) => delivery.sent_at,
      )?.sent_at ?? null;

    const attachmentFilename = `timezone-${Date.now()}.txt`;
    const attachmentContent = `시간대 첨부 ${Date.now()}\n`;
    const uploaded = await uploadAttachment<{ id: string }>(pageA, {
      filename: attachmentFilename,
      content: attachmentContent,
      contentType: "text/plain",
      persist: true,
    });
    expect(uploaded.status, JSON.stringify(uploaded.body)).toBe(201);
    const attachmentId = uploaded.body.id;

    const userText = `시간대 대화 ${Date.now()}-${crypto.randomUUID().slice(0, 8)}`;
    const turn = await apiRequest<{ id: string }>(pageA, "/api/v1/turns", {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: {
        text: userText,
        speech: false,
        mode: "normal",
        attachment_ids: [attachmentId],
      },
    });
    expect(turn.status, JSON.stringify(turn.body)).toBe(202);

    type MessageView = {
      id: string;
      role: string;
      text: string;
      created_at: string;
      attachments?: Array<{
        id: string;
        expires_at?: string | null;
      }>;
    };
    let messageCreatedAt = "";
    let attachmentExpiresAt = "";
    await expect
      .poll(
        async () => {
          const page = await apiRequest<{ items: MessageView[] }>(
            pageA,
            "/api/v1/messages?after=0",
          );
          if (page.status !== 200) return false;
          const message = page.body.items.find(
            (item) =>
              item.role === "user" &&
              item.text === userText &&
              item.attachments?.some(
                (attachment) => attachment.id === attachmentId,
              ),
          );
          if (!message) return false;
          const attachment = message.attachments?.[0];
          if (!attachment?.expires_at) return false;
          messageCreatedAt = message.created_at;
          attachmentExpiresAt = attachment.expires_at;
          return true;
        },
        { timeout: 20_000 },
      )
      .toBe(true);

    const seoulExpiryDate = isoDateInZone(attachmentExpiresAt, SERVER_ZONE);
    const browserZone =
      ["America/New_York", "Pacific/Honolulu", "Pacific/Kiritimati"].find(
        (zone) => isoDateInZone(attachmentExpiresAt, zone) !== seoulExpiryDate,
      ) ?? "America/New_York";
    if (isoDateInZone(attachmentExpiresAt, browserZone) === seoulExpiryDate) {
      expect(
        await formatInPage(pageA, attachmentExpiresAt, browserZone, "time"),
      ).not.toBe(
        await formatInPage(pageA, attachmentExpiresAt, SERVER_ZONE, "time"),
      );
    }

    contextB = await freshContextFromSession(browser, contextA, {
      ignoreHTTPSErrors: true,
      timezoneId: browserZone,
      viewport: { width: 1280, height: 800 },
    });
    const pageB = await contextB.newPage();
    expect(
      await pageB.evaluate(
        () => Intl.DateTimeFormat().resolvedOptions().timeZone,
      ),
    ).toBe(browserZone);

    await pageB.goto(`${meta.origin}/app`);
    await expect(
      pageB.locator(".chat-message-user .user-caption-text"),
    ).toHaveText(userText, { timeout: 20_000 });
    const chatTime = await expectedInZones(
      pageB,
      messageCreatedAt,
      browserZone,
      "time",
    );
    const chatTimeLocator = pageB.locator(
      ".chat-message-user .chat-message-time",
    );
    await expect(chatTimeLocator).toHaveText(chatTime.server);
    await expect(chatTimeLocator).not.toHaveText(chatTime.browser);

    const expiryDate = await expectedInZones(
      pageB,
      attachmentExpiresAt,
      browserZone,
      "date",
    );
    const attachmentChip = pageB
      .locator(".user-attachments .attachment-chip")
      .first();
    await expect(attachmentChip).toBeVisible();
    await expect(attachmentChip).toContainText(`만료 ${expiryDate.server}`);
    await expect(attachmentChip).not.toContainText(expiryDate.browser);

    const notificationsListMatcher = (url: URL) =>
      url.pathname === "/api/v1/notifications";
    let holdNextList = false;
    const heldList = { release: null as (() => void) | null };
    let heldListGate: Promise<void> = Promise.resolve();
    let syncInstant = 0;
    await pageB.route(notificationsListMatcher, async (route) => {
      if (route.request().method() !== "GET") {
        await route.continue();
        return;
      }
      if (holdNextList) {
        holdNextList = false;
        await Promise.race([
          heldListGate,
          new Promise<void>((resolve) => setTimeout(resolve, 10_000)),
        ]);
        await route.continue();
        return;
      }
      const response = await route.fetch();
      if (syncInstant === 0) {
        const seconds = new Date().getSeconds();
        if (seconds >= 50) {
          await new Promise((resolve) =>
            setTimeout(resolve, (60 - seconds + 1) * 1000),
          );
        }
      }
      syncInstant = Date.now();
      await route.fulfill({ response });
    });

    await pageB.goto(`${meta.origin}/app/inbox`);
    const inboxItem = pageB
      .locator(".inbox-item")
      .filter({ hasText: notificationSummary });
    await expect(inboxItem).toBeVisible({ timeout: 20_000 });
    const listMeta = inboxItem.locator(".inbox-item-head .inbox-meta");
    const inboxListTime = await expectedInZones(
      pageB,
      notificationCreatedAt,
      browserZone,
      "time",
    );
    await expect(listMeta).toHaveText(inboxListTime.server);
    await expect(listMeta).not.toHaveText(inboxListTime.browser);

    heldListGate = new Promise<void>((resolve) => {
      heldList.release = resolve;
    });
    holdNextList = true;
    await pageB
      .locator(".inbox-top-bar")
      .getByRole("button", { name: "새로고침", exact: true })
      .click();
    const syncBanner = pageB
      .locator(".state-banner")
      .filter({ hasText: "마지막 동기화:" });
    await expect(syncBanner).toBeVisible({ timeout: 10_000 });
    expect(syncInstant).toBeGreaterThan(0);
    const syncTime = await expectedInZones(
      pageB,
      new Date(syncInstant).toISOString(),
      browserZone,
      "time",
    );
    const bannerText = await syncBanner.innerText();
    expect(bannerText).toContain(`마지막 동기화: ${syncTime.server}`);
    expect(bannerText).not.toContain(syncTime.browser);
    heldList.release?.();
    heldList.release = null;
    await expect(syncBanner).toHaveCount(0, { timeout: 10_000 });
    await pageB.unroute(notificationsListMatcher);

    await inboxItem.locator(".inbox-item-open").click();
    await expect(pageB.locator(".inbox-detail h3")).toHaveText(
      notificationSummary,
      { timeout: 20_000 },
    );
    const createdDate = await expectedInZones(
      pageB,
      notificationCreatedAt,
      browserZone,
      "datetime",
    );
    const createdDd = pageB
      .locator(".inbox-detail-side dl dt", { hasText: /^생성$/ })
      .locator("xpath=following-sibling::dd[1]");
    await expect(createdDd).toHaveText(createdDate.server);
    await expect(createdDd).not.toHaveText(createdDate.browser);
    if (deliverySentAt) {
      const sentDate = await expectedInZones(
        pageB,
        deliverySentAt,
        browserZone,
        "datetime",
      );
      const deliveries = pageB.locator(".inbox-deliveries");
      await expect(deliveries).toContainText(sentDate.server);
      await expect(deliveries).not.toContainText(sentDate.browser);
    }

    await pageB.goto(`${meta.origin}/app/memories`);
    const memoryButton = pageB
      .locator(".memory-item-button")
      .filter({ hasText: memoryContent });
    await expect(memoryButton).toBeVisible({ timeout: 20_000 });
    await memoryButton.click();
    const sourceTimeText = await expectedInZones(
      pageB,
      memorySourceTime,
      browserZone,
      "datetime",
    );
    const revisionTimeText = await expectedInZones(
      pageB,
      memoryRevisionTime,
      browserZone,
      "datetime",
    );
    const sourceTimeLocator = pageB.locator(
      `ul[aria-label="기억 출처"] time[datetime="${memorySourceTime}"]`,
    );
    await expect(sourceTimeLocator).toHaveText(sourceTimeText.server);
    await expect(sourceTimeLocator).not.toHaveText(sourceTimeText.browser);
    const revisionTimeLocator = pageB
      .locator(".memory-detail h4", { hasText: "수정 이력" })
      .locator("xpath=following-sibling::ul[1]")
      .locator(`time[datetime="${memoryRevisionTime}"]`);
    await expect(revisionTimeLocator).toHaveText(revisionTimeText.server);
    await expect(revisionTimeLocator).not.toHaveText(revisionTimeText.browser);

    await pageB.goto(`${meta.origin}/app/knowledge`);
    const documentOption = pageB.locator(`option[value="${documentId}"]`);
    await expect(documentOption).toHaveCount(1, { timeout: 20_000 });
    const updatedAt = await expectedInZones(
      pageB,
      documentUpdatedAt,
      browserZone,
      "datetime",
    );
    await expect(documentOption).toContainText(updatedAt.server);
    await expect(documentOption).not.toContainText(updatedAt.browser);

    await pageB.getByLabel("검색어").fill(knowledgeTitle);
    await pageB.getByRole("button", { name: "검색", exact: true }).click();
    const hit = pageB
      .locator(".knowledge-hit")
      .filter({
        has: pageB.getByRole("heading", {
          name: knowledgeTitle,
          exact: true,
        }),
      });
    await expect(hit).toBeVisible({ timeout: 20_000 });
    const expiresText = await expectedInZones(
      pageB,
      documentExpiresAt,
      browserZone,
      "datetime",
    );
    const expiresTime = hit.locator(`time[datetime="${documentExpiresAt}"]`);
    await expect(expiresTime).toHaveText(expiresText.server);
    await expect(expiresTime).not.toHaveText(expiresText.browser);
    const sourceText = await expectedInZones(
      pageB,
      documentSourceTime,
      browserZone,
      "datetime",
    );
    const hitSourceTime = hit.locator(
      `time[datetime="${documentSourceTime}"]`,
    );
    await expect(hitSourceTime).toHaveText(sourceText.server);
    await expect(hitSourceTime).not.toHaveText(sourceText.browser);

    const timezoneMatcher = (url: URL) =>
      url.pathname === "/api/v1/settings/timezone";
    await pageB.route(timezoneMatcher, async (route) => {
      await route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({
          code: "timezone_unavailable",
          message: "서버 시간대를 불러올 수 없습니다.",
        }),
      });
    });
    const failedTimezone = pageB.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === "/api/v1/settings/timezone" &&
        response.status() === 503,
    );
    await pageB.goto(`${meta.origin}/app/inbox`);
    await failedTimezone;
    await pageB.evaluate(
      () => new Promise<void>((resolve) => setTimeout(resolve, 150)),
    );
    const fallbackItem = pageB
      .locator(".inbox-item")
      .filter({ hasText: notificationSummary });
    await expect(fallbackItem).toBeVisible({ timeout: 20_000 });
    const fallbackMeta = fallbackItem.locator(".inbox-item-head .inbox-meta");
    await expect(fallbackMeta).toHaveText("-");
    await expect(fallbackMeta).not.toHaveText(inboxListTime.browser);
    await pageB.unroute(timezoneMatcher);
  } finally {
    await contextB?.close();
    await contextA?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
