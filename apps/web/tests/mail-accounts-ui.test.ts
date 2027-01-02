import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import type { MailAccountItem } from "../src/mailApi.ts";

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

type MailLoadState = "error" | "denied" | "stale" | "degraded";

type MailAccountsSectionComponent = React.ComponentType<{
  initialState?: {
    accounts?: MailAccountItem[] | null;
    allowlist?: string[];
    allowlistError?: string;
    loading?: boolean;
    loadFailure?: { kind: MailLoadState; message: string } | null;
    online?: boolean;
  };
}>;

type MailAccountDialogComponent = React.ComponentType<{
  account?: MailAccountItem;
  busy: boolean;
  error: string;
  onClose: () => void;
  onCreate?: (payload: unknown) => Promise<void>;
  onUpdate?: (id: string, patch: unknown) => Promise<void>;
  initialErrors?: Partial<Record<string, string>>;
}>;

type IntegrationsSettingsComponent = React.ComponentType<Record<string, never>>;

const sectionModule = await vite.ssrLoadModule("/src/MailAccountsSection.tsx");
const { MailAccountsSection } = sectionModule as {
  MailAccountsSection: MailAccountsSectionComponent;
};

const dialogModule = await vite.ssrLoadModule("/src/MailAccountDialog.tsx");
const { MailAccountDialog } = dialogModule as {
  MailAccountDialog: MailAccountDialogComponent;
};

const integrationsModule = await vite.ssrLoadModule("/src/IntegrationsSettings.tsx");
const { IntegrationsSettings } = integrationsModule as {
  IntegrationsSettings: IntegrationsSettingsComponent;
};

function account(overrides: Partial<MailAccountItem> = {}): MailAccountItem {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    label: "업무",
    mode: "smtp_imap",
    enabled: true,
    access: { read: true, write: false },
    smtp: {
      host: "smtp.example.test",
      port: 587,
      tls: true,
      username_set: true,
      password_set: true,
    },
    imap: {
      host: "imap.example.test",
      port: 993,
      tls: true,
      username_set: true,
      password_set: false,
    },
    created_at: "2026-12-27T00:00:00Z",
    updated_at: "2026-12-27T00:00:00Z",
    ...overrides,
  };
}

function accountWithSecrets(): MailAccountItem {
  return {
    ...account(),
    username: "sender@example.test",
    password: "super-secret-password",
  } as MailAccountItem;
}

test("MailAccountsSection renders the empty state and add button", () => {
  const html = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: { accounts: [], allowlist: [], loading: false, online: true },
    }),
  );
  assert.match(html, /data-async-state="empty"/);
  assert.match(
    html,
    /등록된 메일 계정이 없습니다\. \+ 버튼으로 메일 계정을 추가해 주세요\./,
  );
  assert.match(html, /aria-label="새 메일 계정 추가"/);
  assert.match(html, /title="새 메일 계정 추가"/);
  assert.match(html, /화이트리스트가 비어 있어 메일을 보낼 수 없습니다\./);
});

test("MailAccountsSection renders account data without raw credentials", () => {
  const html = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: {
        accounts: [accountWithSecrets()],
        allowlist: ["alice@example.test"],
        loading: false,
        online: true,
      },
    }),
  );
  assert.match(html, /<strong>업무<\/strong>/);
  assert.match(html, /<span class="badge">SMTP\+IMAP<\/span>/);
  assert.match(html, /<span class="badge">활성<\/span>/);
  assert.match(html, /<span class="badge">읽기 허용<\/span>/);
  assert.match(html, /<span class="badge">쓰기 차단<\/span>/);
  assert.match(
    html,
    /SMTP: smtp\.example\.test · 포트 587 · TLS 켜짐 · 자격 증명 저장됨/,
  );
  assert.match(
    html,
    /IMAP: imap\.example\.test · 포트 993 · TLS 켜짐 · 자격 증명 미설정/,
  );
  assert.match(html, />수정<\/button>/);
  assert.match(html, />삭제<\/button>/);
  assert.doesNotMatch(html, /super-secret-password/);
  assert.doesNotMatch(html, /sender@example\.test/);
});

test("MailAccountsSection shows only endpoints included in the account mode", () => {
  const smtpOnly = account({
    mode: "smtp",
    label: "발송",
    imap: {
      host: "imap.example.test",
      port: 993,
      tls: true,
      username_set: true,
      password_set: true,
    },
  });
  const html = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: {
        accounts: [smtpOnly],
        allowlist: ["alice@example.test"],
        loading: false,
        online: true,
      },
    }),
  );
  assert.match(html, /<span class="badge">SMTP만<\/span>/);
  assert.match(html, /smtp\.example\.test/);
  assert.doesNotMatch(html, /imap\.example\.test/);
});

test("MailAccountsSection renders allowlist addresses with delete buttons", () => {
  const html = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: {
        accounts: [],
        allowlist: ["alice@example.test", "bob@example.test"],
        loading: false,
        online: true,
      },
    }),
  );
  assert.match(html, /alice@example\.test/);
  assert.match(html, /aria-label="alice@example\.test 삭제"/);
  assert.match(html, /aria-label="bob@example\.test 삭제"/);
  assert.match(html, /이메일 주소/);
  assert.match(html, />추가<\/button>/);
  assert.doesNotMatch(html, /화이트리스트가 비어 있어 메일을 보낼 수 없습니다\./);
});

test("MailAccountsSection wires allowlist errors to the email input", () => {
  const html = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: {
        accounts: [],
        allowlist: [],
        allowlistError: "이메일 주소를 입력해 주세요.",
        loading: false,
        online: true,
      },
    }),
  );
  assert.match(html, /id="mail-allowlist-address"[^>]*aria-invalid="true"/);
  assert.match(
    html,
    /id="mail-allowlist-address"[^>]*aria-describedby="mail-allowlist-address-error"/,
  );
  assert.match(
    html,
    /<p id="mail-allowlist-address-error" class="provider-error" role="alert">이메일 주소를 입력해 주세요\.<\/p>/,
  );
});

test("MailAccountDialog renders create fields and defaults", () => {
  const html = renderToStaticMarkup(
    React.createElement(MailAccountDialog, {
      busy: false,
      error: "",
      onClose: () => {},
      onCreate: async () => {},
    }),
  );
  assert.match(html, /role="dialog"/);
  assert.match(html, /aria-modal="true"/);
  assert.match(
    html,
    /<h2 id="mail-account-dialog-title">메일 계정 추가<\/h2>/,
  );
  assert.match(html, /<label for="mail-account-label">이름<\/label>/);
  assert.match(html, /id="mail-account-label"[^>]*required=""/);
  assert.match(html, /maxLength="64"/);
  assert.match(html, /<option value="smtp_imap" selected="">SMTP\+IMAP<\/option>/);
  assert.match(html, /<option value="smtp">SMTP만<\/option>/);
  assert.match(html, /<option value="imap">IMAP만<\/option>/);
  assert.match(html, /id="mail-account-smtp-host"[^>]*required=""/);
  assert.match(html, /id="mail-account-imap-host"[^>]*required=""/);
  assert.match(html, /id="mail-account-smtp-port"[^>]*value="587"/);
  assert.match(html, /id="mail-account-imap-port"[^>]*value="993"/);
  assert.match(html, /id="mail-account-smtp-tls"[^>]*checked=""/);
  assert.match(html, /id="mail-account-imap-tls"[^>]*checked=""/);
  assert.match(html, /id="mail-account-smtp-password"[^>]*type="password"/);
  assert.match(html, /id="mail-account-imap-password"[^>]*type="password"/);
  assert.match(html, /autoComplete="new-password"/);
  assert.match(html, /<span>활성<\/span>/);
  assert.match(html, /<span>읽기<\/span>/);
  assert.match(html, /<span>쓰기<\/span>/);
  assert.doesNotMatch(html, /변경 시에만 입력/);
});

test("MailAccountDialog edit starts credentials empty and respects the account mode", () => {
  const smtpOnly = account({
    label: "개인",
    mode: "smtp",
    smtp: {
      host: "smtp.example.test",
      port: 2525,
      tls: false,
      username_set: true,
      password_set: true,
    },
    imap: {
      host: "imap.example.test",
      port: 993,
      tls: true,
      username_set: true,
      password_set: true,
    },
  });
  const html = renderToStaticMarkup(
    React.createElement(MailAccountDialog, {
      account: smtpOnly,
      busy: false,
      error: "",
      onClose: () => {},
      onUpdate: async () => {},
    }),
  );
  assert.match(
    html,
    /<h2 id="mail-account-dialog-title">메일 계정 수정<\/h2>/,
  );
  assert.match(html, /id="mail-account-smtp-host"[^>]*value="smtp\.example\.test"/);
  assert.match(html, /id="mail-account-smtp-port"[^>]*value="2525"/);
  assert.doesNotMatch(html, /id="mail-account-imap-host"/);
  assert.doesNotMatch(html, /id="mail-account-imap-port"/);
  assert.match(html, /placeholder="변경 시에만 입력"/);
  assert.match(html, /id="mail-account-smtp-username"[^>]*value=""/);
  assert.match(html, /id="mail-account-smtp-password"[^>]*value=""/);

  const imapOnly = account({
    mode: "imap",
    label: "수신",
    smtp: {
      host: "smtp.example.test",
      port: 587,
      tls: true,
      username_set: true,
      password_set: true,
    },
    imap: {
      host: "imap.example.test",
      port: 993,
      tls: true,
      username_set: true,
      password_set: true,
    },
  });
  const imapHtml = renderToStaticMarkup(
    React.createElement(MailAccountDialog, {
      account: imapOnly,
      busy: false,
      error: "",
      onClose: () => {},
      onUpdate: async () => {},
    }),
  );
  assert.doesNotMatch(imapHtml, /id="mail-account-smtp-host"/);
  assert.match(imapHtml, /id="mail-account-imap-host"/);
});

test("MailAccountDialog wires field errors and modal API errors to alerts", () => {
  const html = renderToStaticMarkup(
    React.createElement(MailAccountDialog, {
      busy: false,
      error: "같은 이름의 메일 계정이 이미 있습니다.",
      onClose: () => {},
      onCreate: async () => {},
      initialErrors: {
        label: "이름을 입력해 주세요.",
        smtpHost: "호스트를 입력해 주세요.",
      },
    }),
  );
  assert.match(html, /<p class="notice" role="alert">같은 이름의 메일 계정이 이미 있습니다\.<\/p>/);
  assert.match(html, /id="mail-account-label"[^>]*aria-invalid="true"/);
  assert.match(
    html,
    /id="mail-account-label"[^>]*aria-describedby="mail-account-label-error"/,
  );
  assert.match(
    html,
    /<span id="mail-account-label-error" class="provider-error" role="alert">이름을 입력해 주세요\.<\/span>/,
  );
  assert.match(html, /id="mail-account-smtp-host"[^>]*aria-invalid="true"/);
  assert.match(
    html,
    /id="mail-account-smtp-host"[^>]*aria-describedby="mail-account-smtp-host-error"/,
  );
});

test("MailAccountsSection renders loading, error, denied, stale and degraded states", () => {
  const loading = renderToStaticMarkup(React.createElement(MailAccountsSection));
  assert.match(loading, /data-async-state="loading"/);
  assert.match(loading, /메일 계정을 불러오는 중입니다\./);

  const errorHtml = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: {
        accounts: null,
        loading: false,
        loadFailure: {
          kind: "error",
          message: "메일 요청을 처리할 수 없습니다.",
        },
      },
    }),
  );
  assert.match(errorHtml, /data-async-state="error"/);
  assert.match(errorHtml, /메일 요청을 처리할 수 없습니다\./);
  assert.match(errorHtml, /다시 시도/);

  const deniedHtml = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: {
        accounts: null,
        loading: false,
        loadFailure: {
          kind: "denied",
          message: "로그인이 필요합니다. 다시 로그인해 주세요.",
        },
      },
    }),
  );
  assert.match(deniedHtml, /data-async-state="denied"/);
  assert.match(deniedHtml, /인증이 필요합니다\. 로그인이 필요합니다\./);
  assert.doesNotMatch(deniedHtml, /다시 시도/);

  const staleHtml = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: {
        accounts: [account()],
        allowlist: ["alice@example.test"],
        loading: false,
        loadFailure: {
          kind: "stale",
          message: "메일 요청을 처리할 수 없습니다.",
        },
      },
    }),
  );
  assert.match(staleHtml, /data-async-state="stale"/);
  assert.match(staleHtml, /<strong>업무<\/strong>/);

  const degradedHtml = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: {
        accounts: [account()],
        allowlist: ["alice@example.test"],
        loading: false,
        loadFailure: {
          kind: "degraded",
          message: "메일 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        },
      },
    }),
  );
  assert.match(degradedHtml, /data-async-state="degraded"/);
  assert.match(degradedHtml, /메일 저장소에 연결할 수 없습니다/);

  const offlineHtml = renderToStaticMarkup(
    React.createElement(MailAccountsSection, {
      initialState: {
        accounts: [account()],
        allowlist: ["alice@example.test"],
        loading: false,
        online: false,
      },
    }),
  );
  assert.match(offlineHtml, /data-async-state="stale"/);
  assert.match(
    offlineHtml,
    /오프라인 상태입니다\. 마지막으로 불러온 목록을 표시합니다\./,
  );
  assert.match(offlineHtml, /<strong>업무<\/strong>/);
});

test("IntegrationsSettings includes the mail accounts section", () => {
  const html = renderToStaticMarkup(React.createElement(IntegrationsSettings));
  assert.match(html, /<h2>메일 계정<\/h2>/);
  assert.match(html, /새 메일 계정 추가/);
  assert.match(html, /등록된 MCP 통합/);
});
