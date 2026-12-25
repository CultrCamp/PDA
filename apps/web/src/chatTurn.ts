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

/** Latest assistant reply from a turn before the given turn, kept while a new reply is pending. */
export function previousAssistantReply(
  messages: readonly Message[],
  latestTurnId: string | undefined,
): Message | undefined {
  if (!latestTurnId) return undefined;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.role === "assistant" && message.turn_id !== latestTurnId) {
      return message;
    }
  }
  return undefined;
}
