import { t } from "./i18n/store.ts";

export const PWA_CACHE_PREFIX = "pda-shell-";

export type SyncStatusLabel = string;

export interface SyncStatusInput {
  readonly online: boolean;
  readonly connected: boolean;
  readonly synced: boolean;
  readonly reconnecting?: boolean;
}

export function syncStatusLabel({
  online,
  connected,
  synced,
  reconnecting = false,
}: SyncStatusInput): SyncStatusLabel {
  if (!online) return t("pwa.sync.offline");
  if (!connected) {
    return reconnecting ? t("pwa.sync.reconnecting") : t("pwa.sync.disconnected");
  }
  if (!synced) return t("pwa.sync.checking");
  return t("pwa.sync.latest");
}

export type InstallSupportStatus =
  | "installed"
  | "prompt-ready"
  | "ios-manual"
  | "unsupported";

export interface InstallSupportInfo {
  readonly status: InstallSupportStatus;
  readonly label: string;
  readonly guidance: string;
}

export interface InstallEnvironment {
  readonly standalone: boolean;
  readonly hasPromptEvent: boolean;
  readonly userAgent: string;
  readonly isSecureContext: boolean;
  readonly serviceWorkerSupported: boolean;
}

export interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed"; platform: string }>;
}

export function isCacheableShellPath(pathname: string): boolean {
  if (
    pathname.startsWith("/api/") ||
    pathname.startsWith("/health/") ||
    pathname === "/sw.js"
  ) {
    return false;
  }
  return (
    pathname === "/" ||
    pathname === "/index.html" ||
    pathname === "/manifest.webmanifest" ||
    pathname.startsWith("/assets/") ||
    pathname.startsWith("/icons/")
  );
}

export function shouldCacheResponse(
  request: { method: string; url: string },
  response: {
    ok: boolean;
    status: number;
    type?: string;
    headers: { get(name: string): string | null };
  },
  origin: string,
): boolean {
  if (request.method !== "GET" || !response.ok || response.status !== 200) {
    return false;
  }
  if (response.type && response.type !== "basic") {
    return false;
  }
  let parsed: URL;
  try {
    parsed = new URL(request.url, origin);
  } catch {
    return false;
  }
  if (parsed.origin !== origin || !isCacheableShellPath(parsed.pathname)) {
    return false;
  }
  const cacheControl = (response.headers.get("cache-control") ?? "").toLowerCase();
  if (cacheControl.includes("no-store") || cacheControl.includes("private")) {
    return false;
  }
  return true;
}

export function detectInstallSupport(env: InstallEnvironment): InstallSupportInfo {
  if (env.standalone) {
    return {
      status: "installed",
      label: t("pwa.install.installedLabel"),
      guidance: t("pwa.install.installedGuidance"),
    };
  }
  if (env.hasPromptEvent) {
    return {
      status: "prompt-ready",
      label: t("pwa.install.promptReadyLabel"),
      guidance: t("pwa.install.promptReadyGuidance"),
    };
  }
  const isIos = /iphone|ipad|ipod/i.test(env.userAgent);
  const isSafari = /safari/i.test(env.userAgent) && !/crios|fxios|edgios/i.test(env.userAgent);
  if (isIos && isSafari && env.isSecureContext) {
    return {
      status: "ios-manual",
      label: t("pwa.install.iosManualLabel"),
      guidance: t("pwa.install.iosManualGuidance"),
    };
  }
  return {
    status: "unsupported",
    label: t("pwa.install.unsupportedLabel"),
    guidance: env.isSecureContext
      ? t("pwa.install.unsupportedGuidance")
      : t("pwa.install.unsupportedGuidanceInsecure"),
  };
}

export function readCurrentInstallEnvironment(hasPromptEvent: boolean): InstallEnvironment {
  if (typeof window === "undefined") {
    return {
      standalone: false,
      hasPromptEvent,
      userAgent: "",
      isSecureContext: false,
      serviceWorkerSupported: false,
    };
  }
  const nav = navigator as Navigator & { standalone?: boolean };
  const standalone =
    (typeof window.matchMedia === "function" &&
      window.matchMedia("(display-mode: standalone)").matches) ||
    nav.standalone === true;
  return {
    standalone,
    hasPromptEvent,
    userAgent: navigator.userAgent,
    isSecureContext: window.isSecureContext,
    serviceWorkerSupported: "serviceWorker" in navigator,
  };
}

export async function registerAppServiceWorker(
  onUpdateAvailable?: () => void,
): Promise<ServiceWorkerRegistration | null> {
  if (
    typeof window === "undefined" ||
    !window.isSecureContext ||
    !("serviceWorker" in navigator)
  ) {
    return null;
  }
  try {
    const registration = await navigator.serviceWorker.register("/sw.js", {
      scope: "/",
      updateViaCache: "none",
    });
    const notifyWaiting = (worker: ServiceWorker | null) => {
      if (worker && navigator.serviceWorker.controller) {
        onUpdateAvailable?.();
      }
    };
    notifyWaiting(registration.waiting);
    registration.addEventListener("updatefound", () => {
      const installing = registration.installing;
      if (!installing) return;
      installing.addEventListener("statechange", () => {
        if (installing.state === "installed") {
          notifyWaiting(registration.waiting);
        }
      });
    });
    return registration;
  } catch {
    return null;
  }
}
