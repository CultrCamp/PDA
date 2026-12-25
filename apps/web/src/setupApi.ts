import { csrfToken } from "./AuthGate";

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
    };
    redis: {
      host: string;
      port: number;
      database: number;
      has_password: boolean;
    } | null;
  };
};

export type ServerConnectionInput = {
  origin: string;
  timezone: string;
  postgres_dsn: string;
  redis_url: string | null;
};

export type ServerValidation = { valid: boolean; errors: SetupFieldError[] };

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

async function setupFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.method && init.method !== "GET" && init.method !== "HEAD") {
    headers.set("X-CSRF-Token", csrfToken());
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`/api/v1/setup${path}`, {
    ...init,
    cache: "no-store",
    headers,
  });
  if (!response.ok) {
    let code = "setup_request_failed";
    let message = "초기 설정 요청을 처리할 수 없습니다.";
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
  input: ServerConnectionInput,
): Promise<{ completed: boolean; schema_version: number }> {
  return setupFetch<{ completed: boolean; schema_version: number }>("/complete", {
    method: "POST",
    body: JSON.stringify(input),
  });
}
