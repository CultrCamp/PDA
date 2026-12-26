// Pure, dependency-free notification helpers shared by UI and tests.

export type PushPermissionState = "granted" | "denied" | "default" | "unsupported";

export type PushSupport = {
  permission: PushPermissionState;
  supported: boolean;
  reason: string;
};

const MAX_DEEP_LINK_LENGTH = 2048;

function hasControlChar(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code < 0x20 || code === 0x7f) return true;
  }
  return false;
}

function hasDotSegment(pathPart: string): boolean {
  return pathPart.split("/").some((segment) => segment === "." || segment === "..");
}

export function isAllowlistedDeepLink(value: string | null | undefined): value is string {
  if (typeof value !== "string" || value.length === 0) return false;
  if (value.length > MAX_DEEP_LINK_LENGTH) return false;
  if (!value.startsWith("/") || value.startsWith("//")) return false;
  if (value.includes("\\")) return false;
  if (hasControlChar(value)) return false;
  const pathPart = value.split(/[?#]/, 1)[0];
  if (pathPart !== "/app" && !pathPart.startsWith("/app/")) return false;
  if (hasDotSegment(pathPart)) return false;
  let decoded: string;
  try {
    decoded = decodeURIComponent(pathPart);
  } catch {
    return false;
  }
  if (hasDotSegment(decoded)) return false;
  return true;
}

export function safeReturnPath(pathname: string, search = "", hash = ""): string {
  const candidate = `${pathname}${search}${hash}`;
  return isAllowlistedDeepLink(candidate) ? candidate : "/app";
}

export function urlBase64ToUint8Array(value: string): Uint8Array<ArrayBuffer> {
  const padding = "=".repeat((4 - (value.length % 4)) % 4);
  const base64 = (value + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const bytes = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
  return bytes;
}

export function readPushSupport(): PushSupport {
  if (typeof window === "undefined") {
    return { permission: "unsupported", supported: false, reason: "브라우저 환경이 아닙니다." };
  }
  if (!("Notification" in window) || !("serviceWorker" in navigator)) {
    return {
      permission: "unsupported",
      supported: false,
      reason: "이 브라우저에서는 Web Push가 지원되지 않습니다. 인박스에서 알림을 확인할 수 있습니다.",
    };
  }
  if (!("PushManager" in window)) {
    return {
      permission: "unsupported",
      supported: false,
      reason: "PushManager를 지원하지 않습니다. 인박스에서 알림을 확인할 수 있습니다.",
    };
  }
  if (!window.isSecureContext) {
    return {
      permission: "unsupported",
      supported: false,
      reason: "HTTPS 연결이 아니어서 Web Push를 사용할 수 없습니다. 인박스에서 확인해 주세요.",
    };
  }
  const permission = Notification.permission;
  return {
    permission,
    supported: true,
    reason:
      permission === "granted"
        ? "브라우저 알림이 허용되어 있습니다."
        : permission === "denied"
          ? "알림 권한이 거부되었습니다. 브라우저 설정에서 허용하거나 인박스에서 확인하세요."
          : "알림 권한을 허용하면 백그라운드에서도 알림을 받을 수 있습니다.",
  };
}
