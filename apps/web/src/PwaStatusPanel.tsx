import { useEffect, useRef } from "react";
import { syncStatusLabel } from "./pwa";
import type { InstallSupportInfo } from "./pwa";
import type { RealtimeTransport, TransportPreference } from "./realtime";
import { PushSubscriptionsSection } from "./PushSubscriptionsSection";
import { t, useI18n } from "./i18n/store.ts";

export interface PwaCapabilities {
  readonly secureContext: boolean;
  readonly serviceWorkerSupported: boolean;
}

export function pwaOfflineStatusLabel(
  swRegistered: boolean,
  capabilities: PwaCapabilities,
): string {
  if (swRegistered) return t("pwa.offline.available");
  if (!capabilities.secureContext || !capabilities.serviceWorkerSupported) {
    return t("pwa.offline.unavailable");
  }
  return t("pwa.offline.preparing");
}

export interface PwaStatusPanelProps {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly installInfo: InstallSupportInfo;
  readonly onInstall: () => Promise<void>;
  readonly installing: boolean;
  readonly installFeedback: string;
  readonly swRegistered: boolean;
  readonly swUpdateAvailable: boolean;
  readonly onApplySwUpdate: () => void;
  readonly online: boolean;
  readonly connected: boolean;
  readonly synced: boolean;
  readonly reconnecting: boolean;
  readonly capabilities: PwaCapabilities;
  readonly connectionLabel: string;
  readonly activeTransport: RealtimeTransport | null;
  readonly transportPreference: TransportPreference;
  readonly onTransportChange: (next: TransportPreference) => void;
  readonly backendMode: "normal" | "degraded" | "unknown";
  readonly onResync: () => void;
  readonly swRegistration?: ServiceWorkerRegistration | null;
}

export function PwaStatusPanel({
  open,
  onClose,
  installInfo,
  onInstall,
  installing,
  installFeedback,
  swRegistered,
  swUpdateAvailable,
  onApplySwUpdate,
  online,
  connected,
  synced,
  reconnecting,
  capabilities,
  connectionLabel,
  activeTransport,
  transportPreference,
  onTransportChange,
  backendMode,
  onResync,
  swRegistration = null,
}: PwaStatusPanelProps) {
  const { t: translate } = useI18n();
  const drawerRef = useRef<HTMLElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButtonRef.current?.focus();

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
        return;
      }
      if (event.key !== "Tab") return;
      const container = drawerRef.current;
      if (!container) return;
      const focusables = Array.from(
        container.querySelectorAll<HTMLElement>(
          'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      );
      if (focusables.length === 0) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      opener?.focus();
    };
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="pwa-drawer-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        ref={drawerRef}
        className="pwa-drawer"
        role="dialog"
        aria-modal="true"
        aria-labelledby="pwa-panel-title"
      >
        <div className="pwa-drawer-header">
          <h2 id="pwa-panel-title">{translate("pwa.panel.title")}</h2>
          <button
            ref={closeButtonRef}
            type="button"
            className="chip"
            onClick={onClose}
            aria-label={translate("pwa.panel.closeLabel")}
          >
            {translate("pwa.panel.close")}
          </button>
        </div>

        <div className="pwa-section" data-install-status={installInfo.status}>
          <h3>{translate("pwa.install.sectionTitle")}</h3>
          <p className="pwa-badge-row">
            <span className="badge badge-primary">{installInfo.label}</span>
            <span className="badge">
              {pwaOfflineStatusLabel(swRegistered, capabilities)}
            </span>
          </p>
          <p className="pwa-guidance">{installInfo.guidance}</p>
          <p className="pwa-note">
            {translate("pwa.install.note")}
          </p>
          {installInfo.status === "prompt-ready" && (
            <button type="button" onClick={() => void onInstall()} disabled={installing}>
              {installing ? translate("pwa.install.checking") : translate("pwa.install.button")}
            </button>
          )}
          {installFeedback && <p className="pwa-feedback">{installFeedback}</p>}
          {swUpdateAvailable && (
            <div className="pwa-update-box">
              <p>{translate("pwa.update.available")}</p>
              <button type="button" onClick={onApplySwUpdate}>
                {translate("pwa.update.apply")}
              </button>
            </div>
          )}
        </div>

        <div className="pwa-section">
          <h3>{translate("pwa.push.sectionTitle")}</h3>
          <PushSubscriptionsSection swRegistration={swRegistration} />
        </div>

        <div className="pwa-section">
          <h3>{translate("pwa.stream.sectionTitle")}</h3>
          <dl className="pwa-kv">
            <dt>{translate("pwa.stream.network")}</dt>
            <dd>{online ? translate("pwa.stream.online") : translate("pwa.stream.offline")}</dd>
            <dt>{translate("pwa.stream.realtimeStatus")}</dt>
            <dd>{connectionLabel}</dd>
            <dt>{translate("pwa.stream.connectionMethod")}</dt>
            <dd>
              {activeTransport === "ws"
                ? translate("pwa.stream.transportWs")
                : activeTransport === "sse"
                  ? translate("pwa.stream.transportSse")
                  : translate("pwa.stream.transportNone")}
            </dd>
            <dt>{translate("pwa.stream.syncStatus")}</dt>
            <dd>
              {syncStatusLabel({
                online,
                connected,
                synced,
                reconnecting,
              })}
            </dd>
            <dt>{translate("pwa.stream.serverStatus")}</dt>
            <dd>
              {backendMode === "degraded"
                ? translate("pwa.stream.serverDegraded")
                : backendMode === "normal"
                  ? translate("pwa.stream.serverNormal")
                  : translate("pwa.stream.serverUnknown")}
            </dd>
          </dl>

          <fieldset className="pwa-transport-fieldset">
            <legend>{translate("pwa.stream.connectionMethod")}</legend>
            <div className="pwa-transport-options">
              {(
                [
                  ["auto", translate("pwa.stream.transportAuto")],
                  ["ws", translate("pwa.stream.transportWs")],
                  ["sse", translate("pwa.stream.transportSse")],
                ] as const
              ).map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  className="chip chip-sm"
                  aria-pressed={transportPreference === value}
                  onClick={() => onTransportChange(value)}
                >
                  {label}
                </button>
              ))}
            </div>
          </fieldset>

          <button type="button" onClick={onResync}>
            {translate("pwa.stream.resync")}
          </button>
        </div>

      </section>
    </div>
  );
}
