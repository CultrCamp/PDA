import { useCallback, useEffect, useState } from "react";
import { useDisplayTimezone } from "./ServerTimezoneContext";
import { useI18n } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";
import { JobRequestError, jobStateLabel, readJob, readJobs } from "./jobs.ts";
import type { JobView } from "./jobs.ts";
import { linkClickHandler, navigateTo } from "./navigation.ts";
import { formatDateTimeInZone } from "./serverTimezoneFormat";
import { Badge, Button } from "./ui/primitives";
import type { BadgeTone } from "./ui/primitives";
import { MobileTopBar } from "./ui/shell";

export interface AgenticTasksViewProps {
  readonly taskId?: string;
  readonly online?: boolean;
  readonly backendMode?: "normal" | "degraded" | "unknown";
}

type AsyncState = "denied" | "error" | "degraded" | "stale" | "loading" | "empty" | "ready";

function stateTone(state: string): BadgeTone {
  switch (state) {
    case "succeeded":
      return "success";
    case "failed":
    case "dead_letter":
      return "danger";
    case "paused":
    case "retry_wait":
    case "cancel_pending":
      return "warning";
    case "queued":
    case "running":
      return "info";
    default:
      return "neutral";
  }
}

type Translate = (key: MessageKey, params?: Record<string, string | number>) => string;

const JOB_PRIORITY_KEYS: Record<string, MessageKey> = {
  P0: "tasks.priority.urgent",
  P1: "tasks.priority.high",
  P2: "tasks.priority.normal",
  P3: "tasks.priority.low",
  P4: "tasks.priority.low",
  P5: "tasks.priority.low",
  P6: "tasks.priority.low",
  urgent: "tasks.priority.urgent",
  high: "tasks.priority.high",
  normal: "tasks.priority.normal",
  low: "tasks.priority.low",
};

function jobPriorityLabel(priority: string, t: Translate): string {
  const key = JOB_PRIORITY_KEYS[priority];
  return key ? t(key) : priority;
}

function formatCostUsd(micros: number): string {
  const [whole, fraction = ""] = (micros / 1_000_000).toFixed(6).split(".");
  const trimmed = fraction.replace(/0+$/, "").padEnd(2, "0");
  return `$${whole}.${trimmed}`;
}

function budgetText(job: JobView, t: Translate): string | null {
  if (!job.budget) return null;
  const parts: string[] = [];
  if (job.budget.max_tokens !== null) {
    parts.push(t("tasks.budget.tokens", { count: job.budget.max_tokens }));
  }
  if (job.budget.max_time_ms !== null) {
    parts.push(t("tasks.budget.time", { ms: job.budget.max_time_ms }));
  }
  if (job.budget.max_cost_micros !== null) {
    parts.push(t("tasks.budget.cost", { cost: formatCostUsd(job.budget.max_cost_micros) }));
  }
  if (job.budget.max_calls !== null) {
    parts.push(t("tasks.budget.calls", { count: job.budget.max_calls }));
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}

function usageText(job: JobView, t: Translate): string {
  const parts = [
    t("tasks.usage.tokens", { count: job.usage.tokens }),
    t("tasks.usage.time", { ms: job.usage.time_ms }),
    t("tasks.usage.calls", { count: job.usage.calls }),
  ];
  if (job.usage.cost_micros > 0) {
    parts.push(t("tasks.usage.cost", { cost: formatCostUsd(job.usage.cost_micros) }));
  }
  return parts.join(" · ");
}

export function AgenticTasksView({
  taskId,
  online = true,
  backendMode = "unknown",
}: AgenticTasksViewProps) {
  const timeZone = useDisplayTimezone();
  const { t } = useI18n();
  const [items, setItems] = useState<JobView[]>([]);
  const [job, setJob] = useState<JobView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [denied, setDenied] = useState(false);
  const [notFound, setNotFound] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);
  const degraded = backendMode === "degraded";
  const blocked = !online || degraded;

  const reload = useCallback(() => setReloadNonce((value) => value + 1), []);

  useEffect(() => {
    if (blocked) {
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError("");
    setDenied(false);
    setNotFound(false);
    if (taskId) {
      setJob(null);
      void readJob(taskId, controller.signal).then(
        (value) => {
          if (controller.signal.aborted) return;
          setJob(value);
          setLoading(false);
        },
        (reason: unknown) => {
          if (controller.signal.aborted) return;
          if (
            reason instanceof JobRequestError &&
            (reason.status === 401 || reason.status === 403)
          ) {
            setDenied(true);
          } else if (reason instanceof JobRequestError && reason.status === 404) {
            setNotFound(true);
          } else {
            setError(t("tasks.loadError"));
          }
          setLoading(false);
        },
      );
    } else {
      setItems([]);
      void readJobs(controller.signal).then(
        (value) => {
          if (controller.signal.aborted) return;
          setItems(value);
          setLoading(false);
        },
        (reason: unknown) => {
          if (controller.signal.aborted) return;
          if (
            reason instanceof JobRequestError &&
            (reason.status === 401 || reason.status === 403)
          ) {
            setDenied(true);
          } else {
            setError(t("tasks.loadError"));
          }
          setLoading(false);
        },
      );
    }
    return () => controller.abort();
  }, [blocked, reloadNonce, taskId, t]);

  const asyncState: AsyncState = denied
    ? "denied"
    : error
      ? "error"
      : loading
        ? "loading"
        : !online
          ? "stale"
          : degraded
            ? "degraded"
            : taskId
              ? job
                ? "ready"
                : "empty"
              : items.length === 0
                ? "empty"
                : "ready";

  const heading = taskId ? t("tasks.detailTitle") : t("tasks.title");
  const hasData = taskId ? job !== null : items.length > 0;
  const budget = job ? budgetText(job, t) : null;

  return (
    <section
      className="jobs-view"
      aria-labelledby="jobs-heading"
      data-view={taskId ? "detail" : "list"}
      data-async-state={asyncState}
    >
      <MobileTopBar
        title={heading}
        backHref={taskId ? "/app/agentic-tasks" : undefined}
        backLabel={t("tasks.back")}
        onNavigate={navigateTo}
      />
      <header className="jobs-toolbar">
        <h2 id="jobs-heading">{heading}</h2>
        <Button size="sm" variant="ghost" onClick={reload}>
          {t("tasks.refresh")}
        </Button>
      </header>

      {!online && (
        <div className="state-banner state-banner-stale" role="alert">
          <span>{t("tasks.offline")}</span>
          <Button size="sm" onClick={reload}>
            {t("tasks.reconnect")}
          </Button>
        </div>
      )}
      {degraded && (
        <div className="state-banner state-banner-degraded" role="alert">
          <span>{t("tasks.degraded")}</span>
        </div>
      )}

      <div className="jobs-body">
        {!blocked || hasData ? (
          denied ? (
            <div className="state-box state-box-denied" role="alert">
              <p>{t("tasks.authRequired")}</p>
              <Button size="sm" onClick={() => navigateTo("/login")}>
                {t("tasks.login")}
              </Button>
            </div>
          ) : error ? (
            <div className="state-box state-box-error" role="alert">
              <p>{t("tasks.loadError")}</p>
              <Button size="sm" onClick={reload}>
                {t("tasks.retry")}
              </Button>
            </div>
          ) : loading ? (
            <div className="state-box" role="status">
              <p>{t("tasks.loading")}</p>
            </div>
          ) : taskId ? (
            notFound || !job ? (
              <div className="state-box" role="status">
                <p>{t("tasks.notFound")}</p>
              </div>
            ) : (
              <div className="ui-card job-detail">
                <div className="job-item-head">
                  <Badge tone={stateTone(job.state)}>{jobStateLabel(job.state)}</Badge>
                  <span className="job-kind">{job.kind}</span>
                </div>
                <dl className="job-detail-grid">
                  <dt>{t("tasks.field.kind")}</dt>
                  <dd>{job.kind}</dd>
                  <dt>{t("tasks.field.state")}</dt>
                  <dd>{jobStateLabel(job.state)}</dd>
                  <dt>{t("tasks.field.priority")}</dt>
                  <dd>{jobPriorityLabel(job.priority, t)}</dd>
                  <dt>{t("tasks.field.attempts")}</dt>
                  <dd>{job.attempts}</dd>
                  <dt>{t("tasks.field.created")}</dt>
                  <dd>
                    <time dateTime={job.created_at}>
                      {formatDateTimeInZone(job.created_at, timeZone)}
                    </time>
                  </dd>
                  <dt>{t("tasks.field.updated")}</dt>
                  <dd>
                    <time dateTime={job.updated_at}>
                      {formatDateTimeInZone(job.updated_at, timeZone)}
                    </time>
                  </dd>
                  {job.next_attempt_at && (
                    <>
                      <dt>{t("tasks.field.nextAttempt")}</dt>
                      <dd>
                        <time dateTime={job.next_attempt_at}>
                          {formatDateTimeInZone(job.next_attempt_at, timeZone)}
                        </time>
                      </dd>
                    </>
                  )}
                  {job.paused_reason && (
                    <>
                      <dt>{t("tasks.field.pausedReason")}</dt>
                      <dd>{job.paused_reason}</dd>
                    </>
                  )}
                  {job.cancel_reason && (
                    <>
                      <dt>{t("tasks.field.cancelReason")}</dt>
                      <dd>{job.cancel_reason}</dd>
                    </>
                  )}
                  {job.last_error_code && (
                    <>
                      <dt>{t("tasks.field.lastError")}</dt>
                      <dd>{t("tasks.field.lastErrorDetail")}</dd>
                    </>
                  )}
                  <dt>{t("tasks.field.usage")}</dt>
                  <dd>{usageText(job, t)}</dd>
                  {budget && (
                    <>
                      <dt>{t("tasks.field.budget")}</dt>
                      <dd>{budget}</dd>
                    </>
                  )}
                </dl>
              </div>
            )
          ) : items.length === 0 ? (
            <div className="state-box" role="status">
              <p>{t("tasks.empty")}</p>
            </div>
          ) : (
            <ul className="jobs-list">
              {items.map((item) => {
                const href = `/app/agentic-tasks/${encodeURIComponent(item.id)}`;
                return (
                  <li key={item.id} className="job-item">
                    <a
                      className="job-item-link"
                      href={href}
                      onClick={linkClickHandler(href, navigateTo)}
                    >
                      <span className="job-item-head">
                        <Badge tone={stateTone(item.state)}>{jobStateLabel(item.state)}</Badge>
                        <span className="job-kind">{item.kind}</span>
                      </span>
                      <span className="job-meta">
                        <span>
                          {t("tasks.list.priority", {
                            priority: jobPriorityLabel(item.priority, t),
                          })}
                        </span>
                        <span>{t("tasks.list.attempts", { attempts: item.attempts })}</span>
                        <time dateTime={item.updated_at}>
                          {formatDateTimeInZone(item.updated_at, timeZone)}
                        </time>
                      </span>
                    </a>
                  </li>
                );
              })}
            </ul>
          )
        ) : null}
      </div>
    </section>
  );
}
