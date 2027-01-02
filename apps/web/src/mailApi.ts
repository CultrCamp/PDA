import { authenticatedFetch, csrfToken, passkey } from "./authApi.ts";
import { t } from "./i18n/store.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";
import type { IntegrationItem } from "./integrations.ts";

export { readMailAllowlist } from "./notifications.ts";

const STEP_UP_CODES: ReadonlySet<string> = new Set([
  "step_up_required",
  "reauth_required",
]);

type MailReauth = () => Promise<void>;

let mailReauth: MailReauth = () => passkey("reauth-options");

/** Test hook: replace the Passkey step-up callback used after a 403 challenge. */
export function setMailReauthHandler(handler: MailReauth | null): void {
  mailReauth = handler ?? (() => passkey("reauth-options"));
}

export type MailAccountMode = "smtp_imap" | "smtp" | "imap";

export type MailAccess = {
  read: boolean;
  write: boolean;
};

export type MailEndpointView = {
  host: string | null;
  port: number | null;
  tls: boolean;
  username_set: boolean;
  password_set: boolean;
};

export type MailAccountItem = {
  id: string;
  label: string;
  mode: MailAccountMode;
  enabled: boolean;
  access: MailAccess;
  smtp: MailEndpointView;
  imap: MailEndpointView;
  created_at: string;
  updated_at: string;
};

export type MailEndpointCreatePayload = {
  host: string;
  port: number;
  tls: boolean;
  username?: string;
  password?: string;
};

export type MailEndpointUpdatePayload = {
  host?: string;
  port?: number;
  tls?: boolean;
  username?: string;
  password?: string;
  clear_credentials?: boolean;
};

export type MailAccountCreatePayload = {
  label: string;
  mode: MailAccountMode;
  enabled: boolean;
  access: MailAccess;
  smtp?: MailEndpointCreatePayload;
  imap?: MailEndpointCreatePayload;
};

export type MailAccountUpdatePayload = {
  label?: string;
  mode?: MailAccountMode;
  enabled?: boolean;
  access?: MailAccess;
  smtp?: MailEndpointUpdatePayload;
  imap?: MailEndpointUpdatePayload;
};

export type MailMCPCreatePayload = {
  label: string;
  account_ids: string[];
  enabled: boolean;
};

export type MailMCPUpdatePayload = {
  label?: string;
  account_ids?: string[];
  enabled?: boolean;
};

export class MailRequestError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(code: string, message: string, status: number) {
    super(message);
    this.name = "MailRequestError";
    this.code = code;
    this.status = status;
  }
}

async function mailFailure(response: Response): Promise<{ code: string; message: string }> {
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    // ignore non-JSON error body
  }
  const body =
    payload && typeof payload === "object"
      ? (payload as { code?: unknown; message?: unknown })
      : {};
  const code =
    typeof body.code === "string" && body.code ? body.code : "mail_request_failed";
  const message =
    typeof body.message === "string" && body.message
      ? body.message
      : t("integrations.mail.error.requestFailed");
  return { code, message };
}

async function sendMailRequest(path: string, init: RequestInit): Promise<Response> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (method !== "GET" && method !== "HEAD") {
    headers.set("X-CSRF-Token", csrfToken());
  }
  if (init.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await authenticatedFetch(`/api/v1/mail${path}`, {
    ...init,
    cache: "no-store",
    headers,
  });
  if (isSessionExpiredStatus(response.status)) expireSession();
  return response;
}

async function readMailResponse<T>(response: Response): Promise<T> {
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

async function mailRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const isMutation = method !== "GET" && method !== "HEAD";
  let response = await sendMailRequest(path, init);
  if (!response.ok) {
    let failure = await mailFailure(response);
    if (isMutation && response.status === 403 && STEP_UP_CODES.has(failure.code)) {
      // Mail mutations are sensitive routes: the server answers
      // step_up_required when recent WebAuthn UV is missing. Ask for the
      // Passkey step-up once, then retry with the rotated CSRF token.
      await mailReauth();
      response = await sendMailRequest(path, init);
      if (response.ok) return readMailResponse<T>(response);
      failure = await mailFailure(response);
    }
    throw new MailRequestError(failure.code, failure.message, response.status);
  }
  return readMailResponse<T>(response);
}

export async function listMailAccounts(signal?: AbortSignal): Promise<MailAccountItem[]> {
  const page = await mailRequest<{ items: MailAccountItem[] }>("/accounts", { signal });
  return page.items;
}

export async function createMailAccount(
  payload: MailAccountCreatePayload,
): Promise<MailAccountItem> {
  return mailRequest<MailAccountItem>("/accounts", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateMailAccount(
  id: string,
  patch: MailAccountUpdatePayload,
): Promise<MailAccountItem> {
  return mailRequest<MailAccountItem>(`/accounts/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

export async function deleteMailAccount(id: string): Promise<{ deleted: boolean }> {
  return mailRequest<{ deleted: boolean }>(`/accounts/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

export async function createMailMCP(
  payload: MailMCPCreatePayload,
): Promise<IntegrationItem> {
  return mailRequest<IntegrationItem>("/mcp", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateMailMCP(
  integrationId: string,
  patch: MailMCPUpdatePayload,
): Promise<IntegrationItem> {
  return mailRequest<IntegrationItem>(`/mcp/${encodeURIComponent(integrationId)}`, {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

export async function addMailAllowlist(
  address: string,
): Promise<{ addresses: string[] }> {
  return mailRequest<{ addresses: string[] }>("/allowlist", {
    method: "POST",
    body: JSON.stringify({ address }),
  });
}

export async function removeMailAllowlist(
  address: string,
): Promise<{ addresses: string[] }> {
  const params = new URLSearchParams({ address });
  return mailRequest<{ addresses: string[] }>(`/allowlist?${params.toString()}`, {
    method: "DELETE",
  });
}
