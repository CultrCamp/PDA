import type { AvailabilityRow } from "./availability.ts";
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
  return (
    <dl
      className={["availability-list", className].filter(Boolean).join(" ")}
      aria-label="제한"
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
