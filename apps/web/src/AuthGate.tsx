import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { AppearanceSettings } from "./AppearanceSettings";
import { BootstrapSetup } from "./BootstrapSetup";
import { CharacterSettings } from "./CharacterSettings";
import { IntegrationsSettings } from "./IntegrationsSettings";
import { ProviderSettings } from "./ProviderSettings";
import { SecuritySettings } from "./SecuritySettings";
import { ServerSettings } from "./ServerSettings";
import { SettingsFrame } from "./SettingsFrame";
import { SettingsHub } from "./SettingsHub";
import { SetupWizard } from "./SetupWizard";
import { readBootstrapStatus } from "./setupApi";
import type { BootstrapStatus, SetupStatus } from "./setupApi";
import { command, passkey } from "./authApi";
import { readSidebarCollapsed, writeSidebarCollapsed } from "./devicePrefs";
import {
  isSettingsPath,
  linkClickHandler,
  navigateTo,
  settingsPageTitle,
} from "./navigation";
import { useAppearance } from "./useAppearance";
import { AuthLayout, MobileTopBar, ReadySoonView } from "./ui/shell";
import { Badge, Button } from "./ui/primitives";

type Status = { mode: "enforce" | "disabled"; authenticated: boolean; setup_pending: boolean; recovery_pending?: boolean; warning?: string };

function AuthSteps({ current }: { readonly current: 1 | 2 }) {
  return (
    <ol className="auth-steps" aria-label="초기 설정 단계">
      <li data-current={current === 1 ? "true" : "false"} data-done={current > 1 ? "true" : "false"}>
        <span className="auth-step-index">1</span>
        <span>서버 연결</span>
      </li>
      <li data-current={current === 2 ? "true" : "false"}>
        <span className="auth-step-index">2</span>
        <span>소유자 · Provider</span>
      </li>
    </ol>
  );
}

function RecoverSteps() {
  return (
    <ol className="auth-steps" aria-label="접근 복구 단계">
      <li data-current="true">
        <span className="auth-step-index">1</span>
        <span>복구 코드 검증</span>
      </li>
      <li>
        <span className="auth-step-index">2</span>
        <span>새 Passkey 등록</span>
      </li>
    </ol>
  );
}

function safeReturnPath(pathname: string): string {
  if (pathname === "/app" || pathname.startsWith("/app/")) {
    return pathname;
  }
  return "/app";
}

export function AuthGate({ children }: { children: ReactNode }) {
  useAppearance();
  const [status, setStatus] = useState<Status>();
  const [unavailable, setUnavailable] = useState(false);
  const [legacy, setLegacy] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [token, setToken] = useState("");
  const [passkeyName, setPasskeyName] = useState("");
  const [code, setCode] = useState("");
  const [page, setPage] = useState(location.pathname);
  const [setupStatus, setSetupStatus] = useState<SetupStatus | null | undefined>(undefined);
  const [bootstrapStatus, setBootstrapStatus] = useState<BootstrapStatus | null>(null);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(readSidebarCollapsed);
  const [online, setOnline] = useState(() =>
    typeof navigator === "undefined" ? true : navigator.onLine,
  );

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
      const bootstrap = await readBootstrapStatus();
      if (bootstrap?.required) {
        setBootstrapStatus(bootstrap);
        setLegacy(false);
        setUnavailable(false);
        setStatus(undefined);
        return;
      }
      setBootstrapStatus(null);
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
  }, []);
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    const syncPath = () => setPage(location.pathname);
    window.addEventListener("popstate", syncPath);
    window.addEventListener("pda:navigate", syncPath);
    return () => {
      window.removeEventListener("popstate", syncPath);
      window.removeEventListener("pda:navigate", syncPath);
    };
  }, []);

  async function run(work: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await work(); await refresh(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "요청을 처리할 수 없습니다."); }
    finally { await refresh(); setBusy(false); }
  }
  function navigate(path: string) { navigateTo(path, { replace: true }); setPage(path); setPasskeyName(""); }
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

  if (bootstrapStatus?.required) {
    return (
      <AuthLayout label="초기 설정" wide>
        <AuthSteps current={1} />
        <h1>초기 설정</h1>
        <BootstrapSetup status={bootstrapStatus} onRestart={refresh} />
      </AuthLayout>
    );
  }

  const settingsPath = isSettingsPath(page);
  const security = page === "/settings/security";
  const server = page === "/settings/server";
  const providers = page === "/settings/providers";
  const integrations = page === "/settings/integrations";
  const character = page === "/settings/character" || page.startsWith("/settings/character/");
  const appearance = page === "/settings/appearance";
  const setup = page === "/setup";
  const licenses = page === "/licenses";

  if (legacy) {
    if (settingsPath) {
      return (
        <AuthLayout label={settingsPageTitle(page)} wide>
          <h1>{settingsPageTitle(page)}</h1>
          {appearance ? <AppearanceSettings /> : character ? <CharacterSettings /> : (
            <ReadySoonView title={settingsPageTitle(page)} />
          )}
          <Button onClick={() => navigate("/app")}>돌아가기</Button>
        </AuthLayout>
      );
    }
    return <div className="app-shell">{children}</div>;
  }

  const loggedIn = status?.authenticated || (status?.mode === "disabled" && !status.setup_pending);

  if (loggedIn && !settingsPath && !setup && !licenses && !unavailable) {
    return (
      <>
        {status?.warning && <p className="auth-warning" role="alert">{status.warning}</p>}
        {children}
      </>
    );
  }

  const connection = { label: online ? "온라인" : "오프라인", connected: online };
  const authMode = status?.mode === "disabled" ? "Disabled" : "Enforce";

  if (loggedIn && settingsPath) {
    const title = settingsPageTitle(page);
    const isHub = page === "/settings";
    const meta: Partial<Record<string, string>> = { "/settings/security": authMode };
    return (
      <SettingsFrame
        page={page}
        title={title}
        meta={meta}
        connection={connection}
        sidebarCollapsed={sidebarCollapsed}
        onToggleSidebar={toggleSidebar}
        mobileTopBar={
          isHub ? (
            <MobileTopBar title="설정" badge={`인증: ${authMode}`} />
          ) : (
            <MobileTopBar title={title} backHref="/settings" backLabel="설정" onNavigate={navigateTo} />
          )
        }
      >
        {status?.warning && <p className="auth-warning" role="alert">{status.warning}</p>}
        {error && <p role="alert">{error}</p>}
        {isHub ? (
          <SettingsHub authMode={authMode} online={online} />
        ) : character ? (
          <CharacterSettings />
        ) : appearance ? (
          <AppearanceSettings />
        ) : providers ? (
          <ProviderSettings />
        ) : integrations ? (
          <IntegrationsSettings />
        ) : server ? (
          <ServerSettings status={setupStatus} onRefresh={refresh} />
        ) : security ? (
          <SecuritySettings onChanged={refresh} />
        ) : (
          <ReadySoonView title={title} />
        )}
        {busy && <p role="status">인증 요청 처리 중</p>}
      </SettingsFrame>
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
          <span className="licenses-meta">인증 불필요 · 정적 페이지</span>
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

  const returnPath = safeReturnPath(page);

  return (
    <AuthLayout label={loggedIn ? settingsPageTitle(page) : "소유자 인증"}>
      {unavailable ? (
        <>
          <h1>연결할 수 없습니다</h1>
          <p role="alert">{error}</p>
          <Button onClick={() => void run(refresh)} disabled={busy}>다시 연결</Button>
        </>
      ) : !status ? (
        <p role="status">인증 상태 확인 중</p>
      ) : page === "/recover" ? (
        <>
          <RecoverSteps />
          <div className="auth-title-row">
            <h1>접근 복구</h1>
            <Badge tone="warning">1회 사용 후 폐기</Badge>
          </div>
          <form onSubmit={(event) => { event.preventDefault(); void run(async () => { await command("recover", { code }); setCode(""); await passkey("register-options", {}, passkeyLabel()); navigate("/settings/security"); }); }}>
            <label htmlFor="recovery-code">복구 코드</label>
            <input
              id="recovery-code"
              className="code-input"
              type="password"
              autoComplete="off"
              value={code}
              onChange={(event) => setCode(event.target.value)}
              maxLength={128}
              required
            />
            <p className="auth-note">코드는 한 번만 사용할 수 있으며 반복 실패 시 시도가 제한됩니다.</p>
            <label htmlFor="recover-passkey-name">Passkey 이름 (선택)</label>
            <input id="recover-passkey-name" value={passkeyName} onChange={(event) => setPasskeyName(event.target.value)} maxLength={80} placeholder="예: iPhone, 노트북" />
            <label className="auth-check">
              <input type="checkbox" checked disabled readOnly />
              복구 완료 시 기존 다른 기기 세션 모두 종료
            </label>
            <p className="auth-note">복구 코드는 즉시 무효화됩니다. 로그인 후 보안 · 인증에서 분실 Passkey 철회와 새 복구 코드 재발급을 진행하세요.</p>
            <Button type="submit" variant="primary" disabled={busy}>접근 복구 후 Passkey 등록</Button>
            <Button type="button" variant="ghost" onClick={() => navigate("/login")}>로그인으로 돌아가기</Button>
          </form>
        </>
      ) : status.setup_pending ? (
        <>
          <h1>최초 소유자 등록</h1>
          <form onSubmit={(event) => { event.preventDefault(); void run(async () => { await passkey("setup-options", { token }, passkeyLabel()); setToken(""); setPasskeyName(""); navigate("/setup"); }); }}>
            <p>운영자가 안전하게 전달한 일회용 Setup Token을 입력하세요.</p>
            <label htmlFor="setup-token">Setup Token</label>
            <input id="setup-token" type="password" autoComplete="off" value={token} onChange={(event) => setToken(event.target.value)} required maxLength={128} />
            <label htmlFor="setup-passkey-name">Passkey 이름 (선택)</label>
            <input id="setup-passkey-name" value={passkeyName} onChange={(event) => setPasskeyName(event.target.value)} maxLength={80} placeholder="예: iPhone, 노트북" />
            <Button type="submit" variant="primary" disabled={busy}>소유자 Passkey 등록</Button>
          </form>
        </>
      ) : status.recovery_pending ? (
        <>
          <h1>접근 복구</h1>
          <p>복구 코드는 사용되었습니다. 새 Passkey 등록을 완료해 주세요.</p>
          <label htmlFor="recovery-passkey-name">Passkey 이름 (선택)</label>
          <input id="recovery-passkey-name" value={passkeyName} onChange={(event) => setPasskeyName(event.target.value)} maxLength={80} placeholder="예: iPhone, 노트북" />
          <Button variant="primary" disabled={busy} onClick={() => void run(async () => { await passkey("register-options", {}, passkeyLabel()); navigate("/settings/security"); })}>복구 Passkey 등록 계속</Button>
        </>
      ) : (
        <>
          <div className="auth-title-row">
            <h1>로그인</h1>
            <Badge tone={status.mode === "disabled" ? "warning" : "success"}>
              {status.mode === "disabled" ? "Disabled" : "Enforce"}
            </Badge>
          </div>
          {status.warning && <p className="auth-warning" role="alert">{status.warning}</p>}
          {error && <p role="alert">{error}</p>}
          <Button variant="primary" disabled={busy} onClick={() => void run(async () => { await passkey("login-options"); navigate(returnPath); })}>Passkey로 로그인</Button>
          <p className="auth-note">등록된 기기·보안 키의 터치 확인으로 로그인합니다.</p>
          <Button variant="ghost" disabled={busy} onClick={() => navigate("/recover")}>복구 코드 사용</Button>
          <p className="auth-note">사전에 연결된 계정만 로그인할 수 있으며 공개 회원가입은 제공하지 않습니다.</p>
          {returnPath !== "/app" && <p className="auth-note">복귀: {returnPath}</p>}
          <p className="auth-note">
            <a href="/licenses" onClick={linkClickHandler("/licenses", navigate)}>라이선스 · 출처 고지</a>
          </p>
        </>
      )}
      {busy && <p role="status">인증 요청 처리 중</p>}
    </AuthLayout>
  );
}
