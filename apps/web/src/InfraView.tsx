import { navigateTo } from "./navigation.ts";
import { useI18n } from "./i18n/store.ts";
import { MobileTopBar } from "./ui/shell";

export interface InfraViewProps {
  readonly incidentId?: string;
  readonly targetId?: string;
  readonly online?: boolean;
  readonly backendMode?: "normal" | "degraded" | "unknown";
}

export function InfraView({
  incidentId,
  targetId,
  online = true,
  backendMode = "unknown",
}: InfraViewProps) {
  const { t } = useI18n();
  const degraded = backendMode === "degraded";
  const targetDetail = Boolean(targetId);
  const incidentDetail = Boolean(incidentId);
  const detail = targetDetail || incidentDetail;
  const heading = targetDetail
    ? t("infra.heading.target")
    : incidentDetail
      ? t("infra.heading.incident")
      : t("infra.heading.server");

  return (
    <section
      className="infra-view"
      aria-labelledby="infra-heading"
      data-view={detail ? "detail" : "list"}
      data-async-state="empty"
      data-target-id={targetId}
      data-incident-id={incidentId}
    >
      <MobileTopBar
        title={heading}
        backHref={detail ? "/app/infra" : undefined}
        backLabel={t("infra.back")}
        onNavigate={navigateTo}
      />
      {!online && (
        <div className="state-banner state-banner-stale" role="alert">
          <span>{t("infra.offline")}</span>
        </div>
      )}
      {degraded && (
        <div className="state-banner state-banner-degraded" role="alert">
          <span>{t("infra.degraded")}</span>
        </div>
      )}
      <header className="infra-toolbar">
        <h2 id="infra-heading">{heading}</h2>
      </header>
      <div className="state-box" role="status">
        <p>
          {targetDetail
            ? t("infra.empty.target")
            : incidentDetail
              ? t("infra.empty.incident")
              : t("infra.empty.default")}
        </p>
      </div>
    </section>
  );
}
