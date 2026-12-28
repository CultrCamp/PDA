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

function addIsoDays(isoDate: string, days: number): string {
  const [year, month, day] = isoDate.split("-").map(Number);
  const date = new Date(Date.UTC(year, month - 1, day));
  date.setUTCDate(date.getUTCDate() + days);
  const y = date.getUTCFullYear();
  const m = String(date.getUTCMonth() + 1).padStart(2, "0");
  const d = String(date.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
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
      try {
        await route.fulfill({ response });
      } catch (error) {
        // A navigation can abort an in-flight intercepted request.
        if (
          error instanceof Error &&
          error.message.includes("Route is already handled")
        ) {
          return;
        }
        throw error;
      }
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
    await expect(
      pageB
        .getByRole("alert")
        .filter({ hasText: "서버 시간대를 불러올 수 없습니다." }),
    ).toBeVisible({ timeout: 10_000 });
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

test("history date groups, period presets, date/keyword/character filters, and TTL use the server timezone", async ({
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

    const timezone = await apiRequest<{ timezone: string; version: number }>(
      pageA,
      "/api/v1/settings/timezone",
    );
    expect(timezone.status).toBe(200);
    expect(timezone.body.timezone).toBe(SERVER_ZONE);

    const activeConversation = await apiRequest<{
      id: string;
      persona_id: string;
      character_id?: string | null;
    }>(pageA, "/api/v1/conversations/active");
    expect(activeConversation.status).toBe(200);
    const legacyPersonaId = activeConversation.body.persona_id;

    const characterName = `시간대 캐릭터 ${Date.now()}-${crypto.randomUUID().slice(0, 8)}`;
    const characterCreated = await apiRequest<{
      id: string;
      name: string;
      persona_id: string;
    }>(pageA, "/api/v1/characters", {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: {
        name: characterName,
        model_id: "synthetic-chat",
        tone: "concise and kind",
        system_prompt: "",
        legacy_persona_id: legacyPersonaId,
      },
    });
    expect(
      characterCreated.status,
      JSON.stringify(characterCreated.body),
    ).toBe(201);
    const characterId = characterCreated.body.id;

    const mappedConversation = await apiRequest<{
      id: string;
      character_id?: string | null;
    }>(pageA, "/api/v1/conversations/active");
    expect(mappedConversation.status).toBe(200);
    expect(mappedConversation.body.character_id).toBe(characterId);

    const uniqueKeyword = `시간대검증-${Date.now()}-${crypto.randomUUID().slice(0, 8)}`;
    const userText = `${uniqueKeyword} 대화 이력 필터`;
    const turn = await apiRequest<{ id: string }>(pageA, "/api/v1/turns", {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: {
        text: userText,
        speech: false,
        mode: "normal",
      },
    });
    expect(turn.status, JSON.stringify(turn.body)).toBe(202);

    type HistoryMessage = {
      id: string;
      conversation_id?: string | null;
      turn_id: string;
      role: string;
      text: string;
      state: string;
      created_at: string;
    };
    let userMessage: HistoryMessage | undefined;
    await expect
      .poll(
        async () => {
          const page = await apiRequest<{ items: HistoryMessage[] }>(
            pageA,
            "/api/v1/messages?scope=all&after=0&limit=100",
          );
          if (page.status !== 200) return false;
          const user = page.body.items.find(
            (item) => item.role === "user" && item.text === userText,
          );
          const assistant = page.body.items.find(
            (item) =>
              item.role === "assistant" &&
              item.turn_id === turn.body.id &&
              item.state === "succeeded",
          );
          if (!user || !assistant) return false;
          userMessage = user;
          return true;
        },
        { timeout: 30_000 },
      )
      .toBe(true);
    if (!userMessage?.conversation_id) {
      throw new Error("persisted conversation is missing for the created turn");
    }
    const conversationId = userMessage.conversation_id;

    type HistoryConversation = {
      id: string;
      created_at: string;
      last_activity?: string | null;
      character_id?: string | null;
    };
    const conversationList = await apiRequest<{
      items: HistoryConversation[];
    }>(pageA, "/api/v1/conversations?limit=50");
    expect(conversationList.status).toBe(200);
    const conversation = conversationList.body.items.find(
      (item) => item.id === conversationId,
    );
    if (!conversation) {
      throw new Error("created conversation is missing from the history list");
    }
    expect(conversation.character_id).toBe(characterId);

    const retention = await apiRequest<{ retention_days: number }>(
      pageA,
      "/api/v1/settings/retention",
    );
    expect(retention.status).toBe(200);
    const retentionDays = retention.body.retention_days;
    expect(Number.isFinite(retentionDays)).toBe(true);

    const nowIso = new Date().toISOString();
    const seoulToday = isoDateInZone(nowIso, SERVER_ZONE);
    const browserZone =
      ["America/New_York", "Pacific/Honolulu", "Pacific/Kiritimati"].find(
        (zone) => isoDateInZone(nowIso, zone) !== seoulToday,
      ) ?? "America/New_York";
    expect(isoDateInZone(nowIso, browserZone)).not.toBe(seoulToday);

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

    const consoleErrors: string[] = [];
    const failedApiRequests: string[] = [];
    const messageApiRequests: URL[] = [];
    pageB.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });
    pageB.on("pageerror", (error) => {
      consoleErrors.push(error.message);
    });
    pageB.on("request", (request) => {
      if (request.method() !== "GET") return;
      const url = new URL(request.url());
      if (url.pathname === "/api/v1/messages") messageApiRequests.push(url);
    });
    pageB.on("response", (response) => {
      const url = new URL(response.url());
      if (url.pathname.startsWith("/api/") && response.status() >= 400) {
        failedApiRequests.push(
          `${response.status()} ${response.request().method()} ${url.pathname}${url.search}`,
        );
      }
    });
    pageB.on("requestfailed", (request) => {
      const url = new URL(request.url());
      if (url.pathname.startsWith("/api/")) {
        failedApiRequests.push(
          `failed ${request.method()} ${url.pathname}${url.search} ${request.failure()?.errorText ?? ""}`,
        );
      }
    });

    await pageB.goto(`${meta.origin}/app/history`);
    await expect(
      pageB.getByRole("heading", { name: "대화 이력", exact: true }),
    ).toBeVisible({ timeout: 30_000 });
    await expect(pageB.locator(".history-page")).toHaveAttribute(
      "data-async-state",
      "ready",
      { timeout: 30_000 },
    );
    // Let the initial diagnostics fetch settle backendMode; it changes the
    // history load key and reloads once before user-driven filters begin.
    await pageB.waitForLoadState("networkidle");

    const conversationSection = pageB.locator(
      'section.history-section[aria-label="영속 대화 목록"]',
    );
    const messageSection = pageB.locator(
      'section.history-section[aria-label="메시지 기록"]',
    );
    const messageCard = conversationSection
      .locator(".conversation-card")
      .filter({ hasText: uniqueKeyword });
    await expect(messageCard).toBeVisible();
    await expect(
      conversationSection
        .locator(".history-date-group")
        .filter({ hasText: uniqueKeyword })
        .locator(".history-date-heading"),
    ).toHaveText("오늘");
    const messageGroup = messageSection
      .locator(".history-date-group")
      .filter({ hasText: uniqueKeyword });
    await expect(messageGroup).toBeVisible();
    await expect(messageGroup.locator(".history-date-heading")).toHaveText(
      "오늘",
    );

    const timezoneLabel = pageB.locator(".history-filters p.provider-meta");
    await expect(timezoneLabel).toHaveText("Asia/Seoul (UTC+9) 기준");
    await expect(timezoneLabel).not.toContainText("사용자 현지 날짜");
    await expect(pageB.locator(".history-page")).not.toContainText(
      "사용자 현지 날짜",
    );

    const convBase = conversation.last_activity ?? conversation.created_at;
    const expiryInstantMs =
      Date.parse(convBase) + retentionDays * 86_400_000;
    const expectedExpiry = isoDateInZone(
      new Date(expiryInstantMs).toISOString(),
      SERVER_ZONE,
    );
    const expectedRemaining = Math.max(
      0,
      Math.ceil((expiryInstantMs - Date.now()) / 86_400_000),
    );
    const ttlPanel = pageB.locator(".history-ttl");
    await expect(ttlPanel).toContainText(`원문 만료 ${expectedExpiry}`);
    await expect(ttlPanel).toContainText(`(D-${expectedRemaining})`);

    const fromInput = pageB.locator("#history-from");
    const toInput = pageB.locator("#history-to");
    const presetGroup = pageB.getByRole("group", { name: "기간 프리셋" });
    const searchButton = pageB
      .locator(".history-filters")
      .getByRole("button", { name: "검색", exact: true });
    const waitForMessageResponse = (predicate: (url: URL) => boolean) =>
      pageB.waitForResponse((response) => {
        if (response.request().method() !== "GET") return false;
        const url = new URL(response.url());
        return url.pathname === "/api/v1/messages" && predicate(url);
      });

    const todayFor7d = isoDateInZone(new Date().toISOString(), SERVER_ZONE);
    const expected7dFrom = addIsoDays(todayFor7d, -6);
    const response7dPromise = waitForMessageResponse(
      (url) =>
        url.searchParams.get("from_date") === expected7dFrom &&
        url.searchParams.get("to_date") === todayFor7d,
    );
    await presetGroup.getByRole("button", { name: "7일", exact: true }).click();
    const response7d = await response7dPromise;
    expect(response7d.status()).toBe(200);
    await response7d.finished();
    const request7dUrl = new URL(response7d.url());
    expect(request7dUrl.searchParams.get("from_date")).toBe(expected7dFrom);
    expect(request7dUrl.searchParams.get("to_date")).toBe(todayFor7d);
    expect(request7dUrl.searchParams.has("from")).toBe(false);
    expect(request7dUrl.searchParams.has("to")).toBe(false);
    await expect(fromInput).toHaveValue(expected7dFrom);
    await expect(toInput).toHaveValue(todayFor7d);
    await expect(
      presetGroup.getByRole("button", { name: "7일", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(pageB.locator(".history-page")).toHaveAttribute(
      "data-async-state",
      "ready",
    );
    await expect(messageSection).toContainText(uniqueKeyword);

    const todayFor30d = isoDateInZone(new Date().toISOString(), SERVER_ZONE);
    const expected30dFrom = addIsoDays(todayFor30d, -29);
    const response30dPromise = waitForMessageResponse(
      (url) =>
        url.searchParams.get("from_date") === expected30dFrom &&
        url.searchParams.get("to_date") === todayFor30d,
    );
    await presetGroup
      .getByRole("button", { name: "30일", exact: true })
      .click();
    const response30d = await response30dPromise;
    expect(response30d.status()).toBe(200);
    await response30d.finished();
    const request30dUrl = new URL(response30d.url());
    expect(request30dUrl.searchParams.get("from_date")).toBe(expected30dFrom);
    expect(request30dUrl.searchParams.get("to_date")).toBe(todayFor30d);
    expect(request30dUrl.searchParams.has("from")).toBe(false);
    expect(request30dUrl.searchParams.has("to")).toBe(false);
    await expect(fromInput).toHaveValue(expected30dFrom);
    await expect(toInput).toHaveValue(todayFor30d);
    await expect(
      presetGroup.getByRole("button", { name: "30일", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(pageB.locator(".history-page")).toHaveAttribute(
      "data-async-state",
      "ready",
    );
    await expect(messageSection).toContainText(uniqueKeyword);

    const todayForFilter = isoDateInZone(new Date().toISOString(), SERVER_ZONE);
    const yesterdaySeoul = addIsoDays(todayForFilter, -1);
    await fromInput.fill(yesterdaySeoul);
    await toInput.fill(yesterdaySeoul);
    const yesterdayResponsePromise = waitForMessageResponse(
      (url) =>
        url.searchParams.get("from_date") === yesterdaySeoul &&
        url.searchParams.get("to_date") === yesterdaySeoul,
    );
    await searchButton.click();
    const yesterdayResponse = await yesterdayResponsePromise;
    expect(yesterdayResponse.status()).toBe(200);
    await yesterdayResponse.finished();
    await expect(pageB.locator(".history-page")).toHaveAttribute(
      "data-async-state",
      "empty",
    );
    await expect(messageSection).not.toContainText(uniqueKeyword);

    await fromInput.fill(todayForFilter);
    await toInput.fill(todayForFilter);
    const todayResponsePromise = waitForMessageResponse(
      (url) =>
        url.searchParams.get("from_date") === todayForFilter &&
        url.searchParams.get("to_date") === todayForFilter,
    );
    await searchButton.click();
    const todayResponse = await todayResponsePromise;
    expect(todayResponse.status()).toBe(200);
    await todayResponse.finished();
    await expect(pageB.locator(".history-page")).toHaveAttribute(
      "data-async-state",
      "ready",
    );
    await expect(messageSection).toContainText(uniqueKeyword);

    const characterSelect = pageB.locator("#history-character");
    await expect(
      characterSelect.locator(`option[value="${characterId}"]`),
    ).toHaveCount(1);
    await characterSelect.selectOption(characterId);
    await expect(characterSelect).toHaveValue(characterId);

    const queryInput = pageB.locator("#history-query");
    await queryInput.fill(uniqueKeyword);
    const matchingResponsePromise = waitForMessageResponse(
      (url) =>
        url.searchParams.get("q") === uniqueKeyword &&
        url.searchParams.get("from_date") === todayForFilter &&
        url.searchParams.get("to_date") === todayForFilter,
    );
    await searchButton.click();
    const matchingResponse = await matchingResponsePromise;
    expect(matchingResponse.status()).toBe(200);
    await matchingResponse.finished();
    const matchingUrl = new URL(matchingResponse.url());
    expect(matchingUrl.searchParams.get("q")).toBe(uniqueKeyword);
    expect(matchingUrl.searchParams.get("from_date")).toBe(todayForFilter);
    expect(matchingUrl.searchParams.get("to_date")).toBe(todayForFilter);
    expect(matchingUrl.searchParams.has("from")).toBe(false);
    expect(matchingUrl.searchParams.has("to")).toBe(false);
    await expect(pageB.locator(".history-page")).toHaveAttribute(
      "data-async-state",
      "ready",
    );
    await expect(messageSection).toContainText(uniqueKeyword);
    await expect(messageCard).toBeVisible();

    const nonMatchingKeyword = `없는키워드-${crypto.randomUUID().slice(0, 8)}`;
    await queryInput.fill(nonMatchingKeyword);
    const nonMatchingResponsePromise = waitForMessageResponse(
      (url) => url.searchParams.get("q") === nonMatchingKeyword,
    );
    await searchButton.click();
    const nonMatchingResponse = await nonMatchingResponsePromise;
    expect(nonMatchingResponse.status()).toBe(200);
    await nonMatchingResponse.finished();
    await expect(pageB.locator(".history-page")).toHaveAttribute(
      "data-async-state",
      "empty",
    );
    await expect(pageB.locator(".history-empty")).toBeVisible();
    await expect(messageSection).not.toContainText(uniqueKeyword);

    for (const url of messageApiRequests) {
      expect(url.searchParams.has("from")).toBe(false);
      expect(url.searchParams.has("to")).toBe(false);
    }
    expect(failedApiRequests).toEqual([]);
    expect(consoleErrors).toEqual([]);
  } finally {
    await contextB?.close();
    await contextA?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
