import type { AvailabilityRow } from "./availability.ts";
import { useI18n } from "./i18n/store.ts";
import { Badge } from "./ui/primitives";
import type { BadgeTone } from "./ui/primitives";

export interface AvailabilityListProps {
  readonly rows: readonly AvailabilityRow[];
  readonly className?: string;
}

function badgeTone(tone: AvailabilityRow["tone"]): BadgeTone {
  switch (tone) {
    case "ok":
      return "success";
    case "warn":
      return "warning";
    default:
      return "neutral";
  }
}

export function AvailabilityList({ rows, className }: AvailabilityListProps) {
  const { t } = useI18n();
  return (
    <dl
      className={["availability-list", className].filter(Boolean).join(" ")}
      aria-label={t("availability.limit")}
    >
      {rows.map((row) => (
        <div className="availability-item" key={row.key}>
          <dt>{row.label}</dt>
          <dd>
            <Badge tone={badgeTone(row.tone)}>{row.status}</Badge>
          </dd>
        </div>
      ))}
    </dl>
  );
}
