import { t } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

export type IntegrationKind = "mcp_stdio" | "mcp_http" | "native";
export type IntegrationSource = "user" | "bundled";
export type MCPServerAuthType = "none" | "bearer" | "oauth2" | "header" | "query";
export type OAuth2Flow = "client_credentials" | "authorization_code";

export type IntegrationItem = {
  id: string;
  owner_id: string;
  label: string;
  kind: IntegrationKind;
  source: IntegrationSource;
  endpoint: string | null;
  command: string | null;
  args: string[];
  cwd: string | null;
  secret_ref: string | null;
  has_secret: boolean;
  auth_type: MCPServerAuthType;
  auth_header: string | null;
  auth_query_param: string | null;
  oauth2_flow: OAuth2Flow;
  oauth2_authorization_url: string | null;
  oauth2_token_url: string | null;
  oauth2_client_id: string | null;
  oauth2_scope: string | null;
  enabled: boolean;
  config_schema: Record<string, unknown>;
  server_fingerprint: string | null;
  created_at: string;
  updated_at: string;
};

export type IntegrationCreatePayload = {
  label: string;
  kind: IntegrationKind;
  endpoint?: string;
  command?: string;
  args: string[];
  cwd?: string;
  auth_type: MCPServerAuthType;
  auth_header?: string;
  auth_query_param?: string;
  oauth2_flow?: OAuth2Flow;
  oauth2_authorization_url?: string;
  oauth2_token_url?: string;
  oauth2_client_id?: string;
  oauth2_scope?: string;
  secret: string | null;
  enabled: boolean;
};

export type IntegrationUpdatePatch = {
  label?: string;
  endpoint?: string;
  command?: string;
  args?: string[];
  cwd?: string;
  auth_type?: MCPServerAuthType;
  auth_header?: string;
  auth_query_param?: string;
  oauth2_flow?: OAuth2Flow;
  oauth2_authorization_url?: string;
  oauth2_token_url?: string;
  oauth2_client_id?: string;
  oauth2_scope?: string;
  secret?: string;
  clear_secret?: boolean;
  enabled?: boolean;
};

export type MCPServerAuthForm = {
  authType: MCPServerAuthType;
  authHeader: string;
  authQueryParam: string;
  oauth2Flow: OAuth2Flow;
  oauth2AuthorizationUrl: string;
  oauth2TokenUrl: string;
  oauth2ClientId: string;
  oauth2Scope: string;
};

export type MCPServerAuthPayload = {
  auth_type: MCPServerAuthType;
  auth_header?: string;
  auth_query_param?: string;
  oauth2_flow?: OAuth2Flow;
  oauth2_authorization_url?: string;
  oauth2_token_url?: string;
  oauth2_client_id?: string;
  oauth2_scope?: string;
};

export type OAuthAuthorization = {
  authorization_url: string;
  redirect_uri: string;
};

export type IntegrationToolItem = {
  integration_id: string;
  name: string;
  description: string;
  schema_hash: string;
  input_schema?: Record<string, unknown> | null;
  output_schema?: Record<string, unknown> | null;
  effect: string;
  enabled: boolean;
};

export type IntegrationPromptArgument = {
  name: string;
  description: string;
  required: boolean;
};

export type IntegrationPromptItem = {
  integration_id: string;
  name: string;
  title: string;
  description: string;
  arguments: IntegrationPromptArgument[];
  enabled: boolean;
};

export type IntegrationResourceItem = {
  integration_id: string;
  uri: string;
  name: string;
  title: string;
  description: string;
  mime_type: string | null;
  enabled: boolean;
};

export type IntegrationResourceTemplateItem = {
  integration_id: string;
  uri_template: string;
  name: string;
  title: string;
  description: string;
  mime_type: string | null;
  enabled: boolean;
};

export type WidgetSpecItem = {
  widget_id: string;
  mode: "template" | "guideline";
  template: string | null;
  guideline: string | null;
  params_schema: Record<string, unknown>;
  version: number;
  template_hash: string;
  enabled: boolean;
  origin?: "mcp" | "neutral";
  tool_name?: string | null;
  schema_fingerprint?: string;
};

export type IntegrationList = { items: IntegrationItem[] };
export type IntegrationToolList = { items: IntegrationToolItem[] };
export type IntegrationPromptList = { items: IntegrationPromptItem[] };
export type IntegrationResourceList = {
  items: IntegrationResourceItem[];
  templates: IntegrationResourceTemplateItem[];
};
export type WidgetList = { items: WidgetSpecItem[] };

export type IntegrationLoadState = "error" | "denied" | "stale" | "degraded";

export const KIND_LABELS: Record<IntegrationKind, string> = {
  get mcp_http() {
    return t("integrations.kind.mcpHttp");
  },
  get mcp_stdio() {
    return t("integrations.kind.mcpStdio");
  },
  get native() {
    return t("integrations.kind.native");
  },
};

export const AUTH_TYPE_LABELS: Record<MCPServerAuthType, string> = {
  get none() {
    return t("integrations.authType.none");
  },
  get bearer() {
    return t("integrations.authType.bearer");
  },
  get header() {
    return t("integrations.authType.header");
  },
  get query() {
    return t("integrations.authType.query");
  },
  get oauth2() {
    return t("integrations.authType.oauth2");
  },
};

export const OAUTH2_FLOW_LABELS: Record<OAuth2Flow, string> = {
  get client_credentials() {
    return t("integrations.oauthFlow.clientCredentials");
  },
  get authorization_code() {
    return t("integrations.oauthFlow.authorizationCode");
  },
};

export const EFFECT_LABELS: Record<string, string> = {
  get server_read() {
    return t("integrations.effect.serverRead");
  },
  get knowledge_read() {
    return t("integrations.effect.knowledgeRead");
  },
  get web_search() {
    return t("integrations.effect.webSearch");
  },
  get weather_read() {
    return t("integrations.effect.weatherRead");
  },
  get server_write() {
    return t("integrations.effect.serverWrite");
  },
  get email_read() {
    return t("integrations.effect.emailRead");
  },
  get email_write() {
    return t("integrations.effect.emailWrite");
  },
  get email_delete() {
    return t("integrations.effect.emailDelete");
  },
  get email_move() {
    return t("integrations.effect.emailMove");
  },
  get payment() {
    return t("integrations.effect.payment");
  },
  get shell() {
    return t("integrations.effect.shell");
  },
  get docker_socket() {
    return t("integrations.effect.dockerSocket");
  },
  get calendar_read() {
    return t("integrations.effect.calendarRead");
  },
  get calendar_write() {
    return t("integrations.effect.calendarWrite");
  },
  get task_read() {
    return t("integrations.effect.taskRead");
  },
  get task_write() {
    return t("integrations.effect.taskWrite");
  },
  get task_delete() {
    return t("integrations.effect.taskDelete");
  },
  get reminder_write() {
    return t("integrations.effect.reminderWrite");
  },
  get document_read() {
    return t("integrations.effect.documentRead");
  },
  get document_write() {
    return t("integrations.effect.documentWrite");
  },
  get smart_home_read() {
    return t("integrations.effect.smartHomeRead");
  },
  get smart_home_write() {
    return t("integrations.effect.smartHomeWrite");
  },
  get message_send() {
    return t("integrations.effect.messageSend");
  },
  get user_mcp() {
    return t("integrations.effect.userMcp");
  },
};

export const INTEGRATION_ERROR_LABELS: Record<string, string> = {
  get integration_missing() {
    return t("integrations.errorCode.integrationMissing");
  },
  get integration_label_conflict() {
    return t("integrations.errorCode.integrationLabelConflict");
  },
  get command_not_allowed() {
    return t("integrations.errorCode.commandNotAllowed");
  },
  get cwd_not_allowed() {
    return t("integrations.errorCode.cwdNotAllowed");
  },
  get endpoint_not_allowed() {
    return t("integrations.errorCode.endpointNotAllowed");
  },
  get auth_not_allowed() {
    return t("integrations.errorCode.authNotAllowed");
  },
  get secret_required() {
    return t("integrations.errorCode.secretRequired");
  },
  get auth_header_required() {
    return t("integrations.errorCode.authHeaderRequired");
  },
  get auth_query_param_required() {
    return t("integrations.errorCode.authQueryParamRequired");
  },
  get oauth2_token_url_required() {
    return t("integrations.errorCode.oauth2TokenUrlRequired");
  },
  get oauth2_token_url_invalid() {
    return t("integrations.errorCode.oauth2TokenUrlInvalid");
  },
  get oauth2_authorization_url_required() {
    return t("integrations.errorCode.oauth2AuthorizationUrlRequired");
  },
  get oauth2_authorization_url_invalid() {
    return t("integrations.errorCode.oauth2AuthorizationUrlInvalid");
  },
  get oauth2_client_id_required() {
    return t("integrations.errorCode.oauth2ClientIdRequired");
  },
  get oauth_discovery_failed() {
    return t("integrations.errorCode.oauthDiscoveryFailed");
  },
  get oauth_registration_failed() {
    return t("integrations.errorCode.oauthRegistrationFailed");
  },
  get oauth_not_configured() {
    return t("integrations.errorCode.oauthNotConfigured");
  },
  get oauth_state_invalid() {
    return t("integrations.errorCode.oauthStateInvalid");
  },
  get oauth_exchange_failed() {
    return t("integrations.errorCode.oauthExchangeFailed");
  },
  get oauth_not_authorized() {
    return t("integrations.errorCode.oauthNotAuthorized");
  },
  get oauth_token_refresh_failed() {
    return t("integrations.errorCode.oauthTokenRefreshFailed");
  },
  get integration_disabled() {
    return t("integrations.errorCode.integrationDisabled");
  },
  get secret_missing() {
    return t("integrations.errorCode.secretMissing");
  },
  get discovery_failed() {
    return t("integrations.errorCode.discoveryFailed");
  },
  get template_invalid() {
    return t("integrations.errorCode.templateInvalid");
  },
  get template_too_large() {
    return t("integrations.errorCode.templateTooLarge");
  },
  get template_required() {
    return t("integrations.errorCode.templateRequired");
  },
  get guideline_required() {
    return t("integrations.errorCode.guidelineRequired");
  },
  get guideline_too_large() {
    return t("integrations.errorCode.guidelineTooLarge");
  },
  get params_schema_invalid() {
    return t("integrations.errorCode.paramsSchemaInvalid");
  },
  get params_schema_too_large() {
    return t("integrations.errorCode.paramsSchemaTooLarge");
  },
  get integration_storage_unavailable() {
    return t("integrations.errorCode.integrationStorageUnavailable");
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
  get invalid_request() {
    return t("integrations.errorCode.invalidRequest");
  },
};

/** Error codes where registration was saved but the verification step failed. */
export const POST_CREATE_FAILURE_CODES: ReadonlySet<string> = new Set([
  "discovery_failed",
]);

export class IntegrationRequestError extends Error {
  readonly code: string;
  readonly status: number;

  constructor(code: string, message: string, status: number) {
    super(message);
    this.name = "IntegrationRequestError";
    this.code = code;
    this.status = status;
  }
}

export function failureMessage(failure: unknown, fallback: string): string {
  return failure instanceof Error ? failure.message : fallback;
}

export function classifyLoadFailure(failure: unknown, hasData: boolean): IntegrationLoadState {
  if (failure instanceof IntegrationRequestError) {
    if (failure.status === 401 || failure.status === 403) return "denied";
    if (failure.status === 503) return "degraded";
  }
  return hasData ? "stale" : "error";
}

export function integrationErrorMessage(
  payload: unknown,
  fallback: string,
): { code: string; message: string } {
  if (!payload || typeof payload !== "object") {
    return { code: "integration_request_failed", message: fallback };
  }
  const body = payload as { code?: unknown; message?: unknown; detail?: unknown };
  const code = typeof body.code === "string" ? body.code : "integration_request_failed";
  const mapped = INTEGRATION_ERROR_LABELS[code];
  const serverMessage =
    typeof body.message === "string" && body.message.trim() !== ""
      ? body.message
      : "";
  const message = mapped ?? (serverMessage || fallback);
  return { code, message };
}

export function effectLabel(effect: string): string {
  return EFFECT_LABELS[effect] ?? effect;
}

export function summarizeToolEffects(tools: readonly IntegrationToolItem[]): string {
  if (tools.length === 0) return t("integrations.tools.none");
  const effects = [...new Set(tools.map((tool) => effectLabel(tool.effect)))];
  return t("integrations.tools.summary", {
    count: tools.length,
    effects: effects.join(", "),
  });
}

export function authSummary(item: IntegrationItem): string {
  const base = AUTH_TYPE_LABELS[item.auth_type] ?? item.auth_type;
  if (item.auth_type === "header") return item.auth_header ? `${base} (${item.auth_header})` : base;
  if (item.auth_type === "query") {
    return item.auth_query_param ? `${base} (${item.auth_query_param})` : base;
  }
  if (item.auth_type === "oauth2") {
    const flow = OAUTH2_FLOW_LABELS[item.oauth2_flow] ?? item.oauth2_flow;
    const withFlow = `${base} (${flow})`;
    return item.oauth2_client_id ? `${withFlow} · ${item.oauth2_client_id}` : withFlow;
  }
  return base;
}

export function emptyAuthForm(authType: MCPServerAuthType = "none"): MCPServerAuthForm {
  return {
    authType,
    authHeader: "",
    authQueryParam: "",
    oauth2Flow: "client_credentials",
    oauth2AuthorizationUrl: "",
    oauth2TokenUrl: "",
    oauth2ClientId: "",
    oauth2Scope: "",
  };
}

export function authFormFromIntegration(item: IntegrationItem): MCPServerAuthForm {
  return {
    authType: item.auth_type,
    authHeader: item.auth_header ?? "",
    authQueryParam: item.auth_query_param ?? "",
    oauth2Flow: item.oauth2_flow,
    oauth2AuthorizationUrl: item.oauth2_authorization_url ?? "",
    oauth2TokenUrl: item.oauth2_token_url ?? "",
    oauth2ClientId: item.oauth2_client_id ?? "",
    oauth2Scope: item.oauth2_scope ?? "",
  };
}

export function authPayloadFromForm(
  form: MCPServerAuthForm,
  kind: IntegrationKind,
): MCPServerAuthPayload {
  if (kind !== "mcp_http") return { auth_type: "none" };
  const payload: MCPServerAuthPayload = { auth_type: form.authType };
  if (form.authType === "header") payload.auth_header = form.authHeader.trim();
  if (form.authType === "query") payload.auth_query_param = form.authQueryParam.trim();
  if (form.authType === "oauth2") {
    payload.oauth2_flow = form.oauth2Flow;
    payload.oauth2_token_url = form.oauth2TokenUrl.trim();
    payload.oauth2_client_id = form.oauth2ClientId.trim();
    payload.oauth2_scope = form.oauth2Scope.trim();
    if (form.oauth2Flow === "authorization_code") {
      payload.oauth2_authorization_url = form.oauth2AuthorizationUrl.trim();
    }
  }
  return payload;
}

export function parseArgsInput(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0);
}

export function formatArgsInput(args: readonly string[]): string {
  return args.join("\n");
}

// Bundled MCP labels are stored by the server as Korean display names. Match
// those stored labels and their English kind aliases so bundled integrations
// can be displayed in the current locale without translating user-defined
// integration names.
const BUNDLED_INTEGRATION_LABEL_KEYS: Record<string, MessageKey> = {
  "\uC2DC\uACC4": "integrations.bundled.clock",
  clock: "integrations.bundled.clock",
  "\uB2EC\uB825": "integrations.bundled.calendar",
  calendar: "integrations.bundled.calendar",
  "\uC77C\uC815": "integrations.bundled.schedule",
  schedule: "integrations.bundled.schedule",
};

export function resolveIntegrationLabel(item: {
  source?: string;
  label: string;
}): string {
  if (item.source !== "bundled") return item.label;
  const trimmed = item.label.trim();
  const key =
    BUNDLED_INTEGRATION_LABEL_KEYS[trimmed] ??
    BUNDLED_INTEGRATION_LABEL_KEYS[trimmed.toLowerCase()];
  return key ? t(key) : item.label;
}

export function transportSummary(item: IntegrationItem): string {
  if (item.kind === "mcp_http") {
    return item.endpoint ?? t("integrations.transport.endpointUnset");
  }
  if (item.kind === "mcp_stdio") {
    return (
      [item.command ?? "", ...item.args].filter(Boolean).join(" ") ||
      t("integrations.transport.commandUnset")
    );
  }
  return t("integrations.transport.nativeAdapter");
}
