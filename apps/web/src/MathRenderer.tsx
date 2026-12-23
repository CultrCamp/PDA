import { Fragment, useEffect, useRef } from "react";
import katex from "katex";
import { splitMathSegments } from "./mathText";

export interface MathTextProps {
  readonly text: string;
  readonly className?: string;
  readonly partial?: boolean;
}

interface MathNodeProps {
  readonly tex: string;
  readonly display: boolean;
}

function MathNode({ tex, display }: MathNodeProps) {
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
    return <div ref={attach} className="math-display" />;
  }
  return <span ref={attach} className="math-inline" />;
}

export function MathText({ text, className, partial }: MathTextProps) {
  const partialAttr = partial ? "true" : undefined;
  if (!text.includes("$")) {
    return (
      <p className={className} data-partial={partialAttr}>
        {text}
      </p>
    );
  }

  const segments = splitMathSegments(text);
  const hasDisplay = segments.some(segment => segment.kind === "display");
  const content = segments.map((segment, index) => {
    if (segment.kind === "text") {
      return <Fragment key={index}>{segment.value}</Fragment>;
    }
    return (
      <MathNode
        key={`math-${index}`}
        tex={segment.value}
        display={segment.kind === "display"}
      />
    );
  });

  if (hasDisplay) {
    return (
      <div className={className} data-partial={partialAttr}>
        {content}
      </div>
    );
  }
  return (
    <p className={className} data-partial={partialAttr}>
      {content}
    </p>
  );
}
