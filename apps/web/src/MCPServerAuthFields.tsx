import { AUTH_TYPE_LABELS } from "./integrations";
import type { IntegrationItem, MCPServerAuthType } from "./integrations";

export type MCPServerAuthForm = {
  authType: MCPServerAuthType;
  authHeader: string;
  authQueryParam: string;
  oauth2TokenUrl: string;
  oauth2ClientId: string;
  oauth2Scope: string;
};

export function emptyAuthForm(authType: MCPServerAuthType = "none"): MCPServerAuthForm {
  return {
    authType,
    authHeader: "",
    authQueryParam: "",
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
    oauth2TokenUrl: item.oauth2_token_url ?? "",
    oauth2ClientId: item.oauth2_client_id ?? "",
    oauth2Scope: item.oauth2_scope ?? "",
  };
}

type MCPServerAuthFieldsProps = {
  idPrefix: string;
  value: MCPServerAuthForm;
  onChange: (next: MCPServerAuthForm) => void;
  secret: string;
  onSecretChange: (value: string) => void;
  secretLabel: string;
  secretRequired: boolean;
  secretPlaceholder: string;
  hasStoredSecret?: boolean;
  clearSecret?: boolean;
  onClearSecretChange?: (value: boolean) => void;
};

const AUTH_OPTIONS: MCPServerAuthType[] = ["none", "bearer", "header", "query", "oauth2"];

export function MCPServerAuthFields({
  idPrefix,
  value,
  onChange,
  secret,
  onSecretChange,
  secretLabel,
  secretRequired,
  secretPlaceholder,
  hasStoredSecret = false,
  clearSecret = false,
  onClearSecretChange,
}: MCPServerAuthFieldsProps) {
  function patch(next: Partial<MCPServerAuthForm>) {
    onChange({ ...value, ...next });
  }

  const needsSecret = value.authType !== "none";
  return (
    <fieldset className="provider-cap-fieldset">
      <legend>MCP HTTP 인증</legend>
      <div className="provider-form-row">
        <label htmlFor={`${idPrefix}-auth-type`}>인증 방식</label>
        <select
          id={`${idPrefix}-auth-type`}
          value={value.authType}
          onChange={(event) => patch({ authType: event.target.value as MCPServerAuthType })}
        >
          {AUTH_OPTIONS.map((option) => (
            <option key={option} value={option}>
              {AUTH_TYPE_LABELS[option]}
            </option>
          ))}
        </select>
      </div>
      {value.authType === "header" && (
        <div className="provider-form-row">
          <label htmlFor={`${idPrefix}-auth-header`}>Header 이름</label>
          <input
            id={`${idPrefix}-auth-header`}
            value={value.authHeader}
            onChange={(event) => patch({ authHeader: event.target.value })}
            placeholder="X-API-Key"
            required
            maxLength={128}
          />
        </div>
      )}
      {value.authType === "query" && (
        <div className="provider-form-row">
          <label htmlFor={`${idPrefix}-auth-query`}>쿼리 파라미터 이름</label>
          <input
            id={`${idPrefix}-auth-query`}
            value={value.authQueryParam}
            onChange={(event) => patch({ authQueryParam: event.target.value })}
            placeholder="api_key"
            required
            maxLength={128}
          />
        </div>
      )}
      {value.authType === "oauth2" && (
        <>
          <div className="provider-form-row">
            <label htmlFor={`${idPrefix}-oauth2-token-url`}>OAuth2 토큰 URL</label>
            <input
              id={`${idPrefix}-oauth2-token-url`}
              type="url"
              value={value.oauth2TokenUrl}
              onChange={(event) => patch({ oauth2TokenUrl: event.target.value })}
              placeholder="https://auth.example.test/oauth/token"
              required
              maxLength={2048}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor={`${idPrefix}-oauth2-client-id`}>OAuth2 Client ID</label>
            <input
              id={`${idPrefix}-oauth2-client-id`}
              value={value.oauth2ClientId}
              onChange={(event) => patch({ oauth2ClientId: event.target.value })}
              required
              maxLength={255}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor={`${idPrefix}-oauth2-scope`}>OAuth2 Scope (선택)</label>
            <input
              id={`${idPrefix}-oauth2-scope`}
              value={value.oauth2Scope}
              onChange={(event) => patch({ oauth2Scope: event.target.value })}
              placeholder="mcp.read"
              maxLength={512}
            />
          </div>
        </>
      )}
      {needsSecret && (
        <div className="provider-form-row">
          <label htmlFor={`${idPrefix}-secret`}>{secretLabel}</label>
          <input
            id={`${idPrefix}-secret`}
            type="password"
            autoComplete="off"
            value={secret}
            onChange={(event) => onSecretChange(event.target.value)}
            placeholder={secretPlaceholder}
            required={secretRequired && (!hasStoredSecret || clearSecret)}
            maxLength={4096}
          />
        </div>
      )}
      {hasStoredSecret && onClearSecretChange && (
        <label className="integration-toggle">
          <input
            type="checkbox"
            checked={clearSecret}
            onChange={(event) => onClearSecretChange(event.target.checked)}
          />
          저장된 비밀값 삭제
        </label>
      )}
      <p className="provider-meta">
        비밀값은 서버에 암호화 저장되며 저장 후 다시 표시하지 않습니다. OAuth2는 Client Credentials
        방식으로 토큰을 발급받아 Bearer로 전송합니다.
      </p>
    </fieldset>
  );
}
