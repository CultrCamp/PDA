import { useCallback, useEffect, useState } from "react";
import { useDisplayTimezone } from "./ServerTimezoneContext";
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

const JOB_PRIORITY_LABELS: Record<string, string> = {
  P0: "긴급",
  P1: "높음",
  P2: "보통",
  P3: "낮음",
  P4: "낮음",
  P5: "낮음",
  P6: "낮음",
  urgent: "긴급",
  high: "높음",
  normal: "보통",
  low: "낮음",
};

function jobPriorityLabel(priority: string): string {
  return JOB_PRIORITY_LABELS[priority] ?? priority;
}

function formatCostUsd(micros: number): string {
  const [whole, fraction = ""] = (micros / 1_000_000).toFixed(6).split(".");
  const trimmed = fraction.replace(/0+$/, "").padEnd(2, "0");
  return `$${whole}.${trimmed}`;
}

function budgetText(job: JobView): string | null {
  if (!job.budget) return null;
  const parts: string[] = [];
  if (job.budget.max_tokens !== null) parts.push(`토큰 ${job.budget.max_tokens}`);
  if (job.budget.max_time_ms !== null) parts.push(`시간 ${job.budget.max_time_ms}ms`);
  if (job.budget.max_cost_micros !== null) {
    parts.push(`비용 ${formatCostUsd(job.budget.max_cost_micros)}`);
  }
  if (job.budget.max_calls !== null) parts.push(`호출 ${job.budget.max_calls}`);
  return parts.length > 0 ? parts.join(" · ") : null;
}

function usageText(job: JobView): string {
  const parts = [
    `토큰 ${job.usage.tokens}`,
    `실행 시간 ${job.usage.time_ms}ms`,
    `호출 ${job.usage.calls}`,
  ];
  if (job.usage.cost_micros > 0) {
    parts.push(`비용 ${formatCostUsd(job.usage.cost_micros)}`);
  }
  return parts.join(" · ");
}

export function AgenticTasksView({
  taskId,
  online = true,
  backendMode = "unknown",
}: AgenticTasksViewProps) {
  const timeZone = useDisplayTimezone();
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
            setError("작업을 불러오지 못했습니다.");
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
            setError("작업을 불러오지 못했습니다.");
          }
          setLoading(false);
        },
      );
    }
    return () => controller.abort();
  }, [blocked, reloadNonce, taskId]);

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

  const heading = taskId ? "작업 상세" : "작업";
  const hasData = taskId ? job !== null : items.length > 0;
  const budget = job ? budgetText(job) : null;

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
        backLabel="작업"
        onNavigate={navigateTo}
      />
      <header className="jobs-toolbar">
        <h2 id="jobs-heading">{heading}</h2>
        <Button size="sm" variant="ghost" onClick={reload}>
          새로고침
        </Button>
      </header>

      {!online && (
        <div className="state-banner state-banner-stale" role="alert">
          <span>서버에 연결할 수 없습니다.</span>
          <Button size="sm" onClick={reload}>
            다시 연결
          </Button>
        </div>
      )}
      {degraded && (
        <div className="state-banner state-banner-degraded" role="alert">
          <span>비상·저하 모드에서는 작업을 불러올 수 없습니다.</span>
        </div>
      )}

      <div className="jobs-body">
        {!blocked || hasData ? (
          denied ? (
            <div className="state-box state-box-denied" role="alert">
              <p>로그인이 필요합니다.</p>
              <Button size="sm" onClick={() => navigateTo("/login")}>
                로그인
              </Button>
            </div>
          ) : error ? (
            <div className="state-box state-box-error" role="alert">
              <p>작업을 불러오지 못했습니다.</p>
              <Button size="sm" onClick={reload}>
                다시 시도
              </Button>
            </div>
          ) : loading ? (
            <div className="state-box" role="status">
              <p>작업을 불러오는 중입니다.</p>
            </div>
          ) : taskId ? (
            notFound || !job ? (
              <div className="state-box" role="status">
                <p>작업을 찾을 수 없습니다.</p>
              </div>
            ) : (
              <div className="ui-card job-detail">
                <div className="job-item-head">
                  <Badge tone={stateTone(job.state)}>{jobStateLabel(job.state)}</Badge>
                  <span className="job-kind">{job.kind}</span>
                </div>
                <dl className="job-detail-grid">
                  <dt>종류</dt>
                  <dd>{job.kind}</dd>
                  <dt>상태</dt>
                  <dd>{jobStateLabel(job.state)}</dd>
                  <dt>우선순위</dt>
                  <dd>{jobPriorityLabel(job.priority)}</dd>
                  <dt>시도</dt>
                  <dd>{job.attempts}</dd>
                  <dt>생성</dt>
                  <dd>
                    <time dateTime={job.created_at}>
                      {formatDateTimeInZone(job.created_at, timeZone)}
                    </time>
                  </dd>
                  <dt>갱신</dt>
                  <dd>
                    <time dateTime={job.updated_at}>
                      {formatDateTimeInZone(job.updated_at, timeZone)}
                    </time>
                  </dd>
                  {job.next_attempt_at && (
                    <>
                      <dt>다음 시도</dt>
                      <dd>
                        <time dateTime={job.next_attempt_at}>
                          {formatDateTimeInZone(job.next_attempt_at, timeZone)}
                        </time>
                      </dd>
                    </>
                  )}
                  {job.paused_reason && (
                    <>
                      <dt>일시정지 사유</dt>
                      <dd>{job.paused_reason}</dd>
                    </>
                  )}
                  {job.cancel_reason && (
                    <>
                      <dt>취소 사유</dt>
                      <dd>{job.cancel_reason}</dd>
                    </>
                  )}
                  {job.last_error_code && (
                    <>
                      <dt>마지막 오류</dt>
                      <dd>실행 중 오류가 발생했습니다.</dd>
                    </>
                  )}
                  <dt>사용량</dt>
                  <dd>{usageText(job)}</dd>
                  {budget && (
                    <>
                      <dt>예산</dt>
                      <dd>{budget}</dd>
                    </>
                  )}
                </dl>
              </div>
            )
          ) : items.length === 0 ? (
            <div className="state-box" role="status">
              <p>작업이 없습니다.</p>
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
                        <span>우선순위 {jobPriorityLabel(item.priority)}</span>
                        <span>시도 {item.attempts}</span>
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
