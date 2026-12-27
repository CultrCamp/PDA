import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { ChatRequestError } from "./chat.ts";
import {
  deletePushSubscription,
  listPushSubscriptions,
  readPushSupport,
  subscribeForWebPush,
} from "./notifications.ts";
import type { PushSubscriptionView } from "./notifications.ts";
import { Button } from "./ui/primitives";

export interface PushSubscriptionsSectionProps {
  readonly swRegistration?: ServiceWorkerRegistration | null;
}

type ListState = "loading" | "ready" | "error";

type Feedback = {
  readonly text: string;
  readonly tone: "status" | "alert";
};

function readLocalDeviceId(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return window.localStorage.getItem("pda-device-id");
  } catch {
    return null;
  }
}

function ensureLocalDeviceId(): string {
  const existing = readLocalDeviceId();
  if (existing) return existing;
  const generated =
    typeof crypto !== "undefined" && "randomUUID" in crypto
      ? crypto.randomUUID()
      : `device-${Date.now()}`;
  try {
    window.localStorage.setItem("pda-device-id", generated);
  } catch {
    // Storage may be unavailable; the generated ID still identifies this session.
  }
  return generated;
}

function subscriptionLabel(
  item: PushSubscriptionView,
  localDeviceId: string | null,
): string {
  if (item.device_id === localDeviceId) return "이 기기";
  const prefix = item.device_id.slice(0, 12);
  return `기기 ${prefix}${item.device_id.length > 12 ? "…" : ""}`;
}

export function PushSubscriptionsSection({
  swRegistration = null,
}: PushSubscriptionsSectionProps): ReactNode {
  const [subscriptions, setSubscriptions] = useState<PushSubscriptionView[]>([]);
  const [listState, setListState] = useState<ListState>("loading");
  const [reloadNonce, setReloadNonce] = useState(0);
  const [pushBusy, setPushBusy] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [resolvedSwRegistration, setResolvedSwRegistration] =
    useState<ServiceWorkerRegistration | null>(null);
  const feedbackRef = useRef<HTMLParagraphElement | null>(null);
  const pushSupport = readPushSupport();
  const notificationPermission = pushSupport.permission;
  const localDeviceId = readLocalDeviceId();
  const effectiveSwRegistration = swRegistration ?? resolvedSwRegistration;

  useEffect(() => {
    if (swRegistration) return;
    if (typeof navigator === "undefined" || !("serviceWorker" in navigator)) {
      setResolvedSwRegistration(null);
      return;
    }
    let active = true;
    const lookup = async (): Promise<ServiceWorkerRegistration | null> => {
      try {
        if (typeof navigator.serviceWorker.getRegistration !== "function") {
          return null;
        }
        return (await navigator.serviceWorker.getRegistration()) ?? null;
      } catch {
        return null;
      }
    };
    void lookup().then((registration) => {
      if (!active) return;
      setResolvedSwRegistration(registration);
    });
    return () => {
      active = false;
    };
  }, [swRegistration]);

  useEffect(() => {
    const controller = new AbortController();
    setListState("loading");
    void listPushSubscriptions(controller.signal).then(
      (page) => {
        if (controller.signal.aborted) return;
        setSubscriptions(page.items);
        setListState("ready");
      },
      (reason: unknown) => {
        if (controller.signal.aborted) return;
        if (reason instanceof ChatRequestError && reason.status === 404) {
          // Legacy isolated fixtures do not install the push API.
          setSubscriptions([]);
          setListState("ready");
          return;
        }
        setListState("error");
      },
    );
    return () => controller.abort();
  }, [reloadNonce]);

  useEffect(() => {
    if (feedback) feedbackRef.current?.focus();
  }, [feedback]);

  async function onEnablePush() {
    setPushBusy(true);
    setFeedback(null);
    try {
      let registration = effectiveSwRegistration;
      if (
        !registration &&
        typeof navigator !== "undefined" &&
        "serviceWorker" in navigator
      ) {
        try {
          registration =
            (await navigator.serviceWorker.getRegistration()) ?? null;
        } catch {
          registration = null;
        }
      }
      if (!registration) {
        setFeedback({
          text: "Service Worker가 등록되지 않아 Web Push를 구독할 수 없습니다.",
          tone: "alert",
        });
        return;
      }
      const deviceId = ensureLocalDeviceId();
      const saved = await subscribeForWebPush(registration, deviceId);
      setSubscriptions((previous) => [
        ...previous.filter((item) => item.device_id !== saved.device_id),
        saved,
      ]);
      setFeedback({
        text: "이 기기의 Web Push 구독이 등록되었습니다.",
        tone: "status",
      });
    } catch (reason) {
      setFeedback({
        text:
          reason instanceof Error
            ? reason.message
            : "Web Push를 구독하지 못했습니다. 인박스에서 알림을 확인할 수 있습니다.",
        tone: "alert",
      });
    } finally {
      setPushBusy(false);
    }
  }

  async function onDeleteSubscription(item: PushSubscriptionView) {
    setDeletingId(item.id);
    setFeedback(null);
    try {
      const result = await deletePushSubscription(item.id);
      if (result.deleted !== true) {
        throw new Error("구독 삭제가 확인되지 않았습니다.");
      }
      setSubscriptions((previous) =>
        previous.filter((candidate) => candidate.id !== item.id),
      );
      if (localDeviceId !== null && item.device_id === localDeviceId) {
        try {
          let registration = effectiveSwRegistration;
          if (
            !registration &&
            typeof navigator !== "undefined" &&
            "serviceWorker" in navigator
          ) {
            registration =
              (await navigator.serviceWorker
                .getRegistration()
                .catch(() => null)) ?? null;
          }
          const current = await registration?.pushManager.getSubscription();
          if (current) await current.unsubscribe();
        } catch {
          // Local browser subscription cleanup is best-effort.
        }
      }
      setFeedback({ text: "구독을 삭제했습니다.", tone: "status" });
    } catch (reason) {
      if (reason instanceof ChatRequestError && reason.status === 404) {
        setSubscriptions((previous) =>
          previous.filter((candidate) => candidate.id !== item.id),
        );
        setFeedback({ text: "이미 삭제된 구독입니다.", tone: "status" });
      } else {
        setFeedback({ text: "구독을 삭제하지 못했습니다.", tone: "alert" });
      }
    } finally {
      setDeletingId(null);
    }
  }

  const activeCount = subscriptions.filter((item) => item.active).length;

  return (
    <div className="push-subscriptions">
      <p
        className="pwa-guidance"
        data-notification-permission={notificationPermission}
      >
        {notificationPermission === "granted"
          ? "브라우저 알림이 허용되어 있습니다."
          : notificationPermission === "denied"
            ? "알림 권한이 거부되어 있습니다."
            : notificationPermission === "unsupported"
              ? "이 브라우저 환경에서는 웹 알림이 지원되지 않습니다."
              : "알림 권한이 아직 설정되지 않았습니다."}
      </p>
      <p className="pwa-note">{pushSupport.reason}</p>

      {listState === "loading" && (
        <p className="pwa-note" role="status">
          구독 목록을 불러오는 중입니다.
        </p>
      )}

      {listState === "error" && (
        <>
          <p className="pwa-note" role="alert">
            구독 목록을 불러오지 못했습니다.
          </p>
          <Button
            type="button"
            size="sm"
            onClick={() => setReloadNonce((value) => value + 1)}
          >
            다시 시도
          </Button>
        </>
      )}

      {listState === "ready" && subscriptions.length === 0 && (
        <p className="pwa-note">등록된 Web Push 구독이 없습니다.</p>
      )}

      {listState === "ready" && subscriptions.length > 0 && (
        <>
          <p className="pwa-note">
            등록된 기기 구독 {subscriptions.length}개 (활성 {activeCount}개)
          </p>
          <ul
            className="pwa-subscription-list"
            aria-label="등록된 Web Push 구독"
          >
            {subscriptions.map((item) => {
              const label = subscriptionLabel(item, localDeviceId);
              const deleting = deletingId === item.id;
              return (
                <li
                  key={item.id}
                  className="pwa-subscription-row"
                  data-subscription-id={item.id}
                  data-active={item.active ? "true" : "false"}
                >
                  <span className="pwa-subscription-meta">
                    <span>{label}</span>
                    <span className="badge">{item.active ? "활성" : "비활성"}</span>
                  </span>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={pushBusy || deletingId !== null}
                    aria-busy={deleting}
                    aria-label={`${label} 구독 삭제`}
                    onClick={() => void onDeleteSubscription(item)}
                  >
                    {deleting ? "삭제 중…" : "구독 삭제"}
                  </Button>
                </li>
              );
            })}
          </ul>
        </>
      )}

      <div className="provider-actions">
        <Button
          type="button"
          variant="primary"
          size="sm"
          disabled={
            pushBusy ||
            deletingId !== null ||
            !pushSupport.supported ||
            !effectiveSwRegistration
          }
          onClick={() => void onEnablePush()}
        >
          {pushBusy ? "구독 중…" : "이 기기에서 Web Push 켜기"}
        </Button>
      </div>

      {feedback && (
        <p
          className="pwa-feedback"
          role={feedback.tone}
          tabIndex={-1}
          ref={feedbackRef}
        >
          {feedback.text}
        </p>
      )}

      <p className="pwa-note">
        알림이 거부되었거나 오프라인·미지원 환경에서는 인박스(
        <a href="/app/inbox">/app/inbox</a>)에서 항상 알림을 확인할 수 있습니다.
      </p>
    </div>
  );
}
