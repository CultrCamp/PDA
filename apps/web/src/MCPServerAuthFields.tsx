import { useI18n } from "./i18n/store.ts";
import { AUTH_TYPE_LABELS, OAUTH2_FLOW_LABELS } from "./integrations";
import type { MCPServerAuthForm, MCPServerAuthType, OAuth2Flow } from "./integrations";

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
const FLOW_OPTIONS: OAuth2Flow[] = ["client_credentials", "authorization_code"];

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
  const { t } = useI18n();
  function patch(next: Partial<MCPServerAuthForm>) {
    onChange({ ...value, ...next });
  }

  const needsSecret = value.authType !== "none";
  return (
    <details className="provider-auth-accordion">
      <summary>
        <span className="provider-auth-summary-label">
          <span className="provider-auth-chevron" aria-hidden="true" />
          {t("integrations.auth.summary")}
        </span>
        <span className="provider-meta">{AUTH_TYPE_LABELS[value.authType]}</span>
      </summary>
      <div className="provider-auth-body">
        <div className="provider-form-row">
          <label htmlFor={`${idPrefix}-auth-type`}>{t("integrations.auth.method")}</label>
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
            <label htmlFor={`${idPrefix}-auth-header`}>{t("integrations.auth.headerName")}</label>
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
            <label htmlFor={`${idPrefix}-auth-query`}>{t("integrations.auth.queryParamName")}</label>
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
              <label htmlFor={`${idPrefix}-oauth2-flow`}>{t("integrations.auth.flow")}</label>
              <select
                id={`${idPrefix}-oauth2-flow`}
                value={value.oauth2Flow}
                onChange={(event) => patch({ oauth2Flow: event.target.value as OAuth2Flow })}
              >
                {FLOW_OPTIONS.map((flow) => (
                  <option key={flow} value={flow}>
                    {OAUTH2_FLOW_LABELS[flow]}
                  </option>
                ))}
              </select>
            </div>
            {value.oauth2Flow === "authorization_code" && (
              <div className="provider-form-row">
                <label htmlFor={`${idPrefix}-oauth2-authorization-url`}>{t("integrations.auth.authorizationUrl")}</label>
                <input
                  id={`${idPrefix}-oauth2-authorization-url`}
                  type="url"
                  value={value.oauth2AuthorizationUrl}
                  onChange={(event) => patch({ oauth2AuthorizationUrl: event.target.value })}
                  placeholder="https://auth.example.test/oauth/authorize"
                  maxLength={2048}
                />
              </div>
            )}
            <div className="provider-form-row">
              <label htmlFor={`${idPrefix}-oauth2-token-url`}>{t("integrations.auth.tokenUrl")}</label>
              <input
                id={`${idPrefix}-oauth2-token-url`}
                type="url"
                value={value.oauth2TokenUrl}
                onChange={(event) => patch({ oauth2TokenUrl: event.target.value })}
                placeholder="https://auth.example.test/oauth/token"
                maxLength={2048}
              />
            </div>
            <div className="provider-form-row">
              <label htmlFor={`${idPrefix}-oauth2-client-id`}>{t("integrations.auth.clientId")}</label>
              <input
                id={`${idPrefix}-oauth2-client-id`}
                value={value.oauth2ClientId}
                onChange={(event) => patch({ oauth2ClientId: event.target.value })}
                maxLength={2048}
              />
            </div>
            <div className="provider-form-row">
              <label htmlFor={`${idPrefix}-oauth2-scope`}>{t("integrations.auth.scope")}</label>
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
            {t("integrations.auth.clearStoredSecret")}
          </label>
        )}
        <p className="provider-meta">
          {t(
            value.authType === "oauth2"
              ? "integrations.auth.noteOAuth2"
              : "integrations.auth.note",
          )}
        </p>
      </div>
    </details>
  );
}
