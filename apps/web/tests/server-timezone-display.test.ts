import assert from "node:assert/strict";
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

const { formatTimeInZone } = formatModule as {
  formatTimeInZone: (
    iso: string | null | undefined,
    timeZone: string | null | undefined,
  ) => string;
};

const { ServerTimezoneProvider } = contextModule as {
  ServerTimezoneProvider: React.ComponentType<{
    mode: "authenticated" | "unavailable";
    children: React.ReactNode;
    initialState?: ServerTimezoneState;
  }>;
};

const { ChatMessages } = chatMessagesModule as {
  ChatMessages: React.ComponentType<{
    latestTurn: Message | undefined;
    reply: Message | undefined;
    partial: string | undefined;
    partialWidgetList: undefined;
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
        partialWidgetList: undefined,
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
