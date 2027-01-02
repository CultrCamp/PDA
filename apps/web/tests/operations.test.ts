import assert from "node:assert/strict";
import test from "node:test";
import { ChatRequestError } from "../src/chat.ts";
import {
  DEFAULT_LOG_FOLLOW,
  LOG_COMPONENTS,
  LOG_FOLLOW_INTERVAL_MS,
  auditIntegrityGrantedPrivileges,
  auditIntegrityTone,
  classifyOperationsFailure,
  filterLogEvents,
  formatChangedFields,
  formatEstimatedCost,
  formatHeartbeatAge,
  formatLogFields,
  logEventKey,
  logEventTraceId,
  logLevelTone,
  mergeFollowLogEvents,
  operationsAuditDomainLabel,
  operationsComponentLabel,
  operationsComponentOptions,
  operationsProviderId,
  operationsQuotaStateLabel,
  quotaStateTone,
  readOperationsAudit,
  readOperationsAuditIntegrity,
  readOperationsLogs,
  readOperationsProviders,
  readOperationsUsage,
  slotStateLabel,
  toggleComponent,
  workerStateLabel,
} from "../src/operations.ts";
import type { OperationsLogEvent } from "../src/operations.ts";

function event(overrides: Partial<OperationsLogEvent> = {}): OperationsLogEvent {
  return {
    timestamp: "2026-12-31T00:00:00Z",
    level: "info",
    component: "api",
    event: "api.request.finished",
    outcome: "ok",
    reason: null,
    duration_ms: 12,
    trace: null,
    trace_id: "trace-1",
    fields: { status: 200 },
    ...overrides,
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

test("LOG_COMPONENTS keeps the default ordered component list", () => {
  assert.deepEqual(
    LOG_COMPONENTS.map((item) => item.id),
    [
      "api",
      "chat",
      "worker",
      "gateway",
      "provider",
      "tool",
      "speech",
      "memory",
      "emotion",
      "personality",
      "notification",
      "retention",
      "ephemeral",
      "deletion",
      "audit",
      "config",
      "server",
      "stream",
      "widget",
      "reply_format",
    ],
  );
});

test("operationsComponentLabel uses clean labels and never leaks internal terms", () => {
  assert.equal(operationsComponentLabel("gateway"), "LLM");
  assert.equal(operationsComponentLabel("api"), "API");
  assert.equal(operationsComponentLabel("chat"), "대화");
  assert.equal(operationsComponentLabel("tool"), "도구");
  assert.equal(operationsComponentLabel("reply_format"), "응답 형식");
  assert.equal(operationsComponentLabel("custom_component"), "custom_component");

  const banned = ["Gateway", "DENY", "L2", "QUEUE_FULL", "write-only"];
  for (const item of LOG_COMPONENTS) {
    const label = operationsComponentLabel(item.id);
    assert.equal(label, item.label);
    assert.ok(label.length > 0, `${item.id} must have a label`);
    for (const term of banned) {
      assert.ok(
        !label.includes(term),
        `${item.id} label must not contain "${term}": ${label}`,
      );
    }
  }
});

test("operationsComponentOptions merges server components after the defaults", () => {
  const options = operationsComponentOptions(["api", "custom", "  ", "custom"]);
  assert.deepEqual(
    options.map((item) => item.id),
    [...LOG_COMPONENTS.map((item) => item.id), "custom"],
  );
  assert.equal(options[options.length - 1].label, "custom");
  assert.deepEqual(operationsComponentOptions(null), [...LOG_COMPONENTS]);
});

test("filterLogEvents keeps only selected components and returns none for an empty selection", () => {
  const events = [
    event({ component: "api", event: "api.a" }),
    event({ component: "chat", event: "chat.a" }),
    event({ component: "api", event: "api.b" }),
  ];
  assert.deepEqual(
    filterLogEvents(events, ["api"]).map((item) => item.event),
    ["api.a", "api.b"],
  );
  assert.deepEqual(
    filterLogEvents(events, ["chat", "api"]).map((item) => item.event),
    ["api.a", "chat.a", "api.b"],
  );
  assert.deepEqual(filterLogEvents(events, []), []);
});

test("toggleComponent adds and removes components without mutating the input", () => {
  const initial = ["api"];
  const added = toggleComponent(initial, "chat");
  assert.deepEqual(added, ["api", "chat"]);
  assert.deepEqual(initial, ["api"]);
  const removed = toggleComponent(added, "api");
  assert.deepEqual(removed, ["chat"]);
  assert.deepEqual(added, ["api", "chat"]);
  assert.deepEqual(toggleComponent(["api"], "api"), []);
});

test("logLevelTone maps levels to badge tones", () => {
  assert.equal(logLevelTone("error"), "danger");
  assert.equal(logLevelTone("ERROR"), "danger");
  assert.equal(logLevelTone("warning"), "warning");
  assert.equal(logLevelTone("WARN"), "warning");
  assert.equal(logLevelTone("info"), "info");
  assert.equal(logLevelTone("debug"), "neutral");
  assert.equal(logLevelTone("trace"), "neutral");
  assert.equal(logLevelTone("unknown"), "neutral");
  assert.equal(logLevelTone(""), "neutral");
});

test("classifyOperationsFailure separates denied, unavailable and generic errors", () => {
  assert.deepEqual(
    classifyOperationsFailure(
      new ChatRequestError(403, "운영 로그에 접근할 수 없습니다.", "forbidden"),
      "fallback",
    ),
    { kind: "denied", message: "운영 로그에 접근할 수 없습니다." },
  );
  assert.deepEqual(
    classifyOperationsFailure(
      new ChatRequestError(400, "", "access_denied"),
      "fallback",
    ),
    { kind: "denied", message: "접근 권한이 없습니다." },
  );
  assert.deepEqual(
    classifyOperationsFailure(
      new ChatRequestError(503, "운영 로그를 사용할 수 없습니다.", "storage_unavailable"),
      "fallback",
    ),
    { kind: "unavailable", message: "운영 로그를 사용할 수 없습니다." },
  );
  assert.deepEqual(
    classifyOperationsFailure(
      new ChatRequestError(503, "", "ops_unavailable"),
      "fallback",
    ),
    { kind: "unavailable", message: "사용할 수 없습니다." },
  );
  assert.deepEqual(
    classifyOperationsFailure(
      new ChatRequestError(500, "서버 오류", "internal_error"),
      "fallback",
    ),
    { kind: "error", message: "서버 오류" },
  );
  assert.deepEqual(classifyOperationsFailure(new Error("network down"), "fallback"), {
    kind: "error",
    message: "network down",
  });
  assert.deepEqual(classifyOperationsFailure(new Error(""), "fallback"), {
    kind: "error",
    message: "fallback",
  });
  assert.deepEqual(classifyOperationsFailure("unexpected", "fallback"), {
    kind: "error",
    message: "fallback",
  });
});

test("formatEstimatedCost formats amounts with currency and guards invalid input", () => {
  assert.equal(formatEstimatedCost(0, "USD"), "0 USD");
  assert.equal(formatEstimatedCost(0.001234, "USD"), "0.001234 USD");
  assert.equal(formatEstimatedCost(1.5, "JPY"), "1.5 JPY");
  assert.equal(formatEstimatedCost(12.3456789, "USD"), "12.345679 USD");
  assert.equal(formatEstimatedCost(-1, "USD"), "0 USD");
  assert.equal(formatEstimatedCost(Number.NaN, "USD"), "0 USD");
  assert.equal(formatEstimatedCost(Number.POSITIVE_INFINITY, "USD"), "0 USD");
  assert.equal(formatEstimatedCost(null, "USD"), "0 USD");
  assert.equal(formatEstimatedCost(undefined, undefined), "0");
  assert.equal(formatEstimatedCost(2, "  "), "2");
});

test("operationsProviderId accepts provider_id, id, or a fallback key", () => {
  assert.equal(operationsProviderId({ provider_id: "p-1", id: "p-2" }), "p-1");
  assert.equal(operationsProviderId({ id: "p-2" }), "p-2");
  assert.equal(operationsProviderId({ provider_id: "p-1" }, "fallback"), "p-1");
  assert.equal(operationsProviderId({}, "fallback"), "fallback");
  assert.equal(operationsProviderId({ provider_id: null, id: null }, "fallback"), "fallback");
});

test("operations label helpers map statuses without leaking raw codes", () => {
  assert.equal(workerStateLabel("ready"), "정상");
  assert.equal(workerStateLabel("blocked"), "차단");
  assert.equal(workerStateLabel("stale"), "지연");
  assert.equal(workerStateLabel("missing"), "없음");
  assert.equal(workerStateLabel(null), "없음");

  assert.equal(slotStateLabel("idle"), "유휴");
  assert.equal(slotStateLabel("active"), "사용 중");
  assert.equal(slotStateLabel("unknown"), "불명");
  assert.equal(slotStateLabel("uninitialized"), "초기화 전");
  assert.equal(slotStateLabel("other"), "other");

  assert.equal(operationsQuotaStateLabel("unlimited"), "무제한");
  assert.equal(operationsQuotaStateLabel("ok"), "정상");
  assert.equal(operationsQuotaStateLabel("normal"), "정상");
  assert.equal(operationsQuotaStateLabel("warning"), "경고");
  assert.equal(operationsQuotaStateLabel("blocked"), "차단");
  assert.equal(operationsQuotaStateLabel(null), "없음");
  assert.equal(quotaStateTone("unlimited"), "neutral");
  assert.equal(quotaStateTone("ok"), "success");
  assert.equal(quotaStateTone("warning"), "warning");
  assert.equal(quotaStateTone("blocked"), "danger");
  assert.equal(quotaStateTone(undefined), "neutral");

  assert.equal(operationsAuditDomainLabel("auth"), "인증");
  assert.equal(operationsAuditDomainLabel("provider"), "Provider");
  assert.equal(operationsAuditDomainLabel("tool"), "도구");
  assert.equal(operationsAuditDomainLabel("notification"), "알림");
  assert.equal(operationsAuditDomainLabel("other"), "other");
});

test("log helpers format heartbeat age, trace ids, fields and changed fields", () => {
  assert.equal(formatHeartbeatAge(12.6), "13초");
  assert.equal(formatHeartbeatAge(0), "0초");
  assert.equal(formatHeartbeatAge(null), "없음");
  assert.equal(formatHeartbeatAge(Number.NaN), "없음");

  assert.equal(logEventTraceId(event({ trace_id: "trace-1", trace: null })), "trace-1");
  assert.equal(
    logEventTraceId(
      event({ trace_id: null, trace: { trace_id: "trace-2", request_id: "req-2" } }),
    ),
    "trace-2",
  );
  assert.equal(logEventTraceId(event({ trace_id: null, trace: null })), null);

  assert.equal(formatLogFields(null), "");
  assert.equal(formatLogFields(undefined), "");
  assert.equal(
    formatLogFields({ status: 200, nested: { ok: true } }),
    JSON.stringify({ status: 200, nested: { ok: true } }, null, 2),
  );

  assert.equal(formatChangedFields(["tone", "system_prompt"]), "tone, system_prompt");
  assert.equal(formatChangedFields("tone,system_prompt"), "tone, system_prompt");
  assert.equal(formatChangedFields(["tone", "", 3]), "tone");
  assert.equal(formatChangedFields(null), "");
  assert.equal(formatChangedFields(42), "");
});

test("DEFAULT_LOG_FOLLOW enables follow with a 3 second poll interval", () => {
  assert.equal(DEFAULT_LOG_FOLLOW, true);
  assert.equal(LOG_FOLLOW_INTERVAL_MS, 3000);
});

test("logEventKey builds a stable key from timestamp, component, event and trace id", () => {
  assert.equal(
    logEventKey(
      event({
        timestamp: "2026-12-31T00:00:00Z",
        component: "api",
        event: "api.a",
        trace_id: "trace-1",
      }),
    ),
    "2026-12-31T00:00:00Z:api:api.a:trace-1",
  );
  assert.equal(
    logEventKey(event({ trace_id: null, trace: { trace_id: "trace-2" } })),
    "2026-12-31T00:00:00Z:api:api.request.finished:trace-2",
  );
  assert.equal(
    logEventKey(event({ trace_id: null, trace: null })),
    "2026-12-31T00:00:00Z:api:api.request.finished:",
  );
});

test("mergeFollowLogEvents prepends unseen events and dedupes overlapping ones", () => {
  const older = event({ timestamp: "2026-12-31T00:00:00Z", event: "api.old" });
  const shared = event({ timestamp: "2026-12-31T00:00:01Z", event: "api.shared" });
  const newest = event({ timestamp: "2026-12-31T00:00:03Z", event: "api.newest" });
  const middle = event({ timestamp: "2026-12-31T00:00:02Z", event: "api.middle" });
  const existing = [shared, older];

  const merged = mergeFollowLogEvents(existing, [newest, middle, shared, newest]);

  assert.deepEqual(
    merged.map((item) => item.event),
    ["api.newest", "api.middle", "api.shared", "api.old"],
  );
  assert.deepEqual(
    existing.map((item) => item.event),
    ["api.shared", "api.old"],
  );
});

test("mergeFollowLogEvents handles empty inputs and returns existing when nothing is new", () => {
  const existing = [
    event({ timestamp: "2026-12-31T00:00:01Z", event: "api.one" }),
    event({ timestamp: "2026-12-31T00:00:00Z", event: "api.two" }),
  ];

  assert.equal(mergeFollowLogEvents(existing, []), existing);
  assert.equal(mergeFollowLogEvents(existing, [existing[0]]), existing);
  assert.equal(mergeFollowLogEvents(existing, [existing[1], existing[0]]), existing);
  assert.deepEqual(mergeFollowLogEvents([], []), []);

  const fresh = [event({ timestamp: "2026-12-31T00:00:02Z", event: "api.fresh" })];
  assert.deepEqual(mergeFollowLogEvents([], fresh), fresh);
});

test("mergeFollowLogEvents caps the result at maxItems without dropping existing items under the cap", () => {
  const existing = [
    event({ timestamp: "2026-12-31T00:00:00Z", event: "api.old" }),
    event({ timestamp: "2026-12-30T23:59:59Z", event: "api.older" }),
  ];
  const incoming = [
    event({ timestamp: "2026-12-31T00:00:03Z", event: "api.new-1" }),
    event({ timestamp: "2026-12-31T00:00:02Z", event: "api.new-2" }),
    event({ timestamp: "2026-12-31T00:00:01Z", event: "api.new-3" }),
  ];

  assert.deepEqual(
    mergeFollowLogEvents(existing, incoming, 3).map((item) => item.event),
    ["api.new-1", "api.new-2", "api.new-3"],
  );
  assert.deepEqual(
    mergeFollowLogEvents(existing, incoming, 5).map((item) => item.event),
    ["api.new-1", "api.new-2", "api.new-3", "api.old", "api.older"],
  );

  const longExisting = [
    event({ timestamp: "2026-12-31T00:00:02Z", event: "a" }),
    event({ timestamp: "2026-12-31T00:00:01Z", event: "b" }),
    event({ timestamp: "2026-12-31T00:00:00Z", event: "c" }),
  ];
  assert.deepEqual(
    mergeFollowLogEvents(longExisting, [], 2).map((item) => item.event),
    ["a", "b"],
  );
});

test("operations readers request the ops endpoints with no-store, CSRF and signal", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = {
    cookie: "__Host-pda-csrf=synthetic-csrf",
  } as Document;
  const calls: Array<{ url: string; init: RequestInit | undefined }> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    if (url.includes("/ops/usage")) {
      return jsonResponse({
        summary: {
          total_requests: 3,
          succeeded_count: 2,
          failed_count: 1,
          rate_limited_count: 0,
          timeout_count: 0,
          quota_blocked_count: 0,
          measured_tokens: 120,
          estimated_tokens: 30,
          estimated_cost: 0.001234,
          currency: "USD",
        },
        quotas: [
          {
            provider_id: "provider-1",
            provider_key: "synthetic-provider",
            state: "ok",
            policy: { version: 2, metric: "tokens", window: "day" },
          },
        ],
      });
    }
    if (url.includes("/ops/providers")) {
      return jsonResponse({
        items: [
          {
            provider_id: "provider-1",
            provider_key: "synthetic-provider",
            adapter_type: "openai_compatible",
            enabled: true,
            queue: { depth: 0, inflight: 0, rejected: 1 },
            slot: {
              lifecycle_state: "idle",
              request_id: null,
              owner_epoch: 1,
              unknown_reason: null,
            },
            quota: null,
            usage: null,
          },
        ],
      });
    }
    if (url.includes("/ops/audit")) {
      return jsonResponse({
        audits: [
          {
            domain: "provider",
            action: "provider.updated",
            outcome: "ok",
            occurred_at: "2026-12-31T00:00:00Z",
            trace_id: "trace-1",
            metadata: { changed_fields: "tone,system_prompt", previous_version: 1 },
          },
        ],
        operational_events: [],
        operational_log_unavailable: false,
        operational_log_source: "jsonl_file",
      });
    }
    return jsonResponse({
      items: [event()],
      next_cursor: "cursor-1",
      source: "jsonl_file",
      unavailable: false,
      components: ["api"],
      known_components: ["api", "chat"],
    });
  }) as typeof fetch;

  try {
    const signal = new AbortController().signal;
    const usage = await readOperationsUsage(signal);
    assert.equal(usage.summary.total_requests, 3);
    assert.equal(usage.quotas[0].policy?.version, 2);
    const providers = await readOperationsProviders(signal);
    assert.equal(providers.items[0].queue.rejected, 1);
    const audit = await readOperationsAudit(
      { domain: "provider", outcome: "ok", trace_id: "trace-1" },
      signal,
    );
    assert.equal(audit.audits[0].action, "provider.updated");
    await readOperationsAudit({ trace_id: "   " }, signal);
    const logs = await readOperationsLogs({ components: ["api", "chat"] }, signal);
    assert.equal(logs.items[0].event, "api.request.finished");
    await readOperationsLogs(
      {
        components: ["api"],
        level: "error",
        outcome: "failed",
        trace_id: "trace-2",
        limit: 25,
        cursor: 100,
      },
      signal,
    );

    assert.deepEqual(
      calls.map((call) => call.url),
      [
        "/api/v1/ops/usage?limit=50",
        "/api/v1/ops/providers",
        "/api/v1/ops/audit?domain=provider&outcome=ok&trace_id=trace-1&limit=50",
        "/api/v1/ops/audit?limit=50",
        "/api/v1/ops/logs?component=api&component=chat&limit=100",
        "/api/v1/ops/logs?component=api&level=error&outcome=failed&trace_id=trace-2&limit=25&cursor=100",
      ],
    );
    for (const call of calls) {
      assert.equal(call.init?.cache, "no-store");
      assert.ok(call.init?.signal instanceof AbortSignal);
      assert.equal(
        new Headers(call.init?.headers).get("X-CSRF-Token"),
        "synthetic-csrf",
      );
    }
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: Document }).document;
    } else {
      globalThis.document = originalDocument;
    }
  }
});

test("operations readers normalize backend audit items and numeric log cursors", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = {
    cookie: "__Host-pda-csrf=synthetic-csrf",
  } as Document;
  const calls: Array<{ url: string; init: RequestInit | undefined }> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    if (url.includes("/ops/audit")) {
      return jsonResponse({
        items: [
          {
            event_id: "provider:event-1",
            domain: "provider",
            action: "provider.updated",
            actor_scope: "owner",
            object_ref: "provider:provider-1",
            outcome: "succeeded",
            reason: null,
            trace_id: "trace-1",
            policy_version: "2",
            metadata: { changed_fields: "tone,system_prompt", previous_version: 1 },
            occurred_at: "2026-12-31T00:00:00Z",
          },
        ],
        operational_events: [],
        operational_log_source: "unavailable",
        operational_log_unavailable: true,
      });
    }
    return jsonResponse({
      items: [
        event({
          trace: { trace_id: "trace-nested" },
          trace_id: undefined,
        }),
      ],
      next_cursor: 100,
      source: "ring_buffer",
      unavailable: false,
      components: ["api"],
      known_components: ["api", "worker"],
    });
  }) as typeof fetch;

  try {
    const signal = new AbortController().signal;
    const audit = await readOperationsAudit({}, signal);
    assert.equal(audit.audits.length, 1);
    assert.equal(audit.audits[0].event_id, "provider:event-1");
    assert.equal(audit.operational_log_unavailable, true);
    assert.equal(audit.operational_log_source, "unavailable");

    const logs = await readOperationsLogs({ components: ["api"], cursor: 100 }, signal);
    assert.equal(logs.next_cursor, 100);
    assert.equal(logEventTraceId(logs.items[0]), "trace-nested");

    assert.deepEqual(
      calls.map((call) => call.url),
      [
        "/api/v1/ops/audit?limit=50",
        "/api/v1/ops/logs?component=api&limit=100&cursor=100",
      ],
    );
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: Document }).document;
    } else {
      globalThis.document = originalDocument;
    }
  }
});

test("audit integrity helpers map append-only state and granted privileges", () => {
  assert.equal(auditIntegrityTone(true), "success");
  assert.equal(auditIntegrityTone(false), "danger");
  assert.equal(auditIntegrityTone(null), "neutral");
  assert.equal(auditIntegrityTone(undefined), "neutral");

  assert.deepEqual(
    auditIntegrityGrantedPrivileges({
      can_update: false,
      can_delete: false,
      can_truncate: false,
    }),
    [],
  );
  assert.deepEqual(
    auditIntegrityGrantedPrivileges({
      can_update: true,
      can_delete: false,
      can_truncate: true,
    }),
    ["UPDATE", "TRUNCATE"],
  );
  assert.deepEqual(
    auditIntegrityGrantedPrivileges({
      can_update: true,
      can_delete: true,
      can_truncate: true,
    }),
    ["UPDATE", "DELETE", "TRUNCATE"],
  );
});

test("audit integrity reader requests the integrity endpoint and normalizes payloads", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = {
    cookie: "__Host-pda-csrf=synthetic-csrf",
  } as Document;
  const calls: Array<{ url: string; init: RequestInit | undefined }> = [];
  let payload: unknown = {
    append_only: true,
    unavailable: false,
    tables: [
      {
        domain: "auth",
        table: "auth_audit",
        append_only: true,
        can_update: false,
        can_delete: false,
        can_truncate: false,
        rows: 4,
      },
      {
        domain: "tool",
        table: "tool_audit",
        can_delete: true,
        rows: 2,
      },
      { domain: "provider" },
      null,
    ],
  };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    return jsonResponse(payload);
  }) as typeof fetch;

  try {
    const signal = new AbortController().signal;
    const report = await readOperationsAuditIntegrity(signal);
    assert.equal(report.append_only, true);
    assert.equal(report.unavailable, false);
    assert.deepEqual(report.tables, [
      {
        domain: "auth",
        table: "auth_audit",
        append_only: true,
        can_update: false,
        can_delete: false,
        can_truncate: false,
        rows: 4,
      },
      {
        domain: "tool",
        table: "tool_audit",
        append_only: false,
        can_update: false,
        can_delete: true,
        can_truncate: false,
        rows: 2,
      },
    ]);

    payload = { append_only: null, tables: [], unavailable: true };
    const unavailable = await readOperationsAuditIntegrity(signal);
    assert.equal(unavailable.append_only, null);
    assert.equal(unavailable.unavailable, true);
    assert.deepEqual(unavailable.tables, []);

    payload = {};
    const malformed = await readOperationsAuditIntegrity(signal);
    assert.equal(malformed.append_only, null);
    assert.equal(malformed.unavailable, false);
    assert.deepEqual(malformed.tables, []);

    assert.deepEqual(
      calls.map((call) => call.url),
      [
        "/api/v1/ops/audit/integrity",
        "/api/v1/ops/audit/integrity",
        "/api/v1/ops/audit/integrity",
      ],
    );
    for (const call of calls) {
      assert.equal(call.init?.cache, "no-store");
      assert.ok(call.init?.signal instanceof AbortSignal);
      assert.equal(
        new Headers(call.init?.headers).get("X-CSRF-Token"),
        "synthetic-csrf",
      );
    }
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: Document }).document;
    } else {
      globalThis.document = originalDocument;
    }
  }
});

test("operations readers surface ChatRequestError codes and statuses", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = {
    cookie: "__Host-pda-csrf=synthetic-csrf",
  } as Document;
  let status = 403;
  let payload: Record<string, string> = {
    code: "forbidden",
    message: "운영 로그에 접근할 수 없습니다.",
  };
  globalThis.fetch = (async () => jsonResponse(payload, status)) as typeof fetch;
  try {
    const signal = new AbortController().signal;
    await assert.rejects(() => readOperationsLogs({ components: ["api"] }, signal), (error: unknown) => {
      assert.ok(error instanceof ChatRequestError);
      assert.equal(error.status, 403);
      assert.equal(error.code, "forbidden");
      assert.equal(error.message, "운영 로그에 접근할 수 없습니다.");
      return true;
    });
    status = 503;
    payload = { code: "storage_unavailable", message: "운영 로그를 사용할 수 없습니다." };
    await assert.rejects(() => readOperationsAudit({}, signal), (error: unknown) => {
      assert.ok(error instanceof ChatRequestError);
      assert.equal(error.status, 503);
      assert.equal(error.code, "storage_unavailable");
      return true;
    });
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: Document }).document;
    } else {
      globalThis.document = originalDocument;
    }
  }
});
