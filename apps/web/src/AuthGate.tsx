import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { AppearanceSettings } from "./AppearanceSettings";
import { AutomationSettings } from "./AutomationSettings";
import { CharacterSettings } from "./CharacterSettings";
import { DiagnosticsSettings } from "./DiagnosticsSettings";
import { IntegrationsSettings } from "./IntegrationsSettings";
import { NotificationSettings } from "./NotificationSettings.tsx";
import { OperationsLogsView } from "./OperationsLogsView";
import { OperationsSettings } from "./OperationsSettings";
import { ProviderSettings } from "./ProviderSettings";
import { SecuritySettings } from "./SecuritySettings";
import { ServerSettings } from "./ServerSettings";
import { ServerTimezoneProvider } from "./ServerTimezoneContext";
import { SettingsFrame } from "./SettingsFrame";
import { SettingsHub } from "./SettingsHub";
import { SetupWizard } from "./SetupWizard";
import type { SetupStatus } from "./setupApi";
import {
  authenticatedFetch,
  command,
  deviceTrustKindMessage,
  onDeviceAuthIssue,
  passkey,
  reissueExpiredSession,
  startPeriodicSessionRotation,
  subscribeAuthSessionChannel,
} from "./authApi";
import type { DeviceTrustErrorKind } from "./authApi";
import { getDeviceKeyState, setActiveDeviceBinding } from "./deviceKey.ts";
import { useI18n } from "./i18n/store.ts";
import { readSidebarCollapsed, writeSidebarCollapsed } from "./devicePrefs";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry";
import {
  isSettingsPath,
  linkClickHandler,
  navigateTo,
  parseAppRoute,
  settingsPageTitle,
} from "./navigation";
import { safeReturnPath } from "./notificationPolicy";
import { useAppearance } from "./useAppearance";
import { useCommandAction } from "./useCommandAction";
import {
  AuthSteps,
  ConnectionErrorCard,
  LoginCard,
  OwnerSetupCard,
  RecoverCard,
  RecoveryPasskeyCard,
} from "./AuthScreens";
import { AuthLayout, MobileTopBar, ReadySoonView } from "./ui/shell";
import { Button } from "./ui/primitives";

export type DeviceKeyState = "none" | "active" | "retired" | "revoked" | "missing";

export type Status = {
  mode: "enforce" | "disabled";
  authenticated: boolean;
  setup_pending: boolean;
  recovery_pending?: boolean;
  warning?: string;
  device_trusted?: boolean;
  assurance_level?: number;
  step_up_required?: boolean;
  device_key_state?: DeviceKeyState;
  device_id?: string | null;
  session_id?: string | null;
};

/**
 * Mirror the server-reported session assurance into the in-memory Device
 * binding. Level 0, unauthenticated, revoked and logout states clear it; a
 * Level 0 login is never promoted automatically.
 */
export function syncDeviceBindingFromStatus(
  status: Partial<Status> | null | undefined,
): void {
  if (
    status?.authenticated === true &&
    typeof status.assurance_level === "number" &&
    status.assurance_level >= 1 &&
    typeof status.device_id === "string" &&
    status.device_id !== "" &&
    typeof status.session_id === "string" &&
    status.session_id !== "" &&
    status.device_key_state !== "revoked"
  ) {
    setActiveDeviceBinding({
      deviceId: status.device_id,
      sessionId: status.session_id,
    });
    return;
  }
  setActiveDeviceBinding(null);
}

export function AuthGate({ children }: { children: ReactNode }) {
  useAppearance();
  const { t } = useI18n();
  const [status, setStatus] = useState<Status>();
  const [unavailable, setUnavailable] = useState(false);
  const [legacy, setLegacy] = useState(false);
  const [token, setToken] = useState("");
  const [passkeyName, setPasskeyName] = useState("");
  const [code, setCode] = useState("");
  const [page, setPage] = useState(location.pathname);
  const [setupStatus, setSetupStatus] = useState<SetupStatus | null | undefined>(undefined);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(readSidebarCollapsed);
  const [deviceIssue, setDeviceIssue] = useState<DeviceTrustErrorKind | null>(null);
  const [online, setOnline] = useState(() =>
    typeof navigator === "undefined" ? true : navigator.onLine,
  );
  const refreshRef = useRef<() => Promise<void>>(async () => {});
  const deviceIssueRef = useRef<DeviceTrustErrorKind | null>(null);
  const reissueAttemptedRef = useRef(false);
  const { busy, error, setError, run } = useCommandAction(() => refreshRef.current());

  useEffect(() => {
    const onOnline = () => setOnline(true);
    const onOffline = () => setOnline(false);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, []);

  const refresh = useCallback(async () => {
    try {
      const response = await authenticatedFetch("/api/v1/auth/status", { cache: "no-store" });
      // Existing isolated chat fixtures do not install the authentication module.
      if (response.status === 404) { setLegacy(true); setActiveDeviceBinding(null); return; }
      if (!response.ok) throw new Error(t("auth.gate.serviceError"));
      let next = await response.json() as Status;
      if (
        !next.authenticated &&
        next.mode === "enforce" &&
        !next.setup_pending &&
        !next.recovery_pending &&
        deviceIssueRef.current === null &&
        !reissueAttemptedRef.current
      ) {
        // Browser/PWA restart or long idle: try to resume the expired session
        // once per page lifecycle using the stored device key, then re-read
        // the status so the user never sees a login screen unnecessarily.
        try {
          const keyState = await getDeviceKeyState();
          if (keyState.status === "ready") {
            reissueAttemptedRef.current = true;
            const reissued = await reissueExpiredSession();
            if (reissued) {
              const retry = await authenticatedFetch("/api/v1/auth/status", {
                cache: "no-store",
              });
              if (retry.ok && retry.status !== 404) {
                next = await retry.json() as Status;
              }
            }
          }
        } catch {
          // Resume is best-effort; fall through to the normal login flow.
        }
      }
      setStatus(next);
      if (deviceIssueRef.current === null) {
        syncDeviceBindingFromStatus(next);
      } else {
        // A device recovery is pending; never restore a broken Level 1 binding
        // until the user completes a fresh login.
        setActiveDeviceBinding(null);
      }
      setUnavailable(false);
      const signedIn = next.authenticated || (next.mode === "disabled" && !next.setup_pending);
      if (signedIn) {
        try {
          const setupResponse = await authenticatedFetch("/api/v1/setup/status", { cache: "no-store" });
          if (isSessionExpiredStatus(setupResponse.status)) {
            expireSession();
            return;
          }
          setSetupStatus(setupResponse.ok ? await setupResponse.json() as SetupStatus : null);
        } catch {
          setSetupStatus(null);
        }
      } else {
        setSetupStatus(undefined);
      }
    } catch (failure) {
      setUnavailable(true);
      const isNetworkFailure = !navigator.onLine || failure instanceof TypeError;
      setError(
        isNetworkFailure
          ? t("auth.gate.offlineError")
          : failure instanceof Error
            ? failure.message
            : t("auth.gate.statusError"),
      );
    }
  }, [setError, t]);
  refreshRef.current = refresh;

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    return onDeviceAuthIssue((kind) => {
      const previous = deviceIssueRef.current;
      deviceIssueRef.current = kind;
      setDeviceIssue(kind);
      const message = deviceTrustKindMessage(kind);
      if (message) setError(message);
      if (previous !== kind) void refreshRef.current();
    });
  }, [setError]);
  useEffect(() => {
    const syncPath = () => setPage(location.pathname);
    const syncHistory = () => {
      syncPath();
      void refresh();
    };
    const onPageShow = (event: PageTransitionEvent) => {
      // A bfcache restore must not show the expired app view.
      if (event.persisted) void refresh();
    };
    window.addEventListener("popstate", syncHistory);
    window.addEventListener("pda:navigate", syncPath);
    window.addEventListener("pageshow", onPageShow);
    return () => {
      window.removeEventListener("popstate", syncHistory);
      window.removeEventListener("pda:navigate", syncPath);
      window.removeEventListener("pageshow", onPageShow);
    };
  }, [refresh]);

  const levelOneAuthenticated =
    status?.authenticated === true && (status.assurance_level ?? 0) >= 1;
  useEffect(() => {
    const unsubscribeSession = subscribeAuthSessionChannel();
    const stopRotation = levelOneAuthenticated
      ? startPeriodicSessionRotation()
      : () => {};
    return () => {
      stopRotation();
      unsubscribeSession();
    };
  }, [levelOneAuthenticated]);

  function navigate(path: string) {
    navigateTo(path, { replace: true });
    setPage(path.split(/[?#]/, 1)[0] || "/app");
    setPasskeyName("");
  }
  function toggleSidebar() {
    setSidebarCollapsed((previous) => {
      const next = !previous;
      writeSidebarCollapsed(next);
      return next;
    });
  }
  function passkeyLabel(): string | undefined {
    const value = passkeyName.trim();
    return value === "" ? undefined : value;
  }

  const settingsPath = isSettingsPath(page);
  const security = page === "/settings/security";
  const server = page === "/settings/server";
  const providers = page === "/settings/providers";
  const integrations = page === "/settings/integrations";
  const notifications = page === "/settings/notifications";
  const diagnostics = page === "/settings/diagnostics";
  const operationsLogs = page === "/settings/operations/logs";
  const operations = page === "/settings/operations";
  const character = page === "/settings/character" || page.startsWith("/settings/character/");
  const appearance = page === "/settings/appearance";
  const automation = page === "/settings/automation";
  const setup = page === "/setup";
  const licenses = page === "/licenses";
  const settingsTitle = settingsPageTitle(page);
  const pageTitle = (() => {
    if (licenses) return t("settings.license");
    if (setup) return t("setup.title");
    if (settingsPath) return settingsTitle;
    if (page === "/login") return t("auth.login.title");
    if (page === "/recover") return t("auth.recover.title");
    const route = parseAppRoute(page);
    switch (route.kind) {
      case "companion":
      case "conversation":
        return t("nav.chat");
      case "history":
        return t("nav.history");
      case "inbox":
      case "notification":
        return t("nav.inbox");
      case "memories":
        return t("nav.memory");
      case "knowledge":
        return t("nav.knowledge");
      case "agentic-tasks":
      case "agentic-task":
        return t("nav.agentic");
      case "infra":
      case "incident":
      case "infra-target":
        return t("nav.server");
      case "ready":
        return route.title;
    }
  })();

  useEffect(() => {
    if (typeof document !== "undefined") {
      document.title = pageTitle;
    }
  }, [pageTitle]);

  if (legacy) {
    if (settingsPath) {
      return (
        <ServerTimezoneProvider mode="unavailable">
          <AuthLayout label={settingsTitle} wide>
            <h1>{settingsTitle}</h1>
            {appearance ? (
              <AppearanceSettings />
            ) : character ? (
              <CharacterSettings />
            ) : notifications ? (
              <NotificationSettings />
            ) : (
              <ReadySoonView title={settingsTitle} />
            )}
            <Button onClick={() => navigate("/app")}>{t("shell.goBack")}</Button>
          </AuthLayout>
        </ServerTimezoneProvider>
      );
    }
    return (
      <ServerTimezoneProvider mode="unavailable">
        <div className="app-shell">{children}</div>
      </ServerTimezoneProvider>
    );
  }

  const loggedIn = !deviceIssue && (status?.authenticated || (status?.mode === "disabled" && !status.setup_pending));

  if (loggedIn && !settingsPath && !setup && !licenses && !unavailable) {
    return (
      <ServerTimezoneProvider mode="authenticated">
        {status?.warning && <p className="auth-warning" role="alert">{status.warning}</p>}
        {children}
      </ServerTimezoneProvider>
    );
  }

  const connection = {
    label: online ? t("auth.status.online") : t("auth.status.offline"),
    connected: online,
  };
  const authMode =
    status?.mode === "disabled" ? t("auth.mode.disabled") : t("auth.mode.enabled");

  if (loggedIn && settingsPath) {
    const title = settingsTitle;
    const isHub = page === "/settings";
    const meta: Partial<Record<string, string>> = { "/settings/security": authMode };
    return (
      <ServerTimezoneProvider mode="authenticated">
        <SettingsFrame
          page={page}
          title={title}
          meta={meta}
          connection={connection}
          sidebarCollapsed={sidebarCollapsed}
          onToggleSidebar={toggleSidebar}
          mobileTopBar={
            isHub ? (
              <MobileTopBar title={t("settings.title")} badge={authMode} />
            ) : operationsLogs ? (
              <MobileTopBar
                title={title}
                backHref="/settings/operations"
                backLabel={t("settings.nav.operations")}
                onNavigate={navigateTo}
              />
            ) : (
              <MobileTopBar
                title={title}
                backHref="/settings"
                backLabel={t("settings.title")}
                onNavigate={navigateTo}
              />
            )
          }
        >
          {status?.warning && <p className="auth-warning" role="alert">{status.warning}</p>}
          {error && <p role="alert">{error}</p>}
          {isHub ? (
            <SettingsHub
              authMode={authMode}
              authDisabled={status?.mode === "disabled"}
              online={online}
            />
          ) : character ? (
            <CharacterSettings />
          ) : appearance ? (
            <AppearanceSettings />
          ) : providers ? (
            <ProviderSettings />
          ) : integrations ? (
            <IntegrationsSettings />
          ) : notifications ? (
            <NotificationSettings />
          ) : server ? (
            <ServerSettings status={setupStatus} onRefresh={refresh} />
          ) : security ? (
            <SecuritySettings
              onChanged={refresh}
              deviceStatus={{
                deviceTrusted: status?.device_trusted,
                assuranceLevel: status?.assurance_level,
                stepUpRequired: status?.step_up_required,
                deviceKeyState: status?.device_key_state,
                deviceId: status?.device_id,
                sessionId: status?.session_id,
              }}
            />
          ) : diagnostics ? (
            <DiagnosticsSettings />
          ) : operationsLogs ? (
            <OperationsLogsView />
          ) : operations ? (
            <OperationsSettings />
          ) : automation ? (
            <AutomationSettings />
          ) : (
            <ReadySoonView title={title} />
          )}
          {busy && <p role="status">{t("auth.gate.processing")}</p>}
        </SettingsFrame>
      </ServerTimezoneProvider>
    );
  }

  if (loggedIn && licenses) {
    return (
      <main className="licenses-page">
        <header className="licenses-top-bar">
          <a href="/app" className="mobile-back-link" onClick={linkClickHandler("/app")}>
            <span aria-hidden="true">‹</span>
            <span>{t("shell.goBack")}</span>
          </a>
          <h1>{t("settings.license")}</h1>
          <span className="licenses-meta">{t("settings.licensesMeta")}</span>
        </header>
        <div className="licenses-body">
          <ReadySoonView title={t("settings.license")} />
        </div>
      </main>
    );
  }

  if (setup && loggedIn) {
    return (
      <AuthLayout label={t("setup.title")} wide>
        <AuthSteps current={2} />
        <h1>{t("setup.title")}</h1>
        <SetupWizard status={setupStatus} onRefresh={refresh} />
      </AuthLayout>
    );
  }

  const returnPath = safeReturnPath(page, location.search, location.hash);

  return (
    <AuthLayout label={loggedIn ? settingsTitle : t("auth.gate.ownerAuth")}>
      {unavailable ? (
        <ConnectionErrorCard error={error} busy={busy} onRetry={() => void run(refresh)} />
      ) : !status ? (
        <p role="status">{t("auth.gate.checking")}</p>
      ) : page === "/recover" ? (
        <RecoverCard
          busy={busy}
          code={code}
          passkeyName={passkeyName}
          onCodeChange={setCode}
          onPasskeyNameChange={setPasskeyName}
          onBack={() => navigate("/login")}
          onSubmit={() =>
            void run(async () => {
              await command("recover", { code });
              setCode("");
              await passkey("register-options", {}, passkeyLabel());
              deviceIssueRef.current = null;
              setDeviceIssue(null);
              navigate("/settings/security");
            })
          }
        />
      ) : status.setup_pending ? (
        <OwnerSetupCard
          busy={busy}
          token={token}
          passkeyName={passkeyName}
          onTokenChange={setToken}
          onPasskeyNameChange={setPasskeyName}
          onSubmit={() =>
            void run(async () => {
              await passkey("setup-options", { token }, passkeyLabel());
              setToken("");
              setPasskeyName("");
              navigate("/setup");
            })
          }
        />
      ) : status.recovery_pending ? (
        <RecoveryPasskeyCard
          busy={busy}
          passkeyName={passkeyName}
          onPasskeyNameChange={setPasskeyName}
          onSubmit={() =>
            void run(async () => {
              await passkey("register-options", {}, passkeyLabel());
              navigate("/settings/security");
            })
          }
        />
      ) : (
        <LoginCard
          mode={status.mode}
          warning={status.warning}
          error={error}
          busy={busy}
          returnPath={returnPath}
          onLogin={() =>
            void run(async () => {
              await passkey("login-options");
              deviceIssueRef.current = null;
              setDeviceIssue(null);
              navigate(returnPath);
            })
          }
          onRecover={() => navigate("/recover")}
          onNavigate={navigate}
        />
      )}
      {busy && <p role="status">{t("auth.gate.processing")}</p>}
    </AuthLayout>
  );
}
