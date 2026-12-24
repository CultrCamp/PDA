import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { emptyAuthForm, MCPServerAuthFields } from "./MCPServerAuthFields";
import type { MCPServerAuthForm } from "./MCPServerAuthFields";
import { parseArgsInput } from "./integrations";
import type { IntegrationCreatePayload, IntegrationKind } from "./integrations";
import { useModalFocusTrap } from "./useModalFocusTrap";

type IntegrationCreateDialogProps = {
  error: string;
  busy: boolean;
  onClose: () => void;
  onCreate: (payload: IntegrationCreatePayload) => Promise<void>;
};

export function IntegrationCreateDialog({
  error,
  busy,
  onClose,
  onCreate,
}: IntegrationCreateDialogProps) {
  const dialogRef = useRef<HTMLElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const [label, setLabel] = useState("");
  const [kind, setKind] = useState<IntegrationKind>("mcp_http");
  const [endpoint, setEndpoint] = useState("");
  const [command, setCommand] = useState("");
  const [argsText, setArgsText] = useState("");
  const [cwd, setCwd] = useState("");
  const [auth, setAuth] = useState<MCPServerAuthForm>(() => emptyAuthForm());
  const [secret, setSecret] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [widgetEnabled, setWidgetEnabled] = useState(false);

  useModalFocusTrap(true, dialogRef, closeButtonRef, onClose);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const payload: IntegrationCreatePayload = {
      label: label.trim(),
      kind,
      args: kind === "mcp_stdio" ? parseArgsInput(argsText) : [],
      auth_type: kind === "mcp_http" ? auth.authType : "none",
      secret: kind === "mcp_http" && auth.authType !== "none" ? secret.trim() : null,
      enabled,
      widget_enabled: widgetEnabled,
    };
    if (kind === "mcp_http") {
      payload.endpoint = endpoint.trim();
      if (auth.authType === "header") payload.auth_header = auth.authHeader.trim();
      if (auth.authType === "query") payload.auth_query_param = auth.authQueryParam.trim();
      if (auth.authType === "oauth2") {
        payload.oauth2_token_url = auth.oauth2TokenUrl.trim();
        payload.oauth2_client_id = auth.oauth2ClientId.trim();
        const scope = auth.oauth2Scope.trim();
        if (scope) payload.oauth2_scope = scope;
      }
    }
    if (kind === "mcp_stdio") {
      payload.command = command.trim();
      const workingDirectory = cwd.trim();
      if (workingDirectory) payload.cwd = workingDirectory;
    }
    await onCreate(payload);
  }

  return (
    <div
      className="provider-modal-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        ref={dialogRef}
        className="provider-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="integration-create-title"
      >
        <div className="provider-modal-header">
          <h2 id="integration-create-title">새 MCP 등록</h2>
          <button
            ref={closeButtonRef}
            type="button"
            className="chip"
            onClick={onClose}
            aria-label="새 MCP 등록 닫기"
          >
            닫기
          </button>
        </div>
        {error && <p className="notice" role="alert">{error}</p>}
        <form onSubmit={(event) => void handleSubmit(event)} className="provider-form">
          <div className="provider-form-row">
            <label htmlFor="integration-label">이름</label>
            <input
              id="integration-label"
              value={label}
              onChange={(event) => setLabel(event.target.value)}
              placeholder="monitoring"
              required
              maxLength={64}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor="integration-kind">종류</label>
            <select
              id="integration-kind"
              value={kind}
              onChange={(event) => setKind(event.target.value as IntegrationKind)}
            >
              <option value="mcp_http">MCP · Streamable HTTP</option>
              <option value="mcp_stdio">MCP · STDIO</option>
              <option value="native">Native adapter</option>
            </select>
          </div>
          {kind === "mcp_http" && (
            <>
              <div className="provider-form-row">
                <label htmlFor="integration-endpoint">Endpoint URL</label>
                <input
                  id="integration-endpoint"
                  type="url"
                  value={endpoint}
                  onChange={(event) => setEndpoint(event.target.value)}
                  placeholder="https://mcp.example.test/mcp"
                  required
                  maxLength={2048}
                />
              </div>
              <MCPServerAuthFields
                idPrefix="integration"
                value={auth}
                onChange={setAuth}
                secret={secret}
                onSecretChange={setSecret}
                secretLabel="비밀값 (토큰·비밀번호)"
                secretRequired
                secretPlaceholder="서버 암호화 저장 (저장 후 표시되지 않음)"
              />
            </>
          )}
          {kind === "mcp_stdio" && (
            <>
              <div className="provider-form-row">
                <label htmlFor="integration-command">실행 명령</label>
                <input
                  id="integration-command"
                  value={command}
                  onChange={(event) => setCommand(event.target.value)}
                  placeholder="python"
                  required
                  maxLength={255}
                />
              </div>
              <div className="provider-form-row">
                <label htmlFor="integration-args">인수 (한 줄에 하나)</label>
                <textarea
                  id="integration-args"
                  value={argsText}
                  onChange={(event) => setArgsText(event.target.value)}
                  rows={3}
                  placeholder={"-m\nmcp_server"}
                />
              </div>
              <div className="provider-form-row">
                <label htmlFor="integration-cwd">작업 디렉터리</label>
                <input
                  id="integration-cwd"
                  value={cwd}
                  onChange={(event) => setCwd(event.target.value)}
                  placeholder="/srv/mcp (서버 allowlist 경로)"
                  maxLength={1024}
                />
              </div>
            </>
          )}
          <div className="provider-checkboxes">
            <label>
              <input
                type="checkbox"
                checked={enabled}
                onChange={(event) => setEnabled(event.target.checked)}
              />
              활성
            </label>
            <label>
              <input
                type="checkbox"
                checked={widgetEnabled}
                onChange={(event) => setWidgetEnabled(event.target.checked)}
              />
              위젯 capability
            </label>
          </div>
          <p className="provider-meta">
            등록하면 서버가 즉시 도구를 발견합니다. 위젯 capability를 켜면 위젯 템플릿·가이드라인을
            검증 후 자동으로 반영합니다.
          </p>
          <button type="submit" disabled={busy}>
            {busy ? "저장 중" : "MCP 등록"}
          </button>
        </form>
      </section>
    </div>
  );
}
