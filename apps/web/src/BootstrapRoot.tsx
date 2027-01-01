import { useCallback, useEffect, useState } from "react";
import { AuthSteps } from "./AuthScreens";
import { BootstrapSetup } from "./BootstrapSetup";
import { useI18n } from "./i18n/store.ts";
import { readBootstrapStatus } from "./setupApi";
import type { BootstrapStatus } from "./setupApi";
import { AuthLayout } from "./ui/shell";
import { useAppearance } from "./useAppearance";

export function BootstrapRoot() {
  useAppearance();
  const { t } = useI18n();
  const [status, setStatus] = useState<BootstrapStatus | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const next = await readBootstrapStatus();
      if (next?.required) {
        setStatus(next);
        setError("");
        return;
      }
      window.setTimeout(() => window.location.reload(), 500);
    } catch {
      setError(t("setup.statusError"));
    }
  }, [t]);

  useEffect(() => { void load(); }, [load]);

  return (
    <AuthLayout label={t("setup.title")} wide>
      <AuthSteps current={1} />
      <h1>{t("setup.title")}</h1>
      {status ? (
        <BootstrapSetup
          status={status}
          onRestart={async () => {
            window.location.reload();
          }}
        />
      ) : error ? (
        <p role="alert">{error}</p>
      ) : (
        <p role="status">{t("setup.wizard.checking")}</p>
      )}
    </AuthLayout>
  );
}
