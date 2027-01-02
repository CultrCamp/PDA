import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { t, useI18n } from "./i18n/store.ts";
import {
  MAIL_MODE_LABELS,
  classifyMailLoadFailure,
  mailErrorMessage,
  modeIncludesImap,
  modeIncludesSmtp,
} from "./mailAccounts.ts";
import type { MailLoadState } from "./mailAccounts.ts";
import {
  addMailAllowlist,
  createMailAccount,
  deleteMailAccount,
  listMailAccounts,
  readMailAllowlist,
  removeMailAllowlist,
  updateMailAccount,
} from "./mailApi.ts";
import type {
  MailAccountCreatePayload,
  MailAccountItem,
  MailAccountUpdatePayload,
  MailEndpointView,
} from "./mailApi.ts";
import { MailAccountDialog } from "./MailAccountDialog";
import {
  allowlistEmpty,
  normalizeAllowlistAddress,
} from "./notificationSettings.ts";
import { Button } from "./ui/primitives";

export type MailAccountsLoadFailure = {
  kind: MailLoadState;
  message: string;
};

export type MailAccountsInitialState = {
  accounts?: MailAccountItem[] | null;
  allowlist?: string[];
  allowlistError?: string;
  loading?: boolean;
  loadFailure?: MailAccountsLoadFailure | null;
  online?: boolean;
};

export type MailAccountsSectionProps = {
  initialState?: MailAccountsInitialState;
  onAccountsChange?: (accounts: MailAccountItem[]) => void;
};

function credentialLabel(endpoint: MailEndpointView): string {
  return endpoint.username_set && endpoint.password_set
    ? t("integrations.mail.account.credentialsSet")
    : t("integrations.mail.account.credentialsUnset");
}

function endpointLine(label: string, endpoint: MailEndpointView): string {
  const host = endpoint.host ?? "-";
  const port = endpoint.port === null ? "-" : String(endpoint.port);
  const tls = endpoint.tls
    ? t("integrations.mail.account.tlsOn")
    : t("integrations.mail.account.tlsOff");
  return t("integrations.mail.account.endpointLine", {
    label,
    host,
    port,
    tls,
    credentials: credentialLabel(endpoint),
  });
}

type MailAccountCardProps = {
  account: MailAccountItem;
  busy: boolean;
  onToggle: (account: MailAccountItem, enabled: boolean) => Promise<void>;
  onEdit: (account: MailAccountItem) => void;
  onDelete: (account: MailAccountItem) => Promise<void>;
};

function MailAccountCard({
  account,
  busy,
  onToggle,
  onEdit,
  onDelete,
}: MailAccountCardProps) {
  const [pendingEnabled, setPendingEnabled] = useState<boolean | null>(null);
  const enabled = pendingEnabled ?? account.enabled;

  async function toggleEnabled(next: boolean) {
    setPendingEnabled(next);
    try {
      await onToggle(account, next);
    } finally {
      setPendingEnabled(null);
    }
  }

  return (
    <li className="provider-card mail-account-card" data-mail-account-id={account.id}>
      <div className="provider-card-header">
        <div className="provider-card-title-row">
          <strong>{account.label}</strong>
        </div>
        <div className="provider-badges">
          <span className="badge">{MAIL_MODE_LABELS[account.mode]}</span>
          <span className="badge">
            {account.enabled
              ? t("integrations.create.enabled")
              : t("integrations.card.badgeDisabled")}
          </span>
          <span className="badge">
            {account.access.read
              ? t("integrations.mail.account.readAllowed")
              : t("integrations.mail.account.readBlocked")}
          </span>
          <span className="badge">
            {account.access.write
              ? t("integrations.mail.account.writeAllowed")
              : t("integrations.mail.account.writeBlocked")}
          </span>
        </div>
      </div>
      {modeIncludesSmtp(account.mode) && (
        <p className="provider-meta">{endpointLine("SMTP", account.smtp)}</p>
      )}
      {modeIncludesImap(account.mode) && (
        <p className="provider-meta">{endpointLine("IMAP", account.imap)}</p>
      )}
      <div className="provider-actions">
        <label className="integration-toggle">
          <input
            type="checkbox"
            checked={enabled}
            disabled={busy}
            onChange={(event) => void toggleEnabled(event.target.checked)}
          />
          {t("integrations.create.enabled")}
        </label>
        <Button type="button" size="sm" disabled={busy} onClick={() => onEdit(account)}>
          {t("integrations.mail.account.edit")}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={busy}
          onClick={() => void onDelete(account)}
        >
          {t("integrations.card.delete")}
        </Button>
      </div>
    </li>
  );
}

export function MailAccountsSection({
  initialState,
  onAccountsChange,
}: MailAccountsSectionProps = {}) {
  useI18n();
  const initial = initialState;
  const [accounts, setAccounts] = useState<MailAccountItem[] | null>(
    () => initial?.accounts ?? null,
  );
  const [allowlist, setAllowlist] = useState<string[]>(
    () => initial?.allowlist ?? [],
  );
  const [loading, setLoading] = useState<boolean>(() => initial?.loading ?? true);
  const [loadFailure, setLoadFailure] = useState<MailAccountsLoadFailure | null>(
    () => initial?.loadFailure ?? null,
  );
  const [online, setOnline] = useState<boolean>(
    () =>
      initial?.online ??
      (typeof navigator === "undefined" ? true : navigator.onLine),
  );
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [dialogError, setDialogError] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [editingAccount, setEditingAccount] = useState<MailAccountItem | null>(null);
  const [allowlistInput, setAllowlistInput] = useState("");
  const [allowlistError, setAllowlistError] = useState(
    () => initial?.allowlistError ?? "",
  );
  const loadedRef = useRef(Array.isArray(initial?.accounts));

  const refresh = useCallback(async (externalSignal?: AbortSignal) => {
    const controller = new AbortController();
    const signal = externalSignal ?? controller.signal;
    if (!loadedRef.current) setLoading(true);
    try {
      const [accountList, allowlistView] = await Promise.all([
        listMailAccounts(signal),
        readMailAllowlist(signal),
      ]);
      if (signal.aborted) return;
      loadedRef.current = true;
      setAccounts(accountList);
      setAllowlist(allowlistView.addresses ?? []);
      setLoadFailure(null);
    } catch (failure) {
      if (signal.aborted) return;
      setLoadFailure({
        kind: classifyMailLoadFailure(failure, loadedRef.current),
        message: mailErrorMessage(failure),
      });
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  useEffect(() => {
    if (accounts !== null) onAccountsChange?.(accounts);
  }, [accounts, onAccountsChange]);

  useEffect(() => {
    const onOnline = () => {
      setOnline(true);
      void refresh();
    };
    const onOffline = () => setOnline(false);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, [refresh]);

  function openCreate() {
    setError("");
    setNotice("");
    setDialogError("");
    setEditingAccount(null);
    setCreateOpen(true);
  }

  function openEdit(account: MailAccountItem) {
    setError("");
    setNotice("");
    setDialogError("");
    setCreateOpen(false);
    setEditingAccount(account);
  }

  const closeDialog = useCallback(() => {
    setCreateOpen(false);
    setEditingAccount(null);
    setDialogError("");
  }, []);

  async function handleCreate(payload: MailAccountCreatePayload) {
    setBusyId("create");
    setDialogError("");
    setNotice("");
    try {
      const created = await createMailAccount(payload);
      setNotice(t("integrations.mail.account.added", { label: created.label }));
      setCreateOpen(false);
      await refresh();
    } catch (failure) {
      setDialogError(mailErrorMessage(failure));
    } finally {
      setBusyId(null);
    }
  }

  async function handleUpdate(id: string, patch: MailAccountUpdatePayload) {
    setBusyId(id);
    setDialogError("");
    setNotice("");
    try {
      const updated = await updateMailAccount(id, patch);
      setNotice(t("integrations.mail.account.updated", { label: updated.label }));
      setEditingAccount(null);
      await refresh();
    } catch (failure) {
      setDialogError(mailErrorMessage(failure));
    } finally {
      setBusyId(null);
    }
  }

  async function handleToggle(account: MailAccountItem, enabled: boolean) {
    setBusyId(account.id);
    setError("");
    setNotice("");
    try {
      const updated = await updateMailAccount(account.id, { enabled });
      setNotice(
        updated.enabled
          ? t("integrations.mail.account.enabledNotice", { label: updated.label })
          : t("integrations.mail.account.disabledNotice", {
              label: updated.label,
            }),
      );
      await refresh();
    } catch (failure) {
      setError(mailErrorMessage(failure));
    } finally {
      setBusyId(null);
    }
  }

  async function handleDelete(account: MailAccountItem) {
    setBusyId(account.id);
    setError("");
    setNotice("");
    try {
      await deleteMailAccount(account.id);
      setNotice(t("integrations.mail.account.deleted", { label: account.label }));
      await refresh();
    } catch (failure) {
      setError(mailErrorMessage(failure));
    } finally {
      setBusyId(null);
    }
  }

  async function handleAddAllowlist(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const address = normalizeAllowlistAddress(allowlistInput);
    if (address === "") {
      setAllowlistError(
        t("integrations.mail.account.allowlistAddressRequired"),
      );
      return;
    }
    setAllowlistError("");
    setBusyId("allowlist:add");
    setError("");
    setNotice("");
    try {
      const result = await addMailAllowlist(address);
      setAllowlist(result.addresses ?? []);
      setAllowlistInput("");
      setNotice(t("integrations.mail.account.allowlistAdded"));
    } catch (failure) {
      setAllowlistError(mailErrorMessage(failure));
    } finally {
      setBusyId(null);
    }
  }

  async function handleRemoveAllowlist(address: string) {
    setAllowlistError("");
    setBusyId(`allowlist:remove:${address}`);
    setError("");
    setNotice("");
    try {
      const result = await removeMailAllowlist(address);
      setAllowlist(result.addresses ?? []);
      setNotice(t("integrations.mail.account.allowlistRemoved"));
    } catch (failure) {
      setAllowlistError(mailErrorMessage(failure));
    } finally {
      setBusyId(null);
    }
  }

  const asyncState: MailLoadState | "loading" | "ready" | "empty" = loading
    ? "loading"
    : loadFailure
      ? loadFailure.kind
      : !online && accounts
        ? "stale"
        : accounts && accounts.length === 0
          ? "empty"
          : "ready";
  const busy = busyId !== null;

  return (
    <div
      className="provider-settings mail-accounts-settings"
      data-async-state={asyncState}
    >
      {loadFailure && (
        <div className="notice" role="alert">
          <span>
            {loadFailure.kind === "denied"
              ? t("integrations.mail.account.authRequired", {
                  message: loadFailure.message,
                })
              : loadFailure.message}
          </span>
          {loadFailure.kind !== "denied" && (
            <Button
              type="button"
              size="sm"
              className="chip chip-sm"
              onClick={() => void refresh()}
            >
              {t("integrations.settings.retry")}
            </Button>
          )}
        </div>
      )}
      {!online && (
        <p className="notice" role="status">
          {t("integrations.mail.account.offline")}
        </p>
      )}
      {error && (
        <p className="notice" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="provider-notice" role="status">
          {notice}
        </p>
      )}

      {createOpen && (
        <MailAccountDialog
          busy={busy}
          error={dialogError}
          onClose={closeDialog}
          onCreate={handleCreate}
        />
      )}
      {editingAccount && (
        <MailAccountDialog
          account={editingAccount}
          busy={busy}
          error={dialogError}
          onClose={closeDialog}
          onUpdate={handleUpdate}
        />
      )}

      <section
        aria-label={t("integrations.mail.account.title")}
        className="provider-section"
      >
        <div className="provider-section-header">
          <h2>{t("integrations.mail.account.title")}</h2>
          <Button
            type="button"
            variant="primary"
            size="sm"
            className="provider-add-button"
            onClick={openCreate}
            aria-label={t("integrations.mail.account.addAria")}
            title={t("integrations.mail.account.addAria")}
          >
            +
          </Button>
        </div>
        {loading ? (
          <p role="status">{t("integrations.mail.account.loading")}</p>
        ) : accounts === null ? null : accounts.length === 0 ? (
          <p className="provider-meta">
            {t("integrations.mail.account.empty")}
          </p>
        ) : (
          <ul className="provider-list">
            {accounts.map((account) => (
              <MailAccountCard
                key={account.id}
                account={account}
                busy={busy}
                onToggle={handleToggle}
                onEdit={openEdit}
                onDelete={handleDelete}
              />
            ))}
          </ul>
        )}
      </section>

      {!loading && accounts !== null && (
        <section
          aria-label={t("notifications.allowlistTitle")}
          className="provider-section"
        >
          <div className="provider-section-header">
            <h2>{t("notifications.allowlistTitle")}</h2>
          </div>
          {allowlistEmpty(allowlist) && (
            <p className="notification-settings-warning" role="alert">
              {t("integrations.mail.account.allowlistEmpty")}
            </p>
          )}
          {allowlist.length > 0 && (
            <ul className="notification-settings-allowlist">
              {allowlist.map((address) => (
                <li key={address}>
                  <span>{address}</span>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    aria-label={t("integrations.mail.account.allowlistRemoveAria", {
                      address,
                    })}
                    onClick={() => void handleRemoveAllowlist(address)}
                  >
                    {t("integrations.card.delete")}
                  </Button>
                </li>
              ))}
            </ul>
          )}
          <form
            className="notification-settings-allowlist-form"
            onSubmit={(event) => void handleAddAllowlist(event)}
          >
            <div className="notification-settings-field">
              <label htmlFor="mail-allowlist-address">
                {t("notifications.allowlistEmailLabel")}
              </label>
              <input
                id="mail-allowlist-address"
                type="email"
                autoComplete="off"
                value={allowlistInput}
                disabled={busy}
                aria-invalid={Boolean(allowlistError)}
                aria-describedby={
                  allowlistError ? "mail-allowlist-address-error" : undefined
                }
                onChange={(event) => {
                  setAllowlistInput(event.target.value);
                  setAllowlistError("");
                }}
              />
            </div>
            <Button type="submit" size="sm" variant="primary" disabled={busy}>
              {t("integrations.mail.account.add")}
            </Button>
          </form>
          {allowlistError && (
            <p id="mail-allowlist-address-error" className="provider-error" role="alert">
              {allowlistError}
            </p>
          )}
        </section>
      )}
    </div>
  );
}
