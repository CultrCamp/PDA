import { t } from "./i18n/store.ts";
import { MailRequestError } from "./mailApi.ts";
import type {
  MailAccountCreatePayload,
  MailAccountItem,
  MailAccountMode,
  MailAccountUpdatePayload,
  MailEndpointCreatePayload,
  MailEndpointUpdatePayload,
  MailEndpointView,
} from "./mailApi.ts";

export const MAIL_MODES: readonly MailAccountMode[] = ["smtp_imap", "smtp", "imap"];

export const MAIL_MODE_LABELS: Record<MailAccountMode, string> = {
  get smtp_imap() {
    return t("integrations.mail.mode.smtpImap");
  },
  get smtp() {
    return t("integrations.mail.mode.smtp");
  },
  get imap() {
    return t("integrations.mail.mode.imap");
  },
};

export const DEFAULT_SMTP_PORT = 587;
export const DEFAULT_IMAP_PORT = 993;

export const MAIL_ERROR_LABELS: Record<string, string> = {
  get mail_account_label_conflict() {
    return t("integrations.mail.error.labelConflict");
  },
  get not_found() {
    return t("integrations.mail.error.notFound");
  },
  get storage_unavailable() {
    return t("integrations.mail.error.storageUnavailable");
  },
  get invalid_request() {
    return t("integrations.errorCode.invalidRequest");
  },
  get auth_required() {
    return t("integrations.mail.error.authRequired");
  },
  get origin_denied() {
    return t("integrations.mail.error.originDenied");
  },
  get step_up_required() {
    return t("auth.device.stepUp");
  },
  get mail_policy_read_not_allowed() {
    return t("integrations.mail.error.policyReadNotAllowed");
  },
  get mail_policy_write_not_allowed() {
    return t("integrations.mail.error.policyWriteNotAllowed");
  },
  get mail_policy_operation_not_allowed() {
    return t("integrations.mail.error.policyOperationNotAllowed");
  },
  get mail_account_mode_not_supported() {
    return t("integrations.mail.error.modeNotSupported");
  },
  get mail_account_disabled() {
    return t("integrations.mail.error.accountDisabled");
  },
  get mail_recipient_not_allowed() {
    return t("integrations.mail.error.recipientNotAllowed");
  },
  get mail_allowlist_empty() {
    return t("integrations.mail.error.allowlistEmpty");
  },
  get mail_credentials_missing() {
    return t("integrations.mail.error.credentialsMissing");
  },
};

export type MailAccountFormState = {
  label: string;
  mode: MailAccountMode;
  enabled: boolean;
  read: boolean;
  write: boolean;
  smtpHost: string;
  smtpPort: string;
  smtpTls: boolean;
  smtpUsername: string;
  smtpPassword: string;
  imapHost: string;
  imapPort: string;
  imapTls: boolean;
  imapUsername: string;
  imapPassword: string;
};

export type MailAccountField =
  | "label"
  | "smtpHost"
  | "smtpPort"
  | "imapHost"
  | "imapPort";

export type MailAccountFormErrors = Partial<Record<MailAccountField, string>>;

export type MailLoadState = "error" | "denied" | "stale" | "degraded";

export function modeIncludesSmtp(mode: MailAccountMode): boolean {
  return mode === "smtp_imap" || mode === "smtp";
}

export function modeIncludesImap(mode: MailAccountMode): boolean {
  return mode === "smtp_imap" || mode === "imap";
}

export function createInitialMailAccountForm(
  account?: MailAccountItem,
): MailAccountFormState {
  return {
    label: account?.label ?? "",
    mode: account?.mode ?? "smtp_imap",
    enabled: account?.enabled ?? true,
    read: account?.access.read ?? false,
    write: account?.access.write ?? false,
    smtpHost: account?.smtp.host ?? "",
    smtpPort: String(account?.smtp.port ?? DEFAULT_SMTP_PORT),
    smtpTls: account?.smtp.tls ?? true,
    smtpUsername: "",
    smtpPassword: "",
    imapHost: account?.imap.host ?? "",
    imapPort: String(account?.imap.port ?? DEFAULT_IMAP_PORT),
    imapTls: account?.imap.tls ?? true,
    imapUsername: "",
    imapPassword: "",
  };
}

function parsePort(raw: string): number | null {
  const trimmed = raw.trim();
  if (trimmed === "") return null;
  const value = Number(trimmed);
  if (!Number.isInteger(value) || value < 1 || value > 65535) return null;
  return value;
}

function portError(raw: string): string | null {
  if (raw.trim() === "") return t("integrations.mail.validation.portRequired");
  return parsePort(raw) === null
    ? t("integrations.mail.validation.portRange")
    : null;
}

function trimmedOrUndefined(value: string): string | undefined {
  const trimmed = value.trim();
  return trimmed === "" ? undefined : trimmed;
}

/**
 * Field-level validation shared by create and edit. `isEdit` is accepted so
 * edit-only rules can be added without changing callers.
 */
export function validateMailAccountForm(
  form: MailAccountFormState,
  _isEdit: boolean,
): MailAccountFormErrors {
  const errors: MailAccountFormErrors = {};
  const label = form.label.trim();
  if (label === "") {
    errors.label = t("integrations.mail.validation.labelRequired");
  } else if (label.length > 64) {
    errors.label = t("integrations.mail.validation.labelTooLong");
  }
  if (modeIncludesSmtp(form.mode)) {
    if (form.smtpHost.trim() === "") {
      errors.smtpHost = t("integrations.mail.validation.hostRequired");
    }
    const smtpPortError = portError(form.smtpPort);
    if (smtpPortError !== null) errors.smtpPort = smtpPortError;
  }
  if (modeIncludesImap(form.mode)) {
    if (form.imapHost.trim() === "") {
      errors.imapHost = t("integrations.mail.validation.hostRequired");
    }
    const imapPortError = portError(form.imapPort);
    if (imapPortError !== null) errors.imapPort = imapPortError;
  }
  return errors;
}

function buildEndpointCreate(
  host: string,
  port: string,
  tls: boolean,
  username: string,
  password: string,
  defaultPort: number,
): MailEndpointCreatePayload {
  const payload: MailEndpointCreatePayload = {
    host: host.trim(),
    port: parsePort(port) ?? defaultPort,
    tls,
  };
  const user = trimmedOrUndefined(username);
  if (user !== undefined) payload.username = user;
  if (password !== "") payload.password = password;
  return payload;
}

export function buildMailAccountCreatePayload(
  form: MailAccountFormState,
): MailAccountCreatePayload {
  const payload: MailAccountCreatePayload = {
    label: form.label.trim(),
    mode: form.mode,
    enabled: form.enabled,
    access: { read: form.read, write: form.write },
  };
  if (modeIncludesSmtp(form.mode)) {
    payload.smtp = buildEndpointCreate(
      form.smtpHost,
      form.smtpPort,
      form.smtpTls,
      form.smtpUsername,
      form.smtpPassword,
      DEFAULT_SMTP_PORT,
    );
  }
  if (modeIncludesImap(form.mode)) {
    payload.imap = buildEndpointCreate(
      form.imapHost,
      form.imapPort,
      form.imapTls,
      form.imapUsername,
      form.imapPassword,
      DEFAULT_IMAP_PORT,
    );
  }
  return payload;
}

function buildEndpointUpdate(
  host: string,
  port: string,
  tls: boolean,
  username: string,
  password: string,
  original: MailEndpointView,
): MailEndpointUpdatePayload | undefined {
  const patch: MailEndpointUpdatePayload = {};
  const nextHost = host.trim();
  if (nextHost !== "" && nextHost !== original.host) patch.host = nextHost;
  const nextPort = parsePort(port);
  if (nextPort !== null && nextPort !== original.port) patch.port = nextPort;
  if (tls !== original.tls) patch.tls = tls;
  const nextUsername = trimmedOrUndefined(username);
  if (nextUsername !== undefined) patch.username = nextUsername;
  if (password !== "") patch.password = password;
  return Object.keys(patch).length > 0 ? patch : undefined;
}

export function buildMailAccountUpdatePayload(
  form: MailAccountFormState,
  original: MailAccountItem,
): MailAccountUpdatePayload {
  const payload: MailAccountUpdatePayload = {};
  const label = form.label.trim();
  if (label !== original.label) payload.label = label;
  if (form.mode !== original.mode) payload.mode = form.mode;
  if (form.enabled !== original.enabled) payload.enabled = form.enabled;
  if (form.read !== original.access.read || form.write !== original.access.write) {
    payload.access = { read: form.read, write: form.write };
  }
  if (modeIncludesSmtp(form.mode)) {
    const smtp = buildEndpointUpdate(
      form.smtpHost,
      form.smtpPort,
      form.smtpTls,
      form.smtpUsername,
      form.smtpPassword,
      original.smtp,
    );
    if (smtp !== undefined) payload.smtp = smtp;
  }
  if (modeIncludesImap(form.mode)) {
    const imap = buildEndpointUpdate(
      form.imapHost,
      form.imapPort,
      form.imapTls,
      form.imapUsername,
      form.imapPassword,
      original.imap,
    );
    if (imap !== undefined) payload.imap = imap;
  }
  return payload;
}

function errorDetails(error: unknown): { code: string; status: number } | null {
  if (error instanceof MailRequestError) {
    return { code: error.code, status: error.status };
  }
  if (typeof error === "object" && error !== null) {
    const candidate = error as { code?: unknown; status?: unknown };
    if (typeof candidate.code === "string" && typeof candidate.status === "number") {
      return { code: candidate.code, status: candidate.status };
    }
  }
  return null;
}

export function mailErrorMessage(error: unknown): string {
  const details = errorDetails(error);
  if (details === null) return t("integrations.mail.error.requestFailed");
  const mapped = MAIL_ERROR_LABELS[details.code];
  if (mapped !== undefined) return mapped;
  if (details.status === 401) return t("integrations.mail.error.authRequired");
  if (details.status === 403) return t("integrations.mail.error.forbidden");
  if (details.status === 404) return t("integrations.mail.error.notFound");
  if (details.status === 409) return t("integrations.mail.error.labelConflict");
  if (details.status === 422) return t("integrations.errorCode.invalidRequest");
  if (details.status === 503) {
    return t("integrations.mail.error.storageUnavailable");
  }
  return t("integrations.mail.error.requestFailed");
}

export function classifyMailLoadFailure(error: unknown, hasData: boolean): MailLoadState {
  const details = errorDetails(error);
  if (details !== null) {
    if (details.status === 401 || details.status === 403) return "denied";
    if (details.status === 503) return "degraded";
  }
  return hasData ? "stale" : "error";
}
