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

  return (
    <section
      className="history-page"
      aria-label={conversationId ? "영속 대화 상세" : "대화 이력"}
      data-async-state={effectiveState}
    >
      <header className="history-header">
        <div>
          <h1>
            {conversationId
              ? `${selectedConversation?.persona_name ?? "Main"} 영속 대화`
              : "대화 이력"}
          </h1>
          <p className="history-subtitle">
            {conversationId
              ? selectedConversation?.active
                ? "현재 활성 대화의 영속 기록입니다."
                : "보관된 영속 대화입니다. 활성 대화는 단일 인스턴스로 유지됩니다."
              : "영속 대화를 검색하거나 기간으로 필터링해 다시 열 수 있습니다. 임시 대화는 이력에 저장되지 않습니다."}
          </p>
        </div>
        <div className="history-header-actions">
          {conversationId && (
            <button type="button" className="chip" onClick={() => navigateTo("/app/history")}>
              전체 이력
            </button>
          )}
          {conversationId && selectedConversation && (
            <>
              <button type="button" className="chip" disabled={busy} onClick={() => void archiveSelected()}>
                아카이브
              </button>
              <button type="button" className="chip" disabled={busy} onClick={() => void deleteSelected()}>
                삭제
              </button>
            </>
          )}
          <button type="button" className="chip" onClick={onReturnToActive}>
            {selectedConversation?.active ? "실시간 대화로 이어가기" : "활성 대화로 이동"}
          </button>
          <button type="button" className="chip" onClick={() => setReloadNonce((n) => n + 1)}>
            새로고침
          </button>
        </div>
      </header>

      {feedback && <p role="status">{feedback}</p>}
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
          <button type="button" onClick={() => navigateTo("/login")}>
            로그인 화면으로 이동
          </button>
        </div>
      )}

      {effectiveState === "error" && (
        <div className="state-box state-box-error" role="alert">
          <p>{errorMessage}</p>
          <button type="button" onClick={() => setReloadNonce((n) => n + 1)}>
            다시 시도
          </button>
        </div>
      )}

      <form className="history-filters" onSubmit={handleFilterSubmit} aria-label="이력 검색 및 기간 필터">
        <div className="history-filter-field history-filter-query">
          <label htmlFor="history-query">검색어</label>
          <input
            id="history-query"
            type="search"
            maxLength={200}
            placeholder="메시지 내용 검색"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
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
        <div className="history-filter-actions">
          <button type="submit">검색</button>
          <button type="button" className="chip" onClick={handleResetFilters}>
            초기화
          </button>
        </div>
      </form>

      {!conversationId && conversations.length > 0 && (
        <section className="history-section" aria-label="영속 대화 목록">
          <h2>저장된 영속 대화 ({conversations.length})</h2>
          <ul className="conversation-list">
            {conversations.map((conv) => (
              <li key={conv.id} className="conversation-card">
                <div className="conversation-card-meta">
                  <span className={`badge${conv.active ? " badge-primary" : ""}`}>
                    {conv.active
                      ? "활성 대화"
                      : conv.status === "archived"
                        ? "아카이브됨"
                        : "보관된 영속 대화"}
                  </span>
                  <span className="conversation-time">
                    {formatLocalTime(conv.last_activity ?? conv.created_at)}
                  </span>
                  <span className="conversation-count">메시지 {conv.message_count ?? 0}건</span>
                </div>
                <p className="conversation-preview">
                  {conv.preview || "아직 기록된 메시지가 없습니다."}
                </p>
                <div className="conversation-card-actions">
                  <button
                    type="button"
                    className="chip chip-sm"
                    onClick={() => navigateTo(`/app/chat/${encodeURIComponent(conv.id)}`)}
                  >
                    대화 다시 열기
                  </button>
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
          <div className="history-empty">
            <p>조건에 맞는 대화 이력이 없습니다.</p>
            {(appliedFilters.q || appliedFilters.from || appliedFilters.to) && (
              <button type="button" className="chip" onClick={handleResetFilters}>
                필터 초기화
              </button>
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
                  <span className={`badge history-state-badge state-${message.state}`}>
                    {STATE_LABELS[message.state]}
                  </span>
                  <time dateTime={message.created_at}>{formatLocalTime(message.created_at)}</time>
                  {message.expired && <span className="badge">원문 만료</span>}
                  {!conversationId && message.conversation_id && (
                    <button
                      type="button"
                      className="chip chip-sm"
                      onClick={() =>
                        navigateTo(`/app/chat/${encodeURIComponent(message.conversation_id!)}`)
                      }
                    >
                      대화 열기
                    </button>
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
    </section>
  );
}
