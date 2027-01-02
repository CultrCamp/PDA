import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import type { IntegrationItem, IntegrationList } from "../src/integrations.ts";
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

type MailMCPDialogComponent = React.ComponentType<{
  open?: boolean;
  editing?: IntegrationItem | null;
  accounts?: MailAccountItem[];
  existingIntegrations?: IntegrationItem[];
  busy?: boolean;
  error?: string;
  initialErrors?: { label?: string; accountIds?: string };
  onClose: () => void;
  onSaved?: (integration: IntegrationItem) => void | Promise<void>;
  onDiscoveryFailure?: (error: unknown) => void | Promise<void>;
}>;

type IntegrationCardComponent = React.ComponentType<{
  item: IntegrationItem;
  busy: boolean;
  onUpdate: (id: string, patch: Record<string, unknown>) => Promise<IntegrationItem>;
  onDelete: (item: IntegrationItem) => Promise<void>;
  onRefreshManifest: (item: IntegrationItem) => Promise<void>;
  onEditMailMCP?: (integration: IntegrationItem) => void;
}>;

type IntegrationsSettingsComponent = React.ComponentType<{
  initialIntegrations?: IntegrationList | null;
  initialMailAccounts?: MailAccountItem[] | null;
}>;

const dialogModule = await vite.ssrLoadModule("/src/MailMCPDialog.tsx");
const { MailMCPDialog } = dialogModule as {
  MailMCPDialog: MailMCPDialogComponent;
};

const cardModule = await vite.ssrLoadModule("/src/IntegrationCard.tsx");
const { IntegrationCard } = cardModule as {
  IntegrationCard: IntegrationCardComponent;
};

const settingsModule = await vite.ssrLoadModule("/src/IntegrationsSettings.tsx");
const { IntegrationsSettings } = settingsModule as {
  IntegrationsSettings: IntegrationsSettingsComponent;
};

function account(overrides: Partial<MailAccountItem> = {}): MailAccountItem {
  return {
    id: "acc-1",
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

function accountWithSecrets(overrides: Partial<MailAccountItem> = {}): MailAccountItem {
  return {
    ...account(overrides),
    username: "sender@example.test",
    password: "super-secret-password",
  } as MailAccountItem;
}

function integration(overrides: Partial<IntegrationItem> = {}): IntegrationItem {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    owner_id: "00000000-0000-0000-0000-000000000002",
    label: "메일 MCP",
    kind: "mcp_stdio",
    source: "user",
    endpoint: null,
    command: "/opt/pda/bin/pda-mail-mcp",
    args: ["--transport", "stdio", "--config", "/opt/pda/config.yaml"],
    cwd: null,
    secret_ref: null,
    has_secret: false,
    auth_type: "none",
    auth_header: null,
    auth_query_param: null,
    oauth2_flow: "client_credentials",
    oauth2_authorization_url: null,
    oauth2_token_url: null,
    oauth2_client_id: null,
    oauth2_scope: null,
    enabled: true,
    config_schema: { mail_mcp: true, account_ids: [] },
    server_fingerprint: null,
    created_at: "2026-12-27T00:00:00Z",
    updated_at: "2026-12-27T00:00:00Z",
    ...overrides,
  };
}

function plainIntegration(overrides: Partial<IntegrationItem> = {}): IntegrationItem {
  return integration({
    id: "00000000-0000-0000-0000-000000000003",
    label: "monitoring",
    kind: "mcp_http",
    endpoint: "https://mcp.example.test/mcp",
    command: null,
    args: [],
    config_schema: {},
    ...overrides,
  });
}

test("MailMCPDialog create mode uses the suggested label, all accounts and active defaults", () => {
  const html = renderToStaticMarkup(
    React.createElement(MailMCPDialog, {
      accounts: [account()],
      existingIntegrations: [integration({ label: "메일 MCP" })],
      onClose: () => {},
    }),
  );
  assert.match(html, /role="dialog"/);
  assert.match(html, /aria-modal="true"/);
  assert.match(html, /<h2 id="mail-mcp-dialog-title">메일 MCP 추가<\/h2>/);
  assert.match(html, /<label for="mail-mcp-label">이름<\/label>/);
  assert.match(html, /id="mail-mcp-label"[^>]*required=""/);
  assert.match(html, /maxLength="64"/);
  assert.match(html, /id="mail-mcp-label"[^>]*value="메일 MCP 2"/);
  assert.match(html, /id="mail-mcp-scope-all"[^>]*checked=""/);
  assert.match(html, /<span>모든 메일 계정<\/span>/);
  assert.match(html, /<span>특정 메일 계정 선택<\/span>/);
  assert.doesNotMatch(html, /id="mail-mcp-scope-selected"[^>]*checked=""/);
  assert.doesNotMatch(html, /id="mail-mcp-account-/);
  assert.match(html, /id="mail-mcp-enabled"[^>]*checked=""/);
  assert.match(html, /<span>활성<\/span>/);

  // No widget capability toggle and no command/args/cwd/config path inputs.
  assert.doesNotMatch(html, /위젯/);
  assert.doesNotMatch(html, /실행 명령|인수|작업 디렉터리|설정 경로/);
  assert.doesNotMatch(html, /command|args|cwd/i);
  assert.doesNotMatch(html, /<textarea/);
});

test("MailMCPDialog edit mode shows scoped account labels without credentials and wires errors", () => {
  const editing = integration({
    label: "업무 메일",
    enabled: false,
    config_schema: { mail_mcp: true, account_ids: ["acc-1"] },
  });
  const html = renderToStaticMarkup(
    React.createElement(MailMCPDialog, {
      editing,
      accounts: [
        account({ id: "acc-1", label: "업무", mode: "smtp_imap" }),
        accountWithSecrets({ id: "acc-2", label: "개인", mode: "smtp" }),
      ],
      existingIntegrations: [editing],
      error: "같은 이름의 MCP 통합이 이미 있습니다.",
      initialErrors: {
        label: "이름을 입력해 주세요.",
        accountIds: "메일 계정을 하나 이상 선택해 주세요.",
      },
      onClose: () => {},
    }),
  );
  assert.match(html, /<h2 id="mail-mcp-dialog-title">메일 MCP 수정<\/h2>/);
  assert.match(html, /id="mail-mcp-scope-selected"[^>]*checked=""/);
  assert.match(html, /id="mail-mcp-account-acc-1"[^>]*checked=""/);
  assert.doesNotMatch(html, /id="mail-mcp-account-acc-2"[^>]*checked=""/);
  assert.match(html, /<span>업무 · SMTP\+IMAP<\/span>/);
  assert.match(html, /<span>개인 · SMTP만<\/span>/);
  assert.doesNotMatch(html, /super-secret-password/);
  assert.doesNotMatch(html, /sender@example\.test/);
  assert.doesNotMatch(html, /smtp\.example\.test/);
  assert.doesNotMatch(html, /id="mail-mcp-enabled"[^>]*checked=""/);

  assert.match(
    html,
    /<p class="notice" role="alert">같은 이름의 MCP 통합이 이미 있습니다\.<\/p>/,
  );
  assert.match(html, /id="mail-mcp-label"[^>]*aria-invalid="true"/);
  assert.match(
    html,
    /id="mail-mcp-label"[^>]*aria-describedby="mail-mcp-label-error"/,
  );
  assert.match(
    html,
    /<span id="mail-mcp-label-error" class="provider-error" role="alert">이름을 입력해 주세요\.<\/span>/,
  );
  assert.match(html, /id="mail-mcp-scope-selected"[^>]*aria-invalid="true"/);
  assert.match(
    html,
    /id="mail-mcp-scope-selected"[^>]*aria-describedby="mail-mcp-accounts-error"/,
  );
  assert.match(
    html,
    /<span id="mail-mcp-accounts-error" class="provider-error" role="alert">메일 계정을 하나 이상 선택해 주세요\.<\/span>/,
  );
});

test("MailMCPDialog scoped edit shows the empty accounts status when none exist", () => {
  const html = renderToStaticMarkup(
    React.createElement(MailMCPDialog, {
      editing: integration({
        label: "업무 메일",
        config_schema: { mail_mcp: true, account_ids: ["acc-1"] },
      }),
      accounts: [],
      onClose: () => {},
    }),
  );
  assert.match(html, /등록된 메일 계정이 없습니다\./);
});

test("IntegrationCard marks mail MCP integrations and never opens the generic command form", () => {
  const html = renderToStaticMarkup(
    React.createElement(IntegrationCard, {
      item: integration(),
      busy: false,
      onUpdate: async () => integration(),
      onDelete: async () => {},
      onRefreshManifest: async () => {},
      onEditMailMCP: () => {},
    }),
  );
  assert.match(html, /<span class="badge">메일 MCP<\/span>/);
  assert.match(html, /<p class="provider-meta">전송: 메일 MCP<\/p>/);
  assert.doesNotMatch(html, /\/opt\/pda\/bin\/pda-mail-mcp/);
  assert.doesNotMatch(html, /\/opt\/pda\/config\.yaml/);
  assert.doesNotMatch(html, /--config/);
  assert.doesNotMatch(html, /인수:/);
  assert.doesNotMatch(html, /작업 디렉터리:/);
  assert.match(html, />도구 보기<\/button>/);
  assert.match(html, />삭제<\/button>/);
  assert.match(html, /활성/);
  assert.doesNotMatch(html, /id="integration-edit-command-/);
  assert.doesNotMatch(html, /id="integration-edit-args-/);
  assert.doesNotMatch(html, /id="integration-edit-cwd-/);
  assert.doesNotMatch(html, /실행 명령/);
  assert.doesNotMatch(html, /인수 \(한 줄에 하나\)/);
  assert.doesNotMatch(html, /작업 디렉터리 \(비워두면 기존 유지\)/);
  assert.doesNotMatch(html, /위젯 capability/);

  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/IntegrationCard.tsx"),
    "utf8",
  );
  assert.match(source, /if \(mailMCP\) \{\s*onEditMailMCP\?\.\(item\);/);
  assert.match(source, /\{editing && !mailMCP && \(/);
});

test("IntegrationCard does not mark non-mail integrations with the mail MCP badge", () => {
  const html = renderToStaticMarkup(
    React.createElement(IntegrationCard, {
      item: plainIntegration(),
      busy: false,
      onUpdate: async () => plainIntegration(),
      onDelete: async () => {},
      onRefreshManifest: async () => {},
      onEditMailMCP: () => {},
    }),
  );
  assert.doesNotMatch(html, /<span class="badge">메일 MCP<\/span>/);
  assert.match(html, /<span class="badge">사용자<\/span>/);
});

test("IntegrationCard keeps non-mail STDIO command and args visible", () => {
  const html = renderToStaticMarkup(
    React.createElement(IntegrationCard, {
      item: integration({
        id: "00000000-0000-0000-0000-000000000004",
        label: "로컬 도구",
        config_schema: {},
      }),
      busy: false,
      onUpdate: async () => integration(),
      onDelete: async () => {},
      onRefreshManifest: async () => {},
      onEditMailMCP: () => {},
    }),
  );
  assert.doesNotMatch(html, /<span class="badge">메일 MCP<\/span>/);
  assert.match(
    html,
    /<p class="provider-meta">전송: \/opt\/pda\/bin\/pda-mail-mcp --transport stdio --config \/opt\/pda\/config\.yaml<\/p>/,
  );
  assert.match(
    html,
    /<p class="provider-meta">인수: --transport stdio --config \/opt\/pda\/config\.yaml<\/p>/,
  );
  assert.match(html, /<p class="provider-meta">작업 디렉터리: 서버 기본<\/p>/);
});

test("IntegrationsSettings renders the mail MCP section, add button and count summary", () => {
  const emptyHtml = renderToStaticMarkup(
    React.createElement(IntegrationsSettings, {
      initialIntegrations: { items: [] },
      initialMailAccounts: [],
    }),
  );
  assert.match(emptyHtml, /<h2>메일 MCP<\/h2>/);
  assert.match(emptyHtml, /aria-label="메일 MCP 추가"/);
  assert.match(emptyHtml, /title="메일 MCP 추가"/);
  assert.match(emptyHtml, />메일 MCP 추가<\/button>/);
  assert.match(emptyHtml, /메일 MCP 통합 0개 · 활성 0개/);
  assert.match(emptyHtml, /<h2>메일 계정<\/h2>/);
  assert.match(emptyHtml, /등록된 MCP 통합/);

  const items = [
    integration({ id: "mail-1", label: "업무 메일", enabled: true }),
    integration({ id: "mail-2", label: "개인 메일", enabled: false }),
    plainIntegration(),
  ];
  const filledHtml = renderToStaticMarkup(
    React.createElement(IntegrationsSettings, {
      initialIntegrations: { items },
      initialMailAccounts: [],
    }),
  );
  assert.match(filledHtml, /메일 MCP 통합 2개 · 활성 1개/);
  assert.match(filledHtml, /<span class="badge">메일 MCP<\/span>/);
});

test("IntegrationsSettings shows the mail MCP loading state while the list loads", () => {
  const html = renderToStaticMarkup(React.createElement(IntegrationsSettings));
  assert.match(html, /<h2>메일 MCP<\/h2>/);
  assert.match(html, />메일 MCP 추가<\/button>/);
  assert.match(html, /메일 MCP 통합을 불러오는 중입니다\./);
});
