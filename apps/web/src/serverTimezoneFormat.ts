export function utcOffsetLabel(timeZone: string, instant: Date = new Date()): string | null {
  if (typeof timeZone !== "string") return null;
  const trimmed = timeZone.trim();
  if (trimmed === "") return null;
  if (Number.isNaN(instant.getTime())) return null;

  let label = "";
  try {
    const formatter = new Intl.DateTimeFormat("en-US", {
      timeZone: trimmed,
      timeZoneName: "longOffset",
    });
    const part = formatter
      .formatToParts(instant)
      .find((item) => item.type === "timeZoneName");
    label = (part?.value ?? "").replaceAll("\u2212", "-").trim();
  } catch {
    return null;
  }

  if (label === "GMT" || label === "UTC") return "UTC+0";

  const match = /^(?:GMT|UTC)([+-])(\d{1,2})(?::?(\d{2}))?$/.exec(label);
  if (!match) return null;

  const sign = match[1] === "-" ? -1 : 1;
  const hours = Number(match[2]);
  const minutes = Number(match[3] ?? "0");
  const total = sign * (hours * 60 + minutes);
  const absolute = Math.abs(total);
  const offsetHours = Math.floor(absolute / 60);
  const offsetMinutes = absolute % 60;
  const offsetSign = total >= 0 ? "+" : "-";
  if (offsetMinutes === 0) return `UTC${offsetSign}${offsetHours}`;
  return `UTC${offsetSign}${offsetHours}:${String(offsetMinutes).padStart(2, "0")}`;
}
