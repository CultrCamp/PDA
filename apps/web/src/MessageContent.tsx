import type { MessagePart, WidgetPart } from "./chat";
import { MathText } from "./MathRenderer";
import { WidgetFrame } from "./WidgetFrame";

export interface MessageContentProps {
  readonly text: string;
  readonly parts?: readonly MessagePart[];
  readonly widgetParts?: readonly WidgetPart[];
  readonly className: string;
  readonly partial?: boolean;
}

export function MessageContent({
  text,
  parts,
  widgetParts,
  className,
  partial = false,
}: MessageContentProps) {
  const effective: readonly MessagePart[] =
    parts && parts.length > 0
      ? parts
      : [
          ...(text ? ([{ type: "text", text }] as const) : []),
          ...(widgetParts ?? []),
        ];
  return (
    <>
      {effective.map((part, index) =>
        part.type === "text" ? (
          part.text ? (
            <MathText
              key={`text-${index}`}
              text={part.text}
              className={className}
              partial={partial}
            />
          ) : null
        ) : part.placement === "screen" ? null : (
          <WidgetFrame key={`widget-${index}`} part={part} />
        ),
      )}
    </>
  );
}

export function WidgetScreen({
  parts,
}: {
  readonly parts: readonly MessagePart[] | undefined;
}) {
  const widgets = (parts ?? []).filter(
    (part): part is WidgetPart => part.type === "widget" && part.placement === "screen",
  );
  if (widgets.length === 0) return null;
  return (
    <section className="widget-screen" aria-label="전용 위젯 화면">
      {widgets.map((part, index) => (
        <WidgetFrame key={`screen-${index}`} part={part} screen />
      ))}
    </section>
  );
}
