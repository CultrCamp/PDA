import type { ChatEvent, ChatEventEnvelope, Message, TurnState, WidgetPart } from "./chat";

export type RealtimeTransport = "ws" | "sse";
export type TransportPreference = "auto" | RealtimeTransport;

export interface ApplyEventResult {
  readonly applied: boolean;
  readonly terminal: boolean;
  readonly streamId: string;
}

/**
 * Tracks monotonic event sequence and event IDs across WS, SSE, and REST catch-up
 * so reconnect replays never duplicate deltas or state transitions.
 */
export class RealtimeEventTracker {
  private _lastSeq = 0;
  private readonly seenIds = new Set<string>();
  private readonly _partials: Record<string, string> = {};
  private readonly _parts: Record<string, WidgetPart[]> = {};
  private readonly _states: Record<string, TurnState> = {};

  get lastSeq(): number {
    return this._lastSeq;
  }

  get partials(): Record<string, string> {
    return { ...this._partials };
  }

  get parts(): Record<string, WidgetPart[]> {
    return Object.fromEntries(
      Object.entries(this._parts).map(([key, value]) => [key, [...value]]),
    );
  }

  get states(): Record<string, TurnState> {
    return { ...this._states };
  }

  reset(): void {
    this._lastSeq = 0;
    this.seenIds.clear();
    for (const key of Object.keys(this._partials)) delete this._partials[key];
    for (const key of Object.keys(this._parts)) delete this._parts[key];
    for (const key of Object.keys(this._states)) delete this._states[key];
  }

  apply(event: ChatEvent): ApplyEventResult {
    if (event.schema_version !== 1 || typeof event.seq !== "number") {
      return { applied: false, terminal: false, streamId: event.stream_id };
    }
    if (this.seenIds.has(event.event_id) || event.seq <= this._lastSeq) {
      return { applied: false, terminal: false, streamId: event.stream_id };
    }
    this.seenIds.add(event.event_id);
    if (this.seenIds.size > 4000) {
      const oldest = this.seenIds.values().next().value;
      if (oldest !== undefined) this.seenIds.delete(oldest);
    }
    this._lastSeq = event.seq;

    const id = event.stream_id;
    if (event.type === "chat.queued") {
      this._states[id] = "queued";
      return { applied: true, terminal: false, streamId: id };
    }
    if (event.type === "chat.started") {
      this._states[id] = "running";
      return { applied: true, terminal: false, streamId: id };
    }
    if (event.type === "chat.delta") {
      this._states[id] = "running";
      this._partials[id] = (this._partials[id] ?? "") + (event.payload.text ?? "");
      return { applied: true, terminal: false, streamId: id };
    }
    if (event.type === "chat.voice") {
      this._states[id] = "running";
      return { applied: true, terminal: false, streamId: id };
    }
    if (event.type === "chat.part") {
      this._states[id] = "running";
      const part = event.payload.part;
      if (part && part.type === "widget") {
        this._parts[id] = [...(this._parts[id] ?? []), part];
      }
      return { applied: true, terminal: false, streamId: id };
    }
    delete this._partials[id];
    delete this._parts[id];
    if (event.type === "chat.completed") this._states[id] = "succeeded";
    else if (event.type === "chat.cancelled") this._states[id] = "cancelled";
    else if (event.type === "chat.failed") this._states[id] = "failed";
    return { applied: true, terminal: true, streamId: id };
  }
}

export function mergeMessages(existing: Message[], incoming: Message[]): Message[] {
  const byId = new Map<string, Message>();
  for (const message of existing) {
    byId.set(message.id, message);
  }
  for (const message of incoming) {
    const previous = byId.get(message.id);
    if (!previous || (message.version ?? 0) >= (previous.version ?? 0)) {
      byId.set(message.id, message);
    }
  }
  return Array.from(byId.values()).sort((a, b) => a.sequence - b.sequence);
}

export function buildRealtimeUrl(
  transport: RealtimeTransport,
  afterSeq: number,
  locationLike: { protocol: string; host: string },
): string {
  const cursor = Math.max(0, Math.floor(afterSeq));
  if (transport === "ws") {
    const scheme = locationLike.protocol === "https:" ? "wss:" : "ws:";
    return `${scheme}//${locationLike.host}/api/v1/events/ws?after=${cursor}`;
  }
  return `/api/v1/events/stream?after=${cursor}`;
}

export function isChatEvent(value: unknown): value is ChatEvent {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Record<string, unknown>;
  return (
    candidate.schema_version === 1 &&
    typeof candidate.event_id === "string" &&
    typeof candidate.trace_id === "string" &&
    typeof candidate.stream_id === "string" &&
    typeof candidate.seq === "number" &&
    typeof candidate.type === "string" &&
    candidate.type.startsWith("chat.")
  );
}

export type SpeechEventType =
  | "voice.plan"
  | "speech.chunk"
  | "speech.completed"
  | "speech.stopped"
  | "voice.failed";

const SPEECH_EVENT_TYPES: ReadonlySet<string> = new Set([
  "voice.plan",
  "speech.chunk",
  "speech.completed",
  "speech.stopped",
  "voice.failed",
]);

export type SpeechEvent = ChatEventEnvelope & {
  type: SpeechEventType;
  payload: Record<string, unknown>;
};

export function isSpeechEvent(value: unknown): value is SpeechEvent {
  if (!value || typeof value !== "object") return false;
  const candidate = value as Record<string, unknown>;
  return (
    candidate.schema_version === 1 &&
    typeof candidate.event_id === "string" &&
    typeof candidate.trace_id === "string" &&
    typeof candidate.stream_id === "string" &&
    typeof candidate.seq === "number" &&
    typeof candidate.type === "string" &&
    SPEECH_EVENT_TYPES.has(candidate.type) &&
    typeof candidate.payload === "object" &&
    candidate.payload !== null
  );
}

export type RealtimeEvent =
  | { readonly kind: "chat"; readonly event: ChatEvent }
  | { readonly kind: "speech"; readonly event: SpeechEvent };

export function parseRealtimeEvent(value: unknown): RealtimeEvent | null {
  if (isChatEvent(value)) return { kind: "chat", event: value };
  if (isSpeechEvent(value)) return { kind: "speech", event: value };
  return null;
}

export interface RealtimeConnectionOptions {
  readonly preference: TransportPreference;
  readonly getAfterSeq: () => number;
  readonly onOpen: (transport: RealtimeTransport, fallbackFromWs: boolean) => void;
  readonly onEvent: (event: ChatEvent) => void;
  readonly onSpeech?: (event: SpeechEvent) => void;
  readonly onError: (detail: { transport: RealtimeTransport; policyClosed: boolean }) => void;
}

export interface RealtimeConnectionHandle {
  close: () => void;
}

export function connectRealtimeStream(
  options: RealtimeConnectionOptions,
): RealtimeConnectionHandle {
  let closed = false;
  let socket: WebSocket | undefined;
  let source: EventSource | undefined;

  const closeAll = () => {
    closed = true;
    if (socket) {
      socket.onopen = null;
      socket.onmessage = null;
      socket.onerror = null;
      socket.onclose = null;
      socket.close();
      socket = undefined;
    }
    if (source) {
      source.onopen = null;
      source.onmessage = null;
      source.onerror = null;
      source.close();
      source = undefined;
    }
  };

  const openSse = (fallbackFromWs: boolean) => {
    if (closed) return;
    const url = buildRealtimeUrl("sse", options.getAfterSeq(), window.location);
    source = new EventSource(url);
    source.onopen = () => {
      if (!closed) options.onOpen("sse", fallbackFromWs);
    };
    source.onmessage = ({ data }) => {
      if (closed) return;
      try {
        const parsed = parseRealtimeEvent(JSON.parse(data));
        if (parsed?.kind === "chat") options.onEvent(parsed.event);
        else if (parsed?.kind === "speech") options.onSpeech?.(parsed.event);
      } catch {
        // Ignore malformed non-JSON comments/keepalives.
      }
    };
    source.onerror = () => {
      if (closed) return;
      const terminal = source?.readyState === EventSource.CLOSED;
      options.onError({ transport: "sse", policyClosed: terminal });
    };
  };

  const openWs = () => {
    if (closed) return;
    if (typeof WebSocket === "undefined") {
      if (options.preference === "auto") openSse(true);
      else options.onError({ transport: "ws", policyClosed: true });
      return;
    }
    let opened = false;
    const url = buildRealtimeUrl("ws", options.getAfterSeq(), window.location);
    socket = new WebSocket(url);
    socket.onopen = () => {
      if (closed) return;
      opened = true;
      options.onOpen("ws", false);
    };
    socket.onmessage = ({ data }) => {
      if (closed || typeof data !== "string") return;
      try {
        const parsed = parseRealtimeEvent(JSON.parse(data));
        if (parsed?.kind === "chat") options.onEvent(parsed.event);
        else if (parsed?.kind === "speech") options.onSpeech?.(parsed.event);
      } catch {
        // Ignore keepalive or invalid frame.
      }
    };
    socket.onclose = (event) => {
      if (closed) return;
      socket = undefined;
      if (!opened && options.preference === "auto") {
        openSse(true);
        return;
      }
      options.onError({ transport: "ws", policyClosed: event.code === 1008 });
    };
  };

  if (options.preference === "sse") openSse(false);
  else openWs();

  return { close: closeAll };
}
