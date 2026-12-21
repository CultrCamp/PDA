export type MathSegment = {
  readonly kind: "text" | "inline" | "display";
  readonly value: string;
};

/**
 * Splits plain response text into text and LaTeX math segments without a
 * Markdown pipeline. Display math (`$$...$$`) takes precedence, inline math
 * (`$...$`) follows remark-math spacing/newline rules, and an escaped dollar
 * (`\$`) stays literal text.
 */
export function splitMathSegments(text: string): MathSegment[] {
  const segments: MathSegment[] = [];
  let plain = "";

  const flushPlain = () => {
    if (plain.length > 0) {
      segments.push({ kind: "text", value: plain });
      plain = "";
    }
  };

  let index = 0;
  while (index < text.length) {
    const char = text[index];
    if (char === "\\" && text[index + 1] === "$") {
      plain += "$";
      index += 2;
      continue;
    }
    if (char !== "$") {
      plain += char;
      index += 1;
      continue;
    }

    if (text.startsWith("$$", index)) {
      const close = text.indexOf("$$", index + 2);
      if (close === -1) {
        plain += "$$";
        index += 2;
        continue;
      }
      const content = text.slice(index + 2, close);
      if (content.trim().length === 0) {
        plain += text.slice(index, close + 2);
        index = close + 2;
        continue;
      }
      flushPlain();
      segments.push({ kind: "display", value: content });
      index = close + 2;
      continue;
    }

    const start = index + 1;
    const first = text[start];
    if (first === undefined || /\s/.test(first)) {
      plain += "$";
      index += 1;
      continue;
    }

    let close = -1;
    for (let cursor = start; cursor < text.length; cursor += 1) {
      const current = text[cursor];
      if (current === "\n" || current === "\r") break;
      if (
        current === "\\" &&
        cursor + 1 < text.length &&
        text[cursor + 1] !== "\n" &&
        text[cursor + 1] !== "\r"
      ) {
        cursor += 1;
        continue;
      }
      if (current === "$") {
        if (cursor > start && !/\s/.test(text[cursor - 1])) {
          close = cursor;
        }
        break;
      }
    }

    if (close === -1) {
      plain += "$";
      index += 1;
      continue;
    }
    flushPlain();
    segments.push({ kind: "inline", value: text.slice(start, close) });
    index = close + 1;
  }

  flushPlain();
  if (segments.length === 0) {
    segments.push({ kind: "text", value: "" });
  }
  return segments;
}
