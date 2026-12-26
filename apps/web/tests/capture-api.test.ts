import assert from "node:assert/strict";
import test from "node:test";
import {
  VISION_FRAME_TIMEOUT_MS,
  VisionRequestError,
  analyzeFrame,
  cancelCaptureSession,
  readVisionCapabilities,
  visionFailureMessage,
  type AnalyzeFrameInput,
  type FetchLike,
} from "../src/capture/api.ts";

Object.defineProperty(globalThis, "document", {
  configurable: true,
  value: { cookie: "__Host-pda-csrf=csrf-test-token" },
});

type Recorded = { url: string; init: RequestInit | undefined };

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function recordingFetch(
  handler: (url: string, init?: RequestInit) => Promise<Response>,
): { fetchImpl: FetchLike; calls: Recorded[] } {
  const calls: Recorded[] = [];
  const fetchImpl: FetchLike = async (input, init) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    return handler(url, init);
  };
  return { fetchImpl, calls };
}

test("readVisionCapabilities requests capabilities without caching", async () => {
  const { fetchImpl, calls } = recordingFetch(async () =>
    jsonResponse({ available: true, provider: "local" }),
  );
  const controller = new AbortController();
  const result = await readVisionCapabilities(fetchImpl, controller.signal);
  assert.deepEqual(result, { available: true, provider: "local" });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/api/v1/vision/capabilities");
  assert.equal(calls[0].init?.method, "GET");
  assert.equal(calls[0].init?.cache, "no-store");
  assert.equal(calls[0].init?.signal, controller.signal);
  assert.equal(new Headers(calls[0].init?.headers).get("X-CSRF-Token"), "csrf-test-token");
});

test("readVisionCapabilities reports unavailable on any failure", async () => {
  const failures: FetchLike[] = [
    async () => jsonResponse({ available: false }, 200),
    async () => jsonResponse({ detail: "down" }, 503),
    async () => {
      throw new Error("offline");
    },
    async () => new Response("not json", { status: 200 }),
    async () => jsonResponse({ available: "yes" }, 200),
  ];
  for (const fetchImpl of failures) {
    assert.deepEqual(await readVisionCapabilities(fetchImpl), { available: false });
  }
});

test("analyzeFrame posts a schema v1 payload once with CSRF and timeout signal", async () => {
  const originalTimeout = AbortSignal.timeout;
  let timeoutArgument: number | null = null;
  AbortSignal.timeout = (ms: number) => {
    timeoutArgument = ms;
    return originalTimeout.call(AbortSignal, ms);
  };
  try {
    const { fetchImpl, calls } = recordingFetch(async () =>
      jsonResponse({ schema_version: 1, summary: "desk and lamp" }),
    );
    const input: AnalyzeFrameInput = {
      schema_version: 1,
      capture_session_id: "session-1",
      frame_seq: 3,
      source: "screen",
      conversation_id: "conversation-1",
      turn_idempotency_key: "turn-key-1",
      mime: "image/webp",
      image_base64: "AQID",
    };
    const result = await analyzeFrame(input, fetchImpl);
    assert.deepEqual(result, { schema_version: 1, summary: "desk and lamp" });
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/api/v1/vision/frames");
    assert.equal(calls[0].init?.method, "POST");
    assert.equal(calls[0].init?.cache, "no-store");
    const headers = new Headers(calls[0].init?.headers);
    assert.equal(headers.get("Content-Type"), "application/json");
    assert.equal(headers.get("X-CSRF-Token"), "csrf-test-token");
    assert.equal(timeoutArgument, VISION_FRAME_TIMEOUT_MS);
    assert.equal(VISION_FRAME_TIMEOUT_MS, 12_000);
    assert.ok(calls[0].init?.signal instanceof AbortSignal);
    assert.equal(typeof calls[0].init?.body, "string");
    assert.deepEqual(JSON.parse(calls[0].init?.body as string), {
      schema_version: 1,
      capture_session_id: "session-1",
      frame_seq: 3,
      source: "screen",
      conversation_id: "conversation-1",
      turn_idempotency_key: "turn-key-1",
      mime: "image/webp",
      image_base64: "AQID",
    });
  } finally {
    AbortSignal.timeout = originalTimeout;
  }
});

test("analyzeFrame maps server failure codes to Korean fallback messages", async () => {
  const unavailable = recordingFetch(async () =>
    jsonResponse({ code: "vision_unavailable", message: "not configured" }, 503),
  );
  await assert.rejects(
    () =>
      analyzeFrame(
        {
          schema_version: 1,
          capture_session_id: "s",
          frame_seq: 1,
          source: "camera",
          conversation_id: "c",
          turn_idempotency_key: "t",
          mime: "image/webp",
          image_base64: "AQID",
        },
        unavailable.fetchImpl,
      ),
    (error: unknown) =>
      error instanceof VisionRequestError &&
      error.status === 503 &&
      error.code === "vision_unavailable" &&
      error.message === "Vision 미설정 · 텍스트만 전송",
  );
  assert.equal(unavailable.calls.length, 1);

  const generic = recordingFetch(async () =>
    jsonResponse({ code: "provider_error", message: "raw upstream detail" }, 502),
  );
  await assert.rejects(
    () =>
      analyzeFrame(
        {
          schema_version: 1,
          capture_session_id: "s",
          frame_seq: 1,
          source: "camera",
          conversation_id: "c",
          turn_idempotency_key: "t",
          mime: "image/webp",
          image_base64: "AQID",
        },
        generic.fetchImpl,
      ),
    (error: unknown) =>
      error instanceof VisionRequestError &&
      error.status === 502 &&
      error.code === "provider_error" &&
      error.message === "프레임 분석 실패 · 텍스트만 전송",
  );

  const nonJson = recordingFetch(async () => new Response("gateway", { status: 500 }));
  await assert.rejects(
    () =>
      analyzeFrame(
        {
          schema_version: 1,
          capture_session_id: "s",
          frame_seq: 1,
          source: "camera",
          conversation_id: "c",
          turn_idempotency_key: "t",
          mime: "image/webp",
          image_base64: "AQID",
        },
        nonJson.fetchImpl,
      ),
    (error: unknown) =>
      error instanceof VisionRequestError &&
      error.status === 500 &&
      error.code === "request_error" &&
      error.message === "프레임 분석 실패 · 텍스트만 전송",
  );
});

test("analyzeFrame maps network, timeout and external abort failures without retrying", async () => {
  const input: AnalyzeFrameInput = {
    schema_version: 1,
    capture_session_id: "s",
    frame_seq: 1,
    source: "camera",
    conversation_id: "c",
    turn_idempotency_key: "t",
    mime: "image/webp",
    image_base64: "AQID",
  };

  const offline = recordingFetch(async () => {
    throw new TypeError("fetch failed");
  });
  await assert.rejects(
    () => analyzeFrame(input, offline.fetchImpl),
    (error: unknown) =>
      error instanceof VisionRequestError &&
      error.status === 0 &&
      error.code === "network_error" &&
      error.message === "프레임 분석 실패 · 텍스트만 전송",
  );
  assert.equal(offline.calls.length, 1);

  const external = new AbortController();
  external.abort();
  const aborted = recordingFetch(async (_url, init) => {
    assert.equal(init?.signal?.aborted, true);
    throw new DOMException("aborted", "AbortError");
  });
  await assert.rejects(
    () => analyzeFrame(input, aborted.fetchImpl, external.signal),
    (error: unknown) =>
      error instanceof VisionRequestError &&
      error.code === "aborted" &&
      error.message === "프레임 분석 실패 · 텍스트만 전송",
  );

  const originalTimeout = AbortSignal.timeout;
  AbortSignal.timeout = () =>
    AbortSignal.abort(new DOMException("signal timed out", "TimeoutError"));
  try {
    const timedOut = recordingFetch(async (_url, init) => {
      assert.equal(init?.signal?.aborted, true);
      throw init?.signal?.reason;
    });
    await assert.rejects(
      () => analyzeFrame(input, timedOut.fetchImpl),
      (error: unknown) =>
        error instanceof VisionRequestError &&
        error.code === "timeout" &&
        error.message === "프레임 분석 실패 · 텍스트만 전송",
    );
    assert.equal(timedOut.calls.length, 1);
  } finally {
    AbortSignal.timeout = originalTimeout;
  }
});

test("cancelCaptureSession sends one best-effort keepalive DELETE with CSRF", async () => {
  const { fetchImpl, calls } = recordingFetch(async () => new Response(null, { status: 204 }));
  await cancelCaptureSession("session/with space", fetchImpl);
  assert.equal(calls.length, 1);
  assert.equal(
    calls[0].url,
    "/api/v1/vision/frames/sessions/session%2Fwith%20space",
  );
  assert.equal(calls[0].init?.method, "DELETE");
  assert.equal(calls[0].init?.keepalive, true);
  assert.equal(calls[0].init?.cache, "no-store");
  assert.equal(new Headers(calls[0].init?.headers).get("X-CSRF-Token"), "csrf-test-token");

  const failing = recordingFetch(async () => {
    throw new Error("offline");
  });
  await cancelCaptureSession("session-1", failing.fetchImpl);
  assert.equal(failing.calls.length, 1);

  const serverError = recordingFetch(async () => jsonResponse({ code: "error" }, 500));
  await cancelCaptureSession("session-1", serverError.fetchImpl);
  assert.equal(serverError.calls.length, 1);
});

test("visionFailureMessage maps known codes and defaults other failures", () => {
  assert.equal(visionFailureMessage("vision_unavailable"), "Vision 미설정 · 텍스트만 전송");
  assert.equal(visionFailureMessage("provider_error"), "프레임 분석 실패 · 텍스트만 전송");
  assert.equal(visionFailureMessage("timeout"), "프레임 분석 실패 · 텍스트만 전송");
  assert.equal(visionFailureMessage(null), "프레임 분석 실패 · 텍스트만 전송");
  assert.equal(visionFailureMessage(undefined), "프레임 분석 실패 · 텍스트만 전송");
});
