import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { AppearanceSettings } from "./AppearanceSettings";
import { BootstrapSetup } from "./BootstrapSetup";
import { CharacterSettings } from "./CharacterSettings";
import { IntegrationsSettings } from "./IntegrationsSettings";
import {
  AUTH_DENIED_EVENT,
  isSettingsPath,
  navigateTo,
  settingsImplemented,
  settingsPageTitle,
} from "./navigation";
import { ProviderSettings } from "./ProviderSettings";
import { ServerSettings } from "./ServerSettings";
import { SettingsHub } from "./SettingsHub";
import { SetupWizard } from "./SetupWizard";
import { readBootstrapStatus } from "./setupApi";
import type { BootstrapStatus, SetupStatus } from "./setupApi";
import { useAppearance } from "./useAppearance";
import {
  AppSidebar,
  AuthLayout,
  MobileTabBar,
  MobileTopBar,
  ReadySoonView,
  SettingsSubNav,
} from "./ui/shell";
import { Button } from "./ui/primitives";
import { ChevronRightIcon } from "./ui/icons";

type Status = { mode: "enforce" | "disabled"; authenticated: boolean; setup_pending: boolean; recovery_pending?: boolean; warning?: string };
type Item = { id: string; label?: string; current?: boolean };

export function csrfToken(): string {
  return document.cookie.split("; ").find((cookie) => cookie.startsWith("__Host-pda-csrf="))?.split("=")[1] ?? "";
}

class RequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
    this.name = "RequestError";
  }
}

async function command<T>(action: string, body: unknown = {}): Promise<T> {
  const response = await fetch(`/api/v1/auth/${action}`, {
    method: "POST", cache: "no-store", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken() },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new RequestError(response.status === 401 ? "인증을 다시 확인해 주세요." : response.status === 429 ? "잠시 기다린 뒤 다시 시도해 주세요." : "요청을 처리할 수 없습니다.", response.status);
  return response.json() as Promise<T>;
}

function bytes(value: string): ArrayBuffer {
  const raw = atob(value.replaceAll("-", "+").replaceAll("_", "/"));
  return Uint8Array.from(raw, (character) => character.charCodeAt(0)).buffer;
}

async function passkey(action: string, body: unknown = {}, label?: string): Promise<void> {
  if (!window.PublicKeyCredential) throw new Error("이 브라우저에서는 Passkey를 사용할 수 없습니다. 지원 브라우저 또는 복구 코드를 이용해 주세요.");
  const register = action === "setup-options" || action === "register-options";
  const options = await command<{ publicKey: Record<string, unknown> }>(action, body);
  const publicKey = { ...options.publicKey, challenge: bytes(options.publicKey.challenge as string) };
  const decodeCredentials = (items: unknown) => (items as { id: string; type: string }[] | undefined)?.map((item) => ({ ...item, id: bytes(item.id) }));
  let credential: PublicKeyCredential | null;
  if (register) {
    const user = options.publicKey.user as { id: string; name: string; displayName: string };
    credential = await navigator.credentials.create({ publicKey: {
      ...publicKey, user: { ...user, id: bytes(user.id) },
      excludeCredentials: decodeCredentials(options.publicKey.excludeCredentials),
    } as PublicKeyCredentialCreationOptions }) as PublicKeyCredential | null;
  } else {
    credential = await navigator.credentials.get({ publicKey: {
      ...publicKey, allowCredentials: decodeCredentials(options.publicKey.allowCredentials),
    } as PublicKeyCredentialRequestOptions }) as PublicKeyCredential | null;
  }
  if (!credential) throw new Error("Passkey 인증이 취소되었습니다.");
  const completeBody: Record<string, unknown> = { credential: credential.toJSON() };
  if (register && label) completeBody.label = label;
  await command("complete", completeBody);
}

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
  const [codes, setCodes] = useState<string[]>([]);
  const [sessions, setSessions] = useState<Item[]>([]);
  const [devices, setDevices] = useState<Item[]>([]);
  const [page, setPage] = useState(location.pathname);
  const [setupStatus, setSetupStatus] = useState<SetupStatus | null | undefined>(undefined);
  const [bootstrapStatus, setBootstrapStatus] = useState<BootstrapStatus | null>(null);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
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
    const handleDenied = () => { void refresh(); };
    window.addEventListener("popstate", syncPath);
    window.addEventListener("pda:navigate", syncPath);
    window.addEventListener(AUTH_DENIED_EVENT, handleDenied);
    return () => {
      window.removeEventListener("popstate", syncPath);
      window.removeEventListener("pda:navigate", syncPath);
      window.removeEventListener(AUTH_DENIED_EVENT, handleDenied);
    };
  }, [refresh]);
  useEffect(() => {
    if (status && !status.authenticated) { setCodes([]); setSessions([]); setDevices([]); }
  }, [status?.authenticated]);
  useEffect(() => {
    if (page === "/settings/security" && status?.authenticated) {
      void inspect();
    }
  }, [page, status?.authenticated]);

  async function run(work: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await work(); await refresh(); }
    catch (failure) { setError(failure instanceof Error ? failure.message : "요청을 처리할 수 없습니다."); }
    finally { await refresh(); setBusy(false); }
  }
  function navigate(path: string) { navigateTo(path, { replace: true }); setPage(path); setCodes([]); setPasskeyName(""); }
  async function inspect() {
    const [sessionList, deviceList] = await Promise.all([
      command<{ items: Item[] }>("sessions"), command<{ items: Item[] }>("credentials"),
    ]);
    setSessions(sessionList.items); setDevices(deviceList.items);
  }
  async function reauthThen(work: () => Promise<unknown>) {
    await passkey("reauth-options");
    await work();
  }
  function runAuthorized(work: () => Promise<unknown>) {
    void run(() => reauthThen(work));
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

  const connectionLabel = online ? "온라인" : "오프라인";
  const sidebar = (
    <AppSidebar
      active={settingsPath ? "settings" : null}
      collapsed={sidebarCollapsed}
      onToggleCollapse={() => setSidebarCollapsed((value) => !value)}
      onNavigate={navigateTo}
      connectionLabel={connectionLabel}
      connected={online}
      onOpenPwa={() => {}}
    />
  );
  const mobileTabs = (
    <MobileTabBar
      active={settingsPath || licenses ? "more" : null}
      onNavigate={navigateTo}
      connectionLabel={connectionLabel}
      connected={online}
    />
  );

  const securityPanel = (
    <>
      <form className="ui-card settings-card" onSubmit={(event) => { event.preventDefault(); runAuthorized(async () => { await passkey("register-options", {}, passkeyLabel()); setPasskeyName(""); await inspect(); }); }}>
        <h2>Passkey 추가</h2>
        <label htmlFor="passkey-name">Passkey 이름</label>
        <input id="passkey-name" value={passkeyName} onChange={(event) => setPasskeyName(event.target.value)} required maxLength={80} placeholder="예: iPhone, 노트북" />
        <Button type="submit" variant="primary" size="sm" disabled={busy}>Passkey 추가</Button>
      </form>
      <div className="ui-card settings-card">
        <div className="settings-card-head">
          <h2>등록된 Passkey</h2>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(inspect)}>Passkey·세션 새로고침</Button>
        </div>
        <ul className="auth-list">{devices.map((item) => <li key={item.id}><span>{item.label}</span><Button size="sm" variant="ghost" disabled={busy || devices.length < 2} onClick={() => runAuthorized(async () => { await command("revoke-credential", { id: item.id }); try { await inspect(); } catch (failure) { if (!(failure instanceof RequestError && failure.status === 401)) throw failure; } })}>Passkey 삭제</Button></li>)}</ul>
      </div>
      <div className="ui-card settings-card">
        <h2>세션</h2>
        <ul className="auth-list">{sessions.map((item) => <li key={item.id}><span>{item.current ? "현재 세션" : "다른 세션"}</span><Button size="sm" variant="ghost" disabled={busy} onClick={() => runAuthorized(async () => { if (item.current) { await command("logout"); return; } await command("revoke-session", { id: item.id }); await inspect(); })}>세션 삭제</Button></li>)}</ul>
      </div>
      <div className="ui-card settings-card settings-actions-row">
        <Button size="sm" disabled={busy} onClick={() => runAuthorized(() => command("revoke-all"))}>모든 기기에서 로그아웃</Button>
        <Button size="sm" disabled={busy} onClick={() => runAuthorized(async () => { setCodes((await command<{ codes: string[] }>("recovery-codes")).codes); })}>복구 코드 새로 발행</Button>
        <Button size="sm" variant="ghost" onClick={() => navigate("/app")}>돌아가기</Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(() => command("logout"))}>로그아웃</Button>
      </div>
      {codes.length > 0 && (
        <div className="ui-card settings-card">
          <p>이번에만 표시됩니다. 안전한 별도 장소에 보관하세요. 이전 코드는 무효화되었습니다.</p>
          <ul>{codes.map((value) => <li key={value}><code>{value}</code></li>)}</ul>
          <Button size="sm" variant="ghost" onClick={() => setCodes([])}>코드 숨기기</Button>
        </div>
      )}
    </>
  );

  if (loggedIn && settingsPath) {
    const title = settingsPageTitle(page);
    const isHub = page === "/settings";
    const meta: Partial<Record<string, string>> = {
      "/settings/security": status?.mode === "disabled" ? "Disabled" : "Enforce",
    };
    return (
      <div className="pda-settings-layout" data-route="settings">
        {sidebar}
        <main className="settings-main">
          {isHub ? (
            <MobileTopBar title="설정" badge={status?.mode === "disabled" ? "인증: Disabled" : "인증: Enforce"} />
          ) : (
            <MobileTopBar
              title={title}
              backHref="/settings"
              backLabel="설정"
              onNavigate={navigateTo}
            />
          )}
          <header className="settings-top-bar">
            <div className="settings-title-group">
              <span className="settings-title-parent">설정</span>
              <ChevronRightIcon />
              <h1>{title}</h1>
            </div>
          </header>
          <div className="settings-body">
            <SettingsSubNav activePath={page} onNavigate={navigateTo} meta={meta} />
            <div className="settings-detail-canvas">
              {status?.warning && <p className="auth-warning" role="alert">{status.warning}</p>}
              {error && <p role="alert">{error}</p>}
              {isHub ? (
                <SettingsHub authMode={status?.mode === "disabled" ? "Disabled" : "Enforce"} online={online} />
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
                securityPanel
              ) : settingsImplemented(page) ? (
                <ReadySoonView title={title} />
              ) : (
                <ReadySoonView title={title} />
              )}
              {busy && <p role="status">인증 요청 처리 중</p>}
            </div>
          </div>
        </main>
        {mobileTabs}
      </div>
    );
  }

  if (loggedIn && licenses) {
    return (
      <main className="licenses-page">
        <header className="licenses-top-bar">
          <a href="/app" className="mobile-back-link" onClick={(event) => { event.preventDefault(); navigateTo("/app"); }}>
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
          <h1>접근 복구</h1>
          <form onSubmit={(event) => { event.preventDefault(); void run(async () => { await command("recover", { code }); setCode(""); await passkey("register-options", {}, passkeyLabel()); navigate("/settings/security"); await inspect(); }); }}>
            <p>코드는 한 번만 사용할 수 있습니다. 기존 세션을 폐기하고 새 Passkey를 등록합니다.</p>
            <label htmlFor="recovery-code">복구 코드</label>
            <input id="recovery-code" type="password" autoComplete="off" value={code} onChange={(event) => setCode(event.target.value)} maxLength={128} required />
            <label htmlFor="recover-passkey-name">Passkey 이름 (선택)</label>
            <input id="recover-passkey-name" value={passkeyName} onChange={(event) => setPasskeyName(event.target.value)} maxLength={80} placeholder="예: iPhone, 노트북" />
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
          <Button variant="primary" disabled={busy} onClick={() => void run(async () => { await passkey("register-options", {}, passkeyLabel()); navigate("/settings/security"); await inspect(); })}>복구 Passkey 등록 계속</Button>
        </>
      ) : (
        <>
          <h1>로그인</h1>
          {status.warning && <p className="auth-warning" role="alert">{status.warning}</p>}
          {error && <p role="alert">{error}</p>}
          <Button variant="primary" disabled={busy} onClick={() => void run(async () => { await passkey("login-options"); navigate("/app"); })}>Passkey로 로그인</Button>
          <p className="auth-note">등록된 기기·보안 키의 터치 확인으로 로그인합니다.</p>
          <Button variant="ghost" disabled={busy} onClick={() => navigate("/recover")}>복구 코드 사용</Button>
          <p className="auth-note">사전에 연결된 계정만 로그인할 수 있으며 공개 회원가입은 제공하지 않습니다.</p>
          <p className="auth-note">
            <a href="/licenses" onClick={(event) => { event.preventDefault(); navigate("/licenses"); }}>라이선스 · 출처 고지</a>
          </p>
        </>
      )}
      {busy && <p role="status">인증 요청 처리 중</p>}
    </AuthLayout>
  );
}
