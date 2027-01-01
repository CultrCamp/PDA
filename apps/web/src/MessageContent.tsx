import type { MessagePart, TextPart } from "./chat";
import { MathText } from "./MathRenderer";
import { WidgetFrame } from "./WidgetFrame";
import { widgetParts } from "./widgets";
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
          <MathText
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
}: {
  readonly parts: readonly MessagePart[] | undefined;
}) {
  const { t } = useI18n();
  const widgets = widgetParts(parts);
  if (widgets.length === 0) return null;
  return (
    <section className="widget-screen" aria-label={t("widget.rail")}>
      {widgets.map((part, index) => (
        <WidgetFrame key={`widget-${index}`} part={part} />
      ))}
    </section>
  );
}
