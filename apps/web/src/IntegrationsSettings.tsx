import { useCallback, useEffect, useRef, useState } from "react";
import { useI18n } from "./i18n/store.ts";
import { IntegrationCard } from "./IntegrationCard";
import { IntegrationCreateDialog } from "./IntegrationCreateDialog";
import { MailAccountsSection } from "./MailAccountsSection";
import { MailMCPDialog } from "./MailMCPDialog";
import { MAIL_MCP_DISCOVERY_FAILED_MESSAGE, summarizeMailMCPs } from "./mailMcp";
import type { MailAccountItem } from "./mailApi";
import {
  INTEGRATION_ERROR_LABELS,
  POST_CREATE_FAILURE_CODES,
  IntegrationRequestError,
  classifyLoadFailure,
  failureMessage,
  resolveIntegrationLabel,
} from "./integrations";
import type {
  IntegrationCreatePayload,
  IntegrationItem,
  IntegrationList,
  IntegrationLoadState,
  IntegrationUpdatePatch,
} from "./integrations";
import { integrationApiFetch } from "./integrationsApi";
import { Button } from "./ui/primitives";

type LoadFailure = { kind: IntegrationLoadState; message: string };

export type IntegrationsSettingsProps = {
  initialIntegrations?: IntegrationList | null;
  initialMailAccounts?: MailAccountItem[] | null;
};

export function IntegrationsSettings({
  initialIntegrations,
  initialMailAccounts,
}: IntegrationsSettingsProps = {}) {
  const { t } = useI18n();
  const [list, setList] = useState<IntegrationList | null>(
    () => initialIntegrations ?? null,
  );
  const [loading, setLoading] = useState(() => initialIntegrations == null);
  const [loadFailure, setLoadFailure] = useState<LoadFailure | null>(null);
  const [online, setOnline] = useState(() =>
    typeof navigator === "undefined" ? true : navigator.onLine,
  );
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [mailMCPOpen, setMailMCPOpen] = useState(false);
  const [editingMailMCP, setEditingMailMCP] = useState<IntegrationItem | null>(null);
  const [mailAccounts, setMailAccounts] = useState<MailAccountItem[]>(
    () => initialMailAccounts ?? [],
  );
  const loadedRef = useRef(initialIntegrations != null);

  const refresh = useCallback(async () => {
    if (!loadedRef.current) setLoading(true);
    try {
      const data = await integrationApiFetch<IntegrationList>("");
      loadedRef.current = true;
      setList(data);
      setLoadFailure(null);
    } catch (failure) {
      setLoadFailure({
        kind: classifyLoadFailure(failure, loadedRef.current),
        message: failureMessage(failure, t("integrations.settings.loadFallback")),
      });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const oauth = params.get("oauth");
    if (!oauth) return;
    if (oauth === "success") {
      setNotice(t("integrations.settings.oauthSuccess"));
    } else {
      const reason = params.get("reason") ?? "";
      setError(
        INTEGRATION_ERROR_LABELS[reason] ?? t("integrations.settings.oauthFailed"),
      );
    }
    window.history.replaceState(null, "", window.location.pathname);
    void refresh();
  }, [refresh]);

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

  const closeCreate = useCallback(() => {
    setCreateOpen(false);
    setError("");
  }, []);

  const openCreateMailMCP = useCallback(() => {
    setEditingMailMCP(null);
    setMailMCPOpen(true);
  }, []);

  const openEditMailMCP = useCallback((integration: IntegrationItem) => {
    setEditingMailMCP(integration);
    setMailMCPOpen(true);
  }, []);

  const closeMailMCPDialog = useCallback(() => {
    setMailMCPOpen(false);
    setEditingMailMCP(null);
  }, []);

  const handleMailAccountsChange = useCallback((accounts: MailAccountItem[]) => {
    setMailAccounts(accounts);
  }, []);

  const handleMailMCPSaved = useCallback(
    async (saved: IntegrationItem) => {
      setError("");
      setNotice(
        t("integrations.settings.savedNotice", {
          label: resolveIntegrationLabel(saved),
        }),
      );
      setMailMCPOpen(false);
      setEditingMailMCP(null);
      await refresh();
    },
    [refresh],
  );

  const handleMailMCPDiscoveryFailure = useCallback(async () => {
    setError("");
    setNotice(MAIL_MCP_DISCOVERY_FAILED_MESSAGE);
    setMailMCPOpen(false);
    setEditingMailMCP(null);
    await refresh();
  }, [refresh]);

  async function handleCreate(payload: IntegrationCreatePayload) {
    setBusyId("create");
    setError("");
    setNotice("");
    try {
      const created = await integrationApiFetch<IntegrationItem>("", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setNotice(
        t("integrations.settings.createNotice", {
          label: resolveIntegrationLabel(created),
        }),
      );
      setCreateOpen(false);
      await refresh();
    } catch (failure) {
      const message = failureMessage(
        failure,
        t("integrations.settings.createFallback"),
      );
      if (
        failure instanceof IntegrationRequestError &&
        POST_CREATE_FAILURE_CODES.has(failure.code)
      ) {
        setError(
          t("integrations.settings.savedUnverified", { message }),
        );
        setCreateOpen(false);
        await refresh();
      } else {
        setError(message);
      }
    } finally {
      setBusyId(null);
    }
  }

  async function handleUpdate(
    id: string,
    patch: IntegrationUpdatePatch,
  ): Promise<IntegrationItem> {
    setBusyId(id);
    setError("");
    setNotice("");
    try {
      const updated = await integrationApiFetch<IntegrationItem>(`/${id}`, {
        method: "PATCH",
        body: JSON.stringify(patch),
      });
      const keys = Object.keys(patch);
      const label = resolveIntegrationLabel(updated);
      if (keys.length === 1 && keys[0] === "enabled") {
        setNotice(
          updated.enabled
            ? t("integrations.settings.enabledNotice", { label })
            : t("integrations.settings.disabledNotice", { label }),
        );
      } else {
        setNotice(t("integrations.settings.savedNotice", { label }));
      }
      await refresh();
      return updated;
    } catch (failure) {
      setError(failureMessage(failure, t("integrations.settings.saveFallback")));
      throw failure;
    } finally {
      setBusyId(null);
    }
  }

  async function handleDelete(item: IntegrationItem) {
    setBusyId(item.id);
    setError("");
    setNotice("");
    try {
      await integrationApiFetch<{ deleted: boolean }>(`/${item.id}`, { method: "DELETE" });
      setNotice(
        t("integrations.settings.deleteNotice", {
          label: resolveIntegrationLabel(item),
        }),
      );
      await refresh();
    } catch (failure) {
      setError(failureMessage(failure, t("integrations.settings.deleteFallback")));
    } finally {
      setBusyId(null);
    }
  }

  async function handleRefreshManifest(item: IntegrationItem) {
    setBusyId(item.id);
    setError("");
    setNotice("");
    try {
      await integrationApiFetch<IntegrationItem>(`/${item.id}/refresh`, { method: "POST" });
      setNotice(
        t("integrations.settings.manifestRefreshNotice", {
          label: resolveIntegrationLabel(item),
        }),
      );
      await refresh();
    } catch (failure) {
      setError(
        failureMessage(failure, t("integrations.settings.manifestRefreshFallback")),
      );
      throw failure;
    } finally {
      setBusyId(null);
    }
  }

  const asyncState: IntegrationLoadState | "loading" | "ready" | "empty" = loading
    ? "loading"
    : loadFailure
      ? loadFailure.kind
      : !online && list
        ? "stale"
        : list && list.items.length === 0
          ? "empty"
          : "ready";

  return (
    <div
      className="provider-settings integration-settings"
      data-async-state={asyncState}
    >
      {loadFailure && (
        <div className="notice" role="alert">
          <span>
            {loadFailure.kind === "denied"
              ? t("integrations.settings.authRequired", {
                  message: loadFailure.message,
                })
              : loadFailure.message}
          </span>
          {loadFailure.kind !== "denied" && (
            <Button type="button" size="sm" className="chip chip-sm" onClick={() => void refresh()}>
              {t("integrations.settings.retry")}
            </Button>
          )}
        </div>
      )}
      {!online && (
        <p className="notice" role="status">
          {t("integrations.settings.offline")}
        </p>
      )}
      {error && !createOpen && <p className="notice" role="alert">{error}</p>}
      {notice && <p className="provider-notice" role="status">{notice}</p>}

      {createOpen && (
        <IntegrationCreateDialog
          error={error}
          busy={busyId !== null}
          onClose={closeCreate}
          onCreate={handleCreate}
        />
      )}

      {mailMCPOpen && (
        <MailMCPDialog
          key={editingMailMCP?.id ?? "create"}
          open={mailMCPOpen}
          editing={editingMailMCP}
          accounts={mailAccounts}
          existingIntegrations={list?.items ?? []}
          onClose={closeMailMCPDialog}
          onSaved={handleMailMCPSaved}
          onDiscoveryFailure={handleMailMCPDiscoveryFailure}
        />
      )}

      <MailAccountsSection
        initialState={
          initialMailAccounts !== undefined
            ? {
                accounts: initialMailAccounts,
                loading: initialMailAccounts === null,
              }
            : undefined
        }
        onAccountsChange={handleMailAccountsChange}
      />

      <section
        aria-label={t("integrations.mailMcp.label")}
        className="provider-section"
      >
        <div className="provider-section-header">
          <h2>{t("integrations.mailMcp.label")}</h2>
          <Button
            type="button"
            variant="primary"
            size="sm"
            className="provider-add-button"
            onClick={openCreateMailMCP}
            aria-label={t("integrations.mailMcp.addTitle")}
            title={t("integrations.mailMcp.addTitle")}
          >
            {t("integrations.mailMcp.addTitle")}
          </Button>
        </div>
        {loading ? (
          <p role="status">{t("integrations.mailMcp.loading")}</p>
        ) : list === null ? null : (
          <p className="provider-meta">{summarizeMailMCPs(list.items).text}</p>
        )}
      </section>

      <section aria-label={t("integrations.settings.listAria")} className="provider-section">
        <div className="provider-section-header">
          <h2>{t("integrations.settings.listTitle")}</h2>
          <Button
            type="button"
            variant="primary"
            size="sm"
            className="provider-add-button"
            onClick={() => {
              setError("");
              setNotice("");
              setCreateOpen(true);
            }}
            aria-label={t("integrations.settings.addAria")}
            title={t("integrations.settings.addAria")}
          >
            +
          </Button>
        </div>
        {loading ? (
          <p role="status">{t("integrations.settings.loading")}</p>
        ) : !list ? null : list.items.length === 0 ? (
          <p className="provider-meta">
            {t("integrations.settings.empty")}
          </p>
        ) : (
          <ul className="provider-list">
            {list.items.map((item) => (
              <IntegrationCard
                key={item.id}
                item={item}
                busy={busyId !== null}
                onUpdate={handleUpdate}
                onDelete={handleDelete}
                onRefreshManifest={handleRefreshManifest}
                onEditMailMCP={openEditMailMCP}
              />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
