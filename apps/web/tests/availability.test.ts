import assert from "node:assert/strict";
import test from "node:test";
import {
  availabilityRows,
  hasExternalLimit,
  offlineAvailabilityRows,
  readAvailability,
} from "../src/availability.ts";
import type { Availability } from "../src/availability.ts";

function availability(overrides: Partial<Availability> = {}): Availability {
  return {
    external: {
      ai: "available",
      push: "available",
      idp: "available",
      mcp: "available",
      remote_access: "available",
    },
    local: {
      checks: "available",
      alert: "available",
      journal: "available",
    },
    auth: "valid",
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

const CAUSE_TERMS = ["인터넷", "ISP", "호스트", "서버 장애", "네트워크 단절", "원인"] as const;

test("availabilityRows maps all external, local and auth items to ordered labels and statuses", () => {
  const rows = availabilityRows({
    external: {
      ai: "available",
      push: "unavailable",
      idp: "unknown",
      mcp: "unconfigured",
      remote_access: "available",
    },
    local: {
      checks: "available",
      alert: "unavailable",
      journal: "available",
    },
    auth: "valid",
  });

  assert.deepEqual(rows, [
    { key: "external.ai", label: "외부 AI", status: "사용 가능", tone: "ok" },
    { key: "external.push", label: "Push", status: "사용 불가", tone: "warn" },
    { key: "external.idp", label: "IdP", status: "확인 불가", tone: "muted" },
    { key: "external.mcp", label: "MCP", status: "미설정", tone: "muted" },
    { key: "external.remote_access", label: "원격 접속", status: "사용 가능", tone: "ok" },
    { key: "local.checks", label: "로컬 검사", status: "사용 가능", tone: "ok" },
    { key: "local.alert", label: "로컬 알림", status: "사용 불가", tone: "warn" },
    { key: "local.journal", label: "저널", status: "사용 가능", tone: "ok" },
    { key: "auth", label: "기존 인증", status: "유지", tone: "ok" },
  ]);
});

test("offlineAvailabilityRows keeps local capabilities and auth status without asserting a cause", () => {
  const last = availability({
    local: { checks: "available", alert: "unavailable", journal: "available" },
  });
  const rows = offlineAvailabilityRows(last);

  assert.deepEqual(
    rows.map((item) => [item.label, item.status]),
    [
      ["외부 AI", "사용 불가"],
      ["Push", "사용 불가"],
      ["IdP", "사용 불가"],
      ["MCP", "사용 불가"],
      ["원격 접속", "확인 불가"],
      ["로컬 검사", "사용 가능"],
      ["로컬 알림", "사용 불가"],
      ["저널", "사용 가능"],
      ["기존 인증", "유지"],
    ],
  );

  const withoutLast = offlineAvailabilityRows(null);
  assert.deepEqual(
    withoutLast.slice(5, 8).map((item) => item.status),
    ["확인 불가", "확인 불가", "확인 불가"],
  );
  assert.equal(withoutLast[8].label, "기존 인증");
  assert.equal(withoutLast[8].status, "유지");

  const text = JSON.stringify({ rows, withoutLast });
  for (const term of CAUSE_TERMS) {
    assert.ok(!text.includes(term), `offline rows must not assert cause "${term}": ${text}`);
  }
});

test("hasExternalLimit returns true only when an external service is unavailable", () => {
  assert.equal(hasExternalLimit(null), false);
  assert.equal(hasExternalLimit(availability()), false);
  assert.equal(
    hasExternalLimit(
      availability({
        external: {
          ai: "unknown",
          push: "unconfigured",
          idp: "available",
          mcp: "available",
          remote_access: "available",
        },
      }),
    ),
    false,
  );
  assert.equal(
    hasExternalLimit(
      availability({
        local: { checks: "unavailable", alert: "available", journal: "available" },
      }),
    ),
    false,
  );
  assert.equal(
    hasExternalLimit(
      availability({
        external: {
          ai: "unavailable",
          push: "available",
          idp: "available",
          mcp: "available",
          remote_access: "available",
        },
      }),
    ),
    true,
  );
  assert.equal(
    hasExternalLimit(
      availability({
        external: {
          ai: "available",
          push: "available",
          idp: "available",
          mcp: "available",
          remote_access: "unavailable",
        },
      }),
    ),
    true,
  );
});

test("readAvailability requests /api/v1/ops/availability with no-store", async () => {
  const originalFetch = globalThis.fetch;
  const originalDocument = globalThis.document;
  globalThis.document = {
    cookie: "__Host-pda-csrf=synthetic-csrf",
  } as Document;
  const calls: Array<{ url: string; init: RequestInit | undefined }> = [];
  const payload = availability({
    external: {
      ai: "unavailable",
      push: "available",
      idp: "unknown",
      mcp: "unconfigured",
      remote_access: "available",
    },
  });
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    calls.push({ url, init });
    return jsonResponse(payload);
  }) as typeof fetch;

  try {
    const controller = new AbortController();
    const result = await readAvailability(controller.signal);
    assert.deepEqual(result, payload);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "/api/v1/ops/availability");
    assert.equal(calls[0].init?.cache, "no-store");
    assert.ok(calls[0].init?.signal instanceof AbortSignal);
    assert.equal(
      new Headers(calls[0].init?.headers).get("X-CSRF-Token"),
      "synthetic-csrf",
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
