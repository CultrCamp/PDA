import assert from "node:assert/strict";
import test from "node:test";
import { emergencyBannerLabel, readEmergencyBanner } from "../src/emergency.ts";

type FetchCall = { url: string; init: RequestInit | undefined };

async function withFetch<T>(
  handler: (url: string, init: RequestInit | undefined) => Promise<Response>,
  run: (calls: FetchCall[]) => Promise<T>,
): Promise<T> {
  const originalFetch = globalThis.fetch;
  const calls: FetchCall[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    return handler(url, init);
  }) as typeof fetch;
  try {
    return await run(calls);
  } finally {
    globalThis.fetch = originalFetch;
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

test("emergencyBannerLabel maps banner states to minimal Korean labels", () => {
  assert.equal(emergencyBannerLabel("emergency"), "비상");
  assert.equal(emergencyBannerLabel("read_only"), "읽기 전용");
  assert.equal(emergencyBannerLabel(null), null);
});

test("readEmergencyBanner requests /health/ready with no-store and parses emergency", async () => {
  const controller = new AbortController();
  const banner = await withFetch(
    async () => jsonResponse({ emergency_banner: "emergency" }),
    async (calls) => {
      const result = await readEmergencyBanner(controller.signal);
      assert.equal(calls.length, 1);
      assert.equal(calls[0].url, "/health/ready");
      assert.equal(calls[0].init?.cache, "no-store");
      assert.equal(calls[0].init?.signal, controller.signal);
      return result;
    },
  );
  assert.equal(banner, "emergency");
});

test("readEmergencyBanner parses read_only, null, missing and unknown values safely", async () => {
  const cases: Array<[unknown, "emergency" | "read_only" | null]> = [
    [{ emergency_banner: "read_only" }, "read_only"],
    [{ emergency_banner: null }, null],
    [{ status: "ok" }, null],
    [{ emergency_banner: "unknown" }, null],
    [{ emergency_banner: 1 }, null],
    [null, null],
  ];
  for (const [payload, expected] of cases) {
    const result = await withFetch(
      async () => jsonResponse(payload),
      () => readEmergencyBanner(),
    );
    assert.equal(result, expected, `payload ${JSON.stringify(payload)}`);
  }
});

test("readEmergencyBanner parses the banner from a 503 readiness response", async () => {
  const result = await withFetch(
    async () =>
      jsonResponse(
        { status: "not_ready", mode: "degraded", emergency_banner: "emergency" },
        503,
      ),
    () => readEmergencyBanner(),
  );
  assert.equal(result, "emergency");
});

test("readEmergencyBanner rejects on transient fetch failures so callers keep the last banner", async () => {
  await withFetch(
    async () => {
      throw new Error("offline");
    },
    async () => {
      await assert.rejects(readEmergencyBanner(), /offline/);
    },
  );
});
