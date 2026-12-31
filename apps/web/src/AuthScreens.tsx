import { linkClickHandler } from "./navigation";
import { Badge, Button } from "./ui/primitives";

export function AuthSteps({ current }: { readonly current: 1 | 2 }) {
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

export function RecoverSteps() {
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

export function ConnectionErrorCard({
  error,
  busy,
  onRetry,
}: {
  readonly error: string;
  readonly busy: boolean;
  readonly onRetry: () => void;
}) {
  return (
    <>
      <h1>연결할 수 없습니다</h1>
      <p role="alert">{error}</p>
      <Button onClick={onRetry} disabled={busy}>
        다시 연결
      </Button>
    </>
  );
}

export interface LoginCardProps {
  readonly mode: "enforce" | "disabled";
  readonly warning?: string;
  readonly error: string;
  readonly busy: boolean;
  readonly returnPath: string;
  readonly onLogin: () => void;
  readonly onRecover: () => void;
  readonly onNavigate: (path: string) => void;
}

export function LoginCard({
  mode,
  warning,
  error,
  busy,
  returnPath,
  onLogin,
  onRecover,
  onNavigate,
}: LoginCardProps) {
  return (
    <>
      <div className="auth-title-row">
        <h1>로그인</h1>
        <Badge tone={mode === "disabled" ? "warning" : "success"}>
          {mode === "disabled" ? "인증 사용 안 함" : "인증 사용 중"}
        </Badge>
      </div>
      {warning && <p className="auth-warning" role="alert">{warning}</p>}
      {error && <p role="alert">{error}</p>}
      <Button variant="primary" disabled={busy} onClick={onLogin}>
        Passkey로 로그인
      </Button>
      <p className="auth-note">등록된 기기·보안 키의 터치 확인으로 로그인합니다.</p>
      <Button variant="ghost" disabled={busy} onClick={onRecover}>
        복구 코드 사용
      </Button>
      <p className="auth-note">
        사전에 연결된 계정만 로그인할 수 있으며 공개 회원가입은 제공하지 않습니다.
      </p>
      {returnPath !== "/app" && <p className="auth-note">복귀: {returnPath}</p>}
      <p className="auth-note">
        <a href="/licenses" onClick={linkClickHandler("/licenses", onNavigate)}>
          라이선스 · 출처 고지
        </a>
      </p>
    </>
  );
}

export interface RecoverCardProps {
  readonly busy: boolean;
  readonly code: string;
  readonly passkeyName: string;
  readonly onCodeChange: (value: string) => void;
  readonly onPasskeyNameChange: (value: string) => void;
  readonly onSubmit: () => void;
  readonly onBack: () => void;
}

export function RecoverCard({
  busy,
  code,
  passkeyName,
  onCodeChange,
  onPasskeyNameChange,
  onSubmit,
  onBack,
}: RecoverCardProps) {
  return (
    <>
      <RecoverSteps />
      <div className="auth-title-row">
        <h1>접근 복구</h1>
        <Badge tone="warning">1회 사용 후 폐기</Badge>
      </div>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit();
        }}
      >
        <label htmlFor="recovery-code">복구 코드</label>
        <input
          id="recovery-code"
          className="code-input"
          type="password"
          autoComplete="off"
          value={code}
          onChange={(event) => onCodeChange(event.target.value)}
          maxLength={128}
          required
        />
        <p className="auth-note">코드는 한 번만 사용할 수 있으며 반복 실패 시 시도가 제한됩니다.</p>
        <label htmlFor="recover-passkey-name">Passkey 이름 (선택)</label>
        <input
          id="recover-passkey-name"
          value={passkeyName}
          onChange={(event) => onPasskeyNameChange(event.target.value)}
          maxLength={80}
          placeholder="예: iPhone, 노트북"
        />
        <label className="auth-check">
          <input type="checkbox" checked disabled readOnly />
          복구 완료 시 기존 다른 기기 세션 모두 종료
        </label>
        <p className="auth-note">
          복구 코드는 즉시 무효화됩니다. 로그인 후 보안 · 인증에서 분실 Passkey 철회와 새 복구 코드
          재발급을 진행하세요.
        </p>
        <Button type="submit" variant="primary" disabled={busy}>
          접근 복구 후 Passkey 등록
        </Button>
        <Button type="button" variant="ghost" onClick={onBack}>
          로그인으로 돌아가기
        </Button>
      </form>
    </>
  );
}

export interface OwnerSetupCardProps {
  readonly busy: boolean;
  readonly token: string;
  readonly passkeyName: string;
  readonly onTokenChange: (value: string) => void;
  readonly onPasskeyNameChange: (value: string) => void;
  readonly onSubmit: () => void;
}

export function OwnerSetupCard({
  busy,
  token,
  passkeyName,
  onTokenChange,
  onPasskeyNameChange,
  onSubmit,
}: OwnerSetupCardProps) {
  return (
    <>
      <h1>최초 소유자 등록</h1>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit();
        }}
      >
        <p>운영자가 안전하게 전달한 일회용 Setup Token을 입력하세요.</p>
        <label htmlFor="setup-token">Setup Token</label>
        <input
          id="setup-token"
          type="password"
          autoComplete="off"
          value={token}
          onChange={(event) => onTokenChange(event.target.value)}
          required
          maxLength={128}
        />
        <label htmlFor="setup-passkey-name">Passkey 이름 (선택)</label>
        <input
          id="setup-passkey-name"
          value={passkeyName}
          onChange={(event) => onPasskeyNameChange(event.target.value)}
          maxLength={80}
          placeholder="예: iPhone, 노트북"
        />
        <Button type="submit" variant="primary" disabled={busy}>
          소유자 Passkey 등록
        </Button>
      </form>
    </>
  );
}

export function RecoveryPasskeyCard({
  busy,
  passkeyName,
  onPasskeyNameChange,
  onSubmit,
}: {
  readonly busy: boolean;
  readonly passkeyName: string;
  readonly onPasskeyNameChange: (value: string) => void;
  readonly onSubmit: () => void;
}) {
  return (
    <>
      <h1>접근 복구</h1>
      <p>복구 코드는 사용되었습니다. 새 Passkey 등록을 완료해 주세요.</p>
      <label htmlFor="recovery-passkey-name">Passkey 이름 (선택)</label>
      <input
        id="recovery-passkey-name"
        value={passkeyName}
        onChange={(event) => onPasskeyNameChange(event.target.value)}
        maxLength={80}
        placeholder="예: iPhone, 노트북"
      />
      <p className="auth-note">기존 Passkey가 모두 폐기됨</p>
      <Button variant="primary" disabled={busy} onClick={onSubmit}>
        복구 Passkey 등록 계속
      </Button>
    </>
  );
}
