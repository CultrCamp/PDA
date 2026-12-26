import assert from "node:assert/strict";
import test from "node:test";
import {
  JOB_STATE_LABELS,
  JobRequestError,
  jobStateLabel,
  readJob,
  readJobs,
} from "../src/jobs.ts";
import type { JobView } from "../src/jobs.ts";

function job(overrides: Partial<JobView> = {}): JobView {
  return {
    id: "job-1",
    kind: "agent.turn",
    state: "queued",
    priority: "P1",
    attempts: 0,
    lease_epoch: 0,
    created_at: "2026-12-26T00:00:00Z",
    updated_at: "2026-12-26T00:00:00Z",
    next_attempt_at: null,
    paused_reason: null,
    cancel_reason: null,
    last_error_code: null,
    budget: null,
    usage: { tokens: 0, time_ms: 0, cost_micros: 0, calls: 0 },
    version: 1,
    ...overrides,
  };
}

function withFetch<T>(
  handler: (input: string, init: RequestInit | undefined) => Promise<T> | T,
  run: (calls: Array<{ input: string; init: RequestInit | undefined }>) => Promise<void>,
): Promise<void> {
  const original = globalThis.fetch;
  const calls: Array<{ input: string; init: RequestInit | undefined }> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ input: url, init });
    return handler(url, init);
  }) as typeof fetch;
  return run(calls).finally(() => {
    globalThis.fetch = original;
  });
}

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as Response;
}

test("JOB_STATE_LABELS maps every scheduler state to Korean label", () => {
  assert.deepEqual(JOB_STATE_LABELS, {
    queued: "대기",
    running: "진행 중",
    paused: "일시정지",
    retry_wait: "재시도 대기",
    cancel_pending: "취소 중",
    cancelled: "취소됨",
    succeeded: "완료",
    failed: "실패",
    dead_letter: "실패",
  });
  assert.equal(jobStateLabel("queued"), "대기");
  assert.equal(jobStateLabel("dead_letter"), "실패");
  assert.equal(jobStateLabel("unknown_state"), "unknown_state");
});

test("readJobs requests the jobs endpoint and returns items", async () => {
  const item = job();
  await withFetch(
    () => jsonResponse({ items: [item] }),
    async (calls) => {
      const items = await readJobs(new AbortController().signal);
      assert.deepEqual(items, [item]);
      assert.equal(calls.length, 1);
      assert.equal(calls[0].input, "/api/v1/jobs");
      assert.equal(calls[0].init?.cache, "no-store");
      assert.ok(calls[0].init?.signal instanceof AbortSignal);
      const headers = new Headers(calls[0].init?.headers);
      assert.ok(headers.has("X-CSRF-Token"));
    },
  );
});

test("readJobs returns an empty list when items is not an array", async () => {
  await withFetch(
    () => jsonResponse({ items: null }),
    async () => {
      assert.deepEqual(await readJobs(new AbortController().signal), []);
    },
  );
  await withFetch(
    () => jsonResponse({}),
    async () => {
      assert.deepEqual(await readJobs(new AbortController().signal), []);
    },
  );
});

test("readJob encodes the job id in the request path", async () => {
  const item = job({ id: "job/with space" });
  await withFetch(
    () => jsonResponse(item),
    async (calls) => {
      const result = await readJob("job/with space", new AbortController().signal);
      assert.deepEqual(result, item);
      assert.equal(calls[0].input, "/api/v1/jobs/job%2Fwith%20space");
    },
  );
});

test("readJobs surfaces HTTP errors with status and code", async () => {
  await withFetch(
    () => jsonResponse({ code: "storage_unavailable", message: "작업 저장소에 연결할 수 없습니다." }, 503),
    async () => {
      await assert.rejects(
        readJobs(new AbortController().signal),
        (error: unknown) => {
          assert.ok(error instanceof JobRequestError);
          assert.equal(error.status, 503);
          assert.equal(error.code, "storage_unavailable");
          assert.equal(error.message, "작업 저장소에 연결할 수 없습니다.");
          return true;
        },
      );
    },
  );
});

test("readJob surfaces 404 not found errors", async () => {
  await withFetch(
    () => jsonResponse({ code: "not_found", message: "요청한 항목을 찾을 수 없습니다." }, 404),
    async () => {
      await assert.rejects(readJob("missing", new AbortController().signal), (error: unknown) => {
        assert.ok(error instanceof JobRequestError);
        assert.equal(error.status, 404);
        return true;
      });
    },
  );
});
