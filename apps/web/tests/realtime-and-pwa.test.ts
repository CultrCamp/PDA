import assert from "node:assert/strict";
import test from "node:test";
import {
  MessageCatchUpCoordinator,
  RealtimeEventTracker,
  applyTurnLifecycle,
  buildRealtimeUrl,
  completedTurnSnapshot,
  connectRealtimeStream,
  eventsCatchUpFailureNeedsFullSync,
  eventsCatchUpNeedsFullSync,
  mergeMessages,
  messageCatchUpCursor,
  shouldRetryAfterOnline,
  shouldScheduleReconnectAfterLoadFailure,
  streamErrorFinalizesSpeech,
  turnStateForLifecycleEvent,
} from "../src/realtime.ts";
import {
  detectInstallSupport,
  isCacheableShellPath,
  shouldCacheResponse,
  syncStatusLabel,
} from "../src/pwa.ts";
import { renderServiceWorker } from "../sw-plugin.ts";
import { describeDegradedDiagnostics, detectBlockedSlot } from "../src/slotDiagnostics.ts";
import { isTurnFinished, replyFailureMessage, turnOutcome } from "../src/chatTurn.ts";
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

test("message catch-up uses the tail cursor for pending states instead of full history refetch", () => {
  const pending: Message[] = [
    {
      id: "m1",
      conversation_id: "c1",
      turn_id: "t1",
      sequence: 4,
      role: "user",
      text: "질문",
      state: "queued",
      error_code: null,
      created_at: "2026-12-20T12:00:00Z",
      version: 1,
    },
    {
      id: "m2",
      conversation_id: "c1",
      turn_id: "t1",
      sequence: 5,
      role: "assistant",
      text: "",
      state: "running",
      error_code: null,
      created_at: "2026-12-20T12:00:01Z",
      version: 1,
    },
  ];
  assert.equal(messageCatchUpCursor(pending, false), 5);
  assert.equal(messageCatchUpCursor(pending, true), 0);
  assert.equal(messageCatchUpCursor([], false), 0);
});

test("message catch-up keeps full sync armed across failures and superseded requests", () => {
  const coordinator = new MessageCatchUpCoordinator();

  // A failed full sync is re-armed so the next catch-up still performs a full sync.
  coordinator.request(true);
  const firstRun = coordinator.begin();
  assert.equal(firstRun.fullSync, true);
  assert.equal(coordinator.fail(firstRun.generation, firstRun.fullSync), true);
  assert.equal(coordinator.fullSyncPending, true);

  coordinator.request(false);
  const retryRun = coordinator.begin();
  assert.equal(retryRun.fullSync, true, "failure must re-arm the full sync flag");
  assert.equal(coordinator.succeed(retryRun.generation), true);
  assert.equal(coordinator.fullSyncPending, false);

  // An in-flight full sync superseded by an incremental catch-up is still performed.
  coordinator.request(true);
  const supersededRun = coordinator.begin();
  coordinator.request(false);
  const supersedingRun = coordinator.begin();
  assert.equal(supersedingRun.fullSync, true, "supersede must not drop the full sync flag");
  assert.equal(
    coordinator.succeed(supersededRun.generation),
    false,
    "a superseded response is discarded",
  );
  assert.equal(coordinator.fullSyncPending, true);
  assert.equal(coordinator.succeed(supersedingRun.generation), true);
  assert.equal(coordinator.fullSyncPending, false);

  // A stale failure from a superseded request must not report as current.
  coordinator.request(true);
  const staleRun = coordinator.begin();
  coordinator.request(false);
  const currentRun = coordinator.begin();
  assert.equal(coordinator.fail(staleRun.generation, staleRun.fullSync), false);
  assert.equal(coordinator.fullSyncPending, true);
  assert.equal(coordinator.succeed(currentRun.generation), true);
});

test("completed turn snapshots without text or widget parts do not render an empty reply", () => {
  assert.equal(completedTurnSnapshot("turn-1", "", []), null);
  assert.equal(completedTurnSnapshot("turn-1", "   ", []), null);

  const withText = completedTurnSnapshot("turn-1", "답변", []);
  assert.deepEqual(withText, { turnId: "turn-1", text: "답변", widgetParts: [] });

  const widget = {
    type: "widget" as const,
    widget_id: "card",
    mode: "template" as const,
    html: "<p>ok</p>",
    template_hash: "a".repeat(64),
    widget_version: 1,
  };
  const withWidget = completedTurnSnapshot("turn-1", "", [widget]);
  assert.ok(withWidget);
  assert.equal(withWidget.widgetParts.length, 1);
});

test("SSE errors distinguish auth failures from 5xx/network so speech generation survives", async () => {
  type Listener = ((event: { data: string }) => void) | null;
  const sources: FakeEventSource[] = [];
  class FakeEventSource {
    static readonly CONNECTING = 0;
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
  const globals = globalThis as Record<string, unknown>;
  const previousEventSource = globals.EventSource;
  const previousWindow = globals.window;
  const previousFetch = globals.fetch;
  globals.EventSource = FakeEventSource;
  globals.window = { location: { protocol: "https:", host: "testserver" } };
  globals.fetch = async () => ({ status: 503, body: null });
  const errors: Array<{ transport: string; policyClosed: boolean; closed?: boolean }> = [];
  const handle = connectRealtimeStream({
    preference: "sse",
    getAfterSeq: () => 1,
    onOpen: () => {},
    onEvent: () => {},
    onError: (detail) => errors.push(detail),
  });
  const source = sources[0];
  try {
    assert.ok(source);
    assert.equal(source.url, "/api/v1/events/stream?after=1");

    // 5xx is transient: speech generation must stay open for reconnect.
    source.readyState = FakeEventSource.CLOSED;
    source.onerror?.();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(errors.at(-1), {
      transport: "sse",
      policyClosed: false,
      closed: true,
    });
    assert.equal(streamErrorFinalizesSpeech(errors.at(-1)!.policyClosed), false);

    globals.fetch = async () => ({ status: 502, body: null });
    source.onerror?.();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(errors.at(-1), {
      transport: "sse",
      policyClosed: false,
      closed: true,
    });

    // Network failure is also transient.
    globals.fetch = async () => {
      throw new TypeError("network down");
    };
    source.onerror?.();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(errors.at(-1), {
      transport: "sse",
      policyClosed: false,
      closed: true,
    });

    // 401/403 are auth errors and may finalize the speech generation.
    for (const status of [401, 403]) {
      globals.fetch = async () => ({ status, body: null });
      source.onerror?.();
      await new Promise((resolve) => setTimeout(resolve, 0));
      assert.deepEqual(errors.at(-1), {
        transport: "sse",
        policyClosed: true,
        closed: true,
      });
      assert.equal(streamErrorFinalizesSpeech(errors.at(-1)!.policyClosed), true);
    }

    // CONNECTING errors rely on EventSource auto-reconnect and stay transient.
    source.readyState = FakeEventSource.CONNECTING;
    source.onerror?.();
    assert.deepEqual(errors.at(-1), {
      transport: "sse",
      policyClosed: false,
      closed: false,
    });
  } finally {
    handle.close();
    if (previousEventSource === undefined) delete globals.EventSource;
    else globals.EventSource = previousEventSource;
    if (previousWindow === undefined) delete globals.window;
    else globals.window = previousWindow;
    if (previousFetch === undefined) delete globals.fetch;
    else globals.fetch = previousFetch;
  }
});

test("turn lifecycle events update local message state and preserve fresher state during merge", () => {
  assert.equal(turnStateForLifecycleEvent("chat.queued"), "queued");
  assert.equal(turnStateForLifecycleEvent("chat.started"), "running");
  assert.equal(turnStateForLifecycleEvent("chat.completed"), "succeeded");
  assert.equal(turnStateForLifecycleEvent("chat.cancelled"), "cancelled");
  assert.equal(turnStateForLifecycleEvent("chat.failed"), "failed");
  assert.equal(turnStateForLifecycleEvent("chat.delta"), null);

  const messages: Message[] = [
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
      version: 2,
    },
    {
      id: "m2",
      conversation_id: "c1",
      turn_id: "t1",
      sequence: 2,
      role: "assistant",
      text: "",
      state: "running",
      error_code: null,
      created_at: "2026-12-20T12:00:01Z",
      version: 2,
    },
    {
      id: "m3",
      conversation_id: "c1",
      turn_id: "t2",
      sequence: 3,
      role: "user",
      text: "다른 질문",
      state: "running",
      error_code: null,
      created_at: "2026-12-20T12:00:02Z",
      version: 1,
    },
  ];
  const next = applyTurnLifecycle(messages, "t1", "succeeded");
  assert.equal(next[0].state, "succeeded");
  assert.equal(next[0].version, 2, "local lifecycle must not fake a version bump");
  assert.equal(next[1].state, "succeeded");
  assert.equal(next[1].version, 2);
  assert.equal(next[2], messages[2], "unrelated turns stay untouched");
  assert.equal(applyTurnLifecycle(next, "t1", "succeeded"), next, "no-op when already current");

  // A stale non-terminal REST payload at the same version must not regress state.
  const staleRest = [{ ...messages[0], state: "running", version: 2 }];
  const merged = mergeMessages(next, staleRest);
  assert.equal(merged.find(message => message.id === "m1")?.state, "succeeded");
  const staleQueued = [{ ...messages[0], state: "queued", version: 2 }];
  const mergedQueued = mergeMessages(next, staleQueued);
  assert.equal(mergedQueued.find(message => message.id === "m1")?.state, "succeeded");
});

test("mergeMessages accepts same-version REST updates after local lifecycle", () => {
  const messages: Message[] = [
    {
      id: "m1",
      conversation_id: "c1",
      turn_id: "t1",
      sequence: 1,
      role: "assistant",
      text: "답변",
      state: "running",
      error_code: null,
      created_at: "2026-12-20T12:00:00Z",
      version: 4,
    },
  ];
  const local = applyTurnLifecycle(messages, "t1", "succeeded");
  assert.equal(local[0].state, "succeeded");
  assert.equal(local[0].version, 4);

  const expiredRest: Message[] = [
    {
      ...local[0],
      expired: true,
      expires_at: "2026-12-21T00:00:00Z",
      error_code: "expired",
    },
  ];
  const merged = mergeMessages(local, expiredRest);
  assert.equal(merged[0].expired, true);
  assert.equal(merged[0].expires_at, "2026-12-21T00:00:00Z");
  assert.equal(merged[0].error_code, "expired");
  assert.equal(merged[0].state, "succeeded");

  // A stale queued REST payload at the same version cannot overwrite succeeded.
  const staleQueued: Message[] = [{ ...local[0], state: "queued", version: 4 }];
  const mergedQueued = mergeMessages(local, staleQueued);
  assert.equal(mergedQueued[0].state, "succeeded");
});

test("initial load failure schedules reconnect when online even at attempt zero", () => {
  assert.equal(shouldScheduleReconnectAfterLoadFailure(true, 0), true);
  assert.equal(shouldScheduleReconnectAfterLoadFailure(false, 0), false);
  assert.equal(shouldScheduleReconnectAfterLoadFailure(true, 3), true);
});

test("offline initial load failure retries when the browser online event fires", () => {
  // Offline failures skip the reconnect timer, so the online event is the retry trigger.
  assert.equal(shouldScheduleReconnectAfterLoadFailure(false, 0), false);
  assert.equal(shouldRetryAfterOnline(true, true, false), true);
  // A disconnected stream also reconnects on online.
  assert.equal(shouldRetryAfterOnline(true, false, false), true);
  // Already loaded and connected: skip to avoid duplicate attempt bumps.
  assert.equal(shouldRetryAfterOnline(true, false, true), false);
  assert.equal(shouldRetryAfterOnline(false, true, false), false);
});

test("failed turn lifecycle carries error_code to both rows so guidance updates immediately", () => {
  const codes = ["rate_limited", "provider_busy", "timeout"] as const;
  const defaultMessage = replyFailureMessage(null);
  const messages: Message[] = [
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
      version: 2,
    },
    {
      id: "m2",
      conversation_id: "c1",
      turn_id: "t1",
      sequence: 2,
      role: "assistant",
      text: "",
      state: "running",
      error_code: null,
      created_at: "2026-12-20T12:00:01Z",
      version: 2,
    },
    {
      id: "m3",
      conversation_id: "c1",
      turn_id: "t2",
      sequence: 3,
      role: "user",
      text: "다른 질문",
      state: "running",
      error_code: null,
      created_at: "2026-12-20T12:00:02Z",
      version: 1,
    },
  ];

  for (const code of codes) {
    const failed = applyTurnLifecycle(messages, "t1", "failed", code);
    for (const row of failed.slice(0, 2)) {
      assert.equal(row.state, "failed");
      assert.equal(row.error_code, code);
      assert.equal(row.version, 2);
      const guidance = replyFailureMessage(row.error_code);
      assert.notEqual(guidance, defaultMessage);
      assert.equal(guidance, replyFailureMessage(code));
    }
    assert.equal(failed[2], messages[2]);
  }

  // Leaving a failed state clears the stale failure code.
  const failed = applyTurnLifecycle(messages, "t1", "failed", "rate_limited");
  const recovered = applyTurnLifecycle(failed, "t1", "succeeded");
  assert.equal(recovered[0].state, "succeeded");
  assert.equal(recovered[0].error_code, null);
  assert.equal(recovered[1].state, "succeeded");
  assert.equal(recovered[1].error_code, null);

  // Same-state updates keep a REST error code such as expiry.
  const expired: Message[] = [
    { ...messages[0], state: "succeeded", error_code: "expired" },
  ];
  assert.equal(applyTurnLifecycle(expired, "t1", "succeeded"), expired);
});

test("event catch-up detects pruned gaps and recovers non-401 failures with full sync", () => {
  const events = (...seqs: number[]) => seqs.map((seq) => ({ seq }));
  assert.equal(eventsCatchUpNeedsFullSync(0, events(5)), false);
  assert.equal(eventsCatchUpNeedsFullSync(10, []), false);
  assert.equal(eventsCatchUpNeedsFullSync(10, events(11)), false);
  assert.equal(eventsCatchUpNeedsFullSync(10, events(12)), true);
  assert.equal(eventsCatchUpNeedsFullSync(10, events(11, 12)), false);
  assert.equal(eventsCatchUpNeedsFullSync(10, events(11, 13)), true);
  assert.equal(eventsCatchUpNeedsFullSync(10, events(11, 12, 14)), true);
  assert.equal(eventsCatchUpNeedsFullSync(10, events(11, 12, 13)), false);

  assert.equal(eventsCatchUpFailureNeedsFullSync(new Error("network")), true);
  assert.equal(eventsCatchUpFailureNeedsFullSync({ status: 503 }), true);
  assert.equal(eventsCatchUpFailureNeedsFullSync({ status: 401 }), false);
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

test("syncStatusLabel reflects connectivity and sync completion independent of event count", () => {
  // Offline wins even if the client was previously connected and synced.
  assert.equal(syncStatusLabel({ online: false, connected: true, synced: true }), "오프라인");
  assert.equal(syncStatusLabel({ online: false, connected: false, synced: false }), "오프라인");
  assert.equal(syncStatusLabel({ online: true, connected: false, synced: true }), "연결 끊김");
  assert.equal(
    syncStatusLabel({ online: true, connected: false, synced: false, reconnecting: true }),
    "다시 연결 중",
  );
  assert.equal(syncStatusLabel({ online: true, connected: true, synced: false }), "확인 중");
  // A brand-new account with zero events is up to date once connected and synced.
  assert.equal(syncStatusLabel({ online: true, connected: true, synced: true }), "최신");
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
