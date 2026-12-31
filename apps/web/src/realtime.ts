import { authenticatedFetch } from "./authApi.ts";
import type { Message, TurnState, WidgetPart } from "./chat";
import { isChatEvent, isOwnerEvent, isSpeechEvent } from "./events.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";
import type { ChatEvent, OwnerEvent, RealtimeEvent, SpeechEvent } from "./events.ts";

export {
  isChatEvent,
  isOwnerEvent,
  isSpeechEvent,
  type ChatEvent,
  type ChatEventEnvelope,
  type OwnerEvent,
  type OwnerEventType,
  type RealtimeEvent,
  type SpeechEvent,
  type SpeechEventType,
} from "./events.ts";

export type RealtimeTransport = "ws" | "sse";
export type TransportPreference = "auto" | RealtimeTransport;

export interface ApplyEventResult {
  readonly applied: boolean;
  readonly terminal: boolean;
  readonly streamId: string;
}

/**
 * Coalesces message catch-up requests while keeping the full-sync requirement
 * armed until a current request succeeds. Failures and superseded in-flight
 * requests can therefore never lose pruned-gap recovery.
 */
export class MessageCatchUpCoordinator {
  private pendingFullSync = false;
  private currentGeneration = 0;

  request(fullSync: boolean): number {
    this.pendingFullSync = this.pendingFullSync || fullSync;
    this.currentGeneration += 1;
    return this.currentGeneration;
  }

  begin(): { readonly generation: number; readonly fullSync: boolean } {
    return { generation: this.currentGeneration, fullSync: this.pendingFullSync };
  }

  succeed(generation: number): boolean {
    if (generation !== this.currentGeneration) return false;
    this.pendingFullSync = false;
    return true;
  }

  fail(generation: number, fullSync: boolean): boolean {
    if (fullSync) this.pendingFullSync = true;
    return generation === this.currentGeneration;
  }

  get fullSyncPending(): boolean {
    return this.pendingFullSync;
  }
}

/** Ignores empty completed-turn snapshots that would render an empty reply bubble. */
export function completedTurnSnapshot(
  turnId: string,
  text: string,
  widgetParts: readonly WidgetPart[],
): { readonly turnId: string; readonly text: string; readonly widgetParts: readonly WidgetPart[] } | null {
  if (text.trim().length === 0 && widgetParts.length === 0) return null;
  return { turnId, text, widgetParts };
}

const MAX_SEEN_IDS = 4000;

/**
 * Tracks monotonic event sequence and event IDs across WS, SSE, and REST catch-up
 * so reconnect replays never duplicate deltas or state transitions.
 */
export class RealtimeEventTracker {
  private _lastSeq = 0;
  private _lastOwnerSeq = 0;
  private readonly seenIds = new Set<string>();
  private readonly seenOwnerIds = new Set<string>();
  private readonly _partials: Record<string, string> = {};
  private readonly _parts: Record<string, WidgetPart[]> = {};
  private readonly _states: Record<string, TurnState> = {};

  get lastSeq(): number {
    return this._lastSeq;
  }

  get lastOwnerSeq(): number {
    return this._lastOwnerSeq;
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
    this.resetConversation();
    this._lastOwnerSeq = 0;
    this.seenOwnerIds.clear();
  }

  resetConversation(resumeSeq = 0): void {
    this._lastSeq = Number.isFinite(resumeSeq) ? Math.max(0, Math.floor(resumeSeq)) : 0;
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
    if (this.seenIds.size > MAX_SEEN_IDS) {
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

  applyOwner(event: OwnerEvent): boolean {
    if (event.schema_version !== 1 || typeof event.seq !== "number") return false;
    if (this.seenOwnerIds.has(event.event_id)) return false;
    // Transient owner events use seq === 0 and are deduplicated by event_id only.
    if (event.seq > 0 && event.seq <= this._lastOwnerSeq) return false;
    this.seenOwnerIds.add(event.event_id);
    if (this.seenOwnerIds.size > MAX_SEEN_IDS) {
      const oldest = this.seenOwnerIds.values().next().value;
      if (oldest !== undefined) this.seenOwnerIds.delete(oldest);
    }
    if (event.seq > 0) this._lastOwnerSeq = event.seq;
    return true;
  }
}

function isTerminalTurnState(state: TurnState): boolean {
  return state === "succeeded" || state === "cancelled" || state === "failed";
}

export function mergeMessages(existing: Message[], incoming: Message[]): Message[] {
  const byId = new Map<string, Message>();
  for (const message of existing) {
    byId.set(message.id, message);
  }
  for (const message of incoming) {
    const previous = byId.get(message.id);
    if (!previous) {
      byId.set(message.id, message);
      continue;
    }
    const incomingVersion = message.version ?? 0;
    const previousVersion = previous.version ?? 0;
    if (incomingVersion < previousVersion) continue;
    if (
      incomingVersion === previousVersion &&
      isTerminalTurnState(previous.state) &&
      !isTerminalTurnState(message.state)
    ) {
      // Same-version REST updates (expired, content, error_code) are accepted,
      // but a stale non-terminal snapshot must not regress terminal state.
      continue;
    }
    byId.set(message.id, message);
  }
  return Array.from(byId.values()).sort((a, b) => a.sequence - b.sequence);
}

/**
 * Tail cursor for REST message catch-up. Pending turn states are resolved from
 * lifecycle events locally, so they must not force a full history refetch.
 */
export function messageCatchUpCursor(
  messages: ReadonlyArray<{ readonly sequence: number }>,
  fullSync: boolean,
): number {
  if (fullSync || messages.length === 0) return 0;
  return messages[messages.length - 1]?.sequence ?? 0;
}

/** Initial conversation load failures schedule reconnect whenever online. */
export function shouldScheduleReconnectAfterLoadFailure(
  online: boolean,
  _attempt?: number,
): boolean {
  return online;
}

/**
 * Offline initial load failures skip the reconnect timer, so the browser
 * `online` event must retry the load and stream. Already-connected online
 * events are ignored so overlapping listeners cannot bump the attempt twice.
 */
export function shouldRetryAfterOnline(
  online: boolean,
  loadFailed: boolean,
  connected: boolean,
): boolean {
  return online && (loadFailed || !connected);
}

/**
 * Detects a pruned event gap: any sequence break in the catch-up batch
 * (including mid-batch) means terminal events may be missing and server
 * message history must be resynchronized.
 */
export function eventsCatchUpNeedsFullSync(
  lastSeq: number,
  events: ReadonlyArray<{ readonly seq: number }>,
): boolean {
  if (lastSeq <= 0 || events.length === 0) return false;
  let expected = lastSeq + 1;
  for (const event of events) {
    if (event.seq !== expected) return true;
    expected += 1;
  }
  return false;
}

/** Non-auth catch-up failures fall back to a full message synchronization. */
export function eventsCatchUpFailureNeedsFullSync(error: unknown): boolean {
  return !(
    typeof error === "object" &&
    error !== null &&
    "status" in error &&
    (error as { status?: unknown }).status === 401
  );
}

/** Maps turn lifecycle chat events to the local message state they imply. */
export function turnStateForLifecycleEvent(type: string): TurnState | null {
  switch (type) {
    case "chat.queued":
      return "queued";
    case "chat.started":
      return "running";
    case "chat.completed":
      return "succeeded";
    case "chat.cancelled":
      return "cancelled";
    case "chat.failed":
      return "failed";
    default:
      return null;
  }
}

/**
 * Applies a turn lifecycle transition to matching local messages without
 * changing their version, so later REST updates at the same version still
 * apply. mergeMessages rejects stale non-terminal payloads over terminal state.
 * Failed transitions also carry the failure error_code for both rows of the turn.
 */
export function applyTurnLifecycle(
  messages: Message[],
  streamId: string,
  state: TurnState,
  errorCode?: string | null,
): Message[] {
  let changed = false;
  const next = messages.map((message) => {
    if (message.turn_id !== streamId) return message;
    const matchesState = message.state === state;
    const currentErrorCode = message.error_code ?? null;
    const nextErrorCode =
      state === "failed"
        ? (errorCode ?? null)
        : matchesState
          ? currentErrorCode
          : null;
    if (matchesState && nextErrorCode === currentErrorCode) return message;
    changed = true;
    return { ...message, state, error_code: nextErrorCode };
  });
  return changed ? next : messages;
}

/**
 * Speech playback is finalized independently via speech.completed, which the
 * server emits after chat.completed. Only abnormal terminal chat events may
 * close the active speech generation early.
 */
export function chatEventFinalizesSpeech(type: string): boolean {
  return type === "chat.cancelled" || type === "chat.failed";
}

/**
 * Only permanent stream closure (policy closure) may end the active speech
 * generation. Transient drops (SSE reconnect, WS 1006) keep the generation
 * open so remaining or replayed speech chunks still play after reconnect.
 */
export function streamErrorFinalizesSpeech(policyClosed: boolean): boolean {
  return Boolean(policyClosed);
}

export function buildRealtimeUrl(
  transport: RealtimeTransport,
  afterSeq: number,
  locationLike: { protocol: string; host: string },
  ownerAfterSeq = 0,
): string {
  const cursor = Math.max(0, Math.floor(afterSeq));
  const ownerCursor = Math.max(0, Math.floor(ownerAfterSeq));
  const ownerQuery = ownerCursor > 0 ? `&owner_after=${ownerCursor}` : "";
  if (transport === "ws") {
    const scheme = locationLike.protocol === "https:" ? "wss:" : "ws:";
    return `${scheme}//${locationLike.host}/api/v1/events/ws?after=${cursor}${ownerQuery}`;
  }
  return `/api/v1/events/stream?after=${cursor}${ownerQuery}`;
}

export function parseRealtimeEvent(value: unknown): RealtimeEvent | null {
  if (isChatEvent(value)) return { kind: "chat", event: value };
  if (isSpeechEvent(value)) return { kind: "speech", event: value };
  if (isOwnerEvent(value)) return { kind: "owner", event: value };
  return null;
}

export interface RealtimeConnectionOptions {
  readonly preference: TransportPreference;
  readonly getAfterSeq: () => number;
  readonly getOwnerAfterSeq?: () => number;
  readonly onOpen: (transport: RealtimeTransport, fallbackFromWs: boolean) => void;
  readonly onEvent: (event: ChatEvent) => void;
  readonly onSpeech?: (event: SpeechEvent) => void;
  readonly onOwnerEvent?: (event: OwnerEvent) => void;
  readonly onError: (detail: {
    transport: RealtimeTransport;
    policyClosed: boolean;
    closed?: boolean;
  }) => void;
}

/** Only 401/403 SSE responses are permanent auth failures; 5xx/network are transient. */
export function isSseAuthFailureStatus(status: number | null | undefined): boolean {
  return status === 401 || status === 403;
}

/**
 * EventSource hides the HTTP status and closes on 5xx/502 as well as 401/403.
 * Probe response headers so transient server errors keep speech generation open.
 */
async function probeSseStatus(url: string): Promise<number | null> {
  if (typeof fetch !== "function") return null;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5000);
  try {
    const response = await authenticatedFetch(url, {
      headers: { Accept: "text/event-stream" },
      cache: "no-store",
      signal: controller.signal,
    });
    const status = response.status;
    void response.body?.cancel().catch(() => {});
    if (isSessionExpiredStatus(status)) expireSession();
    return status;
  } catch {
    return null;
  } finally {
    clearTimeout(timeout);
    controller.abort();
  }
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

  const ownerCursor = () => options.getOwnerAfterSeq?.() ?? 0;

  const openSse = (fallbackFromWs: boolean) => {
    if (closed) return;
    const url = buildRealtimeUrl(
      "sse",
      options.getAfterSeq(),
      window.location,
      ownerCursor(),
    );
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
        else if (parsed?.kind === "owner") options.onOwnerEvent?.(parsed.event);
      } catch {
        // Ignore malformed non-JSON comments/keepalives.
      }
    };
    source.onerror = () => {
      if (closed) return;
      if (source?.readyState !== EventSource.CLOSED) {
        // EventSource reconnects automatically while CONNECTING.
        options.onError({ transport: "sse", policyClosed: false, closed: false });
        return;
      }
      const erroredSource = source;
      void probeSseStatus(url).then((status) => {
        if (closed || source !== erroredSource) return;
        options.onError({
          transport: "sse",
          policyClosed: isSseAuthFailureStatus(status),
          closed: true,
        });
      });
    };
  };

  const openWs = () => {
    if (closed) return;
    if (typeof WebSocket === "undefined") {
      if (options.preference === "auto") openSse(true);
      else options.onError({ transport: "ws", policyClosed: true, closed: true });
      return;
    }
    let opened = false;
    const url = buildRealtimeUrl("ws", options.getAfterSeq(), window.location, ownerCursor());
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
        else if (parsed?.kind === "owner") options.onOwnerEvent?.(parsed.event);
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
      options.onError({ transport: "ws", policyClosed: event.code === 1008, closed: true });
    };
  };

  if (options.preference === "sse") openSse(false);
  else openWs();

  return { close: closeAll };
}
