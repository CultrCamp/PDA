import type { WidgetPart } from "./chat";
import { wrapWidgetDocument } from "./widgets";

export interface WidgetFrameProps {
  readonly part: WidgetPart;
  readonly screen?: boolean;
}

export function WidgetFrame({ part, screen = false }: WidgetFrameProps) {
  const title = part.widget_id ? `위젯 ${part.widget_id}` : "위젯";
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
        srcDoc={wrapWidgetDocument(part.html)}
      />
    </figure>
  );
}
