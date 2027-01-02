import { useState } from "react";
import type { ReactNode } from "react";
import { IntegrationEditForm } from "./IntegrationEditForm";
import { isMailMCPIntegration } from "./mailMcp";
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
  IntegrationPromptItem,
  IntegrationResourceItem,
  IntegrationResourceList,
  IntegrationResourceTemplateItem,
  IntegrationToolItem,
  IntegrationUpdatePatch,
  OAuthAuthorization,
  WidgetSpecItem,
} from "./integrations";
import { integrationApiFetch } from "./integrationsApi";
import {
  useIntegrationResource,
  useIntegrationResourceResponse,
} from "./useIntegrationResource";
import { RefreshIcon } from "./ui/icons";
import { Button } from "./ui/primitives";

type IntegrationCardProps = {
  item: IntegrationItem;
  busy: boolean;
  onUpdate: (id: string, patch: IntegrationUpdatePatch) => Promise<IntegrationItem>;
  onDelete: (item: IntegrationItem) => Promise<void>;
  onRefreshManifest: (item: IntegrationItem) => Promise<void>;
  onEditMailMCP?: (integration: IntegrationItem) => void;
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

export function IntegrationWidgetList({
  widgets,
}: {
  widgets: readonly WidgetSpecItem[];
}) {
  return (
    <ul className="integration-list">
      {widgets.map((widget) => (
        <li key={widget.widget_id}>
          <strong>{widget.widget_id}</strong>
          <span className="badge">{widget.mode === "template" ? "템플릿" : "가이드라인"}</span>
          {widget.origin && (
            <span className="badge">{widget.origin === "neutral" ? "자동 생성" : "MCP 제공"}</span>
          )}
          <span className="badge">v{widget.version}</span>
          {!widget.enabled && <span className="badge">비활성</span>}
        </li>
      ))}
    </ul>
  );
}

export function IntegrationPromptList({
  prompts,
}: {
  prompts: readonly IntegrationPromptItem[];
}) {
  return (
    <ul className="integration-list">
      {prompts.map((prompt) => (
        <li key={prompt.name}>
          <strong>{prompt.name}</strong>
          {prompt.title && <span className="badge">{prompt.title}</span>}
          {!prompt.enabled && <span className="badge">비활성</span>}
          {prompt.description && <p className="provider-meta">{prompt.description}</p>}
          {prompt.arguments.length > 0 && (
            <p className="provider-meta">
              인수:{" "}
              {prompt.arguments
                .map((argument) => `${argument.name}${argument.required ? "*" : ""}`)
                .join(", ")}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

export function IntegrationResourceLists({
  resources,
  templates,
}: {
  resources: readonly IntegrationResourceItem[];
  templates: readonly IntegrationResourceTemplateItem[];
}) {
  return (
    <div>
      {resources.length > 0 && (
        <ul className="integration-list">
          {resources.map((resource) => (
            <li key={resource.uri}>
              <strong>{resource.name}</strong>
              {resource.mime_type && <span className="badge">{resource.mime_type}</span>}
              {!resource.enabled && <span className="badge">비활성</span>}
              <p className="provider-meta">{resource.uri}</p>
              {resource.description && (
                <p className="provider-meta">{resource.description}</p>
              )}
            </li>
          ))}
        </ul>
      )}
      {templates.length > 0 && (
        <>
          <h5>리소스 템플릿</h5>
          <ul className="integration-list">
            {templates.map((template) => (
              <li key={template.uri_template}>
                <strong>{template.name}</strong>
                {template.mime_type && (
                  <span className="badge">{template.mime_type}</span>
                )}
                {!template.enabled && <span className="badge">비활성</span>}
                <p className="provider-meta">{template.uri_template}</p>
                {template.description && (
                  <p className="provider-meta">{template.description}</p>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

export function IntegrationCard({
  item,
  busy,
  onUpdate,
  onDelete,
  onRefreshManifest,
  onEditMailMCP,
}: IntegrationCardProps) {
  const bundled = item.source === "bundled";
  const mailMCP = isMailMCPIntegration(item);
  const [editing, setEditing] = useState(false);
  const [oauthBusy, setOAuthBusy] = useState(false);
  const [oauthError, setOAuthError] = useState("");
  const [manifestBusy, setManifestBusy] = useState(false);
  const [pendingEnabled, setPendingEnabled] = useState<boolean | null>(null);
  const enabledChecked = pendingEnabled ?? item.enabled;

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
    item.updated_at,
  );
  const promptsResource = useIntegrationResource<IntegrationPromptItem>(
    item.id,
    "prompts",
    "프롬프트 목록을 불러올 수 없습니다.",
    item.updated_at,
  );
  const resourcesResource = useIntegrationResourceResponse<IntegrationResourceList>(
    item.id,
    "resources",
    "리소스 목록을 불러올 수 없습니다.",
    item.updated_at,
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

  async function refreshManifest() {
    setManifestBusy(true);
    try {
      await onRefreshManifest(item);
      await Promise.all([
        toolsResource.reload(),
        widgetsResource.reload(),
        promptsResource.reload(),
        resourcesResource.reload(),
      ]);
    } catch {
      // 상위에서 오류를 표시한다.
    } finally {
      setManifestBusy(false);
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
      setOAuthError(failureMessage(failure, "인증을 시작할 수 없습니다."));
      setOAuthBusy(false);
    }
  }

  const tools = toolsResource.items;
  const widgets = widgetsResource.items;
  const prompts = promptsResource.items;
  const resources = resourcesResource.data;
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
        <div className="provider-card-title-row">
          <strong>{item.label}</strong>
          {item.kind !== "native" && (
            <Button
              type="button"
              size="sm"
              className="integration-manifest-refresh"
              disabled={!item.enabled || busy || manifestBusy}
              onClick={() => void refreshManifest()}
              aria-label={`${item.label} 매니페스트 다시 읽기`}
              title="매니페스트 다시 읽기"
              icon={
                <RefreshIcon
                  className={manifestBusy ? "integration-manifest-spin" : undefined}
                />
              }
            />
          )}
        </div>
        <div className="provider-badges">
          <span className="badge">{bundled ? "번들" : "사용자"}</span>
          {mailMCP && <span className="badge">메일 MCP</span>}
          <span className="badge">{KIND_LABELS[item.kind]}</span>
          <span className="badge">{item.enabled ? "활성" : "비활성"}</span>
          {item.enabled && widgets !== null && !widgetsResource.error && (
            <span className="badge">
              {widgets.length > 0 ? `위젯 ${widgets.length}` : "위젯 없음"}
            </span>
          )}
          {item.enabled && prompts !== null && !promptsResource.error && (
            <span className="badge">
              {prompts.length > 0 ? `프롬프트 ${prompts.length}` : "프롬프트 없음"}
            </span>
          )}
          {item.enabled && resources !== null && !resourcesResource.error && (
            <span className="badge">
              {resources.items.length + resources.templates.length > 0
                ? `리소스 ${resources.items.length + resources.templates.length}`
                : "리소스 없음"}
            </span>
          )}
        </div>
      </div>
      <p className="provider-meta">전송: {mailMCP ? "메일 MCP" : transportSummary(item)}</p>
      {item.kind === "mcp_stdio" && !mailMCP && (
        <>
          {item.args.length > 0 && <p className="provider-meta">인수: {item.args.join(" ")}</p>}
          <p className="provider-meta">작업 디렉터리: {item.cwd ?? "서버 기본"}</p>
        </>
      )}
      {item.kind === "mcp_http" && <p className="provider-meta">인증: {authSummary(item)}</p>}
      {item.kind === "mcp_http" && item.auth_type === "oauth2" && item.oauth2_token_url && (
        <p className="provider-meta">토큰 URL: {item.oauth2_token_url}</p>
      )}
      {oauthAuthorizationCode && item.oauth2_authorization_url && (
        <p className="provider-meta">인증 URL: {item.oauth2_authorization_url}</p>
      )}
      <p className="provider-meta">
        비밀값: {item.has_secret ? "저장됨" : "미설정"}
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
        {!bundled && oauthAuthorizationCode && (
          <Button type="button" size="sm" disabled={busy || oauthBusy} onClick={() => void startOAuth()}>
            {oauthBusy ? "인증 시작 중" : "인증 시작"}
          </Button>
        )}
        <Button type="button" size="sm" disabled={busy} onClick={toolsResource.toggle}>
          {toolsResource.open ? "도구 숨기기" : "도구 보기"}
        </Button>
        <Button type="button" size="sm" disabled={busy} onClick={widgetsResource.toggle}>
          {widgetsResource.open ? "위젯 숨기기" : "위젯 보기"}
        </Button>
        <Button type="button" size="sm" disabled={busy} onClick={promptsResource.toggle}>
          {promptsResource.open ? "프롬프트 숨기기" : "프롬프트 보기"}
        </Button>
        <Button type="button" size="sm" disabled={busy} onClick={resourcesResource.toggle}>
          {resourcesResource.open ? "리소스 숨기기" : "리소스 보기"}
        </Button>
        {!bundled && (
          <Button
            type="button"
            size="sm"
            disabled={busy || (mailMCP && !onEditMailMCP)}
            onClick={() => {
              if (mailMCP) {
                onEditMailMCP?.(item);
                return;
              }
              setEditing((current) => !current);
            }}
          >
            {editing && !mailMCP ? "편집 닫기" : "편집"}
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
          title="사용 가능한 도구"
          statusText="도구 목록을 불러오는 중입니다."
          loading={toolsResource.loading}
          error={toolsResource.error}
        >
          {!tools || tools.length === 0 ? (
            <p className="provider-meta">
              사용 가능한 도구가 없습니다.{" "}
              {item.enabled
                ? "서버 연결과 설정을 확인해 주세요."
                : "활성화하면 도구를 사용할 수 있습니다."}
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
          title="사용 가능한 위젯"
          statusText="위젯 목록을 불러오는 중입니다."
          loading={widgetsResource.loading}
          error={widgetsResource.error}
        >
          {!item.enabled ? (
            <p className="provider-meta">
              비활성 상태입니다. 활성화하면 위젯을 사용할 수 있습니다.
            </p>
          ) : !widgets || widgets.length === 0 ? (
            <p className="provider-meta">사용 가능한 위젯이 없습니다.</p>
          ) : (
            <IntegrationWidgetList widgets={widgets} />
          )}
        </ResourcePanel>
      )}

      {promptsResource.open && (
        <ResourcePanel
          label={`${item.label} 프롬프트 목록`}
          title="사용 가능한 프롬프트"
          statusText="프롬프트 목록을 불러오는 중입니다."
          loading={promptsResource.loading}
          error={promptsResource.error}
        >
          {!item.enabled ? (
            <p className="provider-meta">
              비활성 상태입니다. 활성화하면 프롬프트를 사용할 수 있습니다.
            </p>
          ) : !prompts || prompts.length === 0 ? (
            <p className="provider-meta">사용 가능한 프롬프트가 없습니다.</p>
          ) : (
            <IntegrationPromptList prompts={prompts} />
          )}
        </ResourcePanel>
      )}

      {resourcesResource.open && (
        <ResourcePanel
          label={`${item.label} 리소스 목록`}
          title="사용 가능한 리소스"
          statusText="리소스 목록을 불러오는 중입니다."
          loading={resourcesResource.loading}
          error={resourcesResource.error}
        >
          {!item.enabled ? (
            <p className="provider-meta">
              비활성 상태입니다. 활성화하면 리소스를 사용할 수 있습니다.
            </p>
          ) : !resources ||
            (resources.items.length === 0 && resources.templates.length === 0) ? (
            <p className="provider-meta">사용 가능한 리소스가 없습니다.</p>
          ) : (
            <IntegrationResourceLists
              resources={resources.items}
              templates={resources.templates}
            />
          )}
        </ResourcePanel>
      )}

      {editing && !mailMCP && (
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
