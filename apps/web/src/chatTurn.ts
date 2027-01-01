import type { Message, TurnState } from "./chat.ts";
import { t } from "./i18n/store.ts";
import type { MessageKey } from "./i18n/catalogs/ko.ts";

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

const REPLY_FAILURE_KEYS: Record<string, MessageKey> = {
  rate_limited: "chatTurn.rate_limited",
  timeout: "chatTurn.timeout",
  unsupported_model: "chatTurn.unsupported_model",
  auth_failed: "chatTurn.auth_failed",
  endpoint_blocked: "chatTurn.endpoint_blocked",
  endpoint_unresolved: "chatTurn.endpoint_unresolved",
  provider_busy: "chatTurn.provider_busy",
  REQUEST_QUEUE_FULL: "chatTurn.queueFull",
};

// Tool policy/execution failures can surface as a failed turn's error_code.
const TOOL_FAILURE_KEYS: Record<string, MessageKey> = {
  immutable_deny: "chatTurn.tool.immutable_deny",
  tool_disabled: "chatTurn.tool.tool_disabled",
  tool_scope_denied: "chatTurn.tool.tool_scope_denied",
  resource_scope_denied: "chatTurn.tool.resource_scope_denied",
  tool_timeout: "chatTurn.tool.tool_timeout",
  tool_adapter_failed: "chatTurn.tool.tool_adapter_failed",
  tool_unavailable: "chatTurn.tool.tool_unavailable",
  transport_unavailable: "chatTurn.tool.transport_unavailable",
  tool_call_limit_exceeded: "chatTurn.tool.tool_call_limit_exceeded",
  model_step_limit_exceeded: "chatTurn.tool.model_step_limit_exceeded",
  invalid_arguments: "chatTurn.tool.invalid_arguments",
  tool_schema_invalid: "chatTurn.tool.tool_schema_invalid",
  tool_output_invalid: "chatTurn.tool.tool_output_invalid",
  tool_input_required: "chatTurn.tool.tool_input_required",
  unknown_tool: "chatTurn.tool.unknown_tool",
  mail_read_only: "chatTurn.tool.mail_read_only",
  permission_filter_denied: "chatTurn.tool.permission_filter_denied",
  malformed_tool_call: "chatTurn.tool.malformed_tool_call",
  tool_outcome_unknown: "chatTurn.tool.tool_outcome_unknown",
  // Other ToolError codes reuse the closest localized tool message.
  cwd_not_allowed: "chatTurn.tool.resource_scope_denied",
  command_not_allowed: "chatTurn.tool.resource_scope_denied",
  idempotency_conflict: "chatTurn.tool.tool_unavailable",
  legacy_approval_record_obsolete: "chatTurn.tool.tool_unavailable",
  policy_changed: "chatTurn.tool.tool_unavailable",
  policy_missing: "chatTurn.tool.tool_unavailable",
  principal_changed: "chatTurn.tool.tool_unavailable",
};

const TOOL_FAILURE_PREFIXES: ReadonlyArray<readonly [string, MessageKey]> = [
  ["mail_", "chatTurn.tool.mail_read_only"],
  ["permission_filter_", "chatTurn.tool.permission_filter_denied"],
  ["integration_", "chatTurn.tool.tool_unavailable"],
  ["tool_", "chatTurn.tool.tool_unavailable"],
];

/** User-facing failure text for a failed turn's error code. */
export function replyFailureMessage(code: string | null | undefined): string {
  if (!code) return t("chatTurn.default");
  const direct = REPLY_FAILURE_KEYS[code] ?? TOOL_FAILURE_KEYS[code];
  if (direct) return t(direct);
  const prefix = TOOL_FAILURE_PREFIXES.find(([value]) => code.startsWith(value));
  if (prefix) return t(prefix[1]);
  return t("chatTurn.default");
}
