import { useMemo, useState } from "react";
import type { MessagePart, TextPart, WidgetPart } from "./chat";
import { MarkdownText } from "./MarkdownText";
import { WidgetFrame } from "./WidgetFrame";
import { widgetParts, widgetSetSignature } from "./widgets";
import { useI18n } from "./i18n/store.ts";

export interface MessageContentProps {
  readonly text: string;
  readonly parts?: readonly MessagePart[];
  readonly className: string;
  readonly partial?: boolean;
}

export function MessageContent({
  text,
  parts,
  className,
  partial = false,
}: MessageContentProps) {
  const source: readonly MessagePart[] =
    parts && parts.length > 0
      ? parts
      : text
        ? [{ type: "text", text }]
        : [];
  const textParts = source.filter((part): part is TextPart => part.type === "text");
  const rendered: readonly TextPart[] = textParts.some((part) => part.text)
    ? textParts
    : text
      ? [{ type: "text", text }]
      : [];
  return (
    <>
      {rendered.map((part, index) =>
        part.text ? (
          <MarkdownText
            key={`text-${index}`}
            text={part.text}
            className={className}
            partial={partial}
          />
        ) : null,
      )}
    </>
  );
}

export function WidgetScreen({
  parts,
  setKey,
}: {
  readonly parts: readonly MessagePart[] | undefined;
  readonly setKey?: string | null;
}) {
  const widgets = useMemo(() => widgetParts(parts), [parts]);
  if (widgets.length === 0) return null;
  return (
    <WidgetScreenContent key={setKey ?? widgetSetSignature(widgets)} widgets={widgets} />
  );
}

function WidgetScreenContent({ widgets }: { readonly widgets: readonly WidgetPart[] }) {
  const { t } = useI18n();
  const [closed, setClosed] = useState<ReadonlySet<number>>(() => new Set<number>());
  const visible = widgets
    .map((part, index) => ({ part, index }))
    .filter(({ index }) => !closed.has(index));
  if (visible.length === 0) return null;
  return (
    <section className="widget-screen-region" aria-label={t("widget.rail")}>
      {visible.length > 1 && (
        <div className="widget-screen-actions">
          <button
            type="button"
            className="chip chip-sm"
            onClick={() => setClosed(new Set(widgets.map((_, index) => index)))}
          >
            {t("widget.closeAll")}
          </button>
        </div>
      )}
      <div className="widget-screen">
        {visible.map(({ part, index }) => (
          <WidgetFrame
            key={`widget-${index}`}
            part={part}
            position={index + 1}
            onClose={() =>
              setClosed((previous) => {
                const next = new Set(previous);
                next.add(index);
                return next;
              })
            }
          />
        ))}
      </div>
    </section>
  );
}
