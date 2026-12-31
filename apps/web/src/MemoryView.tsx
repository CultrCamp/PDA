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

function errorText(reason: unknown): string {
  return reason instanceof ChatRequestError
    ? `${reason.code}: ${reason.message}`
    : "기억을 불러오지 못했습니다.";
}

export type MemoryPanelScope =
  | { kind: "shared" }
  | { kind: "character"; characterId: string; characterName?: string };

type MemoryScopeConfig = {
  heading: string;
  description: string;
  params: Record<string, string>;
};

function memoryScopeConfig(scope: MemoryPanelScope | undefined): MemoryScopeConfig {
  if (scope?.kind === "character") {
    return {
      heading: `캐릭터 기억${scope.characterName ? ` · ${scope.characterName}` : ""}`,
      description: "이 캐릭터의 경험·감정·관계·자기 기억만 조회합니다. 공통 기억과 다른 캐릭터의 기억은 보이지 않습니다.",
      params: { character_id: scope.characterId },
    };
  }
  if (scope?.kind === "shared") {
    return {
      heading: "공통 기억",
      description: "모든 캐릭터가 공유하는 사용자 정보·업무·지식 기억만 조회합니다.",
      params: { scope: "owner_shared", include_shared: "true" },
    };
  }
  return {
    heading: "기억",
    description: "공유 기억과 현재 활성 캐릭터의 기억만 조회합니다. 다른 캐릭터의 기억은 기본적으로 보이지 않습니다.",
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

  const config = memoryScopeConfig(scope);
  function scopedPath(path: string, extra: Record<string, string> = {}) {
    const params = new URLSearchParams({ ...config.params, ...extra });
    return params.size ? `${path}?${params}` : path;
  }

  const load = useCallback(async () => {
    const params = new URLSearchParams({ limit: "50", ...memoryScopeConfig(scope).params });
    if (query.trim()) params.set("query", query.trim());
    if (layer) params.set("layer", layer);
    if (type) params.set("type", type);
    if (area) params.set("area", area);
    const page = await chatRequest<{ items: MemoryRecord[] }>(`/memories?${params.toString()}`);
    setItems(page.items);
  }, [query, layer, type, area, scope]);

  useEffect(() => {
    void load().catch((reason) => setError(errorText(reason)));
  }, [load]);

  async function search(event: FormEvent) {
    event.preventDefault();
    setError("");
    setFeedback("");
    setBusy(true);
    try {
      await load();
    } catch (reason) {
      setError(errorText(reason));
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
      setError(errorText(reason));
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
      setFeedback("기억을 수정했습니다.");
    } catch (reason) {
      setError(errorText(reason));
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
      setFeedback(updated.pinned ? "기억을 고정했습니다." : "고정을 해제했습니다.");
    } catch (reason) {
      setError(errorText(reason));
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
      setFeedback("기억을 삭제했습니다.");
    } catch (reason) {
      setError(errorText(reason));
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
      setFeedback("기억을 JSON으로 내보냈습니다.");
    } catch (reason) {
      setError(errorText(reason));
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
        <label>검색<input maxLength={500} value={query} onChange={(event) => setQuery(event.target.value)} /></label>
        <label>계층<select value={layer} onChange={(event) => setLayer(event.target.value)}><option value="">전체</option>{LAYERS.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
        <label>유형<select value={type} onChange={(event) => setType(event.target.value)}><option value="">전체</option>{TYPES.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
        <label>영역<select value={area} onChange={(event) => setArea(event.target.value)}><option value="">전체</option>{AREAS.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
        <Button type="submit" variant="primary" size="sm" disabled={busy}>{busy ? "조회 중…" : "검색"}</Button>
        <Button type="button" size="sm" disabled={busy} onClick={() => void exportAll()}>이 범위 JSON 내보내기</Button>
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
              {item.pinned ? "📌 " : ""}{item.content} · {item.layer}/{item.type}/{item.area} · {item.scope_kind === "owner_shared" ? "공유" : "캐릭터"} · {item.fact_kind} · v{item.version}
            </Button>
          </li>
        ))}
        {items.length === 0 && <li>조건에 맞는 기억이 없습니다.</li>}
      </ul>

      {selected && (
        <div className="memory-detail" aria-label="기억 상세">
          <h4>기억 상세</h4>
          <dl className="character-meta">
            <dt>범위</dt><dd>{selected.scope_kind === "owner_shared" ? "공유" : `캐릭터 ${selected.character_id}`}</dd>
            <dt>분류</dt><dd>{selected.layer} / {selected.type} / {selected.area} / {selected.fact_kind}</dd>
            <dt>중요도·신뢰도</dt><dd>{selected.importance} · {selected.confidence}</dd>
            <dt>상태</dt><dd>{selected.status}{selected.pinned ? " · 고정" : ""} · v{selected.version}</dd>
            <dt>출처</dt><dd><ul aria-label="기억 출처">
              {selected.sources.map((source, index) => (
                <li key={index}>
                  {source.source_kind}
                  {source.source_character_id && ` · 캐릭터 ${source.source_character_id}`}
                  {source.source_time && <> · <time dateTime={source.source_time}>{formatDateTimeInZone(source.source_time, timeZone)}</time></>}
                  {source.source_deleted ? " · 원문 삭제됨" :
                    source.source_kind === "conversation" && !source.conversation_id ? " · 원문 접근 제한" :
                    source.citation_label ? ` · ${source.citation_label}` : ""}
                </li>
              ))}
              {selected.sources.length === 0 && <li>없음</li>}
            </ul></dd>
          </dl>
          <form className="character-create-form" onSubmit={(event) => void save(event)}>
            <label>내용<textarea rows={4} maxLength={4000} value={content} onChange={(event) => setContent(event.target.value)} /></label>
            <label>계층<select value={editLayer} onChange={(event) => setEditLayer(event.target.value)}>{LAYERS.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
            <label>사실 종류<select value={factKind} onChange={(event) => setFactKind(event.target.value)}>{FACT_KINDS.map((value) => <option key={value} value={value}>{value}</option>)}</select></label>
            <label>중요도<input type="number" min={0} max={1} step={0.05} value={importance} onChange={(event) => setImportance(Number(event.target.value))} /></label>
            <label>신뢰도<input type="number" min={0} max={1} step={0.05} value={confidence} onChange={(event) => setConfidence(Number(event.target.value))} /></label>
            <div className="character-motion-row">
              <Button type="submit" variant="primary" size="sm" disabled={busy}>기억 저장</Button>
              <Button type="button" size="sm" disabled={busy} onClick={() => void togglePin()}>{selected.pinned ? "고정 해제" : "고정"}</Button>
              <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => void remove()}>삭제</Button>
            </div>
          </form>
          <h4>수정 이력</h4>
          <ul>
            {history.map((revision) => (
              <li key={revision.id}><time dateTime={revision.created_at}>{formatDateTimeInZone(revision.created_at, timeZone)}</time> · {revision.actor} · {revision.fact_kind} · {revision.reason || "사유 없음"} · {revision.content}</li>
            ))}
          </ul>
          <h4>링크</h4>
          <ul>
            {links.map((link) => (
              <li key={link.id}>{link.kind} · {link.from_memory_id} → {link.to_memory_id}</li>
            ))}
            {links.length === 0 && <li>연결된 기억이 없습니다.</li>}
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
        if (!controller.signal.aborted) setRetentionError(errorText(reason));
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
      setRetentionFeedback("보존 설정을 저장했습니다. 다음 원문부터 적용되며 기존 원문 만료 시각도 다시 계산합니다.");
    } catch (reason) {
      setRetentionError(errorText(reason));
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
      setRetentionError(errorText(reason));
    } finally {
      setEphemeralBusy(false);
    }
  }

  return (
    <>
      <section className="provider-section" aria-label="원문 보존 기간">
        <h2>원문 보존 기간</h2>
        <p>
          대화 원문은 선택한 기간이 지나면 삭제되고, 추출된 기억은 별도로 보존됩니다.
          원문이 만료되면 기억의 출처는 비식별 포인터와 시각만 남습니다.
        </p>
        {retentionError && <p role="alert">{retentionError}</p>}
        {retentionFeedback && <p role="status">{retentionFeedback}</p>}
        {retention && (
          <form className="character-create-form" onSubmit={(event) => void submitRetention(event)}>
            <label>
              원문 보존 기간(일)
              <input
                type="number"
                min={1}
                max={3650}
                value={retentionDays}
                onChange={(event) => setRetentionDays(Number(event.target.value))}
              />
            </label>
            <label>
              대화 아카이브 기간(일, 비우면 자동 아카이브 안 함)
              <input
                type="number"
                min={1}
                max={3650}
                value={archiveDays}
                onChange={(event) => setArchiveDays(event.target.value)}
              />
            </label>
            <Button type="submit" variant="primary" size="sm" hug disabled={retentionBusy}>{retentionBusy ? "저장 중…" : "보존 설정 저장"}</Button>
            <p>
              제어 가능한 삭제 범위: {retention.controllable_deletion_scope.join(", ")} (v{retention.version})
            </p>
            <p>{retention.external_retention_note}</p>
            <p>{retention.backup_delay_note}</p>
          </form>
        )}
      </section>

      <section className="provider-section" aria-label="임시 모드 설정">
        <h2>임시 대화 설정</h2>
        <p>
          임시 대화는 저장·학습하지 않으며 재시작하면 복구되지 않습니다. 임시 모드에서도
          기존 기억 조회 여부를 선택할 수 있습니다.
        </p>
        {ephemeral?.active ? (
          <label className="ephemeral-recall">
            <input
              type="checkbox"
              checked={ephemeral.recall_existing_memories}
              disabled={ephemeralBusy}
              onChange={(event) => void toggleRecall(event.target.checked)}
            />
            임시 대화에서 기존 기억 조회
          </label>
        ) : (
          <p>현재 임시 대화가 아닙니다.</p>
        )}
      </section>
    </>
  );
}

export function MemoryView() {
  const context = useKnowledgeCharacter(true);
  return (
    <div className="memory-view">
      <RetentionSettings />
      <section className="provider-section" aria-label="기억 검색">
        <h2>기억</h2>
        {!context ? <p role="status">활성 캐릭터를 확인하는 중입니다.</p> :
          context.error ? <p role="alert">{context.error.message}</p> :
          <MemoryPanel key={context.id ?? "shared"} />}
      </section>
    </div>
  );
}
