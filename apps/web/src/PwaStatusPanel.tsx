import { useEffect, useRef } from "react";
import { syncStatusLabel } from "./pwa";
import type { InstallSupportInfo } from "./pwa";
import type { RealtimeTransport, TransportPreference } from "./realtime";
import { PushSubscriptionsSection } from "./PushSubscriptionsSection";

export interface PwaCapabilities {
  readonly secureContext: boolean;
  readonly serviceWorkerSupported: boolean;
}

export function pwaOfflineStatusLabel(
  swRegistered: boolean,
  capabilities: PwaCapabilities,
): string {
  if (swRegistered) return "오프라인 사용 가능";
  if (!capabilities.secureContext || !capabilities.serviceWorkerSupported) {
    return "오프라인 사용 불가";
  }
  return "오프라인 사용 준비 중";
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
          <h2 id="pwa-panel-title">앱 설치 및 연결 상태</h2>
          <button
            ref={closeButtonRef}
            type="button"
            className="chip"
            onClick={onClose}
            aria-label="앱 상태 패널 닫기"
          >
            닫기
          </button>
        </div>

        <div className="pwa-section" data-install-status={installInfo.status}>
          <h3>PWA 설치</h3>
          <p className="pwa-badge-row">
            <span className="badge badge-primary">{installInfo.label}</span>
            <span className="badge">
              {pwaOfflineStatusLabel(swRegistered, capabilities)}
            </span>
          </p>
          <p className="pwa-guidance">{installInfo.guidance}</p>
          <p className="pwa-note">
            앱 화면만 오프라인으로 저장하며, 대화·인증 같은 민감한 응답은 저장하지 않습니다.
          </p>
          {installInfo.status === "prompt-ready" && (
            <button type="button" onClick={() => void onInstall()} disabled={installing}>
              {installing ? "설치 확인 중…" : "이 기기에 PWA 설치"}
            </button>
          )}
          {installFeedback && <p className="pwa-feedback">{installFeedback}</p>}
          {swUpdateAvailable && (
            <div className="pwa-update-box">
              <p>새 버전이 준비되었습니다. 적용하면 이전 캐시를 정리합니다.</p>
              <button type="button" onClick={onApplySwUpdate}>
                새 버전 적용
              </button>
            </div>
          )}
        </div>

        <div className="pwa-section">
          <h3>알림 및 Web Push</h3>
          <PushSubscriptionsSection swRegistration={swRegistration} />
        </div>

        <div className="pwa-section">
          <h3>실시간 스트림 및 동기화</h3>
          <dl className="pwa-kv">
            <dt>네트워크</dt>
            <dd>{online ? "온라인" : "오프라인"}</dd>
            <dt>실시간 상태</dt>
            <dd>{connectionLabel}</dd>
            <dt>연결 방식</dt>
            <dd>
              {activeTransport === "ws"
                ? "실시간 연결"
                : activeTransport === "sse"
                  ? "텍스트 연결"
                  : "연결 안 됨"}
            </dd>
            <dt>동기화 상태</dt>
            <dd>
              {syncStatusLabel({
                online,
                connected,
                synced,
                reconnecting,
              })}
            </dd>
            <dt>서버 상태</dt>
            <dd>
              {backendMode === "degraded"
                ? "일부 기능 제한"
                : backendMode === "normal"
                  ? "정상"
                  : "확인 중"}
            </dd>
          </dl>

          <fieldset className="pwa-transport-fieldset">
            <legend>연결 방식</legend>
            <div className="pwa-transport-options">
              {(
                [
                  ["auto", "자동"],
                  ["ws", "실시간 연결"],
                  ["sse", "텍스트 연결"],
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
            지금 재동기화
          </button>
        </div>

      </section>
    </div>
  );
}
