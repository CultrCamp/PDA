import { authenticatedFetch, csrfToken } from "./authApi.ts";
import { t } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry.ts";

export type JobBudgetView = {
  max_tokens: number | null;
  max_time_ms: number | null;
  max_cost_micros: number | null;
  max_calls: number | null;
};

export type JobUsageView = {
  tokens: number;
  time_ms: number;
  cost_micros: number;
  calls: number;
};

export type JobView = {
  id: string;
  kind: string;
  state: string;
  priority: string;
  attempts: number;
  lease_epoch: number;
  created_at: string;
  updated_at: string;
  next_attempt_at: string | null;
  paused_reason: string | null;
  cancel_reason: string | null;
  last_error_code: string | null;
  budget: JobBudgetView | null;
  usage: JobUsageView;
  version: number;
};

export type JobPage = {
  items: JobView[];
};

const JOB_STATE_KEYS: Record<string, MessageKey> = {
  queued: "tasks.job.state.queued",
  running: "tasks.job.state.running",
  paused: "tasks.job.state.paused",
  retry_wait: "tasks.job.state.retry_wait",
  cancel_pending: "tasks.job.state.cancel_pending",
  cancelled: "tasks.job.state.cancelled",
  succeeded: "tasks.job.state.succeeded",
  failed: "tasks.job.state.failed",
  dead_letter: "tasks.job.state.dead_letter",
};

export const JOB_STATE_LABELS: Record<string, string> = Object.fromEntries(
  Object.entries(JOB_STATE_KEYS).map(([state, key]) => [state, t(key)]),
);

export function jobStateLabel(state: string): string {
  const key = JOB_STATE_KEYS[state];
  return key ? t(key) : state;
}

export class JobRequestError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, message: string, code = "request_error") {
    super(message);
    this.name = "JobRequestError";
    this.status = status;
    this.code = code;
  }
}

async function jobRequest<T>(path: string, signal: AbortSignal, timeoutMs = 7000): Promise<T> {
  const deadline = AbortSignal.timeout(timeoutMs);
  const combined = AbortSignal.any([signal, deadline]);
  const headers = new Headers();
  headers.set("X-CSRF-Token", csrfToken());
  const url = `/api/v1${path}`;
  const response = await authenticatedFetch(url, {
    cache: "no-store",
    headers,
    signal: combined,
  });
  if (isSessionExpiredStatus(response.status)) expireSession();
  if (!response.ok) {
    const error = (await response.json().catch(() => ({}))) as { code?: string; message?: string };
    throw new JobRequestError(
      response.status,
      error.message ?? t("tasks.job.connectionError"),
      error.code ?? "request_error",
    );
  }
  return response.json() as Promise<T>;
}

export async function readJobs(signal: AbortSignal): Promise<JobView[]> {
  const page = await jobRequest<JobPage>("/jobs", signal);
  return Array.isArray(page?.items) ? page.items : [];
}

export async function readJob(jobId: string, signal: AbortSignal): Promise<JobView> {
  return jobRequest<JobView>(`/jobs/${encodeURIComponent(jobId)}`, signal);
}
