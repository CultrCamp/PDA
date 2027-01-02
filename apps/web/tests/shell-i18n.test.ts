import assert from "node:assert/strict";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

// PushSubscriptionsSection is localized separately (issue #231 follow-up); isolate
// PwaStatusPanel's own copy so the no-Korean checks cover this wave's scope.
function stubPushSubscriptions() {
  const virtualId = "\0virtual:push-subscriptions-stub";
  return {
    name: "stub-push-subscriptions",
    enforce: "pre" as const,
    resolveId(source: string, importer: string | undefined) {
      if (
        importer !== undefined &&
        importer.replaceAll("\\", "/").endsWith("/src/PwaStatusPanel.tsx") &&
        (source === "./PushSubscriptionsSection" || source.endsWith("/PushSubscriptionsSection"))
      ) {
        return virtualId;
      }
      return null;
    },
    load(id: string) {
      if (id !== virtualId) return null;
      return [
        'import React from "react";',
        "export function PushSubscriptionsSection() {",
        '  return React.createElement("div", { "data-test-stub": "push-subscriptions" });',
        "}",
      ].join("\n");
    },
  };
}

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
  plugins: [stubPushSubscriptions()],
});

after(async () => {
  await vite.close();
});

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const pwaModule = await vite.ssrLoadModule("/src/pwa.ts");
const navigationModule = await vite.ssrLoadModule("/src/navigation.ts");
const shellUiModule = await vite.ssrLoadModule("/src/ui/shell.tsx");
const settingsHubModule = await vite.ssrLoadModule("/src/SettingsHub.tsx");
const settingsFrameModule = await vite.ssrLoadModule("/src/SettingsFrame.tsx");
const pwaPanelModule = await vite.ssrLoadModule("/src/PwaStatusPanel.tsx");
const timezoneContextModule = await vite.ssrLoadModule("/src/ServerTimezoneContext.tsx");
const timezoneSectionModule = await vite.ssrLoadModule("/src/ServerTimezoneSection.tsx");

const { setLocale, t: translate } = storeModule as {
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (key: string, params?: Record<string, string | number>) => string;
};

const { syncStatusLabel, detectInstallSupport } = pwaModule as {
  syncStatusLabel: (input: {
    online: boolean;
    connected: boolean;
    synced: boolean;
    reconnecting?: boolean;
  }) => string;
  detectInstallSupport: (env: {
    standalone: boolean;
    hasPromptEvent: boolean;
    userAgent: string;
    isSecureContext: boolean;
    serviceWorkerSupported: boolean;
  }) => { status: string; label: string; guidance: string };
};

const { settingsPageTitle } = navigationModule as {
  settingsPageTitle: (pathname: string) => string;
};

const { AppSidebar, MobileTabBar, SettingsSubNav, ReadySoonView } = shellUiModule as {
  AppSidebar: React.ComponentType<Record<string, unknown>>;
  MobileTabBar: React.ComponentType<Record<string, unknown>>;
  SettingsSubNav: React.ComponentType<Record<string, unknown>>;
  ReadySoonView: React.ComponentType<Record<string, unknown>>;
};

const { SettingsHub } = settingsHubModule as {
  SettingsHub: React.ComponentType<Record<string, unknown>>;
};

const { SettingsFrame } = settingsFrameModule as {
  SettingsFrame: React.ComponentType<Record<string, unknown>>;
};

const { PwaStatusPanel } = pwaPanelModule as {
  PwaStatusPanel: React.ComponentType<Record<string, unknown>>;
};

const { ServerTimezoneProvider } = timezoneContextModule as {
  ServerTimezoneProvider: React.ComponentType<{
    mode: "authenticated" | "unavailable";
    initialState?: {
      status: string;
      timezone: string | null;
      version: number | null;
      error: string | null;
    };
    children: React.ReactNode;
  }>;
};

const { ServerTimezoneSection } = timezoneSectionModule as {
  ServerTimezoneSection: React.ComponentType<Record<string, unknown>>;
};

const LOCALES: readonly SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];
const HANGUL = /[\uac00-\ud7af]/;

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

function stubDocument(lang = ""): {
  documentElement: { lang: string };
  restore: () => void;
} {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "document");
  const documentElement = { lang };
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    writable: true,
    value: { documentElement },
  });
  return {
    documentElement,
    restore: () => {
      if (descriptor) {
        Object.defineProperty(globalThis, "document", descriptor);
      } else {
        delete (globalThis as { document?: unknown }).document;
      }
    },
  };
}

function assertNoHangul(html: string, label: string): void {
  const match = HANGUL.exec(html);
  assert.equal(
    match,
    null,
    `${label} must not render hardcoded Korean: ${
      match ? html.slice(Math.max(0, match.index - 60), match.index + 60) : ""
    }`,
  );
}

function renderSidebar(): string {
  return renderToStaticMarkup(
    React.createElement(AppSidebar, {
      active: "chat",
      collapsed: false,
      onToggleCollapse: () => {},
      onNavigate: () => {},
      connection: { label: translate("pwa.connection.normal"), connected: true },
      pwaOpen: false,
      onOpenPwa: () => {},
    }),
  );
}

function renderMobileTabBar(): string {
  return renderToStaticMarkup(
    React.createElement(MobileTabBar, {
      active: "chat",
      onNavigate: () => {},
      connection: { label: translate("pwa.connection.offline"), connected: false },
    }),
  );
}

function renderSettingsHub(): string {
  return renderToStaticMarkup(
    React.createElement(SettingsHub, {
      authMode: translate("auth.mode.enabled"),
      authDisabled: false,
      online: true,
    }),
  );
}

function renderSettingsSubNav(): string {
  return renderToStaticMarkup(
    React.createElement(SettingsSubNav, {
      activePath: "/settings/character",
      onNavigate: () => {},
      meta: { "/settings/security": translate("auth.mode.enabled") },
    }),
  );
}

function renderSettingsFrame(): string {
  return renderToStaticMarkup(
    React.createElement(SettingsFrame, {
      page: "/settings/character",
      title: settingsPageTitle("/settings/character"),
      meta: {},
      connection: { label: translate("pwa.connection.normal"), connected: true },
      sidebarCollapsed: false,
      onToggleSidebar: () => {},
      mobileTopBar: React.createElement(
        "div",
        { className: "mobile-top-stub" },
        translate("settings.title"),
      ),
      children: React.createElement(
        "p",
        null,
        translate("settings.nav.character"),
      ),
    }),
  );
}

function renderReadySoonView(): string {
  return renderToStaticMarkup(
    React.createElement(ReadySoonView, { title: translate("nav.calendar") }),
  );
}

function renderServerTimezoneSection(): string {
  return renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      {
        mode: "authenticated",
        initialState: {
          status: "ready",
          timezone: "Asia/Seoul",
          version: 1,
          error: null,
        },
      },
      React.createElement(ServerTimezoneSection),
    ),
  );
}

function renderPwaStatusPanel(): string {
  const installInfo = detectInstallSupport({
    standalone: false,
    hasPromptEvent: true,
    userAgent: "Mozilla/5.0 Chrome/130.0",
    isSecureContext: true,
    serviceWorkerSupported: true,
  });
  return renderToStaticMarkup(
    React.createElement(PwaStatusPanel, {
      open: true,
      onClose: () => {},
      installInfo,
      onInstall: async () => {},
      installing: false,
      installFeedback: translate("pwa.install.inProgress"),
      swRegistered: false,
      swUpdateAvailable: true,
      onApplySwUpdate: () => {},
      online: true,
      connected: true,
      synced: true,
      reconnecting: false,
      capabilities: { secureContext: true, serviceWorkerSupported: true },
      connectionLabel: translate("pwa.connection.connected"),
      activeTransport: "ws",
      transportPreference: "auto",
      onTransportChange: () => {},
      backendMode: "degraded",
      onResync: () => {},
    }),
  );
}

function renderShellSample(): string {
  return renderToStaticMarkup(
    React.createElement(
      SettingsFrame,
      {
        page: "/settings",
        title: settingsPageTitle("/settings"),
        meta: {},
        connection: { label: translate("pwa.connection.normal"), connected: true },
        sidebarCollapsed: false,
        onToggleSidebar: () => {},
        mobileTopBar: React.createElement("div", null, translate("settings.title")),
      },
      React.createElement(ReadySoonView, { title: settingsPageTitle("/settings") }),
    ),
  );
}

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function assertIncludesAll(
  markup: string,
  keys: readonly string[],
  label: string,
): void {
  for (const key of keys) {
    const value = translate(key);
    assert.ok(
      markup.includes(escapeHtml(value)),
      `${label} must render ${key} (${value}): ${markup.slice(0, 400)}`,
    );
  }
}

test("shell and PWA components render localized copy in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const sidebar = renderSidebar();
    assertIncludesAll(
      sidebar,
      [
        "shell.mainMenu",
        "shell.sidebarCollapse",
        "nav.chat",
        "nav.history",
        "nav.inbox",
        "nav.calendar",
        "nav.tasks",
        "nav.agentic",
        "nav.server",
        "nav.memory",
        "nav.knowledge",
        "settings.title",
        "pwa.panel.open",
        "pwa.connection.normal",
      ],
      label("AppSidebar"),
    );

    const tabBar = renderMobileTabBar();
    assertIncludesAll(
      tabBar,
      [
        "shell.mainMenu",
        "nav.chat",
        "nav.inbox",
        "nav.calendar",
        "nav.server",
        "nav.more",
        "pwa.connection.offline",
      ],
      label("MobileTabBar"),
    );

    const hub = renderSettingsHub();
    assertIncludesAll(
      hub,
      [
        "settings.hub.activeCharacter",
        "settings.hub.noActiveCharacter",
        "settings.hub.connectionStatus",
        "auth.status.online",
        "auth.mode.enabled",
        "settings.hub.activeColorScheme",
        "settings.hub.colorScheme",
        "settings.group.companion",
        "settings.group.ai",
        "settings.group.automation",
        "settings.group.security",
        "settings.nav.character",
        "settings.nav.backup",
        "settings.license",
      ],
      label("SettingsHub"),
    );

    const subnav = renderSettingsSubNav();
    assertIncludesAll(
      subnav,
      [
        "settings.menu",
        "settings.group.companion",
        "settings.group.security",
        "settings.nav.character",
        "settings.nav.security",
        "settings.nav.backup",
        "settings.license",
        "auth.mode.enabled",
      ],
      label("SettingsSubNav"),
    );

    const frame = renderSettingsFrame();
    assertIncludesAll(
      frame,
      [
        "settings.title",
        "settings.nav.character",
        "settings.menu",
        "shell.mainMenu",
        "pwa.connection.normal",
      ],
      label("SettingsFrame"),
    );

    const readySoon = renderReadySoonView();
    assertIncludesAll(readySoon, ["nav.calendar", "shell.readySoon"], label("ReadySoonView"));

    const timezone = renderServerTimezoneSection();
    assertIncludesAll(
      timezone,
      [
        "server.timezone.title",
        "server.timezone.currentLabel",
        "server.timezone.label",
        "server.timezone.save",
        "timezone.openList",
      ],
      label("ServerTimezoneSection"),
    );

    const panel = renderPwaStatusPanel();
    assertIncludesAll(
      panel,
      [
        "pwa.panel.title",
        "pwa.panel.closeLabel",
        "pwa.panel.close",
        "pwa.install.sectionTitle",
        "pwa.install.promptReadyLabel",
        "pwa.install.promptReadyGuidance",
        "pwa.offline.preparing",
        "pwa.install.note",
        "pwa.install.button",
        "pwa.install.inProgress",
        "pwa.update.available",
        "pwa.update.apply",
        "pwa.push.sectionTitle",
        "pwa.stream.sectionTitle",
        "pwa.stream.network",
        "pwa.stream.online",
        "pwa.stream.realtimeStatus",
        "pwa.connection.connected",
        "pwa.stream.connectionMethod",
        "pwa.stream.transportWs",
        "pwa.stream.syncStatus",
        "pwa.sync.latest",
        "pwa.stream.serverStatus",
        "pwa.stream.serverDegraded",
        "pwa.stream.transportAuto",
        "pwa.stream.resync",
      ],
      label("PwaStatusPanel"),
    );
    assert.ok(
      panel.includes('data-test-stub="push-subscriptions"'),
      `${locale} PwaStatusPanel isolates the out-of-scope PushSubscriptionsSection copy`,
    );

    assert.equal(
      syncStatusLabel({ online: false, connected: true, synced: true }),
      translate("pwa.sync.offline"),
      `${locale} syncStatusLabel offline`,
    );
    assert.equal(
      syncStatusLabel({ online: true, connected: false, synced: true }),
      translate("pwa.sync.disconnected"),
      `${locale} syncStatusLabel disconnected`,
    );
    assert.equal(
      syncStatusLabel({ online: true, connected: false, synced: false, reconnecting: true }),
      translate("pwa.sync.reconnecting"),
      `${locale} syncStatusLabel reconnecting`,
    );
    assert.equal(
      syncStatusLabel({ online: true, connected: true, synced: false }),
      translate("pwa.sync.checking"),
      `${locale} syncStatusLabel checking`,
    );
    assert.equal(
      syncStatusLabel({ online: true, connected: true, synced: true }),
      translate("pwa.sync.latest"),
      `${locale} syncStatusLabel latest`,
    );

    const installed = detectInstallSupport({
      standalone: true,
      hasPromptEvent: false,
      userAgent: "Mozilla/5.0",
      isSecureContext: true,
      serviceWorkerSupported: true,
    });
    assert.equal(installed.status, "installed");
    assert.equal(installed.label, translate("pwa.install.installedLabel"));
    assert.equal(installed.guidance, translate("pwa.install.installedGuidance"));

    const promptReady = detectInstallSupport({
      standalone: false,
      hasPromptEvent: true,
      userAgent: "Mozilla/5.0 Chrome/130.0",
      isSecureContext: true,
      serviceWorkerSupported: true,
    });
    assert.equal(promptReady.status, "prompt-ready");
    assert.equal(promptReady.label, translate("pwa.install.promptReadyLabel"));
    assert.equal(promptReady.guidance, translate("pwa.install.promptReadyGuidance"));

    const iosManual = detectInstallSupport({
      standalone: false,
      hasPromptEvent: false,
      userAgent:
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1",
      isSecureContext: true,
      serviceWorkerSupported: true,
    });
    assert.equal(iosManual.status, "ios-manual");
    assert.equal(iosManual.label, translate("pwa.install.iosManualLabel"));
    assert.equal(iosManual.guidance, translate("pwa.install.iosManualGuidance"));

    const unsupportedSecure = detectInstallSupport({
      standalone: false,
      hasPromptEvent: false,
      userAgent: "Mozilla/5.0 Firefox/132.0",
      isSecureContext: true,
      serviceWorkerSupported: true,
    });
    assert.equal(unsupportedSecure.status, "unsupported");
    assert.equal(unsupportedSecure.label, translate("pwa.install.unsupportedLabel"));
    assert.equal(unsupportedSecure.guidance, translate("pwa.install.unsupportedGuidance"));

    const unsupportedInsecure = detectInstallSupport({
      standalone: false,
      hasPromptEvent: false,
      userAgent: "Mozilla/5.0 Firefox/132.0",
      isSecureContext: false,
      serviceWorkerSupported: false,
    });
    assert.equal(unsupportedInsecure.status, "unsupported");
    assert.equal(unsupportedInsecure.label, translate("pwa.install.unsupportedLabel"));
    assert.equal(
      unsupportedInsecure.guidance,
      translate("pwa.install.unsupportedGuidanceInsecure"),
    );

    assert.equal(settingsPageTitle("/settings"), translate("settings.title"));
    assert.equal(
      settingsPageTitle("/settings/character"),
      translate("settings.nav.character"),
    );
    assert.equal(
      settingsPageTitle("/settings/character/voice"),
      translate("settings.nav.character"),
    );
    assert.equal(settingsPageTitle("/settings/backup"), translate("settings.nav.backup"));
    assert.equal(settingsPageTitle("/licenses"), translate("settings.license"));
    assert.equal(settingsPageTitle("/setup"), translate("setup.title"));
    assert.equal(settingsPageTitle("/unknown"), translate("settings.title"));

    if (locale === "ko") {
      assert.match(sidebar, /대화/);
      assert.match(panel, /앱 설치 및 연결 상태/);
      assert.equal(
        syncStatusLabel({ online: true, connected: true, synced: true }),
        "최신",
      );
      assert.equal(installed.label, "앱 설치됨");
      assert.equal(
        installed.guidance,
        "설치된 PWA 모드로 실행 중입니다. 오프라인에서는 정적 화면만 유지됩니다.",
      );
    } else {
      assertNoHangul(sidebar, label("AppSidebar"));
      assertNoHangul(tabBar, label("MobileTabBar"));
      assertNoHangul(hub, label("SettingsHub"));
      assertNoHangul(subnav, label("SettingsSubNav"));
      assertNoHangul(frame, label("SettingsFrame"));
      assertNoHangul(readySoon, label("ReadySoonView"));
      assertNoHangul(timezone, label("ServerTimezoneSection"));
      assertNoHangul(panel, label("PwaStatusPanel"));
      for (const value of [
        syncStatusLabel({ online: false, connected: true, synced: true }),
        syncStatusLabel({ online: true, connected: false, synced: true }),
        syncStatusLabel({ online: true, connected: false, synced: false, reconnecting: true }),
        syncStatusLabel({ online: true, connected: true, synced: false }),
        syncStatusLabel({ online: true, connected: true, synced: true }),
        installed.label,
        installed.guidance,
        promptReady.label,
        promptReady.guidance,
        iosManual.label,
        iosManual.guidance,
        unsupportedSecure.label,
        unsupportedSecure.guidance,
        unsupportedInsecure.guidance,
        settingsPageTitle("/settings"),
        settingsPageTitle("/settings/character"),
        settingsPageTitle("/licenses"),
      ]) {
        assert.equal(HANGUL.test(value), false, `${locale} must not contain Korean copy: ${value}`);
      }
    }
  }
});

test("switching locale updates html lang and rendered shell output immediately without reload", () => {
  const doc = stubDocument("ko");
  try {
    setLocale("ko", { persistCache: false });
    assert.equal(doc.documentElement.lang, "ko");
    const koMarkup = renderShellSample();
    assert.ok(koMarkup.includes("설정"));
    assert.ok(koMarkup.includes("준비 중입니다."));

    setLocale("en", { persistCache: false });
    assert.equal(doc.documentElement.lang, "en");
    const enMarkup = renderShellSample();
    assert.ok(enMarkup.includes("Settings"));
    assert.ok(enMarkup.includes("Coming soon."));
    assertNoHangul(enMarkup, "en shell sample after setLocale");

    setLocale("ja", { persistCache: false });
    assert.equal(doc.documentElement.lang, "ja");
    const jaMarkup = renderShellSample();
    assert.ok(jaMarkup.includes("設定"));
    assert.ok(jaMarkup.includes("準備中です。"));
    assertNoHangul(jaMarkup, "ja shell sample after setLocale");
  } finally {
    doc.restore();
  }
});
