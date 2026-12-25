import type { MessagePart, WidgetPart } from "./chat";

const WIDGET_DOCUMENT_STYLE = `
:root {
  color-scheme: light dark;
  --pda-text: #1f2933;
  --pda-surface: #f3f4f6;
  --pda-border: rgba(127, 127, 127, 0.35);
  --pda-muted: #6b7280;
  --pda-primary: #5e81f4;
  --pda-success: #2f855a;
  --pda-warning: #b7791f;
  --pda-danger: #c53030;
  --pda-info: #2563eb;
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: transparent; }
body {
  font-family: "Pretendard", system-ui, -apple-system, "Segoe UI", sans-serif;
  font-size: 13px;
  line-height: 1.5;
  color: var(--color-text, var(--pda-text));
  padding: 12px 14px;
  word-break: break-word;
}
.pda-widget { display: grid; gap: 8px; }
.pda-widget-header { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.pda-widget-header h3 { margin: 0; font-size: 14px; font-weight: 700; }
.pda-widget-subtitle { margin: 2px 0 0; font-size: 11px; color: var(--color-text-muted, var(--pda-muted)); }
.pda-widget-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 8px; }
.pda-widget-metric { border: 1px solid var(--color-border, var(--pda-border)); border-radius: 10px; padding: 8px; display: grid; gap: 2px; background: var(--color-base, transparent); }
.pda-widget-metric-label { font-size: 11px; color: var(--color-text-muted, var(--pda-muted)); }
.pda-widget-metric-value { font-size: 13px; font-weight: 700; }
.pda-tone-ok { border-color: var(--color-success, var(--pda-success)); }
.pda-tone-warn { border-color: var(--color-warning, var(--pda-warning)); }
.pda-tone-fail { border-color: var(--color-danger, var(--pda-danger)); }
.pda-widget-badge { display: inline-block; padding: 2px 8px; border-radius: 999px; border: 1px solid currentColor; font-size: 11px; font-weight: 500; width: fit-content; }
.pda-widget-list { margin: 0; padding-left: 1.2rem; }
.pda-widget-table { border-collapse: collapse; width: 100%; font-size: 12px; }
.pda-widget-table th, .pda-widget-table td { border: 1px solid var(--color-border, var(--pda-border)); padding: 4px 6px; text-align: left; vertical-align: top; }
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

export function inlineWidgetParts(
  parts: readonly MessagePart[] | undefined,
): WidgetPart[] {
  return widgetParts(parts).filter((part) => part.placement !== "screen");
}

export function screenWidgetParts(
  parts: readonly MessagePart[] | undefined,
): WidgetPart[] {
  return widgetParts(parts).filter((part) => part.placement === "screen");
}
