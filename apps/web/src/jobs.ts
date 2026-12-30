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

export const JOB_STATE_LABELS: Record<string, string> = {
  queued: "대기",
  running: "진행 중",
  paused: "일시정지",
  retry_wait: "재시도 대기",
  cancel_pending: "취소 중",
  cancelled: "취소됨",
  succeeded: "완료",
  failed: "실패",
  dead_letter: "실패",
};

export function jobStateLabel(state: string): string {
  return JOB_STATE_LABELS[state] ?? state;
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

function csrfToken(): string {
  if (typeof document === "undefined") return "";
  return (
    document.cookie
      .split("; ")
      .find((cookie) => cookie.startsWith("__Host-pda-csrf="))
      ?.split("=")[1] ?? ""
  );
}

async function jobRequest<T>(path: string, signal: AbortSignal, timeoutMs = 7000): Promise<T> {
  const deadline = AbortSignal.timeout(timeoutMs);
  const combined = AbortSignal.any([signal, deadline]);
  const headers = new Headers();
  headers.set("X-CSRF-Token", csrfToken());
  const response = await fetch(`/api/v1${path}`, {
    cache: "no-store",
    headers,
    signal: combined,
  });
  if (isSessionExpiredStatus(response.status)) expireSession();
  if (!response.ok) {
    const error = (await response.json().catch(() => ({}))) as { code?: string; message?: string };
    throw new JobRequestError(
      response.status,
      error.message ?? "작업 서비스에 연결할 수 없습니다.",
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
