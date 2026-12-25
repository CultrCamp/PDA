import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { AppearanceSettings } from "./AppearanceSettings";
import { BootstrapSetup } from "./BootstrapSetup";
import { CharacterSettings } from "./CharacterSettings";
import { IntegrationsSettings } from "./IntegrationsSettings";
import { AUTH_DENIED_EVENT, navigateTo } from "./navigation";
import { ProviderSettings } from "./ProviderSettings";
import { ServerSettings } from "./ServerSettings";
import { SetupWizard } from "./SetupWizard";
import { readBootstrapStatus } from "./setupApi";
import type { BootstrapStatus, SetupStatus } from "./setupApi";
import { useAppearance } from "./useAppearance";

type Status = { mode: "enforce" | "disabled"; authenticated: boolean; setup_pending: boolean; recovery_pending?: boolean; warning?: string };
type Item = { id: string; label?: string; current?: boolean };

function pageTitle(page: string, loggedIn: boolean, status?: Status): string {
  if (loggedIn) {
    if (page === "/setup") return "초기 설정";
    if (page === "/settings/server") return "서버 설정";
    if (page === "/settings/providers") return "Provider 설정";
    if (page === "/settings/integrations") return "MCP 설정";
    if (page === "/settings/appearance") return "화면 설정";
    if (page === "/settings/character") return "캐릭터 설정";
    if (page === "/settings/security") return "보안 설정";
  }
  if (status?.setup_pending) return "최초 소유자 등록";
  if (page === "/recover") return "접근 복구";
  return "Passkey 로그인";
}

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

  const character = page === "/settings/character";
  const appearance = page === "/settings/appearance";
  if (bootstrapStatus?.required) {
    return <main className="auth-page">
      <section className="auth-card auth-card-wide" aria-label="초기 설정">
        <h1>초기 설정</h1>
        <BootstrapSetup status={bootstrapStatus} onRestart={refresh} />
      </section>
    </main>;
  }
  if (legacy) {
    if (appearance) {
      return <main className="auth-page">
        <section className="auth-card auth-card-wide" aria-label="화면 설정">
          <h1>화면 설정</h1>
          <AppearanceSettings />
          <button type="button" onClick={() => navigate("/app")}>대화로 돌아가기</button>
        </section>
      </main>;
    }
    if (character) {
      return <main className="auth-page">
        <section className="auth-card" aria-label="캐릭터 설정">
          <h1>캐릭터 설정</h1>
          <CharacterSettings />
          <button type="button" onClick={() => navigate("/app")}>대화로 돌아가기</button>
        </section>
      </main>;
    }
    return <div className="app-shell">
      {children}
      <button type="button" className="settings-overlay" onClick={() => navigate("/settings/character")}>설정</button>
    </div>;
  }
  const loggedIn = status?.authenticated || (status?.mode === "disabled" && !status.setup_pending);
  const security = page === "/settings/security";
  const server = page === "/settings/server";
  const providers = page === "/settings/providers";
  const setup = page === "/setup";
  const integrations = page === "/settings/integrations";
  const inSettings = security || server || providers || integrations || character || appearance;
  const wide = providers || integrations || appearance || setup || server;
  const title = pageTitle(page, Boolean(loggedIn), status);
  if (loggedIn && !inSettings && !setup && !unavailable) return <div className="app-shell">
    {status?.warning && <p className="auth-warning" role="alert">{status.warning}</p>}
    {children}
    <button type="button" className="settings-overlay" onClick={() => { navigate("/settings/security"); void run(inspect); }}>설정</button>
  </div>;
  return <main className="auth-page">
    <section
      className={`auth-card${wide ? " auth-card-wide" : ""}`}
      aria-label={loggedIn && (inSettings || setup) ? title : "소유자 인증"}
    >
      <h1>{title}</h1>
      {(inSettings || setup) && loggedIn && !unavailable && (
        <nav className="settings-tabs" aria-label="설정 메뉴">
          {setupStatus && !setupStatus.completed && (
            <button
              type="button"
              className="chip"
              aria-pressed={setup}
              onClick={() => navigate("/setup")}
            >
              초기 설정
            </button>
          )}
          {setupStatus?.completed && (
            <button
              type="button"
              className="chip"
              aria-pressed={server}
              onClick={() => navigate("/settings/server")}
            >
              서버 설정
            </button>
          )}
          <button
            type="button"
            className="chip"
            aria-pressed={security}
            onClick={() => { navigate("/settings/security"); void run(inspect); }}
          >
            보안 설정
          </button>
          <button
            type="button"
            className="chip"
            aria-pressed={providers}
            onClick={() => navigate("/settings/providers")}
          >
            Provider 설정
          </button>
          <button
            type="button"
            className="chip"
            aria-pressed={integrations}
            onClick={() => navigate("/settings/integrations")}
          >
            MCP 설정
          </button>
          <button
            type="button"
            className="chip"
            aria-pressed={character}
            onClick={() => navigate("/settings/character")}
          >
            캐릭터 설정
          </button>
          <button
            type="button"
            className="chip"
            aria-pressed={appearance}
            onClick={() => navigate("/settings/appearance")}
          >
            화면 설정
          </button>
        </nav>
      )}
      {status?.warning && <p role="alert">{status.warning}</p>}
      {error && <p role="alert">{error}</p>}
      {unavailable ? <button onClick={() => void run(refresh)} disabled={busy}>다시 연결</button> : !status ? <p role="status">인증 상태 확인 중</p> : setup && loggedIn ? <>
        <SetupWizard status={setupStatus} onRefresh={refresh} />
      </> : server && loggedIn ? <>
        <ServerSettings status={setupStatus} onRefresh={refresh} />
        <button onClick={() => navigate("/app")}>대화로 돌아가기</button>
      </> : providers && loggedIn ? <>
        <ProviderSettings />
        <button onClick={() => navigate("/app")}>대화로 돌아가기</button>
      </> : integrations && loggedIn ? <>
        <IntegrationsSettings />
        <button onClick={() => navigate("/app")}>대화로 돌아가기</button>
      </> : appearance && loggedIn ? <>
        <AppearanceSettings />
        <button onClick={() => navigate("/app")}>대화로 돌아가기</button>
      </> : character && loggedIn ? <>
        <CharacterSettings />
        <button onClick={() => navigate("/app")}>대화로 돌아가기</button>
      </> : security && loggedIn ? <>
        <form onSubmit={(event) => { event.preventDefault(); runAuthorized(async () => { await passkey("register-options", {}, passkeyLabel()); setPasskeyName(""); await inspect(); }); }}>
          <label htmlFor="passkey-name">Passkey 이름</label>
          <input id="passkey-name" value={passkeyName} onChange={(event) => setPasskeyName(event.target.value)} required maxLength={80} placeholder="예: iPhone, 노트북" />
          <button disabled={busy}>Passkey 추가</button>
        </form>
        <button disabled={busy} onClick={() => void run(inspect)}>Passkey·세션 새로고침</button>
        <h2>등록된 Passkey</h2>
        <ul>{devices.map((item) => <li key={item.id}><span>{item.label}</span><button disabled={busy || devices.length < 2} onClick={() => runAuthorized(async () => { await command("revoke-credential", { id: item.id }); try { await inspect(); } catch (failure) { if (!(failure instanceof RequestError && failure.status === 401)) throw failure; } })}>Passkey 삭제</button></li>)}</ul>
        <h2>세션</h2>
        <ul>{sessions.map((item) => <li key={item.id}><span>{item.current ? "현재 세션" : "다른 세션"}</span><button disabled={busy} onClick={() => runAuthorized(async () => { if (item.current) { await command("logout"); return; } await command("revoke-session", { id: item.id }); await inspect(); })}>세션 삭제</button></li>)}</ul>
        <button disabled={busy} onClick={() => runAuthorized(() => command("revoke-all"))}>모든 기기에서 로그아웃</button>
        <button disabled={busy} onClick={() => runAuthorized(async () => { setCodes((await command<{ codes: string[] }>("recovery-codes")).codes); })}>복구 코드 새로 발행</button>
        {codes.length > 0 && <div><p>이번에만 표시됩니다. 안전한 별도 장소에 보관하세요. 이전 코드는 무효화되었습니다.</p><ul>{codes.map((value) => <li key={value}><code>{value}</code></li>)}</ul><button onClick={() => setCodes([])}>코드 숨기기</button></div>}
        <button onClick={() => navigate("/app")}>대화로 돌아가기</button>
        <button disabled={busy} onClick={() => void run(() => command("logout"))}>로그아웃</button>
      </> : status.setup_pending ? <form onSubmit={(event) => { event.preventDefault(); void run(async () => { await passkey("setup-options", { token }, passkeyLabel()); setToken(""); setPasskeyName(""); navigate("/setup"); }); }}>
        <p>운영자가 안전하게 전달한 일회용 Setup Token을 입력하세요.</p>
        <label htmlFor="setup-token">Setup Token</label>
        <input id="setup-token" type="password" autoComplete="off" value={token} onChange={(event) => setToken(event.target.value)} required maxLength={128} />
        <label htmlFor="setup-passkey-name">Passkey 이름 (선택)</label>
        <input id="setup-passkey-name" value={passkeyName} onChange={(event) => setPasskeyName(event.target.value)} maxLength={80} placeholder="예: iPhone, 노트북" />
        <button disabled={busy}>소유자 Passkey 등록</button>
      </form> : status.recovery_pending ? <>
        <p>복구 코드는 사용되었습니다. 새 Passkey 등록을 완료해 주세요.</p>
        <label htmlFor="recovery-passkey-name">Passkey 이름 (선택)</label>
        <input id="recovery-passkey-name" value={passkeyName} onChange={(event) => setPasskeyName(event.target.value)} maxLength={80} placeholder="예: iPhone, 노트북" />
        <button disabled={busy} onClick={() => void run(async () => { await passkey("register-options", {}, passkeyLabel()); navigate("/settings/security"); await inspect(); })}>복구 Passkey 등록 계속</button>
      </> : page === "/recover" ? <form onSubmit={(event) => { event.preventDefault(); void run(async () => { await command("recover", { code }); setCode(""); await passkey("register-options", {}, passkeyLabel()); navigate("/settings/security"); await inspect(); }); }}>
        <p>코드는 한 번만 사용할 수 있습니다. 기존 세션을 폐기하고 새 Passkey를 등록합니다.</p>
        <label htmlFor="recovery-code">복구 코드</label>
        <input id="recovery-code" type="password" autoComplete="off" value={code} onChange={(event) => setCode(event.target.value)} maxLength={128} required />
        <label htmlFor="recover-passkey-name">Passkey 이름 (선택)</label>
        <input id="recover-passkey-name" value={passkeyName} onChange={(event) => setPasskeyName(event.target.value)} maxLength={80} placeholder="예: iPhone, 노트북" />
        <button disabled={busy}>접근 복구 후 Passkey 등록</button>
        <button type="button" onClick={() => navigate("/login")}>로그인으로 돌아가기</button>
      </form> : <>
        <button disabled={busy} onClick={() => void run(async () => { await passkey("login-options"); navigate("/app"); })}>Passkey로 로그인</button>
        <button disabled={busy} onClick={() => navigate("/recover")}>복구 코드 사용</button>
      </>}
      {busy && <p role="status">인증 요청 처리 중</p>}
    </section>
  </main>;
}
