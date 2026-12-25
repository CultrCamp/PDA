import { useState } from "react";
import type { FormEvent } from "react";
import { MCPServerAuthFields } from "./MCPServerAuthFields";
import {
  authFormFromIntegration,
  authPayloadFromForm,
  formatArgsInput,
  parseArgsInput,
} from "./integrations";
import type {
  IntegrationItem,
  IntegrationUpdatePatch,
  MCPServerAuthForm,
} from "./integrations";
import { Button } from "./ui/primitives";

type IntegrationEditFormProps = {
  item: IntegrationItem;
  busy: boolean;
  onSave: (patch: IntegrationUpdatePatch) => Promise<void>;
};

export function IntegrationEditForm({ item, busy, onSave }: IntegrationEditFormProps) {
  const [label, setLabel] = useState(item.label);
  const [endpoint, setEndpoint] = useState(item.endpoint ?? "");
  const [command, setCommand] = useState(item.command ?? "");
  const [args, setArgs] = useState(formatArgsInput(item.args));
  const [cwd, setCwd] = useState(item.cwd ?? "");
  const [auth, setAuth] = useState<MCPServerAuthForm>(() => authFormFromIntegration(item));
  const [secret, setSecret] = useState("");
  const [clearSecret, setClearSecret] = useState(false);
  const [enabled, setEnabled] = useState(item.enabled);
  const [widgetEnabled, setWidgetEnabled] = useState(item.widget_enabled);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const patch: IntegrationUpdatePatch = {
      label: label.trim(),
      enabled,
      widget_enabled: widgetEnabled,
    };
    if (item.kind === "mcp_http") {
      patch.endpoint = endpoint.trim();
      Object.assign(patch, authPayloadFromForm(auth, item.kind));
      const secretValue = secret.trim();
      if (secretValue) patch.secret = secretValue;
      else if (clearSecret) patch.clear_secret = true;
    }
    if (item.kind === "mcp_stdio") {
      patch.command = command.trim();
      patch.args = parseArgsInput(args);
      const workingDirectory = cwd.trim();
      if (workingDirectory) patch.cwd = workingDirectory;
    }
    try {
      await onSave(patch);
    } catch {
      // 상위에서 오류를 표시한다.
    }
  }

  return (
    <form className="provider-edit-form" onSubmit={(event) => void handleSubmit(event)}>
      <div className="provider-form-row">
        <label htmlFor={`integration-edit-label-${item.id}`}>이름</label>
        <input
          id={`integration-edit-label-${item.id}`}
          value={label}
          onChange={(event) => setLabel(event.target.value)}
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
              value={endpoint}
              onChange={(event) => setEndpoint(event.target.value)}
              required
              maxLength={2048}
            />
          </div>
          <MCPServerAuthFields
            idPrefix={`integration-edit-${item.id}`}
            value={auth}
            onChange={setAuth}
            secret={secret}
            onSecretChange={setSecret}
            secretLabel="새 비밀값 (비워두면 기존 유지)"
            secretRequired={false}
            secretPlaceholder="키 회전 시에만 입력"
            hasStoredSecret={item.has_secret}
            clearSecret={clearSecret}
            onClearSecretChange={setClearSecret}
          />
        </>
      )}
      {item.kind === "mcp_stdio" && (
        <>
          <div className="provider-form-row">
            <label htmlFor={`integration-edit-command-${item.id}`}>실행 명령</label>
            <input
              id={`integration-edit-command-${item.id}`}
              value={command}
              onChange={(event) => setCommand(event.target.value)}
              required
              maxLength={255}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor={`integration-edit-args-${item.id}`}>인수 (한 줄에 하나)</label>
            <textarea
              id={`integration-edit-args-${item.id}`}
              value={args}
              onChange={(event) => setArgs(event.target.value)}
              rows={3}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor={`integration-edit-cwd-${item.id}`}>
              작업 디렉터리 (비워두면 기존 유지)
            </label>
            <input
              id={`integration-edit-cwd-${item.id}`}
              value={cwd}
              onChange={(event) => setCwd(event.target.value)}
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
      <div className="provider-actions">
        <Button type="submit" variant="primary" size="sm" disabled={busy}>변경 저장</Button>
      </div>
    </form>
  );
}
