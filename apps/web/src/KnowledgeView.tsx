import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ChatRequestError } from "./chat";
import { notifyAuthDenied } from "./navigation";
import { useActiveCharacter } from "./activeCharacter";
import {
  areaLabels, formatIndexBannerState, formatProvenanceMeta, isExpiringSoon, knowledgeApi, scopeLabels,
  normalizeScopeForArea,
} from "./knowledge";
import type {
  DocumentSummary, EmbeddingSpace, IndexStatus, KnowledgeArea, KnowledgeDocument, KnowledgeScope,
  ScopeMode, SearchHit, SearchResult, Target, TargetInput,
} from "./knowledge";
import { useDisplayTimezone } from "./ServerTimezoneContext";
import { formatDateTimeInZone } from "./serverTimezoneFormat";
import { Button } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";
import type { I18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

type Translate = I18n["t"];

const targetKindLabelKeys: Record<TargetInput["kind"], MessageKey> = {
  host: "knowledge.targetKind.host", service: "knowledge.targetKind.service",
  container: "knowledge.targetKind.container", database: "knowledge.targetKind.database",
  network: "knowledge.targetKind.network", endpoint: "knowledge.targetKind.endpoint",
};
const conflictLabelKeys: Record<string, MessageKey> = {
  contradicts: "knowledge.conflict.contradicts", supersedes: "knowledge.conflict.supersedes",
  merges: "knowledge.conflict.merges", related: "knowledge.conflict.related",
};
const resolutionLabelKeys: Record<string, MessageKey> = {
  open: "knowledge.resolution.open", resolved: "knowledge.resolution.resolved",
  dismissed: "knowledge.resolution.dismissed",
};
const dependencyLabelKeys: Record<string, MessageKey> = {
  depends_on: "knowledge.dependency.depends_on", routes_to: "knowledge.dependency.routes_to",
  backs_up: "knowledge.dependency.backs_up", monitors: "knowledge.dependency.monitors",
  hosted_on: "knowledge.dependency.hosted_on",
};
const tokenBudget = 2400;

function localizedLabel(t: Translate, keys: Record<string, MessageKey>, value: string): string {
  const key = keys[value];
  return key ? t(key) : value;
}

export type KnowledgeFailure = { state: "error" | "permission_denied"; message: string };

export function knowledgeFailure(error: unknown, fallback: string, t: Translate): KnowledgeFailure {
  if (error instanceof ChatRequestError) {
    if (error.status === 401 || error.status === 403) {
      return { state: "permission_denied", message: t("knowledge.error.permissionDenied") };
    }
    if (error.code !== "request_error") return { state: "error", message: error.message };
  }
  return { state: "error", message: fallback };
}

export function useKnowledgeCharacter(enabled: boolean) {
  const { t, locale } = useI18n();
  const active = useActiveCharacter(enabled);
  const [context, setContext] = useState<{ id: string | null; error: KnowledgeFailure | null }>();
  useEffect(() => {
    if (!enabled) {
      setContext(undefined);
      return;
    }
    if (active.error) {
      if (active.error instanceof ChatRequestError && (active.error.status === 404 || active.error.code === "character_mapping_required")) {
        setContext({ id: null, error: null });
        return;
      }
      const problem = knowledgeFailure(active.error, t("knowledge.error.characterLoad"), t);
      if (problem.state === "permission_denied") {
        notifyAuthDenied();
        setContext({ id: active.bundle?.id ?? null, error: problem });
      } else if (active.bundle) {
        setContext({ id: active.bundle.id, error: null });
      } else {
        setContext({ id: null, error: problem });
      }
      return;
    }
    if (active.bundle) {
      setContext({ id: active.bundle.id, error: null });
    } else if (!active.loading) {
      setContext({ id: null, error: null });
    }
  }, [enabled, active.bundle, active.error, active.loading, t, locale]);
  return context;
}

function FailureMessage({ problem }: { problem: KnowledgeFailure }) {
  return <p className="provider-error" role="alert" data-async-state={problem.state}>{problem.message}</p>;
}

export function SearchCard({ hit, targets, onOpen, disabled, timeZone }: {
  hit: SearchHit; targets: Target[]; onOpen: () => void; disabled: boolean; timeZone: string | null;
}) {
  const { t } = useI18n();
  const meta = formatProvenanceMeta(hit);
  const expiresAt = hit.provenance.expires_at;
  const expiringSoon = isExpiringSoon(expiresAt, new Date());
  const targetName = (id: string) => targets.find((target) => target.id === id)?.name ?? id;
  return (
    <article className="knowledge-hit">
      <h3>{hit.title}</h3>
      <p className="knowledge-snippet">{hit.text}</p>
      <div className="knowledge-pills">
        <span>{areaLabels[hit.area]} · {scopeLabels[hit.scope_kind]}</span>
        <span>{meta.confidence}</span>
        {expiresAt && (
          <span data-warning={expiringSoon}>
            {expiringSoon ? t("knowledge.hit.expiringSoon") : t("knowledge.hit.expired")}{" "}
            <time dateTime={expiresAt}>{formatDateTimeInZone(expiresAt, timeZone)}</time>
          </span>
        )}
        {hit.conflicts.map((conflict) => (
          <span key={conflict.id} data-warning={conflict.resolution_state === "open"}>
            {localizedLabel(t, conflictLabelKeys, conflict.kind)} · {localizedLabel(t, resolutionLabelKeys, conflict.resolution_state)}
            {conflict.note && " · " + conflict.note}
          </span>
        ))}
      </div>
      <p className="provider-meta">
        {meta.source} · {meta.timestampLabel} <time dateTime={meta.timestamp}>{formatDateTimeInZone(meta.timestamp, timeZone)}</time>
      </p>
      <p className="provider-meta">
        {t("knowledge.hit.ranking", {
          fts: hit.fts_rank ?? "—",
          vector: hit.vector_rank ?? "—",
          rrf: hit.rrf_score.toFixed(4),
        })}
      </p>
      {hit.area === "infrastructure" && (
        <div className="knowledge-pills">
          {hit.targets.flatMap(({ target, depends_on, depended_by }) => [
            <span key={target.id}>{t("knowledge.hit.target", { name: target.name })}</span>,
            ...depends_on.map((edge) => <span key={target.id + edge.id}>{localizedLabel(t, dependencyLabelKeys, edge.kind)} → {targetName(edge.to_target_id)}</span>),
            ...depended_by.map((edge) => <span key={target.id + edge.id}>{localizedLabel(t, dependencyLabelKeys, edge.kind)} ← {targetName(edge.from_target_id)}</span>),
          ])}
        </div>
      )}
      <Button type="button" size="sm" hug disabled={disabled} onClick={onOpen}>{t("knowledge.hit.openDocument")}</Button>
    </article>
  );
}

const initialDraft = {
  area: "knowledge" as KnowledgeArea, scope: "owner_shared" as KnowledgeScope,
  title: "", body: "", citation: "", targetIds: [] as string[],
};

export function KnowledgeView({ activeCharacterId }: { activeCharacterId: string | null }) {
  const { t } = useI18n();
  const timeZone = useDisplayTimezone();
  const areaOptions = Object.entries(areaLabels) as [KnowledgeArea, string][];
  const scopeOptions = Object.entries(scopeLabels) as [KnowledgeScope, string][];
  const [documents, setDocuments] = useState<DocumentSummary[]>();
  const [targets, setTargets] = useState<Target[]>([]);
  const [status, setStatus] = useState<IndexStatus>();
  const [space, setSpace] = useState<EmbeddingSpace | null>(null);
  const [loadError, setLoadError] = useState<KnowledgeFailure>();
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState("");
  const [areas, setAreas] = useState<KnowledgeArea[]>(areaOptions.map(([area]) => area));
  const [scopeMode, setScopeMode] = useState<ScopeMode>("active_context");
  const [result, setResult] = useState<SearchResult>();
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<KnowledgeFailure>();
  const [draft, setDraft] = useState(initialDraft);
  const [editing, setEditing] = useState<KnowledgeDocument>();
  const [documentNames, setDocumentNames] = useState<Record<string, string>>({});
  const [operation, setOperation] = useState<"open" | "save" | "delete" | "target">();
  const [documentError, setDocumentError] = useState<KnowledgeFailure>();
  const [notice, setNotice] = useState("");
  const [targetName, setTargetName] = useState("");
  const [targetKind, setTargetKind] = useState<TargetInput["kind"]>("service");
  const [dimensions, setDimensions] = useState<string>();
  const [reindexState, setReindexState] = useState<"building" | "failed">();
  const [reindexError, setReindexError] = useState<KnowledgeFailure>();
  const [reindexNotice, setReindexNotice] = useState("");
  const searchAbort = useRef<AbortController | null>(null);
  const detailAbort = useRef<AbortController | null>(null);
  const composing = useRef(false);
  const documentForm = useRef<HTMLFormElement>(null);
  const normalized = normalizeScopeForArea(draft.area, draft.scope, activeCharacterId);
  const scopeLocked = Boolean(editing) || draft.area === "self" || draft.area === "infrastructure";
  const scopeValue = draft.area === "self" ? "character" : draft.area === "infrastructure" ? "owner_shared" : draft.scope;

  useEffect(() => {
    const controller = new AbortController();
    setLoadError(undefined);
    const requests = [
      knowledgeApi.listDocuments({ character_id: activeCharacterId, include_expired: true, limit: 200 }, controller.signal)
        .then(({ items }) => { if (!controller.signal.aborted) setDocuments(items); }),
      knowledgeApi.listTargets(controller.signal)
        .then(({ items }) => { if (!controller.signal.aborted) setTargets(items); }),
      knowledgeApi.indexStatus(controller.signal)
        .then((index) => { if (!controller.signal.aborted) setStatus(index); }),
    ];
    for (const request of requests) {
      void request.catch((error: unknown) => {
        if (!controller.signal.aborted) setLoadError(knowledgeFailure(error, t("knowledge.error.load"), t));
      });
    }
    return () => controller.abort();
  }, [activeCharacterId, revision, t]);

  useEffect(() => () => {
    searchAbort.current?.abort();
    detailAbort.current?.abort();
  }, []);

  function clearSearch() {
    searchAbort.current?.abort();
    setSearching(false);
    setResult(undefined);
    setSearchError(undefined);
  }

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = query.trim();
    if (composing.current || !text || !areas.length || (scopeMode === "character_only" && !activeCharacterId)) return;
    clearSearch();
    const controller = new AbortController();
    searchAbort.current = controller;
    setSearching(true);
    try {
      const found = await knowledgeApi.search({
        query: text, areas, scope_mode: scopeMode, max_token_budget: tokenBudget,
        character_id: scopeMode === "shared_only" ? null : activeCharacterId,
      }, controller.signal);
      if (!controller.signal.aborted) setResult(found);
    } catch (error) {
      if (!controller.signal.aborted) setSearchError(knowledgeFailure(error, t("knowledge.error.search"), t));
    } finally {
      if (!controller.signal.aborted) setSearching(false);
    }
  }

  function editDocument(document: KnowledgeDocument) {
    setEditing(document);
    setDocumentNames((names) => ({ ...names, [document.id]: document.title }));
    setDraft({
      area: document.area, scope: document.scope_kind, title: document.title, body: document.body,
      citation: document.citation, targetIds: document.target_ids,
    });
  }

  async function openDocument(id: string) {
    detailAbort.current?.abort();
    const controller = new AbortController();
    detailAbort.current = controller;
    setOperation("open");
    setDocumentError(undefined);
    setNotice("");
    try {
      const detail = await knowledgeApi.getDocument(id, activeCharacterId, controller.signal);
      if (!controller.signal.aborted) {
        editDocument(detail.document);
        documentForm.current?.querySelector("input")?.focus();
      }
    } catch (error) {
      if (!controller.signal.aborted) setDocumentError(knowledgeFailure(error, t("knowledge.error.open"), t));
    } finally {
      if (!controller.signal.aborted) setOperation(undefined);
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!normalized || operation || !draft.title.trim() || !draft.body.trim()) return;
    const fields = {
      title: draft.title.trim(), body: draft.body, citation: draft.citation.trim(),
      target_ids: draft.area === "infrastructure" ? draft.targetIds : [],
    };
    setOperation("save");
    setDocumentError(undefined);
    setNotice("");
    try {
      if (editing) {
        editDocument(await knowledgeApi.updateDocument(editing.id, { ...fields, expected_version: editing.version }, activeCharacterId));
      } else {
        const created = await knowledgeApi.createDocument({ ...fields, ...normalized, area: draft.area });
        editDocument(created.document);
        setSpace(created.index_state);
        setStatus(created.index_lag);
      }
      clearSearch();
      setRevision((value) => value + 1);
      setNotice(t("knowledge.documents.saved"));
    } catch (error) {
      setDocumentError(knowledgeFailure(error, t("knowledge.error.save"), t));
    } finally {
      setOperation(undefined);
    }
  }

  async function remove() {
    if (!editing || operation) return;
    setOperation("delete");
    setDocumentError(undefined);
    setNotice("");
    try {
      await knowledgeApi.deleteDocument(editing.id, editing.version, activeCharacterId);
      setEditing(undefined);
      setDraft(initialDraft);
      clearSearch();
      setRevision((value) => value + 1);
      setNotice(t("knowledge.documents.deleted"));
    } catch (error) {
      setDocumentError(knowledgeFailure(error, t("knowledge.error.delete"), t));
    } finally {
      setOperation(undefined);
    }
  }

  async function registerTarget(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (operation || !targetName.trim()) return;
    setOperation("target");
    setDocumentError(undefined);
    setNotice("");
    try {
      const target = await knowledgeApi.createTarget({ name: targetName.trim(), kind: targetKind });
      setTargets((items) => [...items, target]);
      setDraft((value) => value.area === "infrastructure" ? { ...value, targetIds: [...value.targetIds, target.id] } : value);
      setTargetName("");
      setNotice(t("knowledge.documents.targetRegistered"));
    } catch (error) {
      setDocumentError(knowledgeFailure(error, t("knowledge.error.targetCreate"), t));
    } finally {
      setOperation(undefined);
    }
  }

  async function reindex(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (reindexState === "building") return;
    const count = Number(dimensions ?? activeSpace?.dimensions);
    if (!Number.isInteger(count) || count < 1 || count > 16000) return;
    setReindexState("building");
    setReindexError(undefined);
    setReindexNotice("");
    try {
      setSpace(await knowledgeApi.reindex({ dimensions: count, metric: activeSpace?.metric }));
      setReindexState(undefined);
      setReindexNotice(t("knowledge.index.reindexComplete"));
    } catch (error) {
      setReindexState("failed");
      setReindexError(knowledgeFailure(error, t("knowledge.error.reindex"), t));
    } finally {
      setRevision((value) => value + 1);
    }
  }

  const banner = status && formatIndexBannerState(status, reindexState);
  const activeSpace = space?.id === status?.space_id ? space : null;
  return (
    <div className="memory-view knowledge-view">
      <section className="provider-section" aria-label={t("knowledge.index.sectionAria")}>
        <h2>{t("knowledge.index.title")}</h2>
        {loadError && (
          <>
            <FailureMessage problem={loadError} />
            <Button type="button" size="sm" hug onClick={() => setRevision((value) => value + 1)}>{t("knowledge.index.reload")}</Button>
          </>
        )}
        <div aria-live="polite" data-async-state={reindexState === "building" ? "reindexing" : status ? "success" : loadError?.state ?? "loading"}>
          {banner && <p data-index-state={banner.tone}>{banner.label}</p>}
          {status ? (
            <>
              {status.space_id && <p className="provider-meta">{t("knowledge.index.activeSpace", {
                detail: activeSpace
                  ? [activeSpace.provider_id, activeSpace.model, t("knowledge.index.dimensions", { dimensions: activeSpace.dimensions })].join(" · ")
                  : status.space_id,
              })}</p>}
              <p className="provider-meta">{t("knowledge.index.vectorProgress", {
                pending: status.pending_chunks,
                indexed: status.indexed_chunks,
                total: status.total_chunks,
              })}</p>
              <p className="provider-meta">{t("knowledge.index.ftsUnavailable")}</p>
            </>
          ) : !loadError && <p>{t("knowledge.index.loading")}</p>}
          {reindexNotice && <p>{reindexNotice}</p>}
        </div>
        {reindexError && <FailureMessage problem={reindexError} />}
        <form className="knowledge-controls" onSubmit={reindex}>
          <label>{t("knowledge.index.dimensionsLabel")} <input type="number" min={1} max={16000} required
            value={dimensions ?? activeSpace?.dimensions ?? ""} disabled={reindexState === "building"}
            onChange={(event) => setDimensions(event.target.value)} /></label>
          <Button type="submit" variant="primary" size="sm" disabled={!status || reindexState === "building"}>{t("knowledge.index.reindex")}</Button>
        </form>
      </section>

      <section className="provider-section memory-panel" aria-label={t("knowledge.search.sectionAria")}>
        <h2>{t("knowledge.search.title")}</h2>
        <form className="memory-search" onSubmit={search}>
          <label>{t("knowledge.search.queryLabel")}
            <input type="search" required value={query} maxLength={4000}
              onChange={(event) => setQuery(event.target.value)}
              onCompositionStart={() => { composing.current = true; }}
              onCompositionEnd={() => { composing.current = false; }}
              onKeyDown={(event) => {
                if (event.key === "Enter" && (event.nativeEvent.isComposing || composing.current || event.keyCode === 229)) event.preventDefault();
              }} />
          </label>
          <label>{t("knowledge.search.scopeLabel")}
            <select value={scopeMode} onChange={(event) => { setScopeMode(event.target.value as ScopeMode); clearSearch(); }}>
              <option value="active_context">{t("knowledge.search.scope.activeContext")}</option>
              <option value="shared_only">{t("knowledge.search.scope.sharedOnly")}</option>
              <option value="character_only" disabled={!activeCharacterId}>{t("knowledge.search.scope.characterOnly")}</option>
            </select>
          </label>
          <Button type="submit" variant="primary" size="sm" disabled={searching || !query.trim() || !areas.length}>{t("knowledge.search.submit")}</Button>
        </form>
        <fieldset className="knowledge-controls">
          <legend>{t("knowledge.search.areasLegend")}</legend>
          {areaOptions.map(([area, label]) => (
            <label key={area}><input type="checkbox" checked={areas.includes(area)} onChange={(event) => {
              setAreas(event.target.checked ? [...areas, area] : areas.filter((item) => item !== area));
              clearSearch();
            }} /> {label}</label>
          ))}
        </fieldset>
        <p className="provider-meta" aria-live="polite">{t("knowledge.search.tokenBudget", {
          used: result?.total_tokens ?? 0,
          budget: tokenBudget,
        })}</p>
        {searchError && <FailureMessage problem={searchError} />}
        {searching && <p data-async-state="loading" role="status">{t("knowledge.search.loading")}</p>}
        {result?.degraded && <p data-async-state="degraded" role="status">{t("knowledge.search.degraded")}</p>}
        {result?.hits.length === 0 && <p data-async-state="empty" role="status">{t("knowledge.search.empty")}</p>}
        {result?.hits.map((hit) => <SearchCard key={hit.chunk_id} hit={hit} targets={targets}
          disabled={Boolean(operation)} timeZone={timeZone}
          onOpen={() => void openDocument(hit.document_id)} />)}
      </section>

      <section className="provider-section memory-panel" aria-label={t("knowledge.documents.sectionAria")}>
        <h2>{t("knowledge.documents.title")}</h2>
        {!documents && !loadError && <p role="status" data-async-state="loading">{t("knowledge.documents.loading")}</p>}
        {documents?.length === 0 && <p data-async-state="empty">{t("knowledge.documents.empty")}</p>}
        {!!documents?.length && (
          <label className="knowledge-controls">{t("knowledge.documents.registeredLabel")}
            <select value={editing?.id ?? ""} disabled={Boolean(operation)} onChange={(event) => {
              if (event.target.value) void openDocument(event.target.value);
              else { setEditing(undefined); setDraft(initialDraft); }
            }}>
              <option value="">{t("knowledge.documents.newDocument")}</option>
              {documents.map((item) => <option key={item.id} value={item.id}>
                {documentNames[item.id] ?? [areaLabels[item.area], scopeLabels[item.scope_kind], formatDateTimeInZone(item.updated_at, timeZone), item.id.slice(0, 8)].join(" · ")}
              </option>)}
            </select>
          </label>
        )}
        <form ref={documentForm} className="knowledge-editor" onSubmit={save}>
          <label>{t("knowledge.documents.titleLabel")} <input required value={draft.title} onChange={(event) => setDraft({ ...draft, title: event.target.value })} /></label>
          <label>{t("knowledge.documents.areaLabel")}
            <select value={draft.area} disabled={Boolean(editing)} onChange={(event) => setDraft({
              ...draft, area: event.target.value as KnowledgeArea, targetIds: [],
            })}>
              {areaOptions.map(([area, label]) => <option key={area} value={area}>{label}</option>)}
            </select>
          </label>
          <label>{t("knowledge.documents.scopeLabel")}
            <select value={scopeValue} disabled={scopeLocked} onChange={(event) => setDraft({ ...draft, scope: event.target.value as KnowledgeScope })}>
              {scopeOptions.map(([scope, label]) => <option key={scope} value={scope}>{label}</option>)}
            </select>
          </label>
          {draft.area === "infrastructure" && <label>{t("knowledge.documents.targetsLabel")}
            <select multiple value={draft.targetIds} onChange={(event) => setDraft({
              ...draft, targetIds: Array.from(event.target.selectedOptions, (option) => option.value),
            })}>
              {targets.map((target) => <option key={target.id} value={target.id}>{target.name}</option>)}
            </select>
          </label>}
          {!normalized && <p className="provider-meta">{t("knowledge.documents.characterRequired")}</p>}
          <label className="knowledge-wide">{t("knowledge.documents.bodyLabel")}
            <textarea rows={5} required value={draft.body} onChange={(event) => setDraft({ ...draft, body: event.target.value })} />
          </label>
          <label className="knowledge-wide">{t("knowledge.documents.citationLabel")}
            <input value={draft.citation} onChange={(event) => setDraft({ ...draft, citation: event.target.value })} />
          </label>
          <div className="knowledge-editor-actions">
            <Button type="submit" variant="primary" size="sm" disabled={!normalized || Boolean(operation)}>{editing ? t("knowledge.documents.saveChanges") : t("knowledge.documents.create")}</Button>
            {editing && <Button type="button" variant="ghost" size="sm" disabled={Boolean(operation)} onClick={() => void remove()}>{t("knowledge.documents.delete")}</Button>}
          </div>
        </form>
        <form className="knowledge-controls" aria-label={t("knowledge.documents.targetFormAria")} onSubmit={registerTarget}>
          <label>{t("knowledge.documents.targetNameLabel")} <input required value={targetName} onChange={(event) => setTargetName(event.target.value)} /></label>
          <label>{t("knowledge.documents.targetKindLabel")}
            <select value={targetKind} onChange={(event) => setTargetKind(event.target.value as TargetInput["kind"])}>
              {Object.entries(targetKindLabelKeys).map(([kind, key]) => <option key={kind} value={kind}>{t(key)}</option>)}
            </select>
          </label>
          <Button type="submit" variant="primary" size="sm" disabled={Boolean(operation)}>{t("knowledge.documents.registerTarget")}</Button>
        </form>
        {operation && <p data-async-state="loading" role="status">{t("knowledge.documents.processing")}</p>}
        {notice && <p role="status">{notice}</p>}
        {documentError && <FailureMessage problem={documentError} />}
      </section>
    </div>
  );
}
