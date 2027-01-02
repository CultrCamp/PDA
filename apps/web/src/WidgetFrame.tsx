import { useEffect, useMemo, useState } from "react";
import { APPEARANCE_EVENT } from "./appearance";
import type { WidgetPart } from "./chat";
import { WIDGET_TOKEN_CSS_VAR_NAMES, wrapWidgetDocument } from "./widgets";
import { useI18n } from "./i18n/store.ts";

function readWidgetTokens(): Record<string, string> {
  if (typeof document === "undefined" || typeof window.getComputedStyle !== "function") {
    return {};
  }
  const style = window.getComputedStyle(document.documentElement);
  const tokens: Record<string, string> = {};
  for (const name of WIDGET_TOKEN_CSS_VAR_NAMES) {
    const value = style.getPropertyValue(name).trim();
    if (value) tokens[name] = value;
  }
  return tokens;
}

export interface WidgetFrameProps {
  readonly part: WidgetPart;
  readonly position?: number;
  readonly onClose?: () => void;
}

export function WidgetFrame({ part, position = 1, onClose }: WidgetFrameProps) {
  const { t } = useI18n();
  const title = part.widget_id
    ? t("widget.titleWithId", { id: part.widget_id })
    : t("widget.title");
  const closeLabel = part.widget_id
    ? t("widget.closeWithId", { id: part.widget_id })
    : t("widget.closeWithPosition", { position });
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
      className="widget-frame"
      data-widget-mode={part.mode}
      data-widget-id={part.widget_id ?? undefined}
    >
      {onClose && (
        <div className="widget-frame-actions">
          <button
            type="button"
            className="chip chip-sm widget-frame-close"
            aria-label={closeLabel}
            onClick={onClose}
          >
            {t("widget.close")}
          </button>
        </div>
      )}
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
