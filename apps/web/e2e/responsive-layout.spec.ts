import type { ChildProcess } from "node:child_process";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import {
  apiRequest,
  prepareOwnerAndProvider,
  seedAgenticJob,
  startRealServerHarness,
  startScriptedProvider,
  stopRealServerHarness,
} from "./real-server";
import type { RealServerMeta, ScriptedProvider } from "./real-server";

async function expectNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
}

type SidebarRailChild = {
  readonly className: string;
  readonly left: number;
  readonly right: number;
  readonly top: number;
  readonly bottom: number;
};

type SidebarMetrics = {
  readonly sidebar: {
    readonly x: number;
    readonly y: number;
    readonly width: number;
    readonly height: number;
  };
  readonly main: { readonly x: number; readonly width: number };
  readonly overflow: number;
  readonly collapsed: string | null;
  readonly layoutCollapsed: string | null;
  readonly children: readonly SidebarRailChild[];
};

async function readSidebarMetrics(page: Page): Promise<SidebarMetrics> {
  return page.evaluate(() => {
    const layout = document.querySelector<HTMLElement>(".pda-layout, .pda-settings-layout");
    const sidebar = document.querySelector<HTMLElement>(".app-sidebar");
    const main = document.querySelector<HTMLElement>("main.companion, main.settings-main");
    if (!layout || !sidebar || !main) {
      throw new Error("sidebar layout elements are missing");
    }
    const sidebarRect = sidebar.getBoundingClientRect();
    const mainRect = main.getBoundingClientRect();
    const children = Array.from(
      sidebar.querySelectorAll<HTMLElement>(
        ".sidebar-collapse-button, .nav-item, .sidebar-pwa-button",
      ),
    ).map((child) => {
      const rect = child.getBoundingClientRect();
      return {
        className: child.className,
        left: rect.left,
        right: rect.right,
        top: rect.top,
        bottom: rect.bottom,
      };
    });
    return {
      sidebar: {
        x: sidebarRect.x,
        y: sidebarRect.y,
        width: sidebarRect.width,
        height: sidebarRect.height,
      },
      main: { x: mainRect.x, width: mainRect.width },
      overflow: sidebar.scrollWidth - sidebar.clientWidth,
      collapsed: sidebar.getAttribute("data-collapsed"),
      layoutCollapsed: layout.getAttribute("data-sidebar-collapsed"),
      children,
    };
  });
}

async function waitForSidebarWidth(page: Page, expected: number) {
  await expect
    .poll(async () => {
      const box = await page.locator(".app-sidebar").boundingBox();
      return box !== null && Math.abs(box.width - expected) <= 1;
    })
    .toBe(true);
}

function expectRailFits(metrics: SidebarMetrics, label: string) {
  expect(metrics.overflow, `${label} horizontal overflow`).toBeLessThanOrEqual(1);
  expect(metrics.children.length, `${label} rail children`).toBeGreaterThan(0);
  const sidebarRight = metrics.sidebar.x + metrics.sidebar.width;
  const sidebarBottom = metrics.sidebar.y + metrics.sidebar.height;
  for (const child of metrics.children) {
    expect(child.left, `${label} ${child.className} left`).toBeGreaterThanOrEqual(
      metrics.sidebar.x - 0.5,
    );
    expect(child.right, `${label} ${child.className} right`).toBeLessThanOrEqual(
      sidebarRight + 0.5,
    );
    expect(child.top, `${label} ${child.className} top`).toBeGreaterThanOrEqual(
      metrics.sidebar.y - 0.5,
    );
    expect(child.bottom, `${label} ${child.className} bottom`).toBeLessThanOrEqual(
      sidebarBottom + 0.5,
    );
  }
}

type FocusRing = {
  readonly focused: boolean;
  readonly outlineStyle: string;
  readonly outlineWidth: number;
  readonly outlineOffset: number;
  readonly ringLeft: number;
  readonly ringRight: number;
  readonly ringTop: number;
  readonly ringBottom: number;
  readonly sidebarLeft: number;
  readonly sidebarRight: number;
  readonly sidebarTop: number;
  readonly sidebarBottom: number;
};

async function readFocusRing(page: Page, selector: string): Promise<FocusRing> {
  return page.evaluate((target) => {
    const element = document.querySelector<HTMLElement>(target);
    const sidebar = document.querySelector<HTMLElement>(".app-sidebar");
    if (!element || !sidebar) {
      throw new Error("focus ring target is missing");
    }
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    const sidebarRect = sidebar.getBoundingClientRect();
    const outlineWidth = Number.parseFloat(style.outlineWidth) || 0;
    const outlineOffset = Number.parseFloat(style.outlineOffset) || 0;
    const outer = outlineWidth + outlineOffset;
    return {
      focused: document.activeElement === element,
      outlineStyle: style.outlineStyle,
      outlineWidth,
      outlineOffset,
      ringLeft: rect.left - outer,
      ringRight: rect.right + outer,
      ringTop: rect.top - outer,
      ringBottom: rect.bottom + outer,
      sidebarLeft: sidebarRect.left,
      sidebarRight: sidebarRect.right,
      sidebarTop: sidebarRect.top,
      sidebarBottom: sidebarRect.bottom,
    };
  }, selector);
}

function expectFocusRingInsideRail(ring: FocusRing, label: string) {
  expect(ring.focused, `${label} focused`).toBe(true);
  expect(ring.outlineStyle, `${label} outline style`).toBe("solid");
  expect(ring.outlineWidth, `${label} outline width`).toBeGreaterThanOrEqual(2);
  expect(ring.ringLeft, `${label} ring left`).toBeGreaterThanOrEqual(ring.sidebarLeft - 0.5);
  expect(ring.ringRight, `${label} ring right`).toBeLessThanOrEqual(ring.sidebarRight + 0.5);
  expect(ring.ringTop, `${label} ring top`).toBeGreaterThanOrEqual(ring.sidebarTop - 0.5);
  expect(ring.ringBottom, `${label} ring bottom`).toBeLessThanOrEqual(ring.sidebarBottom + 0.5);
}

test("Fold layout keeps history and inbox columns readable and pads job lists", async ({
  page,
}) => {
  test.setTimeout(180_000);
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;

    await page.setViewportSize({ width: 1024, height: 768 });
    await prepareOwnerAndProvider(page, meta);

    const created = await apiRequest(page, "/api/v1/notifications/test", {
      method: "POST",
      body: {
        severity: "NORMAL",
        summary: "Fold 레이아웃 점검 알림",
        deep_link: "/app/inbox",
      },
    });
    expect(created.status).toBe(201);
    const jobId = seedAgenticJob(meta);

    // History: filter rail (276px) + 32px hinge gutter + readable list column.
    await page.goto(`${meta.origin}/app/history`);
    await expect(page.locator(".history-page")).not.toHaveAttribute(
      "data-async-state",
      "loading",
      { timeout: 20_000 },
    );
    const filterBox = await page.locator(".filter-rail").boundingBox();
    const historyBox = await page.locator(".history-list-column").boundingBox();
    expect(filterBox).not.toBeNull();
    expect(historyBox).not.toBeNull();
    if (filterBox && historyBox) {
      expect(historyBox.width).toBeGreaterThanOrEqual(400);
      expect(historyBox.x - (filterBox.x + filterBox.width)).toBeCloseTo(32, 0);
    }
    await expectNoHorizontalOverflow(page);
    await page.screenshot({
      path: "test-results/responsive-history-fold.png",
      fullPage: true,
    });

    // Inbox: same two-column Fold split, list content fits without horizontal scroll.
    await page.goto(`${meta.origin}/app/inbox`);
    await expect(page.locator(".inbox-view")).not.toHaveAttribute(
      "data-async-state",
      "loading",
      { timeout: 20_000 },
    );
    await expect(page.locator(".inbox-item")).toBeVisible();
    const inboxList = page.locator(".inbox-list-column");
    const inboxBox = await inboxList.boundingBox();
    expect(inboxBox).not.toBeNull();
    if (inboxBox) {
      expect(inboxBox.width).toBeGreaterThanOrEqual(400);
    }
    expect(
      await inboxList.evaluate((element) => element.scrollWidth - element.clientWidth),
    ).toBeLessThanOrEqual(1);
    await expectNoHorizontalOverflow(page);
    await page.screenshot({
      path: "test-results/responsive-inbox-fold.png",
      fullPage: true,
    });

    // Jobs: list and detail cards stay inset from the main edges and the body scrolls.
    await page.goto(`${meta.origin}/app/agentic-tasks`);
    const jobsView = page.locator(".jobs-view");
    await expect(jobsView).toHaveAttribute("data-async-state", "ready", {
      timeout: 20_000,
    });
    expect(
      await page.locator(".jobs-body").evaluate((element) => getComputedStyle(element).overflowY),
    ).toBe("auto");
    const viewBox = await jobsView.boundingBox();
    const itemBox = await page.locator(".job-item").first().boundingBox();
    expect(viewBox).not.toBeNull();
    expect(itemBox).not.toBeNull();
    if (viewBox && itemBox) {
      expect(itemBox.x).toBeGreaterThanOrEqual(viewBox.x + 16);
      expect(itemBox.x + itemBox.width).toBeLessThanOrEqual(viewBox.x + viewBox.width - 16);
    }
    await expectNoHorizontalOverflow(page);
    await page.screenshot({
      path: "test-results/responsive-jobs-fold.png",
      fullPage: true,
    });

    await page.goto(`${meta.origin}/app/agentic-tasks/${jobId}`);
    await expect(page.locator(".job-detail")).toBeVisible({ timeout: 20_000 });
    const detailViewBox = await jobsView.boundingBox();
    const detailBox = await page.locator(".job-detail").boundingBox();
    expect(detailViewBox).not.toBeNull();
    expect(detailBox).not.toBeNull();
    if (detailViewBox && detailBox) {
      expect(detailBox.x).toBeGreaterThanOrEqual(detailViewBox.x + 16);
      expect(detailBox.x + detailBox.width).toBeLessThanOrEqual(
        detailViewBox.x + detailViewBox.width - 16,
      );
    }
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("Mobile Live2D stage reaches the bottom navigation bar and the conversation sheet resizes", async ({
  page,
}) => {
  test.setTimeout(180_000);
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    await page.setViewportSize({ width: 390, height: 844 });
    await prepareOwnerAndProvider(page, meta);
    await page.goto(`${meta.origin}/app`);
    await expect(
      page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
    ).toHaveText(/정상/, { timeout: 20_000 });
    await expect(page.locator(".avatar-pane")).toHaveAttribute("data-avatar-status", "ready", {
      timeout: 20_000,
    });

    const readLayout = () =>
      page.evaluate(() => {
        const workspace = document.querySelector<HTMLElement>(".chat-workspace");
        const stage = document.querySelector<HTMLElement>(".companion-stage");
        const pane = document.querySelector<HTMLElement>(".chat-pane");
        const composer = document.querySelector<HTMLElement>(".chat-composer");
        const tabBar = document.querySelector<HTMLElement>(".mobile-tab-bar");
        const renderArea = document.querySelector<HTMLElement>(".avatar-render-area");
        const controls = document.querySelector<HTMLElement>(".avatar-viewport-controls");
        if (!workspace || !stage || !pane || !composer || !tabBar || !renderArea) {
          throw new Error("chat layout elements are missing");
        }
        const ws = workspace.getBoundingClientRect();
        const st = stage.getBoundingClientRect();
        const pn = pane.getBoundingClientRect();
        const cm = composer.getBoundingClientRect();
        const tb = tabBar.getBoundingClientRect();
        const ra = renderArea.getBoundingClientRect();
        const ct = controls?.getBoundingClientRect();
        return {
          workspaceBottom: ws.bottom,
          workspaceHeight: ws.height,
          stageBottom: st.bottom,
          stageHeight: st.height,
          renderAreaHeight: ra.height,
          paneTop: pn.top,
          paneHeight: pn.height,
          paneBottom: pn.bottom,
          composerHeight: cm.height,
          tabBarTop: tb.top,
          paneBackground: getComputedStyle(pane).backgroundColor,
          controlsBottom: ct ? ct.bottom : null,
        };
      });

    const initial = await readLayout();
    // 1. The Live2D stage fills the workspace down to the bottom navigation bar.
    expect(Math.abs(initial.stageBottom - initial.workspaceBottom)).toBeLessThanOrEqual(1);
    expect(Math.abs(initial.workspaceBottom - initial.tabBarTop)).toBeLessThanOrEqual(1);
    expect(initial.stageHeight).toBeGreaterThan(500);
    expect(Math.abs(initial.renderAreaHeight - initial.stageHeight)).toBeLessThanOrEqual(1);
    // 2. The conversation sheet overlays the stage from the bottom and starts at
    //    least twice the message input height.
    expect(Math.abs(initial.paneBottom - initial.workspaceBottom)).toBeLessThanOrEqual(1);
    expect(initial.paneHeight).toBeGreaterThanOrEqual(initial.composerHeight * 2);
    // 3. The sheet surface is 70% opaque.
    expect(initial.paneBackground).toMatch(/0\.7\s*\)$/);
    // Avatar viewport controls remain visible above the sheet.
    expect(initial.controlsBottom).not.toBeNull();
    if (initial.controlsBottom !== null) {
      expect(initial.controlsBottom).toBeLessThanOrEqual(initial.paneTop + 1);
    }

    const handle = page.getByRole("separator", { name: "대화 영역 높이 조절" });
    await expect(handle).toBeVisible();
    const box = await handle.boundingBox();
    if (!box) throw new Error("chat sheet handle must have a bounding box");
    const centerX = box.x + box.width / 2;
    const centerY = box.y + box.height / 2;

    // Drag down past the lower bound: clamped to twice the composer height.
    await page.mouse.move(centerX, centerY);
    await page.mouse.down();
    await page.mouse.move(centerX, centerY + 600, { steps: 10 });
    await page.mouse.up();
    const minimum = await readLayout();
    expect(Math.abs(minimum.paneHeight - minimum.composerHeight * 2)).toBeLessThanOrEqual(2);
    await expect(handle).toHaveAttribute(
      "aria-valuemin",
      String(Math.round(minimum.composerHeight * 2)),
    );

    // Drag upward past the top: clamped to the full workspace height.
    const minBox = await handle.boundingBox();
    if (!minBox) throw new Error("chat sheet handle must remain visible");
    const minX = minBox.x + minBox.width / 2;
    const minY = minBox.y + minBox.height / 2;
    await page.mouse.move(minX, minY);
    await page.mouse.down();
    await page.mouse.move(minX, minY - 900, { steps: 10 });
    await page.mouse.up();
    const maximum = await readLayout();
    expect(Math.abs(maximum.paneHeight - maximum.workspaceHeight)).toBeLessThanOrEqual(2);

    // Keyboard resize works and the height persists per device.
    await handle.focus();
    await page.keyboard.press("ArrowDown");
    const afterKey = await readLayout();
    expect(afterKey.paneHeight).toBeLessThan(maximum.paneHeight);
    const stored = await page.evaluate(() =>
      window.localStorage.getItem("pda:chat-sheet-ratio"),
    );
    expect(stored).not.toBeNull();
    const ratio = Number(stored);
    expect(ratio).toBeGreaterThan(0);
    expect(ratio).toBeLessThanOrEqual(1);

    await page.reload();
    await expect(
      page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
    ).toHaveText(/정상/, { timeout: 20_000 });
    const reloaded = await readLayout();
    expect(Math.abs(reloaded.paneHeight - afterKey.paneHeight)).toBeLessThanOrEqual(2);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("Fold and Mobile keep an empty WidgetRail and scroll WidgetRail independently (US-14.14, US-14.16)", async ({
  page,
}) => {
  test.setTimeout(180_000);
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  let scripted: ScriptedProvider | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    scripted = await startScriptedProvider();
    await prepareOwnerAndProvider(page, meta, { endpoint: scripted.endpoint });

    for (const viewport of [
      { label: "Fold", width: 1024, height: 768 },
      { label: "Mobile", width: 390, height: 844 },
    ]) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height });
      await page.goto(`${meta.origin}/app`);
      await expect(
        page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
      ).toHaveText(/정상/, { timeout: 20_000 });

      // US-14.14: an empty WidgetRail keeps its layout space on Fold/Mobile.
      const rail = page.locator(".widget-rail");
      await expect(rail).toHaveCount(1);
      await expect(rail.locator(".widget-frame")).toHaveCount(0);
      const emptyContract = await rail.evaluate((element) => {
        const style = getComputedStyle(element);
        const rect = element.getBoundingClientRect();
        return {
          display: style.display,
          width: rect.width,
          overflowY: style.overflowY,
        };
      });
      expect(emptyContract.display, viewport.label).not.toBe("none");
      expect(emptyContract.width, viewport.label).toBeGreaterThan(0);
      expect(emptyContract.overflowY, viewport.label).toBe("auto");

      // US-14.16: widgets render in the rail and scroll independently of chat/page.
      await page.getByRole("textbox", { name: "메시지" }).fill("/widget");
      await page.getByRole("button", { name: "전송", exact: true }).click();
      await expect(rail.locator(".widget-frame")).toHaveCount(2, { timeout: 20_000 });
      const scrollContract = await page.evaluate(() => {
        const railElement = document.querySelector<HTMLElement>(".widget-rail");
        const drawer = document.querySelector<HTMLElement>(".chat-drawer");
        if (!railElement || !drawer) throw new Error("WidgetRail or chat drawer is missing");
        return {
          railOverflow: getComputedStyle(railElement).overflowY,
          drawerOverflow: getComputedStyle(drawer).overflowY,
          railScrollHeight: railElement.scrollHeight,
          railClientHeight: railElement.clientHeight,
          railScrollTop: railElement.scrollTop,
          drawerScrollTop: drawer.scrollTop,
          pageScrollTop: window.scrollY,
        };
      });
      expect(scrollContract.railOverflow, viewport.label).toBe("auto");
      expect(scrollContract.drawerOverflow, viewport.label).toBe("auto");
      expect(scrollContract.railScrollHeight, viewport.label).toBeGreaterThan(
        scrollContract.railClientHeight,
      );
      await rail.evaluate((element) => {
        element.scrollTop = 120;
      });
      await expect
        .poll(async () => rail.evaluate((element) => element.scrollTop))
        .toBeGreaterThan(0);
      const afterScroll = await page.evaluate(() => {
        const drawer = document.querySelector<HTMLElement>(".chat-drawer");
        if (!drawer) throw new Error("Chat drawer is missing");
        return { drawerScrollTop: drawer.scrollTop, pageScrollTop: window.scrollY };
      });
      expect(afterScroll.drawerScrollTop, viewport.label).toBe(scrollContract.drawerScrollTop);
      expect(afterScroll.pageScrollTop, viewport.label).toBe(scrollContract.pageScrollTop);

      // Archive the active conversation so the next form factor starts empty.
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
  } finally {
    scripted?.stop();
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});

test("Sidebar collapse narrows the layout rail to 27px on Desktop and Fold for app and settings shells (#593)", async ({
  page,
}) => {
  test.setTimeout(180_000);
  let child: ChildProcess | undefined;
  let meta: RealServerMeta | undefined;
  try {
    const harness = await startRealServerHarness();
    child = harness.child;
    meta = harness.meta;
    const origin = meta.origin;
    await page.setViewportSize({ width: 1280, height: 860 });
    await prepareOwnerAndProvider(page, meta);

    const waitForConnection = async () => {
      await expect(
        page.getByRole("navigation", { name: "주 메뉴" }).getByRole("status"),
      ).toHaveText(/정상/, { timeout: 20_000 });
    };

    // ---- Desktop (1280x860) /app: 220px expanded -> 27px collapsed ----
    await page.goto(`${origin}/app`);
    await waitForConnection();
    await waitForSidebarWidth(page, 220);
    const desktopExpanded = await readSidebarMetrics(page);
    expect(desktopExpanded.collapsed).toBe("false");
    expect(desktopExpanded.layoutCollapsed).toBe("false");
    expect(Math.abs(desktopExpanded.sidebar.width - 220)).toBeLessThanOrEqual(1);

    await page.getByRole("button", { name: "사이드바 접기" }).click();
    await waitForSidebarWidth(page, 27);
    const desktopCollapsed = await readSidebarMetrics(page);
    expect(desktopCollapsed.collapsed).toBe("true");
    expect(desktopCollapsed.layoutCollapsed).toBe("true");
    expect(Math.abs(desktopCollapsed.sidebar.width - 27)).toBeLessThanOrEqual(1);
    expect(
      Math.abs(desktopCollapsed.main.width - desktopExpanded.main.width - 193),
    ).toBeLessThanOrEqual(2);

    const expandButton = page.getByRole("button", { name: "사이드바 펼치기" });
    await expect(expandButton).toHaveAttribute("aria-expanded", "false");
    const collapseButton = page.getByRole("button", { name: "사이드바 접기" });
    await expect(collapseButton).toHaveCount(0);

    // Every nav link keeps its accessible name in the icon-only rail.
    await expect(page.locator(".app-sidebar .nav-item")).toHaveCount(10);
    await expect(page.locator('.app-sidebar a.nav-item[href="/app/history"]')).toHaveAttribute(
      "aria-label",
      "대화 이력",
    );
    await expect(
      page.locator('.app-sidebar a.nav-item[href="/settings/character"]'),
    ).toHaveAttribute("aria-label", "설정");
    const navLabels = await page
      .locator(".app-sidebar .nav-item")
      .evaluateAll((items) => items.map((item) => item.getAttribute("aria-label")));
    expect(navLabels).toHaveLength(10);
    for (const label of navLabels) {
      expect(label).not.toBeNull();
      expect(label).not.toBe("");
    }
    await expect(page.locator(".sidebar-pwa-button")).toHaveCount(1);
    expectRailFits(desktopCollapsed, "Desktop /app collapsed");
    await page.screenshot({
      path: "test-results/sidebar-collapsed-desktop.png",
      fullPage: true,
    });

    // Keyboard focus rings stay inside the 27px rail.
    const firstNavLink = page.locator(".app-sidebar .nav-item").first();
    await firstNavLink.focus();
    await page.keyboard.press("Shift+Tab");
    await expect(page.locator(".sidebar-collapse-button")).toBeFocused();
    expectFocusRingInsideRail(
      await readFocusRing(page, ".sidebar-collapse-button"),
      "Desktop collapsed collapse button",
    );
    await page.keyboard.press("Tab");
    await expect(firstNavLink).toBeFocused();
    expectFocusRingInsideRail(
      await readFocusRing(page, ".app-sidebar .nav-item"),
      "Desktop collapsed nav link",
    );

    // Collapsed nav items remain clickable. The status chip is hidden in the
    // icon-only rail, so readiness is checked through the main panel instead.
    await page.locator('.app-sidebar a.nav-item[href="/app/history"]').click();
    await expect(page).toHaveURL(/\/app\/history$/);
    await expect(page.locator("main.companion")).toBeVisible();
    await page.locator('.app-sidebar a.nav-item[href="/app"]').click();
    await expect(page).toHaveURL(/\/app$/);
    await expect(page.locator("main.companion")).toBeVisible();

    // Reload keeps the stored collapsed state and the 27px rail.
    await page.reload();
    await waitForSidebarWidth(page, 27);
    await expect(page.locator("main.companion")).toBeVisible();
    expect(await page.evaluate(() => window.localStorage.getItem("pda:sidebar-collapsed"))).toBe(
      "true",
    );
    const reloaded = await readSidebarMetrics(page);
    expect(reloaded.collapsed).toBe("true");
    expect(reloaded.layoutCollapsed).toBe("true");
    expect(Math.abs(reloaded.sidebar.width - 27)).toBeLessThanOrEqual(1);
    await expect(page.getByRole("button", { name: "사이드바 펼치기" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );

    // Re-expand restores Desktop 220px.
    await page.getByRole("button", { name: "사이드바 펼치기" }).click();
    await waitForSidebarWidth(page, 220);
    const desktopReexpanded = await readSidebarMetrics(page);
    expect(desktopReexpanded.collapsed).toBe("false");
    expect(desktopReexpanded.layoutCollapsed).toBe("false");
    expect(Math.abs(desktopReexpanded.sidebar.width - 220)).toBeLessThanOrEqual(1);
    await expect(page.getByRole("button", { name: "사이드바 접기" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );

    // ---- Fold (1024x768) /app: 200px expanded -> 27px collapsed ----
    await page.setViewportSize({ width: 1024, height: 768 });
    await waitForSidebarWidth(page, 200);
    const foldExpanded = await readSidebarMetrics(page);
    expect(foldExpanded.layoutCollapsed).toBe("false");
    expect(Math.abs(foldExpanded.sidebar.width - 200)).toBeLessThanOrEqual(1);

    await page.getByRole("button", { name: "사이드바 접기" }).click();
    await waitForSidebarWidth(page, 27);
    const foldCollapsed = await readSidebarMetrics(page);
    expect(foldCollapsed.collapsed).toBe("true");
    expect(foldCollapsed.layoutCollapsed).toBe("true");
    expect(Math.abs(foldCollapsed.sidebar.width - 27)).toBeLessThanOrEqual(1);
    expect(
      Math.abs(foldCollapsed.main.width - foldExpanded.main.width - 173),
    ).toBeLessThanOrEqual(2);
    expectRailFits(foldCollapsed, "Fold /app collapsed");

    await page.getByRole("button", { name: "사이드바 펼치기" }).click();
    await waitForSidebarWidth(page, 200);
    const foldReexpanded = await readSidebarMetrics(page);
    expect(foldReexpanded.collapsed).toBe("false");
    expect(foldReexpanded.layoutCollapsed).toBe("false");
    expect(Math.abs(foldReexpanded.sidebar.width - 200)).toBeLessThanOrEqual(1);
    await expect(page.getByRole("button", { name: "사이드바 접기" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );

    // ---- Settings shell (/settings/character): Desktop 220px -> 27px -> 220px ----
    await page.setViewportSize({ width: 1280, height: 860 });
    await page.goto(`${origin}/settings/character`);
    await expect(page.getByRole("heading", { name: "캐릭터 · 음성" })).toBeVisible({
      timeout: 20_000,
    });
    await expect(page.locator(".pda-settings-layout")).toHaveAttribute(
      "data-sidebar-collapsed",
      "false",
    );
    await waitForSidebarWidth(page, 220);
    const settingsDesktopExpanded = await readSidebarMetrics(page);
    expect(Math.abs(settingsDesktopExpanded.sidebar.width - 220)).toBeLessThanOrEqual(1);

    await page.getByRole("button", { name: "사이드바 접기" }).click();
    await waitForSidebarWidth(page, 27);
    const settingsDesktopCollapsed = await readSidebarMetrics(page);
    expect(settingsDesktopCollapsed.layoutCollapsed).toBe("true");
    expect(Math.abs(settingsDesktopCollapsed.sidebar.width - 27)).toBeLessThanOrEqual(1);
    expect(
      Math.abs(
        settingsDesktopCollapsed.main.width - settingsDesktopExpanded.main.width - 193,
      ),
    ).toBeLessThanOrEqual(2);
    expectRailFits(settingsDesktopCollapsed, "Desktop settings collapsed");

    await page.getByRole("button", { name: "사이드바 펼치기" }).click();
    await waitForSidebarWidth(page, 220);
    const settingsDesktopReexpanded = await readSidebarMetrics(page);
    expect(settingsDesktopReexpanded.layoutCollapsed).toBe("false");
    expect(Math.abs(settingsDesktopReexpanded.sidebar.width - 220)).toBeLessThanOrEqual(1);

    // ---- Settings shell: Fold 200px -> 27px -> 200px ----
    await page.setViewportSize({ width: 1024, height: 768 });
    await waitForSidebarWidth(page, 200);
    const settingsFoldExpanded = await readSidebarMetrics(page);
    expect(Math.abs(settingsFoldExpanded.sidebar.width - 200)).toBeLessThanOrEqual(1);

    await page.getByRole("button", { name: "사이드바 접기" }).click();
    await waitForSidebarWidth(page, 27);
    const settingsFoldCollapsed = await readSidebarMetrics(page);
    expect(settingsFoldCollapsed.layoutCollapsed).toBe("true");
    expect(Math.abs(settingsFoldCollapsed.sidebar.width - 27)).toBeLessThanOrEqual(1);
    expect(
      Math.abs(settingsFoldCollapsed.main.width - settingsFoldExpanded.main.width - 173),
    ).toBeLessThanOrEqual(2);
    expectRailFits(settingsFoldCollapsed, "Fold settings collapsed");

    await page.getByRole("button", { name: "사이드바 펼치기" }).click();
    await waitForSidebarWidth(page, 200);
    const settingsFoldReexpanded = await readSidebarMetrics(page);
    expect(settingsFoldReexpanded.layoutCollapsed).toBe("false");
    expect(Math.abs(settingsFoldReexpanded.sidebar.width - 200)).toBeLessThanOrEqual(1);

    // ---- Mobile (390x844): sidebar hidden, bottom tab bar preserved ----
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${origin}/app`);
    await waitForConnection();
    await expect(page.locator(".app-sidebar")).toBeHidden();
    await expect(page.locator(".mobile-tab-bar")).toBeVisible();
    const mobileMain = await page.locator("main.companion").boundingBox();
    expect(mobileMain).not.toBeNull();
    if (mobileMain) {
      expect(Math.abs(mobileMain.width - 390)).toBeLessThanOrEqual(1);
    }
    await expectNoHorizontalOverflow(page);

    // A stored collapsed preference never breaks the single-column mobile grid.
    await page.evaluate(() => window.localStorage.setItem("pda:sidebar-collapsed", "true"));
    await page.reload();
    await waitForConnection();
    await expect(page.locator(".app-sidebar")).toBeHidden();
    await expect(page.locator(".mobile-tab-bar")).toBeVisible();
    const mobileCollapsedMain = await page.locator("main.companion").boundingBox();
    expect(mobileCollapsedMain).not.toBeNull();
    if (mobileCollapsedMain) {
      expect(Math.abs(mobileCollapsedMain.width - 390)).toBeLessThanOrEqual(1);
    }
    await expectNoHorizontalOverflow(page);
  } finally {
    if (child !== undefined && meta !== undefined) {
      stopRealServerHarness(child, meta.workdir);
    }
  }
});
