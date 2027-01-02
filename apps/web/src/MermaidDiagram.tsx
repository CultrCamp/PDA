import { useEffect, useRef, useState } from "react";
import type { InitializeConfig } from "mermaid";
import { useI18n } from "./i18n/store.ts";

type MermaidModule = typeof import("mermaid");
type MermaidStatus = "loading" | "ready" | "failed";

const DIAGRAM_WIDTH_CONFIG = { useMaxWidth: false } as const;

const MERMAID_CONFIG: InitializeConfig = {
  startOnLoad: false,
  securityLevel: "strict",
  theme: "base",
  fontFamily: '"Pretendard", "Pretendard JP", Inter, "Malgun Gothic", system-ui, sans-serif',
  fontSize: 13,
  flowchart: DIAGRAM_WIDTH_CONFIG,
  swimlane: DIAGRAM_WIDTH_CONFIG,
  agentflow: DIAGRAM_WIDTH_CONFIG,
  sequence: DIAGRAM_WIDTH_CONFIG,
  gantt: DIAGRAM_WIDTH_CONFIG,
  journey: DIAGRAM_WIDTH_CONFIG,
  timeline: DIAGRAM_WIDTH_CONFIG,
  class: DIAGRAM_WIDTH_CONFIG,
  state: DIAGRAM_WIDTH_CONFIG,
  er: DIAGRAM_WIDTH_CONFIG,
  pie: DIAGRAM_WIDTH_CONFIG,
  quadrantChart: DIAGRAM_WIDTH_CONFIG,
  xyChart: DIAGRAM_WIDTH_CONFIG,
  requirement: DIAGRAM_WIDTH_CONFIG,
  architecture: DIAGRAM_WIDTH_CONFIG,
  mindmap: DIAGRAM_WIDTH_CONFIG,
  ishikawa: DIAGRAM_WIDTH_CONFIG,
  treemap: DIAGRAM_WIDTH_CONFIG,
  kanban: DIAGRAM_WIDTH_CONFIG,
  gitGraph: DIAGRAM_WIDTH_CONFIG,
  c4: DIAGRAM_WIDTH_CONFIG,
  sankey: DIAGRAM_WIDTH_CONFIG,
  packet: DIAGRAM_WIDTH_CONFIG,
  block: DIAGRAM_WIDTH_CONFIG,
  eventmodeling: DIAGRAM_WIDTH_CONFIG,
  treeView: DIAGRAM_WIDTH_CONFIG,
  radar: DIAGRAM_WIDTH_CONFIG,
  usecase: DIAGRAM_WIDTH_CONFIG,
  venn: DIAGRAM_WIDTH_CONFIG,
  cynefin: DIAGRAM_WIDTH_CONFIG,
  railroad: DIAGRAM_WIDTH_CONFIG,
};

let mermaidPromise: Promise<MermaidModule> | null = null;
let diagramCounter = 0;

function loadMermaid(): Promise<MermaidModule> {
  if (!mermaidPromise) {
    mermaidPromise = import("mermaid")
      .then((module) => {
        module.default.initialize(MERMAID_CONFIG);
        return module;
      })
      .catch((error: unknown) => {
        mermaidPromise = null;
        throw error;
      });
  }
  return mermaidPromise;
}

export interface MermaidDiagramProps {
  readonly code: string;
  readonly partial?: boolean;
}

/**
 * Renders a Mermaid diagram with a lazy-loaded engine. While the engine loads,
 * while streaming, or when parsing fails, the diagram source is shown inside a
 * horizontally scrollable code block so content is never lost.
 */
export function MermaidDiagram({ code, partial = false }: MermaidDiagramProps) {
  const { t } = useI18n();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const renderCount = useRef(0);
  const renderedCode = useRef<string | null>(null);
  const [diagramId] = useState(() => {
    diagramCounter += 1;
    return `pda-mermaid-${diagramCounter}`;
  });
  const [status, setStatus] = useState<MermaidStatus>("loading");
  const trimmed = code.trim();

  useEffect(() => {
    const container = containerRef.current;
    if (!container || trimmed.length === 0) return;
    if (!partial && renderedCode.current === trimmed && container.childElementCount > 0) {
      return;
    }
    let cancelled = false;
    let timer: number | undefined;
    renderedCode.current = null;
    setStatus("loading");

    const run = () => {
      void (async () => {
        try {
          const module = await loadMermaid();
          if (cancelled) return;
          renderCount.current += 1;
          const result = await module.default.render(
            `${diagramId}-${renderCount.current}`,
            trimmed,
          );
          if (cancelled) return;
          container.innerHTML = result.svg;
          result.bindFunctions?.(container);
          renderedCode.current = trimmed;
          setStatus("ready");
        } catch {
          if (cancelled) return;
          container.replaceChildren();
          renderedCode.current = null;
          setStatus("failed");
        }
      })();
    };

    if (partial) {
      timer = window.setTimeout(run, 400);
    } else {
      run();
    }

    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [diagramId, partial, trimmed]);

  if (trimmed.length === 0) return null;

  return (
    <div className="markdown-mermaid" data-mermaid-state={status}>
      <div
        className="markdown-scroll markdown-mermaid-scroll"
        tabIndex={0}
        role="group"
        aria-label={t("mermaid.diagram")}
        hidden={status !== "ready"}
      >
        <div ref={containerRef} className="markdown-mermaid-diagram" />
      </div>
      {status !== "ready" && (
        <div
          className="markdown-scroll markdown-code-scroll"
          tabIndex={0}
          role="group"
          aria-label={t("mermaid.diagramSource")}
        >
          <pre>
            <code className="language-mermaid">{trimmed}</code>
          </pre>
        </div>
      )}
    </div>
  );
}
