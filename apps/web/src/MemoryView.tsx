import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import {
  chatRequest,
  ChatRequestError,
  readEphemeralStatus,
  readRetention,
  saveRetention,
  setEphemeralRecall,
} from "./chat";
import type { EphemeralStatus, RetentionSetting } from "./chat";
import { useKnowledgeCharacter } from "./KnowledgeView";
import { useI18n } from "./i18n/store.ts";
import type { I18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";
import { useDisplayTimezone } from "./ServerTimezoneContext";
import { formatDateTimeInZone } from "./serverTimezoneFormat";
import { Button } from "./ui/primitives";

type MemorySource = {
  source_kind: string;
  source_character_id?: string | null;
  conversation_id?: string | null;
  turn_id?: string | null;
  source_time?: string | null;
  citation_label: string;
  source_deleted: boolean;
};

type MemoryRecord = {
  id: string;
  scope_kind: "owner_shared" | "character";
  character_id: string | null;
  area: string;
  type: string;
  layer: string;
  content: string;
  fact_kind: string;
  confidence: number;
  importance: number;
  valid_from: string | null;
  valid_to: string | null;
  pinned: boolean;
  status: string;
  version: number;
  sources: MemorySource[];
  updated_at: string;
};

type MemoryRevision = {
  id: string;
  content: string;
  fact_kind: string;
  confidence: number;
  reason: string;
  actor: string;
  created_at: string;
  sources: MemorySource[];
};

type MemoryLink = {
  id: string;
  from_memory_id: string;
  to_memory_id: string;
  kind: string;
  created_at: string;
};

type MemoryExport = {
  exported_at: string;
  memories: MemoryRecord[];
  revisions: MemoryRevision[];
  links: MemoryLink[];
  tombstones: { entity_id: string; deleted_at: string; scope_kind: string; version: number }[];
};

const LAYERS = ["core", "working", "recent", "long_term", "archive"];
const TYPES = ["short_term", "episodic", "semantic", "procedural", "relational", "self"];
const AREAS = ["personal", "knowledge", "infrastructure", "external", "self"];
const FACT_KINDS = ["explicit", "inferred", "verified_external"];

type Translate = I18n["t"];

const layerLabelKeys: Record<string, MessageKey> = {
  core: "memory.layer.core", working: "memory.layer.working", recent: "memory.layer.recent",
  long_term: "memory.layer.long_term", archive: "memory.layer.archive",
};
const typeLabelKeys: Record<string, MessageKey> = {
  short_term: "memory.type.short_term", episodic: "memory.type.episodic", semantic: "memory.type.semantic",
  procedural: "memory.type.procedural", relational: "memory.type.relational", self: "memory.type.self",
};
const areaLabelKeys: Record<string, MessageKey> = {
  personal: "memory.area.personal", knowledge: "memory.area.knowledge", infrastructure: "memory.area.infrastructure",
  external: "memory.area.external", self: "memory.area.self",
};
const factKindLabelKeys: Record<string, MessageKey> = {
  explicit: "memory.factKind.explicit", inferred: "memory.factKind.inferred",
  verified_external: "memory.factKind.verified_external",
};
const statusLabelKeys: Record<string, MessageKey> = {
  active: "memory.status.active", pending_review: "memory.status.pending_review",
  archived: "memory.status.archived", merged: "memory.status.merged", deleted: "memory.status.deleted",
};
const sourceKindLabelKeys: Record<string, MessageKey> = {
  conversation: "memory.sourceKind.conversation", document: "memory.sourceKind.document",
  external: "memory.sourceKind.external", manual: "memory.sourceKind.manual", system: "memory.sourceKind.system",
};

function localizedLabel(t: Translate, keys: Record<string, MessageKey>, value: string): string {
  const key = keys[value];
  return key ? t(key) : value;
}

function errorText(reason: unknown, t: Translate): string {
  return reason instanceof ChatRequestError
    ? `${reason.code}: ${reason.message}`
    : t("memory.error.loadFallback");
}

export type MemoryPanelScope =
  | { kind: "shared" }
  | { kind: "character"; characterId: string; characterName?: string };

type MemoryScopeConfig = {
  heading: string;
  description: string;
  params: Record<string, string>;
};

function memoryScopeConfig(scope: MemoryPanelScope | undefined, t: Translate): MemoryScopeConfig {
  if (scope?.kind === "character") {
    return {
      heading: scope.characterName
        ? t("memory.scope.characterHeadingWithName", { name: scope.characterName })
        : t("memory.scope.characterHeading"),
      description: t("memory.scope.characterDescription"),
      params: { character_id: scope.characterId },
    };
  }
  if (scope?.kind === "shared") {
    return {
      heading: t("memory.scope.sharedHeading"),
      description: t("memory.scope.sharedDescription"),
      params: { scope: "owner_shared", include_shared: "true" },
    };
  }
  return {
    heading: t("memory.scope.allHeading"),
    description: t("memory.scope.allDescription"),
    params: {},
  };
}

/**
 * Shared/character memory browser.
 * - `shared`: owner_shared memories only (global settings).
 * - `character`: memories owned by the given character (character info modal).
 * - legacy (no scope prop): current behavior (shared + active character).
 */
function MemoryPanelContent({ scope }: { scope?: MemoryPanelScope }) {
  const { t } = useI18n();
  const timeZone = useDisplayTimezone();
  const [items, setItems] = useState<MemoryRecord[]>([]);
  const [query, setQuery] = useState("");
  const [layer, setLayer] = useState("");
  const [type, setType] = useState("");
  const [area, setArea] = useState("");
  const [selected, setSelected] = useState<MemoryRecord>();
  const [history, setHistory] = useState<MemoryRevision[]>([]);
  const [links, setLinks] = useState<MemoryLink[]>([]);
  const [content, setContent] = useState("");
  const [importance, setImportance] = useState(0.5);
  const [confidence, setConfidence] = useState(0.8);
  const [factKind, setFactKind] = useState("explicit");
  const [editLayer, setEditLayer] = useState("long_term");
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [busy, setBusy] = useState(false);

  const config = memoryScopeConfig(scope, t);
  function scopedPath(path: string, extra: Record<string, string> = {}) {
    const params = new URLSearchParams({ ...config.params, ...extra });
    return params.size ? `${path}?${params}` : path;
  }

  const load = useCallback(async () => {
    const params = new URLSearchParams({ limit: "50", ...memoryScopeConfig(scope, t).params });
    if (query.trim()) params.set("query", query.trim());
    if (layer) params.set("layer", layer);
    if (type) params.set("type", type);
    if (area) params.set("area", area);
    const page = await chatRequest<{ items: MemoryRecord[] }>(`/memories?${params.toString()}`);
    setItems(page.items);
  }, [query, layer, type, area, scope, t]);

  useEffect(() => {
    void load().catch((reason) => setError(errorText(reason, t)));
  }, [load, t]);

  async function search(event: FormEvent) {
    event.preventDefault();
    setError("");
    setFeedback("");
    setBusy(true);
    try {
      await load();
    } catch (reason) {
      setError(errorText(reason, t));
    } finally {
      setBusy(false);
    }
  }

  async function select(item: MemoryRecord) {
    setSelected(item);
    setContent(item.content);
    setImportance(item.importance);
    setConfidence(item.confidence);
    setFactKind(item.fact_kind);
    setEditLayer(item.layer);
    setError("");
    setFeedback("");
    try {
      const [revisions, linked] = await Promise.all([
        chatRequest<{ items: MemoryRevision[] }>(scopedPath(`/memories/${item.id}/history`)),
        chatRequest<{ items: MemoryLink[] }>(scopedPath(`/memories/${item.id}/links`)),
      ]);
      setHistory(revisions.items);
      setLinks(linked.items);
    } catch (reason) {
      setError(errorText(reason, t));
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!selected) return;
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      const updated = await chatRequest<MemoryRecord>(scopedPath(`/memories/${selected.id}`), {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          expected_version: selected.version,
          content,
          fact_kind: factKind,
          confidence,
          importance,
          layer: editLayer,
          valid_from: selected.valid_from,
          valid_to: selected.valid_to,
          pinned: selected.pinned,
          reason: "user edit",
        }),
      });
      await select(updated);
      await load();
      setFeedback(t("memory.feedback.updated"));
    } catch (reason) {
      setError(errorText(reason, t));
    } finally {
      setBusy(false);
    }
  }

  async function togglePin() {
    if (!selected) return;
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      const updated = await chatRequest<MemoryRecord>(scopedPath(`/memories/${selected.id}/pin`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          expected_version: selected.version,
          pinned: !selected.pinned,
        }),
      });
      await select(updated);
      await load();
      setFeedback(updated.pinned ? t("memory.feedback.pinned") : t("memory.feedback.unpinned"));
    } catch (reason) {
      setError(errorText(reason, t));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!selected) return;
    setBusy(true);
    setError("");
    setFeedback("");
    try {
      await chatRequest<MemoryRecord>(
        scopedPath(`/memories/${selected.id}`, { expected_version: String(selected.version) }),
        { method: "DELETE" },
      );
      setSelected(undefined);
      setHistory([]);
      setLinks([]);
      await load();
      setFeedback(t("memory.feedback.deleted"));
    } catch (reason) {
      setError(errorText(reason, t));
    } finally {
      setBusy(false);
    }
  }

  async function exportAll() {
    setBusy(true);
    setError("");
    try {
      const data = await chatRequest<MemoryExport>(scopedPath("/memories/export"));
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `pda-memories-${data.exported_at.slice(0, 10)}.json`;
      anchor.click();
      URL.revokeObjectURL(url);
      setFeedback(t("memory.feedback.exported"));
    } catch (reason) {
      setError(errorText(reason, t));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="memory-panel">
      <div className="memory-panel-header">
        <h3>{config.heading}</h3>
        <p className="provider-meta">{config.description}</p>
      </div>
      {error && <p role="alert">{error}</p>}
      {feedback && <p role="status">{feedback}</p>}
      <form className="memory-search" onSubmit={(event) => void search(event)}>
        <label>{t("memory.search.label")}<input maxLength={500} value={query} onChange={(event) => setQuery(event.target.value)} /></label>
        <label>{t("memory.filter.layer")}<select value={layer} onChange={(event) => setLayer(event.target.value)}><option value="">{t("memory.filter.all")}</option>{LAYERS.map((value) => <option key={value} value={value}>{localizedLabel(t, layerLabelKeys, value)}</option>)}</select></label>
        <label>{t("memory.filter.type")}<select value={type} onChange={(event) => setType(event.target.value)}><option value="">{t("memory.filter.all")}</option>{TYPES.map((value) => <option key={value} value={value}>{localizedLabel(t, typeLabelKeys, value)}</option>)}</select></label>
        <label>{t("memory.filter.area")}<select value={area} onChange={(event) => setArea(event.target.value)}><option value="">{t("memory.filter.all")}</option>{AREAS.map((value) => <option key={value} value={value}>{localizedLabel(t, areaLabelKeys, value)}</option>)}</select></label>
        <Button type="submit" variant="primary" size="sm" disabled={busy}>{busy ? t("memory.search.loading") : t("memory.search.submit")}</Button>
        <Button type="button" size="sm" disabled={busy} onClick={() => void exportAll()}>{t("memory.export.button")}</Button>
      </form>
      <ul className="memory-list">
        {items.map((item) => (
          <li key={item.id}>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              className="memory-item-button"
              disabled={busy}
              onClick={() => void select(item)}
            >
              {item.pinned ? "📌 " : ""}{item.content} · {localizedLabel(t, layerLabelKeys, item.layer)}/{localizedLabel(t, typeLabelKeys, item.type)}/{localizedLabel(t, areaLabelKeys, item.area)} · {item.scope_kind === "owner_shared" ? t("memory.scope.badge.shared") : t("memory.scope.badge.character")} · {localizedLabel(t, factKindLabelKeys, item.fact_kind)} · v{item.version}
            </Button>
          </li>
        ))}
        {items.length === 0 && <li>{t("memory.list.empty")}</li>}
      </ul>

      {selected && (
        <div className="memory-detail" aria-label={t("memory.detail.aria")}>
          <h4>{t("memory.detail.title")}</h4>
          <dl className="character-meta">
            <dt>{t("memory.detail.scope")}</dt><dd>{selected.scope_kind === "owner_shared" ? t("memory.scope.badge.shared") : t("memory.detail.characterScope", { id: selected.character_id ?? "" })}</dd>
            <dt>{t("memory.detail.classification")}</dt><dd>{localizedLabel(t, layerLabelKeys, selected.layer)} / {localizedLabel(t, typeLabelKeys, selected.type)} / {localizedLabel(t, areaLabelKeys, selected.area)} / {localizedLabel(t, factKindLabelKeys, selected.fact_kind)}</dd>
            <dt>{t("memory.detail.importanceConfidence")}</dt><dd>{selected.importance} · {selected.confidence}</dd>
            <dt>{t("memory.detail.status")}</dt><dd>{localizedLabel(t, statusLabelKeys, selected.status)}{selected.pinned ? ` · ${t("memory.detail.pinned")}` : ""} · v{selected.version}</dd>
            <dt>{t("memory.detail.sources")}</dt><dd><ul aria-label={t("memory.detail.sourcesAria")}>
              {selected.sources.map((source, index) => (
                <li key={index}>
                  {localizedLabel(t, sourceKindLabelKeys, source.source_kind)}
                  {source.source_character_id && ` · ${t("memory.source.character", { id: source.source_character_id })}`}
                  {source.source_time && <> · <time dateTime={source.source_time}>{formatDateTimeInZone(source.source_time, timeZone)}</time></>}
                  {source.source_deleted ? ` · ${t("memory.source.deleted")}` :
                    source.source_kind === "conversation" && !source.conversation_id ? ` · ${t("memory.source.accessRestricted")}` :
                    source.citation_label ? ` · ${source.citation_label}` : ""}
                </li>
              ))}
              {selected.sources.length === 0 && <li>{t("memory.detail.none")}</li>}
            </ul></dd>
          </dl>
          <form className="character-create-form" onSubmit={(event) => void save(event)}>
            <label>{t("memory.edit.content")}<textarea rows={4} maxLength={4000} value={content} onChange={(event) => setContent(event.target.value)} /></label>
            <label>{t("memory.edit.layer")}<select value={editLayer} onChange={(event) => setEditLayer(event.target.value)}>{LAYERS.map((value) => <option key={value} value={value}>{localizedLabel(t, layerLabelKeys, value)}</option>)}</select></label>
            <label>{t("memory.edit.factKind")}<select value={factKind} onChange={(event) => setFactKind(event.target.value)}>{FACT_KINDS.map((value) => <option key={value} value={value}>{localizedLabel(t, factKindLabelKeys, value)}</option>)}</select></label>
            <label>{t("memory.edit.importance")}<input type="number" min={0} max={1} step={0.05} value={importance} onChange={(event) => setImportance(Number(event.target.value))} /></label>
            <label>{t("memory.edit.confidence")}<input type="number" min={0} max={1} step={0.05} value={confidence} onChange={(event) => setConfidence(Number(event.target.value))} /></label>
            <div className="character-motion-row">
              <Button type="submit" variant="primary" size="sm" disabled={busy}>{t("memory.edit.save")}</Button>
              <Button type="button" size="sm" disabled={busy} onClick={() => void togglePin()}>{selected.pinned ? t("memory.edit.unpin") : t("memory.edit.pin")}</Button>
              <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => void remove()}>{t("memory.edit.delete")}</Button>
            </div>
          </form>
          <h4>{t("memory.history.title")}</h4>
          <ul>
            {history.map((revision) => (
              <li key={revision.id}><time dateTime={revision.created_at}>{formatDateTimeInZone(revision.created_at, timeZone)}</time> · {revision.actor} · {localizedLabel(t, factKindLabelKeys, revision.fact_kind)} · {revision.reason || t("memory.history.noReason")} · {revision.content}</li>
            ))}
          </ul>
          <h4>{t("memory.links.title")}</h4>
          <ul>
            {links.map((link) => (
              <li key={link.id}>{link.kind} · {link.from_memory_id} → {link.to_memory_id}</li>
            ))}
            {links.length === 0 && <li>{t("memory.links.empty")}</li>}
          </ul>
        </div>
      )}
    </div>
  );
}

export function MemoryPanel({ scope }: { scope?: MemoryPanelScope }) {
  const key = scope?.kind === "character" ? `character:${scope.characterId}` : scope?.kind ?? "active";
  return <MemoryPanelContent key={key} scope={scope} />;
}

export function RetentionSettings() {
  const { t } = useI18n();
  const [retention, setRetention] = useState<RetentionSetting | null>(null);
  const [retentionDays, setRetentionDays] = useState(30);
  const [archiveDays, setArchiveDays] = useState("");
  const [retentionBusy, setRetentionBusy] = useState(false);
  const [retentionError, setRetentionError] = useState("");
  const [retentionFeedback, setRetentionFeedback] = useState("");
  const [ephemeral, setEphemeral] = useState<EphemeralStatus | null>(null);
  const [ephemeralBusy, setEphemeralBusy] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    void readRetention(controller.signal)
      .then((setting) => {
        if (controller.signal.aborted) return;
        setRetention(setting);
        setRetentionDays(setting.retention_days);
        setArchiveDays(setting.archive_days === null ? "" : String(setting.archive_days));
      })
      .catch((reason) => {
        if (!controller.signal.aborted) setRetentionError(errorText(reason, t));
      });
    void readEphemeralStatus(controller.signal)
      .then((status) => {
        if (!controller.signal.aborted) setEphemeral(status);
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  async function submitRetention(event: FormEvent) {
    event.preventDefault();
    if (!retention) return;
    setRetentionBusy(true);
    setRetentionError("");
    setRetentionFeedback("");
    try {
      const saved = await saveRetention({
        expected_version: retention.version,
        retention_days: retentionDays,
        archive_days: archiveDays.trim() ? Number(archiveDays) : null,
      });
      setRetention(saved);
      setRetentionDays(saved.retention_days);
      setArchiveDays(saved.archive_days === null ? "" : String(saved.archive_days));
      setRetentionFeedback(t("memory.retention.saved"));
    } catch (reason) {
      setRetentionError(errorText(reason, t));
    } finally {
      setRetentionBusy(false);
    }
  }

  async function toggleRecall(recall: boolean) {
    setEphemeralBusy(true);
    setRetentionError("");
    try {
      setEphemeral(await setEphemeralRecall(recall));
    } catch (reason) {
      setRetentionError(errorText(reason, t));
    } finally {
      setEphemeralBusy(false);
    }
  }

  return (
    <>
      <section className="provider-section" aria-label={t("memory.retention.aria")}>
        <h2>{t("memory.retention.title")}</h2>
        <p>{t("memory.retention.description")}</p>
        {retentionError && <p role="alert">{retentionError}</p>}
        {retentionFeedback && <p role="status">{retentionFeedback}</p>}
        {retention && (
          <form className="character-create-form" onSubmit={(event) => void submitRetention(event)}>
            <label>
              {t("memory.retention.retentionDays")}
              <input
                type="number"
                min={1}
                max={3650}
                value={retentionDays}
                onChange={(event) => setRetentionDays(Number(event.target.value))}
              />
            </label>
            <label>
              {t("memory.retention.archiveDays")}
              <input
                type="number"
                min={1}
                max={3650}
                value={archiveDays}
                onChange={(event) => setArchiveDays(event.target.value)}
              />
            </label>
            <Button type="submit" variant="primary" size="sm" hug disabled={retentionBusy}>{retentionBusy ? t("memory.retention.saving") : t("memory.retention.save")}</Button>
            <p>
              {t("memory.retention.deletionScope", { scope: retention.controllable_deletion_scope.join(", "), version: retention.version })}
            </p>
            <p>{retention.external_retention_note}</p>
            <p>{retention.backup_delay_note}</p>
          </form>
        )}
      </section>

      <section className="provider-section" aria-label={t("memory.ephemeral.aria")}>
        <h2>{t("memory.ephemeral.title")}</h2>
        <p>{t("memory.ephemeral.description")}</p>
        {ephemeral?.active ? (
          <label className="ephemeral-recall">
            <input
              type="checkbox"
              checked={ephemeral.recall_existing_memories}
              disabled={ephemeralBusy}
              onChange={(event) => void toggleRecall(event.target.checked)}
            />
            {t("memory.ephemeral.recall")}
          </label>
        ) : (
          <p>{t("memory.ephemeral.inactive")}</p>
        )}
      </section>
    </>
  );
}

export function MemoryView() {
  const { t } = useI18n();
  const context = useKnowledgeCharacter(true);
  return (
    <div className="memory-view">
      <RetentionSettings />
      <section className="provider-section" aria-label={t("memory.view.searchAria")}>
        <h2>{t("memory.view.title")}</h2>
        {!context ? <p role="status">{t("memory.view.loadingCharacter")}</p> :
          context.error ? <p role="alert">{context.error.message}</p> :
          <MemoryPanel key={context.id ?? "shared"} />}
      </section>
    </div>
  );
}
