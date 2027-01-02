import { authenticatedFetch, csrfToken } from "./authApi.ts";
import { t } from "./i18n/store.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

export type ServerTimezoneView = {
  timezone: string;
  version: number;
};

export type ServerTimezoneFieldError = {
  field: string;
  code: string;
  message: string;
};

export type ServerTimezoneUpdateInput = {
  timezone: string;
  expected_version: number;
};

export class ServerTimezoneRequestError extends Error {
  constructor(
    public readonly code: string,
    message: string,
    public readonly status: number,
    public readonly fields: ServerTimezoneFieldError[] = [],
  ) {
    super(message);
    this.name = "ServerTimezoneRequestError";
  }

  fieldMessage(field: string): string | undefined {
    return this.fields.find((item) => item.field === field)?.message;
  }
}

function parseFieldErrors(value: unknown): ServerTimezoneFieldError[] {
  if (!Array.isArray(value)) return [];
  const fields: ServerTimezoneFieldError[] = [];
  for (const item of value) {
    if (item === null || typeof item !== "object") continue;
    const record = item as Record<string, unknown>;
    if (
      typeof record.field === "string" &&
      typeof record.code === "string" &&
      typeof record.message === "string"
    ) {
      fields.push({
        field: record.field,
        code: record.code,
        message: record.message,
      });
    }
  }
  return fields;
}

function isAbortError(error: unknown): boolean {
  return (
    error !== null &&
    typeof error === "object" &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

async function parseView(response: Response): Promise<ServerTimezoneView> {
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    throw new ServerTimezoneRequestError(
      "invalid_response",
      t("server.timezone.api.invalidResponse"),
      response.status,
    );
  }
  if (payload === null || typeof payload !== "object") {
    throw new ServerTimezoneRequestError(
      "invalid_response",
      t("server.timezone.api.invalidResponse"),
      response.status,
    );
  }
  const record = payload as Record<string, unknown>;
  if (
    typeof record.timezone !== "string" ||
    !Number.isInteger(record.version) ||
    (record.version as number) < 0
  ) {
    throw new ServerTimezoneRequestError(
      "invalid_response",
      t("server.timezone.api.invalidResponse"),
      response.status,
    );
  }
  return { timezone: record.timezone, version: record.version as number };
}

async function request(
  url: string,
  init: RequestInit = {},
  signal?: AbortSignal,
): Promise<ServerTimezoneView> {
  let response: Response;
  try {
    response = await authenticatedFetch(url, { ...init, cache: "no-store" });
  } catch (error) {
    if (signal?.aborted || isAbortError(error)) throw error;
    throw new ServerTimezoneRequestError(
      "network_error",
      t("server.timezone.api.networkError"),
      0,
    );
  }

  if (isSessionExpiredStatus(response.status)) expireSession();
  if (!response.ok) {
    let code = "server_timezone_request_failed";
    let message = t("server.timezone.api.requestFailed");
    let fields: ServerTimezoneFieldError[] = [];
    try {
      const payload = (await response.json()) as {
        code?: unknown;
        message?: unknown;
        fields?: unknown;
      };
      if (payload !== null && typeof payload === "object") {
        if (typeof payload.code === "string" && payload.code !== "") {
          code = payload.code;
        }
        if (typeof payload.message === "string" && payload.message !== "") {
          message = payload.message;
        }
        fields = parseFieldErrors(payload.fields);
      }
    } catch {
      // Non-JSON error body: keep the fallback envelope.
    }
    throw new ServerTimezoneRequestError(code, message, response.status, fields);
  }

  return parseView(response);
}

export function readServerTimezone(signal?: AbortSignal): Promise<ServerTimezoneView> {
  return request("/api/v1/settings/timezone", { method: "GET", signal }, signal);
}

export function updateServerTimezone(
  input: ServerTimezoneUpdateInput,
): Promise<ServerTimezoneView> {
  return request("/api/v1/settings/timezone", {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-CSRF-Token": csrfToken(),
    },
    body: JSON.stringify({
      timezone: input.timezone,
      expected_version: input.expected_version,
    }),
  });
}
