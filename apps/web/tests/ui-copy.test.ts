import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import { INTEGRATION_ERROR_LABELS, transportSummary } from "../src/integrations.ts";
import { SETTINGS_LICENSE_ITEM, SETTINGS_NAV_GROUPS } from "../src/navigation.ts";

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

async function load(modulePath: string) {
  return vite.ssrLoadModule(modulePath);
}

function assertNoTerms(markup: string, terms: readonly string[], label: string) {
  for (const term of terms) {
    assert.ok(
      !markup.includes(term),
      `${label} must not render internal term "${term}": ${markup.slice(0, 400)}`,
    );
  }
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function assertAvailabilityMarkup(
  markup: string,
  rows: readonly { label: string; status: string }[],
  label: string,
) {
  assert.equal(rows.length, 9, `${label} must render all nine availability rows`);
  assert.match(markup, /aria-label="제한"/);
  for (const row of rows) {
    assert.match(
      markup,
      new RegExp(
        `<dt>${escapeRegExp(row.label)}</dt><dd><span[^>]*>${escapeRegExp(row.status)}</span></dd>`,
      ),
      `${label} must render ${row.label} as ${row.status}`,
    );
  }
}

test("WidgetScreen labels the widget rail without legacy screen wording", async () => {
  const { WidgetScreen } = await load("/src/MessageContent.tsx");
  const markup = renderToStaticMarkup(
    React.createElement(WidgetScreen, {
      parts: [
        { type: "text", text: "본문" },
        {
          type: "widget",
          widget_id: "card",
          mode: "generated",
          html: "<p>위젯</p>",
          template_hash: "a".repeat(64),
          widget_version: 1,
        },
      ],
    }),
  );
  assert.match(markup, /aria-label="위젯 레일"/);
  assert.ok(
    !markup.includes("전용 위젯 화면"),
    `WidgetScreen must not render legacy wording: ${markup.slice(0, 400)}`,
  );
  assert.match(markup, /class="widget-frame"/);
  assert.ok(
    !markup.includes("모두 닫기"),
    "a single widget must not render a redundant close-all control",
  );
});

test("WidgetScreen renders per-widget close and close-all controls for multiple widgets", async () => {
  const { WidgetScreen } = await load("/src/MessageContent.tsx");
  const markup = renderToStaticMarkup(
    React.createElement(WidgetScreen, {
      parts: [
        {
          type: "widget",
          widget_id: "card",
          mode: "generated",
          html: "<p>위젯 1</p>",
          template_hash: "a".repeat(64),
          widget_version: 1,
        },
        {
          type: "widget",
          widget_id: "clock",
          mode: "generated",
          html: "<p>위젯 2</p>",
          template_hash: "b".repeat(64),
          widget_version: 1,
        },
      ],
    }),
  );
  assert.match(markup, /aria-label="위젯 card 닫기"/);
  assert.match(markup, /aria-label="위젯 clock 닫기"/);
  assert.match(markup, /모두 닫기/);
});

test("PWA status panel renders user-facing connection and server state copy", async () => {
  const { PwaStatusPanel } = await load("/src/PwaStatusPanel.tsx");
  const markup = renderToStaticMarkup(
    React.createElement(PwaStatusPanel, {
      open: true,
      onClose: () => {},
      installInfo: {
        status: "unsupported",
        label: "설치 미지원 안내",
        guidance: "HTTPS 보안 연결이 아니어서 앱 설치와 오프라인 사용이 지원되지 않습니다.",
      },
      onInstall: async () => {},
      installing: false,
      installFeedback: "",
      swRegistered: false,
      swUpdateAvailable: false,
      onApplySwUpdate: () => {},
      online: true,
      connected: true,
      synced: true,
      reconnecting: false,
      capabilities: { secureContext: true, serviceWorkerSupported: true },
      connectionLabel: "정상",
      activeTransport: "ws",
      transportPreference: "auto",
      onTransportChange: () => {},
      backendMode: "degraded",
      onResync: () => {},
    }),
  );
  assertNoTerms(
    markup,
    [
      "Gateway",
      "Degraded",
      "Service Worker",
      "no-store",
      "/api/v1/events/ws",
      "seq #",
      "WS",
      "SSE",
      "WebSocket",
    ],
    "PwaStatusPanel",
  );
  assert.match(markup, /일부 기능 제한/);
  assert.match(markup, /실시간 연결/);
  assert.match(markup, /오프라인 사용 준비 중/);
  // Connected + synced reports up to date even with zero events.
  assert.match(markup, /<dt>동기화 상태<\/dt><dd>최신<\/dd>/);
});

test("PWA status panel sync state is not 최신 while offline, disconnected, or unsynced", async () => {
  const { PwaStatusPanel } = await load("/src/PwaStatusPanel.tsx");
  const baseProps = {
    open: true,
    onClose: () => {},
    installInfo: {
      status: "unsupported" as const,
      label: "설치 미지원 안내",
      guidance: "HTTPS 보안 연결이 아니어서 앱 설치와 오프라인 사용이 지원되지 않습니다.",
    },
    onInstall: async () => {},
    installing: false,
    installFeedback: "",
    swRegistered: false,
    swUpdateAvailable: false,
    onApplySwUpdate: () => {},
    activeTransport: "ws" as const,
    transportPreference: "auto" as const,
    onTransportChange: () => {},
    backendMode: "normal" as const,
    onResync: () => {},
    capabilities: { secureContext: true, serviceWorkerSupported: true },
  };

  const offline = renderToStaticMarkup(
    React.createElement(PwaStatusPanel, {
      ...baseProps,
      online: false,
      connected: false,
      synced: true,
      reconnecting: false,
      connectionLabel: "오프라인",
    }),
  );
  assert.match(offline, /<dt>동기화 상태<\/dt><dd>오프라인<\/dd>/);
  assert.doesNotMatch(offline, /최신/);

  const disconnected = renderToStaticMarkup(
    React.createElement(PwaStatusPanel, {
      ...baseProps,
      online: true,
      connected: false,
      synced: true,
      reconnecting: true,
      connectionLabel: "다시 연결 중",
    }),
  );
  assert.match(disconnected, /<dt>동기화 상태<\/dt><dd>다시 연결 중<\/dd>/);
  assert.doesNotMatch(disconnected, /최신/);

  const unsynced = renderToStaticMarkup(
    React.createElement(PwaStatusPanel, {
      ...baseProps,
      online: true,
      connected: true,
      synced: false,
      reconnecting: false,
      connectionLabel: "연결됨",
    }),
  );
  assert.match(unsynced, /<dt>동기화 상태<\/dt><dd>확인 중<\/dd>/);
  assert.doesNotMatch(unsynced, /최신/);
});

test("PWA status panel uses the explicit reconnecting prop instead of the connection label string", async () => {
  const { PwaStatusPanel } = await load("/src/PwaStatusPanel.tsx");
  const baseProps = {
    open: true,
    onClose: () => {},
    installInfo: {
      status: "unsupported" as const,
      label: "설치 미지원 안내",
      guidance: "HTTPS 보안 연결이 아니어서 앱 설치와 오프라인 사용이 지원되지 않습니다.",
    },
    onInstall: async () => {},
    installing: false,
    installFeedback: "",
    swRegistered: false,
    swUpdateAvailable: false,
    onApplySwUpdate: () => {},
    online: true,
    connected: false,
    synced: false,
    activeTransport: "sse" as const,
    transportPreference: "auto" as const,
    onTransportChange: () => {},
    backendMode: "normal" as const,
    onResync: () => {},
    capabilities: { secureContext: true, serviceWorkerSupported: true },
  };

  const reconnecting = renderToStaticMarkup(
    React.createElement(PwaStatusPanel, {
      ...baseProps,
      reconnecting: true,
      connectionLabel: "연결 끊김",
    }),
  );
  assert.match(reconnecting, /<dt>동기화 상태<\/dt><dd>다시 연결 중<\/dd>/);

  const notReconnecting = renderToStaticMarkup(
    React.createElement(PwaStatusPanel, {
      ...baseProps,
      reconnecting: false,
      connectionLabel: "다시 연결 중",
    }),
  );
  assert.match(notReconnecting, /<dt>동기화 상태<\/dt><dd>연결 끊김<\/dd>/);
});

test("PWA offline status label is derived from service worker capabilities", async () => {
  const { PwaStatusPanel, pwaOfflineStatusLabel } = await load("/src/PwaStatusPanel.tsx");
  assert.equal(
    pwaOfflineStatusLabel(true, { secureContext: false, serviceWorkerSupported: false }),
    "오프라인 사용 가능",
  );
  assert.equal(
    pwaOfflineStatusLabel(false, { secureContext: true, serviceWorkerSupported: true }),
    "오프라인 사용 준비 중",
  );
  assert.equal(
    pwaOfflineStatusLabel(false, { secureContext: false, serviceWorkerSupported: true }),
    "오프라인 사용 불가",
  );
  assert.equal(
    pwaOfflineStatusLabel(false, { secureContext: true, serviceWorkerSupported: false }),
    "오프라인 사용 불가",
  );

  const markup = renderToStaticMarkup(
    React.createElement(PwaStatusPanel, {
      open: true,
      onClose: () => {},
      installInfo: {
        status: "unsupported",
        label: "설치 미지원 안내",
        guidance: "HTTPS 보안 연결이 아니어서 앱 설치와 오프라인 사용이 지원되지 않습니다.",
      },
      onInstall: async () => {},
      installing: false,
      installFeedback: "",
      swRegistered: false,
      swUpdateAvailable: false,
      onApplySwUpdate: () => {},
      online: true,
      connected: true,
      synced: true,
      reconnecting: false,
      capabilities: { secureContext: false, serviceWorkerSupported: false },
      connectionLabel: "정상",
      activeTransport: "ws",
      transportPreference: "auto",
      onTransportChange: () => {},
      backendMode: "normal",
      onResync: () => {},
    }),
  );
  assert.match(markup, /오프라인 사용 불가/);
  assert.doesNotMatch(markup, /오프라인 사용 준비 중/);
});

test("history, avatar, settings and auth UI avoid internal implementation terms", async () => {
  const { ServerTimezoneProvider } = await load("/src/ServerTimezoneContext.tsx");
  const { HistoryView } = await load("/src/HistoryView.tsx");
  const { AvatarStage } = await load("/src/AvatarStage.tsx");
  const { SettingsHub } = await load("/src/SettingsHub.tsx");
  const { LoginCard } = await load("/src/AuthScreens.tsx");

  const historyMarkup = renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      {
        mode: "authenticated",
        initialState: { status: "ready", timezone: "UTC", version: 1, error: null },
      },
      React.createElement(HistoryView, {
        online: true,
        backendMode: "degraded",
        onReturnToActive: () => {},
      }),
    ),
  );
  assertNoTerms(historyMarkup, ["Degraded", "백엔드", "워커"], "HistoryView");
  assert.match(historyMarkup, /응답이 지연될 수 있습니다/);

  const avatarMarkup = renderToStaticMarkup(
    React.createElement(AvatarStage, {
      character: null,
      motionState: "idle",
      personaName: "Main",
    }),
  );
  assertNoTerms(
    avatarMarkup,
    ["Live2D", "WebGL2", "ASSET_LOAD_FAILED", "avatar-error-code"],
    "AvatarStage",
  );
  assert.match(avatarMarkup, /캐릭터 아바타/);

  const settingsMarkup = renderToStaticMarkup(
    React.createElement(SettingsHub, {
      authMode: "인증 사용 안 함",
      authDisabled: true,
      online: true,
    }),
  );
  assertNoTerms(
    settingsMarkup,
    ["Gateway", "Disabled", "Enforce", "DENY", "L2"],
    "SettingsHub",
  );
  assert.ok(!settingsMarkup.includes('settings-hub-meta">/licenses<'), "SettingsHub hides /licenses meta");

  const loginMarkup = renderToStaticMarkup(
    React.createElement(LoginCard, {
      mode: "disabled",
      error: "",
      busy: false,
      returnPath: "/app",
      onLogin: () => {},
      onRecover: () => {},
      onNavigate: () => {},
    }),
  );
  assertNoTerms(loginMarkup, ["Disabled", "Enforce"], "LoginCard");
  assert.match(loginMarkup, /인증 사용 안 함/);
});

test("integration and speech settings render user-facing labels without internal jargon", async () => {
  const { IntegrationCreateDialog } = await load("/src/IntegrationCreateDialog.tsx");
  const { IntegrationCard } = await load("/src/IntegrationCard.tsx");
  const { MCPServerAuthFields } = await load("/src/MCPServerAuthFields.tsx");
  const { SpeechPreviewPanel } = await load("/src/SpeechPreviewPanel.tsx");
  const { CharacterSpeechPanel } = await load("/src/CharacterSpeechPanel.tsx");
  const { CharacterSettings } = await load("/src/CharacterSettings.tsx");
  const { ServerTimezoneProvider } = await load("/src/ServerTimezoneContext.tsx");

  const createMarkup = renderToStaticMarkup(
    React.createElement(IntegrationCreateDialog, {
      error: "",
      busy: false,
      onClose: () => {},
      onCreate: async () => {},
    }),
  );
  assertNoTerms(
    createMarkup,
    [
      "Endpoint URL",
      "allowlist",
      "위젯 capability",
      "위젯 사용",
      "검증 후 자동",
      "도구를 발견",
    ],
    "IntegrationCreateDialog",
  );
  assert.match(createMarkup, /서버 주소/);
  assert.match(createMarkup, /위젯 지원은 자동으로 판단됩니다/);

  const authMarkup = renderToStaticMarkup(
    React.createElement(MCPServerAuthFields, {
      idPrefix: "test",
      value: {
        authType: "oauth2",
        authHeader: "",
        authQueryParam: "",
        oauth2Flow: "authorization_code",
        oauth2AuthorizationUrl: "",
        oauth2TokenUrl: "",
        oauth2ClientId: "",
        oauth2Scope: "",
      },
      onChange: () => {},
      secret: "",
      onSecretChange: () => {},
      secretLabel: "비밀값",
      secretRequired: false,
      secretPlaceholder: "",
    }),
  );
  assertNoTerms(
    authMarkup,
    ["OAuth2 흐름", "OAuth2 인증 URL", "OAuth2 토큰 URL", "Client Credentials는"],
    "MCPServerAuthFields",
  );
  assert.match(authMarkup, /<details class="provider-auth-accordion">/);
  assert.match(authMarkup, /<summary>/);
  assert.match(authMarkup, /MCP HTTP 인증/);
  assert.match(authMarkup, /인증 흐름/);
  assert.match(authMarkup, /인증 URL/);
  assert.match(authMarkup, /토큰 URL/);
  assert.ok(!authMarkup.includes(" required"), "MCP auth inputs stay optional");

  const cardMarkup = renderToStaticMarkup(
    React.createElement(IntegrationCard, {
      item: {
        id: "int-1",
        owner_id: "owner",
        label: "monitoring",
        kind: "mcp_http",
        source: "user",
        endpoint: "https://mcp.example.test/mcp",
        command: null,
        args: [],
        cwd: null,
        secret_ref: "secret://test",
        has_secret: true,
        auth_type: "oauth2",
        auth_header: null,
        auth_query_param: null,
        oauth2_flow: "authorization_code",
        oauth2_authorization_url: "https://auth.example.test/authorize",
        oauth2_token_url: "https://auth.example.test/token",
        oauth2_client_id: "client",
        oauth2_scope: null,
        enabled: true,
        config_schema: {},
        server_fingerprint: null,
        created_at: "2026-12-27T00:00:00Z",
        updated_at: "2026-12-27T00:00:00Z",
      },
      busy: false,
      onUpdate: async () => {
        throw new Error("unused");
      },
      onDelete: async () => {},
      onRefreshManifest: async () => {},
    }),
  );
  assertNoTerms(
    cardMarkup,
    [
      "write-only",
      "allowlist",
      "위젯 capability",
      "위젯 사용",
      "OAuth2 토큰 URL",
      "OAuth2 인증 URL",
      "integration-code",
      "<pre",
      "JSON.stringify",
    ],
    "IntegrationCard",
  );
  assert.match(cardMarkup, /비밀값: 저장됨/);
  assert.match(cardMarkup, /매니페스트 다시 읽기/);

  const previewMarkup = renderToStaticMarkup(
    React.createElement(SpeechPreviewPanel, { characterId: "char-1" }),
  );
  assertNoTerms(
    previewMarkup,
    ["검증된 IR", "Compiler", "template_id", "ir_digest", "V A D"],
    "SpeechPreviewPanel",
  );

  const speechMarkup = renderToStaticMarkup(
    React.createElement(CharacterSpeechPanel, { characterId: "char-1" }),
  );
  assertNoTerms(
    speechMarkup,
    ["TTS Provider", "표현 프로파일입니다", "검증된 템플릿"],
    "CharacterSpeechPanel",
  );

  const characterMarkup = renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      {
        mode: "authenticated",
        initialState: { status: "ready", timezone: "UTC", version: 1, error: null },
      },
      React.createElement(CharacterSettings),
    ),
  );
  assertNoTerms(
    characterMarkup,
    [
      "Live2D",
      "rig_path",
      "System prompt",
      "core v",
      "ADR-020",
      "중립 컨텍스트",
      "연구가 완료",
      "System prompt 없음",
      "${reason.code}",
      "모델 ID는 소문자·숫자·하이픈 형식",
      "리깅 경로",
    ],
    "CharacterSettings",
  );
});

test("character calibration copy matches immediate apply and maps status labels accurately", async () => {
  const { calibrationStatusLabel } = await load("/src/CharacterSettings.tsx");
  const { characterCatalogs } = await load(
    "/src/i18n/catalogs/domains/character.ts",
  );
  assert.equal(calibrationStatusLabel("succeeded"), "성공");
  assert.equal(calibrationStatusLabel("failed"), "실패");
  assert.equal(calibrationStatusLabel("error"), "실패");
  assert.equal(calibrationStatusLabel("applied"), "적용됨");
  assert.equal(calibrationStatusLabel("pending"), "진행 중");
  assert.equal(calibrationStatusLabel("running"), "진행 중");

  assert.match(
    characterCatalogs.ko["personality.calibration.note"],
    /바로 적용/,
    "calibration copy must state that calibration applies immediately",
  );
  // The edit/calibration section only mounts after an async character detail
  // fetch, so default-props markup never contains the calibration copy. Assert
  // the source renders the catalog key and keeps out removed copy.
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/CharacterSettings.tsx"),
    "utf8",
  );
  assert.ok(
    source.includes('t("personality.calibration.note")'),
    "CharacterSettings must render the calibration note catalog key",
  );
  assert.ok(
    !source.includes("저장 전에 확인할 수 있으며"),
    "calibration copy must not promise preview-before-save",
  );
  assert.ok(
    !source.includes("핵심 인격·정책은 바뀌지 않으며"),
    "internal invariant copy must be removed",
  );
});

test("Fold and Mobile keep layout space for an empty WidgetRail", () => {
  const css = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/style.css"),
    "utf8",
  );
  assert.doesNotMatch(
    css,
    /\.widget-rail:empty\s*\{[^}]*display\s*:\s*none/,
    "empty WidgetRail must not be hidden on Fold/Mobile",
  );
  const railRules = css.match(/\.chat-workspace \.widget-rail\s*\{/g) ?? [];
  assert.ok(railRules.length >= 2, "Fold and Mobile rail sizing rules must remain");
});

test("Mobile stage fills the workspace and the conversation sheet is translucent and resizable", () => {
  const css = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/style.css"),
    "utf8",
  );
  assert.match(
    css,
    /\.companion-stage\s*\{[^}]*flex:\s*1/,
    "Mobile Live2D stage must fill the workspace down to the bottom navigation bar",
  );
  assert.doesNotMatch(
    css,
    /\.companion-stage\s*\{[^}]*height:\s*(?:272|140)px/,
    "Mobile Live2D stage must not keep the old fixed hero height",
  );
  assert.match(
    css,
    /\.chat-workspace \.chat-pane\s*\{[^}]*color-mix\(in srgb, var\(--color-base\) 70%, transparent\)/,
    "Mobile conversation sheet surface must be 70% opaque",
  );
  assert.match(
    css,
    /\.chat-workspace \.chat-sheet-handle\s*\{[^}]*touch-action:\s*none/,
    "Mobile conversation sheet must expose a drag handle",
  );
});

test("custom skin modal dismiss guard protects dirty form data", async () => {
  const { isThemeEditorDirty, shouldCloseCustomSkinModal } = await load(
    "/src/AppearanceSettings.tsx",
  );
  const { emptyThemeEditorInput } = await load("/src/appearance.ts");
  const baseline = emptyThemeEditorInput();
  assert.equal(isThemeEditorDirty(baseline, baseline), false);
  assert.equal(isThemeEditorDirty({ ...baseline, scheme: "MyScheme" }, baseline), true);
  assert.equal(isThemeEditorDirty({ ...baseline, palette: "Dawn" }, baseline), true);
  assert.equal(isThemeEditorDirty({ ...baseline, brightness: "dark" }, baseline), true);
  assert.equal(
    isThemeEditorDirty(
      { ...baseline, tokens: { ...baseline.tokens, base: "#ffffff" } },
      baseline,
    ),
    true,
  );
  assert.equal(
    isThemeEditorDirty(
      { ...baseline, overrides: { "input-border": "#ffffff99" } },
      baseline,
    ),
    true,
  );
  assert.equal(shouldCloseCustomSkinModal(true), false);
  assert.equal(shouldCloseCustomSkinModal(false), true);

  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/AppearanceSettings.tsx"),
    "utf8",
  );
  assert.match(
    source,
    /useModalFocusTrap\(formOpen, dialogRef, closeButtonRef, dismissIfClean\)/,
  );
  assert.match(source, /if \(event\.target === event\.currentTarget\) dismissIfClean\(\)/);
});

test("HistoryView links date-range validation errors to both date inputs", () => {
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/HistoryView.tsx"),
    "utf8",
  );
  assert.match(source, /id="history-from"[\s\S]*?aria-invalid=\{dateError \? true : undefined\}/);
  assert.match(source, /id="history-from"[\s\S]*?aria-describedby=\{dateError \? "history-date-error" : undefined\}/);
  assert.match(source, /id="history-to"[\s\S]*?aria-invalid=\{dateError \? true : undefined\}/);
  assert.match(source, /id="history-to"[\s\S]*?aria-describedby=\{dateError \? "history-date-error" : undefined\}/);
  assert.match(source, /id="history-date-error"/);
});

test("integration error labels, transport fallbacks and settings navigation avoid internal terms", () => {
  for (const [code, label] of Object.entries(INTEGRATION_ERROR_LABELS)) {
    assert.ok(!label.includes("allowlist"), `${code} leaks allowlist: ${label}`);
    assert.ok(!label.includes("OAuth2"), `${code} leaks OAuth2 jargon: ${label}`);
    assert.ok(!label.includes("write-only"), `${code} leaks write-only: ${label}`);
    assert.ok(!label.includes("Endpoint URL"), `${code} leaks Endpoint URL: ${label}`);
    assert.ok(!label.includes("허용 목록"), `${code} leaks allowlist wording: ${label}`);
    assert.ok(!label.includes("허용되지 않은"), `${code} leaks allowlist wording: ${label}`);
    assert.ok(!label.includes("발견"), `${code} leaks discovery wording: ${label}`);
  }
  const emptyHttp = transportSummary({
    kind: "mcp_http",
    endpoint: null,
    command: null,
    args: [],
  } as never);
  assert.equal(emptyHttp, "(서버 주소 미설정)");

  for (const group of SETTINGS_NAV_GROUPS) {
    for (const item of group.items) {
      assert.ok(!String(item.meta ?? "").includes("DENY"), `${item.href} leaks DENY`);
      assert.ok(!String(item.meta ?? "").includes("L2"), `${item.href} leaks L2`);
    }
  }
  assert.equal(SETTINGS_LICENSE_ITEM.meta, undefined);
});

test("InfraView and AvailabilityList render the nine availability rows without cause copy", async () => {
  const { InfraView } = await load("/src/InfraView.tsx");
  const { AvailabilityList } = await load("/src/AvailabilityList.tsx");
  const { availabilityRows, offlineAvailabilityRows } = await load("/src/availability.ts");

  const limited = {
    external: {
      ai: "unavailable",
      push: "available",
      idp: "unknown",
      mcp: "unconfigured",
      remote_access: "available",
    },
    local: {
      checks: "available",
      alert: "unavailable",
      journal: "available",
    },
    auth: "valid",
  };
  const onlineRows = availabilityRows(limited);
  const offlineRows = offlineAvailabilityRows(limited);
  assert.deepEqual(
    onlineRows.map((row: { label: string; status: string }) => [row.label, row.status]),
    [
      ["외부 AI", "사용 불가"],
      ["Push", "사용 가능"],
      ["IdP", "확인 불가"],
      ["MCP", "미설정"],
      ["원격 접속", "사용 가능"],
      ["로컬 검사", "사용 가능"],
      ["로컬 알림", "사용 불가"],
      ["저널", "사용 가능"],
      ["기존 인증", "유지"],
    ],
  );
  assert.deepEqual(
    offlineRows.map((row: { label: string; status: string }) => [row.label, row.status]),
    [
      ["외부 AI", "사용 불가"],
      ["Push", "사용 불가"],
      ["IdP", "사용 불가"],
      ["MCP", "사용 불가"],
      ["원격 접속", "확인 불가"],
      ["로컬 검사", "사용 가능"],
      ["로컬 알림", "사용 불가"],
      ["저널", "사용 가능"],
      ["기존 인증", "유지"],
    ],
  );

  const forbidden = ["인터넷", "ISP", "호스트", "서버 장애", "네트워크 단절", "원인"] as const;

  const infraOnline = renderToStaticMarkup(
    React.createElement(InfraView, { online: true, availability: limited }),
  );
  assertAvailabilityMarkup(infraOnline, onlineRows, "InfraView online");
  assertNoTerms(infraOnline, forbidden, "InfraView online");

  const infraOffline = renderToStaticMarkup(
    React.createElement(InfraView, { online: false, availability: limited }),
  );
  assertAvailabilityMarkup(infraOffline, offlineRows, "InfraView offline");
  assertNoTerms(infraOffline, forbidden, "InfraView offline");

  const listOnline = renderToStaticMarkup(
    React.createElement(AvailabilityList, { rows: onlineRows }),
  );
  assertAvailabilityMarkup(listOnline, onlineRows, "AvailabilityList online");
  assertNoTerms(listOnline, forbidden, "AvailabilityList online");

  const listOffline = renderToStaticMarkup(
    React.createElement(AvailabilityList, { rows: offlineRows }),
  );
  assertAvailabilityMarkup(listOffline, offlineRows, "AvailabilityList offline");
  assertNoTerms(listOffline, forbidden, "AvailabilityList offline");
});

test("EmergencyBanner renders only the minimal mode label without explanatory prose", async () => {
  const { EmergencyBanner, formatSnapshotAt } = await load("/src/EmergencyBanner.tsx");

  const emergency = renderToStaticMarkup(
    React.createElement(EmergencyBanner, { banner: "emergency" }),
  );
  assert.match(emergency, /role="status"/);
  assert.match(emergency, /class="emergency-banner emergency-banner-emergency"/);
  assert.match(emergency, /data-emergency-banner="emergency"/);
  assert.equal(emergency.replace(/<[^>]+>/g, ""), "비상");

  const readOnly = renderToStaticMarkup(
    React.createElement(EmergencyBanner, { banner: "read_only" }),
  );
  assert.match(readOnly, /class="emergency-banner emergency-banner-read_only"/);
  assert.match(readOnly, /data-emergency-banner="read_only"/);
  assert.equal(readOnly.replace(/<[^>]+>/g, ""), "읽기 전용");

  const hidden = renderToStaticMarkup(
    React.createElement(EmergencyBanner, { banner: null }),
  );
  assert.equal(hidden, "");

  const synced = renderToStaticMarkup(
    React.createElement(EmergencyBanner, {
      banner: "emergency",
      snapshotAt: "2026-12-29T14:22:05Z",
    }),
  );
  assert.equal(synced.replace(/<[^>]+>/g, ""), "비상 동기화 2026-12-29 14:22");
  assertNoTerms(
    synced,
    ["SQLite", "PostgreSQL", "장애", "복구", "전환", "운영"],
    "EmergencyBanner",
  );
  assert.equal(formatSnapshotAt("not-a-timestamp"), null);
  assert.equal(formatSnapshotAt(null), null);
});
