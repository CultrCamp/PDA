import { notifyAuthDenied } from "./navigation.ts";
import { t } from "./i18n/store.ts";
import { formatPercent } from "./i18n/format.ts";

export const areaLabels = {
  get personal() { return t("knowledge.area.personal"); },
  get knowledge() { return t("knowledge.area.knowledge"); },
  get infrastructure() { return t("knowledge.area.infrastructure"); },
  get external() { return t("knowledge.area.external"); },
  get self() { return t("knowledge.area.self"); },
};
export const scopeLabels = {
  get owner_shared() { return t("knowledge.scope.owner_shared"); },
  get character() { return t("knowledge.scope.character"); },
};
export type KnowledgeArea = keyof typeof areaLabels;
export type KnowledgeScope = keyof typeof scopeLabels;
export type ScopeMode = "active_context" | "shared_only" | "character_only";
type SourceKind = "conversation" | "document" | "external" | "manual" | "system";
type ConflictKind = "contradicts" | "supersedes" | "merges" | "related";
type ResolutionState = "open" | "resolved" | "dismissed";
type Metric = "cosine" | "l2" | "ip";
type SpaceState = "building" | "ready" | "active" | "failed" | "retired";
type DependencyKind = "depends_on" | "routes_to" | "backs_up" | "monitors" | "hosted_on";

type DocumentMetadata = {
  area: KnowledgeArea;
  scope_kind: KnowledgeScope;
  character_id: string | null;
  target_ids: string[];
  origin_ref: string[];
  source_kind: SourceKind;
  source_time: string | null;
  expires_at: string | null;
  fact_kind: "explicit" | "inferred" | "verified_external";
  confidence: number;
  pinned: boolean;
  status: "active" | "pending_review" | "archived" | "merged" | "deleted";
};

type DocumentContent = { title: string; body: string; citation: string };
export type DocumentCreate = Partial<DocumentMetadata> & Pick<DocumentContent, "title" | "body"> & {
  citation?: string;
  temporary?: boolean;
};
type MutableDocumentFields = Omit<DocumentMetadata, "area" | "scope_kind" | "character_id"> & DocumentContent;
export type DocumentPatch = { expected_version: number } & {
  [Field in keyof MutableDocumentFields]?: MutableDocumentFields[Field] | null;
};
export type DocumentSummary = DocumentMetadata & {
  id: string;
  owner_id: string;
  content_hash: string;
  version: number;
  created_at: string;
  updated_at: string;
  deleted_at: string | null;
};
export type KnowledgeDocument = DocumentSummary & DocumentContent;
type Tombstone = {
  entity_type: "knowledge_document" | "knowledge_chunk" | "target";
  entity_id: string;
  owner_id: string;
  deleted_at: string;
  scope: KnowledgeScope;
  version: number;
  propagation_state: "pending" | "propagated";
};

export type TargetInput = {
  kind: "host" | "service" | "container" | "database" | "network" | "endpoint";
  name: string;
  description?: string;
};
export type Target = Required<TargetInput> & { id: string; owner_id: string; created_at: string };
type DependencyInput = { to_target_id: string; kind?: DependencyKind };
export type Dependency = Required<DependencyInput> & {
  id: string; owner_id: string; from_target_id: string; created_at: string;
};
type TargetProvenance = { target: Target; depends_on: Dependency[]; depended_by: Dependency[] };
type ConflictInput = {
  to_document_id: string; kind: ConflictKind; resolution_state?: ResolutionState; note?: string;
};
type Conflict = Required<ConflictInput> & {
  id: string; owner_id: string; from_document_id: string; created_at: string;
};
type ConflictSummary = Pick<Conflict, "id" | "kind" | "resolution_state" | "note"> & {
  other_document_id: string;
};
export type Provenance = {
  source_kind: SourceKind;
  citation: string;
  source_time: string | null;
  updated_at: string;
  expires_at: string | null;
  confidence: number;
  source_ids: string[];
};
export type SearchInput = {
  query: string;
  areas?: KnowledgeArea[] | null;
  scope_mode?: ScopeMode;
  character_id?: string | null;
  max_results?: number | null;
  max_token_budget?: number | null;
};
export type SearchHit = {
  document_id: string;
  chunk_id: string;
  title: string;
  text: string;
  area: KnowledgeArea;
  scope_kind: KnowledgeScope;
  character_id: string | null;
  token_estimate: number;
  source_ids: string[];
  provenance: Provenance;
  conflicts: ConflictSummary[];
  targets: TargetProvenance[];
  index_lag: IndexStatus | null;
  fts_rank: number | null;
  vector_rank: number | null;
  rrf_score: number;
  score: number;
};
export type SearchResult = {
  hits: SearchHit[];
  degraded: boolean;
  degraded_reason: "no_active_space" | "embedding_unavailable" | null;
  index_lag: IndexStatus | null;
  embedding_space_id: string | null;
  total_tokens: number;
};
export type IndexStatus = {
  space_id: string | null;
  indexed_chunks: number;
  total_chunks: number;
  pending_chunks: number;
};
export type EmbeddingSpace = {
  id: string;
  owner_id: string;
  provider_id: string;
  model: string;
  dimensions: number;
  metric: Metric;
  space_version: number;
  index_version: number;
  state: SpaceState;
  indexed_chunks: number;
  total_chunks: number;
  last_error: string | null;
  created_at: string;
  activated_at: string | null;
  updated_at: string;
};
type ReindexInput = { dimensions: number; metric?: Metric };
type IndexedDocument = { document: KnowledgeDocument; index_lag: IndexStatus; index_state: EmbeddingSpace | null };
type DocumentDetail = { document: KnowledgeDocument; provenance: Provenance; conflicts: Conflict[]; targets: TargetProvenance[] };
type Page<T> = { items: T[] };

export function normalizeScopeForArea(
  area: KnowledgeArea, currentScope: KnowledgeScope, activeCharacterId: string | null,
): Pick<DocumentMetadata, "scope_kind" | "character_id"> | null {
  const scope_kind = area === "self" ? "character" : area === "infrastructure" ? "owner_shared" : currentScope;
  if (scope_kind === "character" && !activeCharacterId) return null;
  return { scope_kind, character_id: scope_kind === "character" ? activeCharacterId : null };
}

export function formatIndexBannerState(status: IndexStatus, state?: SpaceState) {
  if (state === "building") return { tone: "building", label: t("knowledge.index.building") };
  if (state === "failed") return { tone: "failed", label: t("knowledge.index.failed") };
  if (!status.space_id) return { tone: "no_active_space", label: t("knowledge.index.noActiveSpace") };
  if (status.pending_chunks > 0) return { tone: "lagging", label: t("knowledge.index.lagging") };
  return { tone: "ok", label: t("knowledge.index.ok") };
}

export function isExpiringSoon(expiresAt: string | null, now: Date): boolean {
  const remaining = expiresAt ? Date.parse(expiresAt) - now.getTime() : 0;
  return remaining > 0 && remaining <= 7 * 24 * 60 * 60 * 1000;
}

const sourceLabels: Record<SourceKind, string> = {
  get conversation() { return t("knowledge.source.conversation"); },
  get document() { return t("knowledge.source.document"); },
  get external() { return t("knowledge.source.external"); },
  get manual() { return t("knowledge.source.manual"); },
  get system() { return t("knowledge.source.system"); },
};

export function formatProvenanceMeta({ provenance }: Pick<SearchHit, "provenance">) {
  return {
    source: [sourceLabels[provenance.source_kind], provenance.citation].filter(Boolean).join(" · "),
    timestamp: provenance.source_time ?? provenance.updated_at,
    timestampLabel: provenance.source_time ? t("knowledge.provenance.sourceTime") : t("knowledge.provenance.updatedTime"),
    confidence: t("knowledge.provenance.confidence", { value: formatPercent(provenance.confidence) }),
  };
}

async function request<T>(path: string, options?: RequestInit, timeout?: number): Promise<T> {
  const { ChatRequestError, chatRequest } = await import("./chat.ts");
  try {
    return await chatRequest<T>("/knowledge" + path, options, timeout);
  } catch (error) {
    if (error instanceof ChatRequestError && (error.status === 401 || error.status === 403)) notifyAuthDenied();
    throw error;
  }
}

function json(method: "POST" | "PATCH", body: object, signal?: AbortSignal): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal };
}

function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const values = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value != null) values.set(key, String(value));
  }
  return values.size ? "?" + values.toString() : "";
}

const documentPath = (id: string) => "/documents/" + encodeURIComponent(id);
const targetPath = (id: string) => "/targets/" + encodeURIComponent(id);

export const knowledgeApi = {
  listDocuments: (filters: {
    area?: KnowledgeArea; scope_mode?: ScopeMode; character_id?: string | null;
    target_id?: string; include_expired?: boolean; limit?: number;
  }, signal?: AbortSignal) =>
    request<Page<DocumentSummary>>("/documents" + query(filters), { signal }),
  getDocument: (id: string, character_id: string | null, signal?: AbortSignal) =>
    request<DocumentDetail>(documentPath(id) + query({ character_id }), { signal }),
  createDocument: (body: DocumentCreate) =>
    request<IndexedDocument>("/documents", json("POST", body)),
  updateDocument: (id: string, body: DocumentPatch, character_id: string | null) =>
    request<KnowledgeDocument>(documentPath(id) + query({ character_id }), json("PATCH", body)),
  deleteDocument: (id: string, expected_version: number, character_id: string | null) =>
    request<Tombstone>(documentPath(id) + query({ character_id, expected_version }), { method: "DELETE" }),
  listConflicts: (id: string, character_id: string | null, signal?: AbortSignal) =>
    request<Page<Conflict>>(documentPath(id) + "/conflicts" + query({ character_id }), { signal }),
  createConflict: (id: string, body: ConflictInput, character_id: string | null) =>
    request<Conflict>(documentPath(id) + "/conflicts" + query({ character_id }), json("POST", body)),
  search: (body: SearchInput, signal?: AbortSignal) =>
    request<SearchResult>("/search", json("POST", body, signal)),
  indexStatus: (signal?: AbortSignal) => request<IndexStatus>("/index-status", { signal }),
  reindex: (body: ReindexInput) => request<EmbeddingSpace>("/embedding-spaces/reindex", json("POST", body), 120_000),
  listTargets: (signal?: AbortSignal) => request<Page<Target>>("/targets", { signal }),
  createTarget: (body: TargetInput) => request<Target>("/targets", json("POST", body)),
  deleteTarget: (id: string) => request<Tombstone>(targetPath(id), { method: "DELETE" }),
  listDependencies: (id: string, signal?: AbortSignal) =>
    request<Page<Dependency>>(targetPath(id) + "/dependencies", { signal }),
  createDependency: (id: string, body: DependencyInput) =>
    request<Dependency>(targetPath(id) + "/dependencies", json("POST", body)),
};
