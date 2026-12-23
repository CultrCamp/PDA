import { useEffect, useState } from "react";

const NAV_EVENT = "pda:navigate";
export const AUTH_DENIED_EVENT = "pda:auth-denied";

export function navigateTo(path: string, { replace = false } = {}): void {
  if (typeof window === "undefined") return;
  if (replace) window.history.replaceState(null, "", path);
  else window.history.pushState(null, "", path);
  window.dispatchEvent(new CustomEvent(NAV_EVENT, { detail: { path } }));
}

export function notifyAuthDenied(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent(AUTH_DENIED_EVENT));
}

export function usePathname(): string {
  const [pathname, setPathname] = useState(() =>
    typeof window === "undefined" ? "/app" : window.location.pathname,
  );

  useEffect(() => {
    const sync = () => setPathname(window.location.pathname);
    window.addEventListener("popstate", sync);
    window.addEventListener(NAV_EVENT, sync);
    return () => {
      window.removeEventListener("popstate", sync);
      window.removeEventListener(NAV_EVENT, sync);
    };
  }, []);

  return pathname;
}

export type AppRoute =
  | { kind: "companion" }
  | { kind: "history" }
  | { kind: "memories" }
  | { kind: "knowledge" }
  | { kind: "inbox" }
  | { kind: "notification"; notificationId: string }
  | { kind: "conversation"; conversationId: string };

export function parseAppRoute(pathname: string): AppRoute {
  if (pathname === "/app/history" || pathname === "/history") {
    return { kind: "history" };
  }
  if (pathname === "/app/memories" || pathname === "/memories") {
    return { kind: "memories" };
  }
  if (pathname === "/app/knowledge" || pathname === "/knowledge") {
    return { kind: "knowledge" };
  }
  if (pathname === "/app/inbox" || pathname === "/inbox") {
    return { kind: "inbox" };
  }
  const notificationMatch = /^\/(?:app\/)?inbox\/notifications\/([^/]+)$/.exec(pathname);
  if (notificationMatch) {
    return {
      kind: "notification",
      notificationId: decodeURIComponent(notificationMatch[1]),
    };
  }
  const match = /^\/(?:app\/)?chat\/([^/]+)$/.exec(pathname);
  if (match) {
    return { kind: "conversation", conversationId: decodeURIComponent(match[1]) };
  }
  return { kind: "companion" };
}
