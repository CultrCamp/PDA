import type { ReactNode } from "react";
import { navigateTo } from "./navigation";
import { AppSidebar, MobileTabBar, SettingsSubNav } from "./ui/shell";
import type { ConnectionInfo } from "./ui/shell";
import { ChevronRightIcon } from "./ui/icons";

export interface SettingsFrameProps {
  readonly page: string;
  readonly title: string;
  readonly meta?: Partial<Record<string, string>>;
  readonly connection: ConnectionInfo;
  readonly sidebarCollapsed: boolean;
  readonly onToggleSidebar: () => void;
  readonly mobileTopBar: ReactNode;
  readonly children: ReactNode;
}

/** Desktop/Fold/Mobile settings chrome: sidebar, settings subnav and detail canvas. */
export function SettingsFrame({
  page,
  title,
  meta,
  connection,
  sidebarCollapsed,
  onToggleSidebar,
  mobileTopBar,
  children,
}: SettingsFrameProps) {
  return (
    <div className="pda-settings-layout" data-route="settings">
      <AppSidebar
        active="settings"
        collapsed={sidebarCollapsed}
        onToggleCollapse={onToggleSidebar}
        onNavigate={navigateTo}
        connection={connection}
      />
      <main className="settings-main">
        {mobileTopBar}
        <header className="settings-top-bar">
          <div className="settings-title-group">
            <span className="settings-title-parent">설정</span>
            <ChevronRightIcon />
            <h1>{title}</h1>
          </div>
        </header>
        <div className="settings-body">
          <SettingsSubNav activePath={page} onNavigate={navigateTo} meta={meta} />
          <div className="settings-detail-canvas">{children}</div>
        </div>
      </main>
      <MobileTabBar active="more" onNavigate={navigateTo} connection={connection} />
    </div>
  );
}
