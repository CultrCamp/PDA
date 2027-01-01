import { SEMANTIC_TOKEN_KEYS, TOKEN_CSS_VAR_NAMES } from "./appearance.ts";
import type { Message, MessagePart, WidgetPart } from "./chat";

export const WIDGET_TOKEN_CSS_VAR_NAMES: readonly string[] = Object.freeze(
  SEMANTIC_TOKEN_KEYS.map((token) => TOKEN_CSS_VAR_NAMES[token]),
);

const WIDGET_DOCUMENT_STYLE = `
:root { color-scheme: light dark; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: transparent; }
body {
  font-family: "Pretendard", system-ui, -apple-system, "Segoe UI", sans-serif;
  font-size: 13px;
  line-height: 1.5;
  color: var(--color-text, inherit);
  padding: 12px 14px;
  word-break: break-word;
}
.pda-widget { display: grid; gap: 8px; }
.pda-widget-header { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.pda-widget-header h3 { margin: 0; font-size: 14px; font-weight: 700; }
.pda-widget-subtitle { margin: 2px 0 0; font-size: 11px; color: var(--color-text-subtle, inherit); }
.pda-widget-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 8px; }
.pda-widget-metric { border: 1px solid var(--color-border, currentColor); border-radius: 10px; padding: 8px; display: grid; gap: 2px; background: var(--color-base, transparent); }
.pda-widget-metric-label { font-size: 11px; color: var(--color-text-subtle, inherit); }
.pda-widget-metric-value { font-size: 13px; font-weight: 700; }
.pda-tone-ok { border-color: var(--color-success-border, currentColor); }
.pda-tone-warn { border-color: var(--color-warning-border, currentColor); }
.pda-tone-fail { border-color: var(--color-danger-border, currentColor); }
.pda-widget-badge { display: inline-block; padding: 2px 8px; border-radius: 999px; border: 1px solid currentColor; font-size: 11px; font-weight: 500; width: fit-content; }
.pda-widget-list { margin: 0; padding-left: 1.2rem; }
.pda-widget-table { border-collapse: collapse; width: 100%; font-size: 12px; }
.pda-widget-table th, .pda-widget-table td { border: 1px solid var(--color-border, currentColor); padding: 4px 6px; text-align: left; vertical-align: top; }
.pda-widget-text { margin: 0; }
`;

const TOKEN_NAME = /^--color-[a-z0-9-]+$/;
const TOKEN_VALUE = /^[#(),.%\sa-z0-9-]+$/i;

function tokenOverrides(tokens: Readonly<Record<string, string>>): string {
  return Object.entries(tokens)
    .filter(([name, value]) => TOKEN_NAME.test(name) && TOKEN_VALUE.test(value))
    .map(([name, value]) => `${name}:${value};`)
    .join("");
}

export function wrapWidgetDocument(
  html: string,
  tokens: Readonly<Record<string, string>> = {},
): string {
  const overrides = tokenOverrides(tokens);
  return [
    "<!doctype html>",
    '<html lang="ko"><head><meta charset="utf-8">',
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:">',
    `<style>${overrides ? `:root{${overrides}}` : ""}${WIDGET_DOCUMENT_STYLE}</style>`,
    "</head><body>",
    html,
    "</body></html>",
  ].join("");
}

export function widgetParts(parts: readonly MessagePart[] | undefined): WidgetPart[] {
  return (parts ?? []).filter((part): part is WidgetPart => part.type === "widget");
}

export interface CompletedTurnSnapshot {
  readonly turnId: string;
  readonly text: string;
  readonly widgetParts: readonly WidgetPart[];
}

export type WidgetRailMessage = Pick<Message, "role" | "state" | "parts"> &
  Partial<Pick<Message, "turn_id">>;

export function hasSucceededAssistantReply(
  messages: readonly (Pick<Message, "role" | "state"> & Partial<Pick<Message, "turn_id">>)[],
  turnId: string,
): boolean {
  return messages.some(
    (message) =>
      message.role === "assistant" &&
      message.state === "succeeded" &&
      message.turn_id === turnId,
  );
}

/** Keeps a completed turn snapshot active until its REST assistant row is merged. */
export function activeCompletedTurnSnapshot(
  snapshot: CompletedTurnSnapshot | null | undefined,
  messages: readonly Pick<Message, "role" | "state" | "turn_id">[],
): CompletedTurnSnapshot | null {
  if (!snapshot) return null;
  return hasSucceededAssistantReply(messages, snapshot.turnId) ? null : snapshot;
}

/** Content signature used when a widget set has no turn id to identify it. */
export function widgetSetSignature(parts: readonly WidgetPart[]): string {
  let hash = 0x811c9dc5;
  let length = 0;
  const write = (value: string) => {
    length += value.length;
    for (let index = 0; index < value.length; index += 1) {
      hash ^= value.charCodeAt(index);
      hash = Math.imul(hash, 0x01000193);
    }
    hash ^= 0x1f;
    hash = Math.imul(hash, 0x01000193);
  };
  for (const part of parts) {
    write(part.widget_id ?? "");
    write(part.mode);
    write(part.template_hash);
    write(String(part.widget_version));
    write(part.html);
  }
  return `${parts.length}:${length}:${(hash >>> 0).toString(16)}`;
}

export interface WidgetRailResolution {
  readonly parts: readonly WidgetPart[];
  readonly setKey: string | null;
}

export function resolveWidgetRail(
  messages: readonly WidgetRailMessage[],
  partialWidgetList?: readonly WidgetPart[],
  completedTurn?: CompletedTurnSnapshot | null,
  partialTurnId?: string | null,
): WidgetRailResolution {
  const partial = widgetParts(partialWidgetList);
  if (partial.length > 0) {
    return {
      parts: partial,
      setKey: partialTurnId ? `turn:${partialTurnId}` : widgetSetSignature(partial),
    };
  }
  if (completedTurn && !hasSucceededAssistantReply(messages, completedTurn.turnId)) {
    const snapshotWidgets = widgetParts(completedTurn.widgetParts);
    if (snapshotWidgets.length > 0) {
      return { parts: snapshotWidgets, setKey: `turn:${completedTurn.turnId}` };
    }
  }
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message.role !== "assistant" || message.state !== "succeeded") continue;
    const widgets = widgetParts(message.parts);
    if (widgets.length > 0) {
      return {
        parts: widgets,
        setKey: message.turn_id ? `turn:${message.turn_id}` : widgetSetSignature(widgets),
      };
    }
  }
  return { parts: [], setKey: null };
}

export function resolveWidgetRailParts(
  messages: readonly WidgetRailMessage[],
  partialWidgetList?: readonly WidgetPart[],
  completedTurn?: CompletedTurnSnapshot | null,
): readonly WidgetPart[] {
  return resolveWidgetRail(messages, partialWidgetList, completedTurn).parts;
}
