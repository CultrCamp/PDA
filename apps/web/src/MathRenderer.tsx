import { useEffect, useRef } from "react";
import katex from "katex";

interface MathNodeProps {
  readonly tex: string;
  readonly display: boolean;
}

export function MathNode({ tex, display }: MathNodeProps) {
  const container = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const node = container.current;
    if (!node) return;
    node.replaceChildren();
    try {
      katex.render(tex, node, {
        displayMode: display,
        throwOnError: false,
        strict: "ignore",
        trust: false,
        output: "html",
      });
    } catch {
      node.textContent = tex;
    }
    return () => {
      node.replaceChildren();
    };
  }, [display, tex]);

  const attach = (node: HTMLElement | null) => {
    container.current = node;
  };

  if (display) {
    return <span ref={attach} className="math-display" />;
  }
  return <span ref={attach} className="math-inline" />;
}
