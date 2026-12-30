import type { Message, TurnState } from "./chat.ts";

export type TurnOutcome = "pending" | Exclude<TurnState, "queued" | "running">;

/** Resolves a turn's visible outcome from its user/assistant messages. */
export function turnOutcome(messages: readonly Message[], turnId: string): TurnOutcome {
  const states = messages
    .filter((message) => message.turn_id === turnId)
    .map((message) => message.state);
  if (states.includes("succeeded")) return "succeeded";
  if (states.includes("failed")) return "failed";
  if (states.includes("cancelled")) return "cancelled";
  return "pending";
}

/** A turn is finished once its reply exists or its job reached a terminal state. */
export function isTurnFinished(messages: readonly Message[], turnId: string): boolean {
  return turnOutcome(messages, turnId) !== "pending";
}

/** Assistant reply of the turn immediately before the given turn, kept while a new reply is pending. */
export function previousAssistantReply(
  messages: readonly Message[],
  latestTurnId: string | undefined,
): Message | undefined {
  if (!latestTurnId) return undefined;
  let previousTurnId: string | undefined;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.turn_id === latestTurnId) continue;
    if (message.role === "user") {
      previousTurnId = message.turn_id;
      break;
    }
  }
  if (!previousTurnId) return undefined;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.turn_id === previousTurnId && message.role === "assistant") {
      return message;
    }
  }
  return undefined;
}

const REPLY_FAILURE_MESSAGES: Record<string, string> = {
  rate_limited: "요청이 많아 응답을 만들지 못했습니다. 잠시 후 다시 시도해 주세요.",
  timeout: "응답 시간이 초과되었습니다. 다시 시도해 주세요.",
  unsupported_model: "현재 모델로는 응답을 만들 수 없습니다. Provider 설정을 확인해 주세요.",
  auth_failed: "Provider 인증에 실패했습니다. Provider 설정을 확인해 주세요.",
  endpoint_blocked: "Provider 주소가 허용되지 않았습니다. Provider 설정을 확인해 주세요.",
  endpoint_unresolved: "Provider 호스트를 찾을 수 없습니다. Provider 설정을 확인해 주세요.",
  provider_busy: "다른 응답을 처리하고 있습니다. 잠시 후 다시 시도해 주세요.",
  REQUEST_QUEUE_FULL: "요청이 많아 대기 중입니다. 잠시 후 다시 시도해 주세요.",
};

const DEFAULT_REPLY_FAILURE_MESSAGE =
  "응답을 작성하지 못했습니다. 다시 메시지를 보내 주세요.";

/** User-facing failure text for a failed turn's error code. */
export function replyFailureMessage(code: string | null | undefined): string {
  if (!code) return DEFAULT_REPLY_FAILURE_MESSAGE;
  return REPLY_FAILURE_MESSAGES[code] ?? DEFAULT_REPLY_FAILURE_MESSAGE;
}
