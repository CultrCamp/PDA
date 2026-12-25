import { useState } from "react";
import type { ReactNode } from "react";
import { IntegrationEditForm } from "./IntegrationEditForm";
import {
  KIND_LABELS,
  authSummary,
  effectLabel,
  failureMessage,
  summarizeToolEffects,
  transportSummary,
} from "./integrations";
import type {
  IntegrationItem,
  IntegrationToolItem,
  IntegrationUpdatePatch,
  OAuthAuthorization,
  WidgetSpecItem,
} from "./integrations";
import { integrationApiFetch } from "./integrationsApi";
import { useIntegrationResource } from "./useIntegrationResource";
import { Button } from "./ui/primitives";

type IntegrationCardProps = {
  item: IntegrationItem;
  busy: boolean;
  onUpdate: (id: string, patch: IntegrationUpdatePatch) => Promise<IntegrationItem>;
  onDelete: (item: IntegrationItem) => Promise<void>;
};

type ResourcePanelProps = {
  label: string;
  title: string;
  statusText: string;
  loading: boolean;
  error: string;
  children: ReactNode;
};

function ResourcePanel({ label, title, statusText, loading, error, children }: ResourcePanelProps) {
  return (
    <section className="integration-panel" aria-label={label}>
      <h4>{title}</h4>
      {loading ? (
        <p role="status">{statusText}</p>
      ) : error ? (
        <p className="notice" role="alert">{error}</p>
      ) : (
        children
      )}
    </section>
  );
}

export function IntegrationCard({ item, busy, onUpdate, onDelete }: IntegrationCardProps) {
  const bundled = item.source === "bundled";
  const [editing, setEditing] = useState(false);
  const [oauthBusy, setOAuthBusy] = useState(false);
  const [oauthError, setOAuthError] = useState("");
  const [pendingEnabled, setPendingEnabled] = useState<boolean | null>(null);
  const [pendingWidgetEnabled, setPendingWidgetEnabled] = useState<boolean | null>(null);
  const enabledChecked = pendingEnabled ?? item.enabled;
  const widgetChecked = pendingWidgetEnabled ?? item.widget_enabled;

  const toolsResource = useIntegrationResource<IntegrationToolItem>(
    item.id,
    "tools",
    "도구 목록을 불러올 수 없습니다.",
    item.updated_at,
  );
  const widgetsResource = useIntegrationResource<WidgetSpecItem>(
    item.id,
    "widgets",
    "위젯 목록을 불러올 수 없습니다.",
    item.widget_enabled ? item.updated_at : undefined,
  );

  async function toggleEnabled(next: boolean) {
    setPendingEnabled(next);
    try {
      await onUpdate(item.id, { enabled: next });
    } catch {
      // 상위에서 오류를 표시한다.
    } finally {
      setPendingEnabled(null);
    }
  }

  async function toggleWidgetEnabled(next: boolean) {
    setPendingWidgetEnabled(next);
    try {
      await onUpdate(item.id, { widget_enabled: next });
    } catch {
      // 상위에서 오류를 표시한다.
    } finally {
      setPendingWidgetEnabled(null);
    }
  }

  async function startOAuth() {
    setOAuthBusy(true);
    setOAuthError("");
    try {
      const result = await integrationApiFetch<OAuthAuthorization>(
        `/${item.id}/oauth/authorize`,
        { method: "POST" },
      );
      window.location.assign(result.authorization_url);
    } catch (failure) {
      setOAuthError(failureMessage(failure, "OAuth2 인증을 시작할 수 없습니다."));
      setOAuthBusy(false);
    }
  }

  const tools = toolsResource.items;
  const widgets = widgetsResource.items;
  const oauthAuthorizationCode =
    item.kind === "mcp_http" &&
    item.auth_type === "oauth2" &&
    item.oauth2_flow === "authorization_code";

  return (
    <li
      className="provider-card integration-card"
      data-integration-id={item.id}
      data-kind={item.kind}
      data-source={item.source}
    >
      <div className="provider-card-header">
        <strong>{item.label}</strong>
        <div className="provider-badges">
          <span className="badge">{bundled ? "번들" : "사용자"}</span>
          <span className="badge">{KIND_LABELS[item.kind]}</span>
          <span className="badge">{item.enabled ? "활성" : "비활성"}</span>
          <span className="badge">{item.widget_enabled ? "위젯 ON" : "위젯 OFF"}</span>
        </div>
      </div>
      <p className="provider-meta">전송: {transportSummary(item)}</p>
      {item.kind === "mcp_stdio" && (
        <>
          {item.args.length > 0 && <p className="provider-meta">인수: {item.args.join(" ")}</p>}
          <p className="provider-meta">작업 디렉터리: {item.cwd ?? "서버 기본"}</p>
        </>
      )}
      {item.kind === "mcp_http" && <p className="provider-meta">인증: {authSummary(item)}</p>}
      {item.kind === "mcp_http" && item.auth_type === "oauth2" && item.oauth2_token_url && (
        <p className="provider-meta">OAuth2 토큰 URL: {item.oauth2_token_url}</p>
      )}
      {oauthAuthorizationCode && item.oauth2_authorization_url && (
        <p className="provider-meta">OAuth2 인증 URL: {item.oauth2_authorization_url}</p>
      )}
      <p className="provider-meta">
        비밀값: {item.has_secret ? "저장됨 (write-only)" : "미설정"}
      </p>
      {tools !== null && !toolsResource.error && (
        <p className="provider-meta">권한: {summarizeToolEffects(tools)}</p>
      )}
      {bundled && (
        <p className="provider-meta" role="note">
          번들 MCP는 기본 제공됩니다. 활성 상태만 전환할 수 있습니다.
        </p>
      )}
      {oauthError && <p className="notice" role="alert">{oauthError}</p>}

      <div className="provider-actions">
        <label className="integration-toggle">
          <input
            type="checkbox"
            checked={enabledChecked}
            disabled={busy}
            onChange={(event) => void toggleEnabled(event.target.checked)}
          />
          활성
        </label>
        {!bundled && (
          <label
            className="integration-toggle"
            title={!item.enabled ? "MCP를 활성화한 뒤 위젯 capability를 변경할 수 있습니다." : undefined}
          >
            <input
              type="checkbox"
              checked={widgetChecked}
              disabled={busy || !item.enabled}
              onChange={(event) => void toggleWidgetEnabled(event.target.checked)}
            />
            위젯 capability
          </label>
        )}
        {!bundled && oauthAuthorizationCode && (
          <Button type="button" size="sm" disabled={busy || oauthBusy} onClick={() => void startOAuth()}>
            {oauthBusy ? "인증 시작 중" : "OAuth2 인증 시작"}
          </Button>
        )}
        <Button type="button" size="sm" disabled={busy} onClick={toolsResource.toggle}>
          {toolsResource.open ? "도구 숨기기" : "도구 보기"}
        </Button>
        {!bundled && (
          <Button type="button" size="sm" disabled={busy} onClick={widgetsResource.toggle}>
            {widgetsResource.open ? "위젯 숨기기" : "위젯 보기"}
          </Button>
        )}
        {!bundled && (
          <Button
            type="button"
            size="sm"
            disabled={busy}
            onClick={() => setEditing((current) => !current)}
          >
            {editing ? "편집 닫기" : "편집"}
          </Button>
        )}
        {!bundled && (
          <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => void onDelete(item)}>
            삭제
          </Button>
        )}
      </div>

      {toolsResource.open && (
        <ResourcePanel
          label={`${item.label} 도구 목록`}
          title="발견된 도구"
          statusText="도구 목록을 불러오는 중입니다."
          loading={toolsResource.loading}
          error={toolsResource.error}
        >
          {!tools || tools.length === 0 ? (
            <p className="provider-meta">
              발견된 도구가 없습니다.{" "}
              {item.enabled
                ? "서버 연결과 allowlist를 확인해 주세요."
                : "활성화하면 도구를 발견합니다."}
            </p>
          ) : (
            <ul className="integration-list">
              {tools.map((tool) => (
                <li key={tool.name}>
                  <strong>{tool.name}</strong>
                  <span className="badge">{effectLabel(tool.effect)}</span>
                  {!tool.enabled && <span className="badge">비활성</span>}
                  {tool.description && <p className="provider-meta">{tool.description}</p>}
                </li>
              ))}
            </ul>
          )}
        </ResourcePanel>
      )}

      {widgetsResource.open && (
        <ResourcePanel
          label={`${item.label} 위젯 목록`}
          title="자동 반영된 위젯 템플릿·가이드라인"
          statusText="위젯 목록을 불러오는 중입니다."
          loading={widgetsResource.loading}
          error={widgetsResource.error}
        >
          {!item.enabled ? (
            <p className="provider-meta">
              비활성 상태입니다. 활성화하면 위젯 템플릿·가이드라인을 발견해 반영합니다.
            </p>
          ) : !item.widget_enabled ? (
            <p className="provider-meta">
              위젯 capability가 꺼져 있습니다. 켜면 템플릿·가이드라인을 자동으로 발견해 반영합니다.
            </p>
          ) : !widgets || widgets.length === 0 ? (
            <p className="provider-meta">발견된 위젯이 없습니다.</p>
          ) : (
            <ul className="integration-list">
              {widgets.map((widget) => (
                <li key={widget.widget_id}>
                  <strong>{widget.widget_id}</strong>
                  <span className="badge">
                    {widget.mode === "template" ? "템플릿" : "가이드라인"}
                  </span>
                  <span className="badge">
                    {widget.placement === "screen" ? "화면" : "인라인"}
                  </span>
                  <span className="badge">v{widget.version}</span>
                  {!widget.enabled && <span className="badge">비활성</span>}
                  {widget.template && <pre className="integration-code">{widget.template}</pre>}
                  {widget.guideline && (
                    <pre className="integration-code">{widget.guideline}</pre>
                  )}
                  {Object.keys(widget.params_schema).length > 0 && (
                    <pre className="integration-code">
                      {JSON.stringify(widget.params_schema, null, 2)}
                    </pre>
                  )}
                </li>
              ))}
            </ul>
          )}
        </ResourcePanel>
      )}

      {editing && (
        <IntegrationEditForm
          item={item}
          busy={busy}
          onSave={async (patch) => {
            await onUpdate(item.id, patch);
            setEditing(false);
          }}
        />
      )}
    </li>
  );
}
