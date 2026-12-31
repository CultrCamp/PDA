export const PWA_CACHE_PREFIX = "pda-shell-";

export type SyncStatusLabel = "오프라인" | "연결 끊김" | "다시 연결 중" | "확인 중" | "최신";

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
  if (!online) return "오프라인";
  if (!connected) return reconnecting ? "다시 연결 중" : "연결 끊김";
  if (!synced) return "확인 중";
  return "최신";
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
      label: "앱 설치됨",
      guidance: "설치된 PWA 모드로 실행 중입니다. 오프라인에서는 정적 화면만 유지됩니다.",
    };
  }
  if (env.hasPromptEvent) {
    return {
      status: "prompt-ready",
      label: "PWA 설치",
      guidance: "이 기기에 앱을 설치해 독립 창과 빠른 재접속을 사용할 수 있습니다.",
    };
  }
  const isIos = /iphone|ipad|ipod/i.test(env.userAgent);
  const isSafari = /safari/i.test(env.userAgent) && !/crios|fxios|edgios/i.test(env.userAgent);
  if (isIos && isSafari && env.isSecureContext) {
    return {
      status: "ios-manual",
      label: "홈 화면 추가 안내",
      guidance: "Safari 하단 공유 버튼을 누른 뒤 '홈 화면에 추가'를 선택해 설치해 주세요.",
    };
  }
  return {
    status: "unsupported",
    label: "설치 미지원 안내",
    guidance: env.isSecureContext
      ? "현재 브라우저에서 직접 설치 프롬프트가 지원되지 않거나 이미 설치 조건을 충족하지 않습니다. 브라우저 메뉴의 '앱 설치' 또는 HTTPS 지원 Chromium/Safari를 이용해 주세요."
      : "HTTPS 보안 연결이 아니어서 앱 설치와 오프라인 사용이 지원되지 않습니다. HTTPS 환경에서 접속해 주세요.",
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
