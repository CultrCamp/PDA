import { useState } from "react";
import type { ReactNode } from "react";
import { useI18n } from "./i18n/store.ts";
import { IntegrationEditForm } from "./IntegrationEditForm";
import { isMailMCPIntegration } from "./mailMcp";
import {
  KIND_LABELS,
  authSummary,
  effectLabel,
  failureMessage,
  resolveIntegrationLabel,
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
  const { t } = useI18n();
  return (
    <ul className="integration-list">
      {widgets.map((widget) => (
        <li key={widget.widget_id}>
          <strong>{widget.widget_id}</strong>
          <span className="badge">
            {widget.mode === "template"
              ? t("integrations.widget.modeTemplate")
              : t("integrations.widget.modeGuideline")}
          </span>
          {widget.origin && (
            <span className="badge">
              {widget.origin === "neutral"
                ? t("integrations.widget.originAuto")
                : t("integrations.widget.originMcp")}
            </span>
          )}
          <span className="badge">v{widget.version}</span>
          {!widget.enabled && (
            <span className="badge">{t("integrations.card.badgeDisabled")}</span>
          )}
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
  const { t } = useI18n();
  return (
    <ul className="integration-list">
      {prompts.map((prompt) => (
        <li key={prompt.name}>
          <strong>{prompt.name}</strong>
          {prompt.title && <span className="badge">{prompt.title}</span>}
          {!prompt.enabled && (
            <span className="badge">{t("integrations.card.badgeDisabled")}</span>
          )}
          {prompt.description && <p className="provider-meta">{prompt.description}</p>}
          {prompt.arguments.length > 0 && (
            <p className="provider-meta">
              {t("integrations.prompt.arguments", {
                arguments: prompt.arguments
                  .map((argument) => `${argument.name}${argument.required ? "*" : ""}`)
                  .join(", "),
              })}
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
  const { t } = useI18n();
  return (
    <div>
      {resources.length > 0 && (
        <ul className="integration-list">
          {resources.map((resource) => (
            <li key={resource.uri}>
              <strong>{resource.name}</strong>
              {resource.mime_type && <span className="badge">{resource.mime_type}</span>}
              {!resource.enabled && (
                <span className="badge">{t("integrations.card.badgeDisabled")}</span>
              )}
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
          <h5>{t("integrations.card.resourceTemplates")}</h5>
          <ul className="integration-list">
            {templates.map((template) => (
              <li key={template.uri_template}>
                <strong>{template.name}</strong>
                {template.mime_type && (
                  <span className="badge">{template.mime_type}</span>
                )}
                {!template.enabled && (
                  <span className="badge">{t("integrations.card.badgeDisabled")}</span>
                )}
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
  const { t } = useI18n();
  const bundled = item.source === "bundled";
  const displayLabel = resolveIntegrationLabel(item);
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
    t("integrations.card.toolsLoadError"),
    item.updated_at,
  );
  const widgetsResource = useIntegrationResource<WidgetSpecItem>(
    item.id,
    "widgets",
    t("integrations.card.widgetsLoadError"),
    item.updated_at,
  );
  const promptsResource = useIntegrationResource<IntegrationPromptItem>(
    item.id,
    "prompts",
    t("integrations.card.promptsLoadError"),
    item.updated_at,
  );
  const resourcesResource = useIntegrationResourceResponse<IntegrationResourceList>(
    item.id,
    "resources",
    t("integrations.card.resourcesLoadError"),
    item.updated_at,
  );

  async function toggleEnabled(next: boolean) {
    setPendingEnabled(next);
    try {
      await onUpdate(item.id, { enabled: next });
    } catch {
      // The parent displays the error.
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
      // The parent displays the error.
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
      setOAuthError(
        failureMessage(failure, t("integrations.card.oauthStartFallback")),
      );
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
          <strong>{displayLabel}</strong>
          {item.kind !== "native" && (
            <Button
              type="button"
              size="sm"
              className="integration-manifest-refresh"
              disabled={!item.enabled || busy || manifestBusy}
              onClick={() => void refreshManifest()}
              aria-label={t("integrations.card.manifestRefreshAria", {
                label: displayLabel,
              })}
              title={t("integrations.card.manifestRefreshTitle")}
              icon={
                <RefreshIcon
                  className={manifestBusy ? "integration-manifest-spin" : undefined}
                />
              }
            />
          )}
        </div>
        <div className="provider-badges">
          <span className="badge">
            {bundled
              ? t("integrations.card.badgeBundled")
              : t("integrations.card.badgeUser")}
          </span>
          {mailMCP && (
            <span className="badge">{t("integrations.mailMcp.label")}</span>
          )}
          <span className="badge">{KIND_LABELS[item.kind]}</span>
          <span className="badge">
            {item.enabled
              ? t("integrations.card.badgeActive")
              : t("integrations.card.badgeDisabled")}
          </span>
          {item.enabled && widgets !== null && !widgetsResource.error && (
            <span className="badge">
              {widgets.length > 0
                ? t("integrations.card.widgetsCount", { count: widgets.length })
                : t("integrations.card.widgetsNone")}
            </span>
          )}
          {item.enabled && prompts !== null && !promptsResource.error && (
            <span className="badge">
              {prompts.length > 0
                ? t("integrations.card.promptsCount", { count: prompts.length })
                : t("integrations.card.promptsNone")}
            </span>
          )}
          {item.enabled && resources !== null && !resourcesResource.error && (
            <span className="badge">
              {resources.items.length + resources.templates.length > 0
                ? t("integrations.card.resourcesCount", {
                    count: resources.items.length + resources.templates.length,
                  })
                : t("integrations.card.resourcesNone")}
            </span>
          )}
        </div>
      </div>
      <p className="provider-meta">
        {t("integrations.card.transport", {
          summary: mailMCP
            ? t("integrations.mailMcp.label")
            : transportSummary(item),
        })}
      </p>
      {item.kind === "mcp_stdio" && !mailMCP && (
        <>
          {item.args.length > 0 && (
            <p className="provider-meta">
              {t("integrations.card.args", { args: item.args.join(" ") })}
            </p>
          )}
          <p className="provider-meta">
            {t("integrations.card.cwd", {
              cwd: item.cwd ?? t("integrations.card.cwdDefault"),
            })}
          </p>
        </>
      )}
      {item.kind === "mcp_http" && (
        <p className="provider-meta">
          {t("integrations.card.auth", { summary: authSummary(item) })}
        </p>
      )}
      {item.kind === "mcp_http" && item.auth_type === "oauth2" && item.oauth2_token_url && (
        <p className="provider-meta">
          {t("integrations.card.tokenUrl", { url: item.oauth2_token_url })}
        </p>
      )}
      {oauthAuthorizationCode && item.oauth2_authorization_url && (
        <p className="provider-meta">
          {t("integrations.card.authorizationUrl", {
            url: item.oauth2_authorization_url,
          })}
        </p>
      )}
      <p className="provider-meta">
        {item.has_secret
          ? t("integrations.card.secretStored")
          : t("integrations.card.secretUnset")}
      </p>
      {tools !== null && !toolsResource.error && (
        <p className="provider-meta">
          {t("integrations.card.permissions", {
            summary: summarizeToolEffects(tools),
          })}
        </p>
      )}
      {bundled && (
        <p className="provider-meta" role="note">
          {t("integrations.card.bundledNote")}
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
          {t("integrations.card.enabledLabel")}
        </label>
        {!bundled && oauthAuthorizationCode && (
          <Button type="button" size="sm" disabled={busy || oauthBusy} onClick={() => void startOAuth()}>
            {oauthBusy
              ? t("integrations.card.oauthStarting")
              : t("integrations.card.oauthStart")}
          </Button>
        )}
        <Button type="button" size="sm" disabled={busy} onClick={toolsResource.toggle}>
          {toolsResource.open
            ? t("integrations.card.toolsHide")
            : t("integrations.card.toolsShow")}
        </Button>
        <Button type="button" size="sm" disabled={busy} onClick={widgetsResource.toggle}>
          {widgetsResource.open
            ? t("integrations.card.widgetsHide")
            : t("integrations.card.widgetsShow")}
        </Button>
        <Button type="button" size="sm" disabled={busy} onClick={promptsResource.toggle}>
          {promptsResource.open
            ? t("integrations.card.promptsHide")
            : t("integrations.card.promptsShow")}
        </Button>
        <Button type="button" size="sm" disabled={busy} onClick={resourcesResource.toggle}>
          {resourcesResource.open
            ? t("integrations.card.resourcesHide")
            : t("integrations.card.resourcesShow")}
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
            {editing && !mailMCP
              ? t("integrations.card.editClose")
              : t("integrations.card.editOpen")}
          </Button>
        )}
        {!bundled && (
          <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => void onDelete(item)}>
            {t("integrations.card.delete")}
          </Button>
        )}
      </div>

      {toolsResource.open && (
        <ResourcePanel
          label={t("integrations.card.toolsPanelLabel", { label: displayLabel })}
          title={t("integrations.card.toolsTitle")}
          statusText={t("integrations.card.toolsLoading")}
          loading={toolsResource.loading}
          error={toolsResource.error}
        >
          {!tools || tools.length === 0 ? (
            <p className="provider-meta">
              {item.enabled
                ? t("integrations.card.toolsEmptyEnabled")
                : t("integrations.card.toolsEmptyDisabled")}
            </p>
          ) : (
            <ul className="integration-list">
              {tools.map((tool) => (
                <li key={tool.name}>
                  <strong>{tool.name}</strong>
                  <span className="badge">{effectLabel(tool.effect)}</span>
                  {!tool.enabled && (
                    <span className="badge">{t("integrations.card.badgeDisabled")}</span>
                  )}
                  {tool.description && <p className="provider-meta">{tool.description}</p>}
                </li>
              ))}
            </ul>
          )}
        </ResourcePanel>
      )}

      {widgetsResource.open && (
        <ResourcePanel
          label={t("integrations.card.widgetsPanelLabel", { label: displayLabel })}
          title={t("integrations.card.widgetsTitle")}
          statusText={t("integrations.card.widgetsLoading")}
          loading={widgetsResource.loading}
          error={widgetsResource.error}
        >
          {!item.enabled ? (
            <p className="provider-meta">{t("integrations.card.widgetsDisabled")}</p>
          ) : !widgets || widgets.length === 0 ? (
            <p className="provider-meta">{t("integrations.card.widgetsEmpty")}</p>
          ) : (
            <IntegrationWidgetList widgets={widgets} />
          )}
        </ResourcePanel>
      )}

      {promptsResource.open && (
        <ResourcePanel
          label={t("integrations.card.promptsPanelLabel", { label: displayLabel })}
          title={t("integrations.card.promptsTitle")}
          statusText={t("integrations.card.promptsLoading")}
          loading={promptsResource.loading}
          error={promptsResource.error}
        >
          {!item.enabled ? (
            <p className="provider-meta">{t("integrations.card.promptsDisabled")}</p>
          ) : !prompts || prompts.length === 0 ? (
            <p className="provider-meta">{t("integrations.card.promptsEmpty")}</p>
          ) : (
            <IntegrationPromptList prompts={prompts} />
          )}
        </ResourcePanel>
      )}

      {resourcesResource.open && (
        <ResourcePanel
          label={t("integrations.card.resourcesPanelLabel", { label: displayLabel })}
          title={t("integrations.card.resourcesTitle")}
          statusText={t("integrations.card.resourcesLoading")}
          loading={resourcesResource.loading}
          error={resourcesResource.error}
        >
          {!item.enabled ? (
            <p className="provider-meta">{t("integrations.card.resourcesDisabled")}</p>
          ) : !resources ||
            (resources.items.length === 0 && resources.templates.length === 0) ? (
            <p className="provider-meta">{t("integrations.card.resourcesEmpty")}</p>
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
