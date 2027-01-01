import assert from "node:assert/strict";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";
type ServerLocaleView = {
  locale: SupportedLocale | null;
  version: number | null;
  supported: SupportedLocale[];
};
type ServerLocaleUpdateView = { locale: SupportedLocale; version: number };
type ServerLocaleFieldError = { field: string; code: string; message: string };
type ServerLocaleState = {
  status: string;
  locale: SupportedLocale | null;
  version: number | null;
  error: string | null;
};
type ServerLocaleRequestErrorInstance = Error & {
  code: string;
  status: number;
  fields: ServerLocaleFieldError[];
  hasServerMessage: boolean;
  fieldMessage: (field: string) => string | undefined;
};
type SetupStatus = {
  completed: boolean;
  schema_version: number;
  config_file: string;
  config_error: string | null;
  provider_ready: boolean;
  server: {
    origin: string;
    timezone: string;
    auth_mode: "enforce" | "disabled";
    postgres: {
      host: string;
      port: number;
      database: string;
      username: string;
      has_password: boolean;
      sslmode: string | null;
    };
    redis: null;
  };
};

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

const apiModule = await vite.ssrLoadModule("/src/serverLocaleApi.ts");
const contextModule = await vite.ssrLoadModule("/src/ServerLocaleContext.tsx");
const sectionModule = await vite.ssrLoadModule("/src/ServerLocaleSection.tsx");
const settingsModule = await vite.ssrLoadModule("/src/ServerSettings.tsx");
const timezoneContextModule = await vite.ssrLoadModule("/src/ServerTimezoneContext.tsx");
const i18nModule = await vite.ssrLoadModule("/src/i18n/index.ts");
const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");

const {
  readServerLocale,
  updateServerLocale,
  ServerLocaleRequestError,
} = apiModule as {
  readServerLocale: (signal?: AbortSignal) => Promise<ServerLocaleView>;
  updateServerLocale: (input: {
    locale: SupportedLocale;
    expected_version: number;
  }) => Promise<ServerLocaleUpdateView>;
  ServerLocaleRequestError: new (
    code: string,
    message: string,
    status: number,
    fields?: ServerLocaleFieldError[],
    hasServerMessage?: boolean,
  ) => ServerLocaleRequestErrorInstance;
};

const {
  initialServerLocaleState,
  serverLocaleReducer,
  ServerLocaleProvider,
} = contextModule as {
  initialServerLocaleState: (
    mode?: "authenticated" | "unavailable",
  ) => ServerLocaleState;
  serverLocaleReducer: (
    state: ServerLocaleState,
    action: Record<string, unknown>,
  ) => ServerLocaleState;
  ServerLocaleProvider: React.ComponentType<{
    mode?: "authenticated" | "unavailable";
    children: React.ReactNode;
    initialState?: ServerLocaleState;
  }>;
};

const { ServerLocaleSection, ServerLocaleSectionView, localeSaveError } =
  sectionModule as {
    ServerLocaleSection: React.ComponentType;
    ServerLocaleSectionView: React.ComponentType<{
      state: ServerLocaleState;
      onSaved: (view: ServerLocaleUpdateView) => void;
      onRefresh: () => Promise<unknown>;
    }>;
    localeSaveError: (
      failure: unknown,
      translate: (key: string, params?: Record<string, string | number>) => string,
    ) => { kind: string; message: string };
  };

const { ServerSettings } = settingsModule as {
  ServerSettings: React.ComponentType<{
    status: SetupStatus | null | undefined;
    onRefresh: () => Promise<void>;
  }>;
};

const { ServerTimezoneProvider } = timezoneContextModule as {
  ServerTimezoneProvider: React.ComponentType<{
    mode: "authenticated" | "unavailable";
    children: React.ReactNode;
    initialState?: {
      status: string;
      timezone: string | null;
      version: number | null;
      error: string | null;
    };
  }>;
};

const { initializeLocaleFromServer } = i18nModule as {
  initializeLocaleFromServer: (
    fetcher?: (
      input: RequestInfo | URL,
      init?: RequestInit,
    ) => Promise<Response>,
  ) => Promise<SupportedLocale>;
};

const { getLocale, setLocale, t } = storeModule as {
  getLocale: () => SupportedLocale;
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (
    key: string,
    params?: Record<string, string | number>,
    locale?: SupportedLocale,
  ) => string;
};

const SUPPORTED: SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

type FetchCall = { url: string; init: RequestInit | undefined };

async function withFetch<T>(
  handler: (
    url: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response,
  run: (calls: FetchCall[]) => Promise<T>,
): Promise<T> {
  const original = globalThis.fetch;
  const calls: FetchCall[] = [];
  globalThis.fetch = (async (input: unknown, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.toString()
          : (input as { url: string }).url;
    calls.push({ url, init });
    return handler(url, init);
  }) as typeof fetch;
  try {
    return await run(calls);
  } finally {
    globalThis.fetch = original;
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function stubDocument(options: { cookie?: string; lang?: string } = {}): {
  documentElement: { lang: string };
  restore: () => void;
} {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "document");
  const documentElement = { lang: options.lang ?? "" };
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    writable: true,
    value: { cookie: options.cookie ?? "", documentElement },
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

function stubStorage(initial: Record<string, string> = {}): {
  storage: {
    getItem: (key: string) => string | null;
    setItem: (key: string, value: string) => void;
  };
  data: Map<string, string>;
  restore: () => void;
} {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const data = new Map(Object.entries(initial));
  const storage = {
    getItem: (key: string) => (data.has(key) ? data.get(key)! : null),
    setItem: (key: string, value: string) => {
      data.set(key, String(value));
    },
  };
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    writable: true,
    value: storage,
  });
  return {
    storage,
    data,
    restore: () => {
      if (descriptor) {
        Object.defineProperty(globalThis, "localStorage", descriptor);
      } else {
        delete (globalThis as { localStorage?: unknown }).localStorage;
      }
    },
  };
}

function stubNavigator(languages: readonly string[]): { restore: () => void } {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    writable: true,
    value: { languages, language: languages[0] ?? "" },
  });
  return {
    restore: () => {
      if (descriptor) {
        Object.defineProperty(globalThis, "navigator", descriptor);
      } else {
        delete (globalThis as { navigator?: unknown }).navigator;
      }
    },
  };
}

function setupStatus(): SetupStatus {
  return {
    completed: false,
    schema_version: 1,
    config_file: "config.yaml",
    config_error: null,
    provider_ready: false,
    server: {
      origin: "https://testserver",
      timezone: "Asia/Seoul",
      auth_mode: "enforce",
      postgres: {
        host: "db.example.test",
        port: 5432,
        database: "app",
        username: "app",
        has_password: true,
        sslmode: null,
      },
      redis: null,
    },
  };
}

test("readServerLocale requests the public endpoint without CSRF and parses setup mode", async () => {
  await withFetch(
    () => jsonResponse({ locale: null, version: null, supported: SUPPORTED }),
    async (calls) => {
      const view = await readServerLocale();
      assert.deepEqual(view, {
        locale: null,
        version: null,
        supported: SUPPORTED,
      });
      assert.equal(calls.length, 1);
      const call = calls[0];
      assert.equal(call.url, "/api/v1/settings/locale");
      assert.equal(call.init?.method, "GET");
      assert.equal(call.init?.cache, "no-store");
      const headers = new Headers(call.init?.headers);
      assert.equal(headers.get("X-CSRF-Token"), null);
    },
  );

  await withFetch(
    () => jsonResponse({ locale: "ja", version: 3, supported: SUPPORTED }),
    async () => {
      assert.deepEqual(await readServerLocale(), {
        locale: "ja",
        version: 3,
        supported: SUPPORTED,
      });
    },
  );
});

test("readServerLocale rejects malformed or unsupported responses", async () => {
  for (const payload of [
    { locale: "fr", version: 1, supported: SUPPORTED },
    { locale: "ja", version: -1, supported: SUPPORTED },
    { locale: "ja", version: null, supported: SUPPORTED },
    { locale: null, version: 1, supported: SUPPORTED },
    { locale: "ja", version: 1, supported: ["ko", "fr"] },
    { locale: "ja", version: 1 },
  ]) {
    await withFetch(
      () => jsonResponse(payload),
      async () => {
        await assert.rejects(
          () => readServerLocale(),
          (error: unknown) => {
            assert.ok(error instanceof ServerLocaleRequestError);
            assert.equal(error.code, "invalid_response");
            assert.equal(error.status, 200);
            return true;
          },
        );
      },
    );
  }
  await withFetch(
    () => new Response("not-json", { status: 200 }),
    async () => {
      await assert.rejects(
        () => readServerLocale(),
        (error: unknown) =>
          error instanceof ServerLocaleRequestError &&
          error.code === "invalid_response",
      );
    },
  );
});

test("updateServerLocale sends JSON with the CSRF token and returns the saved locale", async () => {
  const doc = stubDocument({ cookie: "__Host-pda-csrf=csrf-token-123" });
  try {
    await withFetch(
      () => jsonResponse({ locale: "en", version: 4 }),
      async (calls) => {
        const view = await updateServerLocale({
          locale: "en",
          expected_version: 3,
        });
        assert.deepEqual(view, { locale: "en", version: 4 });
        const call = calls[0];
        assert.equal(call.url, "/api/v1/settings/locale");
        assert.equal(call.init?.method, "PUT");
        assert.equal(call.init?.cache, "no-store");
        const headers = new Headers(call.init?.headers);
        assert.equal(headers.get("Content-Type"), "application/json");
        assert.equal(headers.get("X-CSRF-Token"), "csrf-token-123");
        assert.deepEqual(JSON.parse(String(call.init?.body)), {
          locale: "en",
          expected_version: 3,
        });
      },
    );
  } finally {
    doc.restore();
  }
});

test("updateServerLocale preserves the 422 invalid_locale error envelope", async () => {
  const doc = stubDocument({ cookie: "__Host-pda-csrf=token" });
  try {
    await withFetch(
      () =>
        jsonResponse(
          {
            code: "invalid_locale",
            message: "지원하지 않는 UI 언어입니다.",
            fields: [
              {
                field: "locale",
                code: "invalid_locale",
                message: "지원하지 않는 UI 언어입니다.",
              },
            ],
          },
          422,
        ),
      async () => {
        await assert.rejects(
          () =>
            updateServerLocale({
              locale: "fr" as unknown as SupportedLocale,
              expected_version: 1,
            }),
          (error: unknown) => {
            assert.ok(error instanceof ServerLocaleRequestError);
            assert.equal(error.code, "invalid_locale");
            assert.equal(error.status, 422);
            assert.equal(error.message, "지원하지 않는 UI 언어입니다.");
            assert.equal(error.hasServerMessage, true);
            assert.equal(error.fields.length, 1);
            assert.equal(
              error.fieldMessage("locale"),
              "지원하지 않는 UI 언어입니다.",
            );
            return true;
          },
        );
      },
    );
  } finally {
    doc.restore();
  }
});

test("updateServerLocale preserves the 409 server_locale_conflict error envelope", async () => {
  const doc = stubDocument({ cookie: "__Host-pda-csrf=token" });
  try {
    await withFetch(
      () =>
        jsonResponse(
          {
            code: "server_locale_conflict",
            message: "서버 UI 언어가 변경되었습니다. 최신 값을 확인해 주세요.",
          },
          409,
        ),
      async () => {
        await assert.rejects(
          () =>
            updateServerLocale({
              locale: "ja",
              expected_version: 1,
            }),
          (error: unknown) => {
            assert.ok(error instanceof ServerLocaleRequestError);
            assert.equal(error.code, "server_locale_conflict");
            assert.equal(error.status, 409);
            assert.equal(
              error.message,
              "서버 UI 언어가 변경되었습니다. 최신 값을 확인해 주세요.",
            );
            assert.equal(error.hasServerMessage, true);
            assert.deepEqual(error.fields, []);
            return true;
          },
        );
      },
    );
  } finally {
    doc.restore();
  }
});

test("updateServerLocale keeps server messages verbatim and falls back when absent", async () => {
  const doc = stubDocument({ cookie: "__Host-pda-csrf=token" });
  try {
    await withFetch(
      () =>
        jsonResponse(
          {
            code: "locale_yaml_write_failed",
            message: "설치 설정 파일을 저장할 수 없습니다.",
          },
          503,
        ),
      async () => {
        await assert.rejects(
          () => updateServerLocale({ locale: "ja", expected_version: 0 }),
          (error: unknown) => {
            assert.ok(error instanceof ServerLocaleRequestError);
            assert.equal(error.code, "locale_yaml_write_failed");
            assert.equal(error.status, 503);
            assert.equal(error.message, "설치 설정 파일을 저장할 수 없습니다.");
            assert.equal(error.hasServerMessage, true);
            return true;
          },
        );
      },
    );

    await withFetch(
      () => new Response("not-json", { status: 503 }),
      async () => {
        await assert.rejects(
          () => updateServerLocale({ locale: "ja", expected_version: 0 }),
          (error: unknown) => {
            assert.ok(error instanceof ServerLocaleRequestError);
            assert.equal(error.code, "server_locale_request_failed");
            assert.equal(error.status, 503);
            assert.equal(error.message, "서버 UI 언어 요청을 처리할 수 없습니다.");
            assert.equal(error.hasServerMessage, false);
            assert.deepEqual(error.fields, []);
            return true;
          },
        );
      },
    );
  } finally {
    doc.restore();
  }
});

test("network failures become network_error with status 0 and abort errors rethrow", async () => {
  await withFetch(
    () => Promise.reject(new TypeError("Failed to fetch")),
    async () => {
      await assert.rejects(
        () => readServerLocale(),
        (error: unknown) => {
          assert.ok(error instanceof ServerLocaleRequestError);
          assert.equal(error.code, "network_error");
          assert.equal(error.status, 0);
          assert.equal(error.message, "서버에 연결할 수 없습니다.");
          return true;
        },
      );
    },
  );

  const abortError = new Error("aborted");
  abortError.name = "AbortError";
  await withFetch(
    () => Promise.reject(abortError),
    async () => {
      await assert.rejects(
        () => readServerLocale(),
        (error: unknown) => error === abortError,
      );
    },
  );
});

test("initializeLocaleFromServer prefers the server locale and updates cache and html lang", async () => {
  const doc = stubDocument({ lang: "" });
  const storage = stubStorage({ "pda.locale": "en" });
  const nav = stubNavigator(["zh-CN"]);
  try {
    const calls: FetchCall[] = [];
    const result = await initializeLocaleFromServer(async (input, init) => {
      calls.push({ url: String(input), init });
      return jsonResponse({ locale: "ja", version: 2, supported: SUPPORTED });
    });
    assert.equal(result, "ja");
    assert.equal(getLocale(), "ja");
    assert.equal(doc.documentElement.lang, "ja");
    assert.equal(storage.storage.getItem("pda.locale"), "ja");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/api/v1/settings/locale");
    assert.equal(calls[0].init?.method, "GET");
    assert.equal(calls[0].init?.cache, "no-store");
  } finally {
    nav.restore();
    storage.restore();
    doc.restore();
  }
});

test("initializeLocaleFromServer uses the browser locale in setup mode without the stale cache", async () => {
  const doc = stubDocument({ lang: "" });
  const storage = stubStorage({ "pda.locale": "en" });
  const nav = stubNavigator(["zh-TW", "en-US"]);
  try {
    const result = await initializeLocaleFromServer(async () =>
      jsonResponse({ locale: null, version: null, supported: SUPPORTED }),
    );
    assert.equal(result, "zh-TW");
    assert.equal(getLocale(), "zh-TW");
    assert.equal(doc.documentElement.lang, "zh-TW");
    assert.equal(storage.storage.getItem("pda.locale"), "en");
  } finally {
    nav.restore();
    storage.restore();
    doc.restore();
  }
});

test("initializeLocaleFromServer falls back to the cache, then browser, then ko when unreachable", async () => {
  {
    const doc = stubDocument({ lang: "" });
    const storage = stubStorage({ "pda.locale": "en" });
    const nav = stubNavigator(["ja-JP"]);
    try {
      const result = await initializeLocaleFromServer(async () => {
        throw new TypeError("Failed to fetch");
      });
      assert.equal(result, "en");
      assert.equal(getLocale(), "en");
      assert.equal(doc.documentElement.lang, "en");
    } finally {
      nav.restore();
      storage.restore();
      doc.restore();
    }
  }

  {
    const doc = stubDocument({ lang: "" });
    const storage = stubStorage({});
    const nav = stubNavigator(["ja-JP", "en-US"]);
    try {
      const result = await initializeLocaleFromServer(async () =>
        jsonResponse({ code: "unavailable" }, 503),
      );
      assert.equal(result, "ja");
      assert.equal(getLocale(), "ja");
      assert.equal(doc.documentElement.lang, "ja");
    } finally {
      nav.restore();
      storage.restore();
      doc.restore();
    }
  }

  {
    const doc = stubDocument({ lang: "" });
    const storage = stubStorage({});
    const nav = stubNavigator(["fr-FR"]);
    try {
      const result = await initializeLocaleFromServer(async () => {
        throw new Error("offline");
      });
      assert.equal(result, "ko");
      assert.equal(getLocale(), "ko");
      assert.equal(doc.documentElement.lang, "ko");
    } finally {
      nav.restore();
      storage.restore();
      doc.restore();
    }
  }
});

test("initializeLocaleFromServer ignores an unsupported server locale and falls back", async () => {
  const doc = stubDocument({ lang: "" });
  const storage = stubStorage({ "pda.locale": "en" });
  const nav = stubNavigator(["ja-JP"]);
  try {
    const result = await initializeLocaleFromServer(async () =>
      jsonResponse({ locale: "fr", version: 1, supported: SUPPORTED }),
    );
    assert.equal(result, "en");
    assert.equal(getLocale(), "en");
    assert.equal(doc.documentElement.lang, "en");
  } finally {
    nav.restore();
    storage.restore();
    doc.restore();
  }
});

test("serverLocaleReducer covers initial, loading, loaded, saved, failed and unavailable", () => {
  assert.deepEqual(initialServerLocaleState("authenticated"), {
    status: "idle",
    locale: null,
    version: null,
    error: null,
  });
  assert.deepEqual(initialServerLocaleState("unavailable"), {
    status: "unavailable",
    locale: null,
    version: null,
    error: null,
  });

  const ready = serverLocaleReducer(initialServerLocaleState(), {
    type: "loaded",
    view: { locale: "ja", version: 2, supported: SUPPORTED },
  });
  assert.deepEqual(ready, {
    status: "ready",
    locale: "ja",
    version: 2,
    error: null,
  });

  const setup = serverLocaleReducer(initialServerLocaleState(), {
    type: "loaded",
    view: { locale: null, version: null, supported: SUPPORTED },
  });
  assert.deepEqual(setup, {
    status: "unavailable",
    locale: null,
    version: null,
    error: null,
  });

  const loading = serverLocaleReducer(ready, { type: "loading" });
  assert.deepEqual(loading, {
    status: "loading",
    locale: "ja",
    version: 2,
    error: null,
  });

  const failed = serverLocaleReducer(loading, {
    type: "failed",
    message: "서버에 연결할 수 없습니다.",
  });
  assert.deepEqual(failed, {
    status: "error",
    locale: "ja",
    version: 2,
    error: "서버에 연결할 수 없습니다.",
  });

  const saved = serverLocaleReducer(failed, {
    type: "saved",
    view: { locale: "en", version: 3 },
  });
  assert.deepEqual(saved, {
    status: "ready",
    locale: "en",
    version: 3,
    error: null,
  });

  const unavailable = serverLocaleReducer(saved, { type: "unavailable" });
  assert.deepEqual(unavailable, {
    status: "unavailable",
    locale: null,
    version: null,
    error: null,
  });
});

test("a failed locale save preserves the previous locale and version", () => {
  setLocale("ja", { persistCache: false });
  const ready = serverLocaleReducer(initialServerLocaleState(), {
    type: "loaded",
    view: { locale: "ja", version: 2, supported: SUPPORTED },
  });
  const failed = serverLocaleReducer(ready, {
    type: "failed",
    message: "서버 UI 언어가 변경되었습니다. 최신 값을 확인해 주세요.",
  });
  assert.equal(failed.status, "error");
  assert.equal(failed.locale, "ja");
  assert.equal(failed.version, 2);
  assert.equal(
    failed.error,
    "서버 UI 언어가 변경되었습니다. 최신 값을 확인해 주세요.",
  );
  assert.equal(getLocale(), "ja");
});

test("localeSaveError classifies 409 conflicts and 422 invalid_locale errors", () => {
  setLocale("en", { persistCache: false });

  const conflict = localeSaveError(
    new ServerLocaleRequestError(
      "server_locale_conflict",
      "The server UI language changed. Please check the latest value.",
      409,
      [],
      true,
    ),
    t,
  );
  assert.deepEqual(conflict, {
    kind: "conflict",
    message: "The server UI language changed. Please check the latest value.",
  });

  const conflictFallback = localeSaveError(
    new ServerLocaleRequestError("server_locale_conflict", "fallback", 409),
    t,
  );
  assert.deepEqual(conflictFallback, {
    kind: "conflict",
    message: "The server UI language changed. Please check the latest value.",
  });

  const invalid = localeSaveError(
    new ServerLocaleRequestError(
      "invalid_locale",
      "fallback",
      422,
      [
        {
          field: "locale",
          code: "invalid_locale",
          message: "This UI language is not supported.",
        },
      ],
      true,
    ),
    t,
  );
  assert.deepEqual(invalid, {
    kind: "field",
    message: "This UI language is not supported.",
  });

  const invalidFallback = localeSaveError(
    new ServerLocaleRequestError("invalid_locale", "fallback", 422),
    t,
  );
  assert.deepEqual(invalidFallback, {
    kind: "field",
    message: "This UI language is not supported.",
  });

  const serverFailure = localeSaveError(
    new ServerLocaleRequestError(
      "locale_store_unavailable",
      "The settings store is unavailable.",
      503,
      [],
      true,
    ),
    t,
  );
  assert.deepEqual(serverFailure, {
    kind: "form",
    message: "The settings store is unavailable.",
  });

  const fallbackFailure = localeSaveError(
    new ServerLocaleRequestError("locale_store_unavailable", "fallback", 503),
    t,
  );
  assert.deepEqual(fallbackFailure, {
    kind: "form",
    message: "Unable to save the UI language.",
  });

  const network = localeSaveError(
    new ServerLocaleRequestError("network_error", "fallback", 0),
    t,
  );
  assert.deepEqual(network, {
    kind: "network",
    message: "Unable to connect to the server.",
  });
});

test("ServerLocaleSectionView renders the keyboard-accessible selector with native names", () => {
  setLocale("ko", { persistCache: false });
  const html = renderToStaticMarkup(
    React.createElement(ServerLocaleSectionView, {
      state: { status: "ready", locale: "ko", version: 2, error: null },
      onSaved: () => {},
      onRefresh: async () => null,
    }),
  );
  assert.match(html, /<section aria-label="UI 언어">/);
  assert.match(html, /<h2>UI 언어<\/h2>/);
  assert.match(html, /현재 언어: 한국어/);
  assert.match(html, /<label for="server-locale">표시 언어<\/label>/);
  assert.match(html, /id="server-locale"/);
  assert.match(html, /aria-busy="false"/);
  for (const label of ["한국어", "日本語", "简体中文", "繁體中文", "English"]) {
    assert.ok(html.includes(label), `missing native option ${label}`);
  }
  assert.doesNotMatch(html, /role="alert"/);
});

test("ServerLocaleSectionView renders loading, unavailable and error states", () => {
  const loading = renderToStaticMarkup(
    React.createElement(ServerLocaleSectionView, {
      state: { status: "loading", locale: null, version: null, error: null },
      onSaved: () => {},
      onRefresh: async () => null,
    }),
  );
  assert.match(loading, /role="status"/);
  assert.match(loading, /UI 언어 확인 중/);

  const unavailable = renderToStaticMarkup(
    React.createElement(ServerLocaleSectionView, {
      state: { status: "unavailable", locale: null, version: null, error: null },
      onSaved: () => {},
      onRefresh: async () => null,
    }),
  );
  assert.match(unavailable, /role="alert"/);
  assert.ok(unavailable.includes("서버 UI 언어를 불러올 수 없습니다."));

  const error = renderToStaticMarkup(
    React.createElement(ServerLocaleSectionView, {
      state: {
        status: "error",
        locale: null,
        version: null,
        error: "서버에 연결할 수 없습니다.",
      },
      onSaved: () => {},
      onRefresh: async () => null,
    }),
  );
  assert.ok(error.includes("서버에 연결할 수 없습니다."));
  assert.match(error, /다시 확인/);
});

test("ServerLocaleSectionView and ServerLocaleProvider render in the current locale", () => {
  setLocale("ja", { persistCache: false });
  const html = renderToStaticMarkup(
    React.createElement(
      ServerLocaleProvider,
      {
        initialState: {
          status: "ready",
          locale: "ja",
          version: 1,
          error: null,
        },
      },
      React.createElement(ServerLocaleSection),
    ),
  );
  assert.match(html, /<section aria-label="UI 言語">/);
  assert.match(html, /<h2>UI 言語<\/h2>/);
  assert.match(html, /現在の言語: 日本語/);
  assert.match(html, /<label for="server-locale">表示言語<\/label>/);
});

test("ServerSettings renders locale, timezone and connection sections in order with Korean copy", () => {
  setLocale("ko", { persistCache: false });
  const html = renderToStaticMarkup(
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
      React.createElement(ServerSettings, {
        status: setupStatus(),
        onRefresh: async () => {},
      }),
    ),
  );
  assert.match(html, /서버 시간대/);
  assert.match(html, /UI 언어/);
  assert.match(html, /DB\/Redis 연결 설정/);
  assert.ok(html.indexOf("서버 시간대") < html.indexOf("UI 언어"));
  assert.ok(html.indexOf("UI 언어") < html.indexOf("DB/Redis 연결 설정"));
});

test("ServerSettings translates its headings and states through the locale store", () => {
  setLocale("en", { persistCache: false });
  const loading = renderToStaticMarkup(
    React.createElement(ServerSettings, {
      status: undefined,
      onRefresh: async () => {},
    }),
  );
  assert.match(loading, /Checking server settings status/);

  const unavailable = renderToStaticMarkup(
    React.createElement(ServerSettings, {
      status: null,
      onRefresh: async () => {},
    }),
  );
  assert.match(unavailable, /Unable to check server settings status\./);
  assert.match(unavailable, /Retry/);

  const ready = renderToStaticMarkup(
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
      React.createElement(
        ServerLocaleProvider,
        {
          initialState: {
            status: "ready",
            locale: "en",
            version: 1,
            error: null,
          },
        },
        React.createElement(ServerSettings, {
          status: setupStatus(),
          onRefresh: async () => {},
        }),
      ),
    ),
  );
  assert.match(ready, /UI language/);
  assert.match(ready, /DB\/Redis connection settings/);
});
