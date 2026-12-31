import assert from "node:assert/strict";
import path from "node:path";
import test, { after } from "node:test";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

type Call = {
  url: string;
  method: string;
  headers: Headers;
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

type Harness = {
  calls: Call[];
  setCookie: (value: string) => void;
  restore: () => void;
};

function installHarness(
  handler: (call: Call, callIndex: number) => Response | Promise<Response>,
): Harness {
  const originalFetch = globalThis.fetch;
  const originalDocument = (globalThis as { document?: unknown }).document;
  const originalWindow = (globalThis as { window?: unknown }).window;
  const navigatorDescriptor = Object.getOwnPropertyDescriptor(
    globalThis,
    "navigator",
  );
  const credentialsStub = {
    get: async () => ({
      toJSON: () => ({ id: "credential-1", type: "public-key" }),
    }),
  };
  let cookie = "__Host-pda-csrf=csrf-old";
  const calls: Call[] = [];

  (globalThis as { document?: unknown }).document = {
    get cookie() {
      return cookie;
    },
  };
  (globalThis as { window?: unknown }).window = {
    PublicKeyCredential: function PublicKeyCredential() {},
  };
  const existingNavigator = (globalThis as {
    navigator?: { credentials?: unknown };
  }).navigator;
  let patchedNavigator = false;
  if (existingNavigator && Object.isExtensible(existingNavigator)) {
    existingNavigator.credentials = credentialsStub;
    patchedNavigator = true;
  } else {
    Object.defineProperty(globalThis, "navigator", {
      configurable: true,
      value: { credentials: credentialsStub },
    });
  }
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : input.url;
    const call: Call = {
      url,
      method: (init?.method ?? "GET").toUpperCase(),
      headers: new Headers(init?.headers),
    };
    calls.push(call);
    return handler(call, calls.length - 1);
  }) as typeof fetch;

  return {
    calls,
    setCookie(value: string) {
      cookie = value;
    },
    restore() {
      globalThis.fetch = originalFetch;
      if (originalDocument === undefined) {
        delete (globalThis as { document?: unknown }).document;
      } else {
        (globalThis as { document?: unknown }).document = originalDocument;
      }
      if (originalWindow === undefined) {
        delete (globalThis as { window?: unknown }).window;
      } else {
        (globalThis as { window?: unknown }).window = originalWindow;
      }
      if (patchedNavigator && existingNavigator) {
        delete (existingNavigator as { credentials?: unknown }).credentials;
      } else if (navigatorDescriptor === undefined) {
        delete (globalThis as { navigator?: unknown }).navigator;
      } else {
        Object.defineProperty(globalThis, "navigator", navigatorDescriptor);
      }
    },
  };
}

test("integrationApiFetch runs Passkey re-auth once on step_up_required and retries with the rotated CSRF token", async () => {
  const integrationsApi = await vite.ssrLoadModule("/src/integrationsApi.ts");
  const deviceKey = await vite.ssrLoadModule("/src/deviceKey.ts");
  deviceKey.setActiveDeviceBinding(null);

  let refreshCalls = 0;
  const harness = installHarness((call) => {
    if (call.url === "/api/v1/integrations/abc/refresh") {
      refreshCalls += 1;
      if (refreshCalls === 1) {
        return jsonResponse(
          {
            code: "step_up_required",
            message: "최근 사용자 검증이 필요합니다.",
          },
          403,
        );
      }
      return jsonResponse({ id: "abc" });
    }
    if (call.url === "/api/v1/auth/reauth-options") {
      return jsonResponse({ publicKey: { challenge: "AAAA" } });
    }
    if (call.url === "/api/v1/auth/complete") {
      harness.setCookie("__Host-pda-csrf=csrf-new");
      return jsonResponse({ ok: true });
    }
    throw new Error(`unexpected url ${call.url}`);
  });

  try {
    const result = await integrationsApi.integrationApiFetch("/abc/refresh", {
      method: "POST",
    });
    assert.deepEqual(result, { id: "abc" });
    assert.deepEqual(
      harness.calls.map((call) => `${call.method} ${call.url}`),
      [
        "POST /api/v1/integrations/abc/refresh",
        "POST /api/v1/auth/reauth-options",
        "POST /api/v1/auth/complete",
        "POST /api/v1/integrations/abc/refresh",
      ],
    );
    assert.equal(harness.calls[0].headers.get("X-CSRF-Token"), "csrf-old");
    assert.equal(harness.calls[3].headers.get("X-CSRF-Token"), "csrf-new");
  } finally {
    harness.restore();
  }
});

test("integrationApiFetch surfaces a persistent step_up_required after one retry", async () => {
  const integrationsApi = await vite.ssrLoadModule("/src/integrationsApi.ts");
  const deviceKey = await vite.ssrLoadModule("/src/deviceKey.ts");
  deviceKey.setActiveDeviceBinding(null);

  const harness = installHarness((call) => {
    if (call.url === "/api/v1/integrations/abc/refresh") {
      return jsonResponse(
        { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
        403,
      );
    }
    if (call.url === "/api/v1/auth/reauth-options") {
      return jsonResponse({ publicKey: { challenge: "AAAA" } });
    }
    if (call.url === "/api/v1/auth/complete") {
      return jsonResponse({ ok: true });
    }
    throw new Error(`unexpected url ${call.url}`);
  });

  try {
    await assert.rejects(
      integrationsApi.integrationApiFetch("/abc/refresh", { method: "POST" }),
      (failure: unknown) => {
        assert.ok(failure instanceof Error);
        assert.equal((failure as { code?: unknown }).code, "step_up_required");
        assert.equal((failure as { status?: unknown }).status, 403);
        return true;
      },
    );
    assert.equal(
      harness.calls.filter(
        (call) => call.url === "/api/v1/integrations/abc/refresh",
      ).length,
      2,
    );
    assert.equal(
      harness.calls.filter(
        (call) => call.url === "/api/v1/auth/reauth-options",
      ).length,
      1,
    );
  } finally {
    harness.restore();
  }
});
