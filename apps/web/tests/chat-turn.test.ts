import assert from "node:assert/strict";
import test from "node:test";
import { previousAssistantReply } from "../src/chatTurn.ts";
import type { Message } from "../src/chat.ts";

function message(
  role: Message["role"],
  turnId: string,
  sequence: number,
  state: Message["state"] = "succeeded",
): Message {
  return {
    id: crypto.randomUUID(),
    turn_id: turnId,
    sequence,
    role,
    text: role === "user" ? "질문" : "응답",
    state,
    error_code: null,
    created_at: "2026-12-26T07:00:00Z",
  };
}

test("previousAssistantReply returns the last earlier reply while a new turn is pending", () => {
  const messages = [
    message("user", "turn-1", 1),
    message("assistant", "turn-1", 2),
    message("user", "turn-2", 3),
    message("assistant", "turn-2", 4),
    message("user", "turn-3", 5, "running"),
  ];
  assert.equal(previousAssistantReply(messages, "turn-3")?.turn_id, "turn-2");
  assert.equal(previousAssistantReply([], "turn-1"), undefined);
  assert.equal(previousAssistantReply(messages, undefined), undefined);
});

test("previousAssistantReply returns undefined when no earlier assistant reply exists", () => {
  const messages = [message("user", "turn-1", 1, "failed")];
  assert.equal(previousAssistantReply(messages, "turn-1"), undefined);
});
