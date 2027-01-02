import type { ChildProcess } from "node:child_process";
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

type LocaleCode = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

type LocaleExpectation = {
  readonly code: LocaleCode;
  readonly title: string;
  readonly selectLabel: string;
  readonly current: string;
  readonly saved: string;
  readonly connectionTitle: string;
  readonly serverInvalidMessage: string;
};

const LOCALES: readonly LocaleExpectation[] = [
  {
    code: "ko",
    title: "UI 언어",
    selectLabel: "표시 언어",
    current: "현재 언어: 한국어",
    saved: "저장됨",
    connectionTitle: "DB/Redis 연결 설정",
    serverInvalidMessage: "지원하지 않는 언어입니다.",
  },
  {
    code: "ja",
    title: "UI 言語",
    selectLabel: "表示言語",
    current: "現在の言語: 日本語",
    saved: "保存しました",
    connectionTitle: "DB/Redis 接続設定",
    serverInvalidMessage: "サポートされていない言語です。",
  },
  {
    code: "zh-CN",
    title: "界面语言",
    selectLabel: "显示语言",
    current: "当前语言：简体中文",
    saved: "已保存",
    connectionTitle: "DB/Redis 连接设置",
    serverInvalidMessage: "不支持的语言。",
  },
  {
    code: "zh-TW",
    title: "介面語言",
    selectLabel: "顯示語言",
    current: "目前語言：繁體中文",
    saved: "已儲存",
    connectionTitle: "DB/Redis 連線設定",
    serverInvalidMessage: "不支援的語言。",
  },
  {
    code: "en",
    title: "UI language",
    selectLabel: "Display language",
    current: "Current language: English",
    saved: "Saved",
    connectionTitle: "DB/Redis connection settings",
    serverInvalidMessage: "Unsupported language.",
  },
];

type LocaleStateBody = {
  locale: string | null;
  version: number | null;
  supported: string[];
};

type LocaleUpdateBody = {
  locale: string;
  version: number;
};

type LocaleErrorBody = {
  code: string;
  message: string;
  fields?: Array<{ field: string; code: string; message: string }>;
};

function expectationFor(code: LocaleCode): LocaleExpectation {
  const found = LOCALES.find((item) => item.code === code);
  if (!found) {
    throw new Error(`missing locale expectation: ${code}`);
  }
  return found;
}

async function openServerSettings(
  page: Page,
  meta: RealServerMeta,
): Promise<void> {
  await page.goto(`${meta.origin}/settings/server`);
  await expect(
    page.getByRole("heading", { name: "DB/Redis 연결 설정", exact: true }),
  ).toBeVisible({ timeout: 30_000 });
  await expect(page.locator(LOCALE_SECTION)).toContainText(
    "현재 언어: 한국어",
    { timeout: 30_000 },
  );
}

async function expectLocaleUi(
  page: Page,
  expectation: LocaleExpectation,
  options: { savedFeedback?: boolean } = {},
): Promise<void> {
  await expect(page.locator("html")).toHaveAttribute("lang", expectation.code);
  const section = page.locator(LOCALE_SECTION);
  await expect(section).toHaveAttribute("aria-label", expectation.title);
  await expect(
    section.getByRole("heading", { name: expectation.title, exact: true }),
  ).toBeVisible();
  await expect(
    section.getByLabel(expectation.selectLabel, { exact: true }),
  ).toHaveValue(expectation.code);
  await expect(section).toContainText(expectation.current);
  await expect(
    page.getByRole("heading", {
      name: expectation.connectionTitle,
      exact: true,
    }),
  ).toBeVisible();
  if (options.savedFeedback) {
    await expect(
      section.getByRole("status").filter({ hasText: expectation.saved }),
    ).toBeVisible();
  }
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
  return body;
}

async function readLocale(page: Page): Promise<{
  status: number;
  body: LocaleStateBody;
}> {
  return apiRequest<LocaleStateBody>(page, SERVER_LOCALE_ENDPOINT);
}

async function expectLocaleApiError(
  page: Page,
  expectation: LocaleExpectation,
  expectedVersion: number,
): Promise<void> {
  const result = await apiRequest<LocaleErrorBody>(page, SERVER_LOCALE_ENDPOINT, {
    method: "PUT",
    body: { locale: "fr", expected_version: expectedVersion },
  });
  expect(result.status).toBe(422);
  expect(result.body.code).toBe("invalid_locale");
  expect(result.body.message).toBe(expectation.serverInvalidMessage);
  const field = result.body.fields?.find((item) => item.field === "locale");
  expect(field?.code).toBe("invalid_locale");
  expect(field?.message).toBe(expectation.serverInvalidMessage);
}

test("server UI language switches immediately, persists across reload, and is shared with a fresh browser context", async ({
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
    await openServerSettings(pageA, meta);

    const korean = expectationFor("ko");
    await expectLocaleUi(pageA, korean);

    const initial = await readLocale(pageA);
    expect(initial.status).toBe(200);
    expect(initial.body.locale).toBe("ko");
    expect(initial.body.version).not.toBeNull();
    expect(initial.body.supported).toEqual([
      "ko",
      "ja",
      "zh-CN",
      "zh-TW",
      "en",
    ]);
    let version = initial.body.version ?? 0;

    await pageA.evaluate(() => {
      (window as Window & { __pdaLocaleNoReload?: string }).__pdaLocaleNoReload =
        "kept";
    });

    for (const code of ["ja", "zh-CN", "zh-TW", "en"] as const) {
      const expectation = expectationFor(code);
      const saved = await selectLocale(pageA, expectation);
      expect(saved.version).toBeGreaterThan(version);
      version = saved.version;

      await expectLocaleUi(pageA, expectation, { savedFeedback: true });
      await expect(pageA).toHaveURL(`${meta.origin}/settings/server`);
      expect(
        await pageA.evaluate(
          () =>
            (window as Window & { __pdaLocaleNoReload?: string })
              .__pdaLocaleNoReload,
        ),
      ).toBe("kept");

      const current = await readLocale(pageA);
      expect(current.status).toBe(200);
      expect(current.body.locale).toBe(code);
      expect(current.body.version).toBe(version);

      await expectLocaleApiError(pageA, expectation, version);
    }

    const english = expectationFor("en");
    await pageA.reload();
    await expectLocaleUi(pageA, english);
    const afterReload = await readLocale(pageA);
    expect(afterReload.status).toBe(200);
    expect(afterReload.body.locale).toBe("en");
    expect(afterReload.body.version).toBe(version);

    contextB = await freshContextFromSession(browser, contextA, {
      ignoreHTTPSErrors: true,
      viewport: { width: 1280, height: 900 },
    });
    const stateB = await contextB.storageState();
    expect(stateB.origins).toEqual([]);
    const pageB = await contextB.newPage();
    const bootLocaleResponse = pageB.waitForResponse((response) => {
      if (response.request().method() !== "GET") return false;
      return (
        new URL(response.url()).pathname === SERVER_LOCALE_ENDPOINT
      );
    });
    await pageB.goto(`${meta.origin}/settings/server`);
    const bootLocale = await bootLocaleResponse;
    expect(bootLocale.status()).toBe(200);
    expect(await bootLocale.json()).toMatchObject({ locale: "en" });
    await expectLocaleUi(pageB, english);

    const freshLocale = await readLocale(pageB);
    expect(freshLocale.status).toBe(200);
    expect(freshLocale.body.locale).toBe("en");

    const switchedBack = await selectLocale(pageA, korean);
    expect(switchedBack.version).toBeGreaterThan(version);
    await expectLocaleUi(pageA, korean, { savedFeedback: true });
    const finalLocale = await readLocale(pageA);
    expect(finalLocale.status).toBe(200);
    expect(finalLocale.body.locale).toBe("ko");
    expect(finalLocale.body.version).toBe(switchedBack.version);

    await pageA.reload();
    await expectLocaleUi(pageA, korean);
    await pageB.reload();
    await expectLocaleUi(pageB, korean);
  } finally {
    await contextB?.close();
    await contextA?.close();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
