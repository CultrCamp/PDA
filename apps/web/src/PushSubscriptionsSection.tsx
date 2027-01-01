import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { ChatRequestError } from "./chat.ts";
import {
  deletePushSubscription,
  listPushSubscriptions,
  readPushSupport,
  subscribeForWebPush,
} from "./notifications.ts";
import type { PushPermissionState, PushSubscriptionView } from "./notifications.ts";
import { Button } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";
import type { I18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

export interface PushSubscriptionsSectionProps {
  readonly swRegistration?: ServiceWorkerRegistration | null;
}

type ListState = "loading" | "ready" | "error";

type Feedback =
  | {
      readonly kind: "key";
      readonly key: MessageKey;
      readonly tone: "status" | "alert";
    }
  | {
      readonly kind: "text";
      readonly text: string;
      readonly tone: "status" | "alert";
    };

const PERMISSION_LABEL_KEYS: Record<PushPermissionState, MessageKey> = {
  granted: "push.permission.granted",
  denied: "push.permission.denied",
  unsupported: "push.permission.unsupported",
  default: "push.permission.default",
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
  t: I18n["t"],
): string {
  if (item.device_id === localDeviceId) return t("push.thisDevice");
  const prefix = item.device_id.slice(0, 12);
  return t("push.deviceLabel", {
    id: `${prefix}${item.device_id.length > 12 ? "…" : ""}`,
  });
}

export function PushSubscriptionsSection({
  swRegistration = null,
}: PushSubscriptionsSectionProps): ReactNode {
  const { t } = useI18n();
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
          kind: "key",
          key: "push.error.prepare",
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
        kind: "key",
        key: "push.subscribed",
        tone: "status",
      });
    } catch (reason) {
      setFeedback(
        reason instanceof Error
          ? { kind: "text", text: reason.message, tone: "alert" }
          : { kind: "key", key: "push.error.subscribe", tone: "alert" },
      );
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
        throw new Error(t("push.error.deleteUnconfirmed"));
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
      setFeedback({ kind: "key", key: "push.deleted", tone: "status" });
    } catch (reason) {
      if (reason instanceof ChatRequestError && reason.status === 404) {
        setSubscriptions((previous) =>
          previous.filter((candidate) => candidate.id !== item.id),
        );
        setFeedback({ kind: "key", key: "push.alreadyDeleted", tone: "status" });
      } else {
        setFeedback({ kind: "key", key: "push.error.delete", tone: "alert" });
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
        {t(PERMISSION_LABEL_KEYS[notificationPermission])}
      </p>
      <p className="pwa-note">{pushSupport.reason}</p>

      {listState === "loading" && (
        <p className="pwa-note" role="status">
          {t("push.listLoading")}
        </p>
      )}

      {listState === "error" && (
        <>
          <p className="pwa-note" role="alert">
            {t("push.listError")}
          </p>
          <Button
            type="button"
            size="sm"
            onClick={() => setReloadNonce((value) => value + 1)}
          >
            {t("push.retry")}
          </Button>
        </>
      )}

      {listState === "ready" && subscriptions.length === 0 && (
        <p className="pwa-note">{t("push.empty")}</p>
      )}

      {listState === "ready" && subscriptions.length > 0 && (
        <>
          <p className="pwa-note">
            {t("push.summary", {
              total: subscriptions.length,
              active: activeCount,
            })}
          </p>
          <ul
            className="pwa-subscription-list"
            aria-label={t("push.listLabel")}
          >
            {subscriptions.map((item) => {
              const label = subscriptionLabel(item, localDeviceId, t);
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
                    <span className="badge">
                      {item.active ? t("push.active") : t("push.inactive")}
                    </span>
                  </span>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={pushBusy || deletingId !== null}
                    aria-busy={deleting}
                    aria-label={t("push.removeAria", { label })}
                    onClick={() => void onDeleteSubscription(item)}
                  >
                    {deleting ? t("push.removing") : t("push.remove")}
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
          {pushBusy ? t("push.subscribing") : t("push.enable")}
        </Button>
      </div>

      {feedback && (
        <p
          className="pwa-feedback"
          role={feedback.tone}
          tabIndex={-1}
          ref={feedbackRef}
        >
          {feedback.kind === "key" ? t(feedback.key) : feedback.text}
        </p>
      )}

      <p className="pwa-note">
        {t("push.fallbackBefore")}
        <a href="/app/inbox">/app/inbox</a>
        {t("push.fallbackAfter")}
      </p>
    </div>
  );
}
