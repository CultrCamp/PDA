// Low-level auth command helpers shared by the auth gate, security settings and
// the API clients that need the CSRF cookie token and Device Proof header.

import {
  DEVICE_PROOF_HEADER,
  createPendingDeviceKey,
  getActiveDeviceBinding,
  getDeviceKeyState,
  isDeviceKeySupported,
  saveDeviceKeyRecord,
  setActiveDeviceBinding,
  signDeviceProof,
} from "./deviceKey.ts";
import type {
  ActiveDeviceBinding,
  DeviceKeyEnvironment,
  DeviceKeyRecord,
} from "./deviceKey.ts";

export { DEVICE_PROOF_HEADER } from "./deviceKey.ts";

import { t } from "./i18n/store.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

const SESSION_ACTIONS: ReadonlySet<string> = new Set([
  "register-options",
  "reauth-options",
  "sessions",
  "credentials",
  "revoke-session",
  "revoke-all",
  "revoke-credential",
  "recovery-codes",
  "rotate",
  "logout",
]);

export function csrfToken(): string {
  if (typeof document === "undefined") return "";
  return (
    document.cookie
      .split("; ")
      .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
      ?.split("=")[1] ?? ""
  );
}

export class RequestError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly errorCode?: string;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "RequestError";
    this.status = status;
    this.code = code;
    this.errorCode = code;
  }
}

export class DeviceRegistrationError extends Error {
  readonly code: string;

  constructor(code: string, message = code) {
    super(message);
    this.name = "DeviceRegistrationError";
    this.code = code;
  }
}

export type DeviceTrustErrorKind =
  | "device_proof"
  | "step_up"
  | "trust_expired"
  | "revoked"
  | "unsupported"
  | "missing";

export type DeviceAuthIssueKind =
  | "missing"
  | "revoked"
  | "trust_expired"
  | "device_proof";

type DeviceAuthIssueListener = (kind: DeviceAuthIssueKind) => void;

const deviceAuthIssueListeners = new Set<DeviceAuthIssueListener>();

/** Subscribe to device auth failures that need UI recovery. Returns an unsubscribe function. */
export function onDeviceAuthIssue(
  listener: DeviceAuthIssueListener,
): () => void {
  deviceAuthIssueListeners.add(listener);
  return () => {
    deviceAuthIssueListeners.delete(listener);
  };
}

export function emitDeviceAuthIssue(kind: DeviceAuthIssueKind): void {
  for (const listener of Array.from(deviceAuthIssueListeners)) {
    try {
      listener(kind);
    } catch {
      // Listener failures must not break request handling.
    }
  }
}

export type SessionBroadcastType =
  | "session_rotated"
  | "session_reissued"
  | "session_revoked";

export type SessionBroadcastEvent = {
  type: SessionBroadcastType;
  sessionId?: string;
  deviceId?: string;
};

const AUTH_SESSION_CHANNEL = "pda-auth-session";

/**
 * Notify other tabs about a non-secret session lifecycle change. Raw session
 * tokens, CSRF tokens and device proofs must never be broadcast.
 */
function broadcastSessionEvent(
  type: SessionBroadcastType,
  binding?: ActiveDeviceBinding | null,
): void {
  if (typeof BroadcastChannel === "undefined") return;
  const active = binding === undefined ? getActiveDeviceBinding() : binding;
  const event: SessionBroadcastEvent = { type };
  if (active) {
    event.sessionId = active.sessionId;
    event.deviceId = active.deviceId;
  }
  let channel: BroadcastChannel | null = null;
  try {
    channel = new BroadcastChannel(AUTH_SESSION_CHANNEL);
    channel.postMessage(event);
  } catch {
    // Cross-tab coordination is best-effort and must never break auth.
  } finally {
    try {
      channel?.close();
    } catch {
      // Ignore channel close failures.
    }
  }
}

/**
 * Mirror non-secret session lifecycle events from other tabs into this tab's
 * in-memory Device binding. Returns an unsubscribe function. Only
 * `type`/`sessionId`/`deviceId` are read; tokens, CSRF values and proofs are
 * never transmitted or accepted over the channel.
 */
export function subscribeAuthSessionChannel(): () => void {
  if (typeof BroadcastChannel === "undefined") return () => {};
  let channel: BroadcastChannel;
  try {
    channel = new BroadcastChannel(AUTH_SESSION_CHANNEL);
  } catch {
    return () => {};
  }
  const onMessage = (event: MessageEvent): void => {
    const data: unknown = event.data;
    if (data === null || typeof data !== "object") return;
    const record = data as {
      type?: unknown;
      sessionId?: unknown;
      deviceId?: unknown;
    };
    const type = record.type;
    if (
      type !== "session_reissued" &&
      type !== "session_revoked" &&
      type !== "session_rotated"
    ) {
      return;
    }
    const sessionId =
      typeof record.sessionId === "string" && record.sessionId !== ""
        ? record.sessionId
        : undefined;
    const deviceId =
      typeof record.deviceId === "string" && record.deviceId !== ""
        ? record.deviceId
        : undefined;
    if (type === "session_reissued") {
      if (!sessionId || !deviceId) return;
      setActiveDeviceBinding({ deviceId, sessionId });
      return;
    }
    if (type === "session_revoked") {
      setActiveDeviceBinding(null);
      emitDeviceAuthIssue("revoked");
      return;
    }
    // session_rotated: keep the active binding consistent with the new ids.
    if (deviceId && sessionId) {
      setActiveDeviceBinding({ deviceId, sessionId });
      return;
    }
    const current = getActiveDeviceBinding();
    if (!current) return;
    setActiveDeviceBinding({
      deviceId: deviceId ?? current.deviceId,
      sessionId: sessionId ?? current.sessionId,
    });
  };
  const supportsListeners = typeof channel.addEventListener === "function";
  try {
    if (supportsListeners) {
      channel.addEventListener("message", onMessage);
    } else {
      channel.onmessage = onMessage;
    }
  } catch {
    try {
      channel.close();
    } catch {
      // Ignore channel close failures.
    }
    return () => {};
  }
  return () => {
    try {
      if (supportsListeners) {
        channel.removeEventListener("message", onMessage);
      } else {
        channel.onmessage = null;
      }
    } catch {
      // Ignore listener removal failures.
    }
    try {
      channel.close();
    } catch {
      // Ignore channel close failures.
    }
  };
}

function clearBindingForRevocation(): void {
  const binding = getActiveDeviceBinding();
  setActiveDeviceBinding(null);
  if (binding) broadcastSessionEvent("session_revoked", binding);
}

export function deviceTrustKindMessage(
  kind: DeviceTrustErrorKind | null | undefined,
): string | null {
  switch (kind) {
    case "device_proof":
      return t("auth.device.proof");
    case "step_up":
      return t("auth.device.stepUp");
    case "trust_expired":
      return t("auth.device.trustExpired");
    case "revoked":
      return t("auth.device.revoked");
    case "unsupported":
      return t("auth.device.unsupported");
    case "missing":
      return t("auth.device.missing");
    default:
      return null;
  }
}

export function authErrorCode(failure: unknown): string | undefined {
  if (failure !== null && typeof failure === "object") {
    const candidate = failure as { code?: unknown; errorCode?: unknown };
    if (typeof candidate.code === "string" && candidate.code !== "") {
      return candidate.code;
    }
    if (typeof candidate.errorCode === "string" && candidate.errorCode !== "") {
      return candidate.errorCode;
    }
  }
  return undefined;
}

export function deviceTrustErrorKind(
  code: string | null | undefined,
): DeviceTrustErrorKind | null {
  switch (code) {
    case "device_proof_required":
    case "device_proof_invalid":
      return "device_proof";
    case "step_up_required":
    case "reauth_required":
      return "step_up";
    case "device_trust_expired":
      return "trust_expired";
    case "device_revoked":
      return "revoked";
    case "unsupported":
      return "unsupported";
    case "missing":
      return "missing";
    default:
      return null;
  }
}

export function deviceTrustErrorMessage(
  code: string | null | undefined,
): string | null {
  return deviceTrustKindMessage(deviceTrustErrorKind(code));
}

export type FetchLike = (
  input: RequestInfo | URL,
  init?: RequestInit,
) => Promise<Response>;

export type DeviceProofHeaderOptions = DeviceKeyEnvironment & {
  nowMs?: number;
  challenge?: string;
};

export type AuthenticatedFetchOptions = DeviceProofHeaderOptions & {
  fetchImpl?: FetchLike;
};

/**
 * Sign an `X-PDA-Device-Proof` header only while a Device-bound session
 * binding is active and its key is available. Any missing capability, cleared
 * storage or signing failure degrades cleanly to Level 0 (no header).
 */
export async function deviceProofHeader(
  method: string,
  url: string | URL,
  options: DeviceProofHeaderOptions = {},
): Promise<string | null> {
  const binding = getActiveDeviceBinding();
  if (!binding) return null;
  try {
    const state = await getDeviceKeyState(options);
    if (state.status !== "ready" || state.record.deviceId !== binding.deviceId) {
      return null;
    }
    return await signDeviceProof(
      state.record,
      {
        url,
        method,
        sessionId: binding.sessionId,
        challenge: options.challenge,
      },
      {
        crypto: options.crypto,
        nowMs: options.nowMs,
        origin: options.origin,
      },
    );
  } catch {
    return null;
  }
}

export async function withDeviceProofHeaders(
  method: string,
  url: string | URL,
  headers: HeadersInit = {},
  options: DeviceProofHeaderOptions = {},
): Promise<Headers> {
  const result = new Headers(headers);
  const proof = await deviceProofHeader(method, url, options);
  if (proof) result.set(DEVICE_PROOF_HEADER, proof);
  return result;
}

function isRequest(input: RequestInfo | URL): input is Request {
  return typeof Request !== "undefined" && input instanceof Request;
}

const SESSION_EXPIRED_CODES = new Set([
  "session_expired",
  "session_idle_expired",
]);

const REISSUE_EXCLUDED_PATHS = new Set([
  "/api/v1/auth/device-proof-options",
  "/api/v1/auth/device-proof/complete",
  "/api/v1/auth/device-proof-complete",
]);

function isReissueExcludedUrl(url: string): boolean {
  try {
    return REISSUE_EXCLUDED_PATHS.has(
      new URL(url, "https://placeholder.invalid").pathname,
    );
  } catch {
    return false;
  }
}

async function responseErrorCode(response: Response): Promise<string | undefined> {
  try {
    const payload = await readErrorPayload(response.clone());
    return typeof payload?.code === "string" && payload.code !== ""
      ? payload.code
      : undefined;
  } catch {
    return undefined;
  }
}

async function hasReadyActiveBinding(
  options: DeviceKeyEnvironment,
): Promise<boolean> {
  const binding = getActiveDeviceBinding();
  if (!binding) return false;
  try {
    const state = await getDeviceKeyState(options);
    return state.status === "ready" && state.record.deviceId === binding.deviceId;
  } catch {
    return false;
  }
}

export async function authenticatedFetch(
  input: RequestInfo | URL,
  init: RequestInit = {},
  options: AuthenticatedFetchOptions = {},
): Promise<Response> {
  const request = isRequest(input) ? input : null;
  const url = request
    ? request.url
    : input instanceof URL
      ? input.href
      : String(input);
  const method = (init.method ?? request?.method ?? "GET").toUpperCase();
  const baseHeaders = new Headers(request?.headers);
  new Headers(init.headers).forEach((value, key) => baseHeaders.set(key, value));

  let retryInput: RequestInfo | URL | null = input;
  if (request && init.body === undefined && request.body !== null) {
    try {
      retryInput = request.clone();
    } catch {
      retryInput = null;
    }
  }

  const send = async (target: RequestInfo | URL): Promise<Response> => {
    const headers = new Headers(baseHeaders);
    headers.delete(DEVICE_PROOF_HEADER);
    if (method !== "GET" && method !== "HEAD") {
      headers.set("X-CSRF-Token", csrfToken());
    }
    const proofHeaders = await withDeviceProofHeaders(
      method,
      url,
      headers,
      options,
    );
    return (options.fetchImpl ?? fetch)(target, {
      ...init,
      headers: proofHeaders,
    });
  };

  const signedBinding = getActiveDeviceBinding();
  let response = await send(input);
  if (response.status !== 401) return response;

  const code = await responseErrorCode(response);
  if (
    code !== undefined &&
    SESSION_EXPIRED_CODES.has(code) &&
    !isReissueExcludedUrl(url) &&
    retryInput !== null
  ) {
    const activeBinding = getActiveDeviceBinding();
    const alreadyReissued =
      signedBinding !== null &&
      activeBinding !== null &&
      (activeBinding.sessionId !== signedBinding.sessionId ||
        activeBinding.deviceId !== signedBinding.deviceId);
    if (alreadyReissued) {
      response = await send(retryInput);
      if (response.status === 401) {
        await handleDeviceAuthFailure(await responseErrorCode(response), options);
      }
      return response;
    }
    if (await hasReadyActiveBinding(options)) {
      const reissued = await reissueExpiredSession(undefined, options);
      if (reissued) {
        response = await send(retryInput);
        if (response.status === 401) {
          await handleDeviceAuthFailure(
            await responseErrorCode(response),
            options,
          );
        }
        return response;
      }
      return response;
    }
  }

  await handleDeviceAuthFailure(code, options);
  return response;
}

async function handleDeviceAuthFailure(
  code: string | undefined,
  options: DeviceKeyEnvironment & { nowMs?: number },
): Promise<void> {
  if (code === "device_revoked" || code === "session_revoked") {
    clearBindingForRevocation();
    emitDeviceAuthIssue("revoked");
    return;
  }
  if (code === "device_trust_expired") {
    clearBindingForRevocation();
    emitDeviceAuthIssue("trust_expired");
    return;
  }
  if (code !== "device_proof_required" && code !== "device_proof_invalid") {
    return;
  }
  const binding = getActiveDeviceBinding();
  let keyMatches = false;
  try {
    const state = await getDeviceKeyState(options);
    keyMatches =
      state.status === "ready" &&
      binding !== null &&
      state.record.deviceId === binding.deviceId;
  } catch {
    keyMatches = false;
  }
  if (!keyMatches) {
    setActiveDeviceBinding(null);
    emitDeviceAuthIssue("missing");
  }
}

export type ReissueExpiredSessionOptions = DeviceKeyEnvironment & {
  nowMs?: number;
  fetchImpl?: FetchLike;
};

type AuthJsonResponse = {
  ok: boolean;
  status: number;
  payload: Record<string, unknown> | null;
};

async function postAuthJson(
  path: string,
  body: unknown,
  fetchImpl?: FetchLike,
): Promise<AuthJsonResponse> {
  const response = await (fetchImpl ?? fetch)(path, {
    method: "POST",
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Token": csrfToken(),
    },
    body: JSON.stringify(body),
  });
  let payload: Record<string, unknown> | null = null;
  try {
    const value: unknown = await response.json();
    if (value !== null && typeof value === "object") {
      payload = value as Record<string, unknown>;
    }
  } catch {
    payload = null;
  }
  return { ok: response.ok, status: response.status, payload };
}

function stringField(
  payload: Record<string, unknown> | null,
  key: string,
): string | null {
  const value = payload?.[key];
  return typeof value === "string" && value !== "" ? value : null;
}

function errorCodeFromPayload(
  payload: Record<string, unknown> | null,
): string | undefined {
  const value = payload?.code;
  return typeof value === "string" && value !== "" ? value : undefined;
}

function normalizeBinding(
  binding: ActiveDeviceBinding | null | undefined,
): ActiveDeviceBinding | null {
  if (!binding) return null;
  if (
    typeof binding.deviceId !== "string" ||
    binding.deviceId === "" ||
    typeof binding.sessionId !== "string" ||
    binding.sessionId === ""
  ) {
    return null;
  }
  return { deviceId: binding.deviceId, sessionId: binding.sessionId };
}

async function getDeviceKeyRecord(
  options: ReissueExpiredSessionOptions,
): Promise<DeviceKeyRecord | null> {
  try {
    const state = await getDeviceKeyState(options);
    return state.status === "ready" ? state.record : null;
  } catch {
    return null;
  }
}

type ReissueTarget = {
  deviceId: string;
  sessionId: string | null;
  record: DeviceKeyRecord;
};

async function resolveReissueTarget(
  binding: ActiveDeviceBinding | null | undefined,
  options: ReissueExpiredSessionOptions,
): Promise<ReissueTarget | null> {
  const record = await getDeviceKeyRecord(options);
  if (!record) return null;
  let candidate = normalizeBinding(binding);
  if (!candidate) {
    candidate = getActiveDeviceBinding();
  }
  if (!candidate) {
    // Browser/PWA restart or long idle: no in-memory binding remains, but the
    // local device key still exists. The server resolves the expired session
    // from its cookie when only `device_id` is sent.
    return { deviceId: record.deviceId, sessionId: null, record };
  }
  if (record.deviceId !== candidate.deviceId) return null;
  return { deviceId: candidate.deviceId, sessionId: candidate.sessionId, record };
}

async function handleReissueFailure(
  code: string | undefined,
  options: ReissueExpiredSessionOptions,
): Promise<void> {
  if (!code) return;
  if (code === "session_revoked") {
    clearBindingForRevocation();
    emitDeviceAuthIssue("revoked");
    return;
  }
  if (
    code === "device_proof_required" ||
    code === "device_proof_invalid" ||
    code === "challenge_invalid" ||
    code === "session_missing"
  ) {
    clearBindingForRevocation();
    emitDeviceAuthIssue("device_proof");
    return;
  }
  await handleDeviceAuthFailure(code, options);
}

async function performReissue(
  binding: ActiveDeviceBinding | null | undefined,
  options: ReissueExpiredSessionOptions,
): Promise<boolean> {
  const resolved = await resolveReissueTarget(binding, options);
  if (!resolved) return false;
  try {
    const optionsBody: Record<string, string> = {
      device_id: resolved.deviceId,
    };
    if (resolved.sessionId) optionsBody.session_id = resolved.sessionId;
    const issued = await postAuthJson(
      "/api/v1/auth/device-proof-options",
      optionsBody,
      options.fetchImpl,
    );
    if (!issued.ok) {
      await handleReissueFailure(errorCodeFromPayload(issued.payload), options);
      return false;
    }
    const challenge = stringField(issued.payload, "challenge");
    const deviceId =
      stringField(issued.payload, "device_id") ?? resolved.deviceId;
    const sessionId =
      stringField(issued.payload, "session_id") ?? resolved.sessionId;
    if (!challenge || !sessionId) {
      await handleReissueFailure("challenge_invalid", options);
      return false;
    }
    if (deviceId !== resolved.record.deviceId) {
      await handleReissueFailure("device_proof_invalid", options);
      return false;
    }
    const proof = await signDeviceProof(
      resolved.record,
      {
        url: "/api/v1/auth/device-proof/complete",
        method: "POST",
        sessionId,
        challenge,
      },
      {
        crypto: options.crypto,
        nowMs: options.nowMs,
        origin: options.origin,
      },
    );
    const completed = await postAuthJson(
      "/api/v1/auth/device-proof/complete",
      {
        device_id: deviceId,
        session_id: sessionId,
        challenge,
        proof,
      },
      options.fetchImpl,
    );
    if (!completed.ok) {
      await handleReissueFailure(errorCodeFromPayload(completed.payload), options);
      return false;
    }
    const newDeviceId = stringField(completed.payload, "device_id");
    const newSessionId = stringField(completed.payload, "session_id");
    if (!newDeviceId || !newSessionId) {
      await handleReissueFailure("device_proof_invalid", options);
      return false;
    }
    setActiveDeviceBinding({ deviceId: newDeviceId, sessionId: newSessionId });
    broadcastSessionEvent("session_reissued", {
      deviceId: newDeviceId,
      sessionId: newSessionId,
    });
    return true;
  } catch (failure) {
    const code = authErrorCode(failure);
    if (code) await handleReissueFailure(code, options);
    return false;
  }
}

let inFlightReissue: Promise<boolean> | null = null;

/**
 * Silently reissue an expired Level 1 session using the trusted device key.
 * Concurrent callers share a single in-flight request.
 */
export function reissueExpiredSession(
  binding?: ActiveDeviceBinding | null,
  options: ReissueExpiredSessionOptions = {},
): Promise<boolean> {
  if (inFlightReissue) return inFlightReissue;
  const run = async (): Promise<boolean> => {
    try {
      return await performReissue(binding, options);
    } catch {
      return false;
    } finally {
      inFlightReissue = null;
    }
  };
  const promise = run();
  inFlightReissue = promise;
  return promise;
}

/**
 * Attempt a silent Device Proof reissue for a 401 `session_expired` /
 * `session_idle_expired` response on a Level 1 Device-bound session and retry
 * the original request once. The original response is returned when the
 * session is not Level 1 or reissue fails, so the caller can hand it to
 * `sessionExpiry` for the login redirect.
 */
export async function retryExpiredSession(
  url: string,
  response: Response,
  retry: () => Promise<Response>,
  options: ReissueExpiredSessionOptions = {},
): Promise<Response> {
  if (response.status !== 401) return response;
  const code = await responseErrorCode(response);
  if (
    code === undefined ||
    !SESSION_EXPIRED_CODES.has(code) ||
    isReissueExcludedUrl(url)
  ) {
    await handleDeviceAuthFailure(code, options);
    return response;
  }
  if (!(await hasReadyActiveBinding(options))) return response;
  const reissued = await reissueExpiredSession(undefined, options);
  if (!reissued) return response;
  const retried = await retry();
  if (retried.status === 401) {
    await handleDeviceAuthFailure(await responseErrorCode(retried), options);
  }
  return retried;
}

type ErrorPayload = { code?: unknown; message?: unknown };

async function readErrorPayload(response: Response): Promise<ErrorPayload | null> {
  try {
    const payload: unknown = await response.json();
    return payload !== null && typeof payload === "object"
      ? (payload as ErrorPayload)
      : null;
  } catch {
    return null;
  }
}

function fallbackCommandMessage(status: number): string {
  return status === 401
    ? t("auth.error.unauthorized")
    : status === 429
      ? t("auth.error.rateLimited")
      : t("auth.error.requestFailed");
}

const BINDING_CLEARING_ACTIONS = new Set([
  "logout",
  "revoke-all",
  "revoke-session",
  "revoke-credential",
  "revoke-device",
  "recover",
]);

function clearBindingAfterCommand(action: string, body: unknown): void {
  if (!BINDING_CLEARING_ACTIONS.has(action)) return;
  if (action === "revoke-session" || action === "revoke-device") {
    const id =
      body !== null && typeof body === "object"
        ? (body as { id?: unknown }).id
        : undefined;
    const binding = getActiveDeviceBinding();
    // Revoking a different session/device must keep the active device binding.
    if (action === "revoke-session") {
      if (binding && typeof id === "string" && id !== binding.sessionId) return;
    } else if (binding && typeof id === "string" && id !== binding.deviceId) {
      return;
    }
  }
  setActiveDeviceBinding(null);
}

function clearBindingOnAuthError(code: string | undefined): void {
  if (code === "device_revoked" || code === "session_revoked") {
    clearBindingForRevocation();
    return;
  }
  if (
    code === "session_missing" ||
    code === "session_expired" ||
    code === "session_idle_expired"
  ) {
    setActiveDeviceBinding(null);
  }
}

export async function command<T>(action: string, body: unknown = {}): Promise<T> {
  const response = await authenticatedFetch(`/api/v1/auth/${action}`, {
    method: "POST",
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (isSessionExpiredStatus(response.status) && SESSION_ACTIONS.has(action)) {
    expireSession();
  }
  if (!response.ok) {
    const payload = await readErrorPayload(response);
    const code =
      typeof payload?.code === "string" && payload.code !== ""
        ? payload.code
        : undefined;
    const message =
      typeof payload?.message === "string" && payload.message.trim() !== ""
        ? payload.message
        : fallbackCommandMessage(response.status);
    clearBindingOnAuthError(code);
    throw new RequestError(message, response.status, code);
  }
  const result = (await response.json()) as T;
  clearBindingAfterCommand(action, body);
  return result;
}

export type AuthDevice = {
  id: string;
  name: string;
  client_type: string;
  trust_state: string;
  assurance_level?: number;
  last_seen_at?: string | number | null;
  created_at?: string | number | null;
  key_state?: unknown;
  current?: boolean;
};

function optionalNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function optionalTimestamp(
  value: unknown,
): string | number | null | undefined {
  if (value === null) return null;
  if (typeof value === "string" && value !== "") return value;
  if (typeof value === "number" && Number.isFinite(value)) return value;
  return undefined;
}

function parseDeviceList(payload: unknown): AuthDevice[] {
  const record =
    payload !== null && typeof payload === "object"
      ? (payload as Record<string, unknown>)
      : null;
  const raw = Array.isArray(payload)
    ? payload
    : (record?.items ?? record?.devices);
  if (!Array.isArray(raw)) return [];
  const devices: AuthDevice[] = [];
  for (const entry of raw) {
    if (entry === null || typeof entry !== "object") continue;
    const item = entry as Record<string, unknown>;
    const id =
      typeof item.id === "string" && item.id !== ""
        ? item.id
        : typeof item.device_id === "string" && item.device_id !== ""
          ? item.device_id
          : "";
    if (id === "") continue;
    const device: AuthDevice = {
      id,
      name:
        typeof item.name === "string" && item.name.trim() !== ""
          ? item.name
          : t("auth.device.unnamed"),
      client_type:
        typeof item.client_type === "string" ? item.client_type : "",
      trust_state:
        typeof item.trust_state === "string" ? item.trust_state : "pending",
    };
    const assurance = optionalNumber(item.assurance_level);
    if (assurance !== undefined) device.assurance_level = assurance;
    const lastSeen = optionalTimestamp(item.last_seen_at);
    if (lastSeen !== undefined) device.last_seen_at = lastSeen;
    const created = optionalTimestamp(item.created_at);
    if (created !== undefined) device.created_at = created;
    const keyState =
      item.key_state ?? item.device_key_state ?? item.key;
    if (keyState !== undefined) device.key_state = keyState;
    if (typeof item.current === "boolean") device.current = item.current;
    devices.push(device);
  }
  return devices;
}

/**
 * List registered devices. Secrets such as tokens or key material are never
 * requested or rendered; only display metadata is normalized.
 */
export async function listDevices(): Promise<AuthDevice[]> {
  const response = await authenticatedFetch("/api/v1/auth/devices", {
    method: "GET",
    cache: "no-store",
  });
  if (!response.ok) {
    const payload = await readErrorPayload(response);
    const code =
      typeof payload?.code === "string" && payload.code !== ""
        ? payload.code
        : undefined;
    const message =
      typeof payload?.message === "string" && payload.message.trim() !== ""
        ? payload.message
        : fallbackCommandMessage(response.status);
    clearBindingOnAuthError(code);
    throw new RequestError(message, response.status, code);
  }
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  return parseDeviceList(payload);
}

export async function renameDevice(id: string, name: string): Promise<void> {
  await command<{ ok?: boolean }>("device-rename", { id, name });
}

export async function revokeDevice(id: string): Promise<void> {
  await command<{ ok?: boolean }>("revoke-device", { id });
}

let inFlightRotation: Promise<void> | null = null;

/**
 * Rotate the session token and CSRF pair. Concurrent callers share a single
 * in-flight rotation so multiple tabs and requests never race the family.
 */
export function rotateSessionToken(): Promise<void> {
  if (inFlightRotation) return inFlightRotation;
  const run = async (): Promise<void> => {
    try {
      await command<{ ok?: boolean }>("rotate", {});
      const binding = getActiveDeviceBinding();
      broadcastSessionEvent("session_rotated", binding);
    } finally {
      inFlightRotation = null;
    }
  };
  const promise = run();
  inFlightRotation = promise;
  return promise;
}

export const DEFAULT_SESSION_ROTATION_INTERVAL_MS = 24 * 60 * 60 * 1000;

/**
 * Start periodic Level 1 session token rotation. Returns a cleanup function.
 * A Level 0 or unauthenticated client gets a no-op cleanup function.
 */
export function startPeriodicSessionRotation(
  intervalMs = DEFAULT_SESSION_ROTATION_INTERVAL_MS,
): () => void {
  if (getActiveDeviceBinding() === null || !isDeviceKeySupported()) {
    return () => {};
  }
  const period =
    Number.isFinite(intervalMs) && intervalMs > 0
      ? intervalMs
      : DEFAULT_SESSION_ROTATION_INTERVAL_MS;
  let timer: ReturnType<typeof setInterval> | null = null;
  let stopped = false;
  const stop = () => {
    if (stopped) return;
    stopped = true;
    if (timer !== null) {
      clearInterval(timer);
      timer = null;
    }
  };
  const tick = () => {
    if (stopped) return;
    if (getActiveDeviceBinding() === null) {
      stop();
      return;
    }
    void rotateSessionToken().catch(() => {
      // Failures are surfaced through device auth issues where applicable.
    });
  };
  timer = setInterval(tick, period);
  return stop;
}

export type DeviceRegisterOptionsResponse = {
  challenge: string;
  device_id: string;
  expires_in?: number;
  session_id?: string;
};

export type DeviceRegisterResponse = {
  device_id: string;
  session_id: string;
  assurance_level?: number;
  device_trusted?: boolean;
  ok?: boolean;
};

export type RegisterTrustedDeviceOptions = {
  name?: string;
  clientType?: string;
  /** Performs the UV step-up; called at most once per registration action. */
  stepUp?: () => Promise<void>;
};

function isStepUpRequired(failure: unknown): boolean {
  const code = authErrorCode(failure);
  return code === "step_up_required" || code === "reauth_required";
}

/**
 * Explicitly register this browser as a trusted device. The server issues a
 * session/action-bound challenge; a fresh non-extractable ES256 key signs the
 * registration proof and only the public JWK is sent. Never retries more than
 * once after a step-up requirement.
 */
export async function registerTrustedDevice(
  options: RegisterTrustedDeviceOptions | string = {},
  clientTypeArg?: string,
): Promise<DeviceRegisterResponse> {
  const resolved: RegisterTrustedDeviceOptions =
    typeof options === "string"
      ? { name: options, clientType: clientTypeArg }
      : options;
  if (!isDeviceKeySupported()) {
    throw new DeviceRegistrationError(
      "unsupported",
      deviceTrustKindMessage("unsupported") ?? t("auth.device.unsupported"),
    );
  }
  const name = (resolved.name ?? "").trim() || t("auth.device.defaultName");
  const clientType = (resolved.clientType ?? "").trim() || "web";
  const stepUp = resolved.stepUp ?? (() => passkey("reauth-options"));
  let stepUpAttempted = false;
  let lastFailure: unknown;

  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      const issued = await command<DeviceRegisterOptionsResponse>(
        "device-register-options",
        {},
      );
      if (
        typeof issued.challenge !== "string" ||
        issued.challenge === "" ||
        typeof issued.device_id !== "string" ||
        issued.device_id === ""
      ) {
        throw new DeviceRegistrationError(
          "invalid_options",
          t("auth.device.invalidOptions"),
        );
      }
      const sessionId =
        typeof issued.session_id === "string" && issued.session_id !== ""
          ? issued.session_id
          : (getActiveDeviceBinding()?.sessionId ?? "");
      if (sessionId === "") {
        throw new DeviceRegistrationError(
          "missing_session",
          t("auth.device.missingSession"),
        );
      }
      const record = await createPendingDeviceKey({
        deviceId: issued.device_id,
      });
      const proof = await signDeviceProof(record, {
        method: "POST",
        url: "/api/v1/auth/device-register",
        sessionId,
        challenge: issued.challenge,
      });
      const result = await command<DeviceRegisterResponse>("device-register", {
        name,
        client_type: clientType,
        key_id: record.keyId,
        public_key_jwk: record.publicKeyJwk,
        protection: "software_non_extractable",
        proof,
      });
      if (
        typeof result.device_id !== "string" ||
        result.device_id === "" ||
        typeof result.session_id !== "string" ||
        result.session_id === ""
      ) {
        throw new DeviceRegistrationError(
          "invalid_response",
          t("auth.device.invalidResponse"),
        );
      }
      // Persist only after the server confirmed the registration so a failed
      // attempt never overwrites the existing local key.
      await saveDeviceKeyRecord(record);
      setActiveDeviceBinding({
        deviceId: result.device_id,
        sessionId: result.session_id,
      });
      return result;
    } catch (failure) {
      lastFailure = failure;
      if (!stepUpAttempted && isStepUpRequired(failure)) {
        stepUpAttempted = true;
        await stepUp();
        continue;
      }
      throw failure;
    }
  }
  throw lastFailure ??
    new DeviceRegistrationError(
      "step_up_required",
      deviceTrustKindMessage("step_up") ?? t("auth.device.stepUp"),
    );
}

function bytes(value: string): ArrayBuffer {
  const raw = atob(value.replaceAll("-", "+").replaceAll("_", "/"));
  return Uint8Array.from(raw, (character) => character.charCodeAt(0)).buffer;
}

export async function passkey(action: string, body: unknown = {}, label?: string): Promise<void> {
  if (!window.PublicKeyCredential) {
    throw new Error(t("auth.passkey.unsupported"));
  }
  const register = action === "setup-options" || action === "register-options";
  const options = await command<{ publicKey: Record<string, unknown> }>(action, body);
  const publicKey = {
    ...options.publicKey,
    challenge: bytes(options.publicKey.challenge as string),
  };
  const decodeCredentials = (items: unknown) =>
    (items as { id: string; type: string }[] | undefined)?.map((item) => ({
      ...item,
      id: bytes(item.id),
    }));
  let credential: PublicKeyCredential | null;
  if (register) {
    const user = options.publicKey.user as { id: string; name: string; displayName: string };
    credential = (await navigator.credentials.create({
      publicKey: {
        ...publicKey,
        user: { ...user, id: bytes(user.id) },
        excludeCredentials: decodeCredentials(options.publicKey.excludeCredentials),
      } as PublicKeyCredentialCreationOptions,
    })) as PublicKeyCredential | null;
  } else {
    credential = (await navigator.credentials.get({
      publicKey: {
        ...publicKey,
        allowCredentials: decodeCredentials(options.publicKey.allowCredentials),
      } as PublicKeyCredentialRequestOptions,
    })) as PublicKeyCredential | null;
  }
  if (!credential) throw new Error(t("auth.passkey.cancelled"));
  const completeBody: Record<string, unknown> = { credential: credential.toJSON() };
  if (register && label) completeBody.label = label;
  await command("complete", completeBody);
}
