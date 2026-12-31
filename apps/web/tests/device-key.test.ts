import assert from "node:assert/strict";
import test from "node:test";
import {
  DEVICE_KEY_RECORD_KEY,
  DEVICE_PROOF_HEADER,
  DEVICE_PROOF_TYP,
  configureDeviceKeyEnvironment,
  generateDeviceKey,
  getDeviceKeyState,
  isDeviceKeySupported,
  setActiveDeviceBinding,
  signDeviceProof,
  type DeviceKeyRecord,
  type DeviceKeyStorage,
  type PublicKeyJwk,
} from "../src/deviceKey.ts";
import {
  authenticatedFetch,
  command,
  deviceProofHeader,
  withDeviceProofHeaders,
} from "../src/authApi.ts";

function memoryStorage(): {
  storage: DeviceKeyStorage;
  entries: Map<string, unknown>;
} {
  const entries = new Map<string, unknown>();
  return {
    entries,
    storage: {
      async get(key) {
        return entries.get(key);
      },
      async put(key, value) {
        entries.set(key, value);
      },
      async delete(key) {
        entries.delete(key);
      },
    },
  };
}

function installStorageSpies(): {
  writes: Array<{ storage: string; key: string; value?: string }>;
  restore: () => void;
} {
  const descriptors = new Map<string, PropertyDescriptor | undefined>();
  const writes: Array<{ storage: string; key: string; value?: string }> = [];
  for (const name of ["localStorage", "sessionStorage"] as const) {
    descriptors.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    const spy = {
      length: 0,
      getItem(key: string) {
        writes.push({ storage: name, key });
        return null;
      },
      setItem(key: string, value: string) {
        writes.push({ storage: name, key, value });
      },
      removeItem(key: string) {
        writes.push({ storage: name, key });
      },
      clear() {
        writes.push({ storage: name, key: "*" });
      },
      key() {
        return null;
      },
    };
    Object.defineProperty(globalThis, name, {
      configurable: true,
      writable: true,
      value: spy,
    });
  }
  return {
    writes,
    restore() {
      for (const [name, descriptor] of descriptors) {
        if (descriptor) {
          Object.defineProperty(globalThis, name, descriptor);
        } else {
          Reflect.deleteProperty(globalThis, name);
        }
      }
    },
  };
}

function withDocumentCookie(cookie: string): () => void {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "document");
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    writable: true,
    value: { cookie },
  });
  return () => {
    if (descriptor) {
      Object.defineProperty(globalThis, "document", descriptor);
    } else {
      Reflect.deleteProperty(globalThis, "document");
    }
  };
}

function installFetchStub(): {
  calls: Array<{ input: RequestInfo | URL; init?: RequestInit }>;
  restore: () => void;
} {
  const original = globalThis.fetch;
  const calls: Array<{ input: RequestInfo | URL; init?: RequestInit }> = [];
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ input, init });
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
  return {
    calls,
    restore() {
      globalThis.fetch = original;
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

async function verifyProof(
  proof: string,
  publicKeyJwk: PublicKeyJwk,
): Promise<{
  header: Record<string, unknown>;
  payload: Record<string, unknown>;
}> {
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

test("generateDeviceKey stores a non-extractable ES256 key with a public-only JWK", async () => {
  const { storage, entries } = memoryStorage();
  const record = await generateDeviceKey({ deviceId: "device-1", storage });

  assert.equal(record.deviceId, "device-1");
  assert.equal(record.privateKey.extractable, false);
  assert.equal(record.privateKey.type, "private");
  await assert.rejects(crypto.subtle.exportKey("jwk", record.privateKey));
  assert.deepEqual(Object.keys(record.publicKeyJwk).sort(), [
    "crv",
    "kty",
    "x",
    "y",
  ]);
  assert.equal("d" in record.publicKeyJwk, false);
  assert.equal(record.publicKeyJwk.kty, "EC");
  assert.equal(record.publicKeyJwk.crv, "P-256");

  const stored = entries.get(DEVICE_KEY_RECORD_KEY) as DeviceKeyRecord;
  assert.equal(stored.keyId, record.keyId);
  assert.equal(stored.privateKey.extractable, false);

  const state = await getDeviceKeyState({ storage });
  assert.equal(state.status, "ready");
  assert.equal(state.level, 1);
  if (state.status === "ready") {
    assert.equal(state.record.keyId, record.keyId);
  }
});

test("signDeviceProof produces a verifiable ES256 JWS with canonical request binding", async () => {
  const { storage } = memoryStorage();
  const record = await generateDeviceKey({ deviceId: "device-1", storage });
  const nowMs = 1793000000_000;
  const proof = await signDeviceProof(
    record,
    {
      url: "https://Assistant.Example.Test:443/api/v1/example?x=1#frag",
      method: "post",
      sessionId: "session-1",
      challenge: "challenge-1",
    },
    { nowMs },
  );

  const { header, payload } = await verifyProof(proof, record.publicKeyJwk);
  assert.deepEqual(header, {
    typ: DEVICE_PROOF_TYP,
    alg: "ES256",
    kid: record.keyId,
  });
  assert.equal(payload.aud, "https://assistant.example.test");
  assert.equal(payload.htm, "POST");
  assert.equal(payload.htu, "https://assistant.example.test/api/v1/example?x=1");
  assert.equal(payload.iat, 1793000000);
  assert.equal(payload.did, "device-1");
  assert.equal(payload.sid, "session-1");
  assert.equal(payload.ch, "challenge-1");
  const jti = payload.jti as string;
  assert.match(jti, /^[A-Za-z0-9_-]+$/);
  assert.ok(decodeSegment(jti).length >= 16);

  const second = await signDeviceProof(
    record,
    {
      url: "https://assistant.example.test/api/v1/example?x=1",
      method: "POST",
      sessionId: "session-1",
    },
    { nowMs },
  );
  const secondPayload = (await verifyProof(second, record.publicKeyJwk)).payload;
  assert.notEqual(secondPayload.jti, jti);

  const sessionless = await signDeviceProof(
    record,
    {
      url: "https://assistant.example.test/api/v1/sessionless",
      method: "GET",
      sessionId: undefined,
    },
    { nowMs },
  );
  const sessionlessPayload = (await verifyProof(sessionless, record.publicKeyJwk))
    .payload;
  assert.equal("sid" in sessionlessPayload, false);
  assert.equal("ch" in sessionlessPayload, false);
});

test("unsupported WebCrypto or cleared storage degrades cleanly to Level 0", async () => {
  const spies = installStorageSpies();
  try {
    configureDeviceKeyEnvironment(null);
    assert.equal(isDeviceKeySupported(), false);
    assert.deepEqual(await getDeviceKeyState(), {
      status: "unsupported",
      level: 0,
    });

    const { storage, entries } = memoryStorage();
    configureDeviceKeyEnvironment({ storage });
    assert.equal(isDeviceKeySupported(), true);
    assert.deepEqual(await getDeviceKeyState(), {
      status: "missing",
      level: 0,
    });

    await generateDeviceKey({ deviceId: "device-1", storage });
    entries.clear();
    assert.deepEqual(await getDeviceKeyState(), {
      status: "missing",
      level: 0,
    });

    const throwing: DeviceKeyStorage = {
      async get() {
        throw new Error("indexeddb unavailable");
      },
      async put() {
        throw new Error("indexeddb unavailable");
      },
      async delete() {
        throw new Error("indexeddb unavailable");
      },
    };
    configureDeviceKeyEnvironment({ storage: throwing });
    assert.deepEqual(await getDeviceKeyState(), {
      status: "missing",
      level: 0,
    });
    assert.equal(isDeviceKeySupported({ crypto: {} as Crypto, storage }), false);

    configureDeviceKeyEnvironment({
      storage,
      origin: "https://assistant.example.test",
    });
    setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    assert.equal(
      await deviceProofHeader(
        "GET",
        "https://assistant.example.test/api/v1/example",
      ),
      null,
    );
    const headers = await withDeviceProofHeaders(
      "GET",
      "https://assistant.example.test/api/v1/example",
      { "X-Request": "level-0" },
    );
    assert.equal(headers.get(DEVICE_PROOF_HEADER), null);
    assert.equal(headers.get("X-Request"), "level-0");
    assert.equal(spies.writes.length, 0);
  } finally {
    setActiveDeviceBinding(null);
    configureDeviceKeyEnvironment(null);
    spies.restore();
  }
});

test("authenticatedFetch and command attach Device Proof only for an active Level 1 binding", async () => {
  const spies = installStorageSpies();
  const restoreDocument = withDocumentCookie("__Host-pda-csrf=csrf-token");
  const { storage } = memoryStorage();
  const record = await generateDeviceKey({ deviceId: "device-1", storage });
  configureDeviceKeyEnvironment({
    storage,
    origin: "https://assistant.example.test",
  });
  const fetchStub = installFetchStub();
  try {
    setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    await authenticatedFetch("https://assistant.example.test/api/v1/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    assert.equal(fetchStub.calls.length, 1);
    const headers = new Headers(fetchStub.calls[0].init?.headers);
    assert.equal(headers.get("X-CSRF-Token"), "csrf-token");
    const proof = headers.get(DEVICE_PROOF_HEADER);
    assert.ok(proof);
    const verified = await verifyProof(proof, record.publicKeyJwk);
    assert.equal(verified.header.kid, record.keyId);
    assert.equal(verified.payload.aud, "https://assistant.example.test");
    assert.equal(verified.payload.htm, "POST");
    assert.equal(verified.payload.htu, "https://assistant.example.test/api/v1/jobs");
    assert.equal(verified.payload.did, "device-1");
    assert.equal(verified.payload.sid, "session-1");

    await command("logout", {});
    assert.equal(fetchStub.calls.length, 2);
    const commandInit = fetchStub.calls[1].init;
    assert.equal(commandInit?.method, "POST");
    const commandHeaders = new Headers(commandInit?.headers);
    assert.equal(commandHeaders.get("X-CSRF-Token"), "csrf-token");
    const commandProof = commandHeaders.get(DEVICE_PROOF_HEADER);
    assert.ok(commandProof);
    const commandVerified = await verifyProof(commandProof, record.publicKeyJwk);
    assert.equal(
      commandVerified.payload.htu,
      "https://assistant.example.test/api/v1/auth/logout",
    );
    assert.equal(commandVerified.payload.htm, "POST");
    assert.equal(commandVerified.payload.sid, "session-1");

    setActiveDeviceBinding(null);
    await authenticatedFetch("https://assistant.example.test/api/v1/jobs", {
      method: "GET",
    });
    assert.equal(
      new Headers(fetchStub.calls[2].init?.headers).get(DEVICE_PROOF_HEADER),
      null,
    );

    setActiveDeviceBinding({ deviceId: "device-1", sessionId: "session-1" });
    await storage.delete(DEVICE_KEY_RECORD_KEY);
    const levelZero = await authenticatedFetch(
      "https://assistant.example.test/api/v1/jobs",
      { method: "GET" },
    );
    assert.equal(levelZero.ok, true);
    assert.equal(
      new Headers(fetchStub.calls[3].init?.headers).get(DEVICE_PROOF_HEADER),
      null,
    );
    assert.equal(spies.writes.length, 0);
  } finally {
    setActiveDeviceBinding(null);
    configureDeviceKeyEnvironment(null);
    fetchStub.restore();
    restoreDocument();
    spies.restore();
  }
});
