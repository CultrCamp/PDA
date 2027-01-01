import { chatRequest } from "./chat.ts";

export type ExternalService = "ai" | "push" | "idp" | "mcp" | "remote_access";
export type ExternalStatus = "available" | "unavailable" | "unconfigured" | "unknown";
export type LocalCapability = "checks" | "alert" | "journal";
export type LocalStatus = "available" | "unavailable";

export type Availability = {
  external: Record<ExternalService, ExternalStatus>;
  local: Record<LocalCapability, LocalStatus>;
  auth: "valid";
};

export type AvailabilityRow = {
  key: string;
  label: string;
  status: string;
  tone: "ok" | "warn" | "muted";
};

const EXTERNAL_ITEMS: readonly { readonly key: ExternalService; readonly label: string }[] = [
  { key: "ai", label: "외부 AI" },
  { key: "push", label: "Push" },
  { key: "idp", label: "IdP" },
  { key: "mcp", label: "MCP" },
  { key: "remote_access", label: "원격 접속" },
];

const LOCAL_ITEMS: readonly { readonly key: LocalCapability; readonly label: string }[] = [
  { key: "checks", label: "로컬 검사" },
  { key: "alert", label: "로컬 알림" },
  { key: "journal", label: "저널" },
];

function statusLabel(status: string | undefined): string {
  switch (status) {
    case "available":
      return "사용 가능";
    case "unavailable":
      return "사용 불가";
    case "unknown":
      return "확인 불가";
    case "unconfigured":
      return "미설정";
    case "valid":
      return "유지";
    default:
      return "확인 불가";
  }
}

function statusTone(status: string | undefined): AvailabilityRow["tone"] {
  if (status === "available" || status === "valid") return "ok";
  if (status === "unavailable") return "warn";
  return "muted";
}

function row(
  key: string,
  label: string,
  status: string | undefined,
): AvailabilityRow {
  return { key, label, status: statusLabel(status), tone: statusTone(status) };
}

export function availabilityRows(availability: Availability): AvailabilityRow[] {
  const rows: AvailabilityRow[] = [];
  for (const item of EXTERNAL_ITEMS) {
    rows.push(row(`external.${item.key}`, item.label, availability.external?.[item.key]));
  }
  for (const item of LOCAL_ITEMS) {
    rows.push(row(`local.${item.key}`, item.label, availability.local?.[item.key]));
  }
  rows.push(row("auth", "기존 인증", availability.auth));
  return rows;
}

export function offlineAvailabilityRows(last?: Availability | null): AvailabilityRow[] {
  const rows: AvailabilityRow[] = [];
  for (const item of EXTERNAL_ITEMS) {
    rows.push(
      row(
        `external.${item.key}`,
        item.label,
        item.key === "remote_access" ? "unknown" : "unavailable",
      ),
    );
  }
  for (const item of LOCAL_ITEMS) {
    const status = last ? last.local?.[item.key] : undefined;
    rows.push(
      row(
        `local.${item.key}`,
        item.label,
        last ? status : "unknown",
      ),
    );
  }
  rows.push(row("auth", "기존 인증", "valid"));
  return rows;
}

export function hasExternalLimit(availability: Availability | null): boolean {
  if (!availability) return false;
  return Object.values(availability.external ?? {}).some((status) => status === "unavailable");
}

export async function readAvailability(signal?: AbortSignal): Promise<Availability> {
  return chatRequest<Availability>("/ops/availability", { signal });
}
