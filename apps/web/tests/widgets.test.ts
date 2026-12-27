import assert from "node:assert/strict";
import test from "node:test";
import type { ChatEvent, Message, MessagePart, WidgetPart } from "../src/chat.ts";
import { RealtimeEventTracker, mergeMessages } from "../src/realtime.ts";
import { widgetParts, wrapWidgetDocument } from "../src/widgets.ts";

function widget(overrides: Partial<WidgetPart> = {}): WidgetPart {
  return {
    type: "widget",
    widget_id: "card",
    mode: "template",
    html: "<p>ok</p>",
    template_hash: "a".repeat(64),
    widget_version: 1,
    ...overrides,
  };
}

function makeEvent(overrides: Partial<ChatEvent> & { type: ChatEvent["type"] }): ChatEvent {
  const base = {
    event_id: crypto.randomUUID(),
    schema_version: 1 as const,
    occurred_at: "2026-12-24T12:00:00Z",
    trace_id: "11111111-1111-4111-8111-111111111111",
    stream_id: "22222222-2222-4222-8222-222222222222",
    seq: 1,
  };
  if (overrides.type === "chat.delta" || overrides.type === "chat.voice") {
    return { ...base, ...overrides, payload: overrides.payload ?? { text: "" } } as ChatEvent;
  }
  if (overrides.type === "chat.part") {
    return {
      ...base,
      ...overrides,
      payload: overrides.payload ?? { part: widget() },
    } as ChatEvent;
  }
  if (overrides.type === "chat.failed") {
    return { ...base, ...overrides, payload: overrides.payload ?? { code: "err" } } as ChatEvent;
  }
  return { ...base, ...overrides, payload: {} } as ChatEvent;
}

test("wrapWidgetDocument embeds sanitized html with a restrictive CSP and no scripts", () => {
  const doc = wrapWidgetDocument("<p>ok</p>");
  assert.match(doc, /^<!doctype html>/i);
  assert.match(doc, /Content-Security-Policy/);
  assert.match(doc, /default-src 'none'/);
  assert.match(doc, /<body><p>ok<\/p><\/body>/);
  assert.doesNotMatch(doc, /<script/i);
});

test("widgetParts returns every widget part in order and ignores legacy placement", () => {
  const legacy = {
    ...widget({ widget_id: "legacy-card", mode: "guideline" }),
    placement: "inline",
  } as WidgetPart;
  const parts: readonly MessagePart[] = [
    { type: "text", text: "본문" },
    widget({ widget_id: "template-card", mode: "template" }),
    legacy,
    widget({ widget_id: "generated-card", mode: "generated" }),
  ];
  const widgets = widgetParts(parts);
  assert.deepEqual(
    widgets.map((part) => part.widget_id),
    ["template-card", "legacy-card", "generated-card"],
  );
  assert.deepEqual(
    widgets.map((part) => part.mode),
    ["template", "guideline", "generated"],
  );
});

test("RealtimeEventTracker collects chat.part without placement and clears it on terminal", () => {
  const tracker = new RealtimeEventTracker();
  const streamId = "22222222-2222-4222-8222-222222222222";
  assert.equal(tracker.apply(makeEvent({ type: "chat.started", seq: 1 })).applied, true);
  const partEvent = makeEvent({
    type: "chat.part",
    seq: 2,
    payload: { part: widget({ mode: "generated" }) },
  });
  assert.equal(tracker.apply(partEvent).applied, true);
  assert.equal(tracker.apply(partEvent).applied, false);
  assert.equal(tracker.parts[streamId]?.length, 1);
  assert.equal(tracker.parts[streamId]?.[0].mode, "generated");
  assert.equal(
    Object.hasOwn(tracker.parts[streamId]?.[0] ?? {}, "placement"),
    false,
  );
  assert.equal(tracker.apply(makeEvent({ type: "chat.completed", seq: 3 })).applied, true);
  assert.equal(tracker.parts[streamId], undefined);
});

test("mergeMessages keeps parts on newer message versions", () => {
  const existing: Message[] = [
    {
      id: "m1",
      conversation_id: "c1",
      turn_id: "t1",
      sequence: 1,
      role: "assistant",
      text: "본문",
      state: "running",
      error_code: null,
      created_at: "2026-12-24T12:00:00Z",
      version: 1,
    },
  ];
  const incoming: Message[] = [
    {
      ...existing[0],
      state: "succeeded",
      version: 2,
      parts: [{ type: "text", text: "본문" }, widget({ mode: "generated" })],
    },
  ];
  const merged = mergeMessages(existing, incoming);
  assert.equal(merged[0].parts?.length, 2);
  assert.deepEqual(merged[0].parts, incoming[0].parts);
  assert.equal(
    merged[0].parts?.some((part) => Object.hasOwn(part, "placement")),
    false,
  );
});
