import { emergencyBannerLabel } from "./emergency";
import type { EmergencyBannerState } from "./emergency";
import { useI18n } from "./i18n/store.ts";

export interface EmergencyBannerProps {
  readonly banner: EmergencyBannerState;
  readonly snapshotAt?: string | null;
}

export function formatSnapshotAt(snapshotAt: string | null | undefined): string | null {
  if (typeof snapshotAt !== "string") return null;
  const match = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(snapshotAt.trim());
  if (!match) return null;
  return `${match[1]} ${match[2]}`;
}

export function EmergencyBanner({ banner, snapshotAt = null }: EmergencyBannerProps) {
  const { t } = useI18n();
  const label = emergencyBannerLabel(banner);
  if (label === null || banner === null) return null;
  const synced = formatSnapshotAt(snapshotAt);
  return (
    <div
      role="status"
      className={`emergency-banner emergency-banner-${banner}`}
      data-emergency-banner={banner}
    >
      <span>{label}</span>
      {synced !== null && (
        <>
          {" "}
          <span className="emergency-banner-snapshot">
            {t("emergency.synced", { synced })}
          </span>
        </>
      )}
    </div>
  );
}
