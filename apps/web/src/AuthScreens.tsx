import { useI18n } from "./i18n/store.ts";
import { linkClickHandler } from "./navigation";
import { Badge, Button } from "./ui/primitives";

export function AuthSteps({ current }: { readonly current: 1 | 2 }) {
  const { t } = useI18n();
  return (
    <ol className="auth-steps" aria-label={t("auth.steps.setup")}>
      <li data-current={current === 1 ? "true" : "false"} data-done={current > 1 ? "true" : "false"}>
        <span className="auth-step-index">1</span>
        <span>{t("auth.steps.server")}</span>
      </li>
      <li data-current={current === 2 ? "true" : "false"}>
        <span className="auth-step-index">2</span>
        <span>{t("auth.steps.ownerProvider")}</span>
      </li>
    </ol>
  );
}

export function RecoverSteps() {
  const { t } = useI18n();
  return (
    <ol className="auth-steps" aria-label={t("auth.steps.recovery")}>
      <li data-current="true">
        <span className="auth-step-index">1</span>
        <span>{t("auth.steps.recoveryCode")}</span>
      </li>
      <li>
        <span className="auth-step-index">2</span>
        <span>{t("auth.steps.newPasskey")}</span>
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
  const { t } = useI18n();
  return (
    <>
      <h1>{t("auth.connectionError.title")}</h1>
      <p role="alert">{error}</p>
      <Button onClick={onRetry} disabled={busy}>
        {t("auth.connectionError.retry")}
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
  const { t } = useI18n();
  return (
    <>
      <div className="auth-title-row">
        <h1>{t("auth.login.title")}</h1>
        <Badge tone={mode === "disabled" ? "warning" : "success"}>
          {mode === "disabled" ? t("auth.mode.disabled") : t("auth.mode.enabled")}
        </Badge>
      </div>
      {warning && <p className="auth-warning" role="alert">{warning}</p>}
      {error && <p role="alert">{error}</p>}
      <Button variant="primary" disabled={busy} onClick={onLogin}>
        {t("auth.login.passkey")}
      </Button>
      <p className="auth-note">{t("auth.login.note")}</p>
      <Button variant="ghost" disabled={busy} onClick={onRecover}>
        {t("auth.login.recover")}
      </Button>
      <p className="auth-note">
        {t("auth.login.accountsNote")}
      </p>
      {returnPath !== "/app" && (
        <p className="auth-note">{t("auth.login.returnPath", { path: returnPath })}</p>
      )}
      <p className="auth-note">
        <a href="/licenses" onClick={linkClickHandler("/licenses", onNavigate)}>
          {t("auth.login.licenses")}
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
  const { t } = useI18n();
  return (
    <>
      <RecoverSteps />
      <div className="auth-title-row">
        <h1>{t("auth.recover.title")}</h1>
        <Badge tone="warning">{t("auth.recover.oneTime")}</Badge>
      </div>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit();
        }}
      >
        <label htmlFor="recovery-code">{t("auth.recover.codeLabel")}</label>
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
        <p className="auth-note">{t("auth.recover.codeNote")}</p>
        <label htmlFor="recover-passkey-name">{t("auth.passkeyNameLabel")}</label>
        <input
          id="recover-passkey-name"
          value={passkeyName}
          onChange={(event) => onPasskeyNameChange(event.target.value)}
          maxLength={80}
          placeholder={t("auth.passkeyNamePlaceholder")}
        />
        <label className="auth-check">
          <input type="checkbox" checked disabled readOnly />
          {t("auth.recover.sessionsEnded")}
        </label>
        <p className="auth-note">
          {t("auth.recover.invalidateNote")}
        </p>
        <Button type="submit" variant="primary" disabled={busy}>
          {t("auth.recover.submit")}
        </Button>
        <Button type="button" variant="ghost" onClick={onBack}>
          {t("auth.recover.back")}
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
  const { t } = useI18n();
  return (
    <>
      <h1>{t("auth.owner.title")}</h1>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          onSubmit();
        }}
      >
        <p>{t("auth.owner.note")}</p>
        <label htmlFor="setup-token">{t("auth.setupTokenLabel")}</label>
        <input
          id="setup-token"
          type="password"
          autoComplete="off"
          value={token}
          onChange={(event) => onTokenChange(event.target.value)}
          required
          maxLength={128}
        />
        <label htmlFor="setup-passkey-name">{t("auth.passkeyNameLabel")}</label>
        <input
          id="setup-passkey-name"
          value={passkeyName}
          onChange={(event) => onPasskeyNameChange(event.target.value)}
          maxLength={80}
          placeholder={t("auth.passkeyNamePlaceholder")}
        />
        <Button type="submit" variant="primary" disabled={busy}>
          {t("auth.owner.submit")}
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
  const { t } = useI18n();
  return (
    <>
      <h1>{t("auth.recover.title")}</h1>
      <p>{t("auth.recoveryPasskey.note")}</p>
      <label htmlFor="recovery-passkey-name">{t("auth.passkeyNameLabel")}</label>
      <input
        id="recovery-passkey-name"
        value={passkeyName}
        onChange={(event) => onPasskeyNameChange(event.target.value)}
        maxLength={80}
        placeholder={t("auth.passkeyNamePlaceholder")}
      />
      <p className="auth-note">{t("auth.recoveryPasskey.revokedNote")}</p>
      <Button variant="primary" disabled={busy} onClick={onSubmit}>
        {t("auth.recoveryPasskey.submit")}
      </Button>
    </>
  );
}
