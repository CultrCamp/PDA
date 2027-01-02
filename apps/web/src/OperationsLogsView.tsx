import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import { OperationsFailureNotice, OperationsTabs } from "./OperationsSettings";
import {
  DEFAULT_LOG_FOLLOW,
  LOG_COMPONENTS,
  LOG_FOLLOW_INTERVAL_MS,
  classifyOperationsFailure,
  filterLogEvents,
  formatLogFields,
  logEventKey,
  logEventTraceId,
  logLevelTone,
  mergeFollowLogEvents,
  operationsComponentLabel,
  operationsComponentOptions,
  readOperationsLogs,
  toggleComponent,
} from "./operations";
import type { OperationsFailure, OperationsLogEvent } from "./operations";
import { useDisplayTimezone } from "./ServerTimezoneContext";
import { formatDateTimeInZone } from "./serverTimezoneFormat";
import { Badge, Button } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";

const PAGE_LIMIT = 100;

export function OperationsLogsView() {
  const { t, locale } = useI18n();
  const timeZone = useDisplayTimezone();
  const [knownComponents, setKnownComponents] = useState<string[]>([]);
  const [selected, setSelected] = useState<string[]>(() =>
    LOG_COMPONENTS.map((item) => item.id),
  );
  const [level, setLevel] = useState("");
  const [traceInput, setTraceInput] = useState("");
  const [traceFilter, setTraceFilter] = useState("");
  const [follow, setFollow] = useState(DEFAULT_LOG_FOLLOW);
  const [items, setItems] = useState<OperationsLogEvent[]>([]);
  const [nextCursor, setNextCursor] = useState<number | string | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [failure, setFailure] = useState<OperationsFailure | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const knownIdsRef = useRef<Set<string>>(
    new Set(LOG_COMPONENTS.map((item) => item.id)),
  );
  const touchedRef = useRef(false);
  const moreControllerRef = useRef<AbortController | null>(null);

  const options = useMemo(
    () => operationsComponentOptions(knownComponents),
    [knownComponents, locale],
  );

  const applyKnownComponents = useCallback(
    (known: readonly string[] | null | undefined) => {
      if (!known || known.length === 0) return;
      const fresh: string[] = [];
      for (const raw of known) {
        if (typeof raw !== "string") continue;
        const id = raw.trim();
        if (!id || knownIdsRef.current.has(id)) continue;
        knownIdsRef.current.add(id);
        fresh.push(id);
      }
      if (fresh.length === 0) return;
      setKnownComponents((previous) => [...previous, ...fresh]);
      if (!touchedRef.current) {
        setSelected((previous) => [...previous, ...fresh]);
      }
    },
    [],
  );

  useEffect(() => {
    moreControllerRef.current?.abort();
    moreControllerRef.current = null;
    setLoadingMore(false);
    setFailure(null);
    if (selected.length === 0) {
      setItems([]);
      setNextCursor(null);
      setUnavailable(false);
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setItems([]);
    setNextCursor(null);
    setUnavailable(false);
    void readOperationsLogs(
      {
        components: selected,
        level: level || undefined,
        trace_id: traceFilter || undefined,
      },
      controller.signal,
    ).then(
      (response) => {
        if (controller.signal.aborted) return;
        applyKnownComponents(response.known_components ?? response.components);
        setItems(response.items ?? []);
        setNextCursor(response.next_cursor ?? null);
        setUnavailable(response.unavailable === true);
        setLoading(false);
      },
      (reason: unknown) => {
        if (controller.signal.aborted) return;
        setFailure(classifyOperationsFailure(reason, t("operations.error.loadLogs")));
        setLoading(false);
      },
    );
    return () => controller.abort();
  }, [selected, level, traceFilter, reloadKey, applyKnownComponents]);

  useEffect(() => {
    return () => {
      moreControllerRef.current?.abort();
      moreControllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!follow) return;
    if (selected.length === 0) return;
    if (loading) return;
    if (failure?.kind === "denied") return;

    let cancelled = false;
    let stopped = false;
    let inFlight = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let controller: AbortController | null = null;

    function clearTimer() {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    }

    function isHidden(): boolean {
      return typeof document !== "undefined" && document.visibilityState === "hidden";
    }

    function schedule() {
      clearTimer();
      if (cancelled || stopped || inFlight || isHidden()) return;
      timer = setTimeout(() => {
        timer = null;
        void poll();
      }, LOG_FOLLOW_INTERVAL_MS);
    }

    async function poll() {
      if (cancelled || stopped || inFlight || isHidden()) return;
      inFlight = true;
      const active = new AbortController();
      controller = active;
      try {
        const response = await readOperationsLogs(
          {
            components: selected,
            level: level || undefined,
            trace_id: traceFilter || undefined,
            limit: PAGE_LIMIT,
          },
          active.signal,
        );
        if (cancelled || active.signal.aborted) return;
        applyKnownComponents(response.known_components ?? response.components);
        setItems((previous) => mergeFollowLogEvents(previous, response.items ?? []));
        setUnavailable(response.unavailable === true);
      } catch (reason: unknown) {
        if (cancelled || active.signal.aborted) return;
        const nextFailure = classifyOperationsFailure(
          reason,
          t("operations.error.loadLogs"),
        );
        if (nextFailure.kind === "denied") {
          stopped = true;
          setFailure(nextFailure);
          return;
        }
      } finally {
        inFlight = false;
        controller = null;
        if (!cancelled && !stopped) schedule();
      }
    }

    function onVisibilityChange() {
      if (cancelled) return;
      if (isHidden()) {
        clearTimer();
        return;
      }
      schedule();
    }

    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibilityChange);
    }
    schedule();

    return () => {
      cancelled = true;
      clearTimer();
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }
      controller?.abort();
    };
  }, [follow, selected, level, traceFilter, loading, failure?.kind, applyKnownComponents]);

  const visibleItems = useMemo(() => filterLogEvents(items, selected), [items, selected]);

  function onToggle(component: string) {
    touchedRef.current = true;
    setSelected((previous) => toggleComponent(previous, component));
  }

  function selectAll() {
    touchedRef.current = true;
    setSelected(options.map((item) => item.id));
  }

  function clearSelection() {
    touchedRef.current = true;
    setSelected([]);
  }

  function submitTraceFilter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setTraceFilter(traceInput.trim());
  }

  async function loadMore() {
    if (nextCursor === null || loadingMore) return;
    moreControllerRef.current?.abort();
    const controller = new AbortController();
    moreControllerRef.current = controller;
    setLoadingMore(true);
    setFailure(null);
    try {
      const response = await readOperationsLogs(
        {
          components: selected,
          level: level || undefined,
          trace_id: traceFilter || undefined,
          cursor: nextCursor,
        },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      applyKnownComponents(response.known_components ?? response.components);
      setItems((previous) => {
        const seen = new Set(previous.map(logEventKey));
        const appended: OperationsLogEvent[] = [];
        for (const item of response.items ?? []) {
          const key = logEventKey(item);
          if (seen.has(key)) continue;
          seen.add(key);
          appended.push(item);
        }
        return appended.length === 0 ? previous : [...previous, ...appended];
      });
      setNextCursor(response.next_cursor ?? null);
      setUnavailable(response.unavailable === true);
    } catch (reason) {
      if (controller.signal.aborted) return;
      setFailure(classifyOperationsFailure(reason, t("operations.error.loadLogs")));
    } finally {
      if (!controller.signal.aborted) setLoadingMore(false);
    }
  }

  return (
    <div className="operations-page">
      <OperationsTabs active="logs" />
      <div className="settings-grid operations-settings">
        <section className="ui-card settings-card settings-grid-span operations-component-card">
          <div className="settings-card-head">
            <h2>{t("operations.logs.filterTitle")}</h2>
            <div className="operations-filter-actions">
              <Button size="sm" variant="ghost" onClick={selectAll}>
                {t("operations.logs.selectAll")}
              </Button>
              <Button size="sm" variant="ghost" onClick={clearSelection}>
                {t("operations.logs.clearSelection")}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setReloadKey((key) => key + 1)}>
                {t("operations.common.refresh")}
              </Button>
            </div>
          </div>
          <fieldset className="operations-component-filter">
            <legend>{t("operations.logs.components")}</legend>
            <div className="operations-component-grid">
              {options.map((option) => (
                <label key={option.id} className="operations-component-option">
                  <input
                    type="checkbox"
                    checked={selected.includes(option.id)}
                    onChange={() => onToggle(option.id)}
                  />
                  <span>{option.label}</span>
                </label>
              ))}
            </div>
          </fieldset>
          <div className="operations-log-filters">
            <label className="operations-filter-field">
              <span>{t("operations.logs.level")}</span>
              <select value={level} onChange={(event) => setLevel(event.target.value)}>
                <option value="">{t("operations.common.all")}</option>
                <option value="debug">DEBUG</option>
                <option value="info">INFO</option>
                <option value="warning">WARNING</option>
                <option value="error">ERROR</option>
              </select>
            </label>
            <form className="operations-trace-form" onSubmit={submitTraceFilter}>
              <label className="operations-filter-field">
                <span>{t("operations.common.traceId")}</span>
                <input
                  type="search"
                  value={traceInput}
                  onChange={(event) => setTraceInput(event.target.value)}
                />
              </label>
              <Button type="submit" size="sm" variant="secondary">
                {t("operations.common.search")}
              </Button>
            </form>
          </div>
        </section>

        <section className="ui-card settings-card settings-grid-span operations-log-card">
          <div className="settings-card-head">
            <h2>{t("operations.logs.listTitle")}</h2>
            <label className="operations-follow-toggle">
              <input
                type="checkbox"
                role="switch"
                aria-label={t("operations.logs.followAria")}
                checked={follow}
                onChange={(event) => setFollow(event.target.checked)}
              />
              <span>Follow</span>
            </label>
          </div>
          {failure && <OperationsFailureNotice failure={failure} />}
          {selected.length === 0 ? (
            <p role="status" data-state="empty">
              {t("operations.logs.selectComponent")}
            </p>
          ) : loading && visibleItems.length === 0 && !failure ? (
            <p role="status" data-state="loading">
              {t("operations.logs.loading")}
            </p>
          ) : (
            <>
              {unavailable && (
                <p role="status" className="operations-unavailable" data-state="unavailable">
                  {t("operations.logs.unavailable")}
                </p>
              )}
              {!loading && !failure && !unavailable && visibleItems.length === 0 && (
                <p role="status" data-state="empty">
                  {t("operations.logs.empty")}
                </p>
              )}
              {visibleItems.length > 0 && (
                <ol className="operations-log-list">
                  {visibleItems.map((item, index) => {
                    const traceId = logEventTraceId(item);
                    const fieldsText = formatLogFields(item.fields);
                    return (
                      <li
                        key={`${item.timestamp}:${item.component}:${item.event}:${index}`}
                        className="operations-log-item"
                      >
                        <details>
                          <summary>
                            <time dateTime={item.timestamp}>
                              {formatDateTimeInZone(item.timestamp, timeZone)}
                            </time>
                            <Badge tone={logLevelTone(item.level)}>
                              {(item.level ?? "").toUpperCase()}
                            </Badge>
                            <span className="operations-log-component">
                              {operationsComponentLabel(item.component)}
                            </span>
                            <span className="operations-log-event">{item.event}</span>
                            {item.outcome && (
                              <span className="operations-meta">{item.outcome}</span>
                            )}
                            {typeof item.duration_ms === "number" && (
                              <span className="operations-meta">{item.duration_ms}ms</span>
                            )}
                          </summary>
                          <dl className="operations-definition operations-log-detail">
                            <div>
                              <dt>{t("operations.common.traceId")}</dt>
                              <dd>
                                {traceId ? (
                                  <code>{traceId}</code>
                                ) : (
                                  t("operations.common.none")
                                )}
                              </dd>
                            </div>
                            <div>
                              <dt>{t("operations.logs.reason")}</dt>
                              <dd>
                                {item.reason ? (
                                  <code>{item.reason}</code>
                                ) : (
                                  t("operations.common.none")
                                )}
                              </dd>
                            </div>
                            {fieldsText && (
                              <div>
                                <dt>{t("operations.logs.fields")}</dt>
                                <dd>
                                  <pre className="operations-log-fields">{fieldsText}</pre>
                                </dd>
                              </div>
                            )}
                          </dl>
                        </details>
                      </li>
                    );
                  })}
                </ol>
              )}
            </>
          )}
          {selected.length > 0 && nextCursor !== null && !failure && (
            <div className="operations-log-more">
              <Button
                size="sm"
                variant="secondary"
                disabled={loadingMore}
                onClick={() => void loadMore()}
              >
                {loadingMore
                  ? t("operations.logs.loadingMore")
                  : t("operations.logs.loadMore")}
              </Button>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
