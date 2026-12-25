import type { Message } from "./chat.ts";

/** A turn is finished once its reply exists or its job reached a terminal state. */
export function isTurnFinished(messages: readonly Message[], turnId: string): boolean {
  return messages.some(
    (message) =>
      message.turn_id === turnId &&
      (message.role === "assistant" ||
        (message.state !== "queued" && message.state !== "running")),
  );
}
