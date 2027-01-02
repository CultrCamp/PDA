import assert from "node:assert/strict";
import path from "node:path";
import test, { after, afterEach } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

type SupportedLocale = "ko" | "ja" | "zh-CN" | "zh-TW" | "en";
type BootstrapStatus = {
  required: boolean;
  schema_version: number;
  config_file: string;
  defaults: {
    origin: string;
    timezone: string;
    auth_mode: "enforce" | "disabled";
  };
};
type RedisConnection = {
  host: string;
  port: number;
  database: number;
  username: string | null;
  has_password: boolean;
  tls: boolean;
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
    redis: RedisConnection | null;
  };
};

// ProviderSettings is not part of the initial setup / auth screens localized in
// issue #230, so SetupWizard is isolated from its copy with a test double. The
// no-Korean assertions below then cover SetupWizard's own chrome: the locale
// section, ServerConnectionSection, ServerConnectionFields and TimezoneSelect.
function stubProviderSettings() {
  const virtualId = "\0virtual:provider-settings-stub";
  return {
    name: "stub-provider-settings",
    enforce: "pre" as const,
    resolveId(source: string, importer: string | undefined) {
      if (
        importer !== undefined &&
        importer.replaceAll("\\", "/").endsWith("/src/SetupWizard.tsx") &&
        (source === "./ProviderSettings" || source.endsWith("/ProviderSettings"))
      ) {
        return virtualId;
      }
      return null;
    },
    load(id: string) {
      if (id !== virtualId) return null;
      return [
        'import React from "react";',
        "export function ProviderSettings() {",
        '  return React.createElement("div", { "data-test-stub": "provider-settings" });',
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
  plugins: [stubProviderSettings()],
});

after(async () => {
  await vite.close();
});

const i18nModule = await vite.ssrLoadModule("/src/i18n/index.ts");
const storeModule = await vite.ssrLoadModule("/src/i18n/store.ts");
const bootstrapModule = await vite.ssrLoadModule("/src/BootstrapSetup.tsx");
const bootstrapRootModule = await vite.ssrLoadModule("/src/BootstrapRoot.tsx");
const setupWizardModule = await vite.ssrLoadModule("/src/SetupWizard.tsx");
const serverConnectionSectionModule = await vite.ssrLoadModule(
  "/src/ServerConnectionSection.tsx",
);
const serverConnectionFieldsModule = await vite.ssrLoadModule(
  "/src/ServerConnectionFields.tsx",
);
const timezoneSelectModule = await vite.ssrLoadModule("/src/TimezoneSelect.tsx");
const authScreensModule = await vite.ssrLoadModule("/src/AuthScreens.tsx");
const setupApiModule = await vite.ssrLoadModule("/src/setupApi.ts");
const localeContextModule = await vite.ssrLoadModule("/src/ServerLocaleContext.tsx");
const catalogModules = await Promise.all([
  vite.ssrLoadModule("/src/i18n/catalogs/ko.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/ja.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-CN.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/zh-TW.ts"),
  vite.ssrLoadModule("/src/i18n/catalogs/en.ts"),
]);

const catalogs: Record<SupportedLocale, Record<string, string>> = {
  ko: (catalogModules[0] as { ko: Record<string, string> }).ko,
  ja: (catalogModules[1] as { ja: Record<string, string> }).ja,
  "zh-CN": (catalogModules[2] as { zhCN: Record<string, string> }).zhCN,
  "zh-TW": (catalogModules[3] as { zhTW: Record<string, string> }).zhTW,
  en: (catalogModules[4] as { en: Record<string, string> }).en,
};

const { initializeLocaleFromServer } = i18nModule as {
  initializeLocaleFromServer: (
    fetcher?: (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>,
  ) => Promise<SupportedLocale>;
};
const {
  getLocale,
  setLocale,
  t: translate,
} = storeModule as {
  getLocale: () => SupportedLocale;
  setLocale: (
    locale: SupportedLocale,
    options?: { persistCache?: boolean },
  ) => SupportedLocale;
  t: (key: string, params?: Record<string, string | number>) => string;
};
const { BootstrapSetup, changeBootstrapLocale } = bootstrapModule as {
  BootstrapSetup: React.ComponentType<{
    status: BootstrapStatus;
    onRestart: () => Promise<void>;
  }>;
  changeBootstrapLocale: (value: string) => SupportedLocale | null;
};
const { BootstrapRoot } = bootstrapRootModule as {
  BootstrapRoot: React.ComponentType;
};
const { SetupWizard } = setupWizardModule as {
  SetupWizard: React.ComponentType<{
    status: SetupStatus | null | undefined;
    onRefresh: () => Promise<void>;
  }>;
};
const { ServerConnectionSection, useServerConnectionForm } =
  serverConnectionSectionModule as {
    ServerConnectionSection: React.ComponentType<{
      server: SetupStatus["server"];
      title: string;
      form: Record<string, unknown>;
      showServerBasics?: boolean;
    }>;
    useServerConnectionForm: (server: SetupStatus["server"]) => unknown;
  };
const { ServerConnectionFields, emptyConnectionDraft } =
  serverConnectionFieldsModule as {
    ServerConnectionFields: React.ComponentType<{
      draft: Record<string, unknown>;
      errors: Record<string, unknown>;
      onChange: (next: Record<string, unknown>) => void;
      showServerBasics?: boolean;
    }>;
    emptyConnectionDraft: (
      origin: string,
      timezone: string,
    ) => Record<string, unknown>;
  };
const { TimezoneSelect } = timezoneSelectModule as {
  TimezoneSelect: React.ComponentType<{
    id: string;
    value: string;
    onChange: (value: string) => void;
  }>;
};
const {
  LoginCard,
  RecoverCard,
  OwnerSetupCard,
  RecoveryPasskeyCard,
  ConnectionErrorCard,
  AuthSteps,
  RecoverSteps,
} = authScreensModule as {
  LoginCard: React.ComponentType<Record<string, unknown>>;
  RecoverCard: React.ComponentType<Record<string, unknown>>;
  OwnerSetupCard: React.ComponentType<Record<string, unknown>>;
  RecoveryPasskeyCard: React.ComponentType<Record<string, unknown>>;
  ConnectionErrorCard: React.ComponentType<Record<string, unknown>>;
  AuthSteps: React.ComponentType<{ current: 1 | 2 }>;
  RecoverSteps: React.ComponentType;
};
const {
  validateBootstrapConnection,
  completeBootstrapConnection,
  readBootstrapStatus,
} = setupApiModule as {
  validateBootstrapConnection: (
    token: string,
    input: Record<string, unknown>,
  ) => Promise<{ valid: boolean; errors: unknown[] }>;
  completeBootstrapConnection: (
    token: string,
    input: Record<string, unknown>,
    locale?: SupportedLocale,
  ) => Promise<{ saved: boolean; schema_version: number; restarting: boolean }>;
  readBootstrapStatus: () => Promise<BootstrapStatus | null>;
};
const { ServerLocaleProvider } = localeContextModule as {
  ServerLocaleProvider: React.ComponentType<{
    initialState?: {
      status: string;
      locale: SupportedLocale | null;
      version: number | null;
      error: string | null;
    };
    children: React.ReactNode;
  }>;
};

const SUPPORTED: SupportedLocale[] = ["ko", "ja", "zh-CN", "zh-TW", "en"];
const LOCALES = SUPPORTED;

afterEach(() => {
  setLocale("ko", { persistCache: false });
});

type FetchCall = { url: string; init: RequestInit | undefined };

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function withFetch<T>(
  handler: (url: string, init: RequestInit | undefined) => Promise<Response> | Response,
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
  data: Map<string, string>;
  writes: string[];
  restore: () => void;
} {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const data = new Map(Object.entries(initial));
  const writes: string[] = [];
  const storage = {
    getItem: (key: string) => (data.has(key) ? data.get(key)! : null),
    setItem: (key: string, value: string) => {
      writes.push(key);
      data.set(key, String(value));
    },
  };
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    writable: true,
    value: storage,
  });
  return {
    data,
    writes,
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

function bootstrapStatus(): BootstrapStatus {
  return {
    required: true,
    schema_version: 1,
    config_file: "config.yaml",
    defaults: {
      origin: "https://localhost:9444",
      timezone: "Asia/Seoul",
      auth_mode: "enforce",
    },
  };
}

function setupStatus(overrides: Partial<SetupStatus> = {}): SetupStatus {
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
    ...overrides,
  };
}

function renderBootstrapSetup(): string {
  return renderToStaticMarkup(
    React.createElement(BootstrapSetup, {
      status: bootstrapStatus(),
      onRestart: async () => {},
    }),
  );
}

test("BootstrapSetup initializes from the browser locale (ja-JP) and falls back to ko for unsupported locales", async () => {
  {
    const doc = stubDocument({ lang: "" });
    const storage = stubStorage({ "pda.locale": "en" });
    const nav = stubNavigator(["ja-JP"]);
    try {
      const locale = await initializeLocaleFromServer(async () =>
        jsonResponse({ locale: null, version: null, supported: SUPPORTED }),
      );
      assert.equal(locale, "ja");
      assert.equal(getLocale(), "ja");
      assert.equal(doc.documentElement.lang, "ja");
      const html = renderBootstrapSetup();
      assert.match(html, /<h2>サーバー接続情報<\/h2>/);
      assert.match(html, /サーバー接続を確認/);
      assert.match(html, /id="bootstrap-locale"/);
      for (const label of ["한국어", "日本語", "简体中文", "繁體中文", "English"]) {
        assert.ok(html.includes(label), `missing native option ${label}`);
      }
    } finally {
      nav.restore();
      storage.restore();
      doc.restore();
    }
  }

  {
    const doc = stubDocument({ lang: "" });
    const storage = stubStorage({ "pda.locale": "ja" });
    const nav = stubNavigator(["fr-FR"]);
    try {
      const locale = await initializeLocaleFromServer(async () =>
        jsonResponse({ locale: null, version: null, supported: SUPPORTED }),
      );
      assert.equal(locale, "ko");
      assert.equal(getLocale(), "ko");
      assert.equal(doc.documentElement.lang, "ko");
      const html = renderBootstrapSetup();
      assert.match(html, /<h2>서버 연결 정보<\/h2>/);
      assert.match(html, /서버 연결 확인/);
      assert.match(html, /id="bootstrap-locale"/);
    } finally {
      nav.restore();
      storage.restore();
      doc.restore();
    }
  }
});

test("changing the BootstrapSetup language previews immediately without writing the local cache", () => {
  const doc = stubDocument({ lang: "ko" });
  const storage = stubStorage({ "pda.locale": "ko" });
  try {
    setLocale("ko", { persistCache: false });
    assert.equal(changeBootstrapLocale("zh-TW"), "zh-TW");
    assert.equal(getLocale(), "zh-TW");
    assert.equal(doc.documentElement.lang, "zh-TW");
    assert.equal(storage.data.get("pda.locale"), "ko");
    assert.deepEqual(storage.writes, []);
    const html = renderBootstrapSetup();
    assert.match(html, /<h2>伺服器連線資訊<\/h2>/);
    assert.match(html, /確認伺服器連線/);
    assert.equal(changeBootstrapLocale("fr"), null);
    assert.equal(getLocale(), "zh-TW");
    assert.equal(doc.documentElement.lang, "zh-TW");
    assert.deepEqual(storage.writes, []);
  } finally {
    storage.restore();
    doc.restore();
  }
});

test("bootstrap API requests send Accept-Language and the complete payload includes locale", async () => {
  const doc = stubDocument({ cookie: "" });
  const input = {
    origin: "https://testserver",
    timezone: "Asia/Seoul",
    postgres: {
      host: "db.example.test",
      port: 5432,
      database: "app",
      username: "app",
      password: "secret",
      sslmode: null,
    },
    redis: null,
  };
  try {
    setLocale("ja", { persistCache: false });
    await withFetch(
      (url) => {
        if (url === "/api/v1/setup/bootstrap/status") return jsonResponse(bootstrapStatus());
        if (url === "/api/v1/setup/bootstrap/validate") {
          return jsonResponse({ valid: true, errors: [] });
        }
        if (url === "/api/v1/setup/bootstrap/complete") {
          return jsonResponse({ saved: true, schema_version: 1, restarting: false });
        }
        throw new Error(`unexpected url ${url}`);
      },
      async (calls) => {
        const status = await readBootstrapStatus();
        assert.equal(status?.required, true);
        const validation = await validateBootstrapConnection("setup-token", input);
        assert.equal(validation.valid, true);
        setLocale("zh-TW", { persistCache: false });
        const completed = await completeBootstrapConnection("setup-token", input);
        assert.equal(completed.saved, true);

        assert.equal(calls.length, 3);
        const statusHeaders = new Headers(calls[0].init?.headers);
        assert.equal(statusHeaders.get("Accept-Language"), "ja");

        const validateCall = calls[1];
        assert.equal(validateCall.url, "/api/v1/setup/bootstrap/validate");
        const validateHeaders = new Headers(validateCall.init?.headers);
        assert.equal(validateHeaders.get("Accept-Language"), "ja");
        assert.equal(validateHeaders.get("X-Setup-Token"), "setup-token");

        const completeCall = calls[2];
        assert.equal(completeCall.url, "/api/v1/setup/bootstrap/complete");
        const completeHeaders = new Headers(completeCall.init?.headers);
        assert.equal(completeHeaders.get("Accept-Language"), "zh-TW");
        assert.equal(completeHeaders.get("X-Setup-Token"), "setup-token");
        const body = JSON.parse(String(completeCall.init?.body)) as Record<string, unknown>;
        assert.equal(body.locale, "zh-TW");
        assert.equal(body.origin, input.origin);
        assert.equal(body.timezone, input.timezone);
      },
    );
  } finally {
    doc.restore();
  }
});

const EXPECTED = {
  ko: {
    loginTitle: "<h1>로그인</h1>",
    loginPasskey: "Passkey로 로그인",
    loginRecover: "복구 코드 사용",
    recoverTitle: "<h1>접근 복구</h1>",
    recoverSubmit: "접근 복구 후 Passkey 등록",
    recoverBack: "로그인으로 돌아가기",
    ownerTitle: "<h1>최초 소유자 등록</h1>",
    ownerSubmit: "소유자 Passkey 등록",
    recoveryRevoked: "기존 Passkey가 모두 폐기됨",
    recoverySubmit: "복구 Passkey 등록 계속",
    connectionTitle: "<h1>연결할 수 없습니다</h1>",
    connectionRetry: "다시 연결",
    setupServer: "<h2>서버 연결 정보</h2>",
    setupProvider: "<h2>Provider 설정</h2>",
    setupYaml: "<h2>설치용 YAML 생성</h2>",
    setupNext: "다음",
    setupChecking: "초기 설정 상태 확인 중",
    setupLoadError: "초기 설정 상태를 확인할 수 없습니다.",
    setupCompleted: "초기 설정이 완료되었습니다.",
    stepsSetup: "초기 설정 단계",
    stepsRecovery: "접근 복구 단계",
    currentLanguage: "현재 언어: 한국어",
  },
  ja: {
    loginTitle: "<h1>ログイン</h1>",
    loginPasskey: "Passkey でログイン",
    loginRecover: "復旧コードを使用",
    recoverTitle: "<h1>アクセス復旧</h1>",
    recoverSubmit: "アクセス復旧後に Passkey を登録",
    recoverBack: "ログインに戻る",
    ownerTitle: "<h1>最初の所有者登録</h1>",
    ownerSubmit: "所有者 Passkey を登録",
    recoveryRevoked: "既存の Passkey はすべて破棄されました",
    recoverySubmit: "復旧 Passkey の登録を続行",
    connectionTitle: "<h1>接続できません</h1>",
    connectionRetry: "再接続",
    setupServer: "<h2>サーバー接続情報</h2>",
    setupProvider: "<h2>Provider 設定</h2>",
    setupYaml: "<h2>インストール用 YAML の生成</h2>",
    setupNext: "次へ",
    setupChecking: "初期設定の状態を確認中",
    setupLoadError: "初期設定の状態を確認できません。",
    setupCompleted: "初期設定が完了しました。",
    stepsSetup: "初期設定の手順",
    stepsRecovery: "アクセス復旧の手順",
    currentLanguage: "現在の言語: 日本語",
  },
  "zh-CN": {
    loginTitle: "<h1>登录</h1>",
    loginPasskey: "使用 Passkey 登录",
    loginRecover: "使用恢复码",
    recoverTitle: "<h1>访问恢复</h1>",
    recoverSubmit: "恢复访问并注册 Passkey",
    recoverBack: "返回登录",
    ownerTitle: "<h1>首次所有者注册</h1>",
    ownerSubmit: "注册所有者 Passkey",
    recoveryRevoked: "现有 Passkey 已全部作废",
    recoverySubmit: "继续注册恢复 Passkey",
    connectionTitle: "<h1>无法连接</h1>",
    connectionRetry: "重新连接",
    setupServer: "<h2>服务器连接信息</h2>",
    setupProvider: "<h2>Provider 设置</h2>",
    setupYaml: "<h2>生成安装用 YAML</h2>",
    setupNext: "下一步",
    setupChecking: "正在检查初始设置状态",
    setupLoadError: "无法检查初始设置状态。",
    setupCompleted: "初始设置已完成。",
    stepsSetup: "初始设置步骤",
    stepsRecovery: "访问恢复步骤",
    currentLanguage: "当前语言：简体中文",
  },
  "zh-TW": {
    loginTitle: "<h1>登入</h1>",
    loginPasskey: "使用 Passkey 登入",
    loginRecover: "使用復原碼",
    recoverTitle: "<h1>存取復原</h1>",
    recoverSubmit: "復原存取後註冊 Passkey",
    recoverBack: "返回登入",
    ownerTitle: "<h1>首次所有者註冊</h1>",
    ownerSubmit: "註冊所有者 Passkey",
    recoveryRevoked: "現有 Passkey 已全部作廢",
    recoverySubmit: "繼續註冊復原 Passkey",
    connectionTitle: "<h1>無法連線</h1>",
    connectionRetry: "重新連線",
    setupServer: "<h2>伺服器連線資訊</h2>",
    setupProvider: "<h2>Provider 設定</h2>",
    setupYaml: "<h2>產生安裝用 YAML</h2>",
    setupNext: "下一步",
    setupChecking: "正在檢查初始設定狀態",
    setupLoadError: "無法檢查初始設定狀態。",
    setupCompleted: "初始設定已完成。",
    stepsSetup: "初始設定步驟",
    stepsRecovery: "存取復原步驟",
    currentLanguage: "目前語言：繁體中文",
  },
  en: {
    loginTitle: "<h1>Sign in</h1>",
    loginPasskey: "Sign in with Passkey",
    loginRecover: "Use recovery code",
    recoverTitle: "<h1>Access recovery</h1>",
    recoverSubmit: "Recover access and register Passkey",
    recoverBack: "Back to sign in",
    ownerTitle: "<h1>Register first owner</h1>",
    ownerSubmit: "Register owner Passkey",
    recoveryRevoked: "All existing Passkeys were revoked",
    recoverySubmit: "Continue registering recovery Passkey",
    connectionTitle: "<h1>Unable to connect</h1>",
    connectionRetry: "Reconnect",
    setupServer: "<h2>Server connection details</h2>",
    setupProvider: "<h2>Provider settings</h2>",
    setupYaml: "<h2>Generate installation YAML</h2>",
    setupNext: "Next",
    setupChecking: "Checking initial setup status",
    setupLoadError: "Unable to check the initial setup status.",
    setupCompleted: "Initial setup is complete.",
    stepsSetup: "Initial setup steps",
    stepsRecovery: "Access recovery steps",
    currentLanguage: "Current language: English",
  },
} as const;

test("AuthScreens and SetupWizard render localized text in all five languages", () => {
  for (const locale of LOCALES) {
    setLocale(locale, { persistCache: false });
    const expected = EXPECTED[locale];

    const login = renderToStaticMarkup(
      React.createElement(LoginCard, {
        mode: "enforce",
        error: "",
        busy: false,
        returnPath: "/app",
        onLogin: () => {},
        onRecover: () => {},
        onNavigate: () => {},
      }),
    );
    assert.ok(login.includes(expected.loginTitle), `${locale} login title`);
    assert.ok(login.includes(expected.loginPasskey), `${locale} login passkey`);
    assert.ok(login.includes(expected.loginRecover), `${locale} login recover`);

    const recover = renderToStaticMarkup(
      React.createElement(RecoverCard, {
        busy: false,
        code: "",
        passkeyName: "",
        onCodeChange: () => {},
        onPasskeyNameChange: () => {},
        onSubmit: () => {},
        onBack: () => {},
      }),
    );
    assert.ok(recover.includes(expected.recoverTitle), `${locale} recover title`);
    assert.ok(recover.includes(expected.recoverSubmit), `${locale} recover submit`);
    assert.ok(recover.includes(expected.recoverBack), `${locale} recover back`);

    const owner = renderToStaticMarkup(
      React.createElement(OwnerSetupCard, {
        busy: false,
        token: "",
        passkeyName: "",
        onTokenChange: () => {},
        onPasskeyNameChange: () => {},
        onSubmit: () => {},
      }),
    );
    assert.ok(owner.includes(expected.ownerTitle), `${locale} owner title`);
    assert.ok(owner.includes(expected.ownerSubmit), `${locale} owner submit`);

    const recoveryPasskey = renderToStaticMarkup(
      React.createElement(RecoveryPasskeyCard, {
        busy: false,
        passkeyName: "",
        onPasskeyNameChange: () => {},
        onSubmit: () => {},
      }),
    );
    assert.ok(
      recoveryPasskey.includes(expected.recoveryRevoked),
      `${locale} recovery revoked note`,
    );
    assert.ok(
      recoveryPasskey.includes(expected.recoverySubmit),
      `${locale} recovery submit`,
    );

    const connectionError = renderToStaticMarkup(
      React.createElement(ConnectionErrorCard, {
        error: "network",
        busy: false,
        onRetry: () => {},
      }),
    );
    assert.ok(
      connectionError.includes(expected.connectionTitle),
      `${locale} connection error title`,
    );
    assert.ok(
      connectionError.includes(expected.connectionRetry),
      `${locale} connection retry`,
    );

    const setupSteps = renderToStaticMarkup(
      React.createElement(AuthSteps, { current: 1 }),
    );
    assert.ok(setupSteps.includes(expected.stepsSetup), `${locale} setup steps label`);
    const recoverSteps = renderToStaticMarkup(React.createElement(RecoverSteps));
    assert.ok(
      recoverSteps.includes(expected.stepsRecovery),
      `${locale} recovery steps label`,
    );

    const wizard = renderToStaticMarkup(
      React.createElement(
        ServerLocaleProvider,
        {
          initialState: {
            status: "ready",
            locale,
            version: 1,
            error: null,
          },
        },
        React.createElement(SetupWizard, {
          status: setupStatus(),
          onRefresh: async () => {},
        }),
      ),
    );
    assert.ok(wizard.includes(expected.setupServer), `${locale} setup server title`);
    assert.ok(wizard.includes(expected.setupProvider), `${locale} setup provider title`);
    assert.ok(wizard.includes(expected.setupYaml), `${locale} setup yaml title`);
    assert.ok(wizard.includes(expected.setupNext), `${locale} setup next`);
    assert.ok(wizard.includes(expected.currentLanguage), `${locale} current language`);
    assert.match(wizard, /id="server-locale"/);

    const wizardChecking = renderToStaticMarkup(
      React.createElement(SetupWizard, { status: undefined, onRefresh: async () => {} }),
    );
    assert.ok(
      wizardChecking.includes(expected.setupChecking),
      `${locale} setup checking`,
    );

    const wizardLoadError = renderToStaticMarkup(
      React.createElement(SetupWizard, { status: null, onRefresh: async () => {} }),
    );
    assert.ok(
      wizardLoadError.includes(expected.setupLoadError),
      `${locale} setup load error`,
    );

    const wizardCompleted = renderToStaticMarkup(
      React.createElement(
        ServerLocaleProvider,
        {
          initialState: {
            status: "ready",
            locale,
            version: 1,
            error: null,
          },
        },
        React.createElement(SetupWizard, {
          status: setupStatus({ completed: true }),
          onRefresh: async () => {},
        }),
      ),
    );
    assert.ok(
      wizardCompleted.includes(expected.setupCompleted),
      `${locale} setup completed`,
    );
  }
});

const HANGUL = /[\uac00-\ud7af]/;

// The language picker lists every language in its own script. Strip the native
// Korean option label so non-Korean renders can be checked for leftover Korean
// interface copy.
function stripNativeKoreanOption(html: string): string {
  return html.replaceAll("한국어", "");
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

function serverWithRedis(): SetupStatus["server"] {
  return {
    ...setupStatus().server,
    redis: {
      host: "cache.example.test",
      port: 6379,
      database: 0,
      username: null,
      has_password: false,
      tls: false,
    },
  };
}

function renderConnectionSectionEditing(): string {
  const server = serverWithRedis();
  function EditingSection() {
    const form = useServerConnectionForm(server) as Record<string, unknown>;
    return React.createElement(ServerConnectionSection, {
      server,
      title: translate("setup.server.title"),
      form: { ...form, editing: true },
    });
  }
  return renderToStaticMarkup(React.createElement(EditingSection));
}

function renderConnectionFields(): string {
  const draft = {
    ...emptyConnectionDraft("https://testserver", "Asia/Seoul"),
    redisEnabled: true,
  };
  return renderToStaticMarkup(
    React.createElement(ServerConnectionFields, {
      draft,
      errors: {},
      onChange: () => {},
    }),
  );
}

test("initial setup, setup wizard and auth screens render no hardcoded Korean in non-Korean locales", () => {
  for (const locale of ["ja", "zh-CN", "zh-TW", "en"] as const) {
    setLocale(locale, { persistCache: false });

    const bootstrapRoot = renderToStaticMarkup(React.createElement(BootstrapRoot));
    assertNoHangul(bootstrapRoot, `${locale} BootstrapRoot`);
    assert.ok(
      bootstrapRoot.includes(translate("setup.title")),
      `${locale} BootstrapRoot renders the localized setup title`,
    );

    const bootstrapSetup = renderBootstrapSetup();
    assertNoHangul(
      stripNativeKoreanOption(bootstrapSetup),
      `${locale} BootstrapSetup`,
    );
    for (const key of [
      "setup.connection.origin",
      "setup.connection.timezone",
      "setup.connection.postgresHost",
      "setup.connection.postgresPort",
      "setup.connection.postgresDatabase",
      "setup.connection.postgresUsername",
      "setup.connection.postgresPassword",
      "setup.connection.postgresSslmode",
      "setup.connection.defaultOption",
      "setup.connection.passwordPlaceholder",
      "setup.connection.redisEnabled",
      "timezone.openList",
    ]) {
      assert.ok(
        bootstrapSetup.includes(translate(key)),
        `${locale} BootstrapSetup renders ${key}`,
      );
    }

    const wizard = renderToStaticMarkup(
      React.createElement(
        ServerLocaleProvider,
        {
          initialState: { status: "ready", locale, version: 1, error: null },
        },
        React.createElement(SetupWizard, {
          status: setupStatus(),
          onRefresh: async () => {},
        }),
      ),
    );
    assertNoHangul(stripNativeKoreanOption(wizard), `${locale} SetupWizard`);
    assert.ok(
      wizard.includes('data-test-stub="provider-settings"'),
      `${locale} SetupWizard isolates the out-of-scope ProviderSettings copy`,
    );

    const editingSection = renderConnectionSectionEditing();
    assertNoHangul(editingSection, `${locale} ServerConnectionSection`);
    for (const key of [
      "setup.connection.cancel",
      "setup.bootstrap.validate",
      "timezone.openList",
    ]) {
      assert.ok(
        editingSection.includes(translate(key)),
        `${locale} ServerConnectionSection renders ${key}`,
      );
    }

    const unsetRedis = renderToStaticMarkup(
      React.createElement(ServerConnectionSection, {
        server: setupStatus().server,
        title: translate("setup.server.title"),
        form: {
          editing: false,
          draft: {},
          fieldErrors: {},
          valid: false,
          message: "",
          error: "",
          busy: false,
          toggle: () => {},
          update: () => {},
          validate: async () => {},
          setFieldErrors: () => {},
        },
      }),
    );
    assertNoHangul(unsetRedis, `${locale} ServerConnectionSection summary`);
    assert.ok(
      unsetRedis.includes(translate("setup.connection.redisUnset")),
      `${locale} ServerConnectionSection renders the unset Redis state`,
    );
    assert.ok(
      unsetRedis.includes(translate("setup.connection.change")),
      `${locale} ServerConnectionSection renders the change action`,
    );

    const fields = renderConnectionFields();
    assertNoHangul(fields, `${locale} ServerConnectionFields`);
    for (const key of [
      "setup.connection.origin",
      "setup.connection.timezone",
      "setup.connection.postgresHost",
      "setup.connection.postgresPort",
      "setup.connection.postgresDatabase",
      "setup.connection.postgresUsername",
      "setup.connection.postgresPassword",
      "setup.connection.postgresSslmode",
      "setup.connection.defaultOption",
      "setup.connection.passwordPlaceholder",
      "setup.connection.redisEnabled",
      "setup.connection.redisHost",
      "setup.connection.redisPort",
      "setup.connection.redisDatabase",
      "setup.connection.redisUsername",
      "setup.connection.redisPassword",
      "setup.connection.redisTls",
      "timezone.openList",
    ]) {
      assert.ok(
        fields.includes(translate(key)),
        `${locale} ServerConnectionFields renders ${key}`,
      );
    }

    const timezone = renderToStaticMarkup(
      React.createElement(TimezoneSelect, {
        id: "locale-timezone",
        value: "Asia/Seoul",
        onChange: () => {},
      }),
    );
    assertNoHangul(timezone, `${locale} TimezoneSelect`);
    assert.ok(
      timezone.includes(translate("timezone.openList")),
      `${locale} TimezoneSelect renders the localized open-list label`,
    );

    const login = renderToStaticMarkup(
      React.createElement(LoginCard, {
        mode: "enforce",
        error: "",
        busy: false,
        returnPath: "/app",
        onLogin: () => {},
        onRecover: () => {},
        onNavigate: () => {},
      }),
    );
    assertNoHangul(login, `${locale} LoginCard`);

    const recover = renderToStaticMarkup(
      React.createElement(RecoverCard, {
        busy: false,
        code: "",
        passkeyName: "",
        onCodeChange: () => {},
        onPasskeyNameChange: () => {},
        onSubmit: () => {},
        onBack: () => {},
      }),
    );
    assertNoHangul(recover, `${locale} RecoverCard`);

    const owner = renderToStaticMarkup(
      React.createElement(OwnerSetupCard, {
        busy: false,
        token: "",
        passkeyName: "",
        onTokenChange: () => {},
        onPasskeyNameChange: () => {},
        onSubmit: () => {},
      }),
    );
    assertNoHangul(owner, `${locale} OwnerSetupCard`);

    const recoveryPasskey = renderToStaticMarkup(
      React.createElement(RecoveryPasskeyCard, {
        busy: false,
        passkeyName: "",
        onPasskeyNameChange: () => {},
        onSubmit: () => {},
      }),
    );
    assertNoHangul(recoveryPasskey, `${locale} RecoveryPasskeyCard`);

    const connectionError = renderToStaticMarkup(
      React.createElement(ConnectionErrorCard, {
        error: "network",
        busy: false,
        onRetry: () => {},
      }),
    );
    assertNoHangul(connectionError, `${locale} ConnectionErrorCard`);

    assertNoHangul(
      renderToStaticMarkup(React.createElement(AuthSteps, { current: 1 })),
      `${locale} AuthSteps`,
    );
    assertNoHangul(
      renderToStaticMarkup(React.createElement(RecoverSteps)),
      `${locale} RecoverSteps`,
    );
  }
});

test("non-Korean catalogs never fall back to Korean copy", () => {
  const koKeys = Object.keys(catalogs.ko);
  assert.ok(koKeys.length > 0);
  for (const locale of ["ja", "zh-CN", "zh-TW", "en"] as const) {
    for (const key of koKeys) {
      const value = catalogs[locale][key];
      assert.equal(
        HANGUL.test(value),
        false,
        `${locale}.${key} must not contain Korean copy: ${value}`,
      );
    }
  }
  // The timezone listbox copy only renders once the list is opened, so verify
  // it is translated even when the closed combobox never shows it.
  for (const key of ["timezone.list", "timezone.empty"]) {
    for (const locale of ["ja", "zh-CN", "zh-TW", "en"] as const) {
      assert.notEqual(
        catalogs[locale][key],
        catalogs.ko[key],
        `${locale}.${key} must be translated`,
      );
      assert.ok(
        catalogs[locale][key].trim().length > 0,
        `${locale}.${key} must not be empty`,
      );
    }
  }
});
