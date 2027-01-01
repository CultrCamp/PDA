import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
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
    ? "자격 증명 저장됨"
    : "자격 증명 미설정";
}

function endpointLine(label: string, endpoint: MailEndpointView): string {
  const host = endpoint.host ?? "-";
  const port = endpoint.port === null ? "-" : String(endpoint.port);
  const tls = endpoint.tls ? "켜짐" : "꺼짐";
  return `${label}: ${host} · 포트 ${port} · TLS ${tls} · ${credentialLabel(endpoint)}`;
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
          <span className="badge">{account.enabled ? "활성" : "비활성"}</span>
          <span className="badge">
            {`읽기 ${account.access.read ? "허용" : "차단"}`}
          </span>
          <span className="badge">
            {`쓰기 ${account.access.write ? "허용" : "차단"}`}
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
          활성
        </label>
        <Button type="button" size="sm" disabled={busy} onClick={() => onEdit(account)}>
          수정
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={busy}
          onClick={() => void onDelete(account)}
        >
          삭제
        </Button>
      </div>
    </li>
  );
}

export function MailAccountsSection({
  initialState,
  onAccountsChange,
}: MailAccountsSectionProps = {}) {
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
      setNotice(`${created.label} 메일 계정을 추가했습니다.`);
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
      setNotice(`${updated.label} 메일 계정을 수정했습니다.`);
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
          ? `${updated.label} 메일 계정을 활성화했습니다.`
          : `${updated.label} 메일 계정을 비활성화했습니다.`,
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
      setNotice(`${account.label} 메일 계정을 삭제했습니다.`);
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
      setAllowlistError("이메일 주소를 입력해 주세요.");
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
      setNotice("화이트리스트에 주소를 추가했습니다.");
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
      setNotice("화이트리스트에서 주소를 삭제했습니다.");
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
              ? `인증이 필요합니다. ${loadFailure.message}`
              : loadFailure.message}
          </span>
          {loadFailure.kind !== "denied" && (
            <Button
              type="button"
              size="sm"
              className="chip chip-sm"
              onClick={() => void refresh()}
            >
              다시 시도
            </Button>
          )}
        </div>
      )}
      {!online && (
        <p className="notice" role="status">
          오프라인 상태입니다. 마지막으로 불러온 목록을 표시합니다.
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

      <section aria-label="메일 계정" className="provider-section">
        <div className="provider-section-header">
          <h2>메일 계정</h2>
          <Button
            type="button"
            variant="primary"
            size="sm"
            className="provider-add-button"
            onClick={openCreate}
            aria-label="새 메일 계정 추가"
            title="새 메일 계정 추가"
          >
            +
          </Button>
        </div>
        {loading ? (
          <p role="status">메일 계정을 불러오는 중입니다.</p>
        ) : accounts === null ? null : accounts.length === 0 ? (
          <p className="provider-meta">
            등록된 메일 계정이 없습니다. + 버튼으로 메일 계정을 추가해 주세요.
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
        <section aria-label="수신자 화이트리스트" className="provider-section">
          <div className="provider-section-header">
            <h2>수신자 화이트리스트</h2>
          </div>
          {allowlistEmpty(allowlist) && (
            <p className="notification-settings-warning" role="alert">
              화이트리스트가 비어 있어 메일을 보낼 수 없습니다.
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
                    aria-label={`${address} 삭제`}
                    onClick={() => void handleRemoveAllowlist(address)}
                  >
                    삭제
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
              <label htmlFor="mail-allowlist-address">이메일 주소</label>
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
              추가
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
