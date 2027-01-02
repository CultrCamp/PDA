import { useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  MAIL_MODES,
  MAIL_MODE_LABELS,
  buildMailAccountCreatePayload,
  buildMailAccountUpdatePayload,
  createInitialMailAccountForm,
  modeIncludesImap,
  modeIncludesSmtp,
  validateMailAccountForm,
} from "./mailAccounts.ts";
import type {
  MailAccountField,
  MailAccountFormErrors,
  MailAccountFormState,
} from "./mailAccounts.ts";
import type {
  MailAccountCreatePayload,
  MailAccountItem,
  MailAccountMode,
  MailAccountUpdatePayload,
} from "./mailApi.ts";
import { useModalFocusTrap } from "./useModalFocusTrap";
import { Button } from "./ui/primitives";

type MailAccountDialogBaseProps = {
  busy: boolean;
  error: string;
  onClose: () => void;
  initialErrors?: MailAccountFormErrors;
};

export type MailAccountDialogProps = MailAccountDialogBaseProps &
  (
    | {
        account?: undefined;
        onCreate: (payload: MailAccountCreatePayload) => Promise<void>;
        onUpdate?: undefined;
      }
    | {
        account: MailAccountItem;
        onUpdate: (id: string, patch: MailAccountUpdatePayload) => Promise<void>;
        onCreate?: undefined;
      }
  );

const FIELD_IDS = {
  label: "mail-account-label",
  mode: "mail-account-mode",
  enabled: "mail-account-enabled",
  read: "mail-account-read",
  write: "mail-account-write",
  smtpHost: "mail-account-smtp-host",
  smtpPort: "mail-account-smtp-port",
  smtpTls: "mail-account-smtp-tls",
  smtpUsername: "mail-account-smtp-username",
  smtpPassword: "mail-account-smtp-password",
  imapHost: "mail-account-imap-host",
  imapPort: "mail-account-imap-port",
  imapTls: "mail-account-imap-tls",
  imapUsername: "mail-account-imap-username",
  imapPassword: "mail-account-imap-password",
} as const;

export function MailAccountDialog(props: MailAccountDialogProps) {
  const { busy, error, onClose, initialErrors } = props;
  const account = props.account;
  const isEdit = account !== undefined;
  const title = isEdit ? "메일 계정 수정" : "메일 계정 추가";
  const [form, setForm] = useState<MailAccountFormState>(() =>
    createInitialMailAccountForm(account),
  );
  const [fieldErrors, setFieldErrors] = useState<MailAccountFormErrors>(() => ({
    ...initialErrors,
  }));
  const dialogRef = useRef<HTMLElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  useModalFocusTrap(true, dialogRef, closeButtonRef, onClose);

  function clearFieldError(field: MailAccountField) {
    setFieldErrors((prev) => {
      if (prev[field] === undefined) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
  }

  function setField<K extends keyof MailAccountFormState>(
    key: K,
    value: MailAccountFormState[K],
  ) {
    setForm((prev) => ({ ...prev, [key]: value }));
    if (
      key === "label" ||
      key === "smtpHost" ||
      key === "smtpPort" ||
      key === "imapHost" ||
      key === "imapPort"
    ) {
      clearFieldError(key);
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const errors = validateMailAccountForm(form, isEdit);
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) return;
    try {
      if (props.account !== undefined) {
        await props.onUpdate(
          props.account.id,
          buildMailAccountUpdatePayload(form, props.account),
        );
      } else {
        await props.onCreate(buildMailAccountCreatePayload(form));
      }
    } catch {
      // 상위에서 오류를 표시한다.
    }
  }

  const passwordPlaceholder = isEdit ? "변경 시에만 입력" : undefined;

  return (
    <div
      className="provider-modal-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        ref={dialogRef}
        className="provider-modal mail-account-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="mail-account-dialog-title"
      >
        <div className="provider-modal-header">
          <h2 id="mail-account-dialog-title">{title}</h2>
          <Button
            ref={closeButtonRef}
            type="button"
            size="sm"
            className="chip"
            onClick={onClose}
          >
            취소
          </Button>
        </div>
        {error && (
          <p className="notice" role="alert">
            {error}
          </p>
        )}
        <form onSubmit={(event) => void handleSubmit(event)} className="provider-form">
          <div className="settings-field-row">
            <label htmlFor={FIELD_IDS.label}>이름</label>
            <input
              id={FIELD_IDS.label}
              value={form.label}
              onChange={(event) => setField("label", event.target.value)}
              required
              maxLength={64}
              aria-invalid={fieldErrors.label ? "true" : undefined}
              aria-describedby={
                fieldErrors.label ? `${FIELD_IDS.label}-error` : undefined
              }
            />
            {fieldErrors.label && (
              <span
                id={`${FIELD_IDS.label}-error`}
                className="provider-error"
                role="alert"
              >
                {fieldErrors.label}
              </span>
            )}
          </div>
          <div className="settings-field-row">
            <label htmlFor={FIELD_IDS.mode}>모드</label>
            <select
              id={FIELD_IDS.mode}
              value={form.mode}
              onChange={(event) =>
                setField("mode", event.target.value as MailAccountMode)
              }
            >
              {MAIL_MODES.map((mode) => (
                <option key={mode} value={mode}>
                  {MAIL_MODE_LABELS[mode]}
                </option>
              ))}
            </select>
          </div>
          <div className="provider-checkboxes">
            <label className="settings-check-row" htmlFor={FIELD_IDS.enabled}>
              <input
                id={FIELD_IDS.enabled}
                type="checkbox"
                checked={form.enabled}
                onChange={(event) => setField("enabled", event.target.checked)}
              />
              <span>활성</span>
            </label>
            <label className="settings-check-row" htmlFor={FIELD_IDS.read}>
              <input
                id={FIELD_IDS.read}
                type="checkbox"
                checked={form.read}
                onChange={(event) => setField("read", event.target.checked)}
              />
              <span>읽기</span>
            </label>
            <label className="settings-check-row" htmlFor={FIELD_IDS.write}>
              <input
                id={FIELD_IDS.write}
                type="checkbox"
                checked={form.write}
                onChange={(event) => setField("write", event.target.checked)}
              />
              <span>쓰기</span>
            </label>
          </div>
          {modeIncludesSmtp(form.mode) && (
            <fieldset className="provider-form">
              <legend>SMTP</legend>
              <div className="settings-field-row">
                <label htmlFor={FIELD_IDS.smtpHost}>호스트</label>
                <input
                  id={FIELD_IDS.smtpHost}
                  value={form.smtpHost}
                  onChange={(event) => setField("smtpHost", event.target.value)}
                  required
                  aria-invalid={fieldErrors.smtpHost ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.smtpHost
                      ? `${FIELD_IDS.smtpHost}-error`
                      : undefined
                  }
                />
                {fieldErrors.smtpHost && (
                  <span
                    id={`${FIELD_IDS.smtpHost}-error`}
                    className="provider-error"
                    role="alert"
                  >
                    {fieldErrors.smtpHost}
                  </span>
                )}
              </div>
              <div className="settings-field-row">
                <label htmlFor={FIELD_IDS.smtpPort}>포트</label>
                <input
                  id={FIELD_IDS.smtpPort}
                  type="number"
                  min={1}
                  max={65535}
                  value={form.smtpPort}
                  onChange={(event) => setField("smtpPort", event.target.value)}
                  aria-invalid={fieldErrors.smtpPort ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.smtpPort
                      ? `${FIELD_IDS.smtpPort}-error`
                      : undefined
                  }
                />
                {fieldErrors.smtpPort && (
                  <span
                    id={`${FIELD_IDS.smtpPort}-error`}
                    className="provider-error"
                    role="alert"
                  >
                    {fieldErrors.smtpPort}
                  </span>
                )}
              </div>
              <label className="settings-check-row" htmlFor={FIELD_IDS.smtpTls}>
                <input
                  id={FIELD_IDS.smtpTls}
                  type="checkbox"
                  checked={form.smtpTls}
                  onChange={(event) => setField("smtpTls", event.target.checked)}
                />
                <span>TLS</span>
              </label>
              <div className="settings-field-row">
                <label htmlFor={FIELD_IDS.smtpUsername}>사용자 이름</label>
                <input
                  id={FIELD_IDS.smtpUsername}
                  autoComplete="off"
                  value={form.smtpUsername}
                  onChange={(event) =>
                    setField("smtpUsername", event.target.value)
                  }
                />
              </div>
              <div className="settings-field-row">
                <label htmlFor={FIELD_IDS.smtpPassword}>비밀번호</label>
                <input
                  id={FIELD_IDS.smtpPassword}
                  type="password"
                  autoComplete="new-password"
                  value={form.smtpPassword}
                  placeholder={passwordPlaceholder}
                  onChange={(event) =>
                    setField("smtpPassword", event.target.value)
                  }
                />
              </div>
            </fieldset>
          )}
          {modeIncludesImap(form.mode) && (
            <fieldset className="provider-form">
              <legend>IMAP</legend>
              <div className="settings-field-row">
                <label htmlFor={FIELD_IDS.imapHost}>호스트</label>
                <input
                  id={FIELD_IDS.imapHost}
                  value={form.imapHost}
                  onChange={(event) => setField("imapHost", event.target.value)}
                  required
                  aria-invalid={fieldErrors.imapHost ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.imapHost
                      ? `${FIELD_IDS.imapHost}-error`
                      : undefined
                  }
                />
                {fieldErrors.imapHost && (
                  <span
                    id={`${FIELD_IDS.imapHost}-error`}
                    className="provider-error"
                    role="alert"
                  >
                    {fieldErrors.imapHost}
                  </span>
                )}
              </div>
              <div className="settings-field-row">
                <label htmlFor={FIELD_IDS.imapPort}>포트</label>
                <input
                  id={FIELD_IDS.imapPort}
                  type="number"
                  min={1}
                  max={65535}
                  value={form.imapPort}
                  onChange={(event) => setField("imapPort", event.target.value)}
                  aria-invalid={fieldErrors.imapPort ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.imapPort
                      ? `${FIELD_IDS.imapPort}-error`
                      : undefined
                  }
                />
                {fieldErrors.imapPort && (
                  <span
                    id={`${FIELD_IDS.imapPort}-error`}
                    className="provider-error"
                    role="alert"
                  >
                    {fieldErrors.imapPort}
                  </span>
                )}
              </div>
              <label className="settings-check-row" htmlFor={FIELD_IDS.imapTls}>
                <input
                  id={FIELD_IDS.imapTls}
                  type="checkbox"
                  checked={form.imapTls}
                  onChange={(event) => setField("imapTls", event.target.checked)}
                />
                <span>TLS</span>
              </label>
              <div className="settings-field-row">
                <label htmlFor={FIELD_IDS.imapUsername}>사용자 이름</label>
                <input
                  id={FIELD_IDS.imapUsername}
                  autoComplete="off"
                  value={form.imapUsername}
                  onChange={(event) =>
                    setField("imapUsername", event.target.value)
                  }
                />
              </div>
              <div className="settings-field-row">
                <label htmlFor={FIELD_IDS.imapPassword}>비밀번호</label>
                <input
                  id={FIELD_IDS.imapPassword}
                  type="password"
                  autoComplete="new-password"
                  value={form.imapPassword}
                  placeholder={passwordPlaceholder}
                  onChange={(event) =>
                    setField("imapPassword", event.target.value)
                  }
                />
              </div>
            </fieldset>
          )}
          <div className="provider-actions">
            <Button type="submit" variant="primary" size="sm" disabled={busy}>
              {busy ? "저장 중" : isEdit ? "저장" : "추가"}
            </Button>
          </div>
        </form>
      </section>
    </div>
  );
}
