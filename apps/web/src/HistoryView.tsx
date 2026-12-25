import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import {
  archiveConversation,
  attachmentContentPath,
  ChatRequestError,
  deleteConversation,
  readConversation,
  readConversationMessages,
  readConversations,
  readRetention,
  searchHistoryMessages,
} from "./chat";
import type { Conversation, Message, TurnState } from "./chat";
import {
  ATTACHMENT_KIND_LABELS,
  attachmentStatusLabel,
  formatAttachmentExpiry,
  formatAttachmentSize,
} from "./attachments.ts";
import { localDateToUtcBoundary } from "./dateRange";
import { MessageContent, WidgetScreen } from "./MessageContent";
import { navigateTo, notifyAuthDenied } from "./navigation";
import { MobileTopBar } from "./ui/shell";
import { Badge, Button, CompanionAvatar } from "./ui/primitives";

export type AsyncUiState = "loading" | "ready" | "empty" | "error" | "denied" | "stale" | "degraded";

const STATE_LABELS: Record<TurnState, string> = {
  queued: "대기 중",
  running: "진행 중(부분)",
  succeeded: "최종",
  failed: "실패",
  cancelled: "취소됨",
};

function formatLocalTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat("ko-KR", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

export interface HistoryViewProps {
  readonly conversationId?: string;
  readonly online: boolean;
  readonly backendMode: "normal" | "degraded" | "unknown";
  readonly onReturnToActive: () => void;
}

export function HistoryView({
  conversationId,
  online,
  backendMode,
  onReturnToActive,
}: HistoryViewProps) {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedConversation, setSelectedConversation] = useState<Conversation | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [query, setQuery] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [appliedFilters, setAppliedFilters] = useState<{ q: string; from: string; to: string }>({
    q: "",
    from: "",
    to: "",
  });
  const [status, setStatus] = useState<AsyncUiState>("loading");
  const [errorMessage, setErrorMessage] = useState("");
  const [reloadNonce, setReloadNonce] = useState(0);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [retentionDays, setRetentionDays] = useState(30);

  useEffect(() => {
    const controller = new AbortController();
    void readRetention(controller.signal).then(
      (setting) => {
        if (!controller.signal.aborted && Number.isFinite(setting.retention_days)) {
          setRetentionDays(setting.retention_days);
        }
      },
      () => {
        // Retention settings are optional in isolated fixtures.
      },
    );
    return () => controller.abort();
  }, []);

  async function archiveSelected() {
    if (!selectedConversation) return;
    setBusy(true);
    setFeedback("");
    setErrorMessage("");
    try {
      await archiveConversation(selectedConversation.id);
      setFeedback("대화를 아카이브했습니다. 원문은 보존 기간에 따라 정리됩니다.");
      setReloadNonce((n) => n + 1);
    } catch (error: unknown) {
      setErrorMessage(
        error instanceof ChatRequestError ? error.message : "대화를 아카이브하지 못했습니다.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function deleteSelected() {
    if (!selectedConversation) return;
    setBusy(true);
    setFeedback("");
    setErrorMessage("");
    try {
      await deleteConversation(selectedConversation.id);
      navigateTo("/app/history");
    } catch (error: unknown) {
      setErrorMessage(
        error instanceof ChatRequestError ? error.message : "대화를 삭제하지 못했습니다.",
      );
    } finally {
      setBusy(false);
    }
  }

  const loadData = useCallback(
    async (signal: AbortSignal) => {
      setErrorMessage("");
      setStatus((prev) => (messages.length > 0 && !online ? "stale" : prev === "ready" ? "loading" : "loading"));
      try {
        const fromIso = localDateToUtcBoundary(appliedFilters.from, "start");
        const toIso = localDateToUtcBoundary(appliedFilters.to, "end");

        if (conversationId) {
          const [conv, convMessages] = await Promise.all([
            readConversation(conversationId, signal),
            readConversationMessages(conversationId, signal, {
              q: appliedFilters.q || undefined,
              from: fromIso,
              to: toIso,
            }),
          ]);
          if (signal.aborted) return;
          setSelectedConversation(conv);
          setMessages(convMessages);
          setStatus(
            !online
              ? "stale"
              : convMessages.length === 0
                ? "empty"
                : backendMode === "degraded"
                  ? "degraded"
                  : "ready",
          );
        } else {
          setSelectedConversation(null);
          const [convList, matched] = await Promise.all([
            readConversations(signal),
            searchHistoryMessages(
              {
                q: appliedFilters.q || undefined,
                from: fromIso,
                to: toIso,
              },
              signal,
            ),
          ]);
          if (signal.aborted) return;
          setConversations(convList);
          setSelectedId((current) =>
            current && convList.some((item) => item.id === current) ? current : convList[0]?.id ?? null,
          );
          setMessages(matched);
          setStatus(
            !online
              ? "stale"
              : matched.length === 0
                ? "empty"
                : backendMode === "degraded"
                  ? "degraded"
                  : "ready",
          );
        }
      } catch (error: unknown) {
        if (signal.aborted) return;
        if (error instanceof ChatRequestError && (error.status === 401 || error.status === 403)) {
          setMessages([]);
          setConversations([]);
          setSelectedConversation(null);
          setStatus("denied");
          setErrorMessage("인증 세션이 만료되었거나 접근 권한이 없습니다. 다시 로그인해 주세요.");
          notifyAuthDenied();
          return;
        }
        if (!online && messages.length > 0) {
          setStatus("stale");
          setErrorMessage("오프라인 상태입니다. 마지막으로 불러온 이력을 표시하고 있습니다.");
          return;
        }
        setStatus("error");
        setErrorMessage(
          error instanceof ChatRequestError
            ? error.message
            : "대화 이력을 불러올 수 없습니다. 연결 상태를 확인해 주세요.",
        );
      }
    },
    [appliedFilters.from, appliedFilters.q, appliedFilters.to, backendMode, conversationId, messages.length, online],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadData(controller.signal);
    return () => controller.abort();
  }, [loadData, reloadNonce]);

  function handleFilterSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (fromDate && toDate && fromDate > toDate) {
      setStatus("error");
      setErrorMessage("시작 날짜는 종료 날짜보다 늦을 수 없습니다.");
      return;
    }
    setAppliedFilters({ q: query.trim(), from: fromDate, to: toDate });
  }

  function handleResetFilters() {
    setQuery("");
    setFromDate("");
    setToDate("");
    setAppliedFilters({ q: "", from: "", to: "" });
  }

  const effectiveState: AsyncUiState = !online && (status === "ready" || status === "degraded")
    ? "stale"
    : status;

  const highlighted =
    conversations.find((item) => item.id === selectedId) ?? selectedConversation ?? null;
  const pageTitle = conversationId
    ? `${selectedConversation?.persona_name ?? "Main"} 영속 대화`
    : "대화 이력";

  return (
    <section
      className="history-page"
      aria-label={conversationId ? "영속 대화 상세" : "대화 이력"}
      data-async-state={effectiveState}
    >
      <MobileTopBar
        title={pageTitle}
        badge={<Badge tone="neutral">원문 {retentionDays}일</Badge>}
        backHref={conversationId ? "/app/history" : "/app"}
        backLabel={conversationId ? "이력" : "대화"}
        onNavigate={navigateTo}
      />

      <header className="history-top-bar">
        <div className="history-title-group">
          <h1>{pageTitle}</h1>
          <Badge tone="neutral">원문 보관 {retentionDays}일</Badge>
        </div>
        <div className="history-top-actions">
          {conversationId && (
            <Button size="sm" variant="ghost" onClick={() => navigateTo("/app/history")}>
              전체 이력
            </Button>
          )}
          {conversationId && selectedConversation && (
            <>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => void archiveSelected()}>
                아카이브
              </Button>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => void deleteSelected()}>
                삭제
              </Button>
            </>
          )}
          <Button size="sm" variant="ghost" onClick={() => setReloadNonce((n) => n + 1)}>
            새로고침
          </Button>
          <Button size="sm" variant="primary" onClick={onReturnToActive}>
            새 대화
          </Button>
        </div>
      </header>

      {feedback && (
        <p className="history-feedback" role="status">
          {feedback}
        </p>
      )}
      {backendMode === "degraded" && (
        <p className="state-banner state-banner-degraded" role="alert">
          제한 모드(Degraded): 백엔드 워커가 준비되지 않아 이력 조회만 가능하거나 응답이 지연될 수 있습니다.
        </p>
      )}
      {effectiveState === "stale" && (
        <p className="state-banner state-banner-stale" role="alert">
          오프라인 · 마지막 동기화 기준 데이터입니다. 연결이 복구되면 새로고침으로 최신 이력을 불러오세요.
        </p>
      )}
      {effectiveState === "denied" && (
        <div className="state-box state-box-denied" role="alert">
          <p>{errorMessage}</p>
          <Button size="sm" onClick={() => navigateTo("/login")}>
            로그인 화면으로 이동
          </Button>
        </div>
      )}
      {effectiveState === "error" && (
        <div className="state-box state-box-error" role="alert">
          <p>{errorMessage}</p>
          <Button size="sm" onClick={() => setReloadNonce((n) => n + 1)}>
            다시 시도
          </Button>
        </div>
      )}

      <div className="history-body">
        <aside className="filter-rail" aria-label="이력 필터">
          <form
            className="history-filters"
            onSubmit={handleFilterSubmit}
            aria-label="이력 검색 및 기간 필터"
          >
            <div className="ui-card history-filter-card">
              <label htmlFor="history-query">검색어</label>
              <input
                id="history-query"
                type="search"
                maxLength={200}
                placeholder="메시지 내용 검색"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
              <div className="history-filter-actions">
                <Button type="submit" size="sm" variant="primary">
                  검색
                </Button>
                <Button type="button" size="sm" variant="ghost" onClick={handleResetFilters}>
                  초기화
                </Button>
              </div>
            </div>
            <div className="ui-card history-filter-card">
              <div className="history-filter-field">
                <label htmlFor="history-from">시작 날짜</label>
                <input
                  id="history-from"
                  type="date"
                  value={fromDate}
                  onChange={(event) => setFromDate(event.target.value)}
                />
              </div>
              <div className="history-filter-field">
                <label htmlFor="history-to">종료 날짜</label>
                <input
                  id="history-to"
                  type="date"
                  value={toDate}
                  onChange={(event) => setToDate(event.target.value)}
                />
              </div>
            </div>
          </form>
          <div className="ui-card history-info-card">
            <p>임시 대화는 저장되지 않습니다.</p>
            <p>이력 열람은 활성 캐릭터와 자동 기억 조회를 바꾸지 않습니다.</p>
          </div>
        </aside>

        <div className="history-list-column">
          {conversationId && selectedConversation && (
            <div className="ui-card history-detail-summary">
              <p className="history-subtitle">
                {selectedConversation.active
                  ? "현재 활성 대화의 영속 기록입니다."
                  : "보관된 영속 대화입니다. 활성 대화는 단일 인스턴스로 유지됩니다."}
              </p>
            </div>
          )}

          {!conversationId && conversations.length > 0 && (
            <section className="history-section" aria-label="영속 대화 목록">
              <h2>저장된 영속 대화 ({conversations.length})</h2>
              <ul className="conversation-list">
                {conversations.map((conv) => (
                  <li
                    key={conv.id}
                    className={`conversation-card${conv.id === selectedId ? " conversation-card-selected" : ""}`}
                    data-conversation-id={conv.id}
                  >
                    <button
                      type="button"
                      className="conversation-card-select"
                      aria-pressed={conv.id === selectedId}
                      onClick={() => setSelectedId(conv.id)}
                    >
                      <span className="conversation-card-meta">
                        <Badge tone={conv.active ? "success" : "neutral"}>
                          {conv.active
                            ? "활성 대화"
                            : conv.status === "archived"
                              ? "아카이브됨"
                              : "보관된 영속 대화"}
                        </Badge>
                        <span className="conversation-time">
                          {formatLocalTime(conv.last_activity ?? conv.created_at)}
                        </span>
                        <span className="conversation-count">메시지 {conv.message_count ?? 0}건</span>
                      </span>
                      <span className="conversation-preview">
                        {conv.preview || "아직 기록된 메시지가 없습니다."}
                      </span>
                    </button>
                    <div className="conversation-card-actions">
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => navigateTo(`/app/chat/${encodeURIComponent(conv.id)}`)}
                      >
                        대화 다시 열기
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section className="history-section" aria-label="메시지 기록">
            <h2>
              {conversationId
                ? `대화 메시지 (${messages.length})`
                : `검색 결과 (${messages.length})`}
            </h2>

            {effectiveState === "loading" && (
              <p className="history-state-message" aria-live="polite">
                대화 이력을 불러오는 중…
              </p>
            )}

            {effectiveState === "empty" && (
              <div className="history-empty ui-card">
                <p>조건에 맞는 대화 이력이 없습니다.</p>
                {(appliedFilters.q || appliedFilters.from || appliedFilters.to) && (
                  <Button size="sm" variant="ghost" onClick={handleResetFilters}>
                    필터 초기화
                  </Button>
                )}
              </div>
            )}

            {messages.length > 0 && (
              <ol className="history-message-list">
                {messages.map((message) => (
                  <li
                    key={message.id}
                    className={`history-message history-message-${message.role}`}
                    data-message-state={message.state}
                  >
                    <div className="history-message-meta">
                      <span className="history-role">
                        {message.role === "user" ? "나" : selectedConversation?.persona_name ?? "Main"}
                      </span>
                      <Badge
                        tone={
                          message.state === "failed"
                            ? "danger"
                            : message.state === "cancelled"
                              ? "warning"
                              : message.state === "succeeded"
                                ? "neutral"
                                : "info"
                        }
                      >
                        {STATE_LABELS[message.state]}
                      </Badge>
                      <time dateTime={message.created_at}>{formatLocalTime(message.created_at)}</time>
                      {message.expired && <Badge tone="warning">원문 만료</Badge>}
                      {!conversationId && message.conversation_id && (
                        <Button
                          size="sm"
                          variant="ghost"
                          onClick={() =>
                            navigateTo(`/app/chat/${encodeURIComponent(message.conversation_id!)}`)
                          }
                        >
                          대화 열기
                        </Button>
                      )}
                    </div>
                    {message.expired ? (
                      <p className="history-message-text">보존 기간이 지나 원문이 삭제되었습니다.</p>
                    ) : (
                      <>
                        <MessageContent
                          text={message.text}
                          parts={message.parts}
                          className="history-message-text"
                        />
                        <WidgetScreen parts={message.parts} />
                      </>
                    )}
                    {message.attachments && message.attachments.length > 0 && (
                      <ul className="history-attachments" aria-label="첨부 파일">
                        {message.attachments.map((item) => {
                          const expiry = formatAttachmentExpiry(item.expires_at);
                          return (
                            <li key={item.id} className="attachment-chip">
                              <span>{item.filename ?? "첨부"}</span>
                              <span className="attachment-meta">
                                {ATTACHMENT_KIND_LABELS[item.kind]} ·{" "}
                                {formatAttachmentSize(item.size)} ·{" "}
                                {attachmentStatusLabel(item)}
                                {expiry ? ` · 만료 ${expiry}` : ""}
                              </span>
                              {item.status === "attached" && !item.expired && (
                                <a
                                  className="attachment-download"
                                  href={attachmentContentPath(item.id)}
                                  download
                                >
                                  내려받기
                                </a>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </li>
                ))}
              </ol>
            )}
          </section>
        </div>

        <aside className="history-detail-panel" aria-label="대화 상세">
          {highlighted ? (
            <div className="ui-card history-detail-card">
              <div className="history-detail-character">
                <CompanionAvatar name={highlighted.persona_name} />
                <div>
                  <strong>{highlighted.persona_name}</strong>
                  <span className="history-detail-meta">
                    {highlighted.character?.name ?? "원래 캐릭터"} ·{" "}
                    {highlighted.bundle_version ? `v${highlighted.bundle_version}` : "버전 정보 없음"}
                  </span>
                </div>
              </div>
              <p className="history-detail-preview">
                {highlighted.preview || "아직 기록된 메시지가 없습니다."}
              </p>
              <p className="history-detail-meta">
                마지막 활동 {formatLocalTime(highlighted.last_activity ?? highlighted.created_at)} ·
                메시지 {highlighted.message_count ?? 0}건
              </p>
              <p className="history-detail-meta">
                현재 활성 캐릭터: {selectedConversation?.persona_name ?? highlighted.persona_name} · 변경되지 않음
              </p>
              <div className="history-detail-actions">
                <Button
                  size="sm"
                  variant="primary"
                  onClick={() => navigateTo(`/app/chat/${encodeURIComponent(highlighted.id)}`)}
                >
                  대화 다시 열기
                </Button>
              </div>
              <p className="history-detail-meta">
                삭제 시 원문·파생 자료가 함께 정리되며 복구할 수 없습니다.
              </p>
            </div>
          ) : (
            <div className="ui-card history-detail-card history-detail-empty">
              <p>대화를 선택하면 원래 캐릭터와 출처를 확인할 수 있습니다.</p>
            </div>
          )}
        </aside>
      </div>
    </section>
  );
}
