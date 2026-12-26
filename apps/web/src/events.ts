import type { WidgetPart } from "./chat.ts";
import type { EmotionSnapshot } from "./emotion.ts";

export type EventEnvelope = {
  event_id: string;
  schema_version: 1;
  occurred_at: string;
  trace_id: string;
  stream_id: string;
  seq: number;
};

export type ChatEventEnvelope = EventEnvelope;

export type ChatEvent = ChatEventEnvelope &
  (
    | { type: "chat.delta" | "chat.voice"; payload: { text: string } }
    | { type: "chat.part"; payload: { part: WidgetPart } }
    | { type: "chat.failed"; payload: { code: string } }
    | {
        type: "chat.queued" | "chat.started" | "chat.completed" | "chat.cancelled";
        payload: Record<string, never>;
      }
  );

export type SpeechEventType =
  | "voice.plan"
  | "speech.chunk"
  | "speech.completed"
  | "speech.stopped"
  | "voice.failed";

export type SpeechEvent = ChatEventEnvelope & {
  type: SpeechEventType;
  payload: Record<string, unknown>;
};

export type OwnerEventType =
  | "emotion.updated"
  | "notification.created"
  | "notification.read"
  | "notification.ack"
  | "conversation.changed"
  | "character.changed";

export type EmotionUpdatedPayload = Partial<EmotionSnapshot> & {
  snapshot?: Partial<EmotionSnapshot>;
};

export type NotificationHintPayload = {
  notification_id?: string;
  severity?: string;
  status?: string;
  deep_link?: string | null;
};

export type ConversationChangedPayload = {
  conversation_id?: string | null;
  active?: boolean;
  ephemeral?: boolean;
  event_seq?: number;
};

export type CharacterChangedPrevious = {
  character_id: string;
  bundle_version: number;
  generation_id: string;
  epoch: number;
};

export type CharacterChangedPayload = {
  character_id: string;
  bundle_version: number;
  persona_id: string;
  generation_id: string;
  epoch: number;
  active_version: number;
  conversation_id: string;
  event_seq: number;
  previous: CharacterChangedPrevious | null;
};

export type OwnerEvent = EventEnvelope &
  (
    | { type: "emotion.updated"; payload: EmotionUpdatedPayload }
    | {
        type: "notification.created" | "notification.read" | "notification.ack";
        payload: NotificationHintPayload;
      }
    | { type: "conversation.changed"; payload: ConversationChangedPayload }
    | { type: "character.changed"; payload: CharacterChangedPayload }
  );

export type RealtimeEvent =
  | { readonly kind: "chat"; readonly event: ChatEvent }
  | { readonly kind: "speech"; readonly event: SpeechEvent }
  | { readonly kind: "owner"; readonly event: OwnerEvent };

const SPEECH_EVENT_TYPES: ReadonlySet<string> = new Set([
  "voice.plan",
  "speech.chunk",
  "speech.completed",
  "speech.stopped",
  "voice.failed",
]);

const OWNER_EVENT_TYPES: ReadonlySet<string> = new Set([
  "emotion.updated",
  "notification.created",
  "notification.read",
  "notification.ack",
  "conversation.changed",
  "character.changed",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isEventEnvelope(value: unknown): value is EventEnvelope {
  if (!isRecord(value)) return false;
  return (
    value.schema_version === 1 &&
    typeof value.event_id === "string" &&
    typeof value.occurred_at === "string" &&
    typeof value.trace_id === "string" &&
    typeof value.stream_id === "string" &&
    typeof value.seq === "number" &&
    Number.isFinite(value.seq) &&
    value.seq >= 0
  );
}

export function isChatEvent(value: unknown): value is ChatEvent {
  if (!isEventEnvelope(value)) return false;
  const candidate = value as unknown as Record<string, unknown>;
  return typeof candidate.type === "string" && candidate.type.startsWith("chat.");
}

export function isSpeechEvent(value: unknown): value is SpeechEvent {
  if (!isEventEnvelope(value)) return false;
  const candidate = value as unknown as Record<string, unknown>;
  return (
    typeof candidate.type === "string" &&
    SPEECH_EVENT_TYPES.has(candidate.type) &&
    isRecord(candidate.payload)
  );
}

export function isOwnerEvent(value: unknown): value is OwnerEvent {
  if (!isEventEnvelope(value)) return false;
  const candidate = value as unknown as Record<string, unknown>;
  return (
    typeof candidate.type === "string" &&
    OWNER_EVENT_TYPES.has(candidate.type) &&
    isRecord(candidate.payload)
  );
}
