// Pure, dependency-free notification helpers shared by UI and tests.

import { t } from "./i18n/store.ts";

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
    return {
      permission: "unsupported",
      supported: false,
      reason: t("push.reason.notBrowser"),
    };
  }
  if (!("Notification" in window) || !("serviceWorker" in navigator)) {
    return {
      permission: "unsupported",
      supported: false,
      reason: t("push.reason.unsupported"),
    };
  }
  if (!("PushManager" in window)) {
    return {
      permission: "unsupported",
      supported: false,
      reason: t("push.reason.noPushManager"),
    };
  }
  if (!window.isSecureContext) {
    return {
      permission: "unsupported",
      supported: false,
      reason: t("push.reason.insecure"),
    };
  }
  const permission = Notification.permission;
  return {
    permission,
    supported: true,
    reason:
      permission === "granted"
        ? t("push.reason.granted")
        : permission === "denied"
          ? t("push.reason.denied")
          : t("push.reason.default"),
  };
}
