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
import type { DeviceKeyEnvironment } from "./deviceKey.ts";

export { DEVICE_PROOF_HEADER } from "./deviceKey.ts";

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

const DEVICE_TRUST_MESSAGES: Record<DeviceTrustErrorKind, string> = {
  device_proof:
    "이 기기의 인증 정보를 확인할 수 없습니다. 이 기기를 다시 신뢰 등록해 주세요.",
  step_up: "본인 확인이 필요합니다. Passkey로 다시 확인해 주세요.",
  trust_expired:
    "기기 신뢰가 만료되었습니다. 다시 로그인한 뒤 이 기기를 신뢰 등록해 주세요.",
  revoked: "이 기기의 신뢰가 해제되었습니다. 다시 로그인해 주세요.",
  unsupported:
    "이 브라우저에서는 기기 신뢰 등록을 사용할 수 없습니다. 임시 세션으로 계속 사용할 수 있습니다.",
  missing: "기기 키를 찾을 수 없습니다. 다시 로그인해 주세요.",
};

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

export function deviceTrustKindMessage(
  kind: DeviceTrustErrorKind | null | undefined,
): string | null {
  return kind ? DEVICE_TRUST_MESSAGES[kind] : null;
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

export type DeviceProofHeaderOptions = DeviceKeyEnvironment & {
  nowMs?: number;
  challenge?: string;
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

export async function authenticatedFetch(
  input: RequestInfo | URL,
  init: RequestInit = {},
  options: DeviceProofHeaderOptions = {},
): Promise<Response> {
  const request = isRequest(input) ? input : null;
  const url = request
    ? request.url
    : input instanceof URL
      ? input.href
      : String(input);
  const method = (init.method ?? request?.method ?? "GET").toUpperCase();
  const headers = new Headers(request?.headers);
  new Headers(init.headers).forEach((value, key) => headers.set(key, value));
  if (method !== "GET" && method !== "HEAD") {
    headers.set("X-CSRF-Token", csrfToken());
  }
  const proofHeaders = await withDeviceProofHeaders(method, url, headers, options);
  const response = await fetch(input, { ...init, headers: proofHeaders });
  if (response.status === 401) {
    try {
      const payload = await readErrorPayload(response.clone());
      const code =
        typeof payload?.code === "string" && payload.code !== ""
          ? payload.code
          : undefined;
      await handleDeviceAuthFailure(code, options);
    } catch {
      // An unreadable error body must not hide the original 401 response.
    }
  }
  return response;
}

async function handleDeviceAuthFailure(
  code: string | undefined,
  options: DeviceProofHeaderOptions,
): Promise<void> {
  if (code === "device_revoked") {
    setActiveDeviceBinding(null);
    emitDeviceAuthIssue("revoked");
    return;
  }
  if (code === "device_trust_expired") {
    setActiveDeviceBinding(null);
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
    ? "인증을 다시 확인해 주세요."
    : status === 429
      ? "잠시 기다린 뒤 다시 시도해 주세요."
      : "요청을 처리할 수 없습니다.";
}

const BINDING_CLEARING_ACTIONS = new Set([
  "logout",
  "revoke-all",
  "revoke-session",
  "revoke-credential",
  "recover",
]);

function clearBindingAfterCommand(action: string, body: unknown): void {
  if (!BINDING_CLEARING_ACTIONS.has(action)) return;
  if (action === "revoke-session") {
    const id =
      body !== null && typeof body === "object"
        ? (body as { id?: unknown }).id
        : undefined;
    const binding = getActiveDeviceBinding();
    // Revoking a different session must keep the active device binding.
    if (binding && typeof id === "string" && id !== binding.sessionId) return;
  }
  setActiveDeviceBinding(null);
}

function clearBindingOnAuthError(code: string | undefined): void {
  if (
    code === "device_revoked" ||
    code === "session_missing" ||
    code === "session_revoked" ||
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
      DEVICE_TRUST_MESSAGES.unsupported,
    );
  }
  const name = (resolved.name ?? "").trim() || "이 기기";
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
          "기기 신뢰 등록 정보를 받을 수 없습니다.",
        );
      }
      const sessionId =
        typeof issued.session_id === "string" && issued.session_id !== ""
          ? issued.session_id
          : (getActiveDeviceBinding()?.sessionId ?? "");
      if (sessionId === "") {
        throw new DeviceRegistrationError(
          "missing_session",
          "인증을 다시 확인해 주세요.",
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
          "기기 신뢰 등록을 완료할 수 없습니다.",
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
  throw lastFailure ?? new DeviceRegistrationError("step_up_required", DEVICE_TRUST_MESSAGES.step_up);
}

function bytes(value: string): ArrayBuffer {
  const raw = atob(value.replaceAll("-", "+").replaceAll("_", "/"));
  return Uint8Array.from(raw, (character) => character.charCodeAt(0)).buffer;
}

export async function passkey(action: string, body: unknown = {}, label?: string): Promise<void> {
  if (!window.PublicKeyCredential) {
    throw new Error(
      "이 브라우저에서는 Passkey를 사용할 수 없습니다. 지원 브라우저 또는 복구 코드를 이용해 주세요.",
    );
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
  if (!credential) throw new Error("Passkey 인증이 취소되었습니다.");
  const completeBody: Record<string, unknown> = { credential: credential.toJSON() };
  if (register && label) completeBody.label = label;
  await command("complete", completeBody);
}
