import { useState } from "react";
import type { FormEvent } from "react";
import { useI18n } from "./i18n/store.ts";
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
  const { t } = useI18n();
  const [label, setLabel] = useState(item.label);
  const [endpoint, setEndpoint] = useState(item.endpoint ?? "");
  const [command, setCommand] = useState(item.command ?? "");
  const [args, setArgs] = useState(formatArgsInput(item.args));
  const [cwd, setCwd] = useState(item.cwd ?? "");
  const [auth, setAuth] = useState<MCPServerAuthForm>(() => authFormFromIntegration(item));
  const [secret, setSecret] = useState("");
  const [clearSecret, setClearSecret] = useState(false);
  const [enabled, setEnabled] = useState(item.enabled);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const patch: IntegrationUpdatePatch = {
      label: label.trim(),
      enabled,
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
      // The parent displays the error.
    }
  }

  return (
    <form className="provider-edit-form" onSubmit={(event) => void handleSubmit(event)}>
      <div className="provider-form-row">
        <label htmlFor={`integration-edit-label-${item.id}`}>{t("integrations.create.label")}</label>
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
            <label htmlFor={`integration-edit-endpoint-${item.id}`}>{t("integrations.create.endpoint")}</label>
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
            secretLabel={t("integrations.edit.secretLabel")}
            secretRequired={false}
            secretPlaceholder={t("integrations.edit.secretPlaceholder")}
            hasStoredSecret={item.has_secret}
            clearSecret={clearSecret}
            onClearSecretChange={setClearSecret}
          />
        </>
      )}
      {item.kind === "mcp_stdio" && (
        <>
          <div className="provider-form-row">
            <label htmlFor={`integration-edit-command-${item.id}`}>{t("integrations.create.command")}</label>
            <input
              id={`integration-edit-command-${item.id}`}
              value={command}
              onChange={(event) => setCommand(event.target.value)}
              required
              maxLength={255}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor={`integration-edit-args-${item.id}`}>{t("integrations.create.args")}</label>
            <textarea
              id={`integration-edit-args-${item.id}`}
              value={args}
              onChange={(event) => setArgs(event.target.value)}
              rows={3}
            />
          </div>
          <div className="provider-form-row">
            <label htmlFor={`integration-edit-cwd-${item.id}`}>
              {t("integrations.edit.cwd")}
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
          {t("integrations.create.enabled")}
        </label>
      </div>
      <div className="provider-actions">
        <Button type="submit" variant="primary" size="sm" disabled={busy}>{t("integrations.edit.save")}</Button>
      </div>
    </form>
  );
}
