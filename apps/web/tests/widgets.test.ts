import assert from "node:assert/strict";
import test from "node:test";
import { TOKEN_CSS_VAR_NAMES } from "../src/appearance.ts";
import type { ChatEvent, Message, MessagePart, WidgetPart } from "../src/chat.ts";
import { RealtimeEventTracker, mergeMessages } from "../src/realtime.ts";
import {
  WIDGET_TOKEN_CSS_VAR_NAMES,
  activeCompletedTurnSnapshot,
  resolveWidgetRail,
  resolveWidgetRailParts,
  widgetParts,
  widgetSetSignature,
  wrapWidgetDocument,
} from "../src/widgets.ts";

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

test("WIDGET_TOKEN_CSS_VAR_NAMES mirrors all 41 semantic token CSS variables", () => {
  assert.equal(WIDGET_TOKEN_CSS_VAR_NAMES.length, 41);
  assert.deepEqual([...WIDGET_TOKEN_CSS_VAR_NAMES], Object.values(TOKEN_CSS_VAR_NAMES));
  assert.equal(new Set(WIDGET_TOKEN_CSS_VAR_NAMES).size, 41);
});

test("wrapWidgetDocument stylesheet references the new semantic tokens", () => {
  const doc = wrapWidgetDocument("<p>x</p>");
  assert.ok(doc.includes("var(--color-success-border"));
  assert.ok(doc.includes("var(--color-text-subtle"));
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

function railMessage(
  overrides: Partial<Pick<Message, "role" | "state" | "parts">> = {},
): Pick<Message, "role" | "state" | "parts"> {
  return { role: "assistant", state: "succeeded", parts: [], ...overrides };
}

test("resolveWidgetRailParts shows streaming partial widgets while in progress", () => {
  const previous = widget({ widget_id: "previous" });
  const streaming = widget({ widget_id: "streaming" });
  const messages = [
    railMessage({ parts: [previous] }),
    railMessage({ state: "running" }),
  ];
  assert.deepEqual(
    resolveWidgetRailParts(messages, [streaming]).map((part) => part.widget_id),
    ["streaming"],
  );
});

test("resolveWidgetRailParts shows widgets from the latest succeeded assistant reply", () => {
  const messages = [
    railMessage({ parts: [widget({ widget_id: "first" })] }),
    railMessage({ role: "user" }),
    railMessage({ parts: [widget({ widget_id: "second" })] }),
  ];
  assert.deepEqual(
    resolveWidgetRailParts(messages).map((part) => part.widget_id),
    ["second"],
  );
});

test("resolveWidgetRailParts keeps previous succeeded widgets across a text-only follow-up", () => {
  const previous = [widget({ widget_id: "sticky" })];
  const messages = [
    railMessage({ parts: previous }),
    railMessage({ role: "user" }),
    railMessage({ parts: [{ type: "text", text: "후속 답변" }] }),
  ];
  assert.deepEqual(resolveWidgetRailParts(messages), previous);
});

test("resolveWidgetRailParts replaces widgets when a newer succeeded reply has widgets", () => {
  const first = widget({ widget_id: "first" });
  const second = widget({ widget_id: "second" });
  const messages = [
    railMessage({ parts: [first] }),
    railMessage({ role: "user" }),
    railMessage({ parts: [{ type: "text", text: "중간 답변" }] }),
    railMessage({ role: "user" }),
    railMessage({ parts: [second] }),
  ];
  const resolved = resolveWidgetRailParts(messages);
  assert.equal(resolved.length, 1);
  assert.equal(resolved[0], second);
});

test("resolveWidgetRailParts drops cancelled turn partial widgets when the stream clears", () => {
  const previous = [widget({ widget_id: "previous" })];
  const cancelledPartial = [widget({ widget_id: "cancelled-partial" })];
  const withPrevious = [
    railMessage({ parts: previous }),
    railMessage({ role: "user", state: "cancelled" }),
    railMessage({ state: "cancelled" }),
  ];
  assert.deepEqual(resolveWidgetRailParts(withPrevious, cancelledPartial), cancelledPartial);
  assert.deepEqual(resolveWidgetRailParts(withPrevious, undefined), previous);
  const withoutPrevious = [
    railMessage({ role: "user", state: "failed" }),
    railMessage({ state: "failed" }),
  ];
  assert.deepEqual(resolveWidgetRailParts(withoutPrevious, undefined), []);
});

test("resolveWidgetRailParts ignores cancelled/failed widgets and returns [] for empty history", () => {
  const messages = [
    railMessage({ role: "user" }),
    railMessage({ state: "cancelled", parts: [widget({ widget_id: "cancelled" })] }),
    railMessage({ state: "failed", parts: [widget({ widget_id: "failed" })] }),
  ];
  assert.deepEqual(resolveWidgetRailParts(messages), []);
  assert.deepEqual(resolveWidgetRailParts([]), []);
});

test("resolveWidgetRailParts keeps a completed turn snapshot until its REST assistant row merges", () => {
  const previous = widget({ widget_id: "previous" });
  const current = widget({ widget_id: "current" });
  const merged = widget({ widget_id: "merged" });
  const snapshot = { turnId: "t2", text: "새 답변", widgetParts: [current] };
  const beforeMerge = [
    { role: "assistant" as const, state: "succeeded" as const, turn_id: "t1", parts: [previous] },
    { role: "user" as const, state: "succeeded" as const, turn_id: "t2", parts: [] },
    { role: "assistant" as const, state: "running" as const, turn_id: "t2", parts: [] },
  ];
  const afterMerge = [
    ...beforeMerge.slice(0, 2),
    { role: "assistant" as const, state: "succeeded" as const, turn_id: "t2", parts: [merged] },
  ];

  assert.deepEqual(
    resolveWidgetRailParts(beforeMerge, undefined, snapshot).map((part) => part.widget_id),
    ["current"],
  );
  assert.deepEqual(
    resolveWidgetRailParts(beforeMerge, [widget({ widget_id: "streaming" })], snapshot).map(
      (part) => part.widget_id,
    ),
    ["streaming"],
  );
  // Once the REST assistant row for that turn_id succeeds, its merged parts win.
  assert.deepEqual(
    resolveWidgetRailParts(afterMerge, undefined, snapshot).map((part) => part.widget_id),
    ["merged"],
  );
  // Clearing the snapshot on switch/reset falls back to the previous succeeded widgets.
  assert.deepEqual(
    resolveWidgetRailParts(beforeMerge, undefined, null).map((part) => part.widget_id),
    ["previous"],
  );
  // A text-only completed turn keeps the sticky previous widget without a flash.
  assert.deepEqual(
    resolveWidgetRailParts(beforeMerge, undefined, {
      turnId: "t2",
      text: "텍스트만",
      widgetParts: [],
    }).map((part) => part.widget_id),
    ["previous"],
  );

  assert.equal(activeCompletedTurnSnapshot(snapshot, beforeMerge), snapshot);
  assert.equal(activeCompletedTurnSnapshot(snapshot, afterMerge), null);
  assert.equal(activeCompletedTurnSnapshot(null, beforeMerge), null);
});

test("widgetSetSignature distinguishes widget sets for fallback dismissal keys", () => {
  const first = widget({ widget_id: "first", html: "<p>1</p>" });
  const second = widget({ widget_id: "second", html: "<p>2</p>" });
  assert.equal(
    widgetSetSignature([first, second]),
    widgetSetSignature([{ ...first }, { ...second }]),
  );
  assert.notEqual(widgetSetSignature([first, second]), widgetSetSignature([first]));
  assert.notEqual(
    widgetSetSignature([first]),
    widgetSetSignature([{ ...first, html: "<p>changed</p>" }]),
  );
  assert.notEqual(widgetSetSignature([first, second]), widgetSetSignature([second, first]));
});

test("resolveWidgetRail keys the set by turn so a new turn resets manual dismissal", () => {
  const first = widget({ widget_id: "first" });
  const second = widget({ widget_id: "second" });
  const messages = [
    {
      role: "assistant" as const,
      state: "succeeded" as const,
      turn_id: "t1",
      parts: [first],
    },
  ];
  const fromMessage = resolveWidgetRail(messages);
  assert.equal(fromMessage.setKey, "turn:t1");
  assert.deepEqual(fromMessage.parts, [first]);

  const fromPartial = resolveWidgetRail(messages, [second], null, "t2");
  assert.equal(fromPartial.setKey, "turn:t2");
  assert.deepEqual(fromPartial.parts, [second]);

  const snapshot = { turnId: "t3", text: "새 답변", widgetParts: [second] };
  const fromSnapshot = resolveWidgetRail(messages, undefined, snapshot);
  assert.equal(fromSnapshot.setKey, "turn:t3");
  assert.deepEqual(fromSnapshot.parts, [second]);

  const followUp = [
    ...messages,
    { role: "user" as const, state: "succeeded" as const, turn_id: "t4", parts: [] },
    {
      role: "assistant" as const,
      state: "succeeded" as const,
      turn_id: "t4",
      parts: [{ type: "text" as const, text: "후속 답변" }],
    },
  ];
  const sticky = resolveWidgetRail(followUp);
  assert.equal(sticky.setKey, "turn:t1");
  assert.deepEqual(sticky.parts, [first]);

  const withoutTurnId = resolveWidgetRail([
    { role: "assistant", state: "succeeded", parts: [first] },
  ]);
  assert.equal(withoutTurnId.setKey, widgetSetSignature([first]));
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
