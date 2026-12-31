import { authenticatedFetch } from "./authApi.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

export type RuntimeInfo = {
  readonly debug: boolean;
  readonly git_hash: string | null;
};

export type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

const GIT_HASH_PATTERN = /^[0-9a-f]{6}$/;

export function debugBannerHash(info: RuntimeInfo | null | undefined): string | null {
  if (!info || info.debug !== true) return null;
  const hash = typeof info.git_hash === "string" ? info.git_hash.trim().toLowerCase() : "";
  return GIT_HASH_PATTERN.test(hash) ? hash : null;
}

export async function readRuntimeInfo(
  fetchImpl: FetchLike = fetch,
  signal?: AbortSignal,
): Promise<RuntimeInfo | null> {
  try {
    const response = await authenticatedFetch(
      "/api/v1/runtime",
      {
        method: "GET",
        cache: "no-store",
        signal,
      },
      { fetchImpl },
    );
    if (isSessionExpiredStatus(response.status)) expireSession();
    if (!response.ok) return null;
    const data: unknown = await response.json();
    if (!data || typeof data !== "object") return null;
    const record = data as { debug?: unknown; git_hash?: unknown };
    return {
      debug: record.debug === true,
      git_hash: typeof record.git_hash === "string" ? record.git_hash : null,
    };
  } catch {
    return null;
  }
}
