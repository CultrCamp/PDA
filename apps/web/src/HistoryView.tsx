import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  archiveConversation,
  chatRequest,
  ChatRequestError,
  deleteConversation,
  readConversation,
  readConversationMessages,
  readConversations,
  readRetention,
  searchHistoryMessages,
} from "./chat";
import type { Conversation, Message, TurnState } from "./chat";
import type { CharacterBundle } from "./characters";
import { MessageContent, WidgetScreen } from "./MessageContent";
import { navigateTo, notifyAuthDenied } from "./navigation";
import { MobileTopBar } from "./ui/shell";
import { AttachmentChip } from "./ui/AttachmentChip";
import { Badge, Button, CompanionAvatar } from "./ui/primitives";
import { resolveCharacterAvatarModel } from "./avatarPreferences";
import { TimezoneUnconfirmedNotice, useServerTimezone } from "./ServerTimezoneContext";
import {
  formatDateTimeInZone,
  isTimezoneUnconfirmed,
  resolveDisplayTimezone,
  SERVER_TIME_PLACEHOLDER,
} from "./serverTimezoneFormat";
import {
  conversationTtl,
  groupByDate,
  presetDateRange,
  serverTimezoneLabel,
  unconfirmedDateGroupLabel,
} from "./dateGroups";
import type { HistoryDatePreset } from "./dateGroups";
import { historyLoadKey } from "./historyLoad";

export type AsyncUiState = "loading" | "ready" | "empty" | "error" | "denied" | "stale" | "degraded";

const STATE_LABELS: Record<TurnState, string> = {
  queued: "대기 중",
  running: "진행 중(부분)",
  succeeded: "최종",
  failed: "실패",
  cancelled: "취소됨",
};

const DATE_PRESETS: ReadonlyArray<{ id: HistoryDatePreset; label: string }> = [
  { id: "all", label: "전체" },
  { id: "7d", label: "7일" },
  { id: "30d", label: "30일" },
  { id: "custom", label: "직접" },
];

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
  const { state: timezoneState, refresh: refreshTimezone } = useServerTimezone();
  const timeZone = resolveDisplayTimezone(timezoneState);
  const timezoneUnconfirmed = isTimezoneUnconfirmed(timezoneState);
  const unconfirmedLabel = timezoneUnconfirmed
    ? unconfirmedDateGroupLabel(timezoneState.status)
    : "날짜 없음";
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [characters, setCharacters] = useState<CharacterBundle[]>([]);
  const [characterFilter, setCharacterFilter] = useState("");
  const [preset, setPreset] = useState<HistoryDatePreset>("all");
  const [selectedConversation, setSelectedConversation] = useState<Conversation | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<Conversation | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const messagesRef = useRef<Message[]>([]);
  messagesRef.current = messages;
  const [query, setQuery] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [toDate, setToDate] = useState("");
  const [dateError, setDateError] = useState("");
  const [appliedFilters, setAppliedFilters] = useState<{
    q: string;
    from_date: string;
    to_date: string;
  }>({
    q: "",
    from_date: "",
    to_date: "",
  });
  const [status, setStatus] = useState<AsyncUiState>("loading");
  const [errorMessage, setErrorMessage] = useState("");
  const [reloadNonce, setReloadNonce] = useState(0);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [retentionDays, setRetentionDays] = useState(30);
  const [menuFor, setMenuFor] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void readRetention(controller.signal).then(
      (setting) => {
        if (!controller.signal.aborted && Number.isFinite(setting.retention_days)) {
          setRetentionDays(setting.retention_days);
        }
      },
      () => {},
    );
    void chatRequest<CharacterBundle[]>("/characters", { signal: controller.signal }).then(
      (items) => {
        if (!controller.signal.aborted) setCharacters(items);
      },
      () => {},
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

  async function confirmDelete() {
    if (!pendingDelete) return;
    setBusy(true);
    setFeedback("");
    setErrorMessage("");
    try {
      await deleteConversation(pendingDelete.id);
      setPendingDelete(null);
      setSelectedId((current) => (current === pendingDelete.id ? null : current));
      setFeedback("대화를 삭제했습니다. 원문·파생 자료가 함께 정리되었습니다.");
      setReloadNonce((n) => n + 1);
    } catch (error: unknown) {
      setErrorMessage(
        error instanceof ChatRequestError ? error.message : "대화를 삭제하지 못했습니다.",
      );
    } finally {
      setBusy(false);
    }
  }

  const loadKey = historyLoadKey({
    appliedFilters,
    backendMode,
    conversationId,
    online,
  });

  const loadData = useCallback(
    async (signal: AbortSignal) => {
      setErrorMessage("");
      setStatus((prev) =>
        messagesRef.current.length > 0 && !online
          ? "stale"
          : prev === "ready"
            ? "loading"
            : "loading",
      );
      try {
        if (conversationId) {
          const [conv, convMessages] = await Promise.all([
            readConversation(conversationId, signal),
            readConversationMessages(conversationId, signal, {
              q: appliedFilters.q || undefined,
              from_date: appliedFilters.from_date || undefined,
              to_date: appliedFilters.to_date || undefined,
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
                from_date: appliedFilters.from_date || undefined,
                to_date: appliedFilters.to_date || undefined,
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
        if (!online && messagesRef.current.length > 0) {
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
    [loadKey],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadData(controller.signal);
    return () => controller.abort();
  }, [loadData, reloadNonce]);

  function handleFilterSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (fromDate && toDate && fromDate > toDate) {
      setDateError("시작 날짜는 종료 날짜보다 늦을 수 없습니다.");
      return;
    }
    setDateError("");
    setAppliedFilters({ q: query.trim(), from_date: fromDate, to_date: toDate });
  }

  function handleResetFilters() {
    setQuery("");
    setFromDate("");
    setToDate("");
    setDateError("");
    setPreset("all");
    setCharacterFilter("");
    setAppliedFilters({ q: "", from_date: "", to_date: "" });
  }

  function applyPreset(next: HistoryDatePreset) {
    setPreset(next);
    setDateError("");
    if (next === "custom") return;
    const range = presetDateRange(next, timeZone);
    setFromDate(range.from);
    setToDate(range.to);
    setAppliedFilters({ q: query.trim(), from_date: range.from, to_date: range.to });
  }

  const effectiveState: AsyncUiState = !online && (status === "ready" || status === "degraded")
    ? "stale"
    : status;

  const visibleConversations = useMemo(
    () =>
      characterFilter
        ? conversations.filter((item) => item.character_id === characterFilter)
        : conversations,
    [characterFilter, conversations],
  );
  const visibleConversationIds = useMemo(
    () => new Set(visibleConversations.map((item) => item.id)),
    [visibleConversations],
  );
  const visibleMessages = useMemo(
    () =>
      characterFilter && !conversationId
        ? messages.filter(
            (message) =>
              !message.conversation_id || visibleConversationIds.has(message.conversation_id),
          )
        : messages,
    [characterFilter, conversationId, messages, visibleConversationIds],
  );
  const conversationGroups = useMemo(
    () =>
      groupByDate(
        visibleConversations,
        (conv) => conv.last_activity ?? conv.created_at,
        timeZone,
        new Date(),
        unconfirmedLabel,
      ),
    [visibleConversations, timeZone, unconfirmedLabel],
  );
  const messageGroups = useMemo(
    () =>
      groupByDate(
        visibleMessages,
        (message) => message.created_at,
        timeZone,
        new Date(),
        unconfirmedLabel,
      ),
    [visibleMessages, timeZone, unconfirmedLabel],
  );
  const sourcesByConversation = useMemo(() => {
    const map = new Map<string, { widgets: number; attachments: number }>();
    for (const message of messages) {
      if (!message.conversation_id) continue;
      const entry = map.get(message.conversation_id) ?? { widgets: 0, attachments: 0 };
      entry.widgets += (message.parts ?? []).filter((part) => part.type === "widget").length;
      entry.attachments += message.attachments?.length ?? 0;
      map.set(message.conversation_id, entry);
    }
    return map;
  }, [messages]);

  const highlighted =
    conversations.find((item) => item.id === selectedId) ?? selectedConversation ?? null;
  const pageTitle = conversationId
    ? `${selectedConversation?.persona_name ?? "Main"} 영속 대화`
    : "대화 이력";
  const highlightedAvatar = highlighted?.character
    ? resolveCharacterAvatarModel(highlighted.character).avatarUrl
    : undefined;
  const highlightedMessages = highlighted
    ? messages.filter((message) => message.conversation_id === highlighted.id)
    : [];
  const highlightedWidgets = highlightedMessages.reduce(
    (count, message) =>
      count +
      (message.parts ?? []).filter((part) => part.type === "widget").length,
    0,
  );
  const highlightedAttachments = highlightedMessages.reduce(
    (count, message) => count + (message.attachments?.length ?? 0),
    0,
  );

  const ttl = highlighted ? conversationTtl(highlighted, retentionDays, timeZone) : null;
  const activeFilterCount =
    (appliedFilters.q ? 1 : 0) +
    (appliedFilters.from_date || appliedFilters.to_date ? 1 : 0) +
    (characterFilter ? 1 : 0);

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
      <TimezoneUnconfirmedNotice
        state={timezoneState}
        onRetry={() => void refreshTimezone()}
      />
      {backendMode === "degraded" && (
        <p className="state-banner state-banner-degraded" role="alert">
          응답이 지연될 수 있습니다. 이력 조회는 계속 사용할 수 있으며, 문제가 지속되면 새로고침해 주세요.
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
              <div className="history-filter-field">
                <label htmlFor="history-character">원래 캐릭터</label>
                <select
                  id="history-character"
                  value={characterFilter}
                  onChange={(event) => setCharacterFilter(event.target.value)}
                >
                  <option value="">전체</option>
                  {characters.map((character) => (
                    <option key={character.id} value={character.id}>
                      {character.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="history-filter-actions">
                <Button type="submit" size="sm" variant="primary">
                  검색
                </Button>
                <Button type="button" size="sm" variant="ghost" onClick={handleResetFilters}>
                  초기화
                </Button>
                {activeFilterCount > 0 && (
                  <span className="provider-meta" role="status">
                    활성 필터 {activeFilterCount}개
                  </span>
                )}
              </div>
            </div>
            <div className="ui-card history-filter-card">
              <div className="history-preset-row" role="group" aria-label="기간 프리셋">
                {DATE_PRESETS.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className="chip chip-sm"
                    aria-pressed={preset === item.id}
                    disabled={
                      timeZone === null && (item.id === "7d" || item.id === "30d")
                    }
                    onClick={() => applyPreset(item.id)}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
              <div className="history-filter-field">
                <label htmlFor="history-from">시작 날짜</label>
                <input
                  id="history-from"
                  type="date"
                  value={fromDate}
                  aria-invalid={dateError ? true : undefined}
                  aria-describedby={dateError ? "history-date-error" : undefined}
                  onChange={(event) => {
                    setPreset("custom");
                    setDateError("");
                    setFromDate(event.target.value);
                  }}
                />
              </div>
              <div className="history-filter-field">
                <label htmlFor="history-to">종료 날짜</label>
                <input
                  id="history-to"
                  type="date"
                  value={toDate}
                  aria-invalid={dateError ? true : undefined}
                  aria-describedby={dateError ? "history-date-error" : undefined}
                  onChange={(event) => {
                    setPreset("custom");
                    setDateError("");
                    setToDate(event.target.value);
                  }}
                />
              </div>
              {dateError && (
                <p id="history-date-error" className="provider-meta" role="alert">
                  {dateError}
                </p>
              )}
              <p className="provider-meta">{serverTimezoneLabel(timeZone)}</p>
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

          {!conversationId && visibleConversations.length > 0 && (
            <section className="history-section" aria-label="영속 대화 목록">
              <h2>저장된 영속 대화 ({visibleConversations.length})</h2>
              {conversationGroups.map(([label, group]) => (
                <div key={label} className="history-date-group">
                  <h3 className="history-date-heading">{label}</h3>
                  <ul className="conversation-list">
                    {group.map((conv) => {
                      const cardTtl = conversationTtl(conv, retentionDays, timeZone);
                      const menuOpen = menuFor === conv.id;
                      const sources = sourcesByConversation.get(conv.id);
                      return (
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
                              {conv.id === selectedId && <Badge tone="info">미리보기</Badge>}
                              <Badge tone="neutral">
                                원래 캐릭터 · {conv.character?.name ?? conv.persona_name}
                              </Badge>
                              {cardTtl && (
                                <Badge
                                  tone={
                                    cardTtl.remainingDays <= 0
                                      ? "danger"
                                      : cardTtl.remainingDays <= 3
                                        ? "warning"
                                        : "neutral"
                                  }
                                >
                                  {cardTtl.remainingDays <= 0
                                    ? "원문 만료"
                                    : `원문 D-${cardTtl.remainingDays}`}
                                </Badge>
                              )}
                              {sources && sources.widgets > 0 && (
                                <Badge tone="neutral">위젯 {sources.widgets}</Badge>
                              )}
                              {sources && sources.attachments > 0 && (
                                <Badge tone="neutral">첨부 {sources.attachments}</Badge>
                              )}
                              <span className="conversation-time">
                                {formatDateTimeInZone(conv.last_activity ?? conv.created_at, timeZone)}
                              </span>
                              <span className="conversation-count">
                                메시지 {conv.message_count ?? 0}건
                              </span>
                            </span>
                            <span className="conversation-preview">
                              {conv.preview || "아직 기록된 메시지가 없습니다."}
                            </span>
                          </button>
                          <div className="conversation-card-actions">
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() =>
                                navigateTo(`/app/chat/${encodeURIComponent(conv.id)}`)
                              }
                            >
                              대화 다시 열기
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              aria-label={`${conv.preview || "대화"} 메뉴`}
                              aria-haspopup="menu"
                              aria-expanded={menuOpen}
                              onClick={() => setMenuFor(menuOpen ? null : conv.id)}
                            >
                              ⋯
                            </Button>
                            {menuOpen && (
                              <div className="conversation-menu" role="menu" aria-label="대화 메뉴">
                                <button
                                  type="button"
                                  role="menuitem"
                                  onClick={() => {
                                    setMenuFor(null);
                                    navigateTo(`/app/chat/${encodeURIComponent(conv.id)}`);
                                  }}
                                >
                                  대화 다시 열기
                                </button>
                                <button
                                  type="button"
                                  role="menuitem"
                                  className="conversation-menu-danger"
                                  onClick={() => {
                                    setMenuFor(null);
                                    setPendingDelete(conv);
                                  }}
                                >
                                  대화 삭제
                                </button>
                              </div>
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </div>
              ))}
            </section>
          )}

          <section className="history-section" aria-label="메시지 기록">
            <h2>
              {conversationId
                ? `대화 메시지 (${visibleMessages.length})`
                : `검색 결과 (${visibleMessages.length})`}
            </h2>

            {effectiveState === "loading" && (
              <p className="history-state-message" aria-live="polite">
                대화 이력을 불러오는 중…
              </p>
            )}

            {effectiveState === "empty" && (
              <div className="history-empty ui-card">
                <p>조건에 맞는 대화 이력이 없습니다.</p>
                {(appliedFilters.q || appliedFilters.from_date || appliedFilters.to_date || characterFilter) && (
                  <Button size="sm" variant="ghost" onClick={handleResetFilters}>
                    필터 초기화
                  </Button>
                )}
              </div>
            )}

            {visibleMessages.length > 0 &&
              messageGroups.map(([label, group]) => (
                <div key={label} className="history-date-group">
                  <h3 className="history-date-heading">{label}</h3>
                  <ol className="history-message-list">
                    {group.map((message) => (
                      <li
                        key={message.id}
                        className={`history-message history-message-${message.role}`}
                        data-message-state={message.state}
                      >
                        <div className="history-message-meta">
                          <span className="history-role">
                            {message.role === "user"
                              ? "나"
                              : selectedConversation?.persona_name ?? "Main"}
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
                          <time dateTime={message.created_at}>
                            {formatDateTimeInZone(message.created_at, timeZone)}
                          </time>
                          {message.expired && <Badge tone="warning">원문 만료</Badge>}
                          {!conversationId && message.conversation_id && (
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() =>
                                navigateTo(
                                  `/app/chat/${encodeURIComponent(message.conversation_id!)}`,
                                )
                              }
                            >
                              대화 열기
                            </Button>
                          )}
                        </div>
                        {message.expired ? (
                          <p className="history-message-text">
                            보존 기간이 지나 원문이 삭제되었습니다.
                          </p>
                        ) : (
                          <>
                            <MessageContent
                              text={message.text}
                              parts={message.parts}
                              className="history-message-text"
                            />
                            <WidgetScreen
                              parts={message.parts}
                              setKey={`message:${message.id}`}
                            />
                          </>
                        )}
                        {message.attachments && message.attachments.length > 0 && (
                          <ul className="history-attachments" aria-label="첨부 파일">
                            {message.attachments.map((item) => (
                              <AttachmentChip key={item.id} attachment={item} />
                            ))}
                          </ul>
                        )}
                      </li>
                    ))}
                  </ol>
                </div>
              ))}
          </section>
        </div>

        <aside className="history-detail-panel" aria-label="대화 상세">
          {highlighted ? (
            <div className="ui-card history-detail-card">
              <div className="history-detail-character">
                <CompanionAvatar name={highlighted.persona_name} src={highlightedAvatar} />
                <div>
                  <strong>{highlighted.persona_name}</strong>
                  <span className="history-detail-meta">
                    원래 캐릭터 · {highlighted.character?.name ?? highlighted.persona_name} ·{" "}
                    {highlighted.bundle_version
                      ? `v${highlighted.bundle_version}`
                      : "버전 정보 없음"}
                  </span>
                </div>
              </div>
              <p className="history-detail-preview">
                {highlighted.preview || "아직 기록된 메시지가 없습니다."}
              </p>
              <p className="history-detail-meta">
                마지막 활동 {formatDateTimeInZone(highlighted.last_activity ?? highlighted.created_at, timeZone)} ·
                메시지 {highlighted.message_count ?? 0}건
              </p>
              <p className="history-detail-meta">
                현재 활성 캐릭터: {selectedConversation?.persona_name ?? highlighted.persona_name} ·
                변경되지 않음
              </p>
              {(highlightedWidgets > 0 || highlightedAttachments > 0) && (
                <div className="history-detail-sources">
                  <span className="history-detail-meta">출처·참조</span>
                  <div className="history-detail-source-badges">
                    {highlightedWidgets > 0 && <Badge tone="neutral">위젯 {highlightedWidgets}</Badge>}
                    {highlightedAttachments > 0 && (
                      <Badge tone="neutral">첨부 {highlightedAttachments}</Badge>
                    )}
                  </div>
                </div>
              )}
              {ttl && (
                <div className="history-ttl">
                  <p className="history-detail-meta">
                    원문 만료 {ttl.expiry ?? SERVER_TIME_PLACEHOLDER} (D-{Math.max(0, ttl.remainingDays)})
                  </p>
                  <div
                    className="history-ttl-bar"
                    role="progressbar"
                    aria-label="원문 보존 잔여"
                    aria-valuemin={0}
                    aria-valuemax={retentionDays}
                    aria-valuenow={Math.max(0, ttl.remainingDays)}
                  >
                    <span style={{ width: `${Math.round(ttl.progress * 100)}%` }} />
                  </div>
                  <p className="history-detail-meta">
                    만료 후에는 최소한의 비식별 정보만 남습니다.
                  </p>
                </div>
              )}
              <div className="history-detail-actions">
                <Button
                  size="sm"
                  variant="primary"
                  onClick={() => navigateTo(`/app/chat/${encodeURIComponent(highlighted.id)}`)}
                >
                  대화 다시 열기
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy}
                  onClick={() => setPendingDelete(highlighted)}
                >
                  대화 삭제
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

      {pendingDelete && (
        <div className="modal-backdrop" role="presentation">
          <div
            className="ui-card modal-card"
            role="dialog"
            aria-modal="true"
            aria-label="대화 삭제 확인"
          >
            <h2>대화 삭제</h2>
            <p>삭제 시 원문·파생 자료가 함께 정리되며 복구할 수 없습니다.</p>
            <div className="modal-actions">
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => setPendingDelete(null)}>
                취소
              </Button>
              <Button size="sm" variant="primary" disabled={busy} onClick={() => void confirmDelete()}>
                삭제
              </Button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
