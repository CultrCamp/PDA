import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ChatRequestError, chatRequest } from "./chat";
import { notifyAuthDenied } from "./navigation";
import type { CharacterBundle } from "./characters";
import {
  areaLabels, formatIndexBannerState, formatProvenanceMeta, isExpiringSoon, knowledgeApi, scopeLabels,
  normalizeScopeForArea,
} from "./knowledge";
import type {
  DocumentSummary, EmbeddingSpace, IndexStatus, KnowledgeArea, KnowledgeDocument, KnowledgeScope,
  ScopeMode, SearchHit, SearchResult, Target, TargetInput,
} from "./knowledge";
import { Button } from "./ui/primitives";

const areaOptions = Object.entries(areaLabels) as [KnowledgeArea, string][];
const scopeOptions = Object.entries(scopeLabels) as [KnowledgeScope, string][];
const targetKinds: Record<TargetInput["kind"], string> = {
  host: "호스트", service: "서비스", container: "컨테이너", database: "데이터베이스",
  network: "네트워크", endpoint: "엔드포인트",
};
const conflictLabels = { contradicts: "충돌", supersedes: "대체", merges: "병합", related: "관련" };
const dependencyLabels = {
  depends_on: "의존", routes_to: "라우팅", backs_up: "백업", monitors: "감시", hosted_on: "호스팅",
};
const dateFormat = new Intl.DateTimeFormat("ko-KR", { dateStyle: "medium", timeStyle: "short" });
const tokenBudget = 2400;

type Failure = { state: "error" | "permission_denied"; message: string };
function failure(error: unknown, fallback: string): Failure {
  if (error instanceof ChatRequestError) {
    if (error.status === 401 || error.status === 403) {
      return { state: "permission_denied", message: "지식 접근 권한이 없습니다." };
    }
    if (error.code !== "request_error") return { state: "error", message: error.message };
  }
  return { state: "error", message: fallback };
}

export function useKnowledgeCharacter(enabled: boolean) {
  const [context, setContext] = useState<{ id: string | null; error: Failure | null }>();
  useEffect(() => {
    if (!enabled) {
      setContext(undefined);
      return;
    }
    const controller = new AbortController();
    let refreshing = false;
    async function refresh() {
      if (refreshing || document.hidden) return;
      refreshing = true;
      try {
        const character = await chatRequest<CharacterBundle>("/characters/active", { signal: controller.signal });
        if (!controller.signal.aborted) setContext({ id: character.id, error: null });
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof ChatRequestError && (error.status === 404 || error.code === "character_mapping_required")) {
          setContext({ id: null, error: null });
        } else {
          const problem = failure(error, "활성 캐릭터를 확인하지 못했습니다.");
          if (problem.state === "permission_denied") notifyAuthDenied();
          setContext({ id: null, error: problem });
        }
      } finally {
        refreshing = false;
      }
    }
    void refresh();
    const timer = window.setInterval(() => void refresh(), 4000);
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      controller.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [enabled]);
  return context;
}

function FailureMessage({ problem }: { problem: Failure }) {
  return <p className="provider-error" role="alert" data-async-state={problem.state}>{problem.message}</p>;
}

function SearchCard({ hit, targets, onOpen, disabled }: {
  hit: SearchHit; targets: Target[]; onOpen: () => void; disabled: boolean;
}) {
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
            {expiringSoon ? "만료 임박" : "만료"}{" "}
            <time dateTime={expiresAt}>{dateFormat.format(new Date(expiresAt))}</time>
          </span>
        )}
        {hit.conflicts.map((conflict) => (
          <span key={conflict.id} data-warning={conflict.resolution_state === "open"}>
            {conflictLabels[conflict.kind]} · {{ open: "미해결", resolved: "해결됨", dismissed: "기각됨" }[conflict.resolution_state]}
            {conflict.note && " · " + conflict.note}
          </span>
        ))}
      </div>
      <p className="provider-meta">
        {meta.source} · {meta.timestampLabel} <time dateTime={meta.timestamp}>{dateFormat.format(new Date(meta.timestamp))}</time>
      </p>
      <p className="provider-meta">FTS {hit.fts_rank ?? "—"} · 벡터 {hit.vector_rank ?? "—"} · RRF {hit.rrf_score.toFixed(4)}</p>
      {hit.area === "infrastructure" && (
        <div className="knowledge-pills">
          {hit.targets.flatMap(({ target, depends_on, depended_by }) => [
            <span key={target.id}>대상 · {target.name}</span>,
            ...depends_on.map((edge) => <span key={target.id + edge.id}>{dependencyLabels[edge.kind]} → {targetName(edge.to_target_id)}</span>),
            ...depended_by.map((edge) => <span key={target.id + edge.id}>{dependencyLabels[edge.kind]} ← {targetName(edge.from_target_id)}</span>),
          ])}
        </div>
      )}
      <Button type="button" size="sm" hug disabled={disabled} onClick={onOpen}>문서 열기</Button>
    </article>
  );
}

const initialDraft = {
  area: "knowledge" as KnowledgeArea, scope: "owner_shared" as KnowledgeScope,
  title: "", body: "", citation: "", targetIds: [] as string[],
};

export function KnowledgeView({ activeCharacterId }: { activeCharacterId: string | null }) {
  const [documents, setDocuments] = useState<DocumentSummary[]>();
  const [targets, setTargets] = useState<Target[]>([]);
  const [status, setStatus] = useState<IndexStatus>();
  const [space, setSpace] = useState<EmbeddingSpace | null>(null);
  const [loadError, setLoadError] = useState<Failure>();
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState("");
  const [areas, setAreas] = useState<KnowledgeArea[]>(areaOptions.map(([area]) => area));
  const [scopeMode, setScopeMode] = useState<ScopeMode>("active_context");
  const [result, setResult] = useState<SearchResult>();
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState<Failure>();
  const [draft, setDraft] = useState(initialDraft);
  const [editing, setEditing] = useState<KnowledgeDocument>();
  const [documentNames, setDocumentNames] = useState<Record<string, string>>({});
  const [operation, setOperation] = useState<"open" | "save" | "delete" | "target">();
  const [documentError, setDocumentError] = useState<Failure>();
  const [notice, setNotice] = useState("");
  const [targetName, setTargetName] = useState("");
  const [targetKind, setTargetKind] = useState<TargetInput["kind"]>("service");
  const [dimensions, setDimensions] = useState<string>();
  const [reindexState, setReindexState] = useState<"building" | "failed">();
  const [reindexError, setReindexError] = useState<Failure>();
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
        if (!controller.signal.aborted) setLoadError(failure(error, "지식 정보를 불러오지 못했습니다."));
      });
    }
    return () => controller.abort();
  }, [activeCharacterId, revision]);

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
      if (!controller.signal.aborted) setSearchError(failure(error, "지식을 검색하지 못했습니다."));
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
      if (!controller.signal.aborted) setDocumentError(failure(error, "문서를 열지 못했습니다."));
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
      setNotice("문서를 저장했습니다.");
    } catch (error) {
      setDocumentError(failure(error, "문서를 저장하지 못했습니다."));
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
      setNotice("문서를 삭제했습니다.");
    } catch (error) {
      setDocumentError(failure(error, "문서를 삭제하지 못했습니다."));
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
      setNotice("인프라 대상을 등록했습니다.");
    } catch (error) {
      setDocumentError(failure(error, "인프라 대상을 등록하지 못했습니다."));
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
      setReindexNotice("재색인을 완료했습니다.");
    } catch (error) {
      setReindexState("failed");
      setReindexError(failure(error, "재색인을 완료하지 못했습니다."));
    } finally {
      setRevision((value) => value + 1);
    }
  }

  const banner = status && formatIndexBannerState(status, reindexState);
  const activeSpace = space?.id === status?.space_id ? space : null;
  return (
    <div className="memory-view knowledge-view">
      <section className="provider-section" aria-label="색인 상태">
        <h2>지식 색인</h2>
        {loadError && (
          <>
            <FailureMessage problem={loadError} />
            <Button type="button" size="sm" hug onClick={() => setRevision((value) => value + 1)}>다시 불러오기</Button>
          </>
        )}
        <div aria-live="polite" data-async-state={reindexState === "building" ? "reindexing" : status ? "success" : loadError?.state ?? "loading"}>
          {banner && <p data-index-state={banner.tone}>{banner.label}</p>}
          {status ? (
            <>
              {status.space_id && <p className="provider-meta">활성 공간 · {activeSpace
                ? [activeSpace.provider_id, activeSpace.model, activeSpace.dimensions + "차원"].join(" · ")
                : status.space_id}</p>}
              <p className="provider-meta">벡터 대기 {status.pending_chunks} · 완료 {status.indexed_chunks}/{status.total_chunks}</p>
              <p className="provider-meta">FTS 대기 · 정보 없음 / 지연 시간(초) · 정보 없음</p>
            </>
          ) : !loadError && <p>색인 상태를 불러오는 중입니다.</p>}
          {reindexNotice && <p>{reindexNotice}</p>}
        </div>
        {reindexError && <FailureMessage problem={reindexError} />}
        <form className="knowledge-controls" onSubmit={reindex}>
          <label>임베딩 차원 <input type="number" min={1} max={16000} required
            value={dimensions ?? activeSpace?.dimensions ?? ""} disabled={reindexState === "building"}
            onChange={(event) => setDimensions(event.target.value)} /></label>
          <Button type="submit" variant="primary" size="sm" disabled={!status || reindexState === "building"}>재색인</Button>
        </form>
      </section>

      <section className="provider-section memory-panel" aria-label="지식 검색">
        <h2>지식 검색</h2>
        <form className="memory-search" onSubmit={search}>
          <label>검색어
            <input type="search" required value={query} maxLength={4000}
              onChange={(event) => setQuery(event.target.value)}
              onCompositionStart={() => { composing.current = true; }}
              onCompositionEnd={() => { composing.current = false; }}
              onKeyDown={(event) => {
                if (event.key === "Enter" && (event.nativeEvent.isComposing || composing.current || event.keyCode === 229)) event.preventDefault();
              }} />
          </label>
          <label>검색 범위
            <select value={scopeMode} onChange={(event) => { setScopeMode(event.target.value as ScopeMode); clearSearch(); }}>
              <option value="active_context">활성 캐릭터와 공유</option>
              <option value="shared_only">공유만</option>
              <option value="character_only" disabled={!activeCharacterId}>캐릭터만</option>
            </select>
          </label>
          <Button type="submit" variant="primary" size="sm" disabled={searching || !query.trim() || !areas.length}>검색</Button>
        </form>
        <fieldset className="knowledge-controls">
          <legend>검색 영역</legend>
          {areaOptions.map(([area, label]) => (
            <label key={area}><input type="checkbox" checked={areas.includes(area)} onChange={(event) => {
              setAreas(event.target.checked ? [...areas, area] : areas.filter((item) => item !== area));
              clearSearch();
            }} /> {label}</label>
          ))}
        </fieldset>
        <p className="provider-meta" aria-live="polite">검색 결과 토큰 {result?.total_tokens ?? 0}/{tokenBudget}</p>
        {searchError && <FailureMessage problem={searchError} />}
        {searching && <p data-async-state="loading" role="status">지식을 검색하는 중입니다.</p>}
        {result?.degraded && <p data-async-state="degraded" role="status">벡터 검색을 사용할 수 없어 전문 검색 결과만 표시합니다.</p>}
        {result?.hits.length === 0 && <p data-async-state="empty" role="status">검색 결과가 없습니다.</p>}
        {result?.hits.map((hit) => <SearchCard key={hit.chunk_id} hit={hit} targets={targets}
          disabled={Boolean(operation)} onOpen={() => void openDocument(hit.document_id)} />)}
      </section>

      <section className="provider-section memory-panel" aria-label="문서 관리">
        <h2>문서 관리</h2>
        {!documents && !loadError && <p role="status" data-async-state="loading">문서를 불러오는 중입니다.</p>}
        {documents?.length === 0 && <p data-async-state="empty">등록된 문서가 없습니다.</p>}
        {!!documents?.length && (
          <label className="knowledge-controls">등록 문서
            <select value={editing?.id ?? ""} disabled={Boolean(operation)} onChange={(event) => {
              if (event.target.value) void openDocument(event.target.value);
              else { setEditing(undefined); setDraft(initialDraft); }
            }}>
              <option value="">새 문서</option>
              {documents.map((item) => <option key={item.id} value={item.id}>
                {documentNames[item.id] ?? [areaLabels[item.area], scopeLabels[item.scope_kind], dateFormat.format(new Date(item.updated_at)), item.id.slice(0, 8)].join(" · ")}
              </option>)}
            </select>
          </label>
        )}
        <form ref={documentForm} className="knowledge-editor" onSubmit={save}>
          <label>제목 <input required value={draft.title} onChange={(event) => setDraft({ ...draft, title: event.target.value })} /></label>
          <label>문서 영역
            <select value={draft.area} disabled={Boolean(editing)} onChange={(event) => setDraft({
              ...draft, area: event.target.value as KnowledgeArea, targetIds: [],
            })}>
              {areaOptions.map(([area, label]) => <option key={area} value={area}>{label}</option>)}
            </select>
          </label>
          <label>문서 범위
            <select value={scopeValue} disabled={scopeLocked} onChange={(event) => setDraft({ ...draft, scope: event.target.value as KnowledgeScope })}>
              {scopeOptions.map(([scope, label]) => <option key={scope} value={scope}>{label}</option>)}
            </select>
          </label>
          {draft.area === "infrastructure" && <label>인프라 대상
            <select multiple value={draft.targetIds} onChange={(event) => setDraft({
              ...draft, targetIds: Array.from(event.target.selectedOptions, (option) => option.value),
            })}>
              {targets.map((target) => <option key={target.id} value={target.id}>{target.name}</option>)}
            </select>
          </label>}
          {!normalized && <p className="provider-meta">캐릭터 범위 문서를 저장하려면 활성 캐릭터가 필요합니다.</p>}
          <label className="knowledge-wide">본문
            <textarea rows={5} required value={draft.body} onChange={(event) => setDraft({ ...draft, body: event.target.value })} />
          </label>
          <label className="knowledge-wide">인용
            <input value={draft.citation} onChange={(event) => setDraft({ ...draft, citation: event.target.value })} />
          </label>
          <div className="knowledge-editor-actions">
            <Button type="submit" variant="primary" size="sm" disabled={!normalized || Boolean(operation)}>{editing ? "변경 저장" : "문서 등록"}</Button>
            {editing && <Button type="button" variant="ghost" size="sm" disabled={Boolean(operation)} onClick={() => void remove()}>문서 삭제</Button>}
          </div>
        </form>
        <form className="knowledge-controls" aria-label="인프라 대상 등록" onSubmit={registerTarget}>
          <label>대상 이름 <input required value={targetName} onChange={(event) => setTargetName(event.target.value)} /></label>
          <label>대상 종류
            <select value={targetKind} onChange={(event) => setTargetKind(event.target.value as TargetInput["kind"])}>
              {Object.entries(targetKinds).map(([kind, label]) => <option key={kind} value={kind}>{label}</option>)}
            </select>
          </label>
          <Button type="submit" variant="primary" size="sm" disabled={Boolean(operation)}>대상 등록</Button>
        </form>
        {operation && <p data-async-state="loading" role="status">문서 관리 요청을 처리 중입니다.</p>}
        {notice && <p role="status">{notice}</p>}
        {documentError && <FailureMessage problem={documentError} />}
      </section>
    </div>
  );
}
