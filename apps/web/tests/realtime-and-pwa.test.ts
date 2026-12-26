import assert from "node:assert/strict";
import test from "node:test";
import {
  RealtimeEventTracker,
  buildRealtimeUrl,
  mergeMessages,
} from "../src/realtime.ts";
import {
  detectInstallSupport,
  isCacheableShellPath,
  shouldCacheResponse,
} from "../src/pwa.ts";
import { localDateToUtcBoundary } from "../src/dateRange.ts";
import { renderServiceWorker } from "../sw-plugin.ts";
import { describeDegradedDiagnostics, detectBlockedSlot } from "../src/slotDiagnostics.ts";
import { isTurnFinished, turnOutcome } from "../src/chatTurn.ts";
import type { ChatEvent, Message } from "../src/chat.ts";
import type { OpsDiagnostics } from "../src/slotDiagnostics.ts";

function makeEvent(overrides: Partial<ChatEvent> & { type: ChatEvent["type"] }): ChatEvent {
  const base = {
    event_id: crypto.randomUUID(),
    schema_version: 1 as const,
    occurred_at: "2026-12-20T12:00:00Z",
    trace_id: "11111111-1111-4111-8111-111111111111",
    stream_id: "22222222-2222-4222-8222-222222222222",
    seq: 1,
  };
  if (overrides.type === "chat.delta" || overrides.type === "chat.voice") {
    return { ...base, ...overrides, payload: overrides.payload ?? { text: "" } } as ChatEvent;
  }
  if (overrides.type === "chat.failed") {
    return { ...base, ...overrides, type: "chat.failed", payload: overrides.payload ?? { code: "err" } } as ChatEvent;
  }
  return { ...base, ...overrides, payload: {} } as ChatEvent;
}

test("RealtimeEventTracker deduplicates replayed events by event_id and monotonic seq", () => {
  const tracker = new RealtimeEventTracker();
  const streamId = "22222222-2222-4222-8222-222222222222";
  const ev1 = makeEvent({ type: "chat.started", stream_id: streamId, seq: 1 });
  const ev2 = makeEvent({
    type: "chat.delta",
    stream_id: streamId,
    seq: 2,
    payload: { text: "안녕" },
  });
  const ev3 = makeEvent({
    type: "chat.delta",
    stream_id: streamId,
    seq: 3,
    payload: { text: "하세요" },
  });

  assert.equal(tracker.apply(ev1).applied, true);
  assert.equal(tracker.apply(ev2).applied, true);
  // Duplicate event_id replay must be ignored.
  assert.equal(tracker.apply(ev2).applied, false);
  // Lower or equal seq with different event_id must also be ignored.
  assert.equal(
    tracker.apply(
      makeEvent({ type: "chat.delta", stream_id: streamId, seq: 2, payload: { text: "중복" } }),
    ).applied,
    false,
  );
  assert.equal(tracker.apply(ev3).applied, true);

  assert.equal(tracker.lastSeq, 3);
  assert.equal(tracker.partials[streamId], "안녕하세요");

  const done = makeEvent({ type: "chat.completed", stream_id: streamId, seq: 4 });
  assert.equal(tracker.apply(done).applied, true);
  assert.equal(tracker.partials[streamId], undefined);
  assert.equal(tracker.lastSeq, 4);
});

test("RealtimeEventTracker ignores chat.voice for partial text but advances sequence", () => {
  const tracker = new RealtimeEventTracker();
  const streamId = "22222222-2222-4222-8222-222222222222";
  assert.equal(tracker.apply(makeEvent({ type: "chat.started", stream_id: streamId, seq: 1 })).applied, true);
  assert.equal(
    tracker.apply(makeEvent({ type: "chat.delta", stream_id: streamId, seq: 2, payload: { text: "안녕" } })).applied,
    true,
  );
  assert.equal(
    tracker.apply(makeEvent({ type: "chat.voice", stream_id: streamId, seq: 3, payload: { text: "안녕" } })).applied,
    true,
  );
  assert.equal(tracker.partials[streamId], "안녕");
  assert.equal(tracker.lastSeq, 3);
  assert.equal(tracker.states[streamId], "running");
  assert.equal(tracker.apply(makeEvent({ type: "chat.completed", stream_id: streamId, seq: 4 })).applied, true);
  assert.equal(tracker.partials[streamId], undefined);
});

test("mergeMessages prevents duplicate messages and updates state on REST catch-up", () => {
  const existing: Message[] = [
    {
      id: "m1",
      conversation_id: "c1",
      turn_id: "t1",
      sequence: 1,
      role: "user",
      text: "질문",
      state: "running",
      error_code: null,
      created_at: "2026-12-20T12:00:00Z",
      version: 1,
    },
  ];
  const catchUp: Message[] = [
    { ...existing[0], state: "succeeded", version: 2 },
    {
      id: "m2",
      conversation_id: "c1",
      turn_id: "t1",
      sequence: 2,
      role: "assistant",
      text: "최종 답변",
      state: "succeeded",
      error_code: null,
      created_at: "2026-12-20T12:00:02Z",
      version: 1,
    },
  ];

  const merged = mergeMessages(existing, catchUp);
  assert.equal(merged.length, 2);
  assert.equal(merged[0].state, "succeeded");
  assert.equal(merged[1].text, "최종 답변");
});

test("buildRealtimeUrl constructs WS and SSE URLs with cursor parameter", () => {
  assert.equal(
    buildRealtimeUrl("ws", 12, { protocol: "https:", host: "companion.test" }),
    "wss://companion.test/api/v1/events/ws?after=12",
  );
  assert.equal(
    buildRealtimeUrl("ws", 0, { protocol: "http:", host: "localhost:5173" }),
    "ws://localhost:5173/api/v1/events/ws?after=0",
  );
  assert.equal(
    buildRealtimeUrl("sse", 7, { protocol: "https:", host: "companion.test" }),
    "/api/v1/events/stream?after=7",
  );
});

test("PWA cache policy caches static shell only and blocks API and no-store responses", () => {
  assert.equal(isCacheableShellPath("/"), true);
  assert.equal(isCacheableShellPath("/index.html"), true);
  assert.equal(isCacheableShellPath("/manifest.webmanifest"), true);
  assert.equal(isCacheableShellPath("/assets/index-abc123.js"), true);
  assert.equal(isCacheableShellPath("/icons/icon-192.png"), true);

  assert.equal(isCacheableShellPath("/api/v1/messages"), false);
  assert.equal(isCacheableShellPath("/api/v1/events/stream"), false);
  assert.equal(isCacheableShellPath("/health/ready"), false);
  assert.equal(isCacheableShellPath("/sw.js"), false);
  assert.equal(isCacheableShellPath("/api/v1/diagnostics/context/streams"), false);
  assert.equal(
    isCacheableShellPath(
      "/api/v1/diagnostics/context/streams/conversation/00000000-0000-4000-8000-000000000001/steps",
    ),
    false,
  );
  assert.equal(
    isCacheableShellPath(
      "/api/v1/diagnostics/context/streams/conversation/00000000-0000-4000-8000-000000000001/steps/00000000-0000-4000-8000-000000000002",
    ),
    false,
  );
  assert.equal(
    isCacheableShellPath(
      "/api/v1/diagnostics/context/streams/conversation/00000000-0000-4000-8000-000000000001/export",
    ),
    false,
  );

  const okHeaders = new Headers({ "Cache-Control": "public, max-age=31536000, immutable" });
  const noStoreHeaders = new Headers({ "Cache-Control": "no-store" });
  assert.equal(
    shouldCacheResponse(
      { method: "GET", url: "https://companion.test/assets/app.js" },
      { ok: true, status: 200, type: "basic", headers: okHeaders },
      "https://companion.test",
    ),
    true,
  );
  assert.equal(
    shouldCacheResponse(
      { method: "GET", url: "https://companion.test/api/v1/messages" },
      { ok: true, status: 200, type: "basic", headers: noStoreHeaders },
      "https://companion.test",
    ),
    false,
  );
  assert.equal(
    shouldCacheResponse(
      { method: "GET", url: "https://companion.test/assets/app.js" },
      { ok: true, status: 200, type: "basic", headers: noStoreHeaders },
      "https://companion.test",
    ),
    false,
  );
  assert.equal(
    shouldCacheResponse(
      { method: "POST", url: "https://companion.test/assets/app.js" },
      { ok: true, status: 200, type: "basic", headers: okHeaders },
      "https://companion.test",
    ),
    false,
  );
  assert.equal(
    shouldCacheResponse(
      {
        method: "GET",
        url: "https://companion.test/api/v1/diagnostics/context/streams/conversation/00000000-0000-4000-8000-000000000001/export",
      },
      { ok: true, status: 200, type: "basic", headers: noStoreHeaders },
      "https://companion.test",
    ),
    false,
  );
  assert.equal(
    shouldCacheResponse(
      {
        method: "GET",
        url: "https://companion.test/api/v1/diagnostics/context/streams/conversation/00000000-0000-4000-8000-000000000001/steps",
      },
      { ok: true, status: 200, type: "basic", headers: okHeaders },
      "https://companion.test",
    ),
    false,
  );
});

test("detectInstallSupport classifies installed, prompt-ready, iOS manual, and unsupported environments", () => {
  assert.equal(
    detectInstallSupport({
      standalone: true,
      hasPromptEvent: false,
      userAgent: "Mozilla/5.0",
      isSecureContext: true,
      serviceWorkerSupported: true,
    }).status,
    "installed",
  );
  assert.equal(
    detectInstallSupport({
      standalone: false,
      hasPromptEvent: true,
      userAgent: "Mozilla/5.0 Chrome/130.0",
      isSecureContext: true,
      serviceWorkerSupported: true,
    }).status,
    "prompt-ready",
  );
  const ios = detectInstallSupport({
    standalone: false,
    hasPromptEvent: false,
    userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1",
    isSecureContext: true,
    serviceWorkerSupported: true,
  });
  assert.equal(ios.status, "ios-manual");
  assert.match(ios.guidance, /홈 화면에 추가/);

  const unsupported = detectInstallSupport({
    standalone: false,
    hasPromptEvent: false,
    userAgent: "Mozilla/5.0 Firefox/132.0",
    isSecureContext: false,
    serviceWorkerSupported: false,
  });
  assert.equal(unsupported.status, "unsupported");
  assert.match(unsupported.guidance, /지원되지 않/);
});

test("localDateToUtcBoundary converts local calendar day bounds to UTC ISO strings", () => {
  const start = localDateToUtcBoundary("2026-12-18", "start");
  const end = localDateToUtcBoundary("2026-12-18", "end");
  assert.ok(start && end);
  const expectedStart = new Date(2026, 11, 18, 0, 0, 0, 0).toISOString();
  const expectedEnd = new Date(2026, 11, 18, 23, 59, 59, 999).toISOString();
  assert.equal(start, expectedStart);
  assert.equal(end, expectedEnd);
  assert.equal(localDateToUtcBoundary("invalid", "start"), undefined);
});

test("rendered Service Worker enforces versioned cache eviction and bypasses API/no-store responses", () => {
  const sw = renderServiceWorker("abc123", ["/", "/index.html", "/assets/app.js"]);
  assert.match(sw, /const CACHE_VERSION = "abc123"/);
  assert.match(sw, /url\.pathname\.startsWith\("\/api\/"\)/);
  assert.match(sw, /cacheControl\.includes\("no-store"\)/);
  assert.match(sw, /key !== SHELL_CACHE/);
  assert.match(sw, /caches\.delete\(staleKey\)/);
});

test("describeDegradedDiagnostics reports concrete degraded causes with stable keys", () => {
  const ready: OpsDiagnostics = {
    mode: "normal",
    database: "ok",
    redis_wakeup: "ok",
    worker: {
      status: "ready",
      ready: true,
      readiness_state: "ready",
      heartbeat_age_seconds: 1,
    },
  };
  assert.equal(describeDegradedDiagnostics(ready), null);

  const stale = describeDegradedDiagnostics({
    ...ready,
    mode: "degraded",
    worker: {
      status: "ready",
      ready: false,
      readiness_state: "stale",
      heartbeat_age_seconds: 16.4,
    },
  });
  assert.ok(stale);
  assert.equal(stale.key, "worker:stale");
  assert.match(stale.message, /worker heartbeat stale \(16\.4s\)/);

  const missing = describeDegradedDiagnostics({
    ...ready,
    mode: "degraded",
    worker: {
      status: null,
      ready: false,
      readiness_state: "missing",
      heartbeat_age_seconds: null,
    },
  });
  assert.equal(missing?.key, "worker:missing");

  const blocked = describeDegradedDiagnostics({
    ...ready,
    mode: "degraded",
    redis_wakeup: "unavailable",
    worker: {
      status: "blocked",
      ready: false,
      readiness_state: "blocked",
      heartbeat_age_seconds: 1,
    },
    slots: [
      {
        provider_id: "p1",
        lifecycle_state: "unknown",
        request_id: "r1",
        owner_epoch: 3,
        unknown_reason: "timeout",
      },
    ],
  });
  assert.ok(blocked);
  assert.equal(blocked.key, "worker:blocked|slot:p1:timeout|redis:unavailable");
  assert.match(blocked.message, /worker blocked/);
  assert.match(blocked.message, /LLM slot p1 unknown \(timeout\)/);
  assert.match(blocked.message, /redis wakeup unavailable/);
});

test("isTurnFinished waits for the reply or a terminal turn state", () => {
  const userMessage = (state: Message["state"]): Message => ({
    id: "m1",
    turn_id: "t1",
    sequence: 1,
    role: "user",
    text: "hello",
    state,
    error_code: null,
    created_at: "2026-12-20T12:00:00Z",
  });
  assert.equal(isTurnFinished([userMessage("queued")], "t1"), false);
  assert.equal(isTurnFinished([userMessage("running")], "t1"), false);
  assert.equal(isTurnFinished([userMessage("succeeded")], "t1"), true);
  assert.equal(isTurnFinished([userMessage("failed")], "t1"), true);
  assert.equal(isTurnFinished([userMessage("cancelled")], "t1"), true);
  assert.equal(isTurnFinished([userMessage("running")], "other"), false);
  assert.equal(
    isTurnFinished(
      [userMessage("running"), { ...userMessage("succeeded"), id: "m2", sequence: 2, role: "assistant" }],
      "t1",
    ),
    true,
  );
  assert.equal(turnOutcome([userMessage("queued")], "t1"), "pending");
  assert.equal(turnOutcome([userMessage("succeeded")], "t1"), "succeeded");
  assert.equal(turnOutcome([userMessage("failed")], "t1"), "failed");
  assert.equal(turnOutcome([userMessage("cancelled")], "t1"), "cancelled");
});

test("diagnostics detection surfaces unknown LLM slots and blocked workers without requiring slots", () => {
  const base: OpsDiagnostics = {
    mode: "normal",
    database: "ok",
    redis_wakeup: "ok",
    worker: {
      status: "ready",
      ready: true,
      readiness_state: "ready",
      heartbeat_age_seconds: 1,
    },
  };
  assert.equal(detectBlockedSlot(base), null);
  assert.deepEqual(
    detectBlockedSlot({
      ...base,
      worker: {
        status: "blocked",
        ready: false,
        readiness_state: "blocked",
        heartbeat_age_seconds: 1,
      },
    }),
    { providerId: null, unknownReason: null },
  );
  assert.deepEqual(
    detectBlockedSlot({
      ...base,
      mode: "degraded",
      slots: [
        {
          provider_id: "p1",
          lifecycle_state: "unknown",
          request_id: "r1",
          owner_epoch: 3,
          unknown_reason: "timeout",
        },
      ],
    }),
    { providerId: "p1", unknownReason: "timeout" },
  );
});
