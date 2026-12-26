import assert from "node:assert/strict";
import test from "node:test";
import { ChatRequestError } from "../src/chat.ts";
import {
  CAPTURE_KIND_LABELS,
  CAPTURE_OUTCOME_LABELS,
  captureKindLabel,
  captureMissingReasonLabel,
  captureOutcomeLabel,
  captureStepStatus,
  captureTruncationReasonLabel,
  captureUnavailableReasonLabel,
  classifyDiagnosticsFailure,
  componentBodyText,
  downloadCaptureExport,
  exportFilename,
  groupStepsByTurn,
  readCaptureStep,
  readCaptureSteps,
  readCaptureStreams,
} from "../src/diagnostics.ts";
import type { CaptureStep } from "../src/diagnostics.ts";

function step(overrides: Partial<CaptureStep> = {}): CaptureStep {
  return {
    id: "step-1",
    request_id: "req-1",
    trace_id: "trace-1",
    turn_id: "turn-1",
    stream_kind: "conversation",
    stream_id: "stream-1",
    started_at: "2026-12-26T01:00:00Z",
    ended_at: "2026-12-26T01:00:01Z",
    outcome: "succeeded",
    error_code: null,
    capture_status: "captured",
    missing_reason: null,
    truncated: false,
    truncation_reason: null,
    stored_bytes: 128,
    model: "mock-text",
    provider_id: "provider-1",
    provider_key: "synthetic-provider",
    usage: {
      input_tokens: 10,
      output_tokens: 5,
      total_tokens: 15,
      measured: true,
      pricing_version: null,
    },
    settings: {
      core_prompt_version: 1,
      prompt_hash: "b".repeat(64),
      character_id: null,
      character_name: null,
      bundle_version: null,
      model: "mock-text",
      provider_id: "provider-1",
      provider_key: "synthetic-provider",
    },
    components: [],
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

test("capture labels cover every component kind and outcome", () => {
  assert.deepEqual(Object.keys(CAPTURE_KIND_LABELS).sort(), [
    "character_card",
    "conversation_history",
    "core_prompt",
    "memory_recall",
    "personality_expression",
    "tone",
    "tool_call",
    "tool_definition",
    "tool_result",
  ]);
  assert.deepEqual(CAPTURE_OUTCOME_LABELS, {
    succeeded: "성공",
    failed: "실패",
    cancelled: "취소",
  });
  assert.equal(captureKindLabel("tool_result"), "도구 결과");
  assert.equal(captureKindLabel("unknown"), "unknown");
  assert.equal(captureOutcomeLabel("failed"), "실패");
});

test("capture reason labels map known codes and fall back safely", () => {
  assert.equal(captureMissingReasonLabel("write_failed"), "기록 실패");
  assert.equal(captureMissingReasonLabel("store_unavailable"), "저장소 사용 불가");
  assert.equal(captureMissingReasonLabel("unknown"), "사유 미상");
  assert.equal(captureMissingReasonLabel(null), "사유 미상");

  assert.equal(captureTruncationReasonLabel("step_size_limit"), "단계 크기 상한");
  assert.equal(captureTruncationReasonLabel("unknown"), "크기 상한");
  assert.equal(captureTruncationReasonLabel(null), "크기 상한");

  assert.equal(captureUnavailableReasonLabel("store_not_configured"), "저장소 설정 없음");
  assert.equal(captureUnavailableReasonLabel("database_unavailable"), "데이터베이스 연결 불가");
  assert.equal(captureUnavailableReasonLabel("encryption_unavailable"), "암호화 키 사용 불가");
  assert.equal(captureUnavailableReasonLabel("corrupt_payload"), "저장 데이터 손상");
  assert.equal(captureUnavailableReasonLabel("unknown"), "저장소 사용 불가");
  assert.equal(captureUnavailableReasonLabel(null), "저장소 사용 불가");
});

test("captureStepStatus reports captured, truncated, error, and missing states", () => {
  assert.deepEqual(captureStepStatus(step()), {
    primary: "성공",
    truncation: null,
  });
  assert.deepEqual(
    captureStepStatus(
      step({
        truncated: true,
        truncation_reason: "step_size_limit",
      }),
    ),
    {
      primary: "성공",
      truncation: "잘림 · 단계 크기 상한",
    },
  );
  assert.deepEqual(
    captureStepStatus(
      step({
        outcome: "failed",
        error_code: "provider_timeout",
      }),
    ),
    {
      primary: "실패 · provider_timeout",
      truncation: null,
    },
  );
  assert.deepEqual(
    captureStepStatus(
      step({
        capture_status: "missing",
        missing_reason: "write_failed",
        truncated: true,
        truncation_reason: "step_size_limit",
      }),
    ),
    {
      primary: "캡처 없음 · 기록 실패",
      truncation: null,
    },
  );
  assert.deepEqual(
    captureStepStatus(
      step({
        capture_status: "missing",
        missing_reason: "store_unavailable",
      }),
    ),
    {
      primary: "캡처 없음 · 저장소 사용 불가",
      truncation: null,
    },
  );
});

test("classifyDiagnosticsFailure distinguishes unavailable storage from generic errors", () => {
  assert.deepEqual(
    classifyDiagnosticsFailure(
      new ChatRequestError(
        503,
        "진단 저장소를 사용할 수 없습니다.",
        "storage_unavailable",
        "store_not_configured",
      ),
      "fallback",
    ),
    {
      kind: "unavailable",
      reason: "store_not_configured",
      label: "저장소 설정 없음",
    },
  );
  assert.deepEqual(
    classifyDiagnosticsFailure(
      new ChatRequestError(
        503,
        "진단 저장소를 사용할 수 없습니다.",
        "storage_unavailable",
        "unexpected_reason",
      ),
      "fallback",
    ),
    {
      kind: "unavailable",
      reason: null,
      label: "저장소 사용 불가",
    },
  );
  assert.deepEqual(
    classifyDiagnosticsFailure(
      new ChatRequestError(404, "찾을 수 없습니다.", "not_found"),
      "fallback",
    ),
    {
      kind: "error",
      message: "찾을 수 없습니다.",
    },
  );
  assert.deepEqual(
    classifyDiagnosticsFailure(
      new ChatRequestError(500, "서버 오류", "internal_error"),
      "fallback",
    ),
    {
      kind: "error",
      message: "서버 오류",
    },
  );
  assert.deepEqual(classifyDiagnosticsFailure(new Error("network down"), "fallback"), {
    kind: "error",
    message: "network down",
  });
  assert.deepEqual(classifyDiagnosticsFailure(new Error(""), "fallback"), {
    kind: "error",
    message: "fallback",
  });
  assert.deepEqual(classifyDiagnosticsFailure("unexpected", "fallback"), {
    kind: "error",
    message: "fallback",
  });
});

test("groupStepsByTurn keeps time order and groups steps of one turn", () => {
  const first = step({ id: "a", turn_id: "turn-1", started_at: "2026-12-26T01:00:00Z" });
  const second = step({ id: "b", turn_id: "turn-2", started_at: "2026-12-26T01:00:01Z" });
  const third = step({ id: "c", turn_id: "turn-1", started_at: "2026-12-26T01:00:02Z" });
  const groups = groupStepsByTurn([first, second, third]);
  assert.deepEqual(
    groups.map((group) => [group.turnId, group.steps.map((item) => item.id)]),
    [
      ["turn-1", ["a", "c"]],
      ["turn-2", ["b"]],
    ],
  );
});

test("componentBodyText keeps strings and pretty-prints structured bodies", () => {
  assert.equal(componentBodyText("synthetic text"), "synthetic text");
  assert.equal(
    componentBodyText({ type: "function", function: { name: "lookup" } }),
    JSON.stringify({ type: "function", function: { name: "lookup" } }, null, 2),
  );
  assert.equal(componentBodyText(null), "");
});

test("exportFilename uses the server disposition and falls back safely", () => {
  assert.equal(
    exportFilename(
      'attachment; filename="context-conversation-stream-1-20261226-raw.json"',
      "conversation",
      "stream-1",
    ),
    "context-conversation-stream-1-20261226-raw.json",
  );
  assert.equal(
    exportFilename(null, "conversation", "stream-1"),
    "context-conversation-stream-1-raw.json",
  );
});

test("exportFilename distinguishes redacted and raw fallbacks", () => {
  assert.equal(
    exportFilename(
      'attachment; filename="context-conversation-stream-1-20261226-raw.json"',
      "conversation",
      "stream-1",
      false,
    ),
    "context-conversation-stream-1-20261226-raw.json",
  );
  assert.equal(
    exportFilename(
      'attachment; filename="context-conversation-stream-1-20261226-redacted.json"',
      "conversation",
      "stream-1",
      true,
    ),
    "context-conversation-stream-1-20261226-redacted.json",
  );
  assert.equal(
    exportFilename(null, "conversation", "stream-1"),
    "context-conversation-stream-1-raw.json",
  );
  assert.equal(
    exportFilename(null, "conversation", "stream-1", false),
    "context-conversation-stream-1-raw.json",
  );
  assert.equal(
    exportFilename(null, "conversation", "stream-1", true),
    "context-conversation-stream-1-redacted.json",
  );
});

test("downloadCaptureExport requests the selected mode", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;

  type AnchorStub = {
    href: string;
    download: string;
    rel: string;
    clicked: boolean;
    removed: boolean;
    click: () => void;
    remove: () => void;
  };
  const anchors: AnchorStub[] = [];
  const documentStub = {
    cookie: "__Host-pda-csrf=synthetic-csrf",
    createElement(tag: string) {
      assert.equal(tag, "a");
      const anchor: AnchorStub = {
        href: "",
        download: "",
        rel: "",
        clicked: false,
        removed: false,
        click() {
          anchor.clicked = true;
        },
        remove() {
          anchor.removed = true;
        },
      };
      anchors.push(anchor);
      return anchor;
    },
    body: {
      appendChild(node: unknown) {
        return node;
      },
    },
  } as unknown as Document;
  globalThis.document = documentStub;

  let objectUrlCounter = 0;
  const revoked: string[] = [];
  URL.createObjectURL = () => `blob:synthetic-${++objectUrlCounter}`;
  URL.revokeObjectURL = (url: string) => {
    revoked.push(url);
  };

  const calls: Array<{ url: string; init: RequestInit | undefined }> = [];
  let disposition: string | null = null;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    return {
      ok: true,
      status: 200,
      headers: new Headers(
        disposition ? { "Content-Disposition": disposition } : {},
      ),
      blob: async () => new Blob(["{}"], { type: "application/json" }),
    } as Response;
  }) as typeof fetch;

  try {
    assert.equal(
      await downloadCaptureExport("conversation", "stream-1", { redacted: true }),
      "context-conversation-stream-1-redacted.json",
    );
    assert.equal(
      await downloadCaptureExport("conversation", "stream-1", { redacted: false }),
      "context-conversation-stream-1-raw.json",
    );
    assert.equal(
      await downloadCaptureExport("conversation", "stream-1"),
      "context-conversation-stream-1-raw.json",
    );
    disposition =
      'attachment; filename="context-conversation-stream-1-20261226-redacted.json"';
    assert.equal(
      await downloadCaptureExport("conversation", "stream-1", { redacted: true }),
      "context-conversation-stream-1-20261226-redacted.json",
    );

    assert.deepEqual(
      calls.map((call) => call.url),
      [
        "/api/v1/diagnostics/context/streams/conversation/stream-1/export?redacted=true",
        "/api/v1/diagnostics/context/streams/conversation/stream-1/export?redacted=false",
        "/api/v1/diagnostics/context/streams/conversation/stream-1/export?redacted=false",
        "/api/v1/diagnostics/context/streams/conversation/stream-1/export?redacted=true",
      ],
    );
    for (const call of calls) {
      assert.equal(call.init?.cache, "no-store");
      assert.equal(
        (call.init?.headers as Record<string, string> | undefined)?.["X-CSRF-Token"],
        "synthetic-csrf",
      );
    }
    assert.equal(anchors.length, 4);
    assert.equal(anchors[0].download, "context-conversation-stream-1-redacted.json");
    assert.equal(anchors[1].download, "context-conversation-stream-1-raw.json");
    assert.ok(anchors.every((anchor) => anchor.clicked && anchor.removed));
    assert.deepEqual(revoked, [
      "blob:synthetic-1",
      "blob:synthetic-2",
      "blob:synthetic-3",
      "blob:synthetic-4",
    ]);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: Document }).document;
    } else {
      globalThis.document = originalDocument;
    }
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
  }
});

test("diagnostic readers request the context capture endpoints with no-store", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = {
    cookie: "__Host-pda-csrf=synthetic-csrf",
  } as Document;
  const calls: Array<{ url: string; init: RequestInit | undefined }> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    if (url.includes("/steps/step-1")) return jsonResponse(step());
    if (url.includes("/steps")) {
      return jsonResponse({
        stream: {
          kind: "conversation",
          stream_id: "stream-1",
          character: null,
          step_count: 1,
          first_captured_at: "2026-12-26T01:00:00Z",
          last_captured_at: "2026-12-26T01:00:01Z",
        },
        steps: [step()],
      });
    }
    return jsonResponse({
      items: [
        {
          kind: "conversation",
          stream_id: "stream-1",
          character: null,
          step_count: 1,
          first_captured_at: "2026-12-26T01:00:00Z",
          last_captured_at: "2026-12-26T01:00:01Z",
        },
      ],
      next_cursor: null,
    });
  }) as typeof fetch;
  try {
    const signal = new AbortController().signal;
    const streams = await readCaptureStreams(signal);
    assert.equal(streams.length, 1);
    const steps = await readCaptureSteps("conversation", "stream-1", signal);
    assert.equal(steps.steps[0].id, "step-1");
    const detail = await readCaptureStep("conversation", "stream-1", "step-1", signal);
    assert.equal(detail.id, "step-1");
    assert.deepEqual(
      calls.map((call) => call.url),
      [
        "/api/v1/diagnostics/context/streams?kind=conversation&limit=100",
        "/api/v1/diagnostics/context/streams/conversation/stream-1/steps",
        "/api/v1/diagnostics/context/streams/conversation/stream-1/steps/step-1",
      ],
    );
    for (const call of calls) {
      assert.equal(call.init?.cache, "no-store");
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

test("downloadCaptureExport preserves the unavailable reason on non-OK responses", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = {
    cookie: "__Host-pda-csrf=synthetic-csrf",
  } as Document;
  let payload: unknown = {
    code: "storage_unavailable",
    message: "진단 저장소를 사용할 수 없습니다.",
    trace_id: "trace-1",
    reason: "store_not_configured",
  };
  globalThis.fetch = (async () =>
    ({
      ok: false,
      status: 503,
      json: async () => payload,
    }) as Response) as typeof fetch;
  try {
    await assert.rejects(
      () => downloadCaptureExport("conversation", "stream-1"),
      (error: unknown) => {
        assert.ok(error instanceof ChatRequestError);
        assert.equal(error.status, 503);
        assert.equal(error.code, "storage_unavailable");
        assert.equal(error.message, "진단 저장소를 사용할 수 없습니다.");
        assert.equal(error.reason, "store_not_configured");
        return true;
      },
    );
    payload = { code: "request_error", message: "내보내기 실패" };
    await assert.rejects(
      () => downloadCaptureExport("conversation", "stream-1"),
      (error: unknown) => {
        assert.ok(error instanceof ChatRequestError);
        assert.equal(error.reason, null);
        return true;
      },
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

test("readCaptureStreams exposes the unavailable reason from chatRequest errors", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = {
    cookie: "__Host-pda-csrf=synthetic-csrf",
  } as Document;
  globalThis.fetch = (async () =>
    jsonResponse(
      {
        code: "storage_unavailable",
        message: "진단 저장소를 사용할 수 없습니다.",
        trace_id: "trace-1",
        reason: "database_unavailable",
      },
      503,
    )) as typeof fetch;
  try {
    await assert.rejects(
      () => readCaptureStreams(new AbortController().signal),
      (error: unknown) => {
        assert.ok(error instanceof ChatRequestError);
        assert.equal(error.status, 503);
        assert.equal(error.code, "storage_unavailable");
        assert.equal(error.reason, "database_unavailable");
        return true;
      },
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
