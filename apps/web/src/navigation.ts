import { useEffect, useState } from "react";
import type { MouseEvent } from "react";
import { t } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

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

export type ReadyRouteId =
  | "memory-detail"
  | "calendar"
  | "tasks"
  | "agentic"
  | "server";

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
  | { kind: "ready"; readyId: ReadyRouteId; title: string };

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
    return { kind: "ready", readyId: "memory-detail", title: t("nav.memoryDetail") };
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
    return { kind: "ready", readyId: "calendar", title: t("nav.calendar") };
  }
  if (pathname === "/app/tasks") {
    return { kind: "ready", readyId: "tasks", title: t("nav.tasks") };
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

interface MainNavDefinition {
  readonly id: MainNavId;
  readonly labelKey: MessageKey;
  readonly href: string;
}

const MAIN_NAV_DEFINITIONS: readonly MainNavDefinition[] = [
  { id: "chat", labelKey: "nav.chat", href: "/app" },
  { id: "history", labelKey: "nav.history", href: "/app/history" },
  { id: "inbox", labelKey: "nav.inbox", href: "/app/inbox" },
  { id: "calendar", labelKey: "nav.calendar", href: "/app/calendar" },
  { id: "tasks", labelKey: "nav.tasks", href: "/app/tasks" },
  { id: "agentic", labelKey: "nav.agentic", href: "/app/agentic-tasks" },
  { id: "server", labelKey: "nav.server", href: "/app/infra" },
  { id: "memory", labelKey: "nav.memory", href: "/app/memories" },
  { id: "knowledge", labelKey: "nav.knowledge", href: "/app/knowledge" },
];

function localizeMainNavItems(
  translate: (key: MessageKey) => string,
): readonly MainNavItem[] {
  return MAIN_NAV_DEFINITIONS.map(({ id, labelKey, href }) => ({
    id,
    label: translate(labelKey),
    href,
  }));
}

export function mainNavItems(): readonly MainNavItem[] {
  return localizeMainNavItems((key) => t(key));
}

export const MAIN_NAV_ITEMS: readonly MainNavItem[] = localizeMainNavItems((key) =>
  t(key, undefined, "ko"),
);

export type MobileTabId = "chat" | "inbox" | "calendar" | "server" | "more";

export interface MobileTabItem {
  readonly id: MobileTabId;
  readonly label: string;
  readonly href: string;
}

interface MobileTabDefinition {
  readonly id: MobileTabId;
  readonly labelKey: MessageKey;
  readonly href: string;
}

const MOBILE_TAB_DEFINITIONS: readonly MobileTabDefinition[] = [
  { id: "chat", labelKey: "nav.chat", href: "/app" },
  { id: "inbox", labelKey: "nav.inbox", href: "/app/inbox" },
  { id: "calendar", labelKey: "nav.calendar", href: "/app/calendar" },
  { id: "server", labelKey: "nav.server", href: "/app/infra" },
  { id: "more", labelKey: "nav.more", href: "/settings" },
];

function localizeMobileTabItems(
  translate: (key: MessageKey) => string,
): readonly MobileTabItem[] {
  return MOBILE_TAB_DEFINITIONS.map(({ id, labelKey, href }) => ({
    id,
    label: translate(labelKey),
    href,
  }));
}

export function mobileTabItems(): readonly MobileTabItem[] {
  return localizeMobileTabItems((key) => t(key));
}

export const MOBILE_TAB_ITEMS: readonly MobileTabItem[] = localizeMobileTabItems((key) =>
  t(key, undefined, "ko"),
);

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
      switch (route.readyId) {
        case "calendar":
          main = "calendar";
          mobile ??= "calendar";
          break;
        case "tasks":
          main = "tasks";
          break;
        case "agentic":
          main = "agentic";
          break;
        case "server":
          main = "server";
          mobile ??= "server";
          break;
        default:
          break;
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

interface SettingsNavItemDefinition {
  readonly href: string;
  readonly labelKey: MessageKey;
  readonly metaKey?: MessageKey;
}

interface SettingsNavGroupDefinition {
  readonly titleKey: MessageKey;
  readonly items: readonly SettingsNavItemDefinition[];
}

const SETTINGS_NAV_DEFINITIONS: readonly SettingsNavGroupDefinition[] = [
  {
    titleKey: "settings.group.companion",
    items: [
      { href: "/settings/character", labelKey: "settings.nav.character" },
      { href: "/settings/appearance", labelKey: "settings.nav.appearance" },
    ],
  },
  {
    titleKey: "settings.group.ai",
    items: [
      { href: "/settings/providers", labelKey: "settings.nav.providers" },
      {
        href: "/settings/integrations",
        labelKey: "settings.nav.integrations",
        metaKey: "settings.nav.integrationsMeta",
      },
      {
        href: "/settings/permissions",
        labelKey: "settings.nav.permissions",
        metaKey: "settings.nav.permissionsMeta",
      },
    ],
  },
  {
    titleKey: "settings.group.automation",
    items: [
      {
        href: "/settings/monitoring",
        labelKey: "settings.nav.monitoring",
        metaKey: "settings.nav.monitoringMeta",
      },
      {
        href: "/settings/automation",
        labelKey: "settings.nav.automation",
        metaKey: "settings.nav.automationMeta",
      },
      { href: "/settings/notifications", labelKey: "settings.nav.notifications" },
      { href: "/settings/memory", labelKey: "settings.nav.memory" },
    ],
  },
  {
    titleKey: "settings.group.security",
    items: [
      {
        href: "/settings/server",
        labelKey: "settings.nav.server",
        metaKey: "settings.nav.serverMeta",
      },
      { href: "/settings/security", labelKey: "settings.nav.security" },
      { href: "/settings/diagnostics", labelKey: "settings.nav.diagnostics" },
      {
        href: "/settings/operations",
        labelKey: "settings.nav.operations",
        metaKey: "settings.nav.operationsMeta",
      },
      {
        href: "/settings/backup",
        labelKey: "settings.nav.backup",
        metaKey: "settings.nav.backupMeta",
      },
    ],
  },
];

function localizeSettingsNavGroups(
  translate: (key: MessageKey) => string,
): readonly SettingsNavGroup[] {
  return SETTINGS_NAV_DEFINITIONS.map((group) => ({
    title: translate(group.titleKey),
    items: group.items.map((item) => ({
      href: item.href,
      label: translate(item.labelKey),
      ...(item.metaKey ? { meta: translate(item.metaKey) } : {}),
    })),
  }));
}

export function settingsNavGroups(): readonly SettingsNavGroup[] {
  return localizeSettingsNavGroups((key) => t(key));
}

export const SETTINGS_NAV_GROUPS: readonly SettingsNavGroup[] =
  localizeSettingsNavGroups((key) => t(key, undefined, "ko"));

export function settingsLicenseItem(): SettingsNavItem {
  return { href: "/licenses", label: t("settings.license") };
}

export const SETTINGS_LICENSE_ITEM: SettingsNavItem = {
  href: "/licenses",
  label: t("settings.license", undefined, "ko"),
};

export function isSettingsPath(pathname: string): boolean {
  return pathname === "/settings" || pathname.startsWith("/settings/");
}

export function settingsPageTitle(pathname: string): string {
  if (pathname === "/settings") return t("settings.title");
  for (const group of settingsNavGroups()) {
    for (const item of group.items) {
      if (pathname === item.href || pathname.startsWith(`${item.href}/`)) return item.label;
    }
  }
  if (pathname === "/licenses") return t("settings.license");
  if (pathname === "/setup") return t("setup.title");
  return t("settings.title");
}

