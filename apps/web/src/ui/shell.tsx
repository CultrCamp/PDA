import type { MouseEvent, ReactNode } from "react";
import {
  MAIN_NAV_ITEMS,
  MOBILE_TAB_ITEMS,
  SETTINGS_LICENSE_ITEM,
  SETTINGS_NAV_GROUPS,
} from "../navigation";
import type { MainNavId, MobileTabId } from "../navigation";
import {
  AgenticTasksIcon,
  CalendarIcon,
  ChatIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  HistoryIcon,
  InboxIcon,
  KnowledgeIcon,
  MemoryIcon,
  MoreIcon,
  ServerIcon,
  SettingsIcon,
  SpeakerIcon,
  TasksIcon,
} from "./icons";
import { StatusChip } from "./primitives";
import { speechOutputLabel } from "../speechOutput";

function navIcon(id: MainNavId) {
  switch (id) {
    case "chat":
      return <ChatIcon />;
    case "history":
      return <HistoryIcon />;
    case "inbox":
      return <InboxIcon />;
    case "calendar":
      return <CalendarIcon />;
    case "tasks":
      return <TasksIcon />;
    case "agentic":
      return <AgenticTasksIcon />;
    case "server":
      return <ServerIcon />;
    case "memory":
      return <MemoryIcon />;
    case "knowledge":
      return <KnowledgeIcon />;
  }
}

function mobileTabIcon(id: MobileTabId) {
  switch (id) {
    case "chat":
      return <ChatIcon />;
    case "inbox":
      return <InboxIcon />;
    case "calendar":
      return <CalendarIcon />;
    case "server":
      return <ServerIcon />;
    case "more":
      return <MoreIcon />;
  }
}

export function useLinkClick(onNavigate: (href: string) => void) {
  return (href: string) => (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    onNavigate(href);
  };
}

export interface AppSidebarProps {
  readonly active: MainNavId | "settings" | null;
  readonly collapsed: boolean;
  readonly onToggleCollapse: () => void;
  readonly onNavigate: (href: string) => void;
  readonly connectionLabel: string;
  readonly connected: boolean;
  readonly gatewayLabel?: string | null;
  readonly pwaOpen?: boolean;
  readonly onOpenPwa: () => void;
  readonly badges?: Partial<Record<MainNavId, ReactNode>>;
}

export function AppSidebar({
  active,
  collapsed,
  onToggleCollapse,
  onNavigate,
  connectionLabel,
  connected,
  gatewayLabel,
  pwaOpen = false,
  onOpenPwa,
  badges,
}: AppSidebarProps) {
  const link = useLinkClick(onNavigate);
  return (
    <nav className="app-sidebar" aria-label="주 메뉴" data-collapsed={collapsed ? "true" : "false"}>
      <div className="sidebar-collapse-row">
        <button
          type="button"
          className="sidebar-collapse-button"
          aria-label={collapsed ? "사이드바 펼치기" : "사이드바 접기"}
          aria-expanded={!collapsed}
          onClick={onToggleCollapse}
        >
          {collapsed ? <ChevronRightIcon /> : <ChevronLeftIcon />}
        </button>
      </div>
      <ul className="sidebar-nav">
        {MAIN_NAV_ITEMS.map((item) => (
          <li key={item.id}>
            <a
              href={item.href}
              className="nav-item"
              aria-current={active === item.id ? "page" : undefined}
              aria-label={collapsed ? item.label : undefined}
              onClick={link(item.href)}
            >
              <span className="nav-item-main">
                {navIcon(item.id)}
                <span className="nav-item-label">{item.label}</span>
              </span>
              {badges?.[item.id] !== undefined && badges?.[item.id] !== null && (
                <span className="nav-item-side">{badges[item.id]}</span>
              )}
            </a>
          </li>
        ))}
      </ul>
      <div className="sidebar-footer">
        <a
          href="/settings/character"
          className="nav-item"
          aria-current={active === "settings" ? "page" : undefined}
          aria-label={collapsed ? "설정" : undefined}
          onClick={link("/settings/character")}
        >
          <span className="nav-item-main">
            <SettingsIcon />
            <span className="nav-item-label">설정</span>
          </span>
        </a>
        <div className="sidebar-divider" aria-hidden="true" />
        <div className="sidebar-telemetry">
          {gatewayLabel && <StatusChip state="normal">{gatewayLabel}</StatusChip>}
          <StatusChip state={connected ? "normal" : "warning"}>
            <span className="connection" data-connected={connected} role="status">
              {connectionLabel}
            </span>
          </StatusChip>
          <button
            type="button"
            className="sidebar-pwa-button"
            aria-label="앱·연결"
            aria-haspopup="dialog"
            aria-expanded={pwaOpen}
            onClick={onOpenPwa}
          >
            <MoreIcon />
          </button>
        </div>
      </div>
    </nav>
  );
}

export interface MobileTabBarProps {
  readonly active: MobileTabId | null;
  readonly onNavigate: (href: string) => void;
  readonly connectionLabel: string;
  readonly connected: boolean;
  readonly alertTabs?: Partial<Record<MobileTabId, boolean>>;
}

export function MobileTabBar({
  active,
  onNavigate,
  connectionLabel,
  connected,
  alertTabs,
}: MobileTabBarProps) {
  const link = useLinkClick(onNavigate);
  return (
    <nav className="mobile-tab-bar" aria-label="주 메뉴">
      <div className="mobile-tab-status">
        <StatusChip state={connected ? "normal" : "warning"}>
          <span className="connection" data-connected={connected} role="status">
            {connectionLabel}
          </span>
        </StatusChip>
      </div>
      <div className="mobile-tab-items">
        {MOBILE_TAB_ITEMS.map((tab) => (
          <a
            key={tab.id}
            href={tab.href}
            className="mobile-tab-item"
            aria-current={active === tab.id ? "page" : undefined}
            onClick={link(tab.href)}
          >
            <span className="mobile-tab-icon">
              {mobileTabIcon(tab.id)}
              {alertTabs?.[tab.id] && <span className="mobile-tab-alert" aria-hidden="true" />}
            </span>
            <span className="mobile-tab-label">{tab.label}</span>
          </a>
        ))}
      </div>
      <div className="mobile-home-indicator" aria-hidden="true" />
    </nav>
  );
}

export interface MobileTopBarProps {
  readonly title: string;
  readonly badge?: ReactNode;
  readonly backHref?: string;
  readonly backLabel?: string;
  readonly onNavigate?: (href: string) => void;
  readonly actions?: ReactNode;
}

export function MobileTopBar({
  title,
  badge,
  backHref,
  backLabel = "뒤로",
  onNavigate,
  actions,
}: MobileTopBarProps) {
  const link = onNavigate ? useLinkClick(onNavigate) : null;
  return (
    <header className="mobile-top-bar" data-detail={backHref ? "true" : "false"}>
      {backHref && onNavigate && link && (
        <a href={backHref} className="mobile-back-link" aria-label={backLabel} onClick={link(backHref)}>
          <ChevronLeftIcon />
          <span>{backLabel}</span>
        </a>
      )}
      <h1 className="mobile-top-title">{title}</h1>
      {badge && <span className="mobile-top-badge">{badge}</span>}
      {actions && <div className="mobile-top-actions">{actions}</div>}
    </header>
  );
}

export interface ChatTopBarProps {
  readonly title: string;
  readonly mode: "normal" | "sfw";
  readonly onModeChange: (mode: "normal" | "sfw") => void;
  readonly speechEnabled: boolean;
  readonly onToggleSpeech: () => void;
  readonly ephemeralActive: boolean;
  readonly onToggleEphemeral: () => void;
  readonly ephemeralBusy?: boolean;
  readonly connected: boolean;
}

export function ChatTopBar({
  title,
  mode,
  onModeChange,
  speechEnabled,
  onToggleSpeech,
  ephemeralActive,
  onToggleEphemeral,
  ephemeralBusy = false,
  connected,
}: ChatTopBarProps) {
  return (
    <header className="chat-top-bar">
      <h1 className="chat-top-title" title={title}>
        {title}
      </h1>
      <div className="chat-top-right">
        <button
          type="button"
          className="topbar-ephemeral-button"
          aria-pressed={ephemeralActive}
          disabled={ephemeralBusy}
          title={ephemeralActive ? "임시 대화 종료" : "임시 대화 시작"}
          onClick={onToggleEphemeral}
        >
          {ephemeralActive ? "임시 대화 종료" : "임시 대화"}
        </button>
        <div className="mode-toggle" role="group" aria-label="화면 모드">
          <button
            type="button"
            className="mode-option"
            aria-pressed={mode === "normal"}
            onClick={() => onModeChange("normal")}
          >
            Normal
          </button>
          <button
            type="button"
            className="mode-option"
            aria-pressed={mode === "sfw"}
            onClick={() => onModeChange("sfw")}
          >
            SFW
          </button>
        </div>
        <button
          type="button"
          className="audio-mute-button"
          aria-label={speechOutputLabel(speechEnabled)}
          aria-pressed={speechEnabled}
          title={
            speechEnabled
              ? "보이스 재생 켜짐 · 클릭하면 보이스 생성을 중지합니다"
              : "보이스 생성하지 않음 · 클릭하면 보이스를 다시 재생합니다"
          }
          onClick={onToggleSpeech}
        >
          <SpeakerIcon />
        </button>
        <span
          className="chat-connection-dot"
          data-connected={connected}
          aria-hidden="true"
        />
      </div>
    </header>
  );
}

export interface SettingsSubNavProps {
  readonly activePath: string;
  readonly onNavigate: (href: string) => void;
  readonly meta?: Partial<Record<string, string>>;
}

export function SettingsSubNav({ activePath, onNavigate, meta }: SettingsSubNavProps) {
  const link = useLinkClick(onNavigate);
  const isActive = (href: string) =>
    activePath === href || activePath.startsWith(`${href}/`) ? "page" : undefined;
  return (
    <nav className="settings-subnav" aria-label="설정 메뉴">
      <div className="settings-subnav-groups">
        {SETTINGS_NAV_GROUPS.map((group) => (
          <div key={group.title} className="settings-subnav-group">
            <h2 className="settings-subnav-title">{group.title}</h2>
            <ul className="settings-subnav-list">
              {group.items.map((item) => {
                const resolvedMeta = meta?.[item.href] ?? item.meta;
                return (
                  <li key={item.href}>
                    <a
                      href={item.href}
                      className="settings-subnav-item"
                      aria-current={isActive(item.href)}
                      onClick={link(item.href)}
                    >
                      <span className="settings-subnav-label">{item.label}</span>
                      {resolvedMeta && (
                        <span className="settings-subnav-meta">{resolvedMeta}</span>
                      )}
                    </a>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </div>
      <a
        href={SETTINGS_LICENSE_ITEM.href}
        className="settings-subnav-item settings-subnav-license"
        aria-current={isActive(SETTINGS_LICENSE_ITEM.href)}
        onClick={link(SETTINGS_LICENSE_ITEM.href)}
      >
        <span className="settings-subnav-label">{SETTINGS_LICENSE_ITEM.label}</span>
        <span className="settings-subnav-meta">{SETTINGS_LICENSE_ITEM.meta}</span>
      </a>
    </nav>
  );
}

export function AuthLayout({
  label,
  wide = false,
  children,
}: {
  readonly label: string;
  readonly wide?: boolean;
  readonly children: ReactNode;
}) {
  return (
    <main className="auth-page">
      <section
        className={`auth-card${wide ? " auth-card-wide" : ""}`}
        aria-label={label}
      >
        {children}
      </section>
    </main>
  );
}

export function ReadySoonView({ title }: { readonly title: string }) {
  return (
    <section className="ready-soon" aria-label={title}>
      <div className="ui-card ready-soon-card">
        <h2>{title}</h2>
        <p>준비 중입니다.</p>
      </div>
    </section>
  );
}
