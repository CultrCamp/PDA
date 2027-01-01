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
  smtp_imap: "SMTP+IMAP",
  smtp: "SMTP만",
  imap: "IMAP만",
};

export const DEFAULT_SMTP_PORT = 587;
export const DEFAULT_IMAP_PORT = 993;

export const MAIL_ERROR_LABELS: Record<string, string> = {
  mail_account_label_conflict: "같은 이름의 메일 계정이 이미 있습니다.",
  not_found: "요청한 메일 계정을 찾을 수 없습니다.",
  storage_unavailable: "메일 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.",
  invalid_request: "입력값을 확인해 주세요.",
  auth_required: "로그인이 필요합니다. 다시 로그인해 주세요.",
  origin_denied: "이 페이지에서 요청을 보낼 수 없습니다.",
  step_up_required: "본인 확인이 필요합니다. Passkey로 다시 확인해 주세요.",
  mail_policy_read_not_allowed: "이 계정은 읽기가 꺼져 있어 조회·검색·읽음 처리를 할 수 없습니다.",
  mail_policy_write_not_allowed: "이 계정은 쓰기가 꺼져 있어 발송할 수 없습니다.",
  mail_policy_operation_not_allowed: "이 작업은 메일 정책상 허용되지 않습니다.",
  mail_account_mode_not_supported: "계정 모드에서 지원하지 않는 작업입니다.",
  mail_account_disabled: "비활성화된 메일 계정입니다.",
  mail_recipient_not_allowed: "수신자가 메일 화이트리스트에 없어 발송할 수 없습니다.",
  mail_allowlist_empty: "수신자 화이트리스트가 비어 있어 발송할 수 없습니다.",
  mail_credentials_missing: "메일 자격 증명이 저장되지 않았습니다. 사용자 이름과 비밀번호를 입력해 주세요.",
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
  if (raw.trim() === "") return "포트를 입력해 주세요.";
  return parsePort(raw) === null ? "포트는 1~65535 범위의 정수여야 합니다." : null;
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
    errors.label = "이름을 입력해 주세요.";
  } else if (label.length > 64) {
    errors.label = "이름은 64자 이하로 입력해 주세요.";
  }
  if (modeIncludesSmtp(form.mode)) {
    if (form.smtpHost.trim() === "") {
      errors.smtpHost = "호스트를 입력해 주세요.";
    }
    const smtpPortError = portError(form.smtpPort);
    if (smtpPortError !== null) errors.smtpPort = smtpPortError;
  }
  if (modeIncludesImap(form.mode)) {
    if (form.imapHost.trim() === "") {
      errors.imapHost = "호스트를 입력해 주세요.";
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
  if (details === null) return "메일 요청을 처리할 수 없습니다.";
  const mapped = MAIL_ERROR_LABELS[details.code];
  if (mapped !== undefined) return mapped;
  if (details.status === 401) return "로그인이 필요합니다. 다시 로그인해 주세요.";
  if (details.status === 403) return "이 작업을 수행할 권한이 없습니다.";
  if (details.status === 404) return "요청한 메일 계정을 찾을 수 없습니다.";
  if (details.status === 409) return "같은 이름의 메일 계정이 이미 있습니다.";
  if (details.status === 422) return "입력값을 확인해 주세요.";
  if (details.status === 503) return "메일 저장소에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.";
  return "메일 요청을 처리할 수 없습니다.";
}

export function classifyMailLoadFailure(error: unknown, hasData: boolean): MailLoadState {
  const details = errorDetails(error);
  if (details !== null) {
    if (details.status === 401 || details.status === 403) return "denied";
    if (details.status === 503) return "degraded";
  }
  return hasData ? "stale" : "error";
}
