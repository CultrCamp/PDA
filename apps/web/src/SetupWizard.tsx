import { useEffect, useState } from "react";
import { useI18n } from "./i18n/store.ts";
import { navigateTo } from "./navigation";
import { ProviderSettings } from "./ProviderSettings";
import type { ProviderList } from "./providersApi";
import { draftToInput } from "./ServerConnectionFields";
import {
  ServerConnectionSection,
  useServerConnectionForm,
} from "./ServerConnectionSection";
import { ServerLocaleSection } from "./ServerLocaleSection";
import {
  completeSetup,
  SetupRequestError,
} from "./setupApi";
import type { SetupFieldError, SetupStatus } from "./setupApi";
import { Button } from "./ui/primitives";

type Props = {
  status: SetupStatus | null | undefined;
  onRefresh: () => Promise<void>;
};

export function SetupWizard({ status, onRefresh }: Props) {
  const { t } = useI18n();
  if (status === undefined) {
    return <p role="status">{t("setup.wizard.checking")}</p>;
  }
  if (status === null) {
    return (
      <div className="setup-wizard">
        <p className="notice" role="alert">
          {t("setup.wizard.loadError")}
        </p>
        <Button type="button" size="sm" hug onClick={() => void onRefresh()}>
          {t("common.retry")}
        </Button>
      </div>
    );
  }
  if (status.completed) {
    return (
      <div className="setup-wizard">
        <p role="status">
          {t("setup.wizard.completed", { file: status.config_file })}
        </p>
        <ServerLocaleSection />
        <Button type="button" size="sm" hug onClick={() => navigateTo("/app")}>
          {t("setup.next")}
        </Button>
      </div>
    );
  }
  return <SetupWizardBody status={status} onRefresh={onRefresh} />;
}

function SetupWizardBody({
  status,
  onRefresh,
}: {
  status: SetupStatus;
  onRefresh: () => Promise<void>;
}) {
  const { t } = useI18n();
  const [providerReady, setProviderReady] = useState(status.provider_ready);
  const [busy, setBusy] = useState(false);
  const [completeError, setCompleteError] = useState("");
  const connection = useServerConnectionForm(status.server, () => setCompleteError(""));

  useEffect(() => {
    setProviderReady(status.provider_ready);
  }, [status.provider_ready]);

  async function handleComplete() {
    setBusy(true);
    setCompleteError("");
    try {
      await completeSetup(connection.editing ? draftToInput(connection.draft) : null);
      await onRefresh();
    } catch (failure) {
      if (failure instanceof SetupRequestError) {
        const mapped: Record<string, SetupFieldError> = {};
        for (const item of failure.fields) mapped[item.field] = item;
        connection.setFieldErrors(mapped);
        setCompleteError(failure.message);
        if (failure.status === 409) await onRefresh();
      } else {
        setCompleteError(
          failure instanceof Error
            ? failure.message
            : t("setup.completeError"),
        );
      }
    } finally {
      setBusy(false);
    }
  }

  function handleProviderList(list: ProviderList) {
    setProviderReady(
      list.items.some(
        (item) => item.enabled && item.capability.last_test_status === "ok",
      ),
    );
  }

  const completeDisabled =
    busy || connection.busy || !providerReady || (connection.editing && !connection.valid);

  return (
    <div className="setup-wizard">
      <p role="note">
        {t("setup.wizard.note")}
      </p>

      <ServerLocaleSection />

      <ServerConnectionSection
        server={status.server}
        title={t("setup.server.title")}
        form={connection}
        disabled={busy}
        summaryExtra={
          <>
            <p>{t("setup.server.address", { origin: status.server.origin })}</p>
            <p>{t("setup.server.timezone", { timezone: status.server.timezone })}</p>
          </>
        }
      />

      <section aria-label={t("setup.provider.title")}>
        <h2>{t("setup.provider.title")}</h2>
        <ProviderSettings onListChange={handleProviderList} />
      </section>

      <section aria-label={t("setup.yaml.title")}>
        <h2>{t("setup.yaml.title")}</h2>
        <p role="note">
          {t("setup.yaml.note")}
        </p>
        {!providerReady && (
          <p role="status">
            {t("setup.yaml.readyNote")}
          </p>
        )}
        {completeError && (
          <p className="notice" role="alert">
            {completeError}
          </p>
        )}
        <Button
          type="button"
          variant="primary"
          size="sm"
          hug
          disabled={completeDisabled}
          onClick={() => void handleComplete()}
        >
          {t("setup.yaml.generate")}
        </Button>
        <Button type="button" size="sm" hug onClick={() => navigateTo("/app")}>
          {t("setup.next")}
        </Button>
      </section>
    </div>
  );
}
