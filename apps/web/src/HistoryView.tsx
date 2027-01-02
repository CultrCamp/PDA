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
import { useI18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

export type AsyncUiState = "loading" | "ready" | "empty" | "error" | "denied" | "stale" | "degraded";

const STATE_LABEL_KEYS: Record<TurnState, MessageKey> = {
  queued: "history.state.queued",
  running: "history.state.running",
  succeeded: "history.state.succeeded",
  failed: "history.state.failed",
  cancelled: "history.state.cancelled",
};

const DATE_PRESETS: ReadonlyArray<{ id: HistoryDatePreset; labelKey: MessageKey }> = [
  { id: "all", labelKey: "history.preset.all" },
  { id: "7d", labelKey: "history.preset.7d" },
  { id: "30d", labelKey: "history.preset.30d" },
  { id: "custom", labelKey: "history.preset.custom" },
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
  const { t, locale } = useI18n();
  const timeZone = resolveDisplayTimezone(timezoneState);
  const timezoneUnconfirmed = isTimezoneUnconfirmed(timezoneState);
  const unconfirmedLabel = timezoneUnconfirmed
    ? unconfirmedDateGroupLabel(timezoneState.status)
    : t("date.none");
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
      setFeedback(t("history.archiveSuccess"));
      setReloadNonce((n) => n + 1);
    } catch (error: unknown) {
      setErrorMessage(
        error instanceof ChatRequestError ? error.message : t("history.archiveError"),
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
        error instanceof ChatRequestError ? error.message : t("history.deleteError"),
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
      setFeedback(t("history.deleteSuccess"));
      setReloadNonce((n) => n + 1);
    } catch (error: unknown) {
      setErrorMessage(
        error instanceof ChatRequestError ? error.message : t("history.deleteError"),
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
          setErrorMessage(t("history.authDenied"));
          notifyAuthDenied();
          return;
        }
        if (!online && messagesRef.current.length > 0) {
          setStatus("stale");
          setErrorMessage(t("history.offlineStale"));
          return;
        }
        setStatus("error");
        setErrorMessage(
          error instanceof ChatRequestError
            ? error.message
            : t("history.loadError"),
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
      setDateError(t("history.dateRangeError"));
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
    [visibleConversations, timeZone, unconfirmedLabel, locale],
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
    [visibleMessages, timeZone, unconfirmedLabel, locale],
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
    ? t("history.persistentTitle", { name: selectedConversation?.persona_name ?? "Main" })
    : t("history.title");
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
      aria-label={conversationId ? t("history.detailTitle") : t("history.title")}
      data-async-state={effectiveState}
    >
      <MobileTopBar
        title={pageTitle}
        badge={<Badge tone="neutral">{t("history.retentionBadge", { days: retentionDays })}</Badge>}
        backHref={conversationId ? "/app/history" : "/app"}
        backLabel={conversationId ? t("history.backToHistory") : t("history.backToChat")}
        onNavigate={navigateTo}
      />

      <header className="history-top-bar">
        <div className="history-title-group">
          <h1>{pageTitle}</h1>
          <Badge tone="neutral">
            {t("history.retentionRetainedBadge", { days: retentionDays })}
          </Badge>
        </div>
        <div className="history-top-actions">
          {conversationId && (
            <Button size="sm" variant="ghost" onClick={() => navigateTo("/app/history")}>
              {t("history.allHistory")}
            </Button>
          )}
          {conversationId && selectedConversation && (
            <>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => void archiveSelected()}>
                {t("history.archive")}
              </Button>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => void deleteSelected()}>
                {t("history.delete")}
              </Button>
            </>
          )}
          <Button size="sm" variant="ghost" onClick={() => setReloadNonce((n) => n + 1)}>
            {t("history.refresh")}
          </Button>
          <Button size="sm" variant="primary" onClick={onReturnToActive}>
            {t("history.newChat")}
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
          {t("history.degradedBanner")}
        </p>
      )}
      {effectiveState === "stale" && (
        <p className="state-banner state-banner-stale" role="alert">
          {t("history.staleBanner")}
        </p>
      )}
      {effectiveState === "denied" && (
        <div className="state-box state-box-denied" role="alert">
          <p>{errorMessage}</p>
          <Button size="sm" onClick={() => navigateTo("/login")}>
            {t("history.goToLogin")}
          </Button>
        </div>
      )}
      {effectiveState === "error" && (
        <div className="state-box state-box-error" role="alert">
          <p>{errorMessage}</p>
          <Button size="sm" onClick={() => setReloadNonce((n) => n + 1)}>
            {t("history.retry")}
          </Button>
        </div>
      )}

      <div className="history-body">
        <aside className="filter-rail" aria-label={t("history.filterLabel")}>
          <form
            className="history-filters"
            onSubmit={handleFilterSubmit}
            aria-label={t("history.searchFormLabel")}
          >
            <div className="ui-card history-filter-card">
              <label htmlFor="history-query">{t("history.searchQueryLabel")}</label>
              <input
                id="history-query"
                type="search"
                maxLength={200}
                placeholder={t("history.searchPlaceholder")}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
              <div className="history-filter-field">
                <label htmlFor="history-character">{t("history.originalCharacter")}</label>
                <select
                  id="history-character"
                  value={characterFilter}
                  onChange={(event) => setCharacterFilter(event.target.value)}
                >
                  <option value="">{t("history.allOption")}</option>
                  {characters.map((character) => (
                    <option key={character.id} value={character.id}>
                      {character.name}
                    </option>
                  ))}
                </select>
              </div>
              <div className="history-filter-actions">
                <Button type="submit" size="sm" variant="primary">
                  {t("history.search")}
                </Button>
                <Button type="button" size="sm" variant="ghost" onClick={handleResetFilters}>
                  {t("history.reset")}
                </Button>
                {activeFilterCount > 0 && (
                  <span className="provider-meta" role="status">
                    {t("history.activeFilters", { count: activeFilterCount })}
                  </span>
                )}
              </div>
            </div>
            <div className="ui-card history-filter-card">
              <div
                className="history-preset-row"
                role="group"
                aria-label={t("history.presetGroupLabel")}
              >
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
                    {t(item.labelKey)}
                  </button>
                ))}
              </div>
              <div className="history-filter-field">
                <label htmlFor="history-from">{t("history.fromDateLabel")}</label>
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
                <label htmlFor="history-to">{t("history.toDateLabel")}</label>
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
            <p>{t("history.ephemeralNote")}</p>
            <p>{t("history.viewNote")}</p>
          </div>
        </aside>

        <div className="history-list-column">
          {conversationId && selectedConversation && (
            <div className="ui-card history-detail-summary">
              <p className="history-subtitle">
                {selectedConversation.active
                  ? t("history.activeDetailNote")
                  : t("history.archivedDetailNote")}
              </p>
            </div>
          )}

          {!conversationId && visibleConversations.length > 0 && (
            <section
              className="history-section"
              aria-label={t("history.conversationListLabel")}
            >
              <h2>
                {t("history.savedConversations", { count: visibleConversations.length })}
              </h2>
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
                                  ? t("history.badgeActive")
                                  : conv.status === "archived"
                                    ? t("history.badgeArchived")
                                    : t("history.badgeRetained")}
                              </Badge>
                              {conv.id === selectedId && (
                                <Badge tone="info">{t("history.badgePreview")}</Badge>
                              )}
                              <Badge tone="neutral">
                                {t("history.originalCharacterWithName", {
                                  name: conv.character?.name ?? conv.persona_name,
                                })}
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
                                    ? t("history.sourceExpired")
                                    : t("history.retentionRemaining", {
                                        days: cardTtl.remainingDays,
                                      })}
                                </Badge>
                              )}
                              {sources && sources.widgets > 0 && (
                                <Badge tone="neutral">
                                  {t("history.widgetCount", { count: sources.widgets })}
                                </Badge>
                              )}
                              {sources && sources.attachments > 0 && (
                                <Badge tone="neutral">
                                  {t("history.attachmentCount", {
                                    count: sources.attachments,
                                  })}
                                </Badge>
                              )}
                              <span className="conversation-time">
                                {formatDateTimeInZone(conv.last_activity ?? conv.created_at, timeZone)}
                              </span>
                              <span className="conversation-count">
                                {t("history.messageCount", { count: conv.message_count ?? 0 })}
                              </span>
                            </span>
                            <span className="conversation-preview">
                              {conv.preview || t("history.noMessages")}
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
                              {t("history.reopenConversation")}
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              aria-label={t("history.conversationMenuAria", {
                                label: conv.preview || t("history.conversationFallback"),
                              })}
                              aria-haspopup="menu"
                              aria-expanded={menuOpen}
                              onClick={() => setMenuFor(menuOpen ? null : conv.id)}
                            >
                              ⋯
                            </Button>
                            {menuOpen && (
                              <div
                                className="conversation-menu"
                                role="menu"
                                aria-label={t("history.conversationMenu")}
                              >
                                <button
                                  type="button"
                                  role="menuitem"
                                  onClick={() => {
                                    setMenuFor(null);
                                    navigateTo(`/app/chat/${encodeURIComponent(conv.id)}`);
                                  }}
                                >
                                  {t("history.reopenConversation")}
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
                                  {t("history.deleteConversation")}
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

          <section className="history-section" aria-label={t("history.messageLogLabel")}>
            <h2>
              {conversationId
                ? t("history.conversationMessagesCount", { count: visibleMessages.length })
                : t("history.searchResultsCount", { count: visibleMessages.length })}
            </h2>

            {effectiveState === "loading" && (
              <p className="history-state-message" aria-live="polite">
                {t("history.loadingMessages")}
              </p>
            )}

            {effectiveState === "empty" && (
              <div className="history-empty ui-card">
                <p>{t("history.empty")}</p>
                {(appliedFilters.q || appliedFilters.from_date || appliedFilters.to_date || characterFilter) && (
                  <Button size="sm" variant="ghost" onClick={handleResetFilters}>
                    {t("history.resetFilters")}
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
                              ? t("history.roleUser")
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
                            {t(STATE_LABEL_KEYS[message.state])}
                          </Badge>
                          <time dateTime={message.created_at}>
                            {formatDateTimeInZone(message.created_at, timeZone)}
                          </time>
                          {message.expired && (
                            <Badge tone="warning">{t("history.sourceExpired")}</Badge>
                          )}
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
                              {t("history.openConversation")}
                            </Button>
                          )}
                        </div>
                        {message.expired ? (
                          <p className="history-message-text">
                            {t("history.expiredNotice")}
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
                          <ul
                            className="history-attachments"
                            aria-label={t("history.attachmentsLabel")}
                          >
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

        <aside className="history-detail-panel" aria-label={t("history.detailPanelLabel")}>
          {highlighted ? (
            <div className="ui-card history-detail-card">
              <div className="history-detail-character">
                <CompanionAvatar name={highlighted.persona_name} src={highlightedAvatar} />
                <div>
                  <strong>{highlighted.persona_name}</strong>
                  <span className="history-detail-meta">
                    {t("history.originalCharacterMeta", {
                      name: highlighted.character?.name ?? highlighted.persona_name,
                      version: highlighted.bundle_version
                        ? `v${highlighted.bundle_version}`
                        : t("history.noVersion"),
                    })}
                  </span>
                </div>
              </div>
              <p className="history-detail-preview">
                {highlighted.preview || t("history.noMessages")}
              </p>
              <p className="history-detail-meta">
                {t("history.lastActivityMeta", {
                  date: formatDateTimeInZone(
                    highlighted.last_activity ?? highlighted.created_at,
                    timeZone,
                  ),
                  count: highlighted.message_count ?? 0,
                })}
              </p>
              <p className="history-detail-meta">
                {t("history.activeCharacterUnchanged", {
                  name: selectedConversation?.persona_name ?? highlighted.persona_name,
                })}
              </p>
              {(highlightedWidgets > 0 || highlightedAttachments > 0) && (
                <div className="history-detail-sources">
                  <span className="history-detail-meta">{t("history.sourcesLabel")}</span>
                  <div className="history-detail-source-badges">
                    {highlightedWidgets > 0 && (
                      <Badge tone="neutral">
                        {t("history.widgetCount", { count: highlightedWidgets })}
                      </Badge>
                    )}
                    {highlightedAttachments > 0 && (
                      <Badge tone="neutral">
                        {t("history.attachmentCount", { count: highlightedAttachments })}
                      </Badge>
                    )}
                  </div>
                </div>
              )}
              {ttl && (
                <div className="history-ttl">
                  <p className="history-detail-meta">
                    {t("history.expiryWithRemaining", {
                      date: ttl.expiry ?? SERVER_TIME_PLACEHOLDER,
                      days: Math.max(0, ttl.remainingDays),
                    })}
                  </p>
                  <div
                    className="history-ttl-bar"
                    role="progressbar"
                    aria-label={t("history.retentionBarLabel")}
                    aria-valuemin={0}
                    aria-valuemax={retentionDays}
                    aria-valuenow={Math.max(0, ttl.remainingDays)}
                  >
                    <span style={{ width: `${Math.round(ttl.progress * 100)}%` }} />
                  </div>
                  <p className="history-detail-meta">
                    {t("history.expiryNote")}
                  </p>
                </div>
              )}
              <div className="history-detail-actions">
                <Button
                  size="sm"
                  variant="primary"
                  onClick={() => navigateTo(`/app/chat/${encodeURIComponent(highlighted.id)}`)}
                >
                  {t("history.reopenConversation")}
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy}
                  onClick={() => setPendingDelete(highlighted)}
                >
                  {t("history.deleteConversation")}
                </Button>
              </div>
              <p className="history-detail-meta">
                {t("history.deleteWarning")}
              </p>
            </div>
          ) : (
            <div className="ui-card history-detail-card history-detail-empty">
              <p>{t("history.selectConversationHint")}</p>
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
            aria-label={t("history.deleteConfirmLabel")}
          >
            <h2>{t("history.deleteConversation")}</h2>
            <p>{t("history.deleteWarning")}</p>
            <div className="modal-actions">
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => setPendingDelete(null)}>
                {t("history.cancel")}
              </Button>
              <Button size="sm" variant="primary" disabled={busy} onClick={() => void confirmDelete()}>
                {t("history.delete")}
              </Button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
