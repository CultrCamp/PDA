import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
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

async function load(modulePath: string) {
  return vite.ssrLoadModule(modulePath);
}

type Call = {
  url: string;
  method: string;
  body: Record<string, unknown>;
  headers: Headers;
};

function memoryStorage() {
  const entries = new Map<string, unknown>();
  return {
    entries,
    storage: {
      async get(key: string) {
        return entries.get(key);
      },
      async put(key: string, value: unknown) {
        entries.set(key, value);
      },
      async delete(key: string) {
        entries.delete(key);
      },
    },
  };
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function installFetchStub(
  handler: (call: Call) => Response | Promise<Response>,
): { calls: Call[]; restore: () => void } {
  const original = globalThis.fetch;
  const calls: Call[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : input.url;
    const method = (init?.method ?? "GET").toUpperCase();
    let body: Record<string, unknown> = {};
    if (typeof init?.body === "string" && init.body !== "") {
      try {
        body = JSON.parse(init.body) as Record<string, unknown>;
      } catch {
        body = {};
      }
    }
    const call: Call = {
      url,
      method,
      body,
      headers: new Headers(init?.headers),
    };
    calls.push(call);
    return handler(call);
  }) as typeof fetch;
  return {
    calls,
    restore() {
      globalThis.fetch = original;
    },
  };
}

function installDocumentCookie(cookie: string): () => void {
  const globalObject = globalThis as { document?: unknown };
  const original = globalObject.document;
  globalObject.document = { cookie };
  return () => {
    if (original === undefined) {
      delete globalObject.document;
    } else {
      globalObject.document = original;
    }
  };
}

function installBroadcastChannelStub(): {
  messages: Array<{ channel: string; message: unknown }>;
  deliver: (message: unknown) => void;
  restore: () => void;
} {
  const globalObject = globalThis as { BroadcastChannel?: unknown };
  const original = globalObject.BroadcastChannel;
  const messages: Array<{ channel: string; message: unknown }> = [];
  type MessageListener = (event: { data: unknown }) => void;
  const openChannels = new Set<FakeBroadcastChannel>();
  class FakeBroadcastChannel {
    readonly name: string;
    onmessage: MessageListener | null = null;
    private readonly listeners = new Set<MessageListener>();
    constructor(name: string) {
      this.name = name;
      openChannels.add(this);
    }
    postMessage(message: unknown): void {
      messages.push({ channel: this.name, message });
    }
    addEventListener(type: string, listener: MessageListener): void {
      if (type === "message") this.listeners.add(listener);
    }
    removeEventListener(type: string, listener: MessageListener): void {
      if (type === "message") this.listeners.delete(listener);
    }
    dispatch(message: unknown): void {
      const event = { data: message };
      for (const listener of Array.from(this.listeners)) listener(event);
      this.onmessage?.(event);
    }
    close(): void {
      this.listeners.clear();
      this.onmessage = null;
      openChannels.delete(this);
    }
  }
  globalObject.BroadcastChannel = FakeBroadcastChannel;
  return {
    messages,
    deliver(message: unknown) {
      for (const channel of Array.from(openChannels)) channel.dispatch(message);
    },
    restore() {
      openChannels.clear();
      if (original === undefined) {
        delete globalObject.BroadcastChannel;
      } else {
        globalObject.BroadcastChannel = original;
      }
    },
  };
}

function decodeSegment(segment: string): Uint8Array {
  const normalized = segment.replaceAll("-", "+").replaceAll("_", "/");
  const padded = normalized + "=".repeat((4 - (normalized.length % 4)) % 4);
  const raw = atob(padded);
  return Uint8Array.from(raw, (character) => character.charCodeAt(0));
}

function decodeJson(segment: string): Record<string, unknown> {
  return JSON.parse(new TextDecoder().decode(decodeSegment(segment))) as Record<
    string,
    unknown
  >;
}

function proofPayload(proof: string): Record<string, unknown> {
  const parts = proof.split(".");
  assert.equal(parts.length, 3);
  const payload = parts[1];
  assert.ok(payload);
  return decodeJson(payload);
}

async function verifyProof(
  proof: string,
  publicKeyJwk: { kty: "EC"; crv: "P-256"; x: string; y: string },
): Promise<{ header: Record<string, unknown>; payload: Record<string, unknown> }> {
  const parts = proof.split(".");
  assert.equal(parts.length, 3);
  const [headerB64, payloadB64, signatureB64] = parts;
  assert.ok(headerB64 && payloadB64 && signatureB64);
  const publicKey = await crypto.subtle.importKey(
    "jwk",
    publicKeyJwk,
    { name: "ECDSA", namedCurve: "P-256" },
    false,
    ["verify"],
  );
  const signingInput = new TextEncoder().encode(`${headerB64}.${payloadB64}`);
  const valid = await crypto.subtle.verify(
    { name: "ECDSA", hash: "SHA-256" },
    publicKey,
    decodeSegment(signatureB64),
    signingInput,
  );
  assert.equal(valid, true);
  return {
    header: decodeJson(headerB64),
    payload: decodeJson(payloadB64),
  };
}

test("AuthGate status sync mirrors Level 1 binding and clears Level 0, unauthenticated and revoked states", async () => {
  const { syncDeviceBindingFromStatus } = await load("/src/AuthGate.tsx");
  const deviceKey = await load("/src/deviceKey.ts");
  try {
    deviceKey.setActiveDeviceBinding(null);

    syncDeviceBindingFromStatus({
      mode: "enforce",
      authenticated: true,
      setup_pending: false,
      device_trusted: true,
      assurance_level: 1,
      step_up_required: false,
      device_key_state: "active",
      device_id: "device-1",
      session_id: "session-1",
    });
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-1",
      sessionId: "session-1",
    });

    // Level 0 login (new device) must clear any previous binding.
    syncDeviceBindingFromStatus({
      mode: "enforce",
      authenticated: true,
      setup_pending: false,
      device_trusted: false,
      assurance_level: 0,
      step_up_required: true,
      device_key_state: "none",
      device_id: null,
      session_id: "session-2",
    });
    assert.equal(deviceKey.getActiveDeviceBinding(), null);

    // Unauthenticated / logout clears the binding.
    deviceKey.setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    syncDeviceBindingFromStatus({
      mode: "enforce",
      authenticated: false,
      setup_pending: false,
    });
    assert.equal(deviceKey.getActiveDeviceBinding(), null);

    // Revoked device key clears the binding even if the session still claims Level 1.
    deviceKey.setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    syncDeviceBindingFromStatus({
      mode: "enforce",
      authenticated: true,
      setup_pending: false,
      device_trusted: false,
      assurance_level: 1,
      device_key_state: "revoked",
      device_id: "device-1",
      session_id: "session-1",
    });
    assert.equal(deviceKey.getActiveDeviceBinding(), null);

    // Missing identifiers never create a binding.
    deviceKey.setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    syncDeviceBindingFromStatus({
      mode: "enforce",
      authenticated: true,
      setup_pending: false,
      assurance_level: 1,
      device_id: "device-1",
      session_id: null,
    });
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
  } finally {
    deviceKey.setActiveDeviceBinding(null);
  }

  // No automatic registration or trust promotion exists in AuthGate.
  const source = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/AuthGate.tsx"),
    "utf8",
  );
  assert.match(source, /syncDeviceBindingFromStatus\(next\)/);
  assert.ok(!source.includes("registerTrustedDevice"), "AuthGate must not auto-register");
  assert.ok(!source.includes("generateDeviceKey"), "AuthGate must not auto-generate device keys");
});

test("registerTrustedDevice runs options, key generation, proof signing, registration and binds the active session", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage, entries } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);

  let stepUpCalls = 0;
  const fetchStub = installFetchStub((call) => {
    if (call.url === "/api/v1/auth/device-register-options") {
      return jsonResponse({
        challenge: "challenge-1",
        device_id: "device-new",
        expires_in: 120,
        session_id: "session-old",
      });
    }
    if (call.url === "/api/v1/auth/device-register") {
      return jsonResponse({
        ok: true,
        device_id: "device-new",
        session_id: "session-new",
        assurance_level: 1,
        device_trusted: true,
      });
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    const result = await authApi.registerTrustedDevice({
      name: "노트북",
      clientType: "web",
      stepUp: async () => {
        stepUpCalls += 1;
      },
    });

    assert.equal(stepUpCalls, 0);
    assert.deepEqual(result, {
      ok: true,
      device_id: "device-new",
      session_id: "session-new",
      assurance_level: 1,
      device_trusted: true,
    });
    assert.deepEqual(
      fetchStub.calls.map((call) => `${call.method} ${call.url}`),
      [
        "POST /api/v1/auth/device-register-options",
        "POST /api/v1/auth/device-register",
      ],
    );
    assert.deepEqual(fetchStub.calls[0].body, {});

    const registration = fetchStub.calls[1].body;
    assert.equal(registration.name, "노트북");
    assert.equal(registration.client_type, "web");
    assert.equal(registration.protection, "software_non_extractable");
    assert.equal(typeof registration.key_id, "string");
    assert.equal(typeof registration.proof, "string");
    const publicKeyJwk = registration.public_key_jwk as {
      kty: "EC";
      crv: "P-256";
      x: string;
      y: string;
      d?: string;
    };
    assert.equal(publicKeyJwk.kty, "EC");
    assert.equal(publicKeyJwk.crv, "P-256");
    assert.equal("d" in publicKeyJwk, false);
    assert.equal(typeof publicKeyJwk.x, "string");
    assert.equal(typeof publicKeyJwk.y, "string");

    const stored = entries.get(deviceKey.DEVICE_KEY_RECORD_KEY) as {
      keyId: string;
      deviceId: string;
      privateKey: CryptoKey;
      publicKeyJwk: unknown;
    };
    assert.ok(stored);
    assert.equal(stored.deviceId, "device-new");
    assert.equal(stored.keyId, registration.key_id);
    assert.equal(stored.privateKey.extractable, false);
    assert.deepEqual(stored.publicKeyJwk, publicKeyJwk);

    const proof = registration.proof as string;
    const verified = await verifyProof(proof, publicKeyJwk);
    assert.equal(verified.header.kid, stored.keyId);
    assert.equal(verified.payload.aud, "https://assistant.example.test");
    assert.equal(verified.payload.htm, "POST");
    assert.equal(verified.payload.htu, "https://assistant.example.test/api/v1/auth/device-register");
    assert.equal(verified.payload.did, "device-new");
    assert.equal(verified.payload.sid, "session-old");
    assert.equal(verified.payload.ch, "challenge-1");

    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-new",
      sessionId: "session-new",
    });
  } finally {
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
    fetchStub.restore();
  }
});

test("registerTrustedDevice retries at most once after step_up_required", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);

  let optionsCalls = 0;
  let stepUpCalls = 0;
  const fetchStub = installFetchStub((call) => {
    if (call.url === "/api/v1/auth/device-register-options") {
      optionsCalls += 1;
      if (optionsCalls === 1) {
        return jsonResponse(
          { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
          403,
        );
      }
      return jsonResponse({
        challenge: "challenge-2",
        device_id: "device-new",
        session_id: "session-old",
      });
    }
    if (call.url === "/api/v1/auth/device-register") {
      return jsonResponse({
        ok: true,
        device_id: "device-new",
        session_id: "session-new",
        assurance_level: 1,
        device_trusted: true,
      });
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    const result = await authApi.registerTrustedDevice({
      stepUp: async () => {
        stepUpCalls += 1;
      },
    });
    assert.equal(result.device_id, "device-new");
    assert.equal(stepUpCalls, 1);
    assert.equal(fetchStub.calls.length, 3);
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-new",
      sessionId: "session-new",
    });
  } finally {
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
    fetchStub.restore();
  }

  // A persistent step_up_required is surfaced after one retry, never looped.
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  let retryStepUps = 0;
  const rejectingFetch = installFetchStub(() =>
    jsonResponse(
      { code: "step_up_required", message: "최근 사용자 검증이 필요합니다." },
      403,
    ),
  );
  try {
    await assert.rejects(
      authApi.registerTrustedDevice({
        stepUp: async () => {
          retryStepUps += 1;
        },
      }),
      (failure: unknown) => {
        assert.ok(failure instanceof authApi.RequestError);
        assert.equal(failure.code, "step_up_required");
        assert.equal(failure.status, 403);
        return true;
      },
    );
    assert.equal(retryStepUps, 1);
    assert.equal(rejectingFetch.calls.length, 2);
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
  } finally {
    deviceKey.configureDeviceKeyEnvironment(null);
    rejectingFetch.restore();
  }
});

test("unsupported browser environment rejects registration without any request", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  deviceKey.configureDeviceKeyEnvironment({ crypto: {} as Crypto });
  deviceKey.setActiveDeviceBinding(null);
  const fetchStub = installFetchStub(() => {
    throw new Error("registration must not call the server when unsupported");
  });
  try {
    assert.equal(deviceKey.isDeviceKeySupported(), false);
    await assert.rejects(
      authApi.registerTrustedDevice({ stepUp: async () => {} }),
      (failure: unknown) => {
        assert.ok(failure instanceof authApi.DeviceRegistrationError);
        assert.equal(failure.code, "unsupported");
        assert.equal(failure.message, authApi.deviceTrustErrorMessage("unsupported"));
        return true;
      },
    );
    assert.equal(fetchStub.calls.length, 0);
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
  } finally {
    deviceKey.configureDeviceKeyEnvironment(null);
    fetchStub.restore();
  }
});

test("distinct error codes map to distinct user-facing recovery messages", async () => {
  const authApi = await load("/src/authApi.ts");
  assert.equal(authApi.deviceTrustErrorKind("device_proof_required"), "device_proof");
  assert.equal(authApi.deviceTrustErrorKind("device_proof_invalid"), "device_proof");
  assert.equal(authApi.deviceTrustErrorKind("step_up_required"), "step_up");
  assert.equal(authApi.deviceTrustErrorKind("device_trust_expired"), "trust_expired");
  assert.equal(authApi.deviceTrustErrorKind("device_revoked"), "revoked");
  assert.equal(authApi.deviceTrustErrorKind("unsupported"), "unsupported");
  assert.equal(authApi.deviceTrustErrorKind("missing"), "missing");
  assert.equal(authApi.deviceTrustErrorKind("something_else"), null);

  const messages = [
    "device_proof_required",
    "step_up_required",
    "device_trust_expired",
    "device_revoked",
    "unsupported",
  ].map((code) => authApi.deviceTrustErrorMessage(code));
  for (const message of messages) {
    assert.equal(typeof message, "string");
    assert.ok((message as string).length > 0);
  }
  assert.equal(new Set(messages).size, messages.length);
  assert.equal(
    authApi.deviceTrustErrorMessage("device_proof_required"),
    authApi.deviceTrustErrorMessage("device_proof_invalid"),
  );
  assert.notEqual(
    authApi.deviceTrustErrorMessage("missing"),
    authApi.deviceTrustErrorMessage("device_proof_required"),
  );
  assert.equal(
    authApi.deviceTrustErrorMessage("missing"),
    "기기 키를 찾을 수 없습니다. 다시 로그인해 주세요.",
  );
  assert.equal(
    authApi.deviceTrustErrorMessage("device_trust_expired"),
    "기기 신뢰가 만료되었습니다. 다시 로그인한 뒤 이 기기를 신뢰 등록해 주세요.",
  );
  assert.equal(authApi.deviceTrustErrorMessage("unknown"), null);
  assert.equal(
    authApi.authErrorCode(new authApi.RequestError("x", 403, "step_up_required")),
    "step_up_required",
  );
});

test("device_proof_required with a missing local key clears the binding and notifies recovery listeners", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding({
    deviceId: "device-1",
    sessionId: "session-1",
  });
  const issues: string[] = [];
  const unsubscribe = authApi.onDeviceAuthIssue((kind: string) => {
    issues.push(kind);
  });
  const fetchStub = installFetchStub(() =>
    jsonResponse(
      { code: "device_proof_required", message: "디바이스 증명이 필요합니다." },
      401,
    ),
  );
  try {
    await assert.rejects(
      authApi.command("sessions"),
      (failure: unknown) => {
        assert.ok(failure instanceof authApi.RequestError);
        assert.equal(failure.code, "device_proof_required");
        assert.equal(failure.status, 401);
        return true;
      },
    );
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
    assert.deepEqual(issues, ["missing"]);
  } finally {
    unsubscribe();
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
    fetchStub.restore();
  }
});

test("failed device registration does not overwrite the existing stored device key", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage, entries } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  const existing = await deviceKey.generateDeviceKey({ deviceId: "device-old" });
  const fetchStub = installFetchStub((call) => {
    if (call.url === "/api/v1/auth/device-register-options") {
      return jsonResponse({
        challenge: "challenge-1",
        device_id: "device-new",
        session_id: "session-old",
      });
    }
    if (call.url === "/api/v1/auth/device-register") {
      return jsonResponse(
        { code: "device_conflict", message: "이미 등록된 기기입니다." },
        409,
      );
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    await assert.rejects(
      authApi.registerTrustedDevice({ stepUp: async () => {} }),
      (failure: unknown) => {
        assert.ok(failure instanceof authApi.RequestError);
        assert.equal(failure.status, 409);
        assert.equal(failure.code, "device_conflict");
        return true;
      },
    );
    const stored = entries.get(deviceKey.DEVICE_KEY_RECORD_KEY) as typeof existing;
    assert.equal(stored, existing);
    assert.equal(stored.deviceId, "device-old");
    assert.equal(stored.keyId, existing.keyId);
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
  } finally {
    deviceKey.configureDeviceKeyEnvironment(null);
    fetchStub.restore();
  }
});

test("RequestError preserves the server error code and revocation/logout clear the active binding", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  deviceKey.setActiveDeviceBinding(null);

  let fetchStub = installFetchStub(() =>
    jsonResponse(
      { code: "device_revoked", message: "폐기된 디바이스입니다." },
      401,
    ),
  );
  try {
    deviceKey.setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    await assert.rejects(
      authApi.command("sessions"),
      (failure: unknown) => {
        assert.ok(failure instanceof authApi.RequestError);
        assert.equal(failure.code, "device_revoked");
        assert.equal(failure.errorCode, "device_revoked");
        assert.equal(failure.status, 401);
        assert.equal(failure.message, "폐기된 디바이스입니다.");
        return true;
      },
    );
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
  } finally {
    fetchStub.restore();
  }

  fetchStub = installFetchStub(() => jsonResponse({ ok: true }));
  try {
    deviceKey.setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    await authApi.command("revoke-session", { id: "other-session" });
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-1",
      sessionId: "session-1",
    });
    await authApi.command("revoke-session", { id: "session-1" });
    assert.equal(deviceKey.getActiveDeviceBinding(), null);

    deviceKey.setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    await authApi.command("logout");
    assert.equal(deviceKey.getActiveDeviceBinding(), null);

    deviceKey.setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    await authApi.command("revoke-all");
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
  } finally {
    deviceKey.setActiveDeviceBinding(null);
    fetchStub.restore();
  }
});

const FORBIDDEN_DEVICE_TERMS = [
  "Device Proof",
  "device proof",
  "WebCrypto",
  "IndexedDB",
  "assurance",
  "Assurance",
  "Level 0",
  "Level 1",
  "Step-up",
  "step-up",
  "UV",
  "JWK",
  "ES256",
  "Challenge",
  "challenge",
  "Device Key",
  "device key",
  "ADR",
  "SRS",
] as const;

function assertNoForbiddenTerms(markup: string, label: string) {
  for (const term of FORBIDDEN_DEVICE_TERMS) {
    assert.ok(
      !markup.includes(term),
      `${label} must not render internal term "${term}": ${markup.slice(0, 400)}`,
    );
  }
}

function registrationButton(markup: string): string {
  const match = /<button[^>]*>이 기기 신뢰 등록<\/button>/.exec(markup);
  assert.ok(match, `registration button must render: ${markup.slice(0, 400)}`);
  return match[0];
}

test("SecuritySettings renders trusted, untrusted, unsupported and revoked device states with explicit registration", async () => {
  const { SecuritySettings } = await load("/src/SecuritySettings.tsx");
  const render = (props: Record<string, unknown>) =>
    renderToStaticMarkup(
      React.createElement(SecuritySettings, {
        onChanged: async () => {},
        ...props,
      }),
    );

  const trusted = render({
    deviceKeySupported: true,
    deviceStatus: {
      deviceTrusted: true,
      assuranceLevel: 1,
      stepUpRequired: false,
      deviceKeyState: "active",
      deviceId: "device-1",
      sessionId: "session-1",
    },
  });
  assertNoForbiddenTerms(trusted, "SecuritySettings(trusted)");
  assert.match(trusted, /신뢰된 기기/);
  assert.match(trusted, /보안 수준: 높음/);
  assert.match(trusted, /본인 확인: 완료/);
  assert.ok(registrationButton(trusted).includes("disabled"));

  const untrusted = render({
    deviceKeySupported: true,
    deviceStatus: {
      deviceTrusted: false,
      assuranceLevel: 0,
      stepUpRequired: true,
      deviceKeyState: "none",
      deviceId: null,
      sessionId: "session-2",
    },
  });
  assertNoForbiddenTerms(untrusted, "SecuritySettings(untrusted)");
  assert.match(untrusted, /임시 세션 \(미등록\)/);
  assert.match(untrusted, /보안 수준: 기본/);
  assert.match(untrusted, /본인 확인: 필요/);
  assert.ok(!registrationButton(untrusted).includes("disabled"));

  const unsupported = render({
    deviceKeySupported: false,
    deviceStatus: {
      deviceTrusted: false,
      assuranceLevel: 0,
      deviceKeyState: "missing",
    },
  });
  assertNoForbiddenTerms(unsupported, "SecuritySettings(unsupported)");
  assert.match(unsupported, /기기 키 미지원/);
  assert.match(unsupported, /이 브라우저에서는 기기 신뢰 등록을 사용할 수 없습니다/);
  assert.match(unsupported, /임시 세션으로 계속 사용할 수 있습니다/);
  assert.ok(registrationButton(unsupported).includes("disabled"));

  const revoked = render({
    deviceKeySupported: true,
    deviceStatus: {
      deviceTrusted: false,
      assuranceLevel: 1,
      deviceKeyState: "revoked",
    },
  });
  assertNoForbiddenTerms(revoked, "SecuritySettings(revoked)");
  assert.match(revoked, /기기 신뢰 해제됨/);
  assert.match(revoked, /다시 로그인해 주세요/);
  assert.ok(registrationButton(revoked).includes("disabled"));

  const missingKey = render({
    deviceKeySupported: true,
    deviceStatus: {
      deviceTrusted: false,
      assuranceLevel: 0,
      deviceKeyState: "missing",
    },
  });
  assertNoForbiddenTerms(missingKey, "SecuritySettings(missing)");
  assert.match(missingKey, /기기 키 없음/);
  assert.match(missingKey, /기기 키를 찾을 수 없습니다\. 다시 로그인해 주세요\./);
  assert.ok(registrationButton(missingKey).includes("disabled"));

  // A Level 0 session with a supported browser but no stored key may still register.
  const missingKeyLevelZero = render({
    deviceKeySupported: true,
    deviceStatus: {
      deviceTrusted: false,
      assuranceLevel: 0,
      deviceKeyState: "none",
    },
  });
  assertNoForbiddenTerms(missingKeyLevelZero, "SecuritySettings(level0)");
  assert.match(missingKeyLevelZero, /임시 세션 \(미등록\)/);
  assert.ok(!registrationButton(missingKeyLevelZero).includes("disabled"));
});

test("authenticatedFetch silently reissues an expired Level 1 session and retries the original request once", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  const record = await deviceKey.generateDeviceKey({ deviceId: "device-1" });
  deviceKey.setActiveDeviceBinding({
    deviceId: "device-1",
    sessionId: "session-old",
  });
  const restoreDocument = installDocumentCookie(
    "__Host-pda-csrf=csrf-reissue",
  );
  const broadcast = installBroadcastChannelStub();
  const issues: string[] = [];
  const unsubscribe = authApi.onDeviceAuthIssue((kind: string) => {
    issues.push(kind);
  });
  let originalCalls = 0;
  const fetchStub = installFetchStub(async (call) => {
    if (call.url === "/api/v1/items") {
      originalCalls += 1;
      if (originalCalls === 1) {
        return jsonResponse(
          { code: "session_idle_expired", message: "세션이 만료되었습니다." },
          401,
        );
      }
      assert.equal(call.method, "POST");
      assert.equal(call.headers.get("X-CSRF-Token"), "csrf-reissue");
      assert.equal(call.body.message, "hello");
      const proof = call.headers.get(authApi.DEVICE_PROOF_HEADER);
      assert.ok(proof);
      const verified = await verifyProof(proof, record.publicKeyJwk);
      assert.equal(verified.payload.sid, "session-new");
      assert.equal(verified.payload.did, "device-1");
      assert.equal(
        verified.payload.htu,
        "https://assistant.example.test/api/v1/items",
      );
      return jsonResponse({ ok: true });
    }
    if (call.url === "/api/v1/auth/device-proof-options") {
      assert.deepEqual(call.body, {
        device_id: "device-1",
        session_id: "session-old",
      });
      return jsonResponse({
        challenge: "challenge-reissue",
        device_id: "device-1",
        session_id: "session-old",
        expires_in: 120,
      });
    }
    if (call.url === "/api/v1/auth/device-proof/complete") {
      assert.equal(call.body.device_id, "device-1");
      assert.equal(call.body.session_id, "session-old");
      assert.equal(call.body.challenge, "challenge-reissue");
      const verified = await verifyProof(
        call.body.proof as string,
        record.publicKeyJwk,
      );
      assert.equal(verified.payload.sid, "session-old");
      assert.equal(verified.payload.did, "device-1");
      assert.equal(verified.payload.ch, "challenge-reissue");
      assert.equal(
        verified.payload.htu,
        "https://assistant.example.test/api/v1/auth/device-proof/complete",
      );
      return jsonResponse({
        ok: true,
        device_id: "device-1",
        session_id: "session-new",
        assurance_level: 1,
        device_trusted: true,
      });
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    const response = await authApi.authenticatedFetch("/api/v1/items", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: "hello" }),
    });
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { ok: true });
    assert.deepEqual(
      fetchStub.calls.map((call) => `${call.method} ${call.url}`),
      [
        "POST /api/v1/items",
        "POST /api/v1/auth/device-proof-options",
        "POST /api/v1/auth/device-proof/complete",
        "POST /api/v1/items",
      ],
    );
    assert.equal(originalCalls, 2);
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-1",
      sessionId: "session-new",
    });
    assert.deepEqual(issues, []);
    assert.deepEqual(
      broadcast.messages.map((entry) => entry.message),
      [
        {
          type: "session_reissued",
          sessionId: "session-new",
          deviceId: "device-1",
        },
      ],
    );
  } finally {
    unsubscribe();
    fetchStub.restore();
    broadcast.restore();
    restoreDocument();
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
  }
});

test("concurrent 401 session_expired requests share a single reissue attempt", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  await deviceKey.generateDeviceKey({ deviceId: "device-1" });
  deviceKey.setActiveDeviceBinding({
    deviceId: "device-1",
    sessionId: "session-old",
  });
  const restoreDocument = installDocumentCookie(
    "__Host-pda-csrf=csrf-concurrent",
  );
  const broadcast = installBroadcastChannelStub();
  let optionsCalls = 0;
  let completeCalls = 0;
  const originalCalls: Record<string, number> = {};
  const fetchStub = installFetchStub((call) => {
    if (call.url.startsWith("/api/v1/items/")) {
      originalCalls[call.url] = (originalCalls[call.url] ?? 0) + 1;
      if (originalCalls[call.url] === 1) {
        return jsonResponse(
          { code: "session_expired", message: "세션이 만료되었습니다." },
          401,
        );
      }
      const proof = call.headers.get(authApi.DEVICE_PROOF_HEADER);
      assert.ok(proof);
      assert.equal(proofPayload(proof).sid, "session-new");
      return jsonResponse({ ok: true, url: call.url });
    }
    if (call.url === "/api/v1/auth/device-proof-options") {
      optionsCalls += 1;
      return jsonResponse({
        challenge: "challenge-concurrent",
        device_id: "device-1",
        session_id: "session-old",
        expires_in: 120,
      });
    }
    if (call.url === "/api/v1/auth/device-proof/complete") {
      completeCalls += 1;
      return jsonResponse({
        ok: true,
        device_id: "device-1",
        session_id: "session-new",
        assurance_level: 1,
        device_trusted: true,
      });
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    const [first, second] = await Promise.all([
      authApi.authenticatedFetch("/api/v1/items/1", { cache: "no-store" }),
      authApi.authenticatedFetch("/api/v1/items/2", { cache: "no-store" }),
    ]);
    assert.equal(first.status, 200);
    assert.equal(second.status, 200);
    assert.equal(optionsCalls, 1);
    assert.equal(completeCalls, 1);
    assert.deepEqual(originalCalls, {
      "/api/v1/items/1": 2,
      "/api/v1/items/2": 2,
    });
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-1",
      sessionId: "session-new",
    });
  } finally {
    fetchStub.restore();
    broadcast.restore();
    restoreDocument();
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
  }
});

test("failed reissue clears the binding, emits the issue and never loops", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  await deviceKey.generateDeviceKey({ deviceId: "device-1" });
  deviceKey.setActiveDeviceBinding({
    deviceId: "device-1",
    sessionId: "session-old",
  });
  const broadcast = installBroadcastChannelStub();
  const issues: string[] = [];
  const unsubscribe = authApi.onDeviceAuthIssue((kind: string) => {
    issues.push(kind);
  });
  let optionsCalls = 0;
  let completeCalls = 0;
  let itemCalls = 0;
  const fetchStub = installFetchStub((call) => {
    if (call.url.startsWith("/api/v1/items/")) {
      itemCalls += 1;
      return jsonResponse(
        { code: "session_expired", message: "세션이 만료되었습니다." },
        401,
      );
    }
    if (call.url === "/api/v1/auth/device-proof-options") {
      optionsCalls += 1;
      return jsonResponse(
        { code: "device_revoked", message: "폐기된 디바이스입니다." },
        401,
      );
    }
    if (call.url === "/api/v1/auth/device-proof/complete") {
      completeCalls += 1;
      return jsonResponse({ ok: true }, 200);
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    const [first, second] = await Promise.all([
      authApi.authenticatedFetch("/api/v1/items/1", { cache: "no-store" }),
      authApi.authenticatedFetch("/api/v1/items/2", { cache: "no-store" }),
    ]);
    assert.equal(first.status, 401);
    assert.equal(second.status, 401);
    assert.equal(optionsCalls, 1);
    assert.equal(completeCalls, 0);
    assert.equal(itemCalls, 2);
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
    assert.deepEqual(issues, ["revoked"]);
    assert.deepEqual(
      broadcast.messages.map((entry) => entry.message),
      [
        {
          type: "session_revoked",
          sessionId: "session-old",
          deviceId: "device-1",
        },
      ],
    );
  } finally {
    unsubscribe();
    fetchStub.restore();
    broadcast.restore();
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
  }
});

test("rotateSessionToken sends Device Proof and CSRF and deduplicates concurrent calls", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  const record = await deviceKey.generateDeviceKey({ deviceId: "device-1" });
  deviceKey.setActiveDeviceBinding({
    deviceId: "device-1",
    sessionId: "session-1",
  });
  const restoreDocument = installDocumentCookie(
    "__Host-pda-csrf=csrf-rotate",
  );
  const broadcast = installBroadcastChannelStub();
  const fetchStub = installFetchStub(async (call) => {
    if (call.url === "/api/v1/auth/rotate") {
      assert.equal(call.method, "POST");
      assert.equal(call.headers.get("X-CSRF-Token"), "csrf-rotate");
      const proof = call.headers.get(authApi.DEVICE_PROOF_HEADER);
      assert.ok(proof);
      const verified = await verifyProof(proof, record.publicKeyJwk);
      assert.equal(verified.payload.sid, "session-1");
      assert.equal(verified.payload.did, "device-1");
      assert.equal(
        verified.payload.htu,
        "https://assistant.example.test/api/v1/auth/rotate",
      );
      return jsonResponse({ ok: true });
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    await Promise.all([
      authApi.rotateSessionToken(),
      authApi.rotateSessionToken(),
      authApi.rotateSessionToken(),
    ]);
    assert.equal(fetchStub.calls.length, 1);
    assert.deepEqual(fetchStub.calls[0].body, {});
    assert.deepEqual(
      broadcast.messages.map((entry) => entry.message),
      [
        {
          type: "session_rotated",
          sessionId: "session-1",
          deviceId: "device-1",
        },
      ],
    );
    const serialized = JSON.stringify(
      broadcast.messages.map((entry) => entry.message),
    );
    assert.ok(!serialized.includes("csrf-rotate"));
    assert.ok(!serialized.includes("proof"));
  } finally {
    fetchStub.restore();
    broadcast.restore();
    restoreDocument();
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
  }
});

test("startPeriodicSessionRotation is a no-op for Level 0 and rotates Level 1 sessions", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  const levelZeroFetch = installFetchStub(() => {
    throw new Error("Level 0 must not rotate");
  });
  try {
    const stop = authApi.startPeriodicSessionRotation(5);
    await new Promise((resolve) => setTimeout(resolve, 20));
    stop();
    assert.equal(levelZeroFetch.calls.length, 0);
  } finally {
    levelZeroFetch.restore();
  }

  await deviceKey.generateDeviceKey({ deviceId: "device-1" });
  deviceKey.setActiveDeviceBinding({
    deviceId: "device-1",
    sessionId: "session-1",
  });
  const restoreDocument = installDocumentCookie(
    "__Host-pda-csrf=csrf-periodic",
  );
  const broadcast = installBroadcastChannelStub();
  const rotateFetch = installFetchStub((call) => {
    if (call.url === "/api/v1/auth/rotate") return jsonResponse({ ok: true });
    throw new Error(`unexpected url ${call.url}`);
  });
  let stop: (() => void) | null = null;
  try {
    stop = authApi.startPeriodicSessionRotation(30);
    const deadline = Date.now() + 1000;
    while (rotateFetch.calls.length < 1 && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
    stop();
    assert.ok(rotateFetch.calls.length >= 1);
    const callsAtStop = rotateFetch.calls.length;
    await new Promise((resolve) => setTimeout(resolve, 80));
    assert.equal(rotateFetch.calls.length, callsAtStop);
  } finally {
    stop?.();
    rotateFetch.restore();
    broadcast.restore();
    restoreDocument();
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
  }
});

test("subscribeAuthSessionChannel mirrors non-secret session events across tabs and unsubscribes", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const broadcast = installBroadcastChannelStub();
  const issues: string[] = [];
  const unsubscribeIssue = authApi.onDeviceAuthIssue((kind: string) => {
    issues.push(kind);
  });
  let unsubscribeChannel: (() => void) | null = null;
  try {
    deviceKey.setActiveDeviceBinding(null);
    unsubscribeChannel = authApi.subscribeAuthSessionChannel();

    broadcast.deliver({
      type: "session_reissued",
      deviceId: "device-1",
      sessionId: "session-1",
      token: "secret-token",
      csrf: "secret-csrf",
      proof: "secret-proof",
    });
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-1",
      sessionId: "session-1",
    });

    // Incomplete reissue events are ignored and never create a binding.
    deviceKey.setActiveDeviceBinding(null);
    broadcast.deliver({ type: "session_reissued", deviceId: "device-1" });
    assert.equal(deviceKey.getActiveDeviceBinding(), null);

    deviceKey.setActiveDeviceBinding({
      deviceId: "device-1",
      sessionId: "session-1",
    });
    broadcast.deliver({ type: "session_rotated", sessionId: "session-2" });
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-1",
      sessionId: "session-2",
    });

    broadcast.deliver({
      type: "session_revoked",
      sessionId: "session-2",
      deviceId: "device-1",
    });
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
    assert.deepEqual(issues, ["revoked"]);

    unsubscribeChannel();
    unsubscribeChannel = null;
    deviceKey.setActiveDeviceBinding({
      deviceId: "device-1",
      sessionId: "session-1",
    });
    broadcast.deliver({ type: "session_revoked" });
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-1",
      sessionId: "session-1",
    });
    assert.deepEqual(issues, ["revoked"]);
  } finally {
    unsubscribeChannel?.();
    unsubscribeIssue();
    deviceKey.setActiveDeviceBinding(null);
    broadcast.restore();
  }
});

test("reissueExpiredSession recovers a stored device key when no in-memory binding exists", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  const record = await deviceKey.generateDeviceKey({ deviceId: "device-1" });
  const restoreDocument = installDocumentCookie(
    "__Host-pda-csrf=csrf-recover",
  );
  const broadcast = installBroadcastChannelStub();
  const fetchStub = installFetchStub(async (call) => {
    if (call.url === "/api/v1/auth/device-proof-options") {
      assert.equal(call.method, "POST");
      assert.equal(call.headers.get("X-CSRF-Token"), "csrf-recover");
      assert.deepEqual(call.body, { device_id: "device-1" });
      return jsonResponse({
        challenge: "challenge-recover",
        device_id: "device-1",
        session_id: "session-recovered",
        expires_in: 120,
      });
    }
    if (call.url === "/api/v1/auth/device-proof/complete") {
      assert.equal(call.body.device_id, "device-1");
      assert.equal(call.body.session_id, "session-recovered");
      assert.equal(call.body.challenge, "challenge-recover");
      const verified = await verifyProof(
        call.body.proof as string,
        record.publicKeyJwk,
      );
      assert.equal(verified.payload.sid, "session-recovered");
      assert.equal(verified.payload.did, "device-1");
      return jsonResponse({
        ok: true,
        device_id: "device-1",
        session_id: "session-new",
        assurance_level: 1,
        device_trusted: true,
      });
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    const reissued = await authApi.reissueExpiredSession();
    assert.equal(reissued, true);
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-1",
      sessionId: "session-new",
    });
    assert.deepEqual(
      broadcast.messages.map((entry) => entry.message),
      [
        {
          type: "session_reissued",
          sessionId: "session-new",
          deviceId: "device-1",
        },
      ],
    );
  } finally {
    fetchStub.restore();
    broadcast.restore();
    restoreDocument();
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
  }
});

test("device management helpers list, rename and revoke while clearing only the current binding", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  const fetchStub = installFetchStub((call) => {
    if (call.url === "/api/v1/auth/devices" && call.method === "GET") {
      return jsonResponse({
        items: [
          {
            id: "device-1",
            name: "노트북",
            client_type: "web",
            trust_state: "trusted",
            assurance_level: 1,
            last_seen_at: "2026-12-31T09:00:00Z",
            created_at: "2026-12-01T09:00:00Z",
            key_state: "active",
            current: true,
            token: "device-secret-token",
          },
        ],
      });
    }
    if (call.url === "/api/v1/auth/device-rename") {
      return jsonResponse({ ok: true });
    }
    if (call.url === "/api/v1/auth/revoke-device") {
      return jsonResponse({ ok: true });
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    const devices = await authApi.listDevices();
    assert.equal(devices.length, 1);
    assert.deepEqual(devices[0], {
      id: "device-1",
      name: "노트북",
      client_type: "web",
      trust_state: "trusted",
      assurance_level: 1,
      last_seen_at: "2026-12-31T09:00:00Z",
      created_at: "2026-12-01T09:00:00Z",
      key_state: "active",
      current: true,
    });
    assert.equal("token" in devices[0], false, "secret tokens must not be kept");
    assert.deepEqual(
      fetchStub.calls.map((call) => `${call.method} ${call.url}`),
      ["GET /api/v1/auth/devices"],
    );

    await authApi.renameDevice("device-1", "새 이름");
    assert.equal(fetchStub.calls[1].method, "POST");
    assert.equal(fetchStub.calls[1].url, "/api/v1/auth/device-rename");
    assert.deepEqual(fetchStub.calls[1].body, {
      id: "device-1",
      name: "새 이름",
    });

    deviceKey.setActiveDeviceBinding({
      deviceId: "device-2",
      sessionId: "session-2",
    });
    await authApi.revokeDevice("device-1");
    assert.deepEqual(deviceKey.getActiveDeviceBinding(), {
      deviceId: "device-2",
      sessionId: "session-2",
    });
    await authApi.revokeDevice("device-2");
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
    assert.deepEqual(fetchStub.calls[2].body, { id: "device-1" });
    assert.deepEqual(fetchStub.calls[3].body, { id: "device-2" });
  } finally {
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
    fetchStub.restore();
  }
});

test("SecuritySettings lists devices and Passkey metadata without raw credential ids or secrets", async () => {
  const { SecuritySettings, formatSecurityTimestamp } = await load(
    "/src/SecuritySettings.tsx",
  );
  const markup = renderToStaticMarkup(
    React.createElement(SecuritySettings, {
      onChanged: async () => {},
      deviceKeySupported: true,
      deviceStatus: {
        deviceTrusted: true,
        assuranceLevel: 1,
        stepUpRequired: false,
        deviceKeyState: "active",
        deviceId: "device-1",
        sessionId: "session-1",
      },
      initialDevices: [
        {
          id: "device-1",
          name: "노트북",
          client_type: "web",
          trust_state: "trusted",
          assurance_level: 1,
          last_seen_at: "2026-12-31T09:00:00Z",
          key_state: "active",
          token: "device-secret-token",
        },
        {
          id: "device-2",
          name: "휴대폰",
          client_type: "pwa",
          trust_state: "expired",
          assurance_level: 0,
          last_seen_at: "2026-12-30T09:00:00Z",
          key_state: "revoked",
        },
        {
          id: "device-3",
          name: "태블릿",
          client_type: "web",
          trust_state: "pending",
          assurance_level: 0,
          key_state: "none",
        },
        {
          id: "device-4",
          name: "분실 기기",
          client_type: "web",
          trust_state: "revoked",
          assurance_level: 0,
          key_state: "revoked",
        },
      ],
      initialPasskeys: [
        {
          id: "raw-credential-id-secret-123",
          label: "아이폰",
          sync_kind: "synced",
          created_at: "2026-12-01T00:00:00Z",
          last_used_at: "2026-12-31T08:00:00Z",
          secret: "passkey-secret-token",
        },
        {
          id: "raw-credential-id-secret-456",
          label: "노트북 키",
          sync_kind: "device_bound",
          created_at: "2026-12-02T00:00:00Z",
          last_used_at: null,
        },
        {
          id: "raw-credential-id-secret-789",
          label: "알 수 없는 키",
          sync_kind: "unknown",
          created_at: "2026-12-03T00:00:00Z",
          last_used_at: null,
        },
      ],
    }),
  );
  assertNoForbiddenTerms(markup, "SecuritySettings(devices)");
  assert.match(markup, /등록된 기기/);
  assert.match(markup, /노트북/);
  assert.match(markup, /휴대폰/);
  assert.match(markup, /신뢰됨/);
  assert.match(markup, /만료됨/);
  assert.match(markup, /대기/);
  assert.match(markup, /폐기됨/);
  assert.match(markup, /보안 수준: 높음/);
  assert.match(markup, /보안 수준: 기본/);
  assert.match(markup, /키 상태: 활성/);
  assert.match(markup, /키 상태: 폐기됨/);
  assert.match(markup, /키 상태: 없음/);
  assert.ok(markup.includes(formatSecurityTimestamp("2026-12-31T09:00:00Z")));
  assert.match(markup, /이름 변경/);
  assert.match(markup, /기기 폐기/);

  assert.match(markup, /아이폰/);
  assert.match(markup, /동기화 패스키/);
  assert.match(markup, /기기 귀속 패스키/);
  assert.match(markup, /종류 확인 불가/);
  assert.ok(markup.includes(formatSecurityTimestamp("2026-12-01T00:00:00Z")));
  assert.ok(markup.includes(formatSecurityTimestamp("2026-12-31T08:00:00Z")));
  assert.ok(!markup.includes("raw-credential-id-secret-123"));
  assert.ok(!markup.includes("raw-credential-id-secret-456"));
  assert.ok(!markup.includes("raw-credential-id-secret-789"));
  assert.ok(!markup.includes("device-secret-token"));
  assert.ok(!markup.includes("passkey-secret-token"));
});

test("RecoveryPasskeyCard states that all existing Passkeys were revoked", async () => {
  const { RecoveryPasskeyCard } = await load("/src/AuthScreens.tsx");
  const markup = renderToStaticMarkup(
    React.createElement(RecoveryPasskeyCard, {
      busy: false,
      passkeyName: "",
      onPasskeyNameChange: () => {},
      onSubmit: () => {},
    }),
  );
  assert.match(markup, /기존 Passkey가 모두 폐기됨/);
  assert.match(markup, /복구 Passkey 등록 계속/);
});

test("Level 0 session_expired does not call device-proof-options", async () => {
  const deviceKey = await load("/src/deviceKey.ts");
  const authApi = await load("/src/authApi.ts");
  const { storage } = memoryStorage();
  deviceKey.configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  deviceKey.setActiveDeviceBinding(null);
  await deviceKey.generateDeviceKey({ deviceId: "device-1" });
  const broadcast = installBroadcastChannelStub();
  const fetchStub = installFetchStub((call) => {
    if (call.url === "/api/v1/items") {
      return jsonResponse(
        { code: "session_expired", message: "세션이 만료되었습니다." },
        401,
      );
    }
    throw new Error(`unexpected url ${call.url}`);
  });
  try {
    const response = await authApi.authenticatedFetch("/api/v1/items", {
      cache: "no-store",
    });
    assert.equal(response.status, 401);
    assert.deepEqual(
      fetchStub.calls.map((call) => `${call.method} ${call.url}`),
      ["GET /api/v1/items"],
    );
    assert.equal(deviceKey.getActiveDeviceBinding(), null);
  } finally {
    fetchStub.restore();
    broadcast.restore();
    deviceKey.setActiveDeviceBinding(null);
    deviceKey.configureDeviceKeyEnvironment(null);
  }
});
