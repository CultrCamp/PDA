import { useEffect, useState } from "react";
import type { MouseEvent } from "react";

const NAV_EVENT = "pda:navigate";
export const AUTH_DENIED_EVENT = "pda:auth-denied";

export function navigateTo(path: string, { replace = false } = {}): void {
  if (typeof window === "undefined") return;
  if (replace) window.history.replaceState(null, "", path);
  else window.history.pushState(null, "", path);
  window.dispatchEvent(new CustomEvent(NAV_EVENT, { detail: { path } }));
}

export function linkClickHandler(
  href: string,
  onNavigate: (href: string) => void = navigateTo,
): (event: MouseEvent<HTMLAnchorElement>) => void {
  return (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    onNavigate(href);
  };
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
  | { kind: "conversation"; conversationId: string }
  | { kind: "agentic-tasks" }
  | { kind: "agentic-task"; taskId: string }
  | { kind: "infra" }
  | { kind: "incident"; incidentId: string }
  | { kind: "infra-target"; targetId: string }
  | { kind: "ready"; title: string };

function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

export function parseAppRoute(pathname: string): AppRoute {
  if (pathname === "/app/history" || pathname === "/history") {
    return { kind: "history" };
  }
  if (pathname === "/app/memories" || pathname === "/app/memory" || pathname === "/memories") {
    return { kind: "memories" };
  }
  if (/^\/app\/memory\/[^/]+$/.test(pathname)) {
    return { kind: "ready", title: "기억 상세" };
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
  if (pathname === "/app/calendar") {
    return { kind: "ready", title: "일정" };
  }
  if (pathname === "/app/tasks") {
    return { kind: "ready", title: "할 일" };
  }
  if (pathname === "/app/agentic-tasks" || pathname.startsWith("/app/agentic-tasks/")) {
    const taskMatch = /^\/app\/agentic-tasks\/([^/]+)$/.exec(pathname);
    if (taskMatch) {
      return { kind: "agentic-task", taskId: safeDecode(taskMatch[1]) };
    }
    return { kind: "agentic-tasks" };
  }
  if (pathname === "/app/infra" || pathname.startsWith("/app/infra/")) {
    const incidentMatch = /^\/app\/infra\/incidents\/([^/]+)$/.exec(pathname);
    if (incidentMatch) {
      return { kind: "incident", incidentId: safeDecode(incidentMatch[1]) };
    }
    const targetMatch = /^\/app\/infra\/targets\/([^/]+)$/.exec(pathname);
    if (targetMatch) {
      return { kind: "infra-target", targetId: safeDecode(targetMatch[1]) };
    }
    return { kind: "infra" };
  }
  const match = /^\/(?:app\/)?chat\/([^/]+)$/.exec(pathname);
  if (match) {
    return { kind: "conversation", conversationId: decodeURIComponent(match[1]) };
  }
  return { kind: "companion" };
}

export type MainNavId =
  | "chat"
  | "history"
  | "inbox"
  | "calendar"
  | "tasks"
  | "agentic"
  | "server"
  | "memory"
  | "knowledge";

export interface MainNavItem {
  readonly id: MainNavId;
  readonly label: string;
  readonly href: string;
}

export const MAIN_NAV_ITEMS: readonly MainNavItem[] = [
  { id: "chat", label: "대화", href: "/app" },
  { id: "history", label: "대화 이력", href: "/app/history" },
  { id: "inbox", label: "인박스", href: "/app/inbox" },
  { id: "calendar", label: "일정", href: "/app/calendar" },
  { id: "tasks", label: "할 일", href: "/app/tasks" },
  { id: "agentic", label: "작업", href: "/app/agentic-tasks" },
  { id: "server", label: "서버", href: "/app/infra" },
  { id: "memory", label: "기억", href: "/app/memories" },
  { id: "knowledge", label: "지식", href: "/app/knowledge" },
];

export type MobileTabId = "chat" | "inbox" | "calendar" | "server" | "more";

export interface MobileTabItem {
  readonly id: MobileTabId;
  readonly label: string;
  readonly href: string;
}

export const MOBILE_TAB_ITEMS: readonly MobileTabItem[] = [
  { id: "chat", label: "대화", href: "/app" },
  { id: "inbox", label: "인박스", href: "/app/inbox" },
  { id: "calendar", label: "일정", href: "/app/calendar" },
  { id: "server", label: "서버", href: "/app/infra" },
  { id: "more", label: "더보기", href: "/settings" },
];

export interface RouteNav {
  readonly main: MainNavId | null;
  readonly mobile: MobileTabId | null;
}

export function navForRoute(route: AppRoute, pathname: string): RouteNav {
  let main: MainNavId | null = null;
  let mobile: MobileTabId | null = null;
  if (pathname.startsWith("/settings") || pathname === "/licenses") {
    mobile = "more";
  }
  switch (route.kind) {
    case "companion":
    case "conversation":
      main = "chat";
      mobile ??= "chat";
      break;
    case "history":
      main = "history";
      mobile ??= "chat";
      break;
    case "inbox":
    case "notification":
      main = "inbox";
      mobile ??= "inbox";
      break;
    case "memories":
      main = "memory";
      break;
    case "knowledge":
      main = "knowledge";
      break;
    case "agentic-tasks":
    case "agentic-task":
      main = "agentic";
      break;
    case "infra":
    case "incident":
    case "infra-target":
      main = "server";
      mobile ??= "server";
      break;
    case "ready":
      if (route.title === "일정") {
        main = "calendar";
        mobile ??= "calendar";
      } else if (route.title === "할 일") {
        main = "tasks";
      } else if (route.title === "작업") {
        main = "agentic";
      } else if (route.title === "서버") {
        main = "server";
        mobile ??= "server";
      }
      break;
  }
  return { main, mobile };
}

export interface SettingsNavItem {
  readonly href: string;
  readonly label: string;
  readonly meta?: string;
}

export interface SettingsNavGroup {
  readonly title: string;
  readonly items: readonly SettingsNavItem[];
}

export const SETTINGS_NAV_GROUPS: readonly SettingsNavGroup[] = [
  {
    title: "컴패니언 & 화면",
    items: [
      { href: "/settings/character", label: "캐릭터 · 음성" },
      { href: "/settings/appearance", label: "화면 설정" },
    ],
  },
  {
    title: "AI & 연동",
    items: [
      { href: "/settings/providers", label: "AI Provider" },
      { href: "/settings/integrations", label: "연동 · MCP", meta: "번들 3" },
      { href: "/settings/permissions", label: "권한 · 정책", meta: "DENY 잠금" },
    ],
  },
  {
    title: "자동화 & 데이터",
    items: [
      { href: "/settings/monitoring", label: "모니터링", meta: "L2 읽기" },
      { href: "/settings/automation", label: "자동화", meta: "하트비트" },
      { href: "/settings/notifications", label: "알림" },
      { href: "/settings/memory", label: "기억 · 보존" },
    ],
  },
  {
    title: "보안 & 운영",
    items: [
      { href: "/settings/server", label: "서버 설정", meta: "연결 확인" },
      { href: "/settings/security", label: "보안 · 인증" },
      { href: "/settings/diagnostics", label: "진단 설정" },
      { href: "/settings/operations", label: "운영 · 감사", meta: "로그 · 알림" },
      { href: "/settings/backup", label: "백업 · 비상", meta: "내보내기" },
    ],
  },
];

export const SETTINGS_LICENSE_ITEM: SettingsNavItem = {
  href: "/licenses",
  label: "라이선스 · 출처 고지",
  meta: "/licenses",
};

export function isSettingsPath(pathname: string): boolean {
  return pathname === "/settings" || pathname.startsWith("/settings/");
}

export function settingsPageTitle(pathname: string): string {
  if (pathname === "/settings") return "설정";
  for (const group of SETTINGS_NAV_GROUPS) {
    for (const item of group.items) {
      if (pathname === item.href || pathname.startsWith(`${item.href}/`)) return item.label;
    }
  }
  if (pathname === "/licenses") return "라이선스 · 출처 고지";
  if (pathname === "/setup") return "초기 설정";
  return "설정";
}

