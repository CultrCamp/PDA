import { authenticatedFetch, csrfToken, withDeviceProofHeaders } from "./authApi.ts";
import { getLocale, t } from "./i18n/store.ts";
import type { SupportedLocale } from "./i18n/types.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

export type SetupFieldError = { field: string; code: string; message: string };

export type SetupStatus = {
  completed: boolean;
  schema_version: number;
  config_file: string;
  config_error: string | null;
  provider_ready: boolean;
  server: {
    origin: string;
    timezone: string;
    auth_mode: "enforce" | "disabled";
    postgres: {
      host: string;
      port: number;
      database: string;
      username: string;
      has_password: boolean;
      sslmode: string | null;
    };
    redis: {
      host: string;
      port: number;
      database: number;
      username: string | null;
      has_password: boolean;
      tls: boolean;
    } | null;
  };
};

export type PostgresConnectionInput = {
  host: string;
  port: number;
  database: string;
  username: string;
  password: string | null;
  sslmode: string | null;
};

export type RedisConnectionInput = {
  host: string;
  port: number;
  database: number;
  username: string | null;
  password: string | null;
  tls: boolean;
};

export type ServerConnectionInput = {
  origin: string;
  timezone: string;
  postgres: PostgresConnectionInput;
  redis: RedisConnectionInput | null;
};

export type SystemFileIOInput = {
  adapter_type: "system_file_io";
  root_dir: string;
};

export type S3CompatibleInput = {
  adapter_type: "s3_compatible";
  endpoint: string;
  region: string;
  bucket: string;
  prefix: string;
  access_key_id: string;
  secret_access_key: string;
  path_style: boolean;
};

export type FileStorageInput = SystemFileIOInput | S3CompatibleInput;

export type BootstrapConnectionInput = ServerConnectionInput & {
  file_storage: FileStorageInput;
};

export type ServerValidation = { valid: boolean; errors: SetupFieldError[] };

export type BootstrapStatus = {
  required: boolean;
  schema_version: number;
  config_file: string;
  defaults: {
    origin: string;
    timezone: string;
    auth_mode: "enforce" | "disabled";
    file_storage: FileStorageInput;
  };
};

export type BootstrapComplete = {
  saved: boolean;
  schema_version: number;
  restarting: boolean;
};

export class SetupRequestError extends Error {
  constructor(
    public readonly code: string,
    message: string,
    public readonly status: number,
    public readonly fields: SetupFieldError[] = [],
  ) {
    super(message);
    this.name = "SetupRequestError";
  }
}

async function request<T>(url: string, init: RequestInit = {}): Promise<T> {
  const response = await authenticatedFetch(url, { ...init, cache: "no-store" });
  // Setup-token bootstrap errors are 401 too, but they are not session expiry.
  if (!url.startsWith("/api/v1/setup/bootstrap") && isSessionExpiredStatus(response.status)) {
    expireSession();
  }
  if (!response.ok) {
    let code = "setup_request_failed";
    let message = t("setup.requestFailed");
    let fields: SetupFieldError[] = [];
    try {
      const payload = (await response.json()) as {
        code?: string;
        message?: string;
        fields?: SetupFieldError[];
      };
      if (payload.code) code = payload.code;
      if (payload.message) message = payload.message;
      fields = payload.fields ?? [];
    } catch {
      // ignore non-JSON error body
    }
    throw new SetupRequestError(code, message, response.status, fields);
  }
  return (await response.json()) as T;
}

async function setupFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept-Language", getLocale());
  if (init.method && init.method !== "GET" && init.method !== "HEAD") {
    headers.set("X-CSRF-Token", csrfToken());
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return request<T>(`/api/v1/setup${path}`, { ...init, headers });
}

async function bootstrapFetch<T>(
  path: string,
  token: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("X-Setup-Token", token);
  headers.set("Accept-Language", getLocale());
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return request<T>(`/api/v1/setup/bootstrap${path}`, { ...init, headers });
}

export async function readBootstrapStatus(): Promise<BootstrapStatus | null> {
  const url = "/api/v1/setup/bootstrap/status";
  const headers = await withDeviceProofHeaders("GET", url);
  headers.set("Accept-Language", getLocale());
  const response = await fetch(url, { cache: "no-store", headers });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(t("setup.statusError"));
  return (await response.json()) as BootstrapStatus;
}

export function validateBootstrapConnection(
  token: string,
  input: BootstrapConnectionInput,
): Promise<ServerValidation> {
  return bootstrapFetch<ServerValidation>("/validate", token, {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function completeBootstrapConnection(
  token: string,
  input: BootstrapConnectionInput,
  locale: SupportedLocale = getLocale(),
): Promise<BootstrapComplete> {
  return bootstrapFetch<BootstrapComplete>("/complete", token, {
    method: "POST",
    body: JSON.stringify({ ...input, locale }),
  });
}

export function readSetupStatus(): Promise<SetupStatus> {
  return setupFetch<SetupStatus>("/status");
}

export function validateServerConnection(
  input: ServerConnectionInput,
): Promise<ServerValidation> {
  return setupFetch<ServerValidation>("/server/validate", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

export function completeSetup(
  input: ServerConnectionInput | null,
): Promise<{ completed: boolean; schema_version: number }> {
  return setupFetch<{ completed: boolean; schema_version: number }>("/complete", {
    method: "POST",
    body: input ? JSON.stringify(input) : undefined,
  });
}
