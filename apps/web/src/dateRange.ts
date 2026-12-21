/**
 * Converts a `<input type="date">` value (`YYYY-MM-DD`) representing a calendar day
 * in the user's local timezone into the corresponding UTC ISO-8601 boundary timestamp.
 */
export function localDateToUtcBoundary(
  dateInput: string,
  edge: "start" | "end",
): string | undefined {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateInput.trim());
  if (!match) return undefined;
  const year = Number(match[1]);
  const month = Number(match[2]) - 1;
  const day = Number(match[3]);
  const localDate =
    edge === "start"
      ? new Date(year, month, day, 0, 0, 0, 0)
      : new Date(year, month, day, 23, 59, 59, 999);
  if (Number.isNaN(localDate.getTime())) return undefined;
  return localDate.toISOString();
}
