import { csrfToken } from "./authApi";
import { IntegrationRequestError, integrationErrorMessage } from "./integrations";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

export async function integrationApiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.method && init.method !== "GET" && init.method !== "HEAD") {
    headers.set("X-CSRF-Token", csrfToken());
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const response = await fetch(`/api/v1/integrations${path}`, {
    ...init,
    cache: "no-store",
    headers,
  });
  if (isSessionExpiredStatus(response.status)) expireSession();
  if (!response.ok) {
    let payload: unknown = null;
    try {
      payload = await response.json();
    } catch {
      // ignore non-JSON error body
    }
    const { code, message } = integrationErrorMessage(
      payload,
      "MCP 통합 요청을 처리할 수 없습니다.",
    );
    throw new IntegrationRequestError(code, message, response.status);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}
