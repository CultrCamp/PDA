import {
  ServerConnectionSection,
  useServerConnectionForm,
} from "./ServerConnectionSection";
import { ServerLocaleSection } from "./ServerLocaleSection";
import { ServerTimezoneSection } from "./ServerTimezoneSection";
import { useI18n } from "./i18n/store.ts";
import type { SetupStatus } from "./setupApi";
import { Button } from "./ui/primitives";

type Props = {
  status: SetupStatus | null | undefined;
  onRefresh: () => Promise<void>;
};

export function ServerSettings({ status, onRefresh }: Props) {
  const { t } = useI18n();
  if (status === undefined) {
    return <p role="status">{t("server.settings.loading")}</p>;
  }
  if (status === null) {
    return (
      <div className="setup-wizard">
        <p className="notice" role="alert">
          {t("server.settings.loadError")}
        </p>
        <Button type="button" size="sm" hug onClick={() => void onRefresh()}>
          {t("server.settings.retry")}
        </Button>
      </div>
    );
  }
  return <ServerSettingsBody status={status} />;
}

function ServerSettingsBody({ status }: { status: SetupStatus }) {
  const { t } = useI18n();
  const connection = useServerConnectionForm(status.server);
  return (
    <div className="ui-card settings-card setup-wizard">
      <ServerTimezoneSection />
      <ServerLocaleSection />
      <ServerConnectionSection
        server={status.server}
        title={t("server.settings.connectionTitle")}
        form={connection}
        showServerBasics={false}
      />
    </div>
  );
}
