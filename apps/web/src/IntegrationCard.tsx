import { useState } from "react";
import type { FormEvent, ReactNode } from "react";
import {
  authFormFromIntegration,
  emptyAuthForm,
  MCPServerAuthFields,
} from "./MCPServerAuthFields";
import type { MCPServerAuthForm } from "./MCPServerAuthFields";
import {
  KIND_LABELS,
  authSummary,
  effectLabel,
  formatArgsInput,
  parseArgsInput,
  summarizeToolEffects,
  transportSummary,
} from "./integrations";
import type {
  IntegrationItem,
  IntegrationToolItem,
  IntegrationUpdatePatch,
  WidgetSpecItem,
} from "./integrations";
import { useIntegrationResource } from "./useIntegrationResource";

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
  const [editLabel, setEditLabel] = useState(item.label);
  const [editEndpoint, setEditEndpoint] = useState(item.endpoint ?? "");
  const [editCommand, setEditCommand] = useState(item.command ?? "");
  const [editArgs, setEditArgs] = useState(formatArgsInput(item.args));
  const [editCwd, setEditCwd] = useState(item.cwd ?? "");
  const [editAuth, setEditAuth] = useState<MCPServerAuthForm>(() => emptyAuthForm());
  const [editSecret, setEditSecret] = useState("");
  const [editClearSecret, setEditClearSecret] = useState(false);
  const [editEnabled, setEditEnabled] = useState(item.enabled);
  const [editWidgetEnabled, setEditWidgetEnabled] = useState(item.widget_enabled);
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

  function openEdit() {
    setEditLabel(item.label);
    setEditEndpoint(item.endpoint ?? "");
    setEditCommand(item.command ?? "");
    setEditArgs(formatArgsInput(item.args));
    setEditCwd(item.cwd ?? "");
    setEditAuth(authFormFromIntegration(item));
    setEditSecret("");
    setEditClearSecret(false);
    setEditEnabled(item.enabled);
    setEditWidgetEnabled(item.widget_enabled);
    setEditing(true);
  }

  async function saveEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const patch: IntegrationUpdatePatch = {
      label: editLabel.trim(),
      enabled: editEnabled,
      widget_enabled: editWidgetEnabled,
    };
    if (item.kind === "mcp_http") {
      patch.endpoint = editEndpoint.trim();
      patch.auth_type = editAuth.authType;
      if (editAuth.authType === "header") patch.auth_header = editAuth.authHeader.trim();
      if (editAuth.authType === "query") patch.auth_query_param = editAuth.authQueryParam.trim();
      if (editAuth.authType === "oauth2") {
        patch.oauth2_token_url = editAuth.oauth2TokenUrl.trim();
        patch.oauth2_client_id = editAuth.oauth2ClientId.trim();
        patch.oauth2_scope = editAuth.oauth2Scope.trim();
      }
      const secret = editSecret.trim();
      if (secret) patch.secret = secret;
      else if (editClearSecret) patch.clear_secret = true;
    }
    if (item.kind === "mcp_stdio") {
      patch.command = editCommand.trim();
      patch.args = parseArgsInput(editArgs);
      const cwd = editCwd.trim();
      if (cwd) patch.cwd = cwd;
    }
    try {
      await onUpdate(item.id, patch);
      setEditing(false);
    } catch {
      // 상위에서 오류를 표시한다.
    }
  }

  const tools = toolsResource.items;
  const widgets = widgetsResource.items;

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
      <p className="provider-meta">
        비밀값: {item.secret_ref ? "저장됨 (write-only)" : "미설정"}
      </p>
      {tools !== null && !toolsResource.error && (
        <p className="provider-meta">권한: {summarizeToolEffects(tools)}</p>
      )}
      {bundled && (
        <p className="provider-meta" role="note">
          번들 MCP는 기본 제공됩니다. 활성 상태만 전환할 수 있습니다.
        </p>
      )}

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
        <button type="button" disabled={busy} onClick={toolsResource.toggle}>
          {toolsResource.open ? "도구 숨기기" : "도구 보기"}
        </button>
        {!bundled && (
          <button type="button" disabled={busy} onClick={widgetsResource.toggle}>
            {widgetsResource.open ? "위젯 숨기기" : "위젯 보기"}
          </button>
        )}
        {!bundled && (
          <button
            type="button"
            disabled={busy}
            onClick={() => (editing ? setEditing(false) : openEdit())}
          >
            {editing ? "편집 닫기" : "편집"}
          </button>
        )}
        {!bundled && (
          <button type="button" disabled={busy} onClick={() => void onDelete(item)}>
            삭제
          </button>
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
        <form className="provider-edit-form" onSubmit={(event) => void saveEdit(event)}>
          <div className="provider-form-row">
            <label htmlFor={`integration-edit-label-${item.id}`}>이름</label>
            <input
              id={`integration-edit-label-${item.id}`}
              value={editLabel}
              onChange={(event) => setEditLabel(event.target.value)}
              required
              maxLength={64}
            />
          </div>
          {item.kind === "mcp_http" && (
            <>
              <div className="provider-form-row">
                <label htmlFor={`integration-edit-endpoint-${item.id}`}>Endpoint URL</label>
                <input
                  id={`integration-edit-endpoint-${item.id}`}
                  type="url"
                  value={editEndpoint}
                  onChange={(event) => setEditEndpoint(event.target.value)}
                  required
                  maxLength={2048}
                />
              </div>
              <MCPServerAuthFields
                idPrefix={`integration-edit-${item.id}`}
                value={editAuth}
                onChange={setEditAuth}
                secret={editSecret}
                onSecretChange={setEditSecret}
                secretLabel="새 비밀값 (비워두면 기존 유지)"
                secretRequired={false}
                secretPlaceholder="키 회전 시에만 입력"
                hasStoredSecret={item.secret_ref !== null}
                clearSecret={editClearSecret}
                onClearSecretChange={setEditClearSecret}
              />
            </>
          )}
          {item.kind === "mcp_stdio" && (
            <>
              <div className="provider-form-row">
                <label htmlFor={`integration-edit-command-${item.id}`}>실행 명령</label>
                <input
                  id={`integration-edit-command-${item.id}`}
                  value={editCommand}
                  onChange={(event) => setEditCommand(event.target.value)}
                  required
                  maxLength={255}
                />
              </div>
              <div className="provider-form-row">
                <label htmlFor={`integration-edit-args-${item.id}`}>인수 (한 줄에 하나)</label>
                <textarea
                  id={`integration-edit-args-${item.id}`}
                  value={editArgs}
                  onChange={(event) => setEditArgs(event.target.value)}
                  rows={3}
                />
              </div>
              <div className="provider-form-row">
                <label htmlFor={`integration-edit-cwd-${item.id}`}>
                  작업 디렉터리 (비워두면 기존 유지)
                </label>
                <input
                  id={`integration-edit-cwd-${item.id}`}
                  value={editCwd}
                  onChange={(event) => setEditCwd(event.target.value)}
                  placeholder="/srv/mcp"
                  maxLength={1024}
                />
              </div>
            </>
          )}
          <div className="provider-checkboxes">
            <label>
              <input
                type="checkbox"
                checked={editEnabled}
                onChange={(event) => setEditEnabled(event.target.checked)}
              />
              활성
            </label>
            <label>
              <input
                type="checkbox"
                checked={editWidgetEnabled}
                onChange={(event) => setEditWidgetEnabled(event.target.checked)}
              />
              위젯 capability
            </label>
          </div>
          <div className="provider-actions">
            <button type="submit" disabled={busy}>변경 저장</button>
          </div>
        </form>
      )}
    </li>
  );
}
