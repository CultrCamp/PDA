import { csrfToken } from "./AuthGate";

export type TurnState = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export type Conversation = {
  id: string;
  persona_name: string;
  mock_preview: boolean;
};

export type Message = {
  id: string;
  turn_id: string;
  role: "user" | "assistant";
  text: string;
  state: TurnState;
  error_code: string | null;
  created_at: string;
};

export type ChatEvent = {
  stream_id: string;
} & (
  | { type: "chat.delta"; payload: { text: string } }
  | { type: "chat.failed"; payload: { code: string } }
  | { type: "chat.queued" | "chat.started" | "chat.completed" | "chat.cancelled"; payload: Record<string, never> }
);

export class ChatRequestError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    public readonly mockLoginAvailable: boolean,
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
    const error = await response.json().catch(() => ({})) as { message?: string };
    throw new ChatRequestError(
      response.status,
      error.message ?? "대화 서비스에 연결할 수 없습니다.",
      response.headers.get("X-PDA-Mock-Login") === "1",
    );
  }
  return response.json() as Promise<T>;
}

export async function readMessages(signal: AbortSignal): Promise<Message[]> {
  const messages: Message[] = [];
  let cursor: number | null = 0;
  while (cursor !== null) {
    const page: { items: Message[]; next_cursor: number | null } = await chatRequest(
      `/messages?after=${cursor}`, { signal },
    );
    messages.push(...page.items);
    cursor = page.next_cursor;
  }
  return messages;
}
