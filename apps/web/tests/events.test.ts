import assert from "node:assert/strict";
import test from "node:test";
import {
  isChatEvent,
  isEventEnvelope,
  isOwnerEvent,
  isSpeechEvent,
} from "../src/events.ts";
import type { ChatEvent, OwnerEvent } from "../src/events.ts";
import {
  RealtimeEventTracker,
  buildRealtimeUrl,
  connectRealtimeStream,
  parseRealtimeEvent,
} from "../src/realtime.ts";
import { readEventsPage, readEventsSince } from "../src/chat.ts";

function envelope(overrides: Record<string, unknown> = {}) {
  return {
    event_id: "11111111-1111-4111-8111-111111111111",
    schema_version: 1,
    occurred_at: "2026-12-26T00:00:00Z",
    trace_id: "22222222-2222-4222-8222-222222222222",
    stream_id: "33333333-3333-4333-8333-333333333333",
    seq: 1,
    ...overrides,
  };
}

function ownerEvent(
  overrides: Record<string, unknown> & { type: OwnerEvent["type"] },
): OwnerEvent {
  return envelope(overrides) as OwnerEvent;
}

test("event guards validate envelopes and classify chat, speech, and owner events", () => {
  const chat = envelope({ type: "chat.delta", payload: { text: "hi" } });
  const speech = envelope({ type: "speech.chunk", payload: { audio: "AAA=" } });
  const owner = envelope({ type: "emotion.updated", payload: { version: 2 } });
  const transientOwner = envelope({
    event_id: "44444444-4444-4444-8444-444444444444",
    type: "conversation.changed",
    seq: 0,
    payload: { conversation_id: "c1", active: true, ephemeral: true, event_seq: 12 },
  });

  assert.equal(isEventEnvelope(chat), true);
  assert.equal(isEventEnvelope(owner), true);
  assert.equal(isEventEnvelope(null), false);
  assert.equal(isEventEnvelope("event"), false);
  assert.equal(isEventEnvelope(envelope({ schema_version: 2 })), false);
  assert.equal(isEventEnvelope(envelope({ seq: -1 })), false);
  assert.equal(isEventEnvelope(envelope({ event_id: 1 })), false);
  assert.equal(isEventEnvelope(envelope({ occurred_at: undefined })), false);

  assert.equal(isChatEvent(chat), true);
  assert.equal(isChatEvent(speech), false);
  assert.equal(isChatEvent(owner), false);

  assert.equal(isSpeechEvent(speech), true);
  assert.equal(isSpeechEvent(envelope({ type: "speech.chunk" })), false);
  assert.equal(isSpeechEvent(chat), false);

  assert.equal(isOwnerEvent(owner), true);
  assert.equal(isOwnerEvent(transientOwner), true);
  assert.equal(isOwnerEvent(chat), false);
  assert.equal(
    isOwnerEvent(envelope({ type: "conversation.changed", seq: -1, payload: {} })),
    false,
  );
  assert.equal(isOwnerEvent(envelope({ type: "notification.created", payload: null })), false);
  assert.equal(isOwnerEvent(envelope({ type: "emotion.updated", payload: [] })), false);
  assert.equal(isOwnerEvent(envelope({ type: "unknown.type", payload: {} })), false);
});

test("parseRealtimeEvent routes owner events and rejects keepalive frames", () => {
  const owner = envelope({
    type: "notification.created",
    payload: { notification_id: "n1", severity: "HIGH" },
  });
  assert.deepEqual(parseRealtimeEvent(owner), { kind: "owner", event: owner });
  assert.equal(parseRealtimeEvent({ type: "keepalive" }), null);
  assert.equal(parseRealtimeEvent(null), null);
});

test("character.changed owner events are classified, routed, and deduplicated by the owner cursor", () => {
  const characterChanged = envelope({
    event_id: "55555555-5555-4555-8555-555555555555",
    seq: 4,
    type: "character.changed",
    payload: {
      character_id: "char-b",
      bundle_version: 2,
      persona_id: "persona-b",
      generation_id: "gen-2",
      epoch: 2,
      active_version: 3,
      conversation_id: "conv-b",
      event_seq: 7,
      previous: {
        character_id: "char-a",
        bundle_version: 1,
        generation_id: "gen-1",
        epoch: 1,
      },
    },
  });
  assert.equal(isOwnerEvent(characterChanged), true);
  assert.deepEqual(parseRealtimeEvent(characterChanged), {
    kind: "owner",
    event: characterChanged,
  });
  assert.equal(isChatEvent(characterChanged), false);
  assert.equal(isSpeechEvent(characterChanged), false);

  const tracker = new RealtimeEventTracker();
  assert.equal(tracker.applyOwner(characterChanged as OwnerEvent), true);
  assert.equal(tracker.lastOwnerSeq, 4);
  assert.equal(tracker.applyOwner(characterChanged as OwnerEvent), false);
});

test("RealtimeEventTracker tracks owner cursor independently and preserves owner state on conversation reset", () => {
  const tracker = new RealtimeEventTracker();
  const first = ownerEvent({
    event_id: "owner-1",
    seq: 1,
    type: "notification.created",
    payload: { notification_id: "n1" },
  });
  const lowerSeq = ownerEvent({
    event_id: "owner-2",
    seq: 1,
    type: "notification.read",
    payload: { notification_id: "n1" },
  });
  const second = ownerEvent({
    event_id: "owner-3",
    seq: 3,
    type: "emotion.updated",
    payload: { version: 2 },
  });

  assert.equal(tracker.applyOwner(first), true);
  assert.equal(tracker.applyOwner({ ...first }), false);
  assert.equal(tracker.applyOwner(lowerSeq), false);
  assert.equal(tracker.lastOwnerSeq, 1);
  assert.equal(tracker.applyOwner(second), true);
  assert.equal(tracker.lastOwnerSeq, 3);

  const transientA = ownerEvent({
    event_id: "transient-a",
    seq: 0,
    type: "conversation.changed",
    payload: { active: true },
  });
  const transientB = ownerEvent({
    event_id: "transient-b",
    seq: 0,
    type: "conversation.changed",
    payload: { active: false },
  });
  assert.equal(tracker.applyOwner(transientA), true);
  assert.equal(tracker.applyOwner({ ...transientA }), false);
  assert.equal(tracker.applyOwner(transientB), true);
  assert.equal(tracker.lastOwnerSeq, 3);

  const chat = envelope({
    event_id: "chat-1",
    seq: 5,
    stream_id: "stream-1",
    type: "chat.started",
    payload: {},
  }) as ChatEvent;
  assert.equal(tracker.apply(chat).applied, true);
  assert.equal(tracker.lastSeq, 5);

  tracker.resetConversation(7);
  assert.equal(tracker.lastSeq, 7);
  assert.deepEqual(tracker.states, {});
  assert.deepEqual(tracker.partials, {});
  assert.deepEqual(tracker.parts, {});
  // Owner state survives conversation reset.
  assert.equal(tracker.lastOwnerSeq, 3);
  assert.equal(tracker.applyOwner(second), false);
  assert.equal(
    tracker.applyOwner(
      ownerEvent({
        event_id: "owner-4",
        seq: 4,
        type: "emotion.updated",
        payload: { version: 3 },
      }),
    ),
    true,
  );
  assert.equal(tracker.lastOwnerSeq, 4);

  tracker.reset();
  assert.equal(tracker.lastSeq, 0);
  assert.equal(tracker.lastOwnerSeq, 0);
  assert.equal(tracker.applyOwner(second), true);
});

test("RealtimeEventTracker caps the owner event dedup window at 4000 ids", () => {
  const tracker = new RealtimeEventTracker();
  for (let index = 0; index < 4001; index += 1) {
    const applied = tracker.applyOwner(
      ownerEvent({
        event_id: `owner-${index}`,
        seq: 0,
        type: "conversation.changed",
        payload: {},
      }),
    );
    assert.equal(applied, true);
  }
  // The oldest id was evicted, so replaying it is accepted again.
  assert.equal(
    tracker.applyOwner(
      ownerEvent({
        event_id: "owner-0",
        seq: 0,
        type: "conversation.changed",
        payload: {},
      }),
    ),
    true,
  );
  // A recent id is still deduplicated.
  assert.equal(
    tracker.applyOwner(
      ownerEvent({
        event_id: "owner-4000",
        seq: 0,
        type: "conversation.changed",
        payload: {},
      }),
    ),
    false,
  );
});

test("buildRealtimeUrl appends owner_after only when the owner cursor is positive", () => {
  const location = { protocol: "https:", host: "companion.test" };
  assert.equal(
    buildRealtimeUrl("ws", 12, location),
    "wss://companion.test/api/v1/events/ws?after=12",
  );
  assert.equal(
    buildRealtimeUrl("ws", 12, location, 0),
    "wss://companion.test/api/v1/events/ws?after=12",
  );
  assert.equal(
    buildRealtimeUrl("ws", 12, location, 5),
    "wss://companion.test/api/v1/events/ws?after=12&owner_after=5",
  );
  assert.equal(
    buildRealtimeUrl("sse", 7, { protocol: "https:", host: "companion.test" }),
    "/api/v1/events/stream?after=7",
  );
  assert.equal(
    buildRealtimeUrl("sse", 7, { protocol: "https:", host: "companion.test" }, 9),
    "/api/v1/events/stream?after=7&owner_after=9",
  );
  assert.equal(
    buildRealtimeUrl("sse", 7, { protocol: "https:", host: "companion.test" }, -3),
    "/api/v1/events/stream?after=7",
  );
});

test("connectRealtimeStream passes owner cursor and routes owner events", () => {
  type Listener = ((event: { data: string }) => void) | null;
  const sources: FakeEventSource[] = [];
  class FakeEventSource {
    static readonly CLOSED = 2;
    onopen: (() => void) | null = null;
    onmessage: Listener = null;
    onerror: (() => void) | null = null;
    readyState = 0;
    closed = false;
    url: string;
    constructor(url: string) {
      this.url = url;
      sources.push(this);
    }
    close() {
      this.closed = true;
    }
  }
  const sockets: FakeWebSocket[] = [];
  class FakeWebSocket {
    onopen: (() => void) | null = null;
    onmessage: Listener = null;
    onerror: (() => void) | null = null;
    onclose: ((event: { code: number }) => void) | null = null;
    url: string;
    constructor(url: string) {
      this.url = url;
      sockets.push(this);
    }
    close() {}
  }
  const globals = globalThis as Record<string, unknown>;
  const previousEventSource = globals.EventSource;
  const previousWebSocket = globals.WebSocket;
  const previousWindow = globals.window;
  globals.EventSource = FakeEventSource;
  globals.WebSocket = FakeWebSocket;
  globals.window = { location: { protocol: "https:", host: "testserver" } };
  const ownerEvents: OwnerEvent[] = [];
  const chatEvents: string[] = [];
  try {
    const owner = ownerEvent({
      event_id: "owner-9",
      seq: 3,
      type: "emotion.updated",
      payload: { version: 4 },
    });
    const handle = connectRealtimeStream({
      preference: "sse",
      getAfterSeq: () => 2,
      getOwnerAfterSeq: () => 5,
      onOpen: () => {},
      onEvent: (event) => chatEvents.push(event.type),
      onOwnerEvent: (event) => ownerEvents.push(event),
      onError: () => {},
    });
    const source = sources[0];
    assert.ok(source);
    assert.equal(source.url, "/api/v1/events/stream?after=2&owner_after=5");
    source.onmessage?.({ data: JSON.stringify(owner) });
    assert.deepEqual(ownerEvents.map((event) => event.event_id), ["owner-9"]);
    assert.deepEqual(chatEvents, []);
    handle.close();

    ownerEvents.length = 0;
    const wsHandle = connectRealtimeStream({
      preference: "ws",
      getAfterSeq: () => 0,
      getOwnerAfterSeq: () => 4,
      onOpen: () => {},
      onEvent: (event) => chatEvents.push(event.type),
      onOwnerEvent: (event) => ownerEvents.push(event),
      onError: () => {},
    });
    const socket = sockets[0];
    assert.ok(socket);
    assert.equal(socket.url, "wss://testserver/api/v1/events/ws?after=0&owner_after=4");
    socket.onmessage?.({ data: JSON.stringify(owner) });
    assert.deepEqual(ownerEvents.map((event) => event.event_id), ["owner-9"]);
    wsHandle.close();
  } finally {
    if (previousEventSource === undefined) delete globals.EventSource;
    else globals.EventSource = previousEventSource;
    if (previousWebSocket === undefined) delete globals.WebSocket;
    else globals.WebSocket = previousWebSocket;
    if (previousWindow === undefined) delete globals.window;
    else globals.window = previousWindow;
  }
});

function withFetch(handler: (url: string) => unknown) {
  const calls: string[] = [];
  const globals = globalThis as Record<string, unknown>;
  const previousFetch = globals.fetch;
  const previousDocument = globals.document;
  globals.document = { cookie: "__Host-pda-csrf=csrf-token" };
  globals.fetch = async (input: unknown) => {
    const url = String(input);
    calls.push(url);
    return {
      ok: true,
      status: 200,
      json: async () => handler(url),
    };
  };
  return {
    calls,
    restore: () => {
      if (previousFetch === undefined) delete globals.fetch;
      else globals.fetch = previousFetch;
      if (previousDocument === undefined) delete globals.document;
      else globals.document = previousDocument;
    },
  };
}

test("readEventsPage merges mixed chat and owner items and paginates by both cursors", async () => {
  const chatA = envelope({ event_id: "chat-a", seq: 1, type: "chat.delta", payload: { text: "a" } });
  const ownerA = envelope({
    event_id: "owner-a",
    seq: 2,
    type: "notification.created",
    payload: { notification_id: "n1" },
  });
  const chatB = envelope({
    event_id: "chat-b",
    seq: 3,
    type: "chat.completed",
    payload: {},
  });
  const pages: Record<string, unknown> = {
    "/api/v1/events?after=0&limit=100": {
      items: [chatA, ownerA, { type: "unknown" }, null],
      next_cursor: 1,
      next_owner_cursor: 2,
    },
    "/api/v1/events?after=1&limit=100&owner_after=2": {
      items: [chatB],
      next_cursor: null,
      next_owner_cursor: null,
    },
  };
  const harness = withFetch((url) => pages[url] ?? { items: [] });
  try {
    const result = await readEventsPage(0, 0, new AbortController().signal);
    assert.deepEqual(result.chat.map((event) => event.event_id), ["chat-a", "chat-b"]);
    assert.deepEqual(result.owner.map((event) => event.event_id), ["owner-a"]);
    assert.deepEqual(harness.calls, [
      "/api/v1/events?after=0&limit=100",
      "/api/v1/events?after=1&limit=100&owner_after=2",
    ]);
  } finally {
    harness.restore();
  }
});

test("readEventsPage includes owner_after on the first request when ownerAfter is positive", async () => {
  const harness = withFetch(() => ({
    items: [],
    next_cursor: null,
    next_owner_cursor: null,
  }));
  try {
    const result = await readEventsPage(4, 6, new AbortController().signal);
    assert.deepEqual(result, { chat: [], owner: [] });
    assert.deepEqual(harness.calls, ["/api/v1/events?after=4&limit=100&owner_after=6"]);
  } finally {
    harness.restore();
  }
});

test("readEventsPage stops when cursors do not advance and caps pagination at 100 pages", async () => {
  const stalled = withFetch(() => ({
    items: [],
    next_cursor: 0,
    next_owner_cursor: 0,
  }));
  try {
    const result = await readEventsPage(0, 0, new AbortController().signal);
    assert.deepEqual(result, { chat: [], owner: [] });
    assert.equal(stalled.calls.length, 1);
  } finally {
    stalled.restore();
  }

  let page = 0;
  const runaway = withFetch(() => {
    page += 1;
    const chat = envelope({
      event_id: `chat-${page}`,
      seq: page,
      type: "chat.started",
      payload: {},
    });
    return {
      items: [chat],
      next_cursor: page,
      next_owner_cursor: null,
    };
  });
  try {
    const result = await readEventsPage(0, 0, new AbortController().signal);
    assert.equal(runaway.calls.length, 100);
    assert.equal(result.chat.length, 100);
    assert.equal(result.chat.at(-1)?.event_id, "chat-100");
  } finally {
    runaway.restore();
  }
});

test("readEventsSince keeps returning chat events from the unified stream", async () => {
  const chat = envelope({ event_id: "chat-1", seq: 1, type: "chat.delta", payload: { text: "hi" } });
  const owner = envelope({
    event_id: "owner-1",
    seq: 1,
    type: "emotion.updated",
    payload: { version: 2 },
  });
  const harness = withFetch(() => ({
    items: [owner, chat],
    next_cursor: null,
    next_owner_cursor: null,
  }));
  try {
    const events = await readEventsSince(0, new AbortController().signal);
    assert.deepEqual(events.map((event) => event.event_id), ["chat-1"]);
    assert.equal(isChatEvent(events[0]), true);
  } finally {
    harness.restore();
  }
});
