import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import {
  apiRequest,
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

function seoulToday(): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const year = parts.find((part) => part.type === "year")?.value ?? "";
  const month = parts.find((part) => part.type === "month")?.value ?? "";
  const day = parts.find((part) => part.type === "day")?.value ?? "";
  return `${year}-${month}-${day}`;
}

async function seedArchivedConversation(
  page: Page,
  text: string,
): Promise<void> {
  // The real server provisions the owner's active conversation on first read.
  const provisioned = await apiRequest<{ id: string }>(
    page,
    "/api/v1/conversations/active",
  );
  expect(provisioned.status).toBe(200);
  const turn = await apiRequest<{ id: string }>(page, "/api/v1/turns", {
    method: "POST",
    headers: { "Idempotency-Key": crypto.randomUUID() },
    body: { text, speech: false, mode: "normal" },
  });
  expect(turn.status, JSON.stringify(turn.body)).toBe(202);
  await expect
    .poll(
      async () => {
        const messages = await apiRequest<{
          items: Array<{ role: string; state: string; turn_id: string }>;
        }>(page, "/api/v1/messages?scope=all&after=0&limit=100");
        if (messages.status !== 200) return false;
        return messages.body.items.some(
          (item) =>
            item.role === "assistant" &&
            item.turn_id === turn.body.id &&
            item.state === "succeeded",
        );
      },
      { timeout: 30_000 },
    )
    .toBe(true);
  const active = await apiRequest<{ id: string }>(
    page,
    "/api/v1/conversations/active",
  );
  expect(active.status).toBe(200);
  const archived = await apiRequest(
    page,
    `/api/v1/conversations/${encodeURIComponent(active.body.id)}/archive`,
    { method: "POST" },
  );
  expect(archived.status).toBe(200);
}

test("PWA shell cache, stale eviction, WS/SSE reconnect replay, history search/reopen, and revoked reconnect rejection", async ({
  page,
  context,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await page.setViewportSize({ width: 1280, height: 800 });
    await prepareOwnerAndProvider(page, meta, {
      endpoint: scriptedProvider!.endpoint,
    });
    await seedArchivedConversation(page, "지난주 서버 백업 상태 알려줘");

    // Seed a stale cache from an older app version before the new SW activates.
    await page.evaluate(async () => {
      const stale = await caches.open("pda-shell-stale-legacy-v0");
      await stale.put("/stale-marker", new Response("old"));
    });
    await page.goto(`${meta.origin}/app`);
    await expect(page.getByRole("status")).toHaveText("정상", { timeout: 30_000 });

    // 1. Verify PWA manifest, Service Worker static-shell-only caching, and no-store on API.
    const manifestRes = await page.request.get(`${meta.origin}/manifest.webmanifest`);
    expect(manifestRes.status()).toBe(200);
    const manifest = (await manifestRes.json()) as {
      display: string;
      start_url: string;
      icons: unknown[];
    };
    expect(manifest.display).toBe("standalone");
    expect(manifest.start_url).toBe("/app");
    expect(manifest.icons.length).toBeGreaterThanOrEqual(2);

    const apiRes = await page.request.get(`${meta.origin}/api/v1/conversations`);
    expect(apiRes.status()).toBe(200);
    expect(apiRes.headers()["cache-control"]).toBe("no-store");

    // Wait for Service Worker to become active and control the page.
    await page.evaluate(async () => {
      await navigator.serviceWorker.ready;
    });
    await page.reload();
    await expect(page.getByRole("status")).toHaveText("정상", { timeout: 30_000 });

    const cachedUrls = await page.evaluate(async () => {
      const names = await caches.keys();
      const urls: string[] = [];
      for (const name of names) {
        const cache = await caches.open(name);
        const reqs = await cache.keys();
        for (const req of reqs) urls.push(new URL(req.url).pathname);
      }
      return { names, urls };
    });
    expect(cachedUrls.names.some((name) => name.startsWith("pda-shell-"))).toBe(true);
    expect(cachedUrls.urls.some((pathname) => pathname === "/" || pathname === "/index.html")).toBe(
      true,
    );
    // Sensitive API endpoints must NEVER be cached by the Service Worker.
    expect(cachedUrls.urls.some((pathname) => pathname.startsWith("/api/"))).toBe(false);

    // Stale cache from the previous version must be evicted on SW activation.
    expect(cachedUrls.names).not.toContain("pda-shell-stale-legacy-v0");

    // 2. Open PWA & Connection panel: verify WS active transport, unsupported install guidance, focus trap & focus restore.
    const pwaButton = page.getByRole("button", { name: "앱·연결" });
    await pwaButton.click();
    const dialog = page.getByRole("dialog", { name: "앱 설치 및 연결 상태" });
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText("설치 미지원 안내");
    await expect(dialog).toContainText("실시간 연결");
    await expect(page.getByRole("button", { name: "앱 상태 패널 닫기" })).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(page.getByRole("button", { name: "지금 재동기화" })).toBeFocused();
    await page.screenshot({ path: "test-results/pwa-status-panel.png", fullPage: true });
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(pwaButton).toBeFocused();

    // 3. Send message over WS, verify final reply, then drop network & recover without duplication.
    await page.getByLabel("메시지", { exact: true }).fill("PWA 재연결 테스트 메시지");
    await page.getByRole("button", { name: "전송", exact: true }).click();
    await expect(
      page.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true }),
    ).toBeVisible();
    await expect(page.locator("main.companion")).toHaveAttribute("data-reply-state", "final");
    await expect(page.getByLabel("메시지", { exact: true })).toHaveValue("");

    // Offline toggle: verify stale & disconnected state banner & offline static shell reload.
    await context.setOffline(true);
    await expect(page.getByRole("status")).toHaveText("오프라인");
    await expect(page.locator("main.companion")).toHaveAttribute("data-async-state", "stale");
    await expect(page.locator("main.companion")).toHaveAttribute("data-reply-state", "disconnected");

    // Reconnect online: cursor replay & REST catch-up must keep reply intact without duplication.
    await context.setOffline(false);
    await expect(page.getByRole("status")).toHaveText("정상", { timeout: 15000 });
    await expect(
      page.getByText("모의 응답입니다. 메시지를 받았어요.", { exact: true }),
    ).toHaveCount(1);

    // Switch transport to optional text SSE and verify streaming + cancellation state.
    await page.getByRole("button", { name: "앱·연결" }).click();
    const transportValue = dialog
      .locator(".pwa-kv dt", { hasText: "연결 방식" })
      .locator("xpath=following-sibling::dd[1]");
    await page.getByRole("button", { name: "텍스트 연결" }).click();
    await expect(transportValue).toHaveText("텍스트 연결", { timeout: 15_000 });
    await page.getByRole("button", { name: "앱 상태 패널 닫기" }).click();
    await expect(page.getByRole("status")).toHaveText("정상", { timeout: 15_000 });

    await page.getByLabel("메시지", { exact: true }).fill("/slow");
    await page.getByRole("button", { name: "전송", exact: true }).click();
    const sendButton = page.getByRole("button", { name: "전송", exact: true });
    await expect(page.getByLabel("메시지", { exact: true })).toHaveValue("/slow");
    await expect(sendButton).toBeDisabled();
    await expect(sendButton).toHaveAttribute("aria-busy", "true");
    await expect(sendButton.locator(".spinner")).toBeVisible();
    await expect(page.locator(".caption-text.partial")).toBeVisible({ timeout: 10000 });
    await expect(page.locator("main.companion")).toHaveAttribute("data-reply-state", "partial");
    await page.getByRole("button", { name: "응답 중지", exact: true }).click();
    await expect(page.getByText("응답이 중지되었습니다.", { exact: true })).toBeVisible();
    await expect(page.locator("main.companion")).toHaveAttribute("data-reply-state", "cancelled");
    await expect(page.getByLabel("메시지", { exact: true })).toHaveValue("/slow");
    await expect(sendButton).not.toHaveAttribute("aria-busy", "true");
    await expect(sendButton.locator(".spinner")).toHaveCount(0);
    await expect(sendButton).toBeEnabled();
    await expect(page.locator(".app-header")).toHaveCount(0);
    await expect(page.locator(".reply-state-pill")).toHaveCount(0);
    await expect(page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status")).toHaveText("정상");
    await page.getByRole("button", { name: "앱·연결" }).click();
    await expect(transportValue).toHaveText("텍스트 연결", { timeout: 15_000 });
    await page.getByRole("button", { name: "앱 상태 패널 닫기" }).click();

    // 4. Responsive Navigation to History, search, date filter, empty state, and persistent conversation reopen.
    // HistoryView must fetch conversations and messages once on open, not again on state updates.
    const historyFetches = { conversations: 0, messages: 0 };
    const recordHistoryRequest = (request: { method(): string; url(): string }) => {
      if (request.method() !== "GET") return;
      const url = new URL(request.url());
      if (url.pathname === "/api/v1/conversations") historyFetches.conversations += 1;
      // HistoryView searches all conversations; App background catch-up uses after=<cursor>.
      if (url.pathname === "/api/v1/messages" && url.searchParams.get("scope") === "all") {
        historyFetches.messages += 1;
      }
    };
    page.on("request", recordHistoryRequest);
    await page.getByRole("navigation", { name: "주 메뉴" }).getByRole("link", { name: "대화 이력" }).click();
    await expect(page.getByRole("heading", { name: "대화 이력" })).toBeVisible();
    await expect(page.locator(".history-page")).toHaveAttribute("data-async-state", "ready");
    await page.waitForTimeout(300);
    expect(historyFetches).toEqual({ conversations: 1, messages: 1 });
    await page.getByRole("button", { name: "새로고침", exact: true }).click();
    await expect
      .poll(() => historyFetches)
      .toEqual({ conversations: 2, messages: 2 });
    await expect(page.locator(".history-page")).toHaveAttribute("data-async-state", "ready");
    await page.waitForTimeout(300);
    expect(historyFetches).toEqual({ conversations: 2, messages: 2 });
    page.off("request", recordHistoryRequest);
    await expect(
      page.getByRole("region", { name: "메시지 기록" }).getByText("지난주 서버 백업 상태 알려줘"),
    ).toBeVisible();
    await expect(
      page.getByRole("region", { name: "메시지 기록" }).getByText("PWA 재연결 테스트 메시지"),
    ).toBeVisible();
    await page.screenshot({ path: "test-results/pwa-history-desktop.png", fullPage: true });

    // Keyword search
    await page.getByLabel("검색어", { exact: true }).fill("백업");
    await page.getByRole("button", { name: "검색", exact: true }).click();
    await expect(
      page.getByRole("region", { name: "메시지 기록" }).getByText("지난주 서버 백업 상태 알려줘"),
    ).toBeVisible();
    await expect(
      page.getByRole("region", { name: "메시지 기록" }).getByText("PWA 재연결 테스트 메시지"),
    ).toHaveCount(0);

    // Date range filter (today in the server timezone)
    const today = seoulToday();
    await page.getByRole("button", { name: "초기화", exact: true }).click();
    await page.getByLabel("시작 날짜", { exact: true }).fill(today);
    await page.getByLabel("종료 날짜", { exact: true }).fill(today);
    await page.getByRole("button", { name: "검색", exact: true }).click();
    await expect(
      page.getByRole("region", { name: "메시지 기록" }).getByText("지난주 서버 백업 상태 알려줘"),
    ).toBeVisible();

    // Empty state
    await page.getByLabel("검색어", { exact: true }).fill("존재하지않는키워드xyz");
    await page.getByRole("button", { name: "검색", exact: true }).click();
    await expect(page.locator(".history-page")).toHaveAttribute("data-async-state", "empty");
    await expect(page.getByText("조건에 맞는 대화 이력이 없습니다.")).toBeVisible();
    await page.getByRole("button", { name: "초기화", exact: true }).click();

    // Reopen archived persistent conversation & verify direct reload works.
    await page
      .locator(".conversation-card")
      .filter({ hasText: "지난주 서버 백업 상태 알려줘" })
      .getByRole("button", { name: "대화 다시 열기" })
      .click();
    await expect(page).toHaveURL(/\/app\/chat\//);
    await expect(page.getByText("보관된 영속 대화입니다.")).toBeVisible();
    await expect(
      page.getByText("지난주 백업은 정상 완료되었고 체크섬도 일치했습니다."),
    ).toBeVisible();
    await page.reload();
    await expect(
      page.getByText("지난주 백업은 정상 완료되었고 체크섬도 일치했습니다."),
    ).toBeVisible();

    // 5. Mobile responsive navigation + offline static shell reload + screenshots.
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: "test-results/pwa-history-mobile.png", fullPage: true });
    await page.getByRole("navigation", { name: "주 메뉴" }).getByRole("link", { name: "대화" }).click();
    await expect(page.getByRole("status")).toHaveText("정상", { timeout: 15000 });
    await page.screenshot({ path: "test-results/pwa-companion-mobile.png", fullPage: true });

    // Offline navigation reload: static shell loads offline from SW cache without cached API data.
    await context.setOffline(true);
    await page.reload();
    await expect(page.locator("#root")).toBeVisible();
    await expect(page.getByRole("alert")).toContainText("오프라인");
    await context.setOffline(false);
    await page.getByRole("button", { name: "다시 연결" }).click();
    await expect(page.getByRole("status")).toHaveText("정상", { timeout: 15000 });

    // 6. Async degraded & error states, plus keyboard skip-link focus.
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.route("**/api/v1/ops/diagnostics", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          mode: "degraded",
          database: "ok",
          redis_wakeup: "unavailable",
          worker: {
            status: "blocked",
            ready: false,
            readiness_state: "stale",
            heartbeat_age_seconds: 25,
          },
        }),
      }),
    );
    await page.reload();
    await expect(page.locator(".state-banner-degraded")).toBeVisible();
    await page.unroute("**/api/v1/ops/diagnostics");

    // Keyboard skip-link focus
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "본문으로 건너뛰기" })).toBeFocused();

    // Error state on history endpoint failure
    await page.route("**/api/v1/conversations**", (route) =>
      route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ code: "storage_unavailable", message: "대화 저장소에 연결할 수 없습니다." }),
      }),
    );
    await page.getByRole("navigation", { name: "주 메뉴" }).getByRole("link", { name: "대화 이력" }).click();
    await expect(page.locator(".history-page")).toHaveAttribute("data-async-state", "error");
    await expect(page.getByRole("button", { name: "다시 시도" })).toBeVisible();
    await page.unroute("**/api/v1/conversations**");

    // 7. Character settings tab and revoked session reconnect rejection.
    await page.getByRole("link", { name: "설정", exact: true }).click();
    await page.getByRole("link", { name: "캐릭터 · 음성", exact: true }).click();
    await expect(page.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible();
    await expect(page.getByRole("button", { name: "새 캐릭터 등록" })).toBeVisible();
    await page.getByRole("link", { name: "보안 · 인증", exact: true }).click();
    await page.getByRole("button", { name: "모든 기기에서 로그아웃" }).click();
    await expect(page.getByRole("button", { name: "Passkey로 로그인", exact: true })).toBeVisible();
    const deniedApi = await page.request.get(`${meta.origin}/api/v1/conversations`);
    expect(deniedApi.status()).toBe(401);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
