import { authenticatedFetch } from "../authApi.ts";
import { subscribeLocale, t } from "../i18n/store.ts";
import { expireSession, isSessionExpiredStatus } from "../sessionExpiry.ts";

export const VISION_FRAME_TIMEOUT_MS = 12_000;
export let VISION_UNAVAILABLE_MESSAGE = t("capture.vision.unavailable");
export let VISION_FAILURE_MESSAGE = t("capture.vision.failure");

subscribeLocale(() => {
  VISION_UNAVAILABLE_MESSAGE = t("capture.vision.unavailable");
  VISION_FAILURE_MESSAGE = t("capture.vision.failure");
});

export type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

export type VisionCapabilities = {
  available: boolean;
  [key: string]: unknown;
};

export type FrameSource = "camera" | "screen";

export type AnalyzeFrameInput = {
  schema_version: 1;
  capture_session_id: string;
  frame_seq: number;
  source: FrameSource;
  conversation_id: string;
  turn_idempotency_key: string;
  mime: string;
  image_base64: string;
};

export type FrameAnalysisResult = {
  schema_version?: number;
  summary?: string;
  text?: string;
  [key: string]: unknown;
};

export class VisionRequestError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, message: string, code: string) {
    super(message);
    this.name = "VisionRequestError";
    this.status = status;
    this.code = code;
  }
}

export function visionFailureMessage(code: string | null | undefined): string {
  if (code === "vision_unavailable") return t("capture.vision.unavailable");
  return t("capture.vision.failure");
}

// Matches the CSRF cookie contract used by chat.ts/authApi.ts without pulling
// in browser-only auth helpers at module load time.
function csrfToken(): string {
  if (typeof document === "undefined") return "";
  return (
    document.cookie
      .split("; ")
      .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
      ?.split("=")[1] ?? ""
  );
}

function csrfHeaders(extra?: Record<string, string>): Headers {
  const headers = new Headers(extra);
  headers.set("X-CSRF-Token", csrfToken());
  return headers;
}

export async function readVisionCapabilities(
  fetchImpl: FetchLike = fetch,
  signal?: AbortSignal,
): Promise<VisionCapabilities> {
  try {
    const url = "/api/v1/vision/capabilities";
    const response = await authenticatedFetch(
      url,
      {
        method: "GET",
        cache: "no-store",
        headers: csrfHeaders(),
        signal,
      },
      { fetchImpl },
    );
    if (isSessionExpiredStatus(response.status)) expireSession();
    if (!response.ok) return { available: false };
    const data = (await response.json()) as Partial<VisionCapabilities> | null;
    if (!data || typeof data !== "object" || data.available !== true) {
      return { available: false };
    }
    return { ...data, available: true };
  } catch {
    return { available: false };
  }
}

export async function analyzeFrame(
  input: AnalyzeFrameInput,
  fetchImpl: FetchLike = fetch,
  signal?: AbortSignal,
): Promise<FrameAnalysisResult> {
  const deadline = AbortSignal.timeout(VISION_FRAME_TIMEOUT_MS);
  const combined = signal ? AbortSignal.any([signal, deadline]) : deadline;
  const payload: AnalyzeFrameInput = {
    schema_version: 1,
    capture_session_id: input.capture_session_id,
    frame_seq: input.frame_seq,
    source: input.source,
    conversation_id: input.conversation_id,
    turn_idempotency_key: input.turn_idempotency_key,
    mime: input.mime,
    image_base64: input.image_base64,
  };

  let response: Response;
  try {
    const url = "/api/v1/vision/frames";
    response = await authenticatedFetch(
      url,
      {
        method: "POST",
        cache: "no-store",
        headers: csrfHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(payload),
        signal: combined,
      },
      { fetchImpl },
    );
  } catch (error) {
    const code = signal?.aborted
      ? "aborted"
      : error instanceof Error && error.name === "TimeoutError"
        ? "timeout"
        : "network_error";
    throw new VisionRequestError(0, visionFailureMessage(code), code);
  }

  if (isSessionExpiredStatus(response.status)) expireSession();
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as {
      code?: unknown;
      message?: unknown;
    };
    const code = typeof body.code === "string" && body.code ? body.code : "request_error";
    throw new VisionRequestError(response.status, visionFailureMessage(code), code);
  }

  try {
    return (await response.json()) as FrameAnalysisResult;
  } catch {
    throw new VisionRequestError(
      response.status,
      t("capture.vision.failure"),
      "invalid_response",
    );
  }
}

export async function cancelCaptureSession(
  sessionId: string,
  fetchImpl: FetchLike = fetch,
): Promise<void> {
  try {
    const url = `/api/v1/vision/frames/sessions/${encodeURIComponent(sessionId)}`;
    const response = await authenticatedFetch(
      url,
      {
        method: "DELETE",
        cache: "no-store",
        keepalive: true,
        headers: csrfHeaders(),
      },
      { fetchImpl },
    );
    if (isSessionExpiredStatus(response.status)) expireSession();
  } catch {
    // Best-effort cleanup: never retried.
  }
}
