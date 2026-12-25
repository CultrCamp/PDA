import { useEffect, useMemo, useState } from "react";
import { APPEARANCE_EVENT } from "./appearance";
import type { WidgetPart } from "./chat";
import { wrapWidgetDocument } from "./widgets";

const WIDGET_TOKEN_NAMES = [
  "--color-bg",
  "--color-base",
  "--color-surface",
  "--color-surface-2",
  "--color-border",
  "--color-border-strong",
  "--color-text",
  "--color-text-muted",
  "--color-primary",
  "--color-success",
  "--color-warning",
  "--color-danger",
  "--color-info",
] as const;

function readWidgetTokens(): Record<string, string> {
  if (typeof document === "undefined" || typeof window.getComputedStyle !== "function") {
    return {};
  }
  const style = window.getComputedStyle(document.documentElement);
  const tokens: Record<string, string> = {};
  for (const name of WIDGET_TOKEN_NAMES) {
    const value = style.getPropertyValue(name).trim();
    if (value) tokens[name] = value;
  }
  return tokens;
}

export interface WidgetFrameProps {
  readonly part: WidgetPart;
  readonly screen?: boolean;
}

export function WidgetFrame({ part, screen = false }: WidgetFrameProps) {
  const title = part.widget_id ? `위젯 ${part.widget_id}` : "위젯";
  const [tokens, setTokens] = useState<Record<string, string>>(readWidgetTokens);

  useEffect(() => {
    const sync = () => setTokens(readWidgetTokens());
    window.addEventListener(APPEARANCE_EVENT, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(APPEARANCE_EVENT, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);

  const documentHtml = useMemo(() => wrapWidgetDocument(part.html, tokens), [part.html, tokens]);

  return (
    <figure
      className={`widget-frame${screen ? " widget-frame-screen" : ""}`}
      data-widget-mode={part.mode}
      data-widget-placement={part.placement}
      data-widget-id={part.widget_id ?? undefined}
    >
      <iframe
        title={title}
        sandbox=""
        referrerPolicy="no-referrer"
        loading="lazy"
        srcDoc={documentHtml}
      />
    </figure>
  );
}
