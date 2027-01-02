import assert from "node:assert/strict";
import test from "node:test";
import {
  ProviderRequestError,
  providerApiFetch,
  setProviderReauthHandler,
} from "../src/providersApi.ts";

type RecordedCall = {
  url: string;
  init: RequestInit;
  headers: Headers;
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function withFetchStub<T>(
  handler: (call: RecordedCall) => Response | Promise<Response>,
  run: (calls: RecordedCall[], setCookie: (value: string) => void) => Promise<T>,
): Promise<T> {
  const originalFetch = globalThis.fetch;
  const originalDocument = (globalThis as { document?: unknown }).document;
  const calls: RecordedCall[] = [];
  let cookie = "__Host-pda-csrf=test-csrf";
  const setCookie = (value: string) => {
    cookie = value;
  };
  (globalThis as { document?: unknown }).document = {
    get cookie() {
      return cookie;
    },
  };
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : input.url;
    const call: RecordedCall = {
      url,
      init: init ?? {},
      headers: new Headers(init?.headers),
    };
    calls.push(call);
    return handler(call);
  }) as typeof fetch;
  try {
    return await run(calls, setCookie);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalDocument === undefined) {
      delete (globalThis as { document?: unknown }).document;
    } else {
      (globalThis as { document?: unknown }).document = originalDocument;
    }
  }
}

test("providerApiFetch runs Passkey re-auth once on step_up_required and retries the slot release with the rotated CSRF token", async () => {
  let stepUpCalls = 0;
  let releaseAttempts = 0;
  await withFetchStub(
    (call) => {
      const method = (call.init.method ?? "GET").toUpperCase();
      if (
        call.url === "/api/v1/providers/provider-1/slot/release" &&
        method === "POST"
      ) {
        releaseAttempts += 1;
        if (releaseAttempts === 1) {
          return jsonResponse(
            { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
            403,
          );
        }
        return jsonResponse({ provider_id: "provider-1", owner_epoch: 2 });
      }
      return jsonResponse({ code: "not_found", message: "missing" }, 404);
    },
    async (calls, setCookie) => {
      setProviderReauthHandler(async () => {
        stepUpCalls += 1;
        setCookie(`__Host-pda-csrf=csrf-new-${stepUpCalls}`);
      });
      try {
        const result = await providerApiFetch<{ provider_id: string; owner_epoch: number }>(
          "/provider-1/slot/release",
          {
            method: "POST",
            body: JSON.stringify({
              request_id: "req-1",
              expected_epoch: 1,
              reason: "운영자 해제",
            }),
          },
        );
        assert.deepEqual(result, { provider_id: "provider-1", owner_epoch: 2 });
        assert.equal(stepUpCalls, 1);
        assert.equal(releaseAttempts, 2);
        assert.deepEqual(
          calls.map((call) => `${(call.init.method ?? "GET").toUpperCase()} ${call.url}`),
          [
            "POST /api/v1/providers/provider-1/slot/release",
            "POST /api/v1/providers/provider-1/slot/release",
          ],
        );
        assert.equal(calls[0].headers.get("X-CSRF-Token"), "test-csrf");
        assert.equal(calls[1].headers.get("X-CSRF-Token"), "csrf-new-1");
        assert.deepEqual(JSON.parse(String(calls[1].init.body)), {
          request_id: "req-1",
          expected_epoch: 1,
          reason: "운영자 해제",
        });
      } finally {
        setProviderReauthHandler(null);
      }
    },
  );
});

test("providerApiFetch surfaces a persistent step_up_required after one retry without looping", async () => {
  let stepUpCalls = 0;
  let releaseAttempts = 0;
  await withFetchStub(
    (call) => {
      const method = (call.init.method ?? "GET").toUpperCase();
      if (
        call.url === "/api/v1/providers/provider-1/slot/release" &&
        method === "POST"
      ) {
        releaseAttempts += 1;
        return jsonResponse(
          { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
          403,
        );
      }
      return jsonResponse({ code: "not_found", message: "missing" }, 404);
    },
    async (calls, setCookie) => {
      setProviderReauthHandler(async () => {
        stepUpCalls += 1;
        setCookie(`__Host-pda-csrf=csrf-new-${stepUpCalls}`);
      });
      try {
        await assert.rejects(
          providerApiFetch("/provider-1/slot/release", {
            method: "POST",
            body: JSON.stringify({
              request_id: "req-1",
              expected_epoch: 1,
              reason: "운영자 해제",
            }),
          }),
          (error: unknown) => {
            assert.ok(error instanceof ProviderRequestError);
            assert.equal(error.code, "step_up_required");
            assert.equal(error.status, 403);
            assert.equal(
              error.message,
              "본인 확인이 필요합니다. Passkey로 다시 확인해 주세요.",
            );
            return true;
          },
        );
        assert.equal(stepUpCalls, 1);
        assert.equal(releaseAttempts, 2);
        assert.equal(
          calls.filter(
            (call) => call.url === "/api/v1/providers/provider-1/slot/release",
          ).length,
          2,
        );
      } finally {
        setProviderReauthHandler(null);
      }
    },
  );
});

test("providerApiFetch does not run step-up for GET requests returning step_up_required", async () => {
  let stepUpCalls = 0;
  await withFetchStub(
    (call) => {
      if (call.url === "/api/v1/providers/provider-1/slot") {
        return jsonResponse(
          { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
          403,
        );
      }
      return jsonResponse({ code: "not_found", message: "missing" }, 404);
    },
    async (calls, setCookie) => {
      setProviderReauthHandler(async () => {
        stepUpCalls += 1;
        setCookie(`__Host-pda-csrf=csrf-new-${stepUpCalls}`);
      });
      try {
        await assert.rejects(
          providerApiFetch("/provider-1/slot"),
          (error: unknown) => {
            assert.ok(error instanceof ProviderRequestError);
            assert.equal(error.code, "step_up_required");
            assert.equal(error.status, 403);
            return true;
          },
        );
        assert.equal(stepUpCalls, 0);
        assert.deepEqual(
          calls.map((call) => `${(call.init.method ?? "GET").toUpperCase()} ${call.url}`),
          ["GET /api/v1/providers/provider-1/slot"],
        );
      } finally {
        setProviderReauthHandler(null);
      }
    },
  );
});
