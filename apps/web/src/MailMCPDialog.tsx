import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { MAIL_MODE_LABELS } from "./mailAccounts.ts";
import {
  MAIL_MCP_DISCOVERY_FAILED_MESSAGE,
  buildMailMCPCreatePayload,
  buildMailMCPUpdatePayload,
  createInitialMailMCPForm,
  isMailMCPDiscoveryFailure,
  mailMCPErrorMessage,
  validateMailMCPForm,
} from "./mailMcp.ts";
import type {
  MailMCPFormErrors,
  MailMCPFormScopeMode,
  MailMCPFormState,
} from "./mailMcp.ts";
import { createMailMCP, updateMailMCP } from "./mailApi.ts";
import type { MailAccountItem } from "./mailApi.ts";
import type { IntegrationItem } from "./integrations.ts";
import { useI18n } from "./i18n/store.ts";
import { useModalFocusTrap } from "./useModalFocusTrap";
import { Button } from "./ui/primitives";

export type MailMCPDialogProps = {
  open?: boolean;
  editing?: IntegrationItem | null;
  accounts?: readonly MailAccountItem[];
  existingIntegrations?: IntegrationItem[];
  busy?: boolean;
  error?: string;
  initialErrors?: MailMCPFormErrors;
  onClose: () => void;
  onSaved?: (integration: IntegrationItem) => void | Promise<void>;
  onDiscoveryFailure?: (error: unknown) => void | Promise<void>;
};

const FIELD_IDS = {
  label: "mail-mcp-label",
  scopeAll: "mail-mcp-scope-all",
  scopeSelected: "mail-mcp-scope-selected",
  enabled: "mail-mcp-enabled",
} as const;

function accountFieldId(accountId: string): string {
  return `mail-mcp-account-${accountId}`;
}

export function MailMCPDialog({
  open = true,
  editing = null,
  accounts = [],
  existingIntegrations = [],
  busy = false,
  error = "",
  initialErrors,
  onClose,
  onSaved,
  onDiscoveryFailure,
}: MailMCPDialogProps) {
  const { t } = useI18n();
  const isEdit = editing !== null;
  const title = isEdit
    ? t("integrations.mailMcp.editTitle")
    : t("integrations.mailMcp.addTitle");
  const [form, setForm] = useState<MailMCPFormState>(() =>
    createInitialMailMCPForm(existingIntegrations, editing),
  );
  const [fieldErrors, setFieldErrors] = useState<MailMCPFormErrors>(() => ({
    ...initialErrors,
  }));
  const [saving, setSaving] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const dialogRef = useRef<HTMLElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);

  useModalFocusTrap(open, dialogRef, closeButtonRef, onClose);

  if (!open) return null;

  const isBusy = busy || saving;
  const displayedError = error || submitError;

  function clearFieldError(field: keyof MailMCPFormErrors) {
    setFieldErrors((prev) => {
      if (prev[field] === undefined) return prev;
      const next = { ...prev };
      delete next[field];
      return next;
    });
  }

  function setScope(scopeMode: MailMCPFormScopeMode) {
    setForm((prev) => ({ ...prev, scopeMode }));
    clearFieldError("accountIds");
  }

  function toggleAccount(accountId: string, checked: boolean) {
    setForm((prev) => {
      const accountIds = checked
        ? [...prev.accountIds.filter((id) => id !== accountId), accountId]
        : prev.accountIds.filter((id) => id !== accountId);
      return { ...prev, accountIds };
    });
    clearFieldError("accountIds");
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const errors = validateMailMCPForm(form);
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) return;
    setSubmitError("");
    setSaving(true);
    try {
      const saved =
        editing !== null
          ? await updateMailMCP(editing.id, buildMailMCPUpdatePayload(form, editing))
          : await createMailMCP(buildMailMCPCreatePayload(form));
      setSaving(false);
      await onSaved?.(saved);
    } catch (failure) {
      setSaving(false);
      if (isMailMCPDiscoveryFailure(failure)) {
        if (onDiscoveryFailure) {
          await onDiscoveryFailure(failure);
        } else {
          setSubmitError(MAIL_MCP_DISCOVERY_FAILED_MESSAGE);
        }
        return;
      }
      setSubmitError(mailMCPErrorMessage(failure));
    }
  }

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
        className="provider-modal mail-mcp-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="mail-mcp-dialog-title"
      >
        <div className="provider-modal-header">
          <h2 id="mail-mcp-dialog-title">{title}</h2>
          <Button
            ref={closeButtonRef}
            type="button"
            size="sm"
            className="chip"
            onClick={onClose}
          >
            {t("history.cancel")}
          </Button>
        </div>
        {displayedError && (
          <p className="notice" role="alert">
            {displayedError}
          </p>
        )}
        <form onSubmit={(event) => void handleSubmit(event)} className="provider-form">
          <div className="settings-field-row">
            <label htmlFor={FIELD_IDS.label}>{t("integrations.create.label")}</label>
            <input
              id={FIELD_IDS.label}
              value={form.label}
              onChange={(event) => {
                const value = event.target.value;
                setForm((prev) => ({ ...prev, label: value }));
                clearFieldError("label");
              }}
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
            <span id="mail-mcp-scope-label">{t("integrations.mailMcp.scopeLabel")}</span>
            <div
              className="provider-checkboxes"
              role="radiogroup"
              aria-labelledby="mail-mcp-scope-label"
            >
              <label className="settings-check-row" htmlFor={FIELD_IDS.scopeAll}>
                <input
                  id={FIELD_IDS.scopeAll}
                  type="radio"
                  name="mail-mcp-scope"
                  value="all"
                  checked={form.scopeMode === "all"}
                  onChange={() => setScope("all")}
                />
                <span>{t("integrations.mailMcp.scopeAll")}</span>
              </label>
              <label className="settings-check-row" htmlFor={FIELD_IDS.scopeSelected}>
                <input
                  id={FIELD_IDS.scopeSelected}
                  type="radio"
                  name="mail-mcp-scope"
                  value="selected"
                  checked={form.scopeMode === "selected"}
                  onChange={() => setScope("selected")}
                  aria-invalid={fieldErrors.accountIds ? "true" : undefined}
                  aria-describedby={
                    fieldErrors.accountIds ? "mail-mcp-accounts-error" : undefined
                  }
                />
                <span>{t("integrations.mailMcp.scopeSelected")}</span>
              </label>
            </div>
          </div>
          {form.scopeMode === "selected" && (
            <div className="settings-field-row">
              <span id="mail-mcp-accounts-label">{t("integrations.mailMcp.accountsLabel")}</span>
              {accounts.length === 0 ? (
                <p className="provider-meta">{t("integrations.mailMcp.accountsEmpty")}</p>
              ) : (
                <div
                  className="provider-checkboxes"
                  role="group"
                  aria-labelledby="mail-mcp-accounts-label"
                >
                  {accounts.map((account) => (
                    <label
                      key={account.id}
                      className="settings-check-row"
                      htmlFor={accountFieldId(account.id)}
                    >
                      <input
                        id={accountFieldId(account.id)}
                        type="checkbox"
                        checked={form.accountIds.includes(account.id)}
                        onChange={(event) =>
                          toggleAccount(account.id, event.target.checked)
                        }
                        aria-invalid={fieldErrors.accountIds ? "true" : undefined}
                        aria-describedby={
                          fieldErrors.accountIds ? "mail-mcp-accounts-error" : undefined
                        }
                      />
                      <span>
                        {account.label} · {MAIL_MODE_LABELS[account.mode]}
                      </span>
                    </label>
                  ))}
                </div>
              )}
              {fieldErrors.accountIds && (
                <span
                  id="mail-mcp-accounts-error"
                  className="provider-error"
                  role="alert"
                >
                  {fieldErrors.accountIds}
                </span>
              )}
            </div>
          )}
          <div className="provider-checkboxes">
            <label className="settings-check-row" htmlFor={FIELD_IDS.enabled}>
              <input
                id={FIELD_IDS.enabled}
                type="checkbox"
                checked={form.enabled}
                onChange={(event) => {
                  const enabled = event.target.checked;
                  setForm((prev) => ({ ...prev, enabled }));
                }}
              />
              <span>{t("integrations.create.enabled")}</span>
            </label>
          </div>
          <div className="provider-actions">
            <Button type="submit" variant="primary" size="sm" disabled={isBusy}>
              {isBusy
                ? t("integrations.create.submitting")
                : isEdit
                  ? t("notifications.form.save")
                  : t("integrations.mail.account.add")}
            </Button>
          </div>
        </form>
      </section>
    </div>
  );
}
