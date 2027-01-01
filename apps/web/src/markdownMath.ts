import type { Root } from "mdast";
import { splitMathSegments } from "./mathText";

/**
 * Math token produced by `prepareChatMarkdown` and consumed by the remark
 * plugin. The value keeps the existing `splitMathSegments` rules (remark-math
 * spacing/newline rules plus currency rejection) while the Markdown pipeline
 * handles every other element.
 */
export type ChatMathToken = {
  readonly kind: "inline" | "display";
  readonly value: string;
};

export type PreparedChatMarkdown = {
  readonly markdown: string;
  readonly tokens: readonly ChatMathToken[];
};

type MdNode = {
  type: string;
  value?: string;
  children?: MdNode[];
  data?: { hProperties?: { className?: string[] } };
  lang?: string | null;
  meta?: string | null;
};

type CodeRange = {
  readonly start: number;
  readonly end: number;
};

const TOKEN_OPEN = "\uE000";
const TOKEN_CLOSE = "\uE001";
const TOKEN_PATTERN = /\uE000(\d+)\uE001/g;

function fencedCodeRanges(markdown: string): CodeRange[] {
  const ranges: CodeRange[] = [];
  let open: { readonly char: string; readonly length: number; readonly start: number } | null = null;
  let lineStart = 0;

  while (lineStart <= markdown.length) {
    const newline = markdown.indexOf("\n", lineStart);
    const lineEnd = newline === -1 ? markdown.length : newline;
    const line = markdown.slice(lineStart, lineEnd).replace(/\r$/, "");

    if (open) {
      const close = /^ {0,3}(`{3,}|~{3,})\s*$/.exec(line);
      if (close && close[1][0] === open.char && close[1].length >= open.length) {
        ranges.push({ start: open.start, end: newline === -1 ? markdown.length : newline + 1 });
        open = null;
      }
    } else {
      const fence = /^ {0,3}(`{3,}|~{3,})/.exec(line);
      if (fence) {
        open = { char: fence[1][0], length: fence[1].length, start: lineStart };
      }
    }

    if (newline === -1) break;
    lineStart = newline + 1;
  }

  if (open) {
    ranges.push({ start: open.start, end: markdown.length });
  }
  return ranges;
}

function inlineCodeRanges(text: string): CodeRange[] {
  const ranges: CodeRange[] = [];
  let index = 0;

  while (index < text.length) {
    if (text[index] !== "`") {
      index += 1;
      continue;
    }
    let run = 1;
    while (text[index + run] === "`") run += 1;

    let cursor = index + run;
    let close = -1;
    while (cursor < text.length) {
      if (text[cursor] !== "`") {
        cursor += 1;
        continue;
      }
      let closeRun = 1;
      while (text[cursor + closeRun] === "`") closeRun += 1;
      if (closeRun === run) {
        close = cursor;
        break;
      }
      cursor += closeRun;
    }

    if (close === -1) {
      index += run;
      continue;
    }
    ranges.push({ start: index, end: close + run });
    index = close + run;
  }
  return ranges;
}

function protectMath(text: string, tokens: ChatMathToken[]): string {
  let output = "";
  for (const segment of splitMathSegments(text)) {
    if (segment.kind === "text") {
      output += segment.value;
      continue;
    }
    const id = tokens.length;
    tokens.push({ kind: segment.kind, value: segment.value });
    output += `${TOKEN_OPEN}${id}${TOKEN_CLOSE}`;
  }
  return output;
}

function protectInlineCode(text: string, tokens: ChatMathToken[]): string {
  let output = "";
  let cursor = 0;
  for (const range of inlineCodeRanges(text)) {
    output += protectMath(text.slice(cursor, range.start), tokens);
    output += text.slice(range.start, range.end);
    cursor = range.end;
  }
  output += protectMath(text.slice(cursor), tokens);
  return output;
}

/**
 * Replaces math segments outside code fences and inline code with private-use
 * placeholder tokens so the Markdown parser cannot reinterpret LaTeX content
 * (`*`, `_`, `|`, line breaks) as Markdown syntax.
 */
export function prepareChatMarkdown(text: string): PreparedChatMarkdown {
  const tokens: ChatMathToken[] = [];
  let markdown = "";
  let cursor = 0;

  for (const range of fencedCodeRanges(text)) {
    markdown += protectInlineCode(text.slice(cursor, range.start), tokens);
    markdown += text.slice(range.start, range.end);
    cursor = range.end;
  }
  markdown += protectInlineCode(text.slice(cursor), tokens);

  return { markdown, tokens };
}

function mathNode(token: ChatMathToken): MdNode {
  return {
    type: "inlineCode",
    value: token.value,
    data: {
      hProperties: {
        className: ["language-math", token.kind === "display" ? "math-display" : "math-inline"],
      },
    },
  };
}

function textWithBreaks(value: string): MdNode[] {
  const nodes: MdNode[] = [];
  const lines = value.split(/\r\n?|\n/);
  lines.forEach((line, index) => {
    if (index > 0) nodes.push({ type: "break" });
    if (line.length > 0) nodes.push({ type: "text", value: line });
  });
  return nodes;
}

function textToNodes(value: string, tokens: readonly ChatMathToken[]): MdNode[] {
  const nodes: MdNode[] = [];
  let last = 0;
  TOKEN_PATTERN.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = TOKEN_PATTERN.exec(value)) !== null) {
    if (match.index > last) {
      nodes.push(...textWithBreaks(value.slice(last, match.index)));
    }
    const token = tokens[Number(match[1])];
    nodes.push(...(token ? [mathNode(token)] : textWithBreaks(match[0])));
    last = match.index + match[0].length;
  }
  if (last < value.length) {
    nodes.push(...textWithBreaks(value.slice(last)));
  }
  return nodes;
}

function transformChildren(parent: MdNode, tokens: readonly ChatMathToken[]): void {
  if (!parent.children) return;
  const next: MdNode[] = [];
  for (const child of parent.children) {
    if (child.type === "text") {
      next.push(...textToNodes(child.value ?? "", tokens));
      continue;
    }
    transformChildren(child, tokens);
    next.push(child);
  }
  parent.children = next;
}

function isDisplayMath(node: MdNode): boolean {
  return (
    node.type === "inlineCode" &&
    node.data?.hProperties?.className?.includes("math-display") === true
  );
}

function replaceDisplayMathParagraphs(parent: MdNode): void {
  if (!parent.children) return;
  for (let index = 0; index < parent.children.length; index += 1) {
    const child = parent.children[index];
    if (child.type === "paragraph" && child.children) {
      const meaningful = child.children.filter(
        (node) => !(node.type === "text" && (node.value ?? "").trim() === ""),
      );
      if (meaningful.length === 1 && isDisplayMath(meaningful[0])) {
        parent.children[index] = {
          type: "code",
          lang: "math",
          meta: null,
          value: meaningful[0].value ?? "",
        };
        continue;
      }
    }
    replaceDisplayMathParagraphs(child);
  }
}

/**
 * Remark plugin that restores protected math tokens into math code nodes and
 * turns remaining soft line breaks into `<br>` elements, matching the previous
 * plain-text rendering behavior.
 */
export function remarkChatMath(tokens: readonly ChatMathToken[]) {
  return (tree: Root): void => {
    const root = tree as unknown as MdNode;
    transformChildren(root, tokens);
    replaceDisplayMathParagraphs(root);
  };
}
