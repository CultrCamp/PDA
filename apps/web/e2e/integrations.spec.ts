import type { ChildProcess } from "node:child_process";
import { mkdirSync } from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import {
  apiRequest,
  completeRealSetup,
  prepareOwnerAndProvider,
  startRealServerHarness,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta } from "./real-server";

const LONG_FIXTURE_TOOL_PREFIX = "synthetic_very_long_underscore_joined";
const LONG_FIXTURE_WIDGET_ID =
  "synthetic.long_widget_identifier_for_mobile_overflow_regression";
const LONG_STDIO_ARG =
  "/opt/pda-synthetic-fixture/some/very/long/unbroken/argument/path/that/must/wrap/inside/the/integration/card/without/overflowing/0123456789abcdefghijklmnopqrstuvwxyz";

async function expectNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(
    () =>
      document.documentElement.scrollWidth -
      document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
}

async function expectIntegrationListColumns(page: Page, expected: number) {
  const columns = await page
    .locator(".integration-list")
    .evaluateAll((lists) =>
      lists.map(
        (list) =>
          getComputedStyle(list).gridTemplateColumns.trim().split(/\s+/).length,
      ),
    );
  expect(columns.length).toBeGreaterThan(0);
  for (const count of columns) {
    expect(count).toBe(expected);
  }
}

async function expectIntegrationLayoutFits(
  page: Page,
  options: { checkVerticalOverlap: boolean },
) {
  const problems = await page.evaluate(({ checkVerticalOverlap }) => {
    const problems: string[] = [];
    const tolerance = 1;
    const cards = Array.from(
      document.querySelectorAll<HTMLElement>(".integration-card"),
    );
    for (const card of cards) {
      const cardRect = card.getBoundingClientRect();
      const metas = Array.from(
        card.querySelectorAll<HTMLElement>(".provider-meta"),
      );
      for (const meta of metas) {
        const rect = meta.getBoundingClientRect();
        const label = (meta.textContent ?? "").trim().slice(0, 40);
        if (meta.scrollWidth - meta.clientWidth > tolerance) {
          problems.push(`provider-meta scrolls: ${label}`);
        }
        if (
          rect.left < cardRect.left - tolerance ||
          rect.right > cardRect.right + tolerance
        ) {
          problems.push(`provider-meta outside card: ${label}`);
        }
      }
    }
    const lists = Array.from(
      document.querySelectorAll<HTMLElement>(".integration-list"),
    );
    for (const list of lists) {
      const container =
        list.closest<HTMLElement>(".integration-panel") ??
        list.closest<HTMLElement>(".integration-card");
      if (container === null) {
        problems.push("integration-list without container");
        continue;
      }
      const containerRect = container.getBoundingClientRect();
      let previousBottom = Number.NEGATIVE_INFINITY;
      const items = Array.from(
        list.querySelectorAll<HTMLElement>(":scope > li"),
      );
      for (const item of items) {
        const itemRect = item.getBoundingClientRect();
        const label = (item.textContent ?? "").trim().slice(0, 40);
        if (item.scrollWidth - item.clientWidth > tolerance) {
          problems.push(`li scrolls: ${label}`);
        }
        if (
          itemRect.left < containerRect.left - tolerance ||
          itemRect.right > containerRect.right + tolerance
        ) {
          problems.push(`li outside container: ${label}`);
        }
        const strong = item.querySelector<HTMLElement>("strong");
        if (strong !== null) {
          const strongRect = strong.getBoundingClientRect();
          const strongLabel = (strong.textContent ?? "").trim().slice(0, 40);
          if (strong.scrollWidth - strong.clientWidth > tolerance) {
            problems.push(`strong scrolls: ${strongLabel}`);
          }
          if (
            strongRect.left < containerRect.left - tolerance ||
            strongRect.right > containerRect.right + tolerance
          ) {
            problems.push(`strong outside container: ${strongLabel}`);
          }
        }
        if (checkVerticalOverlap && itemRect.top < previousBottom - tolerance) {
          problems.push(`overlapping list items: ${label}`);
        }
        previousBottom = Math.max(previousBottom, itemRect.bottom);
      }
    }
    return problems;
  }, options);
  expect(problems).toEqual([]);
}

test("owner manages MCP integrations with secrets, auth modes, tool loading and configuration errors", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    const providerId = await prepareOwnerAndProvider(page, meta);
    await completeRealSetup(page, providerId);
    await page.goto(`${meta.origin}/settings/integrations`);
    await expect(page.getByRole("heading", { name: "연동 · MCP" })).toBeVisible();
    await expect(page).toHaveURL(/\/settings\/integrations$/);

    // Bundled MCPs are listed by default with read-only capability and credential info.
    const bundled = page.locator(".integration-card").filter({ hasText: "시계" });
    await expect(bundled).toBeVisible();
    await expect(bundled.getByText("번들", { exact: true })).toBeVisible();
    await expect(bundled.getByText("위젯 1", { exact: true })).toBeVisible({
      timeout: 20_000,
    });
    await expect(bundled.getByText("비밀값: 미설정", { exact: true })).toBeVisible();
    await expect(bundled.getByLabel("활성", { exact: true })).toBeChecked();
    await expect(bundled.getByRole("button", { name: "삭제", exact: true })).toHaveCount(0);
    await expect(bundled.getByRole("button", { name: "편집", exact: true })).toHaveCount(0);
    await bundled.getByRole("button", { name: "도구 보기" }).click();
    await expect(bundled.getByText("clock.now", { exact: true })).toBeVisible({
      timeout: 20_000,
    });
    await expect(bundled.getByText("clock.convert", { exact: true })).toBeVisible();
    const refreshManifest = bundled.getByRole("button", {
      name: "매니페스트 다시 읽기",
    });
    const toolsReload = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        /\/api\/v1\/integrations\/[^/]+\/tools$/.test(response.url()),
    );
    await refreshManifest.click();
    await expect(
      page.getByRole("status").filter({ hasText: "매니페스트를 다시 읽었습니다" }),
    ).toBeVisible({ timeout: 20_000 });
    expect((await toolsReload).ok()).toBe(true);
    await expect(refreshManifest).toBeEnabled({ timeout: 20_000 });
    await expect(bundled.getByText("clock.now", { exact: true })).toBeVisible({
      timeout: 20_000,
    });

    const bundledList = await apiRequest<{
      items: Array<{
        label: string;
        source: string;
        command: string | null;
        args: string[];
      }>;
    }>(page, "/api/v1/integrations");
    expect(bundledList.status).toBe(200);
    const bundledClock = bundledList.body.items.find(
      (item) => item.source === "bundled" && item.label === "시계",
    );
    expect(bundledClock?.command).toBeTruthy();
    const bundledCommand = bundledClock!.command!;

    // Register a user STDIO MCP with the allowed bundled executable.
    await page.getByRole("button", { name: "새 MCP 등록", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "새 MCP 등록" });
    await expect(dialog).toBeVisible();
    await dialog.getByLabel("이름", { exact: true }).fill("clock-copy");
    await dialog.getByLabel("종류").selectOption("mcp_stdio");
    await dialog.getByLabel("실행 명령").fill(bundledCommand);
    await dialog.getByLabel("인수 (한 줄에 하나)").fill("clock\n--timezone\nAsia/Seoul");
    await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();

    await expect(dialog).toBeHidden({ timeout: 20_000 });
    await expect(page.getByRole("status").filter({ hasText: "등록했습니다" })).toBeVisible();
    const card = page.locator(".integration-card").filter({ hasText: "clock-copy" });
    await expect(card).toBeVisible();
    await expect(card.getByText("사용자", { exact: true })).toBeVisible();
    await expect(card.getByText("MCP · STDIO", { exact: true })).toBeVisible();
    await expect(card.getByText("위젯 1", { exact: true })).toBeVisible({
      timeout: 20_000,
    });
    await expect(card.getByText("비밀값: 미설정", { exact: true })).toBeVisible();

    await card.getByRole("button", { name: "도구 보기" }).click();
    await expect(card.getByRole("region", { name: "clock-copy 도구 목록" })).toBeVisible();
    await expect(card.getByText("clock.now", { exact: true })).toBeVisible({ timeout: 20_000 });
    await expect(card.getByText("clock.convert", { exact: true })).toBeVisible();
    await expect(card.getByText("사용자 MCP", { exact: true }).first()).toBeVisible();

    // Widgets are discovered automatically and listed without raw template or schema dumps.
    await card.getByRole("button", { name: "위젯 보기" }).click();
    await expect(card.getByText("clock.time", { exact: true })).toBeVisible();
    await expect(card.getByText("템플릿", { exact: true })).toBeVisible();
    await expect(card.getByText("pda-clock", { exact: false })).toHaveCount(0);
    await expect(card.locator("pre.integration-code")).toHaveCount(0);

    // Reload keeps the integration and automatically determined widgets.
    await page.reload();
    await expect(page.getByRole("heading", { name: "연동 · MCP" })).toBeVisible();
    const reloaded = page.locator(".integration-card").filter({ hasText: "clock-copy" });
    await expect(reloaded.getByText("위젯 1", { exact: true })).toBeVisible({
      timeout: 20_000,
    });

    // Disable and re-enable; there is no manual widget capability toggle.
    await reloaded.getByLabel("활성", { exact: true }).uncheck();
    await expect(reloaded.getByText("비활성", { exact: true })).toBeVisible();
    await expect(reloaded.getByLabel("위젯 사용", { exact: true })).toHaveCount(0);
    await expect(
      reloaded.getByRole("button", { name: "매니페스트 다시 읽기" }),
    ).toBeDisabled();
    await expect(page.getByRole("status").filter({ hasText: "비활성화했습니다" })).toBeVisible();
    await reloaded.getByLabel("활성", { exact: true }).check();
    await expect(reloaded.getByText("활성", { exact: true })).toBeVisible();
    await expect(
      reloaded.getByRole("button", { name: "매니페스트 다시 읽기" }),
    ).toBeEnabled();
    await expect(page.getByRole("status").filter({ hasText: "활성화했습니다" })).toBeVisible();

    // Edit label, then delete the user integration.
    await reloaded.getByRole("button", { name: "편집", exact: true }).click();
    const editForm = reloaded.locator(".provider-edit-form");
    await editForm.getByLabel("이름", { exact: true }).fill("clock-copy-2");
    await editForm.getByRole("button", { name: "변경 저장" }).click();
    const renamed = page.locator(".integration-card").filter({ hasText: "clock-copy-2" });
    await expect(renamed).toBeVisible();
    await renamed.getByRole("button", { name: "삭제", exact: true }).click();
    await expect(renamed).toHaveCount(0);
    await expect(page.getByRole("status").filter({ hasText: "삭제했습니다" })).toBeVisible();

    // HTTP MCP dialog keeps auth fields optional inside a collapsed accordion;
    // non-HTTPS endpoints are rejected.
    const secretValue = "sk-mcp-e2e-write-only-secret-never-echo";
    await page.getByRole("button", { name: "새 MCP 등록", exact: true }).click();
    await expect(dialog).toBeVisible();
    await dialog.getByLabel("이름", { exact: true }).fill("monitoring");
    await dialog.getByLabel("서버 주소").fill("http://mcp.example.test/mcp");
    const authAccordion = dialog.locator("details.provider-auth-accordion");
    await expect(authAccordion).toBeVisible();
    await expect(authAccordion).not.toHaveAttribute("open", "");
    await page.screenshot({
      path: "test-results/integrations-auth-collapsed.png",
      fullPage: true,
    });
    await authAccordion.locator("summary").click();
    await expect(authAccordion).toHaveAttribute("open", "");
    await page.screenshot({
      path: "test-results/integrations-auth-expanded.png",
      fullPage: true,
    });
    await dialog.getByLabel("인증 방식").selectOption("oauth2");
    await dialog.getByLabel("인증 흐름").selectOption("authorization_code");
    await expect(dialog.getByLabel("인증 URL")).toBeVisible();
    await expect(dialog.getByLabel("토큰 URL")).toBeVisible();
    await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();
    await expect(
      dialog.getByRole("alert").filter({ hasText: "MCP 서버 주소를 사용할 수 없습니다" }),
    ).toBeVisible();
    await dialog.getByLabel("인증 방식").selectOption("bearer");
    await dialog.getByLabel("비밀값 (토큰·비밀번호)").fill(secretValue);
    await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();
    await expect(
      dialog.getByRole("alert").filter({ hasText: "MCP 서버 주소를 사용할 수 없습니다" }),
    ).toBeVisible();
    await expect(page.locator("body")).not.toContainText(secretValue);

    // A loopback HTTPS endpoint on the allowed port is accepted without server
    // settings (ADR-043); it is saved even when discovery cannot connect
    // because nothing listens on 127.0.0.2:443.
    await dialog.getByLabel("서버 주소").fill("https://127.0.0.2/mcp");
    await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();
    await expect(dialog).toBeHidden({ timeout: 20_000 });
    await expect(
      page
        .getByRole("alert")
        .filter({ hasText: "통합은 저장되었지만 설정을 확인하지 못했습니다" }),
    ).toBeVisible();
    await expect(page.locator("body")).not.toContainText(secretValue);
    const savedHttp = page.locator(".integration-card").filter({ hasText: "monitoring" });
    await expect(savedHttp).toBeVisible();
    await savedHttp.getByRole("button", { name: "삭제", exact: true }).click();
    await expect(savedHttp).toHaveCount(0);
    await expect(
      page.getByRole("status").filter({ hasText: "삭제했습니다" }),
    ).toBeVisible();

    // Unsupported STDIO command and working directory are rejected by server settings.
    await page.getByRole("button", { name: "새 MCP 등록", exact: true }).click();
    await dialog.getByLabel("이름", { exact: true }).fill("blocked-command");
    await dialog.getByLabel("종류").selectOption("mcp_stdio");
    await dialog.getByLabel("실행 명령").fill("bash");
    await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();
    await expect(
      dialog.getByRole("alert").filter({ hasText: "STDIO 실행 명령을 사용할 수 없습니다" }),
    ).toBeVisible();
    await dialog.getByLabel("실행 명령").fill(bundledCommand);
    // With the default empty cwd allowlist the server still rejects relative paths.
    await dialog.getByLabel("작업 디렉터리").fill("relative/workdir");
    await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();
    await expect(
      dialog.getByRole("alert").filter({ hasText: "STDIO 작업 디렉터리를 사용할 수 없습니다" }),
    ).toBeVisible();
    await dialog.getByRole("button", { name: "새 MCP 등록 닫기" }).click();
    await expect(dialog).toBeHidden();
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("integration cards wrap long MCP metadata and tool lists without overflow (#458)", async ({
  page,
}) => {
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness({ mcpFixture: true });
    child = harness.child;
    meta = harness.meta;
    if (!meta.mcpFixtureCommand || !meta.mcpFixtureScript) {
      throw new Error("MCP fixture harness metadata is missing");
    }
    const providerId = await prepareOwnerAndProvider(page, meta);
    await completeRealSetup(page, providerId);

    const longCwd = path.join(
      meta.workdir,
      "synthetic",
      "unbroken",
      "working",
      "directory",
      "segment",
      "for",
      "mobile",
      "integration",
      "layout",
      "regression",
    );
    mkdirSync(longCwd, { recursive: true });

    await page.goto(`${meta.origin}/settings/integrations`);
    await expect(
      page.getByRole("heading", { name: "연동 · MCP" }),
    ).toBeVisible();

    await page.getByRole("button", { name: "새 MCP 등록", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "새 MCP 등록" });
    await expect(dialog).toBeVisible();
    await dialog.getByLabel("이름", { exact: true }).fill("long-tools-fixture");
    await dialog.getByLabel("종류").selectOption("mcp_stdio");
    await dialog.getByLabel("실행 명령").fill(meta.mcpFixtureCommand);
    await dialog
      .getByLabel("인수 (한 줄에 하나)")
      .fill(`${meta.mcpFixtureScript}\n${LONG_STDIO_ARG}`);
    await dialog.getByLabel("작업 디렉터리").fill(longCwd);
    await dialog.getByRole("button", { name: "MCP 등록", exact: true }).click();

    await expect(dialog).toBeHidden({ timeout: 20_000 });
    await expect(
      page.getByRole("status").filter({ hasText: "등록했습니다" }),
    ).toBeVisible();
    const card = page
      .locator(".integration-card")
      .filter({ hasText: "long-tools-fixture" });
    await expect(card).toBeVisible();
    await expect(card.getByText(/^전송:/)).toBeVisible();
    await expect(card.getByText(/^인수:/)).toBeVisible();
    await expect(card.getByText(/^작업 디렉터리:/)).toBeVisible();

    await card.getByRole("button", { name: "도구 보기" }).click();
    const toolsRegion = card.getByRole("region", {
      name: "long-tools-fixture 도구 목록",
    });
    await expect(toolsRegion).toBeVisible();
    const longToolName = toolsRegion
      .locator(".integration-list li strong")
      .filter({ hasText: LONG_FIXTURE_TOOL_PREFIX });
    await expect(longToolName).toBeVisible({ timeout: 20_000 });
    await expect(longToolName).toContainText(LONG_FIXTURE_TOOL_PREFIX);

    await card.getByRole("button", { name: "위젯 보기" }).click();
    const widgetsRegion = card.getByRole("region", {
      name: "long-tools-fixture 위젯 목록",
    });
    await expect(widgetsRegion).toBeVisible();
    await expect(
      widgetsRegion.getByText(LONG_FIXTURE_WIDGET_ID, { exact: true }),
    ).toBeVisible({ timeout: 20_000 });

    // Mobile (<768px): single column lists and every long token wraps inside
    // its card/panel without page-level horizontal overflow.
    await page.setViewportSize({ width: 390, height: 844 });
    await expectIntegrationListColumns(page, 1);
    await expectIntegrationLayoutFits(page, { checkVerticalOverlap: true });
    await expectNoHorizontalOverflow(page);
    await card.scrollIntoViewIfNeeded();
    await page.screenshot({
      path: "test-results/integrations-mobile.png",
      fullPage: true,
    });

    // Fold (768-1199.98px): one column list with no horizontal overflow.
    await page.setViewportSize({ width: 1024, height: 768 });
    await expectIntegrationListColumns(page, 1);
    await expectIntegrationLayoutFits(page, { checkVerticalOverlap: true });
    await expectNoHorizontalOverflow(page);

    // Desktop (>=1200px): the existing two-column list layout is preserved.
    await page.setViewportSize({ width: 1280, height: 900 });
    await expectIntegrationListColumns(page, 2);
    await expectNoHorizontalOverflow(page);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
