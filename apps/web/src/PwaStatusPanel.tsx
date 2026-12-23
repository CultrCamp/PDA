import { useEffect, useRef, useState } from "react";
import type { InstallSupportInfo } from "./pwa";
import type { RealtimeTransport, TransportPreference } from "./realtime";
import {
  listPushSubscriptions,
  readPushSupport,
  subscribeForWebPush,
} from "./notifications.ts";
import type { PushSubscriptionView } from "./notifications.ts";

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
  readonly connectionLabel: string;
  readonly activeTransport: RealtimeTransport | null;
  readonly transportPreference: TransportPreference;
  readonly onTransportChange: (next: TransportPreference) => void;
  readonly lastEventSeq: number;
  readonly backendMode: "normal" | "degraded" | "unknown";
  readonly onResync: () => void;
  readonly swRegistration?: ServiceWorkerRegistration | null;
}

function readNotificationPermission(): "granted" | "denied" | "default" | "unsupported" {
  return readPushSupport().permission;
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
  connectionLabel,
  activeTransport,
  transportPreference,
  onTransportChange,
  lastEventSeq,
  backendMode,
  onResync,
  swRegistration = null,
}: PwaStatusPanelProps) {
  const drawerRef = useRef<HTMLElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const [subscriptions, setSubscriptions] = useState<PushSubscriptionView[]>([]);
  const [pushFeedback, setPushFeedback] = useState("");
  const [pushBusy, setPushBusy] = useState(false);
  const pushSupport = readPushSupport();

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    void listPushSubscriptions(controller.signal).then(
      (page) => {
        if (!controller.signal.aborted) setSubscriptions(page.items);
      },
      () => {
        // Subscription list is optional in isolated fixtures.
      },
    );
    return () => controller.abort();
  }, [open]);

  async function onEnablePush() {
    setPushBusy(true);
    try {
      const deviceId =
        typeof window !== "undefined" && window.localStorage.getItem("pda-device-id")
          ? (window.localStorage.getItem("pda-device-id") as string)
          : (() => {
              const generated =
                typeof crypto !== "undefined" && "randomUUID" in crypto
                  ? crypto.randomUUID()
                  : `device-${Date.now()}`;
              window.localStorage.setItem("pda-device-id", generated);
              return generated;
            })();
      const saved = await subscribeForWebPush(swRegistration, deviceId);
      setSubscriptions((previous) => [
        ...previous.filter((item) => item.device_id !== saved.device_id),
        saved,
      ]);
      setPushFeedback("이 기기의 Web Push 구독이 등록되었습니다.");
    } catch (reason) {
      setPushFeedback(
        reason instanceof Error
          ? reason.message
          : "Web Push를 구독하지 못했습니다. 인박스에서 알림을 확인할 수 있습니다.",
      );
    } finally {
      setPushBusy(false);
    }
  }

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

  const notificationPermission = readNotificationPermission();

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
              {swRegistered ? "오프라인 Shell 활성" : "Service Worker 미등록"}
            </span>
          </p>
          <p className="pwa-guidance">{installInfo.guidance}</p>
          <p className="pwa-note">
            정적 앱 화면(Shell)만 오프라인 캐시하며, 대화·인증 등 민감 API 응답은{" "}
            <code>no-store</code>로 캐시하지 않습니다.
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
          <p className="pwa-guidance" data-notification-permission={notificationPermission}>
            {notificationPermission === "granted"
              ? "브라우저 알림이 허용되어 있습니다."
              : notificationPermission === "denied"
                ? "알림 권한이 거부되어 있습니다."
                : notificationPermission === "unsupported"
                  ? "이 브라우저 환경에서는 웹 알림이 지원되지 않습니다."
                  : "알림 권한이 아직 설정되지 않았습니다."}
          </p>
          <p className="pwa-note">{pushSupport.reason}</p>
          <p className="pwa-note">
            {subscriptions.length > 0
              ? `등록된 기기 구독 ${subscriptions.length}개 (활성 ${
                  subscriptions.filter((item) => item.active).length
                }개)`
              : "등록된 Web Push 구독이 없습니다."}
          </p>
          <button
            type="button"
            disabled={pushBusy || !pushSupport.supported}
            onClick={() => void onEnablePush()}
          >
            {pushBusy ? "구독 중…" : "이 기기에서 Web Push 켜기"}
          </button>
          {pushFeedback && <p className="pwa-feedback">{pushFeedback}</p>}
          <p className="pwa-note">
            알림이 거부되었거나 오프라인·미지원 환경에서는 인박스(
            <a href="/app/inbox">/app/inbox</a>)에서 항상 알림을 확인할 수 있습니다.
          </p>
        </div>

        <div className="pwa-section">
          <h3>실시간 스트림 및 동기화</h3>
          <dl className="pwa-kv">
            <dt>네트워크</dt>
            <dd>{online ? "온라인" : "오프라인"}</dd>
            <dt>실시간 상태</dt>
            <dd>{connectionLabel}</dd>
            <dt>활성 전송</dt>
            <dd>
              {activeTransport === "ws"
                ? "WebSocket (/api/v1/events/ws)"
                : activeTransport === "sse"
                  ? "SSE 텍스트 스트림 (/api/v1/events/stream)"
                  : "미연결"}
            </dd>
            <dt>동기화 커서</dt>
            <dd>seq #{lastEventSeq}</dd>
            <dt>서버 모드</dt>
            <dd>
              {backendMode === "degraded"
                ? "제한 모드 (Degraded)"
                : backendMode === "normal"
                  ? "정상 (Normal)"
                  : "확인 중"}
            </dd>
          </dl>

          <fieldset className="pwa-transport-fieldset">
            <legend>실시간 전송 방식</legend>
            <div className="pwa-transport-options">
              {(
                [
                  ["auto", "자동 (WS 우선)"],
                  ["ws", "WebSocket"],
                  ["sse", "SSE (텍스트)"],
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
