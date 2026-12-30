import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { AppearanceSettings } from "./AppearanceSettings";
import { AutomationSettings } from "./AutomationSettings";
import { CharacterSettings } from "./CharacterSettings";
import { DiagnosticsSettings } from "./DiagnosticsSettings";
import { IntegrationsSettings } from "./IntegrationsSettings";
import { NotificationSettings } from "./NotificationSettings.tsx";
import { ProviderSettings } from "./ProviderSettings";
import { SecuritySettings } from "./SecuritySettings";
import { ServerSettings } from "./ServerSettings";
import { ServerTimezoneProvider } from "./ServerTimezoneContext";
import { SettingsFrame } from "./SettingsFrame";
import { SettingsHub } from "./SettingsHub";
import { SetupWizard } from "./SetupWizard";
import type { SetupStatus } from "./setupApi";
import { command, passkey } from "./authApi";
import { readSidebarCollapsed, writeSidebarCollapsed } from "./devicePrefs";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry";
import {
  isSettingsPath,
  linkClickHandler,
  navigateTo,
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

type Status = { mode: "enforce" | "disabled"; authenticated: boolean; setup_pending: boolean; recovery_pending?: boolean; warning?: string };

export function AuthGate({ children }: { children: ReactNode }) {
  useAppearance();
  const [status, setStatus] = useState<Status>();
  const [unavailable, setUnavailable] = useState(false);
  const [legacy, setLegacy] = useState(false);
  const [token, setToken] = useState("");
  const [passkeyName, setPasskeyName] = useState("");
  const [code, setCode] = useState("");
  const [page, setPage] = useState(location.pathname);
  const [setupStatus, setSetupStatus] = useState<SetupStatus | null | undefined>(undefined);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(readSidebarCollapsed);
  const [online, setOnline] = useState(() =>
    typeof navigator === "undefined" ? true : navigator.onLine,
  );
  const refreshRef = useRef<() => Promise<void>>(async () => {});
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
      const response = await fetch("/api/v1/auth/status", { cache: "no-store" });
      // Existing isolated chat fixtures do not install the authentication module.
      if (response.status === 404) { setLegacy(true); return; }
      if (!response.ok) throw new Error("인증 서비스에 연결할 수 없습니다.");
      const next = await response.json() as Status;
      setStatus(next);
      setUnavailable(false);
      const signedIn = next.authenticated || (next.mode === "disabled" && !next.setup_pending);
      if (signedIn) {
        try {
          const setupResponse = await fetch("/api/v1/setup/status", { cache: "no-store" });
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
          ? "오프라인 상태이거나 인증 서비스에 연결할 수 없습니다. 정적 앱 화면만 표시되며 연결 복구 후 다시 시도해 주세요."
          : failure instanceof Error
            ? failure.message
            : "인증 상태를 확인할 수 없습니다.",
      );
    }
  }, [setError]);
  refreshRef.current = refresh;

  useEffect(() => { void refresh(); }, [refresh]);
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
  const character = page === "/settings/character" || page.startsWith("/settings/character/");
  const appearance = page === "/settings/appearance";
  const automation = page === "/settings/automation";
  const setup = page === "/setup";
  const licenses = page === "/licenses";

  if (legacy) {
    if (settingsPath) {
      return (
        <ServerTimezoneProvider mode="unavailable">
          <AuthLayout label={settingsPageTitle(page)} wide>
            <h1>{settingsPageTitle(page)}</h1>
            {appearance ? (
              <AppearanceSettings />
            ) : character ? (
              <CharacterSettings />
            ) : notifications ? (
              <NotificationSettings />
            ) : (
              <ReadySoonView title={settingsPageTitle(page)} />
            )}
            <Button onClick={() => navigate("/app")}>돌아가기</Button>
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

  const loggedIn = status?.authenticated || (status?.mode === "disabled" && !status.setup_pending);

  if (loggedIn && !settingsPath && !setup && !licenses && !unavailable) {
    return (
      <ServerTimezoneProvider mode="authenticated">
        {status?.warning && <p className="auth-warning" role="alert">{status.warning}</p>}
        {children}
      </ServerTimezoneProvider>
    );
  }

  const connection = { label: online ? "온라인" : "오프라인", connected: online };
  const authMode = status?.mode === "disabled" ? "인증 사용 안 함" : "인증 사용 중";

  if (loggedIn && settingsPath) {
    const title = settingsPageTitle(page);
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
              <MobileTopBar title="설정" badge={authMode} />
            ) : (
              <MobileTopBar title={title} backHref="/settings" backLabel="설정" onNavigate={navigateTo} />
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
            <SecuritySettings onChanged={refresh} />
          ) : diagnostics ? (
            <DiagnosticsSettings />
          ) : automation ? (
            <AutomationSettings />
          ) : (
            <ReadySoonView title={title} />
          )}
          {busy && <p role="status">인증 요청 처리 중</p>}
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
            <span>돌아가기</span>
          </a>
          <h1>라이선스 · 출처 고지</h1>
          <span className="licenses-meta">출처 및 라이선스</span>
        </header>
        <div className="licenses-body">
          <ReadySoonView title="라이선스 · 출처 고지" />
        </div>
      </main>
    );
  }

  if (setup && loggedIn) {
    return (
      <AuthLayout label="초기 설정" wide>
        <AuthSteps current={2} />
        <h1>초기 설정</h1>
        <SetupWizard status={setupStatus} onRefresh={refresh} />
      </AuthLayout>
    );
  }

  const returnPath = safeReturnPath(page, location.search, location.hash);

  return (
    <AuthLayout label={loggedIn ? settingsPageTitle(page) : "소유자 인증"}>
      {unavailable ? (
        <ConnectionErrorCard error={error} busy={busy} onRetry={() => void run(refresh)} />
      ) : !status ? (
        <p role="status">인증 상태 확인 중</p>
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
              navigate(returnPath);
            })
          }
          onRecover={() => navigate("/recover")}
          onNavigate={navigate}
        />
      )}
      {busy && <p role="status">인증 요청 처리 중</p>}
    </AuthLayout>
  );
}
