// Low-level auth command helpers shared by the auth gate, security settings and
// the API clients that need the CSRF cookie token.

import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

const SESSION_ACTIONS: ReadonlySet<string> = new Set([
  "register-options",
  "reauth-options",
  "sessions",
  "credentials",
  "revoke-session",
  "revoke-all",
  "revoke-credential",
  "recovery-codes",
  "rotate",
  "logout",
]);

export function csrfToken(): string {
  return (
    document.cookie
      .split("; ")
      .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
      ?.split("=")[1] ?? ""
  );
}

export class RequestError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "RequestError";
    this.status = status;
  }
}

export async function command<T>(action: string, body: unknown = {}): Promise<T> {
  const response = await fetch(`/api/v1/auth/${action}`, {
    method: "POST",
    cache: "no-store",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken() },
    body: JSON.stringify(body),
  });
  if (isSessionExpiredStatus(response.status) && SESSION_ACTIONS.has(action)) {
    expireSession();
  }
  if (!response.ok) {
    throw new RequestError(
      response.status === 401
        ? "인증을 다시 확인해 주세요."
        : response.status === 429
          ? "잠시 기다린 뒤 다시 시도해 주세요."
          : "요청을 처리할 수 없습니다.",
      response.status,
    );
  }
  return response.json() as Promise<T>;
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
