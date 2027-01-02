import { authenticatedFetch, csrfToken, passkey } from "./authApi.ts";
import { t } from "./i18n/store.ts";
import { IntegrationRequestError, integrationErrorMessage } from "./integrations";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

const STEP_UP_CODES: ReadonlySet<string> = new Set([
  "step_up_required",
  "reauth_required",
]);

async function sendIntegrationRequest(
  path: string,
  init: RequestInit,
): Promise<Response> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (method !== "GET" && method !== "HEAD") {
    headers.set("X-CSRF-Token", csrfToken());
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const url = `/api/v1/integrations${path}`;
  const response = await authenticatedFetch(url, {
    ...init,
    cache: "no-store",
    headers,
  });
  if (isSessionExpiredStatus(response.status)) expireSession();
  return response;
}

async function integrationFailure(response: Response): Promise<{
  code: string;
  message: string;
}> {
  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    // ignore non-JSON error body
  }
  return integrationErrorMessage(
    payload,
    t("integrations.error.requestFailed"),
  );
}

async function readIntegrationResponse<T>(response: Response): Promise<T> {
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export async function integrationApiFetch<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  let response = await sendIntegrationRequest(path, init);
  if (!response.ok) {
    let failure = await integrationFailure(response);
    if (STEP_UP_CODES.has(failure.code)) {
      // Integration mutations are sensitive routes: the server answers
      // step_up_required when recent WebAuthn UV is missing. Ask for the
      // Passkey step-up once, then retry with the rotated CSRF token.
      await passkey("reauth-options");
      response = await sendIntegrationRequest(path, init);
      if (response.ok) return readIntegrationResponse<T>(response);
      failure = await integrationFailure(response);
    }
    throw new IntegrationRequestError(failure.code, failure.message, response.status);
  }
  return readIntegrationResponse<T>(response);
}
