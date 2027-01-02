import type { ReactNode } from "react";
import {
  linkClickHandler,
  mainNavItems,
  mobileTabItems,
  settingsLicenseItem,
  settingsNavGroups,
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
import { useI18n } from "../i18n/store.ts";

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
  const { t } = useI18n();
  const items = mainNavItems();
  return (
    <nav className="app-sidebar" aria-label={t("shell.mainMenu")} data-collapsed={collapsed ? "true" : "false"}>
      <div className="sidebar-collapse-row">
        <button
          type="button"
          className="sidebar-collapse-button"
          aria-label={collapsed ? t("shell.sidebarExpand") : t("shell.sidebarCollapse")}
          aria-expanded={!collapsed}
          onClick={onToggleCollapse}
        >
          {collapsed ? <ChevronRightIcon /> : <ChevronLeftIcon />}
        </button>
      </div>
      <ul className="sidebar-nav">
        {items.map((item) => (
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
          aria-label={collapsed ? t("settings.title") : undefined}
          onClick={linkClickHandler("/settings/character", onNavigate)}
        >
          <span className="nav-item-main">
            {NAV_ICONS.settings}
            <span className="nav-item-label">{t("settings.title")}</span>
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
              aria-label={t("pwa.panel.open")}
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
  const { t } = useI18n();
  const tabs = mobileTabItems();
  return (
    <nav className="mobile-tab-bar" aria-label={t("shell.mainMenu")}>
      <div className="mobile-tab-status">
        <StatusChip state={connection.connected ? "normal" : "warning"}>
          <span className="connection" data-connected={connection.connected} role="status">
            {connection.label}
          </span>
        </StatusChip>
      </div>
      <div className="mobile-tab-items">
        {tabs.map((tab) => (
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
  backLabel,
  onNavigate,
}: MobileTopBarProps) {
  const { t } = useI18n();
  const resolvedBackLabel = backLabel ?? t("shell.back");
  return (
    <header className="mobile-top-bar" data-detail={backHref ? "true" : "false"}>
      {backHref && onNavigate && (
        <a
          href={backHref}
          className="mobile-back-link"
          aria-label={resolvedBackLabel}
          onClick={linkClickHandler(backHref, onNavigate)}
        >
          <ChevronLeftIcon />
          <span>{resolvedBackLabel}</span>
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
  const { t } = useI18n();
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
          title={ephemeralActive ? t("shell.ephemeralEnd") : t("shell.ephemeralStart")}
          onClick={onToggleEphemeral}
        >
          {ephemeralActive ? t("shell.ephemeralEnd") : t("shell.ephemeral")}
        </button>
        <div className="mode-toggle" role="group" aria-label={t("shell.screenMode")}>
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
            aria-label={t("shell.voiceMode")}
            aria-pressed={mode === "voice"}
            title={t("shell.voiceMode")}
            onClick={() => onModeChange("voice")}
          >
            {t("shell.voice")}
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
              ? t("shell.speechSfwUnavailable")
              : speechEnabled
                ? t("shell.speechOff")
                : t("shell.speechOn")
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
  const { t } = useI18n();
  const groups = settingsNavGroups();
  const license = settingsLicenseItem();
  const isActive = (href: string) =>
    activePath === href || activePath.startsWith(`${href}/`) ? "page" : undefined;
  return (
    <nav className="settings-subnav" aria-label={t("settings.menu")}>
      <div className="settings-subnav-groups">
        {groups.map((group) => (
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
        href={license.href}
        className="settings-subnav-item settings-subnav-license"
        aria-label={license.label}
        aria-current={isActive(license.href)}
        onClick={linkClickHandler(license.href, onNavigate)}
      >
        <span className="settings-subnav-label">{license.label}</span>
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
  const { t } = useI18n();
  return (
    <section className="ready-soon" aria-label={title}>
      <div className="ui-card ready-soon-card">
        <h2>{title}</h2>
        <p>{t("shell.readySoon")}</p>
      </div>
    </section>
  );
}
