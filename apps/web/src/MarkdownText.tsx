import { useMemo } from "react";
import Markdown from "react-markdown";
import type { Components } from "react-markdown";
import type { Element, ElementContent } from "hast";
import type { PluggableList } from "unified";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";
import { MathNode } from "./MathRenderer";
import { MermaidDiagram } from "./MermaidDiagram";
import { prepareChatMarkdown, remarkChatMath } from "./markdownMath";
import { useI18n } from "./i18n/store.ts";
import type { I18n } from "./i18n/store.ts";

const REHYPE_PLUGINS: PluggableList = [rehypeHighlight];

function classNameList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(String);
  if (typeof value === "string") return value.split(/\s+/).filter(Boolean);
  return [];
}

function hastText(node: ElementContent | undefined): string {
  if (!node) return "";
  if (node.type === "text") return node.value;
  if (node.type === "element") return node.children.map(hastText).join("");
  return "";
}

function codeElement(node: Element | undefined): Element | undefined {
  return node?.children.find(
    (child): child is Element => child.type === "element" && child.tagName === "code",
  );
}

function createComponents(partial: boolean, t: I18n["t"]): Components {
  return {
    pre({ node, children }) {
      const code = codeElement(node);
      const classes = classNameList(code?.properties?.className);
      const language = classes
        .find((name) => name.startsWith("language-"))
        ?.slice("language-".length);
      const source = hastText(code);

      if (language === "math") {
        return <MathNode tex={source} display />;
      }
      if (language === "mermaid") {
        return <MermaidDiagram code={source} partial={partial} />;
      }
      return (
        <div
          className="markdown-scroll markdown-code-scroll"
          tabIndex={0}
          role="group"
          aria-label={t("markdown.codeBlock")}
        >
          <pre>{children}</pre>
        </div>
      );
    },
    code({ node: _node, className, children, ...props }) {
      const classes = className?.split(/\s+/).filter(Boolean) ?? [];
      if (classes.includes("math-inline")) {
        return <MathNode tex={String(children)} display={false} />;
      }
      if (classes.includes("math-display")) {
        return <MathNode tex={String(children)} display />;
      }
      const isBlockCode =
        classes.includes("hljs") || classes.some((name) => name.startsWith("language-"));
      const nextClassName = isBlockCode
        ? className
        : className
          ? `markdown-inline-code ${className}`
          : "markdown-inline-code";
      return (
        <code {...props} className={nextClassName}>
          {children}
        </code>
      );
    },
    table({ node: _node, ...props }) {
      return (
        <div
          className="markdown-scroll markdown-table-scroll"
          tabIndex={0}
          role="region"
          aria-label={t("markdown.table")}
        >
          <table {...props} />
        </div>
      );
    },
    a({ node: _node, href, children, ...props }) {
      const external = typeof href === "string" && /^https?:\/\//i.test(href);
      return (
        <a
          {...props}
          href={href}
          {...(external ? { target: "_blank", rel: "noopener noreferrer" } : {})}
        >
          {children}
        </a>
      );
    },
    input({ node: _node, ...props }) {
      return <input {...props} disabled readOnly className="markdown-task-checkbox" />;
    },
    img({ node: _node, ...props }) {
      return <img {...props} loading="lazy" />;
    },
  };
}

export interface MarkdownTextProps {
  readonly text: string;
  readonly className?: string;
  readonly partial?: boolean;
}

/**
 * Renders assistant/user message Markdown (GFM tables, lists, headings,
 * dividers, highlighted code, Mermaid diagrams) while keeping the existing
 * KaTeX math rules and horizontal scrolling for wide blocks inside the bubble.
 */
export function MarkdownText({ text, className, partial = false }: MarkdownTextProps) {
  const { t } = useI18n();
  const prepared = useMemo(() => prepareChatMarkdown(text), [text]);
  const components = useMemo<Components>(
    () => createComponents(partial, t),
    [partial, t],
  );
  const remarkPlugins = useMemo<PluggableList>(
    () => [remarkGfm, [remarkChatMath, prepared.tokens]],
    [prepared.tokens],
  );
  const rootClassName = className ? `markdown-body ${className}` : "markdown-body";

  return (
    <div className={rootClassName} data-partial={partial ? "true" : undefined}>
      <Markdown
        remarkPlugins={remarkPlugins}
        rehypePlugins={REHYPE_PLUGINS}
        components={components}
      >
        {prepared.markdown}
      </Markdown>
    </div>
  );
}
