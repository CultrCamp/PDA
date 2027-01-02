import type { ChildProcess } from "node:child_process";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import type { BrowserContext, Page } from "@playwright/test";
import {
  apiRequest,
  freshContextFromSession,
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

const LOCALE_SECTION = "section:has(#server-locale)";
const SERVER_LOCALE_ENDPOINT = "/api/v1/settings/locale";
const EVIDENCE_DIR = process.env.PDA_I18N_EVIDENCE_DIR;

type LocaleCode = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

type LocaleExpectation = {
  readonly code: LocaleCode;
  readonly localeTitle: string;
  readonly localeSelectLabel: string;
  readonly currentLocale: string;
  readonly saved: string;
  readonly connectionTitle: string;
  readonly timezoneTitle: string;
  readonly settingsTitle: string;
  readonly activeCharacter: string;
  readonly connectionStatus: string;
  readonly activeColorScheme: string;
  readonly groupCompanion: string;
  readonly navServer: string;
  readonly navHistory: string;
  readonly navInbox: string;
  readonly navMemory: string;
  readonly navKnowledge: string;
  readonly chatTitle: string;
  readonly composerLabel: string;
  readonly composerPlaceholder: string;
  readonly userCaption: string;
  readonly agentCaption: string;
  readonly historyTitle: string;
  readonly historySearchFormLabel: string;
  readonly historySearchQueryLabel: string;
  readonly historySearch: string;
  readonly inboxTitle: string;
  readonly inboxFilterLabel: string;
  readonly inboxFilterTitle: string;
  readonly inboxRefresh: string;
  readonly memoryTitle: string;
  readonly memoryRetentionTitle: string;
  readonly memoryEphemeralTitle: string;
  readonly knowledgeIndexAria: string;
  readonly knowledgeIndexTitle: string;
  readonly knowledgeSearchAria: string;
  readonly knowledgeSearchTitle: string;
  readonly knowledgeSearchQueryLabel: string;
  readonly knowledgeDocumentsAria: string;
  readonly knowledgeDocumentsTitle: string;
};

const LOCALE_ORDER: readonly LocaleCode[] = [
  "ko",
  "ja",
  "zh-CN",
  "zh-TW",
  "en",
];

const LOCALES: readonly LocaleExpectation[] = [
  {
    code: "ko",
    localeTitle: "UI 언어",
    localeSelectLabel: "표시 언어",
    currentLocale: "현재 언어: 한국어",
    saved: "저장됨",
    connectionTitle: "DB/Redis 연결 설정",
    timezoneTitle: "서버 시간대",
    settingsTitle: "설정",
    activeCharacter: "활성 캐릭터",
    connectionStatus: "연결 상태",
    activeColorScheme: "활성 컬러 스킴",
    groupCompanion: "컴패니언 & 화면",
    navServer: "서버 설정",
    navHistory: "대화 이력",
    navInbox: "인박스",
    navMemory: "기억",
    navKnowledge: "지식",
    chatTitle: "대화",
    composerLabel: "메시지",
    composerPlaceholder: "메시지를 입력하세요...",
    userCaption: "내 발화",
    agentCaption: "에이전트 응답",
    historyTitle: "대화 이력",
    historySearchFormLabel: "이력 검색 및 기간 필터",
    historySearchQueryLabel: "검색어",
    historySearch: "검색",
    inboxTitle: "인박스",
    inboxFilterLabel: "알림 필터",
    inboxFilterTitle: "필터",
    inboxRefresh: "새로고침",
    memoryTitle: "기억",
    memoryRetentionTitle: "원문 보존 기간",
    memoryEphemeralTitle: "임시 대화 설정",
    knowledgeIndexAria: "색인 상태",
    knowledgeIndexTitle: "지식 색인",
    knowledgeSearchAria: "지식 검색",
    knowledgeSearchTitle: "지식 검색",
    knowledgeSearchQueryLabel: "검색어",
    knowledgeDocumentsAria: "문서 관리",
    knowledgeDocumentsTitle: "문서 관리",
  },
  {
    code: "ja",
    localeTitle: "UI 言語",
    localeSelectLabel: "表示言語",
    currentLocale: "現在の言語: 日本語",
    saved: "保存しました",
    connectionTitle: "DB/Redis 接続設定",
    timezoneTitle: "サーバーのタイムゾーン",
    settingsTitle: "設定",
    activeCharacter: "有効なキャラクター",
    connectionStatus: "接続状態",
    activeColorScheme: "有効なカラースキーム",
    groupCompanion: "コンパニオン & 画面",
    navServer: "サーバー設定",
    navHistory: "会話履歴",
    navInbox: "受信トレイ",
    navMemory: "記憶",
    navKnowledge: "知識",
    chatTitle: "チャット",
    composerLabel: "メッセージ",
    composerPlaceholder: "メッセージを入力してください...",
    userCaption: "自分の発話",
    agentCaption: "エージェントの応答",
    historyTitle: "会話履歴",
    historySearchFormLabel: "履歴の検索と期間フィルター",
    historySearchQueryLabel: "検索語",
    historySearch: "検索",
    inboxTitle: "受信トレイ",
    inboxFilterLabel: "通知フィルター",
    inboxFilterTitle: "フィルター",
    inboxRefresh: "更新",
    memoryTitle: "記憶",
    memoryRetentionTitle: "原文の保持期間",
    memoryEphemeralTitle: "一時会話設定",
    knowledgeIndexAria: "インデックス状態",
    knowledgeIndexTitle: "知識インデックス",
    knowledgeSearchAria: "知識の検索",
    knowledgeSearchTitle: "知識の検索",
    knowledgeSearchQueryLabel: "検索語",
    knowledgeDocumentsAria: "文書管理",
    knowledgeDocumentsTitle: "文書管理",
  },
  {
    code: "zh-CN",
    localeTitle: "界面语言",
    localeSelectLabel: "显示语言",
    currentLocale: "当前语言：简体中文",
    saved: "已保存",
    connectionTitle: "DB/Redis 连接设置",
    timezoneTitle: "服务器时区",
    settingsTitle: "设置",
    activeCharacter: "当前角色",
    connectionStatus: "连接状态",
    activeColorScheme: "当前配色方案",
    groupCompanion: "伴侣 & 画面",
    navServer: "服务器设置",
    navHistory: "对话历史",
    navInbox: "收件箱",
    navMemory: "记忆",
    navKnowledge: "知识",
    chatTitle: "对话",
    composerLabel: "消息",
    composerPlaceholder: "请输入消息...",
    userCaption: "我的发言",
    agentCaption: "智能体回复",
    historyTitle: "对话历史",
    historySearchFormLabel: "历史搜索及日期筛选",
    historySearchQueryLabel: "搜索词",
    historySearch: "搜索",
    inboxTitle: "收件箱",
    inboxFilterLabel: "通知筛选",
    inboxFilterTitle: "筛选",
    inboxRefresh: "刷新",
    memoryTitle: "记忆",
    memoryRetentionTitle: "原文保留期限",
    memoryEphemeralTitle: "临时对话设置",
    knowledgeIndexAria: "索引状态",
    knowledgeIndexTitle: "知识索引",
    knowledgeSearchAria: "知识搜索",
    knowledgeSearchTitle: "知识搜索",
    knowledgeSearchQueryLabel: "搜索词",
    knowledgeDocumentsAria: "文档管理",
    knowledgeDocumentsTitle: "文档管理",
  },
  {
    code: "zh-TW",
    localeTitle: "介面語言",
    localeSelectLabel: "顯示語言",
    currentLocale: "目前語言：繁體中文",
    saved: "已儲存",
    connectionTitle: "DB/Redis 連線設定",
    timezoneTitle: "伺服器時區",
    settingsTitle: "設定",
    activeCharacter: "目前角色",
    connectionStatus: "連線狀態",
    activeColorScheme: "目前配色方案",
    groupCompanion: "夥伴 & 畫面",
    navServer: "伺服器設定",
    navHistory: "對話紀錄",
    navInbox: "收件匣",
    navMemory: "記憶",
    navKnowledge: "知識",
    chatTitle: "對話",
    composerLabel: "訊息",
    composerPlaceholder: "請輸入訊息...",
    userCaption: "我的發言",
    agentCaption: "代理回覆",
    historyTitle: "對話紀錄",
    historySearchFormLabel: "紀錄搜尋及日期篩選",
    historySearchQueryLabel: "搜尋字詞",
    historySearch: "搜尋",
    inboxTitle: "收件匣",
    inboxFilterLabel: "通知篩選",
    inboxFilterTitle: "篩選",
    inboxRefresh: "重新整理",
    memoryTitle: "記憶",
    memoryRetentionTitle: "原文保留期限",
    memoryEphemeralTitle: "臨時對話設定",
    knowledgeIndexAria: "索引狀態",
    knowledgeIndexTitle: "知識索引",
    knowledgeSearchAria: "知識搜尋",
    knowledgeSearchTitle: "知識搜尋",
    knowledgeSearchQueryLabel: "搜尋詞",
    knowledgeDocumentsAria: "文件管理",
    knowledgeDocumentsTitle: "文件管理",
  },
  {
    code: "en",
    localeTitle: "UI language",
    localeSelectLabel: "Display language",
    currentLocale: "Current language: English",
    saved: "Saved",
    connectionTitle: "DB/Redis connection settings",
    timezoneTitle: "Server timezone",
    settingsTitle: "Settings",
    activeCharacter: "Active character",
    connectionStatus: "Connection status",
    activeColorScheme: "Active color scheme",
    groupCompanion: "Companion & display",
    navServer: "Server settings",
    navHistory: "Conversation history",
    navInbox: "Inbox",
    navMemory: "Memory",
    navKnowledge: "Knowledge",
    chatTitle: "Chat",
    composerLabel: "Message",
    composerPlaceholder: "Type a message...",
    userCaption: "My message",
    agentCaption: "Agent reply",
    historyTitle: "Conversation history",
    historySearchFormLabel: "History search and date filters",
    historySearchQueryLabel: "Search term",
    historySearch: "Search",
    inboxTitle: "Inbox",
    inboxFilterLabel: "Notification filters",
    inboxFilterTitle: "Filters",
    inboxRefresh: "Refresh",
    memoryTitle: "Memories",
    memoryRetentionTitle: "Source retention period",
    memoryEphemeralTitle: "Ephemeral conversation settings",
    knowledgeIndexAria: "Index status",
    knowledgeIndexTitle: "Knowledge index",
    knowledgeSearchAria: "Knowledge search",
    knowledgeSearchTitle: "Knowledge search",
    knowledgeSearchQueryLabel: "Search query",
    knowledgeDocumentsAria: "Document management",
    knowledgeDocumentsTitle: "Document management",
  },
];

// Excluded from translation: native language names in the locale picker.
const NATIVE_LANGUAGE_NAMES: readonly { value: LocaleCode; label: string }[] = [
  { value: "ko", label: "한국어" },
  { value: "ja", label: "日本語" },
  { value: "zh-CN", label: "简体中文" },
  { value: "zh-TW", label: "繁體中文" },
  { value: "en", label: "English" },
];

type LocaleUpdateBody = {
  locale: string;
  version: number;
};

type MessageRow = {
  id: string;
  role: string;
  turn_id: string;
  text: string;
  state: string;
};

function expectationFor(code: LocaleCode): LocaleExpectation {
  const found = LOCALES.find((item) => item.code === code);
  if (!found) {
    throw new Error(`missing locale expectation: ${code}`);
  }
  return found;
}

async function captureEvidence(page: Page, filename: string): Promise<void> {
  if (!EVIDENCE_DIR) return;
  mkdirSync(EVIDENCE_DIR, { recursive: true });
  await page.screenshot({
    path: path.join(EVIDENCE_DIR, filename),
    fullPage: true,
  });
}

function collectErrors(page: Page, sink: string[]): void {
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    sink.push(`console: ${message.text()} @ ${message.location().url}`);
  });
  page.on("pageerror", (error) => {
    sink.push(`pageerror: ${error.message}`);
  });
}

/**
 * Expected baseline noise for a fresh owner without a configured character: the
 * app probes the active character and handles the 409 character_mapping_required
 * state (useActiveCharacter falls back to the shared scope). Any other console or
 * page error is unexpected.
 */
function isExpectedBaselineError(entry: string): boolean {
  return (
    entry.startsWith(
      "console: Failed to load resource: the server responded with a status of 409 (Conflict)",
    ) && entry.includes("/api/v1/characters/active")
  );
}

function unexpectedErrors(entries: readonly string[]): string[] {
  return entries.filter((entry) => !isExpectedBaselineError(entry));
}

async function selectLocale(
  page: Page,
  expectation: LocaleExpectation,
): Promise<LocaleUpdateBody> {
  const select = page.locator(LOCALE_SECTION).locator("#server-locale");
  const responsePromise = page.waitForResponse((response) => {
    if (response.request().method() !== "PUT") return false;
    return new URL(response.url()).pathname === SERVER_LOCALE_ENDPOINT;
  });
  await select.selectOption(expectation.code);
  const response = await responsePromise;
  expect(response.status()).toBe(200);
  const body = (await response.json()) as LocaleUpdateBody;
  expect(body.locale).toBe(expectation.code);
  await expect(
    page
      .locator(LOCALE_SECTION)
      .getByRole("status")
      .filter({ hasText: expectation.saved }),
  ).toBeVisible();
  return body;
}

async function expectServerSettings(
  page: Page,
  expectation: LocaleExpectation,
): Promise<void> {
  await expect(page.locator("html")).toHaveAttribute("lang", expectation.code);
  const section = page.locator(LOCALE_SECTION);
  await expect(section).toHaveAttribute("aria-label", expectation.localeTitle);
  await expect(
    section.getByRole("heading", { name: expectation.localeTitle, exact: true }),
  ).toBeVisible();
  await expect(
    section.getByLabel(expectation.localeSelectLabel, { exact: true }),
  ).toHaveValue(expectation.code);
  await expect(section).toContainText(expectation.currentLocale);
  await expect(
    page.getByRole("heading", {
      name: expectation.connectionTitle,
      exact: true,
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: expectation.timezoneTitle, exact: true }),
  ).toBeVisible();
  for (const native of NATIVE_LANGUAGE_NAMES) {
    await expect(
      section.locator(`#server-locale option[value="${native.value}"]`),
    ).toHaveText(native.label);
  }
  await expect(
    page.locator('.app-sidebar a[href="/app/history"] .nav-item-label'),
  ).toHaveText(expectation.navHistory);
  await expect(
    page.locator('.app-sidebar a[href="/app/inbox"] .nav-item-label'),
  ).toHaveText(expectation.navInbox);
  await expect(
    page.locator('.app-sidebar a[href="/app/memories"] .nav-item-label'),
  ).toHaveText(expectation.navMemory);
  await expect(
    page.locator('.app-sidebar a[href="/app/knowledge"] .nav-item-label'),
  ).toHaveText(expectation.navKnowledge);
}

async function expectSettingsHub(
  page: Page,
  expectation: LocaleExpectation,
): Promise<void> {
  await expect(page).toHaveURL(/\/settings$/);
  await expect(page.locator("html")).toHaveAttribute("lang", expectation.code);
  await expect(page.locator("h1.mobile-top-title")).toHaveText(
    expectation.settingsTitle,
  );
  const hub = page.locator(".settings-hub");
  await expect(
    hub.locator(`section[aria-label="${expectation.activeCharacter}"]`),
  ).toBeVisible();
  await expect(
    hub.locator(`section[aria-label="${expectation.connectionStatus}"]`),
  ).toBeVisible();
  await expect(
    hub.locator(`section[aria-label="${expectation.activeColorScheme}"]`),
  ).toBeVisible();
  await expect(
    hub.getByRole("heading", { name: expectation.groupCompanion, exact: true }),
  ).toBeVisible();
  await expect(
    hub.getByRole("link", { name: expectation.navServer, exact: true }),
  ).toBeVisible();
}

async function expectHistory(
  page: Page,
  expectation: LocaleExpectation,
  userText: string,
  assistantText: string,
): Promise<void> {
  await expect(page).toHaveURL(/\/app\/history$/);
  await expect(page.locator("html")).toHaveAttribute("lang", expectation.code);
  await expect(page.locator(".history-top-bar h1")).toHaveText(
    expectation.historyTitle,
  );
  await expect(
    page.locator(
      `form[aria-label="${expectation.historySearchFormLabel}"]`,
    ),
  ).toBeVisible();
  await expect(page.locator('label[for="history-query"]')).toHaveText(
    expectation.historySearchQueryLabel,
  );
  await expect(
    page
      .locator(".history-filters")
      .getByRole("button", { name: expectation.historySearch, exact: true }),
  ).toBeVisible();
  await expect(page.locator(".history-page")).toHaveAttribute(
    "data-async-state",
    "ready",
  );
  await expect(page.locator(".history-page")).toContainText(userText);
  await expect(page.locator(".history-page")).toContainText(assistantText);
}

async function expectInbox(
  page: Page,
  expectation: LocaleExpectation,
  notificationSummary: string,
): Promise<void> {
  await expect(page).toHaveURL(/\/app\/inbox$/);
  await expect(page.locator("html")).toHaveAttribute("lang", expectation.code);
  await expect(page.locator("#inbox-heading")).toHaveText(
    expectation.inboxTitle,
  );
  const filters = page.locator(
    `aside[aria-label="${expectation.inboxFilterLabel}"]`,
  );
  await expect(filters).toBeVisible();
  await expect(filters.locator(".inbox-filter-head h3")).toHaveText(
    expectation.inboxFilterTitle,
  );
  await expect(
    page
      .locator(".inbox-top-bar")
      .getByRole("button", { name: expectation.inboxRefresh, exact: true }),
  ).toBeVisible();
  await expect(
    page.locator(".inbox-item").filter({ hasText: notificationSummary }),
  ).toBeVisible();
}

async function expectMemory(
  page: Page,
  expectation: LocaleExpectation,
  memoryContent: string,
): Promise<void> {
  await expect(page).toHaveURL(/\/app\/memories$/);
  await expect(page.locator("html")).toHaveAttribute("lang", expectation.code);
  await expect(
    page.getByRole("heading", { name: expectation.memoryTitle, exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", {
      name: expectation.memoryRetentionTitle,
      exact: true,
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", {
      name: expectation.memoryEphemeralTitle,
      exact: true,
    }),
  ).toBeVisible();
  await expect(
    page.locator(".memory-item-button").filter({ hasText: memoryContent }),
  ).toBeVisible();
}

async function expectKnowledge(
  page: Page,
  expectation: LocaleExpectation,
  knowledgeTitle: string,
): Promise<void> {
  await expect(page).toHaveURL(/\/app\/knowledge$/);
  await expect(page.locator("html")).toHaveAttribute("lang", expectation.code);
  await expect(
    page.locator(
      `section[aria-label="${expectation.knowledgeIndexAria}"] h2`,
    ),
  ).toHaveText(expectation.knowledgeIndexTitle);
  const searchSection = page.locator(
    `section[aria-label="${expectation.knowledgeSearchAria}"]`,
  );
  await expect(searchSection.locator("h2")).toHaveText(
    expectation.knowledgeSearchTitle,
  );
  await expect(
    page.locator(
      `section[aria-label="${expectation.knowledgeDocumentsAria}"] h2`,
    ),
  ).toHaveText(expectation.knowledgeDocumentsTitle);
  await searchSection
    .getByLabel(expectation.knowledgeSearchQueryLabel, { exact: true })
    .fill(knowledgeTitle);
  await searchSection.locator('button[type="submit"]').click();
  await expect(
    page.locator(".knowledge-hit h3").filter({ hasText: knowledgeTitle }).first(),
  ).toHaveText(knowledgeTitle);
}

async function expectChat(
  page: Page,
  expectation: LocaleExpectation,
  userText: string,
  assistantText: string,
): Promise<void> {
  await expect(page).toHaveURL(/\/app\/chat$/);
  await expect(page.locator("html")).toHaveAttribute("lang", expectation.code);
  await expect(page.locator(".drawer-header h2")).toHaveText(
    expectation.chatTitle,
  );
  await expect(page.locator("#draft")).toHaveAttribute(
    "placeholder",
    expectation.composerPlaceholder,
  );
  await expect(
    page.getByLabel(expectation.composerLabel, { exact: true }),
  ).toBeVisible();
  await expect(page.locator(".chat-message-user .user-caption")).toHaveAttribute(
    "aria-label",
    expectation.userCaption,
  );
  await expect(page.locator(".agent-caption")).toHaveAttribute(
    "aria-label",
    expectation.agentCaption,
  );
  await expect(
    page.locator(".chat-message-user .user-caption-text"),
  ).toHaveText(userText);
  await expect(page.locator(".agent-caption")).toContainText(assistantText);
}

test("five languages render on core screens, persist across reload, and load in a fresh context", async ({
  browser,
}) => {
  test.setTimeout(300_000);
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
    const page = await contextA.newPage();
    await prepareOwnerAndProvider(page, meta);

    const runId = crypto.randomUUID().slice(0, 8);
    const userText = `사용자 대화 ${runId} 번역 제외`;
    const memoryContent = `사용자 기억 ${runId} 번역 제외`;
    const knowledgeTitle = `사용자 지식 ${runId} 번역 제외`;
    const knowledgeBody = `사용자 문서 본문 ${runId} 번역 제외`;
    const notificationSummary = `사용자 알림 ${runId} 번역 제외`;

    // The real chat screen loads the active conversation first; that lookup also
    // provisions the owner's default conversation before a turn can be submitted.
    const activeConversation = await apiRequest<{ id: string }>(
      page,
      "/api/v1/conversations/active",
    );
    expect(
      activeConversation.status,
      JSON.stringify(activeConversation.body),
    ).toBe(200);

    const turn = await apiRequest<{ id: string }>(page, "/api/v1/turns", {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: { text: userText, speech: false, mode: "normal" },
    });
    expect(turn.status, JSON.stringify(turn.body)).toBe(202);
    const turnId = turn.body.id;

    let assistantText = "";
    await expect
      .poll(
        async () => {
          const messages = await apiRequest<{ items: MessageRow[] }>(
            page,
            "/api/v1/messages?scope=all&after=0&limit=100",
          );
          if (messages.status !== 200) return false;
          const user = messages.body.items.find(
            (item) => item.role === "user" && item.text === userText,
          );
          const assistant = messages.body.items.find(
            (item) =>
              item.role === "assistant" &&
              item.turn_id === turnId &&
              item.state === "succeeded",
          );
          if (!user || !assistant) return false;
          assistantText = assistant.text;
          return true;
        },
        { timeout: 30_000 },
      )
      .toBe(true);
    expect(assistantText.length).toBeGreaterThan(0);

    const memory = await apiRequest<{ id: string }>(page, "/api/v1/memories", {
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
    expect(memory.status, JSON.stringify(memory.body)).toBe(201);

    const knowledge = await apiRequest<{ document: { id: string } }>(
      page,
      "/api/v1/knowledge/documents",
      {
        method: "POST",
        body: {
          title: knowledgeTitle,
          body: knowledgeBody,
          citation: "i18n smoke",
          area: "knowledge",
          scope_kind: "owner_shared",
        },
      },
    );
    expect(knowledge.status, JSON.stringify(knowledge.body)).toBe(201);

    const notification = await apiRequest<{ notification: { id: string } }>(
      page,
      "/api/v1/notifications/test",
      {
        method: "POST",
        body: {
          severity: "NORMAL",
          summary: notificationSummary,
          deep_link: "/app/inbox",
        },
      },
    );
    expect(notification.status, JSON.stringify(notification.body)).toBe(201);

    const errorsA: string[] = [];
    collectErrors(page, errorsA);

    for (let index = 0; index < LOCALE_ORDER.length; index += 1) {
      const code = LOCALE_ORDER[index];
      const expectation = expectationFor(code);
      const previousCode = index === 0 ? code : LOCALE_ORDER[index - 1];
      const previous = expectationFor(previousCode);

      // Fresh load on every language proves the server-persisted locale drives boot.
      await page.goto(`${meta.origin}/settings/server`);
      await expect(page.locator("html")).toHaveAttribute("lang", previousCode);
      const localeSection = page.locator(LOCALE_SECTION);
      await expect(localeSection.locator("#server-locale")).toHaveValue(
        previousCode,
        { timeout: 30_000 },
      );
      await expect(
        page.getByRole("heading", {
          name: previous.connectionTitle,
          exact: true,
        }),
      ).toBeVisible();

      if (index > 0) {
        const saved = await selectLocale(page, expectation);
        expect(saved.locale).toBe(code);
      }

      await expectServerSettings(page, expectation);
      await captureEvidence(page, `settings-server-${code}.png`);

      // Settings hub is only reachable without the desktop redirect on a narrow viewport.
      await page.setViewportSize({ width: 390, height: 844 });
      await page.goto(`${meta.origin}/settings`);
      await expectSettingsHub(page, expectation);
      await page.setViewportSize({ width: 1280, height: 900 });

      await page.locator('.app-sidebar a[href="/app/history"]').click();
      await expectHistory(page, expectation, userText, assistantText);

      await page.locator('.app-sidebar a[href="/app/inbox"]').click();
      await expectInbox(page, expectation, notificationSummary);

      await page.locator('.app-sidebar a[href="/app/memories"]').click();
      await expectMemory(page, expectation, memoryContent);

      await page.locator('.app-sidebar a[href="/app/knowledge"]').click();
      await expectKnowledge(page, expectation, knowledgeTitle);

      await page.goto(`${meta.origin}/app/chat`);
      await expectChat(page, expectation, userText, assistantText);
      await captureEvidence(page, `chat-${code}.png`);
    }

    const english = expectationFor("en");
    const korean = expectationFor("ko");
    const japanese = expectationFor("ja");

    // Persistence across reload in the same browser context.
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await expect(page.locator(".drawer-header h2")).toHaveText(
      english.chatTitle,
      { timeout: 30_000 },
    );
    await expect(
      page.locator(".chat-message-user .user-caption-text"),
    ).toHaveText(userText, { timeout: 30_000 });

    // A fresh context shares cookies but no localStorage: the server locale must apply.
    contextB = await freshContextFromSession(browser, contextA, {
      ignoreHTTPSErrors: true,
      viewport: { width: 1280, height: 900 },
    });
    const stateB = await contextB.storageState();
    expect(stateB.origins).toEqual([]);
    const pageB = await contextB.newPage();
    const errorsB: string[] = [];
    collectErrors(pageB, errorsB);

    await pageB.goto(`${meta.origin}/settings/server`);
    await expect(pageB.locator("html")).toHaveAttribute("lang", "en");
    await expect(
      pageB.locator(LOCALE_SECTION).locator("#server-locale"),
    ).toHaveValue("en", { timeout: 30_000 });
    await expect(
      pageB.getByRole("heading", {
        name: english.connectionTitle,
        exact: true,
      }),
    ).toBeVisible();
    await pageB.goto(`${meta.origin}/app/chat`);
    await expect(pageB.locator("html")).toHaveAttribute("lang", "en");
    await expect(pageB.locator(".drawer-header h2")).toHaveText(
      english.chatTitle,
      { timeout: 30_000 },
    );
    await expect(
      pageB.locator(".chat-message-user .user-caption-text"),
    ).toHaveText(userText, { timeout: 30_000 });

    // A change from the first context reaches the fresh context after reload.
    await page.goto(`${meta.origin}/settings/server`);
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await selectLocale(page, japanese);
    await expect(page.locator("html")).toHaveAttribute("lang", "ja");
    await pageB.reload();
    await expect(pageB.locator("html")).toHaveAttribute("lang", "ja");
    await expect(pageB.locator(".drawer-header h2")).toHaveText(
      japanese.chatTitle,
      { timeout: 30_000 },
    );

    // Leave the server in the default ko locale.
    await page.goto(`${meta.origin}/settings/server`);
    await expect(page.locator("html")).toHaveAttribute("lang", "ja");
    await selectLocale(page, korean);
    await expect(page.locator("html")).toHaveAttribute("lang", "ko");
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", "ko");

    expect(unexpectedErrors(errorsA)).toEqual([]);
    expect(unexpectedErrors(errorsB)).toEqual([]);
  } finally {
    await contextB?.close();
    await contextA?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
