import { authenticatedFetch, csrfToken } from "./authApi.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";
import { ko } from "./i18n/catalogs/ko.ts";
import { isSupportedLocale } from "./i18n/types.ts";
import type { SupportedLocale } from "./i18n/types.ts";

export type ServerLocaleView = {
  locale: SupportedLocale | null;
  version: number | null;
  supported: SupportedLocale[];
};

export type ServerLocaleUpdateView = {
  locale: SupportedLocale;
  version: number;
};

export type ServerLocaleFieldError = {
  field: string;
  code: string;
  message: string;
};

export type ServerLocaleUpdateInput = {
  locale: SupportedLocale;
  expected_version: number;
};

export class ServerLocaleRequestError extends Error {
  constructor(
    public readonly code: string,
    message: string,
    public readonly status: number,
    public readonly fields: ServerLocaleFieldError[] = [],
    public readonly hasServerMessage: boolean = false,
  ) {
    super(message);
    this.name = "ServerLocaleRequestError";
  }

  fieldMessage(field: string): string | undefined {
    return this.fields.find((item) => item.field === field)?.message;
  }
}

function parseFieldErrors(value: unknown): ServerLocaleFieldError[] {
  if (!Array.isArray(value)) return [];
  const fields: ServerLocaleFieldError[] = [];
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

function parseSupported(value: unknown): SupportedLocale[] | null {
  if (!Array.isArray(value)) return null;
  const supported: SupportedLocale[] = [];
  for (const item of value) {
    if (!isSupportedLocale(item)) return null;
    supported.push(item);
  }
  return supported;
}

function isAbortError(error: unknown): boolean {
  return (
    error !== null &&
    typeof error === "object" &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

function invalidResponse(status: number): ServerLocaleRequestError {
  return new ServerLocaleRequestError(
    "invalid_response",
    ko["server.locale.invalidResponse"],
    status,
  );
}

async function parseLocaleView(response: Response): Promise<ServerLocaleView> {
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    throw invalidResponse(response.status);
  }
  if (payload === null || typeof payload !== "object") {
    throw invalidResponse(response.status);
  }
  const record = payload as Record<string, unknown>;
  const locale = record.locale;
  const version = record.version;
  const supported = parseSupported(record.supported);
  if (supported === null) throw invalidResponse(response.status);
  if (locale !== null && !isSupportedLocale(locale)) {
    throw invalidResponse(response.status);
  }
  if (version !== null) {
    if (
      typeof version !== "number" ||
      !Number.isInteger(version) ||
      version < 0
    ) {
      throw invalidResponse(response.status);
    }
  }
  if ((locale === null) !== (version === null)) {
    throw invalidResponse(response.status);
  }
  return {
    locale: locale as SupportedLocale | null,
    version: version as number | null,
    supported,
  };
}

async function parseUpdateView(response: Response): Promise<ServerLocaleUpdateView> {
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    throw invalidResponse(response.status);
  }
  if (payload === null || typeof payload !== "object") {
    throw invalidResponse(response.status);
  }
  const record = payload as Record<string, unknown>;
  if (
    !isSupportedLocale(record.locale) ||
    typeof record.version !== "number" ||
    !Number.isInteger(record.version) ||
    record.version < 0
  ) {
    throw invalidResponse(response.status);
  }
  return { locale: record.locale, version: record.version };
}

async function readError(response: Response): Promise<ServerLocaleRequestError> {
  let code = "server_locale_request_failed";
  let message: string = ko["server.locale.requestFailed"];
  let hasServerMessage = false;
  let fields: ServerLocaleFieldError[] = [];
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
        hasServerMessage = true;
      }
      fields = parseFieldErrors(payload.fields);
    }
  } catch {
    // Non-JSON error body: keep the fallback envelope.
  }
  return new ServerLocaleRequestError(code, message, response.status, fields, hasServerMessage);
}

export async function readServerLocale(
  signal?: AbortSignal,
): Promise<ServerLocaleView> {
  let response: Response;
  try {
    response = await fetch("/api/v1/settings/locale", {
      method: "GET",
      cache: "no-store",
      signal,
    });
  } catch (error) {
    if (signal?.aborted || isAbortError(error)) throw error;
    throw new ServerLocaleRequestError(
      "network_error",
      ko["server.locale.networkError"],
      0,
    );
  }
  if (isSessionExpiredStatus(response.status)) expireSession();
  if (!response.ok) throw await readError(response);
  return parseLocaleView(response);
}

export async function updateServerLocale(
  input: ServerLocaleUpdateInput,
): Promise<ServerLocaleUpdateView> {
  let response: Response;
  try {
    response = await authenticatedFetch("/api/v1/settings/locale", {
      method: "PUT",
      cache: "no-store",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken(),
      },
      body: JSON.stringify({
        locale: input.locale,
        expected_version: input.expected_version,
      }),
    });
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ServerLocaleRequestError(
      "network_error",
      ko["server.locale.networkError"],
      0,
    );
  }
  if (isSessionExpiredStatus(response.status)) expireSession();
  if (!response.ok) throw await readError(response);
  return parseUpdateView(response);
}
