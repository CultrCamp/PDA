import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { useI18n } from "./i18n/store.ts";
import { MCPServerAuthFields } from "./MCPServerAuthFields";
import {
  KIND_LABELS,
  authPayloadFromForm,
  emptyAuthForm,
  parseArgsInput,
} from "./integrations";
import type {
  IntegrationCreatePayload,
  IntegrationKind,
  MCPServerAuthForm,
} from "./integrations";
import { useModalFocusTrap } from "./useModalFocusTrap";
import { Button } from "./ui/primitives";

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
  const { t } = useI18n();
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

  useModalFocusTrap(true, dialogRef, closeButtonRef, onClose);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const payload: IntegrationCreatePayload = {
      label: label.trim(),
      kind,
      args: kind === "mcp_stdio" ? parseArgsInput(argsText) : [],
      ...authPayloadFromForm(auth, kind),
      secret:
        kind === "mcp_http" && auth.authType !== "none"
          ? secret.trim() || null
          : null,
      enabled,
    };
    if (kind === "mcp_http") payload.endpoint = endpoint.trim();
    if (kind === "mcp_stdio") {
      payload.command = command.trim();
      const workingDirectory = cwd.trim();
      if (workingDirectory) payload.cwd = workingDirectory;
    }
    await onCreate(payload);
  }

  const secretRequired = auth.authType !== "none" && auth.authType !== "oauth2";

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
          <h2 id="integration-create-title">{t("integrations.create.title")}</h2>
          <Button
            ref={closeButtonRef}
            type="button"
            size="sm"
            className="chip"
            onClick={onClose}
            aria-label={t("integrations.create.closeAria")}
          >
            {t("integrations.create.close")}
          </Button>
        </div>
        {error && <p className="notice" role="alert">{error}</p>}
        <form onSubmit={(event) => void handleSubmit(event)} className="provider-form">
          <div className="provider-form-row">
            <label htmlFor="integration-label">{t("integrations.create.label")}</label>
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
            <label htmlFor="integration-kind">{t("integrations.create.kind")}</label>
            <select
              id="integration-kind"
              value={kind}
              onChange={(event) => setKind(event.target.value as IntegrationKind)}
            >
              <option value="mcp_http">{KIND_LABELS.mcp_http}</option>
              <option value="mcp_stdio">{KIND_LABELS.mcp_stdio}</option>
              <option value="native">{KIND_LABELS.native}</option>
            </select>
          </div>
          {kind === "mcp_http" && (
            <>
              <div className="provider-form-row">
                <label htmlFor="integration-endpoint">{t("integrations.create.endpoint")}</label>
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
                secretLabel={t("integrations.create.secretLabel")}
                secretRequired={secretRequired}
                secretPlaceholder={t("integrations.create.secretPlaceholder")}
              />
            </>
          )}
          {kind === "mcp_stdio" && (
            <>
              <div className="provider-form-row">
                <label htmlFor="integration-command">{t("integrations.create.command")}</label>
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
                <label htmlFor="integration-args">{t("integrations.create.args")}</label>
                <textarea
                  id="integration-args"
                  value={argsText}
                  onChange={(event) => setArgsText(event.target.value)}
                  rows={3}
                  placeholder={"-m\nmcp_server"}
                />
              </div>
              <div className="provider-form-row">
                <label htmlFor="integration-cwd">{t("integrations.create.cwd")}</label>
                <input
                  id="integration-cwd"
                  value={cwd}
                  onChange={(event) => setCwd(event.target.value)}
                  placeholder={t("integrations.create.cwdPlaceholder")}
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
          <p className="provider-meta">
            {t("integrations.create.note")}
          </p>
          <Button type="submit" variant="primary" size="sm" hug disabled={busy}>
            {busy
              ? t("integrations.create.submitting")
              : t("integrations.create.submit")}
          </Button>
        </form>
      </section>
    </div>
  );
}
