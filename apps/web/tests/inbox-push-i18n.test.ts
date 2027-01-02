import assert from "node:assert/strict";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";

const LOCALES: readonly SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];
const HANGUL = /[\uac00-\ud7af]/;

const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const inboxViewModule = await vite.ssrLoadModule("/src/InboxView.tsx");
const pushSectionModule = await vite.ssrLoadModule("/src/PushSubscriptionsSection.tsx");
const policyModule = await vite.ssrLoadModule("/src/notificationPolicy.ts");
const notificationsModule = await vite.ssrLoadModule("/src/notifications.ts");
const timezoneContextModule = await vite.ssrLoadModule("/src/ServerTimezoneContext.tsx");
const chatModule = await vite.ssrLoadModule("/src/chat.ts");

const { setLocale, t: translate } = storeModule as {
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (key: string, params?: Record<string, string | number>) => string;
};

const { InboxView } = inboxViewModule as {
  InboxView: React.ComponentType<Record<string, unknown>>;
};

const { PushSubscriptionsSection } = pushSectionModule as {
  PushSubscriptionsSection: React.ComponentType<Record<string, unknown>>;
};

const {
  isAllowlistedDeepLink,
  readPushSupport,
  safeReturnPath,
  urlBase64ToUint8Array,
} = policyModule as {
  isAllowlistedDeepLink: (value: string | null | undefined) => boolean;
  readPushSupport: () => {
    permission: "granted" | "denied" | "default" | "unsupported";
    supported: boolean;
    reason: string;
  };
  safeReturnPath: (pathname: string, search?: string, hash?: string) => string;
  urlBase64ToUint8Array: (value: string) => Uint8Array;
};

const { describeError, subscribeForWebPush } = notificationsModule as {
  describeError: (reason: unknown) => string;
  subscribeForWebPush: (
    registration: ServiceWorkerRegistration | null,
    deviceId: string,
  ) => Promise<unknown>;
};

const { ChatRequestError } = chatModule as {
  ChatRequestError: new (
    status: number,
    message: string,
    code?: string,
    reason?: string | null,
  ) => Error & { status: number; code: string };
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

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

function escapeHtml(value: string): string {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#x27;");
}

function assertNoHangul(markup: string, label: string): void {
  const match = HANGUL.exec(markup);
  assert.equal(
    match,
    null,
    `${label} must not render hardcoded Korean: ${
      match ? markup.slice(Math.max(0, match.index - 60), match.index + 60) : ""
    }`,
  );
}

function assertIncludes(markup: string, value: string, label: string): void {
  assert.ok(
    markup.includes(escapeHtml(value)),
    `${label} must render "${value}": ${markup.slice(0, 500)}`,
  );
}

function renderInbox(
  props: Record<string, unknown> = {},
  timezoneStatus: "ready" | "loading" = "ready",
): string {
  const initialState =
    timezoneStatus === "ready"
      ? { status: "ready", timezone: "Asia/Seoul", version: 1, error: null }
      : { status: "loading", timezone: null, version: null, error: null };
  return renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      { mode: "authenticated", initialState },
      React.createElement(InboxView, {
        online: true,
        backendMode: "normal",
        ...props,
      }),
    ),
  );
}

function renderPushSection(): string {
  return renderToStaticMarkup(React.createElement(PushSubscriptionsSection));
}

type BrowserGlobalsInput = {
  readonly notification?: { permission: "granted" | "denied" | "default" } | null;
  readonly requestPermission?: () => Promise<string>;
  readonly pushManager?: boolean;
  readonly secure?: boolean;
  readonly fetchImpl?: typeof fetch;
};

function installBrowserGlobals(input: BrowserGlobalsInput): () => void {
  const saved = new Map<string, PropertyDescriptor | undefined>();
  const override = (name: string, value: unknown) => {
    if (!saved.has(name)) {
      saved.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    }
    Object.defineProperty(globalThis, name, {
      configurable: true,
      writable: true,
      value,
    });
  };
  const windowValue: Record<string, unknown> = {
    isSecureContext: input.secure ?? true,
  };
  if (input.notification) windowValue.Notification = {};
  if (input.pushManager) windowValue.PushManager = function PushManager() {};
  override("window", windowValue);
  override("navigator", { serviceWorker: {} });
  if (input.notification) {
    override("Notification", {
      permission: input.notification.permission,
      requestPermission:
        input.requestPermission ?? (async () => input.notification!.permission),
    });
  }
  if (input.fetchImpl) override("fetch", input.fetchImpl);
  return () => {
    for (const [name, descriptor] of saved) {
      if (descriptor) {
        Object.defineProperty(globalThis, name, descriptor);
      } else {
        delete (globalThis as Record<string, unknown>)[name];
      }
    }
  };
}

function withBrowserGlobals<T>(input: BrowserGlobalsInput, run: () => T): T {
  const restore = installBrowserGlobals(input);
  try {
    return run();
  } finally {
    restore();
  }
}

async function withBrowserGlobalsAsync<T>(
  input: BrowserGlobalsInput,
  run: () => Promise<T>,
): Promise<T> {
  const restore = installBrowserGlobals(input);
  try {
    return await run();
  } finally {
    restore();
  }
}

test("InboxView and PushSubscriptionsSection render localized copy in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const inboxReady = renderInbox();
    for (const key of [
      "inbox.title",
      "inbox.refresh",
      "inbox.filter.label",
      "inbox.filter.title",
      "inbox.filter.severity",
      "inbox.filter.readStatus",
      "inbox.filter.ackStatus",
      "inbox.filter.all",
      "inbox.devicePushTitle",
      "inbox.devicePushNote",
      "inbox.policyTitle",
      "inbox.policyLoading",
      "inbox.quietToggleOn",
      "inbox.testTitle",
      "inbox.loading",
      "inbox.selectHint",
      "push.reason.notBrowser",
    ]) {
      assertIncludes(inboxReady, translate(key), label(`InboxView ready ${key}`));
    }

    const inboxOffline = renderInbox({ online: false });
    for (const key of ["inbox.offlineNotice", "inbox.reconnect"]) {
      assertIncludes(inboxOffline, translate(key), label(`InboxView offline ${key}`));
    }

    const inboxDegraded = renderInbox({ backendMode: "degraded" });
    for (const key of ["inbox.degradedNotice", "inbox.viewRecovery"]) {
      assertIncludes(inboxDegraded, translate(key), label(`InboxView degraded ${key}`));
    }

    const inboxDetail = renderInbox({ notificationId: "notification-1" });
    for (const key of ["inbox.detailTitle", "inbox.title", "inbox.selectHint"]) {
      assertIncludes(inboxDetail, translate(key), label(`InboxView detail ${key}`));
    }

    const inboxTimezoneLoading = renderInbox({}, "loading");
    assertIncludes(
      inboxTimezoneLoading,
      translate("server.timezone.checking"),
      label("InboxView timezone loading"),
    );

    const pushSection = renderPushSection();
    for (const key of [
      "push.permission.unsupported",
      "push.reason.notBrowser",
      "push.listLoading",
      "push.enable",
      "push.fallbackBefore",
      "push.fallbackAfter",
    ]) {
      assertIncludes(pushSection, translate(key), label(`PushSubscriptionsSection ${key}`));
    }

    if (locale === "ko") {
      assert.ok(inboxReady.includes("인박스"));
      assert.ok(pushSection.includes("이 기기에서 Web Push 켜기"));
    } else {
      assertNoHangul(inboxReady, label("InboxView ready"));
      assertNoHangul(inboxOffline, label("InboxView offline"));
      assertNoHangul(inboxDegraded, label("InboxView degraded"));
      assertNoHangul(inboxDetail, label("InboxView detail"));
      assertNoHangul(inboxTimezoneLoading, label("InboxView timezone loading"));
      assertNoHangul(pushSection, label("PushSubscriptionsSection"));
    }
  }
});

test("notificationPolicy helpers localize push support reasons and stay locale-independent otherwise", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const support = readPushSupport();
    assert.equal(support.permission, "unsupported", label("permission"));
    assert.equal(support.supported, false, label("supported"));
    assert.equal(
      support.reason,
      translate("push.reason.notBrowser"),
      label("notBrowser reason"),
    );

    assert.equal(isAllowlistedDeepLink("/app/inbox"), true, label("allowlist valid"));
    assert.equal(
      isAllowlistedDeepLink("https://evil.example/x"),
      false,
      label("allowlist external"),
    );
    assert.equal(isAllowlistedDeepLink("/app/../x"), false, label("allowlist traversal"));
    assert.equal(
      safeReturnPath("/app/inbox", "?tab=1", "#top"),
      "/app/inbox?tab=1#top",
      label("safeReturnPath valid"),
    );
    assert.equal(safeReturnPath("/login"), "/app", label("safeReturnPath fallback"));
    assert.deepEqual(
      Array.from(urlBase64ToUint8Array("AQID_w")),
      [1, 2, 3, 255],
      label("urlBase64ToUint8Array"),
    );

    if (locale === "ko") {
      assert.equal(support.reason, "브라우저 환경이 아닙니다.");
    } else {
      assert.equal(
        HANGUL.test(support.reason),
        false,
        `${label("reason")}: ${support.reason}`,
      );
    }

    const reasons = withBrowserGlobals(
      { notification: null, pushManager: true, secure: true },
      () => readPushSupport(),
    );
    assert.equal(reasons.permission, "unsupported", label("no Notification permission"));
    assert.equal(
      reasons.reason,
      translate("push.reason.unsupported"),
      label("unsupported reason"),
    );

    const noPushManager = withBrowserGlobals(
      { notification: { permission: "granted" }, pushManager: false, secure: true },
      () => readPushSupport(),
    );
    assert.equal(
      noPushManager.reason,
      translate("push.reason.noPushManager"),
      label("noPushManager reason"),
    );

    const insecure = withBrowserGlobals(
      { notification: { permission: "granted" }, pushManager: true, secure: false },
      () => readPushSupport(),
    );
    assert.equal(
      insecure.reason,
      translate("push.reason.insecure"),
      label("insecure reason"),
    );

    for (const permission of ["granted", "denied", "default"] as const) {
      const result = withBrowserGlobals(
        { notification: { permission }, pushManager: true, secure: true },
        () => readPushSupport(),
      );
      assert.equal(result.permission, permission, label(`${permission} permission`));
      assert.equal(result.supported, true, label(`${permission} supported`));
      assert.equal(
        result.reason,
        translate(`push.reason.${permission}`),
        label(`${permission} reason`),
      );
      if (locale !== "ko") {
        assert.equal(
          HANGUL.test(result.reason),
          false,
          `${label(`${permission} reason`)}: ${result.reason}`,
        );
      }
    }
  }
});

test("notifications client fallback messages localize while server messages stay verbatim", async () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const label = (name: string) => `${locale} ${name}`;

    const fallback = describeError({ unexpected: true });
    assert.equal(
      fallback,
      translate("notifications.error.loadFallback"),
      label("describeError fallback"),
    );
    if (locale !== "ko") {
      assert.equal(HANGUL.test(fallback), false, `${label("fallback")}: ${fallback}`);
    }

    const serverMessage = "Server rejected the request: mailbox unavailable";
    assert.equal(describeError(new Error(serverMessage)), serverMessage, label("Error verbatim"));
    const koreanServerMessage = "서버 오류 원문 유지";
    assert.equal(
      describeError(new Error(koreanServerMessage)),
      koreanServerMessage,
      label("Korean Error verbatim"),
    );
    const requestError = new ChatRequestError(409, serverMessage, "conflict");
    assert.equal(
      describeError(requestError),
      `conflict: ${serverMessage}`,
      label("ChatRequestError verbatim"),
    );

    await assert.rejects(
      subscribeForWebPush(null, "device-1"),
      (reason: unknown) =>
        reason instanceof Error &&
        reason.message === translate("push.reason.notBrowser"),
      label("subscribeForWebPush unsupported"),
    );

    await assert.rejects(
      withBrowserGlobalsAsync(
        { notification: { permission: "granted" }, pushManager: true, secure: true },
        () => subscribeForWebPush(null, "device-1"),
      ),
      (reason: unknown) =>
        reason instanceof Error &&
        reason.message === translate("push.error.serviceWorker"),
      label("subscribeForWebPush serviceWorker"),
    );

    await assert.rejects(
      withBrowserGlobalsAsync(
        {
          notification: { permission: "default" },
          requestPermission: async () => "denied",
          pushManager: true,
          secure: true,
        },
        () =>
          subscribeForWebPush(
            {} as unknown as ServiceWorkerRegistration,
            "device-1",
          ),
      ),
      (reason: unknown) =>
        reason instanceof Error &&
        reason.message === translate("push.error.permissionDenied"),
      label("subscribeForWebPush permissionDenied"),
    );

    const fakeFetch = (async () =>
      new Response(
        JSON.stringify({ public_key: "", configured: false }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      )) as unknown as typeof fetch;
    await assert.rejects(
      withBrowserGlobalsAsync(
        {
          notification: { permission: "default" },
          requestPermission: async () => "granted",
          pushManager: true,
          secure: true,
          fetchImpl: fakeFetch,
        },
        () =>
          subscribeForWebPush(
            {} as unknown as ServiceWorkerRegistration,
            "device-1",
          ),
      ),
      (reason: unknown) =>
        reason instanceof Error &&
        reason.message === translate("push.error.vapidMissing"),
      label("subscribeForWebPush vapidMissing"),
    );

    const configuredFetch = (async () =>
      new Response(
        JSON.stringify({ public_key: "AQID", configured: true }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      )) as unknown as typeof fetch;
    const fakeRegistration = {
      pushManager: {
        getSubscription: async () => null,
        subscribe: async () => ({
          toJSON: () => ({ endpoint: "", keys: {} }),
        }),
      },
    } as unknown as ServiceWorkerRegistration;
    await assert.rejects(
      withBrowserGlobalsAsync(
        {
          notification: { permission: "default" },
          requestPermission: async () => "granted",
          pushManager: true,
          secure: true,
          fetchImpl: configuredFetch,
        },
        () => subscribeForWebPush(fakeRegistration, "device-1"),
      ),
      (reason: unknown) =>
        reason instanceof Error &&
        reason.message === translate("push.error.noSubscription"),
      label("subscribeForWebPush noSubscription"),
    );
  }
});
