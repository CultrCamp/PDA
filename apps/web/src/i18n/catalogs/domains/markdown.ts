const markdownKo = {
  "markdown.codeBlock": "코드 블록",
  "markdown.table": "표",
  "mermaid.diagram": "다이어그램",
  "mermaid.diagramSource": "다이어그램 원문",
} as const;

export type MarkdownMessageKey = keyof typeof markdownKo;

const markdownJa: Record<MarkdownMessageKey, string> = {
  "markdown.codeBlock": "コードブロック",
  "markdown.table": "表",
  "mermaid.diagram": "ダイアグラム",
  "mermaid.diagramSource": "ダイアグラム原文",
};

const markdownZhCN: Record<MarkdownMessageKey, string> = {
  "markdown.codeBlock": "代码块",
  "markdown.table": "表格",
  "mermaid.diagram": "图表",
  "mermaid.diagramSource": "图表源码",
};

const markdownZhTW: Record<MarkdownMessageKey, string> = {
  "markdown.codeBlock": "程式碼區塊",
  "markdown.table": "表格",
  "mermaid.diagram": "圖表",
  "mermaid.diagramSource": "圖表原始碼",
};

const markdownEn: Record<MarkdownMessageKey, string> = {
  "markdown.codeBlock": "Code block",
  "markdown.table": "Table",
  "mermaid.diagram": "Diagram",
  "mermaid.diagramSource": "Diagram source",
};

export const markdownCatalogs = {
  ko: markdownKo,
  ja: markdownJa,
  "zh-CN": markdownZhCN,
  "zh-TW": markdownZhTW,
  en: markdownEn,
} as const;
