// Device-bound request proof for Level 1 sessions.
//
// A non-extractable WebCrypto ES256 key is generated and kept in IndexedDB;
// only the public JWK (kty/crv/x/y) is serializable. Requests carry a JWS
// Compact proof in `X-PDA-Device-Proof`. Session tokens, CSRF tokens and
// recovery codes are never stored by this module or in localStorage /
// sessionStorage.

export const DEVICE_KEY_DB_NAME = "pda-device-auth";
export const DEVICE_KEY_STORE_NAME = "device_keys";
export const DEVICE_KEY_RECORD_KEY = "current";
export const DEVICE_PROOF_HEADER = "X-PDA-Device-Proof";
export const DEVICE_PROOF_TYP = "pda-device-proof+jwt";

const BASE64URL_ALPHABET =
  "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

export type PublicKeyJwk = {
  kty: "EC";
  crv: "P-256";
  x: string;
  y: string;
};

export type DeviceKeyRecord = {
  keyId: string;
  deviceId: string;
  publicKeyJwk: PublicKeyJwk;
  privateKey: CryptoKey;
  createdAt: string;
};

export type DeviceKeyStorage = {
  get(key: string): Promise<unknown | undefined>;
  put(key: string, value: unknown): Promise<void>;
  delete(key: string): Promise<void>;
};

export type DeviceKeyEnvironment = {
  crypto?: Crypto;
  indexedDB?: IDBFactory;
  storage?: DeviceKeyStorage;
  origin?: string;
};

export type DeviceKeyState =
  | { status: "ready"; level: 1; record: DeviceKeyRecord }
  | { status: "missing"; level: 0 }
  | { status: "unsupported"; level: 0 };

export type ActiveDeviceBinding = {
  deviceId: string;
  sessionId: string;
};

export type DeviceProofRequest = {
  url: string | URL;
  method: string;
  sessionId?: string;
  challenge?: string;
};

export type DeviceProofSignOptions = {
  nowMs?: number;
  crypto?: Crypto;
  origin?: string;
};

export type GenerateDeviceKeyOptions = DeviceKeyEnvironment & {
  deviceId?: string;
  keyId?: string;
  createdAt?: string;
};

export class DeviceProofError extends Error {
  readonly code: string;

  constructor(code: string, message = code) {
    super(message);
    this.name = "DeviceProofError";
    this.code = code;
  }
}

let configuredEnvironment: DeviceKeyEnvironment = {};
let activeDeviceBinding: ActiveDeviceBinding | null = null;

/** Inject a storage adapter or WebCrypto/IndexedDB implementation (tests). */
export function configureDeviceKeyEnvironment(
  environment: DeviceKeyEnvironment | null,
): void {
  configuredEnvironment = environment ? { ...environment } : {};
}

/**
 * Track the currently active Device-bound session in memory only. This is
 * never persisted to localStorage, sessionStorage or the service worker.
 */
export function setActiveDeviceBinding(binding: ActiveDeviceBinding | null): void {
  if (binding === null) {
    activeDeviceBinding = null;
    return;
  }
  if (
    typeof binding.deviceId !== "string" ||
    binding.deviceId === "" ||
    typeof binding.sessionId !== "string" ||
    binding.sessionId === ""
  ) {
    activeDeviceBinding = null;
    return;
  }
  activeDeviceBinding = {
    deviceId: binding.deviceId,
    sessionId: binding.sessionId,
  };
}

export function getActiveDeviceBinding(): ActiveDeviceBinding | null {
  return activeDeviceBinding ? { ...activeDeviceBinding } : null;
}

function globalCrypto(): Crypto | undefined {
  return (globalThis as { crypto?: Crypto }).crypto;
}

function globalIndexedDB(): IDBFactory | undefined {
  return (globalThis as { indexedDB?: IDBFactory }).indexedDB;
}

function globalOrigin(): string | undefined {
  const location = (globalThis as { location?: { origin?: unknown } }).location;
  return typeof location?.origin === "string" &&
    location.origin !== "" &&
    location.origin !== "null"
    ? location.origin
    : undefined;
}

function resolveEnvironment(environment?: DeviceKeyEnvironment): {
  cryptoApi: Crypto | undefined;
  storage: DeviceKeyStorage | undefined;
  origin: string | undefined;
} {
  const source = environment ?? {};
  const cryptoApi = source.crypto ?? configuredEnvironment.crypto ?? globalCrypto();
  const indexedDBFactory =
    source.indexedDB ?? configuredEnvironment.indexedDB ?? globalIndexedDB();
  const injectedStorage = source.storage ?? configuredEnvironment.storage;
  const storage =
    injectedStorage ??
    (indexedDBFactory ? createIndexedDbStorage(indexedDBFactory) : undefined);
  const origin = source.origin ?? configuredEnvironment.origin ?? globalOrigin();
  return { cryptoApi, storage, origin };
}

export function isDeviceKeySupported(environment?: DeviceKeyEnvironment): boolean {
  const { cryptoApi, storage } = resolveEnvironment(environment);
  return Boolean(cryptoApi?.subtle && storage);
}

function utf8Encode(value: string): Uint8Array<ArrayBuffer> {
  const encoded = new TextEncoder().encode(value);
  const bytes = new Uint8Array(new ArrayBuffer(encoded.byteLength));
  bytes.set(encoded);
  return bytes;
}

function base64UrlEncode(bytes: Uint8Array): string {
  let output = "";
  for (let index = 0; index < bytes.length; index += 3) {
    const first = bytes[index];
    const second = index + 1 < bytes.length ? bytes[index + 1] : 0;
    const third = index + 2 < bytes.length ? bytes[index + 2] : 0;
    output += BASE64URL_ALPHABET[first >> 2];
    output += BASE64URL_ALPHABET[((first & 0x03) << 4) | (second >> 4)];
    if (index + 1 < bytes.length) {
      output += BASE64URL_ALPHABET[((second & 0x0f) << 2) | (third >> 6)];
    }
    if (index + 2 < bytes.length) {
      output += BASE64URL_ALPHABET[third & 0x3f];
    }
  }
  return output;
}

function randomBytes(cryptoApi: Crypto, length: number): Uint8Array {
  if (typeof cryptoApi.getRandomValues !== "function") {
    throw new DeviceProofError("unsupported", "Crypto random source is unavailable.");
  }
  const bytes = new Uint8Array(length);
  cryptoApi.getRandomValues(bytes);
  return bytes;
}

function createUuid(cryptoApi: Crypto): string {
  if (typeof cryptoApi.randomUUID === "function") {
    return cryptoApi.randomUUID();
  }
  const bytes = randomBytes(cryptoApi, 16);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join(
    "",
  );
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function pickPublicJwk(jwk: JsonWebKey): PublicKeyJwk {
  if (
    jwk.kty !== "EC" ||
    jwk.crv !== "P-256" ||
    typeof jwk.x !== "string" ||
    typeof jwk.y !== "string"
  ) {
    throw new DeviceProofError(
      "invalid_public_key",
      "Generated public key is not a P-256 EC JWK.",
    );
  }
  // Never serialize private or metadata fields (notably `d`).
  return { kty: "EC", crv: "P-256", x: jwk.x, y: jwk.y };
}

function normalizeStoredRecord(value: unknown): DeviceKeyRecord | null {
  if (value === null || typeof value !== "object") return null;
  const candidate = value as {
    keyId?: unknown;
    deviceId?: unknown;
    publicKeyJwk?: unknown;
    privateKey?: unknown;
    createdAt?: unknown;
  };
  if (typeof candidate.keyId !== "string" || candidate.keyId === "") return null;
  if (typeof candidate.deviceId !== "string" || candidate.deviceId === "") {
    return null;
  }
  if (typeof candidate.createdAt !== "string") return null;
  if (candidate.publicKeyJwk === null || typeof candidate.publicKeyJwk !== "object") {
    return null;
  }
  const jwk = candidate.publicKeyJwk as Record<string, unknown>;
  if (
    jwk.kty !== "EC" ||
    jwk.crv !== "P-256" ||
    typeof jwk.x !== "string" ||
    typeof jwk.y !== "string" ||
    "d" in jwk
  ) {
    return null;
  }
  const privateKey = candidate.privateKey as CryptoKey | undefined;
  if (privateKey === null || typeof privateKey !== "object") return null;
  if (privateKey.extractable !== false) return null;
  return {
    keyId: candidate.keyId,
    deviceId: candidate.deviceId,
    publicKeyJwk: { kty: "EC", crv: "P-256", x: jwk.x, y: jwk.y },
    privateKey,
    createdAt: candidate.createdAt,
  };
}

function openDatabase(factory: IDBFactory): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    let request: IDBOpenDBRequest;
    try {
      request = factory.open(DEVICE_KEY_DB_NAME, 1);
    } catch (error) {
      reject(error);
      return;
    }
    request.onupgradeneeded = () => {
      const database = request.result;
      if (!database.objectStoreNames.contains(DEVICE_KEY_STORE_NAME)) {
        database.createObjectStore(DEVICE_KEY_STORE_NAME);
      }
    };
    request.onerror = () =>
      reject(request.error ?? new Error("indexeddb_open_failed"));
    request.onblocked = () => reject(new Error("indexeddb_open_blocked"));
    request.onsuccess = () => resolve(request.result);
  });
}

export function createIndexedDbStorage(factory: IDBFactory): DeviceKeyStorage {
  return {
    async get(key) {
      const database = await openDatabase(factory);
      try {
        return await new Promise<unknown>((resolve, reject) => {
          const transaction = database.transaction(
            DEVICE_KEY_STORE_NAME,
            "readonly",
          );
          const request = transaction
            .objectStore(DEVICE_KEY_STORE_NAME)
            .get(key);
          request.onsuccess = () => resolve(request.result);
          request.onerror = () =>
            reject(request.error ?? new Error("indexeddb_get_failed"));
        });
      } finally {
        database.close();
      }
    },
    async put(key, value) {
      const database = await openDatabase(factory);
      try {
        await new Promise<void>((resolve, reject) => {
          const transaction = database.transaction(
            DEVICE_KEY_STORE_NAME,
            "readwrite",
          );
          transaction.oncomplete = () => resolve();
          transaction.onerror = () =>
            reject(transaction.error ?? new Error("indexeddb_put_failed"));
          transaction.onabort = () =>
            reject(transaction.error ?? new Error("indexeddb_put_aborted"));
          transaction.objectStore(DEVICE_KEY_STORE_NAME).put(value, key);
        });
      } finally {
        database.close();
      }
    },
    async delete(key) {
      const database = await openDatabase(factory);
      try {
        await new Promise<void>((resolve, reject) => {
          const transaction = database.transaction(
            DEVICE_KEY_STORE_NAME,
            "readwrite",
          );
          transaction.oncomplete = () => resolve();
          transaction.onerror = () =>
            reject(transaction.error ?? new Error("indexeddb_delete_failed"));
          transaction.onabort = () =>
            reject(transaction.error ?? new Error("indexeddb_delete_aborted"));
          transaction.objectStore(DEVICE_KEY_STORE_NAME).delete(key);
        });
      } finally {
        database.close();
      }
    },
  };
}

/**
 * Generate a non-extractable device key without persisting it. Callers must
 * persist it explicitly with `saveDeviceKeyRecord` once the server confirms
 * the registration, so an existing local key is never overwritten by a
 * failed registration attempt.
 */
export async function createPendingDeviceKey(
  options: GenerateDeviceKeyOptions = {},
): Promise<DeviceKeyRecord> {
  const { cryptoApi, storage } = resolveEnvironment(options);
  if (!cryptoApi?.subtle || !storage) {
    throw new DeviceProofError(
      "unsupported",
      "Device keys require WebCrypto and IndexedDB.",
    );
  }
  const keyPair = (await cryptoApi.subtle.generateKey(
    { name: "ECDSA", namedCurve: "P-256" },
    false,
    ["sign", "verify"],
  )) as CryptoKeyPair;
  if (!keyPair.privateKey || keyPair.privateKey.extractable !== false) {
    throw new DeviceProofError(
      "key_generation_failed",
      "Device private key must be non-extractable.",
    );
  }
  const exported = await cryptoApi.subtle.exportKey("jwk", keyPair.publicKey);
  return {
    keyId: options.keyId ?? `dk_${base64UrlEncode(randomBytes(cryptoApi, 16))}`,
    deviceId: options.deviceId ?? createUuid(cryptoApi),
    publicKeyJwk: pickPublicJwk(exported),
    privateKey: keyPair.privateKey,
    createdAt: options.createdAt ?? new Date().toISOString(),
  };
}

export async function saveDeviceKeyRecord(
  record: DeviceKeyRecord,
  options: DeviceKeyEnvironment = {},
): Promise<void> {
  const { storage } = resolveEnvironment(options);
  if (!storage) {
    throw new DeviceProofError(
      "unsupported",
      "Device keys require WebCrypto and IndexedDB.",
    );
  }
  await storage.put(DEVICE_KEY_RECORD_KEY, record);
}

export async function generateDeviceKey(
  options: GenerateDeviceKeyOptions = {},
): Promise<DeviceKeyRecord> {
  const record = await createPendingDeviceKey(options);
  await saveDeviceKeyRecord(record, options);
  return record;
}

export async function getDeviceKeyState(
  options: DeviceKeyEnvironment = {},
): Promise<DeviceKeyState> {
  const { cryptoApi, storage } = resolveEnvironment(options);
  if (!cryptoApi?.subtle || !storage) {
    return { status: "unsupported", level: 0 };
  }
  try {
    const stored = await storage.get(DEVICE_KEY_RECORD_KEY);
    if (stored === undefined || stored === null) {
      return { status: "missing", level: 0 };
    }
    const record = normalizeStoredRecord(stored);
    return record
      ? { status: "ready", level: 1, record }
      : { status: "missing", level: 0 };
  } catch {
    return { status: "missing", level: 0 };
  }
}

export async function ensureDeviceKey(
  options: GenerateDeviceKeyOptions = {},
): Promise<DeviceKeyState> {
  const current = await getDeviceKeyState(options);
  if (current.status !== "missing") return current;
  try {
    const record = await generateDeviceKey(options);
    return { status: "ready", level: 1, record };
  } catch (error) {
    if (error instanceof DeviceProofError && error.code === "unsupported") {
      return { status: "unsupported", level: 0 };
    }
    return { status: "missing", level: 0 };
  }
}

export async function clearDeviceKey(
  options: DeviceKeyEnvironment = {},
): Promise<boolean> {
  const { cryptoApi, storage } = resolveEnvironment(options);
  if (!cryptoApi?.subtle || !storage) return false;
  try {
    await storage.delete(DEVICE_KEY_RECORD_KEY);
    return true;
  } catch {
    return false;
  }
}

function resolveRequestUrl(input: string | URL, origin?: string): URL {
  if (input instanceof URL) return new URL(input.href);
  const raw = String(input);
  try {
    return new URL(raw);
  } catch {
    if (!origin) {
      throw new DeviceProofError(
        "missing_origin",
        "Cannot sign a relative URL without an origin.",
      );
    }
    return new URL(raw, origin);
  }
}

export async function signDeviceProof(
  record: DeviceKeyRecord,
  request: DeviceProofRequest,
  options: DeviceProofSignOptions = {},
): Promise<string> {
  const cryptoApi =
    options.crypto ?? configuredEnvironment.crypto ?? globalCrypto();
  if (!cryptoApi?.subtle) {
    throw new DeviceProofError("unsupported", "WebCrypto is unavailable.");
  }
  if (!record || typeof record.keyId !== "string" || record.keyId === "") {
    throw new DeviceProofError("invalid_key", "Device key id is missing.");
  }
  if (typeof record.deviceId !== "string" || record.deviceId === "") {
    throw new DeviceProofError("invalid_key", "Device id is missing.");
  }
  if (typeof request.method !== "string" || request.method.trim() === "") {
    throw new DeviceProofError("invalid_request", "HTTP method is required.");
  }
  const origin = options.origin ?? configuredEnvironment.origin ?? globalOrigin();
  const parsed = resolveRequestUrl(request.url, origin);
  const payload: Record<string, unknown> = {
    aud: parsed.origin,
    htm: request.method.toUpperCase(),
    htu: `${parsed.origin}${parsed.pathname}${parsed.search}`,
    iat: Math.floor((options.nowMs ?? Date.now()) / 1000),
    jti: base64UrlEncode(randomBytes(cryptoApi, 16)),
    did: record.deviceId,
  };
  if (request.sessionId !== undefined) payload.sid = request.sessionId;
  if (request.challenge !== undefined) payload.ch = request.challenge;

  const header = {
    typ: DEVICE_PROOF_TYP,
    alg: "ES256",
    kid: record.keyId,
  };
  const headerB64 = base64UrlEncode(utf8Encode(JSON.stringify(header)));
  const payloadB64 = base64UrlEncode(utf8Encode(JSON.stringify(payload)));
  const signingInput = `${headerB64}.${payloadB64}`;
  const signature = await cryptoApi.subtle.sign(
    { name: "ECDSA", hash: "SHA-256" },
    record.privateKey,
    utf8Encode(signingInput),
  );
  const signatureBytes = new Uint8Array(signature);
  if (signatureBytes.length !== 64) {
    throw new DeviceProofError(
      "invalid_signature",
      "ES256 signature must be 64 raw bytes.",
    );
  }
  return `${signingInput}.${base64UrlEncode(signatureBytes)}`;
}
