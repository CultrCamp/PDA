import type { MessagePart, WidgetPart } from "./chat";

const WIDGET_DOCUMENT_STYLE = `
:root { color-scheme: light dark; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: transparent; }
body {
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  font-size: 14px;
  line-height: 1.45;
  color: #1f2933;
  padding: 10px;
  word-break: break-word;
}
.pda-widget { display: grid; gap: 8px; }
.pda-widget-header h3 { margin: 0; font-size: 1rem; }
.pda-widget-subtitle { margin: 2px 0 0; opacity: 0.75; }
.pda-widget-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 8px; }
.pda-widget-metric { border: 1px solid rgba(127, 127, 127, 0.35); border-radius: 8px; padding: 8px; display: grid; gap: 2px; }
.pda-widget-metric-label { font-size: 0.78rem; opacity: 0.75; }
.pda-widget-metric-value { font-size: 1.05rem; }
.pda-tone-ok { border-color: #2f855a; }
.pda-tone-warn { border-color: #b7791f; }
.pda-tone-fail { border-color: #c53030; }
.pda-widget-badge { display: inline-block; padding: 2px 8px; border-radius: 999px; border: 1px solid currentColor; font-size: 0.8rem; width: fit-content; }
.pda-widget-list { margin: 0; padding-left: 1.2rem; }
.pda-widget-table { border-collapse: collapse; width: 100%; font-size: 0.85rem; }
.pda-widget-table th, .pda-widget-table td { border: 1px solid rgba(127, 127, 127, 0.35); padding: 4px 6px; text-align: left; vertical-align: top; }
.pda-widget-text { margin: 0; }
@media (prefers-color-scheme: dark) { body { color: #e5e7eb; } }
`;

export function wrapWidgetDocument(html: string): string {
  return [
    "<!doctype html>",
    '<html lang="ko"><head><meta charset="utf-8">',
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:">',
    `<style>${WIDGET_DOCUMENT_STYLE}</style>`,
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
