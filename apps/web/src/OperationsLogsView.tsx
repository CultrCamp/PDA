import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import { OperationsFailureNotice, OperationsTabs } from "./OperationsSettings";
import {
  LOG_COMPONENTS,
  classifyOperationsFailure,
  filterLogEvents,
  formatLogFields,
  logEventTraceId,
  logLevelTone,
  operationsComponentLabel,
  operationsComponentOptions,
  readOperationsLogs,
  toggleComponent,
} from "./operations";
import type { OperationsFailure, OperationsLogEvent } from "./operations";
import { useDisplayTimezone } from "./ServerTimezoneContext";
import { formatDateTimeInZone } from "./serverTimezoneFormat";
import { Badge, Button } from "./ui/primitives";

function logRowKey(item: OperationsLogEvent): string {
  return `${item.timestamp}:${item.component}:${item.event}:${logEventTraceId(item) ?? ""}`;
}

export function OperationsLogsView() {
  const timeZone = useDisplayTimezone();
  const [knownComponents, setKnownComponents] = useState<string[]>([]);
  const [selected, setSelected] = useState<string[]>(() =>
    LOG_COMPONENTS.map((item) => item.id),
  );
  const [level, setLevel] = useState("");
  const [traceInput, setTraceInput] = useState("");
  const [traceFilter, setTraceFilter] = useState("");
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

  const options = useMemo(() => operationsComponentOptions(knownComponents), [knownComponents]);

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
        setFailure(classifyOperationsFailure(reason, "로그를 불러올 수 없습니다."));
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
        const seen = new Set(previous.map(logRowKey));
        const appended: OperationsLogEvent[] = [];
        for (const item of response.items ?? []) {
          const key = logRowKey(item);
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
      setFailure(classifyOperationsFailure(reason, "로그를 불러올 수 없습니다."));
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
            <h2>로그 필터</h2>
            <div className="operations-filter-actions">
              <Button size="sm" variant="ghost" onClick={selectAll}>
                전체 선택
              </Button>
              <Button size="sm" variant="ghost" onClick={clearSelection}>
                선택 해제
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setReloadKey((key) => key + 1)}>
                새로고침
              </Button>
            </div>
          </div>
          <fieldset className="operations-component-filter">
            <legend>구성 요소</legend>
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
              <span>레벨</span>
              <select value={level} onChange={(event) => setLevel(event.target.value)}>
                <option value="">전체</option>
                <option value="debug">DEBUG</option>
                <option value="info">INFO</option>
                <option value="warning">WARNING</option>
                <option value="error">ERROR</option>
              </select>
            </label>
            <form className="operations-trace-form" onSubmit={submitTraceFilter}>
              <label className="operations-filter-field">
                <span>추적 ID</span>
                <input
                  type="search"
                  value={traceInput}
                  onChange={(event) => setTraceInput(event.target.value)}
                />
              </label>
              <Button type="submit" size="sm" variant="secondary">
                조회
              </Button>
            </form>
          </div>
        </section>

        <section className="ui-card settings-card settings-grid-span operations-log-card">
          <div className="settings-card-head">
            <h2>로그 목록</h2>
          </div>
          {failure && <OperationsFailureNotice failure={failure} />}
          {selected.length === 0 ? (
            <p role="status" data-state="empty">
              구성 요소를 선택하세요.
            </p>
          ) : loading && visibleItems.length === 0 && !failure ? (
            <p role="status" data-state="loading">
              로그 불러오는 중
            </p>
          ) : (
            <>
              {unavailable && (
                <p role="status" className="operations-unavailable" data-state="unavailable">
                  운영 로그를 사용할 수 없습니다.
                </p>
              )}
              {!loading && !failure && !unavailable && visibleItems.length === 0 && (
                <p role="status" data-state="empty">
                  로그가 없습니다.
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
                              <dt>추적 ID</dt>
                              <dd>{traceId ? <code>{traceId}</code> : "없음"}</dd>
                            </div>
                            <div>
                              <dt>사유</dt>
                              <dd>{item.reason ? <code>{item.reason}</code> : "없음"}</dd>
                            </div>
                            {fieldsText && (
                              <div>
                                <dt>필드</dt>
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
                {loadingMore ? "불러오는 중" : "더 보기"}
              </Button>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
