import type { ReactNode } from "react";
import {
  MAIN_NAV_ITEMS,
  MOBILE_TAB_ITEMS,
  SETTINGS_LICENSE_ITEM,
  SETTINGS_NAV_GROUPS,
  linkClickHandler,
} from "../navigation";
import type { MainNavId, MobileTabId } from "../navigation";
import type { ChatMode } from "../devicePrefs";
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

export interface ConnectionInfo {
  readonly label: string;
  readonly connected: boolean;
}

const NAV_ICONS: Record<MainNavId | MobileTabId | "settings", ReactNode> = {
  chat: <ChatIcon />,
  history: <HistoryIcon />,
  inbox: <InboxIcon />,
  calendar: <CalendarIcon />,
  tasks: <TasksIcon />,
  agentic: <AgenticTasksIcon />,
  server: <ServerIcon />,
  memory: <MemoryIcon />,
  knowledge: <KnowledgeIcon />,
  more: <MoreIcon />,
  settings: <SettingsIcon />,
};

export interface AppSidebarProps {
  readonly active: MainNavId | "settings" | null;
  readonly collapsed: boolean;
  readonly onToggleCollapse: () => void;
  readonly onNavigate: (href: string) => void;
  readonly connection: ConnectionInfo;
  readonly pwaOpen?: boolean;
  readonly onOpenPwa?: () => void;
}

export function AppSidebar({
  active,
  collapsed,
  onToggleCollapse,
  onNavigate,
  connection,
  pwaOpen = false,
  onOpenPwa,
}: AppSidebarProps) {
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
              onClick={linkClickHandler(item.href, onNavigate)}
            >
              <span className="nav-item-main">
                {NAV_ICONS[item.id]}
                <span className="nav-item-label">{item.label}</span>
              </span>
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
          onClick={linkClickHandler("/settings/character", onNavigate)}
        >
          <span className="nav-item-main">
            {NAV_ICONS.settings}
            <span className="nav-item-label">설정</span>
          </span>
        </a>
        <div className="sidebar-divider" aria-hidden="true" />
        <div className="sidebar-telemetry">
          <StatusChip state={connection.connected ? "normal" : "warning"}>
            <span className="connection" data-connected={connection.connected} role="status">
              {connection.label}
            </span>
          </StatusChip>
          {onOpenPwa && (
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
          )}
        </div>
      </div>
    </nav>
  );
}

export interface MobileTabBarProps {
  readonly active: MobileTabId | null;
  readonly onNavigate: (href: string) => void;
  readonly connection: ConnectionInfo;
}

export function MobileTabBar({ active, onNavigate, connection }: MobileTabBarProps) {
  return (
    <nav className="mobile-tab-bar" aria-label="주 메뉴">
      <div className="mobile-tab-status">
        <StatusChip state={connection.connected ? "normal" : "warning"}>
          <span className="connection" data-connected={connection.connected} role="status">
            {connection.label}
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
            onClick={linkClickHandler(tab.href, onNavigate)}
          >
            <span className="mobile-tab-icon">{NAV_ICONS[tab.id]}</span>
            <span className="mobile-tab-label">{tab.label}</span>
          </a>
        ))}
      </div>
      <div className="mobile-home-indicator" aria-hidden="true" />
    </nav>
  );
}

export interface PdaShellProps {
  readonly className: string;
  readonly dataRoute?: string;
  readonly dataChatMode?: string;
  readonly leading?: ReactNode;
  readonly sidebar: AppSidebarProps;
  readonly tabBar: MobileTabBarProps;
  readonly children: ReactNode;
}

/** Shared app chrome: sidebar + main content + mobile tab bar. */
export function PdaShell({
  className,
  dataRoute,
  dataChatMode,
  leading,
  sidebar,
  tabBar,
  children,
}: PdaShellProps) {
  return (
    <div
      className={className}
      data-route={dataRoute}
      data-chat-mode={dataChatMode}
      data-sidebar-collapsed={sidebar.collapsed ? "true" : "false"}
    >
      {leading}
      <AppSidebar {...sidebar} />
      {children}
      <MobileTabBar {...tabBar} />
    </div>
  );
}

export interface MobileTopBarProps {
  readonly title: string;
  readonly badge?: ReactNode;
  readonly backHref?: string;
  readonly backLabel?: string;
  readonly onNavigate?: (href: string) => void;
}

export function MobileTopBar({
  title,
  badge,
  backHref,
  backLabel = "뒤로",
  onNavigate,
}: MobileTopBarProps) {
  return (
    <header className="mobile-top-bar" data-detail={backHref ? "true" : "false"}>
      {backHref && onNavigate && (
        <a
          href={backHref}
          className="mobile-back-link"
          aria-label={backLabel}
          onClick={linkClickHandler(backHref, onNavigate)}
        >
          <ChevronLeftIcon />
          <span>{backLabel}</span>
        </a>
      )}
      <h1 className="mobile-top-title">{title}</h1>
      {badge && <span className="mobile-top-badge">{badge}</span>}
    </header>
  );
}

export interface ChatTopBarProps {
  readonly title: string;
  readonly mode: ChatMode;
  readonly onModeChange: (mode: ChatMode) => void;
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
          <button
            type="button"
            className="mode-option"
            aria-label="음성 어시스턴트 모드"
            aria-pressed={mode === "voice"}
            title="음성 어시스턴트 모드"
            onClick={() => onModeChange("voice")}
          >
            음성
          </button>
        </div>
        <button
          type="button"
          className="audio-mute-button"
          aria-label={speechOutputLabel(speechEnabled)}
          aria-pressed={speechEnabled}
          disabled={mode === "sfw"}
          title={
            mode === "sfw"
              ? "SFW 모드에서는 보이스를 사용할 수 없습니다"
              : speechEnabled
                ? "보이스 끄기"
                : "보이스 켜기"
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
                      aria-label={item.label}
                      aria-current={isActive(item.href)}
                      onClick={linkClickHandler(item.href, onNavigate)}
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
        aria-label={SETTINGS_LICENSE_ITEM.label}
        aria-current={isActive(SETTINGS_LICENSE_ITEM.href)}
        onClick={linkClickHandler(SETTINGS_LICENSE_ITEM.href, onNavigate)}
      >
        <span className="settings-subnav-label">{SETTINGS_LICENSE_ITEM.label}</span>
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
      <section className={`auth-card${wide ? " auth-card-wide" : ""}`} aria-label={label}>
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
