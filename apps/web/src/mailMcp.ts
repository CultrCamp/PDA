import { MailRequestError } from "./mailApi.ts";
import type {
  MailMCPCreatePayload,
  MailMCPUpdatePayload,
} from "./mailApi.ts";
import type { IntegrationItem } from "./integrations.ts";

export const MAIL_MCP_LABEL_BASE = "메일 MCP";

export const MAIL_MCP_DISCOVERY_FAILED_MESSAGE =
  "통합은 저장되었지만 도구 발견을 완료하지 못했습니다";

export const MAIL_MCP_ERROR_LABELS: Record<string, string> = {
  integration_label_conflict: "같은 이름의 MCP 통합이 이미 있습니다.",
  integration_missing: "요청한 메일 MCP 통합을 찾을 수 없습니다.",
  discovery_failed: MAIL_MCP_DISCOVERY_FAILED_MESSAGE,
  mail_mcp_executable_unavailable:
    "메일 MCP 실행 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  mail_mcp_config_unavailable:
    "메일 MCP 설정 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  mail_mcp_managed_fields_immutable:
    "메일 MCP 통합의 실행 설정은 서버가 관리하므로 변경할 수 없습니다.",
  not_mail_mcp_integration: "메일 MCP 통합만 수정할 수 있습니다.",
  step_up_required: "본인 확인이 필요합니다. Passkey로 다시 확인해 주세요.",
  reauth_required: "본인 확인이 필요합니다. Passkey로 다시 확인해 주세요.",
  auth_required: "로그인이 필요합니다. 다시 로그인해 주세요.",
  invalid_request: "입력값을 확인해 주세요.",
  storage_unavailable:
    "메일 MCP 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
};

export type MailMCPFormScopeMode = "all" | "selected";

export type MailMCPFormState = {
  label: string;
  scopeMode: MailMCPFormScopeMode;
  accountIds: string[];
  enabled: boolean;
};

export type MailMCPFormErrors = {
  label?: string;
  accountIds?: string;
};

export type MailMCPSummary = {
  total: number;
  active: number;
  text: string;
};

export function isMailMCPIntegration(
  item: Pick<IntegrationItem, "config_schema">,
): boolean {
  return item.config_schema?.mail_mcp === true;
}

export function mailMCPAccountIds(
  item: Pick<IntegrationItem, "config_schema">,
): string[] {
  const raw = item.config_schema?.account_ids;
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (value): value is string => typeof value === "string" && value.trim() !== "",
  );
}

export function summarizeMailMCPs(items: IntegrationItem[]): MailMCPSummary {
  const mailMCPs = items.filter(isMailMCPIntegration);
  const total = mailMCPs.length;
  const active = mailMCPs.filter((item) => item.enabled).length;
  return { total, active, text: `메일 MCP 통합 ${total}개 · 활성 ${active}개` };
}

export function suggestMailMCPLabel(existing: IntegrationItem[]): string {
  const taken = new Set(
    existing.map((item) => item.label.trim().toLowerCase()),
  );
  let index = existing.filter(isMailMCPIntegration).length + 1;
  while (true) {
    const candidate =
      index <= 1 ? MAIL_MCP_LABEL_BASE : `${MAIL_MCP_LABEL_BASE} ${index}`;
    if (!taken.has(candidate.toLowerCase())) return candidate;
    index += 1;
  }
}

export function createInitialMailMCPForm(
  existingIntegrations: IntegrationItem[],
  editing?: IntegrationItem | null,
): MailMCPFormState {
  if (editing) {
    const accountIds = mailMCPAccountIds(editing);
    return {
      label: editing.label,
      scopeMode: accountIds.length > 0 ? "selected" : "all",
      accountIds,
      enabled: editing.enabled,
    };
  }
  return {
    label: suggestMailMCPLabel(existingIntegrations),
    scopeMode: "all",
    accountIds: [],
    enabled: true,
  };
}

function normalizeAccountIds(ids: readonly string[]): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const raw of ids) {
    const id = raw.trim();
    if (id === "" || seen.has(id)) continue;
    seen.add(id);
    result.push(id);
  }
  return result;
}

function sameAccountSet(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  const set = new Set(a);
  return b.every((id) => set.has(id));
}

export function validateMailMCPForm(form: MailMCPFormState): MailMCPFormErrors {
  const errors: MailMCPFormErrors = {};
  const label = form.label.trim();
  if (label === "") {
    errors.label = "이름을 입력해 주세요.";
  } else if (label.length > 64) {
    errors.label = "이름은 64자 이하로 입력해 주세요.";
  }
  if (
    form.scopeMode === "selected" &&
    normalizeAccountIds(form.accountIds).length === 0
  ) {
    errors.accountIds = "메일 계정을 하나 이상 선택해 주세요.";
  }
  return errors;
}

export function buildMailMCPCreatePayload(
  form: MailMCPFormState,
): MailMCPCreatePayload {
  return {
    label: form.label.trim(),
    account_ids:
      form.scopeMode === "all" ? [] : normalizeAccountIds(form.accountIds),
    enabled: form.enabled,
  };
}

export function buildMailMCPUpdatePayload(
  form: MailMCPFormState,
  original: IntegrationItem,
): MailMCPUpdatePayload {
  const payload: MailMCPUpdatePayload = {};
  const label = form.label.trim();
  if (label !== original.label) payload.label = label;
  const nextAccountIds =
    form.scopeMode === "all" ? [] : normalizeAccountIds(form.accountIds);
  const originalAccountIds = normalizeAccountIds(mailMCPAccountIds(original));
  if (!sameAccountSet(nextAccountIds, originalAccountIds)) {
    payload.account_ids = nextAccountIds;
  }
  if (form.enabled !== original.enabled) payload.enabled = form.enabled;
  return payload;
}

function errorDetails(error: unknown): { code: string; status: number } | null {
  if (error instanceof MailRequestError) {
    return { code: error.code, status: error.status };
  }
  if (typeof error === "object" && error !== null) {
    const candidate = error as { code?: unknown; status?: unknown };
    if (typeof candidate.code === "string") {
      return {
        code: candidate.code,
        status: typeof candidate.status === "number" ? candidate.status : 0,
      };
    }
  }
  return null;
}

export function isMailMCPDiscoveryFailure(error: unknown): boolean {
  return errorDetails(error)?.code === "discovery_failed";
}

export function mailMCPErrorMessage(error: unknown): string {
  const details = errorDetails(error);
  if (details === null) return "메일 MCP 요청을 처리할 수 없습니다.";
  const mapped = MAIL_MCP_ERROR_LABELS[details.code];
  if (mapped !== undefined) return mapped;
  if (details.status === 401) return "로그인이 필요합니다. 다시 로그인해 주세요.";
  if (details.status === 403) return "이 작업을 수행할 권한이 없습니다.";
  if (details.status === 404) return "요청한 메일 MCP 통합을 찾을 수 없습니다.";
  if (details.status === 409) return "같은 이름의 MCP 통합이 이미 있습니다.";
  if (details.status === 422) return "입력값을 확인해 주세요.";
  if (details.status === 503) {
    return "메일 MCP 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.";
  }
  return "메일 MCP 요청을 처리할 수 없습니다.";
}
