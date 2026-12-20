import { csrfToken } from "./AuthGate";

export type TurnState = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export type Conversation = {
  id: string;
  persona_id?: string;
  persona_name: string;
  created_at?: string;
  version?: number;
  mock_preview: boolean;
  active?: boolean;
  last_activity?: string | null;
  message_count?: number;
  preview?: string | null;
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
};

export type ChatEventEnvelope = {
  event_id: string;
  schema_version: 1;
  occurred_at: string;
  trace_id: string;
  stream_id: string;
  seq: number;
};

export type ChatEvent = ChatEventEnvelope &
  (
    | { type: "chat.delta"; payload: { text: string } }
    | { type: "chat.failed"; payload: { code: string } }
    | {
        type: "chat.queued" | "chat.started" | "chat.completed" | "chat.cancelled";
        payload: Record<string, never>;
      }
  );

export type OpsDiagnostics = {
  mode: "normal" | "degraded";
  database: "ok";
  redis_wakeup: "ok" | "unavailable" | "unconfigured";
  worker: {
    status: "ready" | "blocked" | null;
    ready: boolean;
    heartbeat_age_seconds: number | null;
  };
};

export class ChatRequestError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    public readonly mockLoginAvailable: boolean,
    public readonly code: string = "request_error",
  ) {
    super(message);
  }
}

export async function chatRequest<T>(path: string, options?: RequestInit): Promise<T> {
  const deadline = AbortSignal.timeout(7000);
  const signal = options?.signal ? AbortSignal.any([options.signal, deadline]) : deadline;
  const headers = new Headers(options?.headers);
  headers.set("X-CSRF-Token", csrfToken());
  const response = await fetch(`/api/v1${path}`, { cache: "no-store", ...options, headers, signal });
  if (!response.ok) {
    const error = (await response.json().catch(() => ({}))) as { code?: string; message?: string };
    throw new ChatRequestError(
      response.status,
      error.message ?? "대화 서비스에 연결할 수 없습니다.",
      response.headers.get("X-PDA-Mock-Login") === "1",
      error.code ?? "request_error",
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
  filters?: { q?: string; from?: string; to?: string },
): Promise<Message[]> {
  const messages: Message[] = [];
  let cursor: number | null = 0;
  while (cursor !== null) {
    const params = new URLSearchParams({ after: String(cursor), limit: "100" });
    if (filters?.q?.trim()) params.set("q", filters.q.trim());
    if (filters?.from) params.set("from", filters.from);
    if (filters?.to) params.set("to", filters.to);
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
  filters: { q?: string; from?: string; to?: string; conversationId?: string },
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
  const page = await chatRequest<{ items: Message[]; next_cursor: number | null }>(
    `/messages?${params.toString()}`,
    { signal },
  );
  return page.items;
}

export async function readEventsSince(after: number, signal: AbortSignal): Promise<ChatEvent[]> {
  const events: ChatEvent[] = [];
  let cursor: number | null = after;
  while (cursor !== null) {
    const page: { items: ChatEvent[]; next_cursor: number | null } = await chatRequest(
      `/events?after=${cursor}&limit=100`,
      { signal },
    );
    events.push(...page.items);
    cursor = page.next_cursor;
  }
  return events;
}

export async function readDiagnostics(signal: AbortSignal): Promise<OpsDiagnostics | null> {
  try {
    return await chatRequest<OpsDiagnostics>("/ops/diagnostics", { signal });
  } catch (error) {
    if (error instanceof ChatRequestError && (error.status === 404 || error.status === 503)) {
      return null;
    }
    throw error;
  }
}
