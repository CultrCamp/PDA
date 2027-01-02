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
  mcp_http: "MCP · Streamable HTTP",
  mcp_stdio: "MCP · STDIO",
  native: "Native adapter",
};

export const AUTH_TYPE_LABELS: Record<MCPServerAuthType, string> = {
  none: "인증 없음",
  bearer: "Bearer 토큰",
  header: "사용자 Header",
  query: "쿼리 파라미터",
  oauth2: "OAuth2",
};

export const OAUTH2_FLOW_LABELS: Record<OAuth2Flow, string> = {
  client_credentials: "Client Credentials",
  authorization_code: "Authorization Code (PKCE)",
};

export const EFFECT_LABELS: Record<string, string> = {
  server_read: "서버 읽기",
  knowledge_read: "지식 읽기",
  web_search: "웹 검색",
  weather_read: "날씨 읽기",
  server_write: "서버 쓰기",
  email_read: "이메일 읽기",
  email_write: "이메일 쓰기",
  email_delete: "이메일 삭제",
  email_move: "이메일 이동",
  payment: "결제",
  shell: "셸",
  docker_socket: "Docker 소켓",
  calendar_read: "일정 읽기",
  calendar_write: "일정 쓰기",
  task_read: "할 일 읽기",
  task_write: "할 일 쓰기",
  task_delete: "할 일 삭제",
  reminder_write: "리마인더 쓰기",
  document_read: "문서 읽기",
  document_write: "문서 쓰기",
  smart_home_read: "스마트홈 읽기",
  smart_home_write: "스마트홈 쓰기",
  message_send: "메시지 발송",
  user_mcp: "사용자 MCP",
};

export const INTEGRATION_ERROR_LABELS: Record<string, string> = {
  integration_missing: "요청한 MCP 통합을 찾을 수 없습니다.",
  integration_label_conflict: "같은 이름의 MCP 통합이 이미 있습니다.",
  command_not_allowed: "STDIO 실행 명령을 사용할 수 없습니다. 서버 설정을 확인해 주세요.",
  cwd_not_allowed: "STDIO 작업 디렉터리를 사용할 수 없습니다. 서버 설정을 확인해 주세요.",
  endpoint_not_allowed: "MCP 서버 주소를 사용할 수 없습니다. HTTPS 주소인지 확인해 주세요.",
  auth_not_allowed: "MCP HTTP 통합에만 인증을 설정할 수 있습니다.",
  secret_required: "인증 방식에 필요한 비밀값을 입력해 주세요.",
  auth_header_required: "인증 헤더 이름을 확인해 주세요.",
  auth_query_param_required: "인증 쿼리 파라미터 이름을 확인해 주세요.",
  oauth2_token_url_required: "토큰 URL을 입력해 주세요.",
  oauth2_token_url_invalid: "토큰 URL은 HTTPS여야 합니다.",
  oauth2_authorization_url_required: "인증 URL을 입력해 주세요.",
  oauth2_authorization_url_invalid: "인증 URL은 HTTPS여야 합니다.",
  oauth2_client_id_required: "클라이언트 ID를 입력해 주세요.",
  oauth_discovery_failed: "MCP 서버의 OAuth 설정을 자동으로 찾지 못했습니다.",
  oauth_registration_failed: "OAuth 클라이언트를 자동으로 등록하지 못했습니다.",
  oauth_not_configured: "인증 설정이 완료되지 않았습니다.",
  oauth_state_invalid: "인증 상태가 유효하지 않거나 만료되었습니다.",
  oauth_exchange_failed: "토큰 교환에 실패했습니다.",
  oauth_not_authorized: "인증이 필요합니다. 연동 화면에서 인증을 시작해 주세요.",
  oauth_token_refresh_failed: "토큰을 갱신하지 못했습니다. 다시 인증해 주세요.",
  integration_disabled: "비활성화된 MCP 통합입니다.",
  secret_missing: "MCP 인증 비밀이 저장되지 않았습니다. 비밀값을 다시 입력해 주세요.",
  discovery_failed: "MCP 서버에서 도구 목록을 가져오지 못했습니다.",
  template_invalid: "위젯 템플릿 형식이 올바르지 않습니다.",
  template_too_large: "위젯 템플릿이 허용 크기를 초과했습니다.",
  template_required: "위젯 템플릿이 필요합니다.",
  guideline_required: "위젯 가이드라인이 필요합니다.",
  guideline_too_large: "위젯 가이드라인이 허용 크기를 초과했습니다.",
  params_schema_invalid: "위젯 파라미터 스키마가 올바르지 않습니다.",
  params_schema_too_large: "위젯 파라미터 스키마가 허용 크기를 초과했습니다.",
  integration_storage_unavailable: "MCP 통합 저장소에 연결할 수 없습니다.",
  mail_mcp_executable_unavailable:
    "메일 MCP 실행 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  mail_mcp_config_unavailable:
    "메일 MCP 설정 파일을 사용할 수 없습니다. 서버 설치 상태를 확인해 주세요.",
  mail_mcp_managed_fields_immutable:
    "메일 MCP 통합의 실행 설정은 서버가 관리하므로 변경할 수 없습니다.",
  not_mail_mcp_integration: "메일 MCP 통합만 수정할 수 있습니다.",
  invalid_request: "입력값을 확인해 주세요.",
};

/** 등록은 저장됐지만 설정 확인 단계에서 실패할 수 있는 오류 코드. */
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
  const message =
    mapped ??
    (typeof body.message === "string" && body.message ? body.message : fallback);
  return { code, message };
}

export function effectLabel(effect: string): string {
  return EFFECT_LABELS[effect] ?? effect;
}

export function summarizeToolEffects(tools: readonly IntegrationToolItem[]): string {
  if (tools.length === 0) return "도구 없음";
  const effects = [...new Set(tools.map((tool) => effectLabel(tool.effect)))];
  return `${tools.length}개 도구 · ${effects.join(", ")}`;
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

export function transportSummary(item: IntegrationItem): string {
  if (item.kind === "mcp_http") return item.endpoint ?? "(서버 주소 미설정)";
  if (item.kind === "mcp_stdio") {
    return [item.command ?? "", ...item.args].filter(Boolean).join(" ") || "(실행 명령 미설정)";
  }
  return "서버 내장 어댑터";
}
