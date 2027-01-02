import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test, { after } from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false,
  root: path.resolve(import.meta.dirname, ".."),
  logLevel: "error",
  server: { middlewareMode: true, watch: null, ws: false, hmr: false },
  optimizeDeps: { disabled: true, noDiscovery: true, include: [] },
});

after(async () => {
  await vite.close();
});

async function load(modulePath: string) {
  return vite.ssrLoadModule(modulePath);
}

async function renderMarkdown(text: string, className?: string, partial?: boolean) {
  const { MarkdownText } = await load("/src/MarkdownText.tsx");
  return renderToStaticMarkup(
    React.createElement(MarkdownText, { text, className, partial }),
  );
}

test("MarkdownText renders headings, lists, dividers and GFM tables with the bubble classes", async () => {
  const markdown = [
    "# 제목",
    "",
    "본문 **굵게** ~~취소~~ `코드`",
    "",
    "- 첫 항목",
    "- 둘째 항목",
    "  - 중첩 항목",
    "",
    "1. 하나",
    "2. 둘",
    "",
    "---",
    "",
    "| 이름 | 값 |",
    "| --- | ---: |",
    "| A | 1 |",
    "| B | 2 |",
  ].join("\n");
  const markup = await renderMarkdown(markdown, "caption-text");

  assert.match(markup, /class="markdown-body caption-text"/);
  assert.match(markup, /<h1>제목<\/h1>/);
  assert.match(markup, /<strong>굵게<\/strong>/);
  assert.match(markup, /<del>취소<\/del>/);
  assert.match(markup, /<ul>[\s\S]*<li>첫 항목<\/li>/);
  assert.match(markup, /<ul>[\s\S]*<ul>[\s\S]*중첩 항목/);
  assert.match(markup, /<ol>[\s\S]*<li>하나<\/li>/);
  assert.match(markup, /<hr\/>/);
  assert.match(markup, /class="markdown-scroll markdown-table-scroll"/);
  assert.match(markup, /<table>[\s\S]*<th>이름<\/th>[\s\S]*<td>B<\/td>/);
});

test("MarkdownText highlights fenced code and keeps inline code distinct", async () => {
  const markdown = [
    "인라인 `value` 입니다.",
    "",
    "```python",
    "def greet(name):",
    '    return "hello " + name',
    "```",
    "",
    "```",
    "plain block",
    "```",
  ].join("\n");
  const markup = await renderMarkdown(markdown, "caption-text");

  assert.match(markup, /<code class="markdown-inline-code">value<\/code>/);
  assert.match(markup, /class="markdown-scroll markdown-code-scroll"/);
  assert.match(markup, /class="hljs language-python"/);
  assert.match(markup, /<span class="hljs-keyword">def<\/span>/);
  assert.match(markup, /<span class="hljs-string">&quot;hello &quot;<\/span>/);
  assert.match(markup, /plain block/);
});

test("MarkdownText isolates Mermaid fences from the code highlighter and shows the source until rendered", async () => {
  const backtick = await renderMarkdown(
    ["```mermaid", "flowchart LR", "  A --> B", "```"].join("\n"),
    "caption-text",
  );
  assert.match(backtick, /class="markdown-mermaid" data-mermaid-state="loading"/);
  assert.match(backtick, /class="language-mermaid"/);
  assert.match(backtick, /flowchart LR/);
  assert.match(backtick, /A --&gt; B/);
  assert.doesNotMatch(backtick, /hljs-keyword/);
  assert.doesNotMatch(backtick, /markdown-code-scroll[\s\S]*hljs/);

  const tilde = await renderMarkdown(
    ["~~~mermaid", "flowchart TD", "  X --> Y", "~~~"].join("\n"),
    "caption-text",
  );
  assert.match(tilde, /class="markdown-mermaid" data-mermaid-state="loading"/);
  assert.match(tilde, /X --&gt; Y/);
});

test("MarkdownText preserves the existing KaTeX math rules", async () => {
  const markdown = [
    "값은 $x^2 + 1$ 입니다.",
    "",
    "가격은 $5 and $10 입니다.",
    "",
    "이스케이프 \\$x\\$ 입니다.",
    "",
    "$$",
    "\\zeta(s) = \\sum_{n=1}^{\\infty} n^{-s}",
    "$$",
    "",
    "곱셈 $a*b*c$ 표기",
    "",
    "인라인 코드 `$not-math$` 유지",
    "",
    "```bash",
    "echo $HOME",
    "```",
  ].join("\n");
  const markup = await renderMarkdown(markdown, "caption-text");

  assert.match(markup, /<span class="math-inline">/);
  assert.match(markup, /<span class="math-display">/);
  assert.match(markup, /가격은 \$5 and \$10 입니다\./);
  assert.match(markup, /이스케이프 \$x\$ 입니다\./);
  assert.match(markup, /<code class="markdown-inline-code">\$not-math\$<\/code>/);
  assert.match(markup, /hljs language-bash/);
  assert.match(markup, /\$HOME/);
  assert.doesNotMatch(markup, /\$x\^2 \+ 1\$/);
  assert.doesNotMatch(markup, /<em>a/);

  const tableMath = await renderMarkdown(
    ["| 값 | 비고 |", "| --- | --- |", "| $a|b$ | 셀 |"].join("\n"),
    "caption-text",
  );
  assert.match(tableMath, /<th>값<\/th><th>비고<\/th>/);
  assert.match(tableMath, /<td><span class="math-inline"><\/span><\/td><td>셀<\/td>/);
});

test("MarkdownText converts single line breaks to br and preserves task lists", async () => {
  const markdown = ["첫 줄", "둘째 줄", "", "- [x] 완료", "- [ ] 대기"].join("\n");
  const markup = await renderMarkdown(markdown, "caption-text");

  assert.match(markup, /첫 줄<br\/>\n둘째 줄/);
  assert.match(markup, /type="checkbox"[^>]*disabled/);
  assert.match(markup, /markdown-task-checkbox/);
});

test("MarkdownText escapes raw HTML and strips unsafe link protocols", async () => {
  const markdown = [
    "<script>alert(1)</script>",
    "",
    "<img src=x onerror=alert(1)>",
    "",
    "[위험](javascript:alert(1))",
    "",
    "[안전](https://example.test/path)",
  ].join("\n");
  const markup = await renderMarkdown(markdown, "caption-text");

  assert.doesNotMatch(markup, /<script/i);
  assert.doesNotMatch(markup, /<img/i);
  assert.doesNotMatch(markup, /href="javascript:/i);
  assert.match(markup, /href="https:\/\/example\.test\/path"/);
  assert.match(markup, /target="_blank"/);
  assert.match(markup, /rel="noopener noreferrer"/);
  assert.match(markup, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(markup, /&lt;img src=x onerror=alert\(1\)&gt;/);
});

test("MarkdownText keeps the partial and history/user class contracts", async () => {
  const partial = await renderMarkdown("부분 응답", "caption-text partial", true);
  assert.match(partial, /class="markdown-body caption-text partial"/);
  assert.match(partial, /data-partial="true"/);

  const history = await renderMarkdown("이력", "history-message-text");
  assert.match(history, /class="markdown-body history-message-text"/);

  const user = await renderMarkdown("사용자", "user-caption-text");
  assert.match(user, /class="markdown-body user-caption-text"/);
});

test("Markdown CSS keeps wide blocks scrollable inside the bubble", () => {
  const css = fs.readFileSync(
    path.resolve(import.meta.dirname, "../src/style.css"),
    "utf8",
  );
  assert.match(css, /\.markdown-scroll\s*\{[^}]*max-width:\s*100%/);
  assert.match(css, /\.markdown-scroll\s*\{[^}]*overflow-x:\s*auto/);
  assert.match(css, /\.markdown-table-scroll\s*\{[^}]*border-radius/);
  assert.match(css, /\.markdown-code-scroll\s*\{[^}]*border-radius/);
  assert.match(css, /\.markdown-mermaid-scroll\s*\{[^}]*border-radius/);
  assert.match(css, /\.markdown-mermaid-diagram svg\s*\{[^}]*max-width:\s*none/);
  assert.doesNotMatch(css, /\.caption-text\s*\{[^}]*white-space:\s*pre-wrap/);
  assert.doesNotMatch(css, /\.history-message-text\s*\{[^}]*white-space:\s*pre-wrap/);
});
