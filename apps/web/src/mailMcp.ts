import { subscribeLocale, t } from "./i18n/store.ts";
import { MailRequestError } from "./mailApi.ts";
import type {
  MailMCPCreatePayload,
  MailMCPUpdatePayload,
} from "./mailApi.ts";
import type { IntegrationItem } from "./integrations.ts";

export let MAIL_MCP_DISCOVERY_FAILED_MESSAGE = t(
  "integrations.mailMcp.discoveryFailed",
);

subscribeLocale(() => {
  MAIL_MCP_DISCOVERY_FAILED_MESSAGE = t("integrations.mailMcp.discoveryFailed");
});

export const MAIL_MCP_ERROR_LABELS: Record<string, string> = {
  get integration_label_conflict() {
    return t("integrations.errorCode.integrationLabelConflict");
  },
  get integration_missing() {
    return t("integrations.mailMcp.error.integrationMissing");
  },
  get discovery_failed() {
    return t("integrations.mailMcp.discoveryFailed");
  },
  get mail_mcp_executable_unavailable() {
    return t("integrations.mailMcp.error.executableUnavailable");
  },
  get mail_mcp_config_unavailable() {
    return t("integrations.mailMcp.error.configUnavailable");
  },
  get mail_mcp_managed_fields_immutable() {
    return t("integrations.mailMcp.error.managedFieldsImmutable");
  },
  get not_mail_mcp_integration() {
    return t("integrations.mailMcp.error.notMailMcpIntegration");
  },
  get step_up_required() {
    return t("auth.device.stepUp");
  },
  get reauth_required() {
    return t("auth.device.stepUp");
  },
  get auth_required() {
    return t("integrations.mail.error.authRequired");
  },
  get invalid_request() {
    return t("integrations.errorCode.invalidRequest");
  },
  get storage_unavailable() {
    return t("integrations.mailMcp.error.storageUnavailable");
  },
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
  return {
    total,
    active,
    text: t("integrations.mailMcp.summary", { total, active }),
  };
}

export function suggestMailMCPLabel(existing: IntegrationItem[]): string {
  const taken = new Set(
    existing.map((item) => item.label.trim().toLowerCase()),
  );
  const labelBase = t("integrations.mailMcp.label");
  let index = existing.filter(isMailMCPIntegration).length + 1;
  while (true) {
    const candidate =
      index <= 1 ? labelBase : `${labelBase} ${index}`;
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
    errors.label = t("integrations.mail.validation.labelRequired");
  } else if (label.length > 64) {
    errors.label = t("integrations.mail.validation.labelTooLong");
  }
  if (
    form.scopeMode === "selected" &&
    normalizeAccountIds(form.accountIds).length === 0
  ) {
    errors.accountIds = t("integrations.mailMcp.validation.accountsRequired");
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
  if (details === null) return t("integrations.mailMcp.error.requestFailed");
  const mapped = MAIL_MCP_ERROR_LABELS[details.code];
  if (mapped !== undefined) return mapped;
  if (details.status === 401) return t("integrations.mail.error.authRequired");
  if (details.status === 403) return t("integrations.mail.error.forbidden");
  if (details.status === 404) {
    return t("integrations.mailMcp.error.integrationMissing");
  }
  if (details.status === 409) {
    return t("integrations.errorCode.integrationLabelConflict");
  }
  if (details.status === 422) return t("integrations.errorCode.invalidRequest");
  if (details.status === 503) {
    return t("integrations.mailMcp.error.storageUnavailable");
  }
  return t("integrations.mailMcp.error.requestFailed");
}
