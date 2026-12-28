import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

type ServerTimezoneState = {
  status: "idle" | "loading" | "ready" | "error" | "unavailable";
  timezone: string | null;
  version: number | null;
  error: string | null;
};

type Message = {
  id: string;
  turn_id: string;
  sequence: number;
  role: "user" | "assistant";
  text: string;
  state: "queued" | "running" | "succeeded" | "failed" | "cancelled";
  error_code: string | null;
  created_at: string;
};

type Attachment = {
  id: string;
  filename?: string | null;
  kind: "image" | "pdf" | "text" | "office";
  mime: string;
  size: number;
  content_hash: string;
  consent: boolean;
  persistence: boolean;
  status: "uploaded" | "attached" | "expired" | "deleted";
  expires_at?: string | null;
  expired?: boolean;
  created_at: string;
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

const formatModule = await vite.ssrLoadModule("/src/serverTimezoneFormat.ts");
const contextModule = await vite.ssrLoadModule("/src/ServerTimezoneContext.tsx");
const chatMessagesModule = await vite.ssrLoadModule("/src/ChatMessages.tsx");
const attachmentChipModule = await vite.ssrLoadModule("/src/ui/AttachmentChip.tsx");
const historyViewModule = await vite.ssrLoadModule("/src/HistoryView.tsx");
const inboxViewModule = await vite.ssrLoadModule("/src/InboxView.tsx");

const { formatTimeInZone } = formatModule as {
  formatTimeInZone: (
    iso: string | null | undefined,
    timeZone: string | null | undefined,
  ) => string;
};

const { ServerTimezoneProvider, TimezoneUnconfirmedNotice } = contextModule as {
  ServerTimezoneProvider: React.ComponentType<{
    mode: "authenticated" | "unavailable";
    children: React.ReactNode;
    initialState?: ServerTimezoneState;
  }>;
  TimezoneUnconfirmedNotice: React.ComponentType<{
    state: ServerTimezoneState;
    onRetry: () => void;
  }>;
};

const { HistoryView } = historyViewModule as {
  HistoryView: React.ComponentType<{
    online: boolean;
    backendMode: "normal" | "degraded" | "unknown";
    onReturnToActive: () => void;
  }>;
};

const { InboxView } = inboxViewModule as {
  InboxView: React.ComponentType<{
    online?: boolean;
    backendMode?: "normal" | "degraded" | "unknown";
  }>;
};

const { ChatMessages } = chatMessagesModule as {
  ChatMessages: React.ComponentType<{
    latestTurn: Message | undefined;
    reply: Message | undefined;
    partial: string | undefined;
    inProgress: boolean;
    cancelling: readonly string[];
    onCancel: (turnId: string) => void;
    authDenied: boolean;
    loadError: boolean;
    conversation: undefined;
    onReconnect: () => void;
  }>;
};

const { AttachmentChip } = attachmentChipModule as {
  AttachmentChip: React.ComponentType<{
    attachment: Attachment;
    mode?: "full" | "pending";
  }>;
};

function message(createdAt: string): Message {
  return {
    id: "message-1",
    turn_id: "turn-1",
    sequence: 1,
    role: "user",
    text: "안녕",
    state: "succeeded",
    error_code: null,
    created_at: createdAt,
  };
}

function attachment(expiresAt: string | null): Attachment {
  return {
    id: "attachment-1",
    filename: "notes.txt",
    kind: "text",
    mime: "text/plain",
    size: 128,
    content_hash: "0".repeat(64),
    consent: true,
    persistence: true,
    status: "attached",
    expires_at: expiresAt,
    created_at: "2026-12-26T00:00:00Z",
  };
}

function renderChatMessages(initialState: ServerTimezoneState, createdAt: string): string {
  return renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      { mode: "authenticated", initialState },
      React.createElement(ChatMessages, {
        latestTurn: message(createdAt),
        reply: undefined,
        partial: undefined,
        inProgress: false,
        cancelling: [],
        onCancel: () => {},
        authDenied: false,
        loadError: false,
        conversation: undefined,
        onReconnect: () => {},
      }),
    ),
  );
}

function renderAttachmentChip(initialState: ServerTimezoneState, expiresAt: string): string {
  return renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      { mode: "authenticated", initialState },
      React.createElement(AttachmentChip, {
        attachment: attachment(expiresAt),
      }),
    ),
  );
}

function chatMessageTime(html: string): string {
  const match = /<span class="chat-message-time">([^<]*)<\/span>/.exec(html);
  assert.ok(match, `chat-message-time span not found in: ${html}`);
  return match[1];
}

test("ChatMessages renders the turn time in the server timezone", () => {
  const instant = "2026-06-15T18:30:00Z";
  const seoulState: ServerTimezoneState = {
    status: "ready",
    timezone: "Asia/Seoul",
    version: 1,
    error: null,
  };
  const seoulHtml = renderChatMessages(seoulState, instant);
  const seoulTime = chatMessageTime(seoulHtml);
  assert.equal(seoulTime, formatTimeInZone(instant, "Asia/Seoul"));

  const newYorkHtml = renderChatMessages(
    { ...seoulState, timezone: "America/New_York" },
    instant,
  );
  const newYorkTime = chatMessageTime(newYorkHtml);
  assert.equal(newYorkTime, formatTimeInZone(instant, "America/New_York"));
  assert.notEqual(seoulTime, newYorkTime);
});

test("ChatMessages shows a placeholder instead of browser-local time when the server timezone is unavailable", () => {
  const instant = "2026-06-15T18:30:00Z";
  for (const state of [
    { status: "loading", timezone: null, version: null, error: null },
    {
      status: "error",
      timezone: null,
      version: null,
      error: "서버에 연결할 수 없습니다.",
    },
  ] satisfies ServerTimezoneState[]) {
    const html = renderChatMessages(state, instant);
    assert.equal(
      chatMessageTime(html),
      "-",
      `status ${state.status} must not fall back to browser-local time`,
    );
  }
});

function renderWithTimezone(
  Component: React.ComponentType<Record<string, unknown>>,
  props: Record<string, unknown>,
  initialState: ServerTimezoneState,
): string {
  return renderToStaticMarkup(
    React.createElement(
      ServerTimezoneProvider,
      { mode: "authenticated", initialState },
      React.createElement(Component, props),
    ),
  );
}

test("HistoryView and InboxView show an explicit timezone loading state instead of 날짜 없음", () => {
  const loadingState: ServerTimezoneState = {
    status: "loading",
    timezone: null,
    version: null,
    error: null,
  };
  const historyHtml = renderWithTimezone(
    HistoryView,
    { online: true, backendMode: "normal", onReturnToActive: () => {} },
    loadingState,
  );
  assert.match(historyHtml, /서버 시간대를 확인하는 중입니다\./);
  assert.match(historyHtml, /role="status"/);
  assert.doesNotMatch(historyHtml, /날짜 없음/);

  const inboxHtml = renderWithTimezone(
    InboxView,
    { online: true, backendMode: "normal" },
    loadingState,
  );
  assert.match(inboxHtml, /서버 시간대를 확인하는 중입니다\./);
  assert.doesNotMatch(inboxHtml, /날짜 없음/);
});

test("HistoryView and InboxView show timezone error and retry UI when lookup fails", () => {
  const errorState: ServerTimezoneState = {
    status: "error",
    timezone: null,
    version: null,
    error: "서버 시간대를 불러올 수 없습니다.",
  };
  for (const [name, Component, props] of [
    ["HistoryView", HistoryView, { online: true, backendMode: "normal", onReturnToActive: () => {} }],
    ["InboxView", InboxView, { online: true, backendMode: "normal" }],
  ] as const) {
    const html = renderWithTimezone(
      Component as React.ComponentType<Record<string, unknown>>,
      props,
      errorState,
    );
    assert.ok(html.includes("서버 시간대를 불러올 수 없습니다."), `${name}: ${html.slice(0, 500)}`);
    assert.match(html, /시간대 다시 불러오기/);
    assert.match(html, /role="alert"/);
    assert.doesNotMatch(html, /날짜 없음/, name);
  }
});

test("HistoryView and InboxView wire the timezone retry control to useServerTimezone().refresh()", () => {
  for (const file of ["HistoryView.tsx", "InboxView.tsx"]) {
    const source = fs.readFileSync(
      path.resolve(import.meta.dirname, "../src", file),
      "utf8",
    );
    assert.match(
      source,
      /const \{ state: timezoneState, refresh: refreshTimezone \} = useServerTimezone\(\)/,
      file,
    );
    assert.match(
      source,
      /<TimezoneUnconfirmedNotice[\s\S]*?state=\{timezoneState\}[\s\S]*?onRetry=\{\(\) => void refreshTimezone\(\)\}/,
      file,
    );
    assert.doesNotMatch(source, /useDisplayTimezone\(\)/, file);
  }
});

test("timezone unconfirmed notice renders retry only for the error state and calls onRetry", () => {
  const loadingHtml = renderToStaticMarkup(
    React.createElement(TimezoneUnconfirmedNotice, {
      state: { status: "loading", timezone: null, version: null, error: null },
      onRetry: () => {},
    }),
  );
  assert.match(loadingHtml, /서버 시간대를 확인하는 중입니다\./);
  assert.doesNotMatch(loadingHtml, /다시 불러오기/);

  const readyHtml = renderToStaticMarkup(
    React.createElement(TimezoneUnconfirmedNotice, {
      state: { status: "ready", timezone: "Asia/Seoul", version: 1, error: null },
      onRetry: () => {},
    }),
  );
  assert.equal(readyHtml, "");

  const errorState: ServerTimezoneState = {
    status: "error",
    timezone: null,
    version: null,
    error: "서버 시간대를 불러올 수 없습니다.",
  };
  const errorHtml = renderToStaticMarkup(
    React.createElement(TimezoneUnconfirmedNotice, {
      state: errorState,
      onRetry: () => {},
    }),
  );
  assert.match(errorHtml, /서버 시간대를 불러올 수 없습니다\./);
  assert.match(errorHtml, /시간대 다시 불러오기/);

  let retries = 0;
  const element = TimezoneUnconfirmedNotice({
    state: errorState,
    onRetry: () => {
      retries += 1;
    },
  }) as React.ReactElement | null;
  assert.ok(element);
  function findRetry(node: unknown): { props: { onClick?: () => void } } | null {
    if (Array.isArray(node)) {
      for (const child of node) {
        const found = findRetry(child);
        if (found) return found;
      }
      return null;
    }
    if (!node || typeof node !== "object" || !("props" in node)) return null;
    const props = (node as { props?: Record<string, unknown> }).props;
    if (!props) return null;
    if (typeof props.onClick === "function" && props.children === "시간대 다시 불러오기") {
      return node as { props: { onClick?: () => void } };
    }
    return findRetry(props.children);
  }
  const retryButton = findRetry(element);
  assert.ok(retryButton, "retry button must be rendered");
  retryButton.props.onClick?.();
  assert.equal(retries, 1);
});

test("AttachmentChip renders the expiry date in the server timezone", () => {
  const instant = "2027-01-23T02:00:00Z";
  const html = renderAttachmentChip(
    { status: "ready", timezone: "Asia/Seoul", version: 1, error: null },
    instant,
  );
  assert.ok(html.includes("만료 2027-01-23"), html);
  assert.ok(!html.includes("2027-01-22"), html);
});

test("AttachmentChip omits the expiry when the server timezone is unavailable", () => {
  const instant = "2027-01-23T02:00:00Z";
  for (const state of [
    { status: "loading", timezone: null, version: null, error: null },
    {
      status: "error",
      timezone: null,
      version: null,
      error: "서버에 연결할 수 없습니다.",
    },
  ] satisfies ServerTimezoneState[]) {
    const html = renderAttachmentChip(state, instant);
    assert.ok(
      !html.includes("만료"),
      `status ${state.status} must not fall back to browser-local expiry`,
    );
  }
});
