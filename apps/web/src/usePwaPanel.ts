import { useEffect, useRef, useState } from "react";
import {
  detectInstallSupport,
  readCurrentInstallEnvironment,
  registerAppServiceWorker,
} from "./pwa";
import type { BeforeInstallPromptEvent } from "./pwa";
import { t } from "./i18n/store.ts";

export interface PwaPanelOptions {
  /** Called when the browser goes back online (after setting online=true). */
  readonly onOnline: () => void;
  /** Called when the browser goes offline (after setting online=false). */
  readonly onOffline: () => void;
}

/**
 * Device-local PWA state: network online flag, service worker registration,
 * install prompt and the "앱·연결" panel open state.
 */
export function usePwaPanel({ onOnline, onOffline }: PwaPanelOptions) {
  const [online, setOnline] = useState(() =>
    typeof navigator === "undefined" ? true : navigator.onLine,
  );
  const [pwaPanelOpen, setPwaPanelOpen] = useState(false);
  const [installPrompt, setInstallPrompt] = useState<BeforeInstallPromptEvent | null>(null);
  const [installing, setInstalling] = useState(false);
  const [installFeedback, setInstallFeedback] = useState("");
  const [swRegistered, setSwRegistered] = useState(false);
  const [swUpdateAvailable, setSwUpdateAvailable] = useState(false);
  const swRegistrationRef = useRef<ServiceWorkerRegistration | null>(null);
  const callbacksRef = useRef({ onOnline, onOffline });
  callbacksRef.current = { onOnline, onOffline };

  useEffect(() => {
    const handleOnline = () => {
      setOnline(true);
      callbacksRef.current.onOnline();
    };
    const handleOffline = () => {
      setOnline(false);
      callbacksRef.current.onOffline();
    };
    const onBeforeInstallPrompt = (event: Event) => {
      event.preventDefault();
      setInstallPrompt(event as BeforeInstallPromptEvent);
    };
    const onAppInstalled = () => {
      setInstallPrompt(null);
      setInstallFeedback(t("pwa.install.installedFeedback"));
    };

    window.addEventListener("online", handleOnline);
    window.addEventListener("offline", handleOffline);
    window.addEventListener("beforeinstallprompt", onBeforeInstallPrompt);
    window.addEventListener("appinstalled", onAppInstalled);

    let active = true;
    void registerAppServiceWorker(() => {
      if (active) setSwUpdateAvailable(true);
    }).then((registration) => {
      if (!active || !registration) return;
      swRegistrationRef.current = registration;
      setSwRegistered(true);
    });

    return () => {
      active = false;
      window.removeEventListener("online", handleOnline);
      window.removeEventListener("offline", handleOffline);
      window.removeEventListener("beforeinstallprompt", onBeforeInstallPrompt);
      window.removeEventListener("appinstalled", onAppInstalled);
    };
  }, []);

  async function handleInstallPwa() {
    if (!installPrompt) return;
    setInstalling(true);
    setInstallFeedback("");
    try {
      await installPrompt.prompt();
      const choice = await installPrompt.userChoice;
      setInstallFeedback(
        choice.outcome === "accepted"
          ? t("pwa.install.inProgress")
          : t("pwa.install.cancelled"),
      );
      if (choice.outcome === "accepted") setInstallPrompt(null);
    } catch {
      setInstallFeedback(t("pwa.install.promptError"));
    } finally {
      setInstalling(false);
    }
  }

  function handleApplySwUpdate() {
    const waiting = swRegistrationRef.current?.waiting;
    if (waiting) {
      waiting.postMessage({ type: "SKIP_WAITING" });
    }
    setSwUpdateAvailable(false);
    window.location.reload();
  }

  const installInfo = detectInstallSupport(
    readCurrentInstallEnvironment(installPrompt !== null),
  );

  return {
    online,
    pwaPanelOpen,
    setPwaPanelOpen,
    installing,
    installFeedback,
    swRegistered,
    swUpdateAvailable,
    swRegistrationRef,
    installInfo,
    handleInstallPwa,
    handleApplySwUpdate,
  };
}
