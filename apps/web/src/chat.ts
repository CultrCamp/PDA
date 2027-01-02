import { authenticatedFetch, csrfToken } from "./authApi.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";
import type { OpsDiagnostics } from "./slotDiagnostics";
import type { CharacterBundle } from "./characters";
import { isChatEvent, isOwnerEvent } from "./events.ts";
import type { ChatEvent, OwnerEvent } from "./events.ts";
import { t } from "./i18n/store.ts";

export type { ChatEvent, ChatEventEnvelope, OwnerEvent } from "./events.ts";

export type TurnState = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export type Conversation = {
  id: string;
  persona_id?: string;
  persona_name: string;
  created_at?: string;
  version?: number;
  active?: boolean;
  last_activity?: string | null;
  message_count?: number;
  preview?: string | null;
  character_id?: string | null;
  bundle_version?: number | null;
  character?: CharacterBundle | null;
  status?: "open" | "archived";
  archived_at?: string | null;
  ephemeral?: boolean;
};

export type TextPart = {
  type: "text";
  text: string;
};

export type WidgetPart = {
  type: "widget";
  widget_id?: string | null;
  mode: "template" | "guideline" | "generated";
  html: string;
  template_hash: string;
  widget_version: number;
};

export type MessagePart = TextPart | WidgetPart;

export type AttachmentKind = "image" | "pdf" | "text" | "office";

export type AttachmentStatus = "uploaded" | "attached" | "expired" | "deleted";

export type Attachment = {
  id: string;
  conversation_id?: string | null;
  message_id?: string | null;
  filename?: string | null;
  kind: AttachmentKind;
  mime: string;
  size: number;
  content_hash: string;
  consent: boolean;
  persistence: boolean;
  status: AttachmentStatus;
  expires_at?: string | null;
  expired?: boolean;
  created_at: string;
  has_derived?: boolean;
};

export type AttachmentFormat = {
  kind: AttachmentKind;
  mime: string;
  extensions: string[];
};

export type AttachmentLimits = {
  max_bytes: number;
  max_per_message: number;
  upload_ttl_seconds: number;
  allowed: AttachmentFormat[];
};

export type Message = {
  id: string;
  conversation_id?: string | null;
  turn_id: string;
  sequence: number;
  role: "user" | "assistant";
  text: string;
  state: TurnState;
  error_code: string | null;
  created_at: string;
  version?: number;
  expires_at?: string | null;
  expired?: boolean;
  parts?: MessagePart[];
  attachments?: Attachment[];
};

export type MessageFilters = {
  q?: string;
  from?: string;
  to?: string;
  from_date?: string;
  to_date?: string;
};

export type EphemeralStatus = {
  active: boolean;
  recall_existing_memories: boolean;
  conversation_id: string | null;
  expires_at: string | null;
  ttl_seconds: number;
};

export type RetentionSetting = {
  owner_id: string;
  retention_days: number;
  archive_days: number | null;
  version: number;
  updated_at: string | null;
  controllable_deletion_scope: string[];
  external_retention_note: string;
  backup_delay_note: string;
};

export class ChatRequestError extends Error {
  public readonly status: number;
  public readonly code: string;
  public readonly reason: string | null;

  constructor(
    status: number,
    message: string,
    code: string = "request_error",
    reason: string | null = null,
  ) {
    super(message);
    this.name = "ChatRequestError";
    this.status = status;
    this.code = code;
    this.reason = reason;
  }
}

export async function chatRequest<T>(path: string, options?: RequestInit, timeoutMs = 7000): Promise<T> {
  const deadline = AbortSignal.timeout(timeoutMs);
  const signal = options?.signal ? AbortSignal.any([options.signal, deadline]) : deadline;
  const headers = new Headers(options?.headers);
  headers.set("X-CSRF-Token", csrfToken());
  const url = `/api/v1${path}`;
  const response = await authenticatedFetch(url, {
    cache: "no-store",
    ...options,
    headers,
    signal,
  });
  if (isSessionExpiredStatus(response.status)) expireSession();
  if (!response.ok) {
    const error = (await response.json().catch(() => ({}))) as {
      code?: string;
      message?: string;
      reason?: string;
    };
    throw new ChatRequestError(
      response.status,
      error.message ?? t("chat.error.connect"),
      error.code ?? "request_error",
      typeof error.reason === "string" ? error.reason : null,
    );
  }
  return response.json() as Promise<T>;
}

export async function readMessages(signal: AbortSignal, after = 0): Promise<Message[]> {
  const messages: Message[] = [];
  let cursor: number | null = after;
  while (cursor !== null) {
    const page: { items: Message[]; next_cursor: number | null } = await chatRequest(
      `/messages?after=${cursor}`,
      { signal },
    );
    messages.push(...page.items);
    cursor = page.next_cursor;
  }
  return messages;
}

export async function readConversations(signal: AbortSignal): Promise<Conversation[]> {
  const page = await chatRequest<{ items: Conversation[] }>("/conversations?limit=50", { signal });
  return page.items;
}

export async function readConversation(
  conversationId: string,
  signal: AbortSignal,
): Promise<Conversation> {
  return chatRequest<Conversation>(`/conversations/${encodeURIComponent(conversationId)}`, {
    signal,
  });
}

export async function readConversationMessages(
  conversationId: string,
  signal: AbortSignal,
  filters?: MessageFilters,
): Promise<Message[]> {
  const messages: Message[] = [];
  let cursor: number | null = 0;
  while (cursor !== null) {
    const params = new URLSearchParams({ after: String(cursor), limit: "100" });
    if (filters?.q?.trim()) params.set("q", filters.q.trim());
    if (filters?.from) params.set("from", filters.from);
    if (filters?.to) params.set("to", filters.to);
    if (filters?.from_date) params.set("from_date", filters.from_date);
    if (filters?.to_date) params.set("to_date", filters.to_date);
    const page: { items: Message[]; next_cursor: number | null } = await chatRequest(
      `/conversations/${encodeURIComponent(conversationId)}/messages?${params.toString()}`,
      { signal },
    );
    messages.push(...page.items);
    cursor = page.next_cursor;
  }
  return messages;
}

export async function searchHistoryMessages(
  filters: MessageFilters & { conversationId?: string },
  signal: AbortSignal,
): Promise<Message[]> {
  const params = new URLSearchParams({ limit: "100" });
  if (filters.conversationId) {
    params.set("conversation_id", filters.conversationId);
  } else {
    params.set("scope", "all");
  }
  if (filters.q?.trim()) params.set("q", filters.q.trim());
  if (filters.from) params.set("from", filters.from);
  if (filters.to) params.set("to", filters.to);
  if (filters.from_date) params.set("from_date", filters.from_date);
  if (filters.to_date) params.set("to_date", filters.to_date);
  const page = await chatRequest<{ items: Message[]; next_cursor: number | null }>(
    `/messages?${params.toString()}`,
    { signal },
  );
  return page.items;
}

export type EventsBatch = {
  readonly chat: ChatEvent[];
  readonly owner: OwnerEvent[];
};

const MAX_EVENT_PAGES = 100;

function normalizeCursor(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.floor(value));
}

function nextCursor(value: unknown, current: number): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return value > current ? value : null;
}

export async function readEventsPage(
  after: number,
  ownerAfter: number,
  signal: AbortSignal,
): Promise<EventsBatch> {
  const chat: ChatEvent[] = [];
  const owner: OwnerEvent[] = [];
  let chatCursor = normalizeCursor(after);
  let ownerCursor = normalizeCursor(ownerAfter);
  let pages = 0;
  while (pages < MAX_EVENT_PAGES) {
    const query = `after=${chatCursor}&limit=100${
      ownerCursor > 0 ? `&owner_after=${ownerCursor}` : ""
    }`;
    const page = await chatRequest<{
      items?: unknown[];
      next_cursor?: number | null;
      next_owner_cursor?: number | null;
    }>(`/events?${query}`, { signal });
    pages += 1;
    if (Array.isArray(page.items)) {
      for (const item of page.items) {
        if (isChatEvent(item)) chat.push(item);
        else if (isOwnerEvent(item)) owner.push(item);
      }
    }
    const advancedChat = nextCursor(page.next_cursor, chatCursor);
    const advancedOwner = nextCursor(page.next_owner_cursor, ownerCursor);
    if (advancedChat === null && advancedOwner === null) break;
    if (advancedChat !== null) chatCursor = advancedChat;
    if (advancedOwner !== null) ownerCursor = advancedOwner;
  }
  return { chat, owner };
}

export async function readEventsSince(after: number, signal: AbortSignal): Promise<ChatEvent[]> {
  const batch = await readEventsPage(after, 0, signal);
  return batch.chat;
}

export async function readEphemeralStatus(signal: AbortSignal): Promise<EphemeralStatus> {
  return chatRequest<EphemeralStatus>("/ephemeral", { signal });
}

export async function startEphemeral(recallExistingMemories: boolean): Promise<EphemeralStatus> {
  return chatRequest<EphemeralStatus>("/ephemeral/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ recall_existing_memories: recallExistingMemories }),
  });
}

export async function setEphemeralRecall(recallExistingMemories: boolean): Promise<EphemeralStatus> {
  return chatRequest<EphemeralStatus>("/ephemeral/recall", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ recall_existing_memories: recallExistingMemories }),
  });
}

export async function stopEphemeral(): Promise<EphemeralStatus> {
  return chatRequest<EphemeralStatus>("/ephemeral/stop", { method: "POST" });
}

export async function readRetention(signal: AbortSignal): Promise<RetentionSetting> {
  return chatRequest<RetentionSetting>("/settings/retention", { signal });
}

export async function saveRetention(input: {
  expected_version: number;
  retention_days: number;
  archive_days: number | null;
}): Promise<RetentionSetting> {
  return chatRequest<RetentionSetting>("/settings/retention", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
}

export async function archiveConversation(conversationId: string): Promise<Conversation> {
  return chatRequest<Conversation>(`/conversations/${encodeURIComponent(conversationId)}/archive`, {
    method: "POST",
  });
}

export async function deleteConversation(conversationId: string): Promise<{ deleted: boolean }> {
  return chatRequest<{ deleted: boolean }>(`/conversations/${encodeURIComponent(conversationId)}`, {
    method: "DELETE",
  });
}

export async function readDiagnostics(signal: AbortSignal): Promise<OpsDiagnostics | null> {
  try {
    return await chatRequest<OpsDiagnostics>("/ops/diagnostics", { signal });
  } catch (error) {
    if (error instanceof ChatRequestError && error.status === 404) {
      return null;
    }
    throw error;
  }
}

export async function readAttachmentLimits(signal?: AbortSignal): Promise<AttachmentLimits> {
  return chatRequest<AttachmentLimits>("/attachments/limits", { signal });
}

export async function uploadAttachment(file: File): Promise<Attachment> {
  const form = new FormData();
  form.set("file", file);
  // 파일 선택 자체가 첨부·분석·전송 동의다. 서버의 동의 기록 계약은 유지한다.
  form.set("consent", "true");
  return chatRequest<Attachment>("/attachments", { method: "POST", body: form }, 60000);
}

export async function deleteAttachment(attachmentId: string): Promise<Attachment> {
  return chatRequest<Attachment>(`/attachments/${encodeURIComponent(attachmentId)}`, {
    method: "DELETE",
  });
}

export function attachmentContentPath(attachmentId: string): string {
  return `/api/v1/attachments/${encodeURIComponent(attachmentId)}/content`;
}
